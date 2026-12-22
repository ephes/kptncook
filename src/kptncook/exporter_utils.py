"""Texts and names that every export format derives from a recipe the same way."""

import re
from decimal import Decimal
from html import escape
from urllib.parse import quote

from unidecode import unidecode

# ``X as X`` marks names that library callers import from this module.
from kptncook.export_publication import (
    MAX_ARCHIVE_ASSET_BYTES as MAX_ARCHIVE_ASSET_BYTES,
    MAX_ARCHIVE_OUTPUT_BYTES as MAX_ARCHIVE_OUTPUT_BYTES,
    MAX_EXPORT_FILENAME_BYTES as MAX_EXPORT_FILENAME_BYTES,
    MAX_RANDOM_EXPORT_ATTEMPTS as MAX_RANDOM_EXPORT_ATTEMPTS,
    MAX_RECIPE_ASSET_BYTES as MAX_RECIPE_ASSET_BYTES,
    MAX_RECIPE_OUTPUT_BYTES as MAX_RECIPE_OUTPUT_BYTES,
    MAX_SEQUENTIAL_EXPORT_ATTEMPTS as MAX_SEQUENTIAL_EXPORT_ATTEMPTS,
    BatchExportError as BatchExportError,
    BudgetedWriter as BudgetedWriter,
    ExportBudget as ExportBudget,
    ExportLimitError as ExportLimitError,
    ExportPublicationUncertain as ExportPublicationUncertain,
    ZipContent as ZipContent,
    bounded_export_filename as bounded_export_filename,
    move_to_free_target as move_to_free_target,
    validate_export_batch_size as validate_export_batch_size,
    validate_export_id as validate_export_id,
    write_zip as write_zip,
)
from kptncook.models import (
    Image,
    Ingredient,
    IngredientDetails,
    Recipe,
    RecipeStep,
    StepIngredientDetails,
    StepTimer,
    localized_fallback,
    normalize_language,
    scale_quantity,
)
from kptncook.recipe_admission import MAX_RECIPES as MAX_RECIPES

TIMER_PLACEHOLDER = "<timer>"
TIMER_PLACEHOLDER_PATTERN = re.compile(
    rf"{re.escape(TIMER_PLACEHOLDER)}(?P<punct>[.!?])?"
)
TIMER_MARKUP_PATTERN = re.compile(
    rf"{re.escape(escape(TIMER_PLACEHOLDER))}(?P<punct>[.!?])?"
)
# Markdown/HTML-rendered targets would treat a bare ``<timer>`` as an unknown
# tag and hide it; a code span keeps the unresolved marker visible.
UNRESOLVED_TIMER_MARKUP = f"`{TIMER_PLACEHOLDER}`"


def format_timer(timer: StepTimer) -> str:
    """Convert timer to human-readable German string (e.g. '15 Min.', '30–40 Min.')."""
    if timer.min_or_exact is not None and timer.max is not None:
        return f"{timer.min_or_exact}–{timer.max} Min."
    if timer.min_or_exact is not None:
        return f"{timer.min_or_exact} Min."
    if timer.max is not None:
        return f"bis zu {timer.max} Min."
    return ""


def expand_timer_placeholders(
    text: str, timers: list[StepTimer] | None, *, markup: bool = False
) -> str:
    """Expand timers by position, preserving unresolved text and punctuation.

    With ``markup=True`` (Markdown/HTML-rendered targets) an unresolved
    placeholder is emitted as a code span so renderers keep it visible.
    Source HTML metacharacters are escaped before trusted timer insertion.
    """
    if not text:
        return text
    timers = timers or []
    unresolved = UNRESOLVED_TIMER_MARKUP if markup else TIMER_PLACEHOLDER
    if not timers and not markup:
        return text
    timer_index = [0]

    def replacer(match: re.Match[str]) -> str:
        idx = timer_index[0]
        timer_index[0] += 1
        punctuation = match.group("punct") or ""
        timer_text = format_timer(timers[idx]) if idx < len(timers) else ""
        if not timer_text:
            return f"{unresolved}{punctuation}"
        if punctuation == "." and timer_text.endswith("."):
            timer_text = timer_text[:-1]
        return f"{timer_text}{punctuation}"

    if markup:
        return TIMER_MARKUP_PATTERN.sub(replacer, escape(text, quote=False))
    return TIMER_PLACEHOLDER_PATTERN.sub(replacer, text)


