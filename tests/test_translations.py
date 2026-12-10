"""Checks on translations/*.json: structure matches en.json, and every message the code uses exists.

These run without Home Assistant, so translators can check a file with:
    scripts/test tests/test_translations.py
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

INTEGRATION = Path(__file__).parent.parent / "custom_components" / "viewsonic_projector"
TRANSLATIONS = INTEGRATION / "translations"
ENGLISH = json.loads((TRANSLATIONS / "en.json").read_text(encoding="utf-8"))
OTHER_LANGUAGES = sorted(p for p in TRANSLATIONS.glob("*.json") if p.name != "en.json")


def flatten(data: dict, prefix: str = "") -> dict[str, str]:
    """{"a": {"b": "text"}} -> {"a.b": "text"}"""
    flat: dict[str, str] = {}
    for key, value in data.items():
        path = f"{prefix}{key}"
        if isinstance(value, dict):
            flat.update(flatten(value, f"{path}."))
        else:
            flat[path] = value
    return flat


def placeholders(text: str) -> set[str]:
    return set(re.findall(r"\{(\w+)\}", text))


ENGLISH_FLAT = flatten(ENGLISH)


def test_english_values_are_text() -> None:
    for key, value in ENGLISH_FLAT.items():
        assert isinstance(value, str) and value.strip(), f"en.json: {key} must be non-empty text"


@pytest.mark.parametrize("path", OTHER_LANGUAGES, ids=lambda p: p.name)
def test_translation_matches_english(path: Path) -> None:
    """Every key must exist in en.json; values must be text with the same {placeholders}.

    Missing keys are allowed: Home Assistant shows the English text for them.
    """
    try:
        translated = flatten(json.loads(path.read_text(encoding="utf-8")))
    except json.JSONDecodeError as err:
        pytest.fail(f"{path.name} is not valid JSON: {err}")

    unknown = sorted(set(translated) - set(ENGLISH_FLAT))
    assert not unknown, f"{path.name} has keys that aren't in en.json (typo, or removed?): {unknown}"
    for key, value in translated.items():
        assert isinstance(value, str) and value.strip(), f"{path.name}: {key} must be non-empty text"
        assert placeholders(value) == placeholders(ENGLISH_FLAT[key]), (
            f"{path.name}: {key} must keep the placeholders {sorted(placeholders(ENGLISH_FLAT[key]))}"
        )


def test_flow_messages_have_english_text() -> None:
    """Every error and abort reason the config/options flows can show has text in en.json."""
    source = (INTEGRATION / "config_flow.py").read_text(encoding="utf-8")
    errors = set(re.findall(r'errors\[[^\]]+\]\s*=\s*"(\w+)"', source))
    aborts = set(re.findall(r'reason="(\w+)"', source)) | {"already_configured"}  # from _abort_if_unique_id_configured
    assert errors and aborts
    for error in errors:
        assert error in ENGLISH["config"]["error"] or error in ENGLISH["options"]["error"], error
    for reason in aborts:
        assert reason in ENGLISH["config"]["abort"], reason


def test_entity_translation_keys_have_text() -> None:
    """Every _attr_translation_key used for a name has a name in en.json (icons-only keys excepted)."""
    icons = json.loads((INTEGRATION / "icons.json").read_text(encoding="utf-8"))["entity"]
    for module in INTEGRATION.glob("*.py"):
        platform = module.stem
        for key in re.findall(r'_attr_translation_key = "(\w+)"', module.read_text(encoding="utf-8")):
            named = key in ENGLISH["entity"].get(platform, {})
            icon_only = key in icons.get(platform, {})
            assert named or icon_only, f"{module.name}: translation key '{key}' has no text or icon"
