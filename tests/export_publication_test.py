"""Synthetic publication boundaries never expose incomplete final artifacts."""

import errno
import gc
import gzip
import json
import os
import shutil
import stat
import tempfile
import weakref
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from tandoor_archive import open_tandoor_export
from kptncook import export_publication
from kptncook.config import get_settings
from kptncook.exporter_utils import (
    BatchExportError,
    ExportBudget,
    ExportPublicationUncertain,
    move_to_free_target,
)
from kptncook.http_errors import UserFacingError
from kptncook.markdown_exporter import MarkdownExporter
from kptncook.models import Recipe
from kptncook.paprika import GeneratedData, PaprikaExporter, paprika_uid
from kptncook.tandoor import TandoorExporter


def test_archive_name_absent_during_copy(tmp_path, monkeypatch):
    source = tmp_path / "source.bin"
    source.write_bytes(b"complete synthetic archive")
    out = tmp_path / "out"
    out.mkdir()
    open_stage = export_publication._open_export_stage
    observed = []

    def observe_stage(*args, **kwargs):
        stage = open_stage(*args, **kwargs)
        write = stage.write

        def observe_write(data):
            count = write(data[:3])
            stage.flush()
            observed.append(True)
            assert not list(out.glob("*.zip"))
            return count + write(data[3:])

        stage.write = observe_write
        return stage

    monkeypatch.setattr(export_publication, "_open_export_stage", observe_stage)
    target = move_to_free_target(source, out, "name", ".zip")
    assert observed
    assert target.read_bytes() == b"complete synthetic archive"
    assert list(out.iterdir()) == [target]


def test_source_truncated_during_export_copy(tmp_path, monkeypatch):
    source = tmp_path / "source.bin"
    source.write_bytes(b"x" * (128 * 1024))
    out = tmp_path / "out"
    out.mkdir()
    budget = ExportBudget()
    charge = budget.charge_output

    def truncate_after_first_read(size):
        charge(size)
        with source.open("r+b") as writer:
            writer.truncate(0)

    monkeypatch.setattr(budget, "charge_output", truncate_after_first_read)
    with pytest.raises(UserFacingError, match="Export source changed during copy"):
        move_to_free_target(source, out, "name", ".zip", budget=budget)

    assert source.read_bytes() == b""
    assert list(out.iterdir()) == []


def test_export_preserves_replacement_source_after_link(tmp_path, monkeypatch):
    source = tmp_path / "source.bin"
    source.write_bytes(b"original export")
    replacement = tmp_path / "next.bin"
    replacement.write_bytes(b"next export")
    out = tmp_path / "out"
    out.mkdir()
    link = os.link

    def replace_source(src, dst, **kwargs):
        link(src, dst, **kwargs)
        replacement.replace(source)

    monkeypatch.setattr(os, "link", replace_source)
    target = move_to_free_target(source, out, "name", ".zip")

    assert target.read_bytes() == b"original export"
    assert source.read_bytes() == b"next export"


@pytest.mark.parametrize("lost_reply", [False, True])
def test_export_syncs_original_directory_after_destination_moves(
    tmp_path, monkeypatch, lost_reply
):
    source = tmp_path / "source.bin"
    source.write_bytes(b"complete export")
    out = tmp_path / "out"
    out.mkdir()
    moved = tmp_path / "moved"
    target = out / "name.zip"
    link, sync = os.link, os.fsync
    synced = []

    def move_after_link(src, dst, **kwargs):
        link(src, dst, **kwargs)
        out.rename(moved)
        out.mkdir()
        target.write_bytes(b"unrelated export")
        if lost_reply:
            raise OSError(errno.EIO, "synthetic lost link reply")

    def record_sync(fd):
        info = os.fstat(fd)
        if stat.S_ISDIR(info.st_mode):
            synced.append(info)
        sync(fd)

    monkeypatch.setattr(os, "link", move_after_link)
    monkeypatch.setattr(os, "fsync", record_sync)

    with pytest.raises(
        ExportPublicationUncertain, match="Export destination moved"
    ) as caught:
        move_to_free_target(source, out, "name", ".zip")

    assert caught.value.target == target
    assert caught.value.destination_moved
    assert not caught.value.publication_confirmed
    batch = BatchExportError([], "synthetic-id", 0, caught.value)
    assert batch.uncertain_paths == (target,)
    assert batch.completed_paths == ()
    assert "Export destination moved" in str(batch)
    [directory] = synced
    assert os.path.samestat(directory, moved.stat())
    assert list(moved.iterdir()) == [moved / target.name]
    assert (moved / target.name).read_bytes() == b"complete export"
    assert target.read_bytes() == b"unrelated export"
    assert source.read_bytes() == b"complete export"


