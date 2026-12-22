"""
Export a single recipe to Paprika App

file format:
    1. export recipe to json
    2. compress file as gz: naming convention: a_recipe_name.paprikarecipe (Singular)
    3. zip this file as some_recipes.paprikarecipes (Plural!)
"""

import base64
import gzip
import hashlib
import json
import logging
import os
import uuid
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from datetime import datetime
from pathlib import Path, PurePath
from typing import Any

import httpx

from kptncook.config import get_settings
from kptncook.durability import fsync_directory
from kptncook.exporter_utils import (
    BatchExportError,
    BudgetedWriter,
    ExportBudget,
    ExportLimitError,
    ExportPublicationUncertain,
    validate_export_batch_size,
    asciify_string,
    bounded_export_filename,
    get_cover,
    format_quantity,
    ingredient_name,
    get_step_text,
    move_to_free_target,
    write_zip,
    validate_export_id,
)
from kptncook.image_download import download_image
from kptncook.ingredient_groups import iter_ingredient_groups
from kptncook.models import (
    Image,
    Ingredient,
    Recipe,
    localized_fallback,
    scale_quantity,
)
from kptncook.terminal_output import escape_controls

logger = logging.getLogger(__name__)

# Fixed namespace so a KptnCook recipe always maps to the same Paprika UID,
# letting Paprika recognise re-imports of the same recipe.
PAPRIKA_UID_NAMESPACE = uuid.UUID("6f0c2f64-5a7e-4f43-9a55-6b7074636f6b")


def paprika_uid(oid: str, purpose: str = "recipe") -> str:
    """Return the uppercase UUID Paprika expects, derived from a KptnCook OID.

    Paprika 4 refuses to import recipes whose ``uid`` is not a UUID, such as
    the 24-hex KptnCook OID.
    """
    name = oid if purpose == "recipe" else f"{oid}:{purpose}"
    return str(uuid.uuid5(PAPRIKA_UID_NAMESPACE, name)).upper()


# Suffixes kept for photo names; anything else (no suffix, a lone dot, which
# PurePath.suffix reports as "." from Python 3.14 on, or an unknown suffix)
# falls back to .jpg, so photo names and hashes do not vary by Python version.
PHOTO_SUFFIXES = frozenset({".jpg", ".jpeg", ".png", ".webp", ".gif"})


def _photo_suffix(cover_filename: str | None) -> str:
    suffix = PurePath(cover_filename or "").suffix.lower()
    return suffix if suffix in PHOTO_SUFFIXES else ".jpg"