def get_step_text(
    step: RecipeStep, language: str = "de", *, markup: bool = False
) -> str:
    """Get localized step text with timer placeholders expanded."""
    raw = localized_fallback(step.title, language) or ""
    return expand_timer_placeholders(raw, step.timers or [], markup=markup)


def format_quantity(quantity: float) -> str:
    """Keep every admitted decimal place without binary noise or exponents."""
    text = format(Decimal(str(quantity)), "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def ingredient_name(
    details: IngredientDetails | StepIngredientDetails | None, language: str = "de"
) -> str | None:
    """Resolve nonempty food titles with the same precedence in every exporter."""
    if details is not None:
        for candidate in (
            details.uncountable_title,
            details.localized_title,
            details.number_title,
        ):
            title = localized_fallback(candidate, language=language)
            if title:
                return title
    return None


# KptnCook names the units of metric amounts in German only. The translations
# follow its own US units. Those fields are not read directly: they belong to
# other amounts and sometimes name a different unit.
ENGLISH_UNITS = {
    "Beutel": "bag(s)",
    "Blätter": "leaves",
    "Bund": "bunch(es)",
    "EL": "tbsp",
    "Knolle(n)": "bulb(s)",
    "Prise(n)": "pinch(es)",
    "Päckchen": "package(s)",
    "Scheibe(n)": "slice(s)",
    "Stange(n)": "stalk(s)",
    "Stück(e)": "piece(s)",
    "TL": "tsp",
    "Tasse(n)": "cup(s)",
    "Würfel": "cube(s)",
    "Zehe(n)": "clove(s)",
    "Zweig(e)": "sprig(s)",
}


def unit_name(measure: str, language: str = "de") -> str:
    """The unit in English output; other languages and units stay unchanged."""
    if normalize_language(language) != "en":
        return measure
    return ENGLISH_UNITS.get(measure, measure)


def format_ingredient_line(
    ingredient: Ingredient, servings: int, language: str = "de"
) -> str:
    """Quantity, unit and name as one line; absent parts are left out."""
    quantity = scale_quantity(ingredient.quantity, servings)
    parts = (
        format_quantity(quantity) if quantity else None,
        unit_name(ingredient.measure, language) if ingredient.measure else None,
        ingredient_name(ingredient.ingredient, language),
    )
    return " ".join(part for part in parts if part).strip()


def asciify_string(s: str) -> str:
    s = unidecode(s)
    s = re.sub(r"[^\w\s]", "_", s)
    s = re.sub(r"\s+", "_", s)
    return s


def get_cover(image_list: list[Image] | None) -> Image | None:
    if not isinstance(image_list, list):
        return None
    covers = [image for image in image_list if image.type == "cover"]
    if len(covers) != 1:
        return None
    return covers[0]


def replace_timers_in_step(step, text: str) -> str:
    """Replace ``<timer>`` placeholders in ``text`` with the step's timers.

    Timers are consumed in order, retaining exact, max-only and ranged minutes. A
    placeholder with no remaining or no usable timer becomes a visible Markdown
    code span. The original ``step.timers`` list is not mutated.
    """
    timer_iter = iter(getattr(step, "timers", None) or [])

    def repl(match: re.Match[str]) -> str:
        timer = next(timer_iter, None)
        if timer is None:
            return UNRESOLVED_TIMER_MARKUP
        if timer.min_or_exact is not None and timer.max is not None:
            return f"{timer.min_or_exact}–{timer.max}m"
        if timer.min_or_exact is not None:
            return f"{timer.min_or_exact}m"
        if timer.max is not None:
            return f"≤{timer.max}m"
        return UNRESOLVED_TIMER_MARKUP

    return re.sub(re.escape(escape(TIMER_PLACEHOLDER)), repl, escape(text, quote=False))


def recipe_source_segment(recipe: Recipe) -> str:
    return quote(recipe.uid or recipe.id.oid, safe="")