@pytest.fixture
def without_dir_fd(monkeypatch):
    """Simulate Windows: no directory-relative operations are available."""
    monkeypatch.setattr(os, "supports_dir_fd", frozenset(), raising=True)
    # shutil picks its rmtree at import; Windows uses the path-based one.
    monkeypatch.setattr(shutil, "_use_fd_functions", False, raising=True)
    if hasattr(shutil, "_rmtree_impl"):  # Python 3.12+
        monkeypatch.setattr(shutil, "_rmtree_impl", shutil._rmtree_unsafe)
    for name in ("open", "stat", "unlink", "link"):
        function = getattr(os, name)

        def refuse_dir_fd(*args, _function=function, _name=name, **kwargs):
            if {"dir_fd", "src_dir_fd", "dst_dir_fd"} & kwargs.keys():
                raise NotImplementedError(
                    f"{_name}: dir_fd unavailable on this platform"
                )
            return _function(*args, **kwargs)

        monkeypatch.setattr(os, name, refuse_dir_fd)


@pytest.mark.parametrize(
    "missing", [frozenset({os.link}), frozenset(os.supports_dir_fd)]
)
def test_export_publishes_without_directory_relative_operations(
    tmp_path, monkeypatch, missing
):
    source = tmp_path / "source.bin"
    source.write_bytes(b"complete synthetic archive")
    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.setattr(os, "supports_dir_fd", os.supports_dir_fd - missing)

    target = move_to_free_target(source, out, "name", ".zip")

    assert target == out / "name.zip"
    assert target.read_bytes() == b"complete synthetic archive"
    assert list(out.iterdir()) == [target]  # no staging leftover
    # The caller's temporary directory removes the source, not the fallback.
    assert source.read_bytes() == b"complete synthetic archive"


def test_path_fallback_never_overwrites_existing_exports(tmp_path, without_dir_fd):
    out = tmp_path / "out"
    out.mkdir()
    existing = out / "name.zip"
    existing.write_bytes(b"existing export")
    targets = []
    for content in (b"first", b"second"):
        source = tmp_path / "source.bin"
        source.write_bytes(content)
        targets.append(move_to_free_target(source, out, "name", ".zip", "rid"))

    assert targets == [out / "name-rid.zip", out / "name-rid-2.zip"]
    assert existing.read_bytes() == b"existing export"
    assert [t.read_bytes() for t in targets] == [b"first", b"second"]
    assert set(out.iterdir()) == {existing, *targets}


def test_path_fallback_stages_exclusively(tmp_path, monkeypatch, without_dir_fd):
    source = tmp_path / "source.bin"
    source.write_bytes(b"complete synthetic archive")
    out = tmp_path / "out"
    out.mkdir()
    staged = out / ".kptncook-taken.tmp"
    staged.write_bytes(b"foreign file")
    monkeypatch.setattr(export_publication.secrets, "token_hex", lambda n: "taken")

    with pytest.raises(OSError, match="File exists") as caught:
        move_to_free_target(source, out, "name", ".zip")
    assert caught.value.errno == errno.EEXIST

    assert list(out.iterdir()) == [staged]
    assert staged.read_bytes() == b"foreign file"
    assert source.exists()


