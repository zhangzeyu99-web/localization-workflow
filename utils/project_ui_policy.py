"""Bind local, confirmed layout capabilities to input rows; never infer permissions."""

from __future__ import annotations

import json
from pathlib import Path

from openpyxl import load_workbook

from utils.language_config import SUPPORTED_TRANSLATION_LANGUAGES
from utils.localization_context import context_columns
from utils.localization_quality_policy import split_purpose
from utils.localization_tradeoffs import copy_role, is_compact_copy, possible_short_ui
from utils.name_word_policy import LEXICONS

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
                or set(data) - {"project", "default", "screens", "name_words"}
                or not isinstance(data.get("name_words", {}), dict)
                or data.get("default", "unknown") not in _LAYOUTS
                or not isinstance(data.get("screens", {}), dict)):
            raise ValueError(f"invalid UI policy or project binding: {path}")
        for screen, modes in data.get("screens", {}).items():
            if (not screen.strip() or screen.strip() != screen or not isinstance(modes, dict) or not modes
                    or any((lang != "*" and lang.lower() not in SUPPORTED_TRANSLATION_LANGUAGES)
                           or lang != lang.upper() or mode not in _LAYOUTS
                           for lang, mode in modes.items())):
                raise ValueError(f"invalid UI policy for screen {screen}: {path}")
        for purpose, limits in data.get("name_words", {}).items():
            if (split_purpose(purpose)[0] != purpose or copy_role({"text_type": purpose}) != "name"
                    or not isinstance(limits, dict) or not limits
                    or any(lang not in LEXICONS or type(limit) is not int or limit < 1
                           for lang, limit in limits.items())):
                raise ValueError(f"invalid name budget: {path}")
        return data
    return {}


def ordinary_screens(source: Path, frame) -> dict:
    """Pandas renames duplicate headers and substitutes Excel's cached formula results."""
    headers = [str(col).strip().lower() for col in frame.columns]
    col = context_columns(headers).get("screen")
    if col is None or source.suffix.lower() == ".xls":
        return {}
    if source.suffix.lower() == ".csv":
        if any(h.rpartition(".")[0] == headers[col] and h.rpartition(".")[2].isdigit() for h in headers):
            return {}
        return frame.iloc[:, col].to_dict()
    book = load_workbook(source, read_only=True, data_only=False)
    try:
        rows = book.worksheets[0].iter_rows(values_only=True)
        raw = [str(v or "").strip().lower() for v in next(rows, ())]
        if context_columns(raw).get("screen") != col:
            return {}
        return {i: row[col] for i, row in zip(frame.index, rows) if col < len(row)}
    finally:
        book.close()


def ordinary_ui_context(policy: dict, language: str, screen, purpose: str, source: str, source_mode: str) -> dict:
    """Bind explicit UI use to ordinary drafts, rechecks and cache entries."""
    context = {}
    if purpose:
        context["text_type"] = purpose
    return bind_layout(context, policy, [language], screen, source, source_mode)


def bind_layout(context, policy, languages, screen, source, source_mode):
    """Project < exact screen < screen and language. Only pass resolved enums to models."""
    hint = {"context": context, "cn": source, "source_mode": source_mode}
    if not (is_compact_copy(hint) or possible_short_ui(hint)):
        return context
    fields = context if isinstance(context, dict) else {"type": context}
    screen = screen.strip() if isinstance(screen, str) else fields.get("screen")
    if not isinstance(screen, str) or not screen or screen.startswith("="):
        screen = None
    else:
        context = fields = {**fields, "screen": screen}
    if not policy:
        return context
    if policy.get("name_words") and copy_role(hint) == "name":
        purpose = split_purpose(str(fields.get("text_type") or ""))[0]
        rules = policy["name_words"].get(purpose, {})
        limits = {lang.upper(): rules[lang.upper()] for lang in languages if lang.upper() in rules}
        if limits:
            context = fields = {**fields, "name_word_limits": {"translations": limits}}
    modes = policy.get("screens", {}).get(screen, {})
    default = modes.get("*", policy.get("default", "unknown"))
    layouts = {lang.upper(): modes.get(lang.upper(), default) for lang in languages}
    layouts = {lang: value for lang, value in layouts.items() if value != "unknown"}
    if not layouts:
        return context
    return {**fields, "ui_layouts": {"translations": layouts}}
