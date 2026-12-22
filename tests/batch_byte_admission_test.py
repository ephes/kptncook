"""Real offline download and publication paths respect their byte allowances."""

import zipfile

import httpx
import pytest

from kptncook import export_publication, image_download
from kptncook.config import get_settings
from kptncook.http_errors import UserFacingError
from kptncook.markdown_exporter import MarkdownExporter
from kptncook.models import Recipe
from kptncook.paprika import PaprikaExporter
from kptncook.tandoor import TandoorExporter


@pytest.fixture
def batch(minimal):
    return [
        Recipe.model_validate(
            dict(
                minimal,
                _id={"$oid": f"synthetic-{i}"},
                steps=[],
                localizedTitle={"de": f"Recipe {i}"},
                imageList=[
                    {
                        "name": "cover.jpg",
                        "type": "cover",
                        "url": "https://example.test/cover",
                    }
                ],
            )
        )
        for i in range(5)
    ]


JPEG_CHUNK = b"\xff\xd8\xff1"


class CoverStream(httpx.AsyncByteStream):
    def __init__(self, size):
        self.size = size
        self.chunks = 0
        self.closed = False

    async def __aiter__(self):
        for _ in range(self.size):
            self.chunks += 1
            yield JPEG_CHUNK

    async def aclose(self):
        self.closed = True


def serve_covers(monkeypatch, sizes, declared=()):
    """Answer image requests with covers of ``sizes`` chunks; return the streams."""
    streams = []

    def handle(request):
        index = len(streams)
        stream = CoverStream(sizes[index])
        streams.append(stream)
        headers = {"Content-Length": declared[index]} if declared else {}
        return httpx.Response(200, headers=headers, stream=stream)

    client_class = httpx.AsyncClient
    monkeypatch.setattr(
        image_download.httpx,
        "AsyncClient",
        lambda **kw: client_class(transport=httpx.MockTransport(handle), **kw),
    )
    return streams


def export_files(kind, recipes):
    """Export with one file per recipe."""
    if kind == "paprika":
        return PaprikaExporter().export_per_recipe(recipes)
    cls = TandoorExporter if kind == "tandoor" else MarkdownExporter
    return cls().export(recipes)


@pytest.fixture
def out(tmp_path, monkeypatch):
    out = tmp_path / "published"
    out.mkdir()
    monkeypatch.chdir(out)
    return out


@pytest.fixture
def scratch(tmp_path, monkeypatch):
    scratch = tmp_path / "temporary"
    scratch.mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(scratch))
    return scratch


@pytest.mark.parametrize("mode", ["partial", "exact", "oversized", "declared"])
def test_combined_archive_assets_are_cumulative(batch, out, scratch, monkeypatch, mode):
    monkeypatch.setattr(
        export_publication, "MAX_ARCHIVE_ASSET_BYTES", 8 if mode == "exact" else 12
    )
    if mode == "oversized":
        monkeypatch.setattr(image_download, "MAX_IMAGE_BYTES", 6)
    sentinel = out / "old.zip"
    sentinel.write_bytes(b"keep")
    streams = serve_covers(
        monkeypatch, [2, 2], ["8", "5"] if mode == "declared" else ()
    )
    with pytest.raises(UserFacingError, match="asset.*allowance") as caught:
        PaprikaExporter().export(batch)
    error = caught.value
    assert "--per-recipe" in str(error)
    assert error.failed_recipe_id == "synthetic-1"
    assert error.remaining_count == 3
    assert error.uncertain_paths == ()
    assert error.completed_paths == ()
    assert error.unpublished_count == 5
    assert list(out.iterdir()) == [sentinel]
    assert sentinel.read_bytes() == b"keep"
    expected_chunks = {"exact": [2], "declared": [2, 0]}.get(mode, [2, 2])
    assert [stream.chunks for stream in streams] == expected_chunks
    assert all(stream.closed for stream in streams)
    assert list(scratch.iterdir()) == []