@pytest.mark.parametrize("outcome", ["linked", "competing", "unreadable"])
def test_path_fallback_reconciles_ambiguous_link(
    tmp_path, monkeypatch, without_dir_fd, outcome
):
    source = tmp_path / "source.bin"
    source.write_bytes(b"complete export")
    out = tmp_path / "out"
    out.mkdir()
    target = out / "name.zip"
    link, lstat = os.link, Path.lstat

    def lose_link_reply(src, dst, **kwargs):
        if outcome == "competing":
            Path(dst).write_bytes(b"unrelated export")
        else:
            link(src, dst, **kwargs)
        raise OSError(errno.EIO, "synthetic link error")

    def inspect(path):
        if path == target and outcome == "unreadable":
            raise OSError(errno.EIO, "synthetic stat error")
        return lstat(path)

    monkeypatch.setattr(os, "link", lose_link_reply)
    monkeypatch.setattr(Path, "lstat", inspect)

    if outcome == "linked":
        assert move_to_free_target(source, out, "name", ".zip") == target
        assert target.read_bytes() == b"complete export"
    elif outcome == "competing":
        with pytest.raises(UserFacingError, match="synthetic link error"):
            move_to_free_target(source, out, "name", ".zip")
        assert target.read_bytes() == b"unrelated export"
    else:
        with pytest.raises(ExportPublicationUncertain) as caught:
            move_to_free_target(source, out, "name", ".zip")
        assert not caught.value.publication_confirmed
        assert caught.value.target == target
    assert not list(out.glob(".kptncook-*"))


def test_path_fallback_reports_directory_sync_failure(
    tmp_path, monkeypatch, without_dir_fd
):
    source = tmp_path / "source.bin"
    source.write_bytes(b"complete export")
    out = tmp_path / "out"
    out.mkdir()
    synced = []

    def fail_sync(directory):
        synced.append(directory)
        raise OSError(errno.EIO, "synthetic directory sync error")

    monkeypatch.setattr(export_publication, "fsync_directory", fail_sync)

    with pytest.raises(ExportPublicationUncertain, match="durability is uncertain"):
        move_to_free_target(source, out, "name", ".zip")

    assert synced == [out]
    assert list(out.iterdir()) == [out / "name.zip"]  # visible export preserved
    assert (out / "name.zip").read_bytes() == b"complete export"


def test_path_fallback_leaves_source_to_caller(tmp_path, monkeypatch, without_dir_fd):
    """Without dir_fd the source is never deleted by path, even after a rewrite."""
    source = tmp_path / "source.bin"
    source.write_bytes(b"original export")
    out = tmp_path / "out"
    out.mkdir()
    link, unlink = os.link, os.unlink
    removed = []

    def rewrite_source(src, dst, **kwargs):
        link(src, dst, **kwargs)
        before = source.lstat()
        with open(source, "r+b") as rewritten:
            rewritten.write(b"next     export")  # same size
        os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns))

    def record_unlink(path, *args, **kwargs):
        removed.append(Path(path))
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "link", rewrite_source)
    monkeypatch.setattr(os, "unlink", record_unlink)
    monkeypatch.setattr(Path, "unlink", lambda self, **kw: record_unlink(self))

    target = move_to_free_target(source, out, "name", ".zip")

    assert target.read_bytes() == b"original export"
    assert source.read_bytes() == b"next     export"
    assert source not in removed
    assert list(out.iterdir()) == [target]