def _sha256_upper(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest().upper()


def _content_hash(document: dict[str, Any]) -> str:
    content = {
        key: value
        for key, value in document.items()
        # created is the export time, not recipe content.
        if key not in ("hash", "created", "photo_data", "photos")
    }
    return _sha256_upper(json.dumps(content, sort_keys=True).encode("utf-8"))


def _is_temporary_failure(exc: httpx.HTTPError) -> bool:
    """Whether the same download may succeed later (network or server fault).

    Refused images (missing, too large, disallowed host, ...) stay refused.
    """
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        return status >= 500 or status in (408, 429)
    return isinstance(exc, httpx.TransportError)


class GeneratedData:
    def __init__(self, cover_filename: str | None, cover_img: str | None, dtnow: str):
        self.cover_filename = cover_filename
        self.cover_img = cover_img
        self.dtnow = dtnow


class PaprikaExporter:
    def __init__(self, *, full_size_photos: bool = False) -> None:
        # Paprika shrinks photo_data to a thumbnail on import and keeps full
        # resolution only for images in photos/photo_large. Shipping the cover
        # there as well doubles the image output counted against the export
        # budget, so it is opt-in.
        self.full_size_photos = full_size_photos
        # Recipes exported without their cover by this exporter although a later
        # download may succeed.
        self.retryable_cover_ids: set[str] = set()

    def export(self, recipes: list[Recipe]) -> str:
        unique = self._admit_batch(recipes)
        filename = self.get_export_filename(export_data=unique, recipes=recipes)
        budget = ExportBudget(combined_archive=True)
        index = -1
        failed_recipe_id = "archive"
        try:
            with self._staging_directory() as tmp_dir:
                entries = []
                for index, (identifier, recipe) in enumerate(unique.items()):
                    failed_recipe_id = identifier
                    entries.append(
                        self._stage_member(tmp_dir, identifier, recipe, budget)
                    )
                failed_recipe_id = "archive"
                # never overwrite an existing export; pick a free name instead
                disambiguator = recipes[0].id.oid if len(unique) == 1 else None
                target = self._publish_archive(
                    tmp_dir, entries, filename, disambiguator, budget
                )
        except (ExportLimitError, ExportPublicationUncertain) as exc:
            # Paprika publishes one archive: staged recipes are not receipts.
            raise BatchExportError(
                (),
                failed_recipe_id,
                len(unique) - index - 1,
                exc,
                unpublished_count=len(unique),
            ) from exc
        return target.name

    def export_per_recipe(
        self,
        recipes: list[Recipe],
        *,
        on_published: Callable[[str], None] | None = None,
    ) -> list[str]:
        """Publish one single-recipe archive per recipe, in order.

        Names follow the single-recipe export. ``on_published`` runs with the
        recipe ID after each archive is published; its failure stops the batch
        and the published archive stays a completed receipt.
        """
        unique = self._admit_batch(recipes)
        published: list[Path] = []
        for index, (identifier, recipe) in enumerate(unique.items()):
            remaining = len(unique) - index - 1
            budget = ExportBudget()
            try:
                with self._staging_directory() as tmp_dir:
                    entry = self._stage_member(tmp_dir, identifier, recipe, budget)
                    target = self._publish_archive(
                        tmp_dir,
                        [entry],
                        self.get_export_filename(
                            export_data={identifier: recipe}, recipes=[recipe]
                        ),
                        identifier,
                        budget,
                    )
            except Exception as exc:
                raise BatchExportError(published, identifier, remaining, exc) from exc
            published.append(target)
            if on_published is not None:
                try:
                    on_published(identifier)
                except Exception as exc:
                    raise BatchExportError(
                        published,
                        identifier,
                        remaining,
                        exc,
                        unpublished_count=remaining,
                    ) from exc
        return [path.name for path in published]

    def _admit_batch(self, recipes: list[Recipe]) -> dict[str, Recipe]:
        validate_export_batch_size(len(recipes))
        for recipe in recipes:
            recipe.validate_scaled_quantities()
            validate_export_id(recipe.id.oid)
        # Retain only recipe references, with the same last-identity-wins policy
        # as get_export_data; serialized covers/JSON live for one recipe only.
        return {recipe.id.oid: recipe for recipe in recipes}

    @contextmanager
    def _staging_directory(self) -> Iterator[Path]:
        scratch = tempfile.TemporaryDirectory()
        try:
            yield Path(scratch.name)
        finally:
            try:
                scratch.cleanup()
            except OSError:
                with suppress(Exception):
                    logger.warning(
                        "Could not clean up Paprika staging directory %s", scratch.name
                    )

    def _stage_member(
        self, tmp_dir: Path, identifier: str, recipe: Recipe, budget: ExportBudget
    ) -> tuple[str, Path]:
        path = tmp_dir / f"recipe_{identifier}.paprikarecipe"
        data = self.get_recipe_as_json_string(recipe, budget=budget).encode("utf-8")
        budget.charge_output(len(data))
        with path.open("wb") as output:
            with gzip.GzipFile(
                filename=str(path),
                mode="wb",
                fileobj=BudgetedWriter(output, budget),
            ) as compressed:
                compressed.write(data)
        return path.name, path

    def _publish_archive(
        self,
        tmp_dir: Path,
        entries: list[tuple[str, Path]],
        filename: str,
        disambiguator: str | None,
        budget: ExportBudget,
    ) -> Path:
        filename_full_path = tmp_dir / filename
        write_zip(filename_full_path, entries, budget=budget)
        return move_to_free_target(
            source=filename_full_path,
            directory=Path.cwd(),
            stem=Path(filename).stem,
            extension=Path(filename).suffix,
            disambiguator=disambiguator,
            budget=budget,
        )

    def get_export_filename(
        self, export_data: dict[str, Any], recipes: list[Recipe]
    ) -> str:
        if len(export_data) == 1:
            return bounded_export_filename(
                asciify_string(
                    s=localized_fallback(
                        recipes[0].localized_title,
                        language=get_settings().kptncook_lang,
                    )
                    or "recipe"
                ),
                ".paprikarecipes",
            )
        else:
            return "allrecipes.paprikarecipes"

    def get_generated_data(
        self, recipe: Recipe, *, budget: ExportBudget | None = None
    ) -> GeneratedData:
        """Just to make testing easier and only have one method to mock in tests."""
        cover_filename, cover_img = self.get_cover_img_as_base64_string(
            recipe=recipe, budget=budget
        )
        dtnow = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        return GeneratedData(cover_filename, cover_img, dtnow)

    def get_recipe_as_json_string(
        self, recipe: Recipe, *, budget: ExportBudget | None = None
    ) -> str:
        recipe.validate_scaled_quantities()
        generated = (
            self.get_generated_data(recipe=recipe, budget=budget)
            if budget
            else self.get_generated_data(recipe=recipe)
        )
        photo_bytes = (
            base64.b64decode(generated.cover_img) if generated.cover_img else b""
        )
        photo_hash = _sha256_upper(photo_bytes) if photo_bytes else ""
        photo_suffix = _photo_suffix(generated.cover_filename)
        large_name = (
            f"{paprika_uid(recipe.id.oid, 'large')}{photo_suffix}"
            if photo_bytes and self.full_size_photos
            else None
        )
        photos = (
            [
                {
                    "name": "1",
                    "filename": large_name,
                    "hash": photo_hash,
                    "data": generated.cover_img,
                }
            ]
            if large_name
            else []
        )
        document = {
            "uid": paprika_uid(recipe.id.oid),
            "name": localized_fallback(
                recipe.localized_title, language=get_settings().kptncook_lang
            )
            or "",
            "directions": "".join(
                (get_step_text(step, language=get_settings().kptncook_lang) or "")
                + "\n"
                for step in recipe.steps
            ),
            "servings": str(recipe.servings),
            "rating": 0,
            "difficulty": "",
            "ingredients": self.get_ingredients_text(
                recipe.ingredients, servings=recipe.servings
            ),
            "notes": "",
            "description": "",
            "created": generated.dtnow,
            "image_url": "",
            "total_time": "",
            "cook_time": ""
            if recipe.cooking_time is None
            else str(recipe.cooking_time),
            "prep_time": str(recipe.preparation_time),
            "source": "Kptncook",
            "source_url": "",
            "hash": "",
            # Paprika 4 rejects a photo whose photo_hash is not the uppercase
            # SHA-256 of the image bytes; photo names are UUID-based like its own.
            "photo_hash": photo_hash,
            "photos": photos,
            "photo": f"{paprika_uid(recipe.id.oid, 'cover')}{photo_suffix}"
            if photo_bytes
            else "",
            "nutritional_info": "".join(
                f"{nutrient}: {amount}\n"
                for nutrient, amount in recipe.recipe_nutrition
            ),
            "photo_data": generated.cover_img or "",
            "photo_large": large_name,
            "categories": ["Kptncook"],
        }
        document["hash"] = _content_hash(document)
        return json.dumps(document, ensure_ascii=False)

    def get_ingredients_text(
        self, ingredients: list[Ingredient], servings: int = 1
    ) -> str:
        lines = []
        for group_label, group_ingredients in iter_ingredient_groups(ingredients):
            if group_label:
                lines.append(f"{group_label}:")
            for ingredient in group_ingredients:
                line = self.format_ingredient_line(ingredient, servings)
                if line:
                    lines.append(line)
        if not lines:
            return ""
        return "\n".join(lines) + "\n"

    def format_ingredient_line(self, ingredient: Ingredient, servings: int = 1) -> str:
        parts: list[str] = []
        quantity = scale_quantity(ingredient.quantity, servings)
        if quantity:
            parts.append(format_quantity(quantity))
        if ingredient.measure:
            parts.append(ingredient.measure)
        name = ingredient_name(ingredient.ingredient, get_settings().kptncook_lang)
        if name:
            parts.append(name)
        return " ".join(part for part in parts if part).strip()

    def get_export_data(self, recipes: list[Recipe]) -> dict[str, str]:
        for recipe in recipes:
            recipe.validate_scaled_quantities()
            validate_export_id(recipe.id.oid)
        return {
            str(recipe.id.oid): self.get_recipe_as_json_string(recipe)
            for recipe in recipes
        }

    def save_recipes(
        self, export_data: dict[str, Any], filename: str, directory: str
    ) -> str:
        for identifier in export_data:
            validate_export_id(identifier)

        filename_full_path = os.path.join(directory, filename)
        archive_target = Path(filename_full_path)
        sidecar_directory = Path(directory)
        # Each staging directory shares a filesystem with its final targets.
        with (
            tempfile.TemporaryDirectory(dir=sidecar_directory) as member_dir,
            tempfile.TemporaryDirectory(dir=archive_target.parent) as archive_dir,
        ):
            entries = []
            for index, (identifier, recipe_as_json) in enumerate(export_data.items()):
                name = f"recipe_{identifier}.paprikarecipe"
                member = Path(member_dir) / str(index)
                with member.open("wb") as staged:
                    with gzip.GzipFile(
                        filename=name, mode="wb", fileobj=staged
                    ) as compressed:
                        compressed.write(recipe_as_json.encode("utf-8"))
                    staged.flush()
                    os.fsync(staged.fileno())
                entries.append((name, member))

            archive = Path(archive_dir) / "archive.zip"
            write_zip(archive, entries)
            with archive.open("rb") as staged:
                os.fsync(staged.fileno())

            for name, member in entries:
                member.replace(sidecar_directory / name)
            archive.replace(archive_target)
            try:
                fsync_directory(archive_target.parent)
                if entries and sidecar_directory != archive_target.parent:
                    fsync_directory(sidecar_directory)
            except BaseException as exc:
                raise ExportPublicationUncertain(archive_target) from exc
        return filename_full_path

    def get_cover_img_as_base64_string(
        self, recipe: Recipe, *, budget: ExportBudget | None = None
    ) -> tuple[str | None, str | None]:
        cover = get_cover(image_list=recipe.image_list)
        if cover is None:
            return None, None
        cover_url = recipe.get_image_url(api_key=get_settings().kptncook_api_key)
        if not isinstance(cover_url, str):
            return None, None
        try:
            image_bytes = download_image(cover_url, budget=budget)
        except (httpx.HTTPStatusError, httpx.RequestError) as exc:
            title = escape_controls(
                localized_fallback(
                    recipe.localized_title, language=get_settings().kptncook_lang
                )
                or "kptncook-recipe"
            )
            if _is_temporary_failure(exc):
                self.retryable_cover_ids.add(recipe.id.oid)
            if not isinstance(exc, httpx.HTTPStatusError):
                logger.warning(
                    'Skipping cover image for "%s": download failed or exceeded limits',
                    title,
                )
            elif exc.response.status_code == 404:
                logger.warning('Cover image for "%s" not found online any more.', title)
            else:
                logger.error(
                    'HTTP error while fetching cover image for "%s" (%s)',
                    title,
                    exc.response.status_code,
                )
            return None, None
        return cover.name, base64.b64encode(image_bytes).decode("utf-8")

    def asciify_string(self, s: str) -> str:
        return asciify_string(s)

    def get_cover(self, image_list: list[Image] | None) -> Image | None:
        if not isinstance(image_list, list):
            raise ValueError("Parameter image_list must be a list")
        return get_cover(image_list)
