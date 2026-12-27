"""Advisory compact-copy comparisons, not pixel measurements or release limits."""
from __future__ import annotations

import re
import unicodedata as ud
from html import unescape

from utils.structured_text_template import tokenize_template
from utils.text_normalize import (
    GENERIC_BBCODE_TAG_PATTERN, SQUARE_PLACEHOLDER_PATTERN, _replace_rich_text_macros, normalize_escapes,
)


# Rough em headroom for very short sources. Longer labels scale with source content.
_FLOOR = {"badge": 3.5, "control": 5.0, "counter": 7.0, "name": 7.0}
_BREAK = re.compile(r"\r\n?|\\r\\n|\\[nr]|\u2028|\u2029")
_VALUE = re.compile(r"\$?\{[^{}\n]+\}|<@\d+>|##\d+|%(?:\d+\$)?\d*(?:\.\d+)?[sdifu]")
_TEXT_VALUE = re.compile(r"%.*s$|name|player|user|guild", re.I)
_WRAP = re.compile(r"[ \t/\-\u00ad\u200b\u2010]|[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7a3]")
_PICTOGRAPH = r"[\u2600-\u27bf\U0001f300-\U0001faff][\ufe0f\U0001f3fb-\U0001f3ff]*"
_JOINED_ICON = re.compile(_PICTOGRAPH + r"(?:\u200d" + _PICTOGRAPH + r")+")


def _visible(text: str) -> list[str]:
    text = normalize_escapes(text)
    try:
        parts = tokenize_template(text)
    except ValueError:
        pass  # Incomplete markup belongs to structural QA; keep it visible here.
    else:
        visible = []
        for part in parts:
            if part.kind == "text" or part.value.startswith("<@"):
                visible.append(part.value)
            elif re.match(r"<br\b", part.value, re.I):
                visible.append("\n")
            elif re.match(r"<(?:sprite|img|icon)\b", part.value, re.I):
                visible.append("\u3000")  # Inline image: one wide advance.
        text = "".join(visible)
    if "#{" in text or "#L{" in text:
        text = _replace_rich_text_macros(text)
    text = GENERIC_BBCODE_TAG_PATTERN.sub("", text)
    text = SQUARE_PLACEHOLDER_PATTERN.sub("{0}", text)
    text = _JOINED_ICON.sub("\u3000", ud.normalize("NFC", unescape(text)))
    return _BREAK.sub("\n", text).split("\n")


def _advance(c: str) -> float:
    if ud.category(c) in {"Mn", "Me", "Cf"} or "\U0001f3fb" <= c <= "\U0001f3ff":
        return 0.0
    if ud.east_asian_width(c) in "WF":
        return 1.0
    c = ud.normalize("NFD", c)[0]  # Accented narrow letters retain their base advance.
    if c.isspace() or c in "ilIj!|.,:;'":
        return 0.27
    if c in "MWmw@%":
        return 0.88
    if c in "-/()[]ft":
        return 0.37
    return 0.66 if c.isupper() else 0.55


def _width(text: str) -> float:
    return sum(map(_advance, text))


def _long_value(match: re.Match) -> str:
    # Stress examples, not assertions about a game's maximum name or count.
    return "x" * 12 if _TEXT_VALUE.search(match[0]) else "8888"


def measured_sample(text: str, substitutions: list) -> str:
    """Reconstruct a declared single-line control; never substitute the heuristic widths here."""
    from utils.large_text_multilingual_gate import automatic_protected_tokens

    values = iter(substitutions)
    indexed = {}

    def replace(match):
        token = match[0]
        sample = next(values, None)
        if (not isinstance(sample, list) or len(sample) != 2 or sample[0] != token
                or not isinstance(sample[1], str) or not sample[1].strip()):
            raise ValueError("Invalid project memory: missing or reordered longest value")
        value = sample[1]
        if not token.startswith("%") or "$" in token:
            if indexed.setdefault(token, value) != value:
                raise ValueError("Invalid project memory: inconsistent repeated variable")
        return value

    pattern = re.compile(f"(?:{_VALUE.pattern})|(?:{SQUARE_PLACEHOLDER_PATTERN.pattern})")
    sample = pattern.sub(replace, text)
    if (list(values) or automatic_protected_tokens(sample) or _BREAK.search(sample) or "\n" in sample
            or re.search(r"&#(?:0*(?:10|13|8232|8233)|x0*(?:a|d|2028|2029));|&NewLine;", sample, re.I)
            or re.search(r"<[^>]+>", sample) or pattern.search(sample)):
        raise ValueError("Invalid project memory: unresolved or unsupported measured sample")
    return sample


def fit_risk(source: str, target: str, lang: str, role: str, layout: str = "unknown",
             *, stress_unknown: bool = False) -> list[str]:
    """Flag relative width, variable pressure, extra lines and wrap resistance.

    Use copy_role values. Only explicit fixed layout disambiguates a generic
    label or title. Flexible layouts and prose get no compact-copy heuristic.
    An empty result is not evidence of fit. Fonts, shaping, actual substitutions
    and locale-specific line breaking require a client check.
    """
    fixed = layout == "fixed"
    floor = _FLOOR.get(role, 7.0 if fixed and role in {"general", "title"} else 0)
    if not floor or layout == "flexible" or not source.strip() or not target.strip():
        return []

    src, dst = _visible(source), _visible(target)
    language = lang.lower().replace("_", "-").split("-")[0]
    # Count rendered information, not markup bytes or placeholder identifiers.
    # Dense CJK sources normally expand more when written in alphabetic scripts.
    def allowance(line: str) -> float:
        sample = _VALUE.sub("8", line)
        wide = sum(ud.east_asian_width(c) in "WF" for c in sample if c.isalpha())
        return 1.3 * _width(sample) + (0 if language in {"zh", "ja", "ko"} else 0.4 * wide)

    narrow = max(floor, max(map(allowance, src)))
    room = narrow * (1 if fixed else 1.25)
    risks = []
    if len(dst) > len(src):
        risks.append("ui_break")
    samples = [_VALUE.sub("8", line) for line in dst]
    widths = [_width(line) for line in samples]
    if max(widths) > room:
        risks.append("ui_wide")
    variable_widths = [_width(_VALUE.sub(_long_value, line))
                       for line, short in zip(dst, widths) if short <= room and _VALUE.search(line)]
    if any(size > room for size in variable_widths):
        risks.append("ui_variable")
    # A continuous Thai run is not evidence of a single unbreakable word.
    if language not in {"th", "lo", "km", "my"} and any(
        _width(word) > room for line in samples for word in _WRAP.split(line)
    ):
        risks.append("ui_unbreakable")
    if stress_unknown and layout == "unknown" and not risks and max(widths + variable_widths) > narrow:
        risks.append("ui_narrow")  # Only the pessimistic slot failed. Local QA, not a rewrite request.
    return risks
