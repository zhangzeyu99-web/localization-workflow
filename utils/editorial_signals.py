"""Advisory comparisons inside the existing passes, not a second decision engine."""

from __future__ import annotations

import re

from utils.quantity_guard import visible_text
from utils.ui_fit_risk import fit_risk


# Ask what a player would infer. These are questions, not extra source facts.
_READINGS = tuple((re.compile(pattern), question) for pattern, question in (
    (r"集中|累计|累积|同一|同时|叠加", "scope: same object, cumulative or simultaneous?"),
    (r"消耗|兑换|返还|退回|找回|领取.{0,10}任务", "direction: what is spent, received or restored?"),
    (r"限购|每(?:次|日|天|周|月|单|轮|赛季|个?账[户号])|首次|剩余次数", "reset: when and for which unit does this apply?"),
    (r"资格|概率|机会|必得|未拥有|以下之一|随机", "promise: eligibility, chance, choice or guarantee?"),
    (r"放弃|取消|失去|损失|不可撤", "consequence: what exactly is lost or irreversible?"),
    (r"解锁|可选|无需|不要求|必须|任意|任何|用完", "gate: optional, unlocked, required, or exhausted?"),
    (r"半价|折扣|立即|即刻|延迟", "offer: exact cost and time of fulfilment?"),
    (r"受到.{0,8}伤害|造成.{0,8}伤害", "combat: who deals or takes the damage?"),
))
_PADDED = re.compile(
    r"\b(?:in order to|brand[- ]new|you (?:will (?:be able to|have the opportunity to)|are able to)|"
    r"(?:se )?pueden? ser|se pueden? (?:intercambiar|canjear)|il est possible de|é possível|"
    r"tempo restante|a fim de|um die möglichkeit zu haben)\b|"
    r"\b(?:wurden?|wird)\b.{1,52}\b(?:wurden?|wird)\b|"
    r"\b(?:ahora|maintenant|now)\b.{0,6}\b(?:antes|avant|before)\b|"
    r"\bal azar\b.{0,64}\baleatori[ao]s?\b", re.I
)
_WORD = re.compile(r"[^\W\d_]{5,}", re.UNICODE)


def player_checks(source: str, role: str) -> list[str]:
    if role not in {"general", "control", "counter", "rule", "commerce", "notice"}:
        return []
    return [question for pattern, question in _READINGS if pattern.search(source)]


def compare_copy(source: str, target: str, lang: str, role: str, layout: str, *,
                 compact: bool, likely_ui: bool, gameplay: bool, include_layout_watch: bool = False) -> list[str]:
    """Look for reading friction even when a string is below a hard length budget."""
    if not target or role == "notice" or not (
            compact or likely_ui or gameplay or role in {"rule", "commerce", "title"}):
        return []
    fit_role = role
    if role == "title" and compact:
        fit_role = "name"
    elif role == "general" and likely_ui and not gameplay:
        fit_role = "control"
    issues = fit_risk(source, target, lang, fit_role, layout) if compact or likely_ui else []
    text = visible_text(target)
    # A wide, intact label may be the shortest natural translation. Keep
    # layout estimates in local QA, not in the model's rewrite comparisons.
    if (not include_layout_watch and issues and set(issues) <= {"ui_wide", "ui_unbreakable"}
            and lang.lower().replace("_", "-").split("-")[0] not in {"zh", "ja", "ko", "th", "lo", "my", "km"}):
        words = re.findall(r"[^\W\d_]+", text)
        if len(words) == 1 or (layout == "unknown" and len(words) == 2 and len(text.strip()) <= 20):
            issues.clear()
    # A complete label ("Tempo restante: {0}") is not removable filler.
    padded = _PADDED.search(text)
    if padded and re.search(r"[^\W\d_]", re.sub(r"%[sd]", "", text[:padded.start()] + text[padded.end():])):
        issues.append("compare_direct")
    if 36 <= len(text) <= 220 and "\n" not in text and r"\n" not in text:
        words = [word.rstrip("s") if lang.lower() in {"en", "fr", "es", "pt"} else word
                 for word in _WORD.findall(text.casefold())]
        if len(words) != len(set(words)):
            issues.append("compare_repetition")
    return issues


def comparison_guide(rows: list[dict]) -> str:
    guide = ""
    if any(row.get("player_checks") for row in rows):
        guide += (" Read back player_checks from the target as a player before deciding. Compare to the"
                  " source; preserve ambiguity if unresolved. Do not introduce new rules or explanations.")
    if any(row.get("fit_checks") or row.get("layout") for row in rows):
        guide += (" For compare_* check for redundant wording even below budget. ui_* are pressure"
                  " estimates, not measured overflow or a reason by themselves to change a good short draft."
                  " Test long variable values. fixed: work within the slot;"
                  " unknown: assume no UI changes; flexible: natural wording can take room. Never invent"
                  " wrapping or remove a referent without explicit same-screen evidence. A wide single word"
                  " may already be ideal; do not invent abbreviations. Retain useful repeats,"
                  " and keep the draft if shortening loses clarity or meaning.")
    return guide