@pytest.mark.parametrize("kind", ["paprika", "tandoor", "markdown"])
def test_separate_files_do_not_share_asset_allowance(
    batch, out, scratch, monkeypatch, kind
):
    # Every cover uses the whole allowance of its own recipe.
    monkeypatch.setattr(export_publication, "MAX_RECIPE_ASSET_BYTES", 8)
    streams = serve_covers(monkeypatch, [2] * 5)
    assert len(export_files(kind, batch)) == 5
    assert [stream.chunks for stream in streams] == [2] * 5
    assert list(scratch.iterdir()) == []


@pytest.mark.parametrize("kind", ["paprika", "tandoor", "markdown"])
@pytest.mark.parametrize("mode", ["partial", "declared"])
def test_oversized_recipe_assets_stop_with_receipts(
    batch, out, scratch, monkeypatch, kind, mode
):
    monkeypatch.setattr(export_publication, "MAX_RECIPE_ASSET_BYTES", 8)
    sentinel = out / "old.zip"
    sentinel.write_bytes(b"keep")
    streams = serve_covers(
        monkeypatch, [2, 3], ["8", "12"] if mode == "declared" else ()
    )
    with pytest.raises(UserFacingError, match="asset.*allowance") as caught:
        export_files(kind, batch)
    error = caught.value
    assert error.failed_recipe_id == "synthetic-1"
    assert error.remaining_count == 3
    assert error.uncertain_paths == ()
    if kind == "markdown":
        md = get_settings().root / "export_md"
        assert error.completed_paths == (md / "Recipe 0.md",)
        assert len(error.completed_assets) == 1
        assert error.completed_assets[0].read_bytes() == JPEG_CHUNK * 2
        assert list(md.glob("*.md")) == list(error.completed_paths)
        assert list((md / "assets").glob("*.jpg")) == list(error.completed_assets)
        assert not list(md.glob(".kptncook-*"))
    else:
        suffix = "zip" if kind == "tandoor" else "paprikarecipes"
        assert error.completed_paths == (out / f"Recipe_0.{suffix}",)
        assert sorted(out.iterdir()) == sorted([sentinel, *error.completed_paths])
    assert all(path.exists() for path in error.completed_paths)
    assert sentinel.read_bytes() == b"keep"
    assert [stream.chunks for stream in streams] == (
        [2, 0] if mode == "declared" else [2, 3]
    )
    assert all(stream.closed for stream in streams)
    assert list(scratch.iterdir()) == []