def test_tandoor_exports_without_directory_relative_operations(
    minimal, tmp_path, monkeypatch, without_dir_fd
):
    out = tmp_path / "out"
    out.mkdir()
    scratch_root = tmp_path / "scratch"
    scratch_root.mkdir()
    monkeypatch.chdir(out)
    monkeypatch.setattr(tempfile, "tempdir", str(scratch_root))
    exporter = TandoorExporter()
    monkeypatch.setattr(exporter, "get_cover_image_bytes", lambda recipe, **kw: None)

    filename = exporter.export_recipe(Recipe.model_validate(minimal))

    assert list(out.iterdir()) == [out / filename]
    with open_tandoor_export(filename) as archive:
        assert archive.namelist() == ["recipe.json"]
    assert list(scratch_root.iterdir()) == []  # scratch removed the source


def test_paprika_exports_without_directory_relative_operations(
    minimal, tmp_path, monkeypatch, without_dir_fd
):
    out = tmp_path / "out"
    out.mkdir()
    scratch_root = tmp_path / "scratch"
    scratch_root.mkdir()
    monkeypatch.chdir(out)
    monkeypatch.setattr(tempfile, "tempdir", str(scratch_root))
    recipe = Recipe.model_validate(minimal)
    exporter = PaprikaExporter()
    monkeypatch.setattr(
        exporter,
        "get_generated_data",
        lambda recipe, **kw: GeneratedData("cover.jpg", "c3ludGhldGlj", "2026-01-01"),
    )

    filename = exporter.export([recipe])

    assert list(out.iterdir()) == [out / filename]
    with zipfile.ZipFile(filename) as archive:
        assert archive.namelist() == [f"recipe_{recipe.id.oid}.paprikarecipe"]
    assert list(scratch_root.iterdir()) == []  # scratch removed the source


def test_markdown_exports_without_directory_relative_operations(
    minimal, monkeypatch, without_dir_fd
):
    monkeypatch.setattr(
        "kptncook.markdown_exporter.download_image",
        lambda *a, **kw: b"\xff\xd8\xffsynthetic",
    )
    out = get_settings().root / "export_md"

    [note] = MarkdownExporter().export([Recipe.model_validate(minimal)])

    assert note.parent == out
    assets = list((out / "assets").iterdir())
    assert len(assets) == 1
    assert f"assets/{assets[0].name}" in note.read_text(encoding="utf-8")
    # Staging files and the scratch directory holding both sources are gone.
    assert not list(out.glob(".kptncook-*"))


@pytest.mark.parametrize("with_budget", [False, True])
def test_short_sibling_copy_preserves_existing_note(tmp_path, monkeypatch, with_budget):
    source = tmp_path / "staged.md"
    content = b"# Complete synthetic note\n" * 4096
    source.write_bytes(content)
    out = tmp_path / "out"
    out.mkdir()
    existing = out / "name.md"
    existing.write_bytes(b"previous note")
    open_stage = export_publication._open_export_stage

    def short_stage(*args, **kwargs):
        stage = open_stage(*args, **kwargs)
        write = stage.write
        stage.write = lambda data: write(data[:-1])
        return stage

    monkeypatch.setattr(export_publication, "_open_export_stage", short_stage)
    budget = ExportBudget() if with_budget else None
    with pytest.raises(UserFacingError, match="Incomplete export staging copy"):
        move_to_free_target(source, out, "name", ".md", "id1", budget=budget)

    assert list(out.iterdir()) == [existing]
    assert existing.read_bytes() == b"previous note"
    assert source.read_bytes() == content


def test_concurrent_archive_publishers_preserve_both(tmp_path):
    sources = [tmp_path / f"source-{i}" for i in range(2)]
    for i, source in enumerate(sources):
        source.write_bytes(bytes([i]) * 1024)
    with ThreadPoolExecutor(max_workers=2) as pool:
        targets = list(
            pool.map(
                lambda src: move_to_free_target(src, tmp_path, "name", ".zip"), sources
            )
        )
    assert len(set(targets)) == 2
    assert {target.read_bytes() for target in targets} == {
        bytes([i]) * 1024 for i in range(2)
    }


