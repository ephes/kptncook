"""Open Tandoor exports the way Tandoor's importer does."""

from collections.abc import Iterator
from contextlib import contextmanager
from io import BytesIO
from zipfile import ZipFile


@contextmanager
def open_tandoor_export(path) -> Iterator[ZipFile]:
    """Yield the recipe's own zip from inside the exported file.

    Tandoor treats every entry of an uploaded file as such a zip.
    """
    with ZipFile(path) as upload:
        assert upload.testzip() is None
        assert upload.namelist() == ["recipe.zip"]
        with ZipFile(BytesIO(upload.read("recipe.zip"))) as recipe_zip:
            assert recipe_zip.testzip() is None
            yield recipe_zip
