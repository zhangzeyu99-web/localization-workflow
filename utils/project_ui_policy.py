"""Bind local, confirmed layout capabilities to input rows; never infer permissions."""

from __future__ import annotations

import json
from pathlib import Path

from utils.language_config import SUPPORTED_TRANSLATION_LANGUAGES

_LAYOUTS = ("fixed", "flexible", "unknown")
_FILE = "localization_ui.json"


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate UI policy key: {key}")
        result[key] = value
    return result


def load_ui_policy(source: Path) -> dict:
    """Only the input folder, its project parent or the root above _work is in scope."""
    folder = Path(source).resolve().parent
    root = next((p.parent for p in folder.parents if p.name == "_work"), folder.parent)
    if folder.name == "_work":
        root = folder.parent
    for base in dict.fromkeys((folder, root)):
        path = base / _FILE
        if not path.is_file():
            continue
        data = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique)
        if (not isinstance(data, dict) or data.get("project") != base.name
                or set(data) - {"project", "default", "screens"}
                or data.get("default", "unknown") not in _LAYOUTS
                or not isinstance(data.get("screens", {}), dict)):
            raise ValueError(f"invalid UI policy or project binding: {path}")
        for screen, modes in data.get("screens", {}).items():
            if (not screen.strip() or screen.strip() != screen or not isinstance(modes, dict) or not modes
                    or any((lang != "*" and lang.lower() not in SUPPORTED_TRANSLATION_LANGUAGES)
                           or lang != lang.upper() or mode not in _LAYOUTS
                           for lang, mode in modes.items())):
                raise ValueError(f"invalid UI policy for screen {screen}: {path}")
        return data
    return {}


def bind_layout(context, policy, languages, screen=None):
    """Project < exact screen < screen and language. Only pass resolved enums to models."""
    if not policy:
        return context
    fields = context if isinstance(context, dict) else {"type": context}
    screen = screen.strip() if isinstance(screen, str) else fields.get("screen")
    if not isinstance(screen, str) or screen.startswith("="):
        screen = None
    modes = policy.get("screens", {}).get(screen, {})
    default = modes.get("*", policy.get("default", "unknown"))
    layouts = {lang.upper(): modes.get(lang.upper(), default) for lang in languages}
    layouts = {lang: value for lang, value in layouts.items() if value != "unknown"}
    if not layouts:
        return context
    return {**fields, "ui_layouts": {"translations": layouts}}
