"""Step images inside Mealie's instruction texts, and the proof they were stored."""

from collections import Counter
from html import escape
from html.parser import HTMLParser
from typing import Any
from urllib.parse import quote

from .mealie_models import RecipeStep


def step_image_src(recipe_uuid: object, image_name: str) -> str:
    components = [str(recipe_uuid), image_name]
    if any(component in ("", ".", "..") for component in components):
        raise ValueError("Invalid Mealie media path component")
    recipe_path, image_path = (quote(component, safe="") for component in components)
    return f"/api/media/recipes/{recipe_path}/assets/{image_path}"


def step_text_with_image(recipe_uuid: object, text: str, image_name: str) -> str:
    media_url = escape(step_image_src(recipe_uuid, image_name), quote=True)
    return f'{text} <img src="{media_url}" height="100%" width="100%"/>'


def recipe_instructions(payload: dict[str, Any]) -> Any:
    """The unvalidated steps of a recipe response, in either spelling."""
    return payload.get("recipeInstructions", payload.get("recipe_instructions", []))


def steps_match_source(steps: Any, source_steps: list[RecipeStep]) -> bool:
    """Whether the imported steps are the source steps, each with its own text."""
    source_texts = [step.text for step in source_steps]
    return (
        isinstance(steps, list)
        and len(steps) == len(source_steps)
        and all(
            isinstance(step, dict) and isinstance(step.get("text"), str)
            for step in steps
        )
        and [step["text"] for step in steps] == source_texts
        and len(set(source_texts)) == len(source_texts)
    )


class _StepImageReferences(HTMLParser):
    def __init__(self, src: str) -> None:
        super().__init__()
        self.src = src
        self.count = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "img" and [value for key, value in attrs if key == "src"] == [
            self.src
        ]:
            self.count += 1


def _step_image_reference_count(text: str, src: str) -> int:
    parser = _StepImageReferences(src)
    parser.feed(text)
    parser.close()
    return parser.count


def step_images_acknowledged(
    updated: dict[str, Any],
    original: list[dict[str, Any]],
    expected: list[tuple[int, str]],
) -> bool:
    """Whether the PATCH response shows every new image in the step it was sent for."""
    steps = recipe_instructions(updated)
    if not isinstance(steps, list) or len(steps) != len(original):
        return False

    by_id: dict[str, list[dict[str, Any]]] = {}
    original_ids = Counter(
        step["id"] for step in original if isinstance(step.get("id"), str)
    )
    for step in steps:
        if not isinstance(step, dict) or not isinstance(step.get("text"), str):
            return False
        step_id = step.get("id")
        if isinstance(step_id, str):
            by_id.setdefault(step_id, []).append(step)

    for position, src in expected:
        before = original[position]
        step_id = before.get("id")
        if step_id is None:
            acknowledged = steps[position]
            received_id = acknowledged.get("id")
            if received_id is not None and (
                not isinstance(received_id, str)
                or received_id in original_ids
                or len(by_id[received_id]) != 1
            ):
                return False
        else:
            if not isinstance(step_id, str) or original_ids[step_id] != 1:
                return False
            matches = by_id.get(step_id, [])
            if len(matches) != 1:
                return False
            acknowledged = matches[0]
        if _step_image_reference_count(
            acknowledged["text"], src
        ) <= _step_image_reference_count(before["text"], src):
            return False
    return True