def test_markdown_note_absent_until_asset_complete(minimal, monkeypatch):
    out = get_settings().root / "export_md"
    original_open = Path.open
    observed = []

    class ObservedAsset:
        def __init__(self, handle):
            self.handle = handle

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.handle.close()

        def write(self, data):
            first_count = self.handle.write(data[:2])
            self.handle.flush()
            observed.append(True)
            assert not list(out.glob("*.md"))
            return first_count + self.handle.write(data[2:])

    def observe(path, mode="r", *args, **kwargs):
        handle = original_open(path, mode, *args, **kwargs)
        return (
            ObservedAsset(handle) if mode == "xb" and path.suffix == ".jpg" else handle
        )

    monkeypatch.setattr(Path, "open", observe)
    monkeypatch.setattr(
        "kptncook.markdown_exporter.download_image",
        lambda url, **kw: b"\xff\xd8\xffsynthetic image",
    )
    [note] = MarkdownExporter().export([Recipe.model_validate(minimal)])
    assert observed
    [asset] = (out / "assets").iterdir()
    assert asset.read_bytes() == b"\xff\xd8\xffsynthetic image"
    assert f"assets/{asset.name}" in note.read_text(encoding="utf-8")
    assert sorted(p.name for p in out.iterdir()) == sorted(["assets", note.name])


@pytest.mark.parametrize(
    ("short_stage", "kind"), [("image.jpg", "image"), ("note.md", "note")]
)
def test_markdown_short_stage_preserves_completed_exports(
    minimal, monkeypatch, short_stage, kind
):
    out = get_settings().root / "export_md"
    assets = out / "assets"
    assets.mkdir(parents=True)
    existing_note = out / "Minimal Recipe.md"
    existing_asset = assets / "existing.jpg"
    existing_note.write_bytes(b"existing note")
    existing_asset.write_bytes(b"existing image")
    image = b"\xff\xd8\xffsynthetic image"
    monkeypatch.setattr(
        "kptncook.markdown_exporter.download_image", lambda *args, **kwargs: image
    )
    original_open = Path.open
    writes = 0

    def open_with_short_write(path, mode="r", *args, **kwargs):
        nonlocal writes
        stream = original_open(path, mode, *args, **kwargs)
        if path.name == short_stage and mode in {"xb", "wb"}:
            writes += 1
            if writes == 2:
                complete_write = stream.write
                stream.write = lambda data: complete_write(data[:-1])
        return stream

    monkeypatch.setattr(Path, "open", open_with_short_write)
    recipes = [
        Recipe.model_validate(dict(minimal, _id={"$oid": f"{i:024x}"}))
        for i in range(1, 4)
    ]

    with pytest.raises(
        BatchExportError, match=f"Incomplete Markdown {kind} staging write"
    ) as caught:
        MarkdownExporter().export(recipes)

    error = caught.value
    assert writes == 2
    assert error.failed_recipe_id == recipes[1].id.oid
    assert error.remaining_count == 1
    assert error.retained_assets == ()
    [note] = error.completed_paths
    [asset] = error.completed_assets
    assert asset.read_bytes() == image
    assert f"assets/{asset.name}" in note.read_text(encoding="utf-8")
    assert set(out.iterdir()) == {assets, note, existing_note}
    assert set(assets.iterdir()) == {asset, existing_asset}
    assert existing_note.read_bytes() == b"existing note"
    assert existing_asset.read_bytes() == b"existing image"