@pytest.mark.parametrize("asset_limit", [3, 10])
def test_markdown_cover_fallback_shares_asset_allowance(
    minimal, monkeypatch, asset_limit
):
    monkeypatch.setattr(export_publication, "MAX_RECIPE_ASSET_BYTES", asset_limit)
    minimal["steps"][0]["image"]["url"] = "https://example.test/step"
    minimal["imageList"][0]["url"] = "https://example.test/cover"
    requests = []

    class BrokenStepImage(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"\xff\xd8\xff1"
            raise httpx.ReadError("Synthetic interrupted step image")

    def handle(request):
        requests.append(request.url.path)
        if request.url.path == "/step":
            return httpx.Response(200, stream=BrokenStepImage())
        return httpx.Response(200, content=b"\xff\xd8\xffcover")

    client_class = httpx.AsyncClient
    monkeypatch.setattr(
        image_download.httpx,
        "AsyncClient",
        lambda **kw: client_class(transport=httpx.MockTransport(handle), **kw),
    )
    with pytest.raises(UserFacingError, match="asset.*allowance") as caught:
        MarkdownExporter().export([Recipe.model_validate(minimal)])

    assert requests == (["/step"] if asset_limit == 3 else ["/step", "/cover"])
    assert caught.value.completed_paths == ()
    assert not list((get_settings().root / "export_md").iterdir())


@pytest.mark.parametrize("kind", ["paprika", "tandoor", "markdown"])
def test_output_allowance_refuses_before_partial_final(
    batch, tmp_path, monkeypatch, kind
):
    monkeypatch.setattr(export_publication, "MAX_ARCHIVE_OUTPUT_BYTES", 1)
    monkeypatch.setattr(export_publication, "MAX_RECIPE_OUTPUT_BYTES", 1)
    monkeypatch.chdir(tmp_path)
    for recipe in batch:
        recipe.image_list = []
    exporter = {
        "paprika": PaprikaExporter,
        "tandoor": TandoorExporter,
        "markdown": MarkdownExporter,
    }[kind]()
    with pytest.raises(UserFacingError, match="output.*allowance") as caught:
        exporter.export(batch)
    assert caught.value.completed_paths == ()
    assert caught.value.uncertain_paths == ()
    assert not list(tmp_path.glob("*.zip"))
    assert not list(tmp_path.glob("*.paprikarecipes"))
    md = get_settings().root / "export_md"
    assert not list(md.glob("*.md"))
    assert not list(md.glob(".kptncook-*"))


@pytest.mark.parametrize("oversized", [False, True])
@pytest.mark.parametrize("kind", ["paprika", "tandoor", "markdown"])
def test_separate_files_do_not_share_output_allowance(
    batch, tmp_path, monkeypatch, kind, oversized
):
    # Measure the actual writes of one real export, then allow roughly that work
    # for each recipe of a batch. Compression/header sizes are platform-dependent.
    for recipe in batch:
        recipe.image_list = []
    totals = []
    charge = export_publication.ExportBudget.charge_output

    def observe(self, amount):
        charge(self, amount)
        totals.append(self.output_bytes)

    monkeypatch.setattr(export_publication.ExportBudget, "charge_output", observe)
    baseline = tmp_path / "baseline"
    baseline.mkdir()
    monkeypatch.chdir(baseline)
    get_settings().root = baseline
    export_files(kind, batch[:1])
    monkeypatch.setattr(export_publication, "MAX_RECIPE_OUTPUT_BYTES", totals[-1] + 64)
    out = tmp_path / "actual"
    out.mkdir()
    monkeypatch.chdir(out)
    get_settings().root = out
    if not oversized:
        assert len(export_files(kind, batch)) == 5
        return
    batch[1].localized_title.de = "Recipe 1" + " more" * 100
    with pytest.raises(UserFacingError, match="output.*allowance") as caught:
        export_files(kind, batch)
    error = caught.value
    assert error.failed_recipe_id == "synthetic-1"
    assert error.remaining_count == 3
    assert error.unpublished_count == 4
    assert len(error.completed_paths) == 1
    assert error.completed_paths[0].is_file()
    assert error.uncertain_paths == ()
    assert error.retained_assets == ()
    directory = out / "export_md" if kind == "markdown" else out
    assert list(directory.iterdir()) == list(error.completed_paths)


def test_paprika_charges_archive_member_growth(batch, out, scratch, monkeypatch):
    monkeypatch.setattr(export_publication, "MAX_ARCHIVE_OUTPUT_BYTES", 8 * 1024)
    batch[0].image_list = []
    from_file = zipfile.ZipInfo.from_file

    def grow_after_stat(path, *args, **kwargs):
        info = from_file(path, *args, **kwargs)
        with path.open("ab") as source:
            source.write(b"x" * (100 * 1024))
        return info

    monkeypatch.setattr(zipfile.ZipInfo, "from_file", grow_after_stat)
    with pytest.raises(UserFacingError, match="output.*allowance") as caught:
        PaprikaExporter().export(batch[:1])
    assert caught.value.failed_recipe_id == "archive"
    assert caught.value.unpublished_count == 1
    assert list(out.iterdir()) == []
    assert list(scratch.iterdir()) == []
