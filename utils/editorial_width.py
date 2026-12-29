"""Optional offline comparison of two static labels. This is not device acceptance."""
from __future__ import annotations

from collections import Counter
from html import unescape
from pathlib import Path
import unicodedata

from utils.large_text_multilingual_gate import automatic_protected_tokens
from utils.ui_fit_risk import _VALUE


def _static_label(value):
    return (value.strip() and unescape(value) == value and not _VALUE.search(value)
            and not automatic_protected_tokens(value)
            and not any(mark in value for mark in ("<", ">", "{", "}", "[", "]", "\\", "&#", "\r", "\n", "\t", "\u2028", "\u2029")))


def local_font(path):
    """No font downloads or fallback substitution. Use a local file supplied for replay only."""
    try:
        from fontTools.ttLib import TTFont, TTLibError
        from PIL import ImageFont
    except ImportError as exc:
        raise RuntimeError("Font comparison needs Pillow and fontTools; omit --compare-font to skip it") from exc
    path = Path(path).resolve(strict=True)
    if path.suffix.lower() not in {".ttf", ".otf"} or not path.is_file():
        raise ValueError("expected a local TTF or OTF file")
    try:
        with TTFont(path, lazy=True) as face:
            glyphs = set(face.getBestCmap() or {})
        font = ImageFont.truetype(str(path), 16)
    except TTLibError as exc:
        raise ValueError("invalid font file") from exc
    if not glyphs:
        raise ValueError("font has no Unicode mapping")

    def measure(value):
        value = unicodedata.normalize("NFC", value)
        if not _static_label(value) or any(ord(ch) not in glyphs for ch in value):
            return None
        return font.getlength(value)

    return path.name, measure


def width_report(cases, face):
    name, measure = face
    totals = Counter()
    by_language = {}
    for case in cases.values():
        if not case.compact or not case.bound:
            continue
        language = case.group[1]
        bucket = by_language.setdefault(language, Counter())
        a, b = measure(case.draft), measure(case.local)
        for counts in (bucket, totals):
            if a is None or b is None:
                counts["skipped"] += 1
                continue
            counts["measured"] += 1
            counts["draft_px"] += a
            counts["local_px"] += b
            counts["wider" if b > a else "narrower" if b < a else "equal"] += 1
            counts["shorter_but_wider"] += int(b > a and len(case.local) < len(case.draft))
    return {"font": name, "px": 16, "scope": "static_compact_proxy_only", "device_fit": None,
            "totals": dict(totals), "by_language": {lang: dict(v) for lang, v in by_language.items()}}