def test_paprika_releases_each_serialized_recipe(minimal, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    exporter = PaprikaExporter()
    live = []
    original_serialize = exporter.get_recipe_as_json_string
    photo = "c3ludGhldGlj" * 1024
    monkeypatch.setattr(
        exporter,
        "get_generated_data",
        lambda recipe, **kw: GeneratedData("cover.jpg", photo, "2026-01-01"),
    )

    class TrackedJSON(str):
        pass

    def serialize(recipe, **kwargs):
        gc.collect()
        assert not any(ref() is not None for ref in live)
        value = TrackedJSON(original_serialize(recipe, **kwargs))
        live.append(weakref.ref(value))
        return value

    monkeypatch.setattr(exporter, "get_recipe_as_json_string", serialize)
    recipes = [
        Recipe.model_validate(dict(minimal, _id={"$oid": f"{i:024x}"}))
        for i in range(100)
    ]
    # Collect before each recipe without walking every object of the test run.
    gc.collect()
    gc.freeze()
    try:
        filename = exporter.export(recipes)
    finally:
        gc.unfreeze()
    assert len(live) == 100
    with zipfile.ZipFile(filename) as archive:
        assert len(archive.namelist()) == 100
        for recipe in recipes:
            data = json.loads(
                gzip.decompress(archive.read(f"recipe_{recipe.id.oid}.paprikarecipe"))
            )
            assert data["uid"] == paprika_uid(recipe.id.oid)
            assert data["photo_data"] == photo
            assert data["name"] == "Minimal Recipe"


def test_paprika_mid_batch_failure_publishes_nothing(minimal, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    calls = []

    def serialize(recipe, **kwargs):
        calls.append(recipe.id.oid)
        if len(calls) == 2:
            raise OSError("synthetic failure")
        return "{}"

    monkeypatch.setattr(
        PaprikaExporter,
        "get_recipe_as_json_string",
        lambda self, recipe, **kw: serialize(recipe, **kw),
    )
    recipes = [
        Recipe.model_validate(dict(minimal, _id={"$oid": f"{i:024x}"}))
        for i in range(2)
    ]
    with pytest.raises(OSError, match="synthetic failure"):
        PaprikaExporter().export(recipes)
    assert len(calls) == 2
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("fail_staging", [False, True])
def test_paprika_scratch_cleanup_preserves_export_outcome(
    minimal, tmp_path, monkeypatch, caplog, fail_staging
):
    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.chdir(out)
    recipe = Recipe.model_validate(minimal)
    exporter = PaprikaExporter()
    staging_error = OSError("synthetic staging fault")
    cleanup = tempfile.TemporaryDirectory.cleanup

    def serialize(*args, **kwargs):
        if fail_staging:
            raise staging_error
        return "{}"

    def fail_cleanup(directory):
        cleanup(directory)
        raise PermissionError("synthetic scratch cleanup fault")

    monkeypatch.setattr(exporter, "get_recipe_as_json_string", serialize)
    monkeypatch.setattr(tempfile.TemporaryDirectory, "cleanup", fail_cleanup)

    if fail_staging:
        with pytest.raises(OSError) as error:
            exporter.export([recipe])
        assert error.value is staging_error
        assert not list(out.iterdir())
    else:
        filename = exporter.export([recipe])
        assert list(out.iterdir()) == [out / filename]
        with zipfile.ZipFile(filename) as archive:
            assert archive.testzip() is None
            assert archive.namelist() == [f"recipe_{recipe.id.oid}.paprikarecipe"]

    assert "Could not clean up Paprika staging directory" in caplog.text


@pytest.mark.parametrize("with_budget", [False, True])
def test_paprika_short_zip_header_preserves_existing_archive(
    minimal, tmp_path, monkeypatch, with_budget
):
    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.chdir(out)
    exporter = PaprikaExporter()
    recipe = Recipe.model_validate(minimal)
    export_data = {recipe.id.oid: "{}"}
    filename = exporter.get_export_filename(export_data, [recipe])
    existing = out / filename
    existing.write_bytes(b"previous archive")
    monkeypatch.setattr(exporter, "get_recipe_as_json_string", lambda *a, **kw: "{}")
    zip_stage_name = filename if with_budget else "archive.zip"
    original_open = Path.open
    shortened = False

    def open_stage(path, mode="r", *args, **kwargs):
        stream = original_open(path, mode, *args, **kwargs)
        if mode == "wb" and path.name == zip_stage_name:
            write = stream.write

            def short_header(data):
                nonlocal shortened
                if not shortened and data.startswith(b"PK\x03\x04"):
                    shortened = True
                    return write(data[:-1])
                return write(data)

            stream.write = short_header
        return stream

    monkeypatch.setattr(Path, "open", open_stage)
    with pytest.raises(UserFacingError, match="Incomplete compressed export write"):
        if with_budget:
            exporter.export([recipe])
        else:
            exporter.save_recipes(export_data, filename, str(out))

    assert shortened
    assert list(out.iterdir()) == [existing]
    assert existing.read_bytes() == b"previous archive"


def test_failed_note_publication_removes_only_owned_asset(minimal, monkeypatch):
    import os

    out = get_settings().root / "export_md"
    assets = out / "assets"
    assets.mkdir(parents=True)
    sentinel = assets / "previous.jpg"
    sentinel.write_bytes(b"keep")
    original_link = os.link
    attempted = []

    def fail_note(source, target, **kwargs):
        if Path(target).suffix == ".md":
            attempted.append(True)
            assert (out / source).read_text(encoding="utf-8").endswith("- ")
            assert len(list(assets.iterdir())) == 2
            raise OSError("synthetic publication failure")
        return original_link(source, target, **kwargs)

    monkeypatch.setattr(os, "link", fail_note)
    monkeypatch.setattr(
        "kptncook.markdown_exporter.download_image",
        lambda url, **kw: b"\xff\xd8\xffsynthetic",
    )
    with pytest.raises(UserFacingError, match="synthetic publication failure"):
        MarkdownExporter().export([Recipe.model_validate(minimal)])
    assert attempted
    assert list(assets.iterdir()) == [sentinel]
    assert sentinel.read_bytes() == b"keep"
    assert list(out.iterdir()) == [assets]


@pytest.mark.parametrize(
    "failure",
    [
        PermissionError(errno.EPERM, "Operation not permitted"),
        OSError(errno.ENOTSUP, "Operation not supported"),
        OSError(errno.EXDEV, "Cross-device link"),
        None,  # platform without os.link
    ],
)
def test_unsupported_hard_links_refuse_without_publishing(
    tmp_path, monkeypatch, failure
):
    source = tmp_path / "source.bin"
    source.write_bytes(b"complete synthetic archive")
    out = tmp_path / "out"
    out.mkdir()
    if failure is None:
        monkeypatch.delattr(os, "link")
    else:

        def refuse_link(src, dst, **kwargs):
            raise failure

        monkeypatch.setattr(os, "link", refuse_link)

    with pytest.raises(UserFacingError, match="must support hard links"):
        move_to_free_target(source, out, "name", ".zip")

    assert list(out.iterdir()) == []  # no final file, no staging leftover
    assert source.exists()  # caller-owned source is not consumed


def test_markdown_refuses_unsupported_hard_links_through_cli(minimal, monkeypatch):
    from importlib import import_module

    from typer.testing import CliRunner

    cli = import_module("kptncook.cli")

    get_settings()
    recipe = Recipe.model_validate(minimal)
    monkeypatch.setattr(
        "kptncook.markdown_exporter.download_image",
        lambda *a, **kw: b"\xff\xd8\xffsynthetic",
    )
    monkeypatch.setattr(
        cli,
        "export_recipes_to_markdown_workflow",
        lambda recipe_id, servings: MarkdownExporter(servings=servings).export(
            [recipe]
        ),
    )

    def refuse_link(src, dst, **kwargs):
        raise PermissionError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(os, "link", refuse_link)

    result = CliRunner().invoke(cli.app, ["export-recipes-to-markdown"])

    assert result.exit_code == 1
    # Rich wraps CLI errors at the terminal width; compare word by word.
    assert "must support hard links" in " ".join(result.output.split())
    assert not isinstance(result.exception, PermissionError)
    out_dir = get_settings().root / "export_md"
    assert not list(out_dir.glob("*.md"))
    assets = out_dir / "assets"
    assert not assets.exists() or not list(assets.iterdir())
    assert not list(out_dir.glob(".kptncook-*"))


@pytest.mark.parametrize(
    "failure",
    [
        OSError(errno.ENAMETOOLONG, "File name too long"),
        OSError(errno.ENOSPC, "No space left on device"),
    ],
)
def test_other_link_failures_are_not_reported_as_missing_hard_links(
    tmp_path, monkeypatch, failure
):
    source = tmp_path / "source.bin"
    source.write_bytes(b"complete synthetic archive")
    out = tmp_path / "out"
    out.mkdir()

    def fail_link(src, dst, **kwargs):
        raise failure

    monkeypatch.setattr(os, "link", fail_link)

    with pytest.raises(UserFacingError) as excinfo:
        move_to_free_target(source, out, "name", ".zip")

    message = str(excinfo.value)
    assert "hard links" not in message
    assert failure.strerror in message
    assert "name.zip" in message
    assert list(out.iterdir()) == []
    assert source.exists()


@pytest.mark.parametrize(
    "outcome", ["linked", "linked-exists", "competing", "unreadable"]
)
def test_markdown_reconciles_ambiguous_hard_link(minimal, monkeypatch, outcome):
    image_bytes = b"\xff\xd8\xffsynthetic"
    out = get_settings().root / "export_md"
    note = out / "Minimal Recipe.md"
    link, stat_entry, sync = os.link, os.stat, export_publication.fsync_directory
    synced = []

    def lose_link_reply(source, target, **kwargs):
        if target != note.name:
            return link(source, target, **kwargs)
        if outcome == "competing":
            note.write_bytes(b"unrelated note")
        else:
            link(source, target, **kwargs)
        if outcome == "linked-exists":
            raise FileExistsError(errno.EEXIST, "synthetic retried link")
        raise OSError(errno.EIO, "synthetic link error")

    def inspect(path, **kwargs):
        if (
            path == note.name
            and kwargs.get("dir_fd") is not None
            and outcome == "unreadable"
        ):
            raise OSError(errno.EIO, "synthetic stat error")
        return stat_entry(path, **kwargs)

    def record_sync(directory):
        synced.append(os.fstat(directory))
        sync(directory)

    monkeypatch.setattr(os, "link", lose_link_reply)
    monkeypatch.setattr(export_publication, "fsync_directory", record_sync)
    monkeypatch.setattr(
        "kptncook.markdown_exporter.download_image",
        lambda *a, **kw: image_bytes,
    )
    exporter = MarkdownExporter()
    recipe = Recipe.model_validate(minimal)

    with monkeypatch.context() as patch:
        patch.setattr(os, "stat", inspect)
        if outcome in {"competing", "unreadable"}:
            with pytest.raises(BatchExportError) as caught:
                exporter.export([recipe])
        else:
            assert exporter.export([recipe]) == [note]
            assert len(synced) == 2
            assert os.path.samestat(synced[0], (out / "assets").stat())
            assert os.path.samestat(synced[1], out.stat())

    assets = list((out / "assets").iterdir())
    assert list(out.glob("*.md")) == [note]
    assert not list(out.glob(".kptncook-*"))
    if outcome == "competing":
        assert note.read_bytes() == b"unrelated note"
        assert caught.value.uncertain_paths == ()
        assert not assets
    else:
        [asset] = assets
        assert asset.read_bytes() == image_bytes
        assert f"assets/{asset.name}" in note.read_text(encoding="utf-8")
        if outcome == "unreadable":
            assert caught.value.uncertain_paths == (note,)
            assert caught.value.retained_assets == (asset,)
            assert "Publication could not be confirmed" in str(caught.value)
