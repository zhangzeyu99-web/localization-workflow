"""Advisory comparisons inside the existing passes, not a second decision engine."""

from __future__ import annotations

import re

from utils.quantity_guard import visible_text
from utils.ui_fit_risk import fit_risk


# Ask what a player would infer. These are questions, not extra source facts.
_CONTINUITY = "continuity: which item or round does the next clause refer to?"
_READINGS = tuple((re.compile(pattern), question) for pattern, question in (
    (r"集中|累计|累积|累加|次数相加|同一|同时|叠加", "scope: same object, cumulative or simultaneous?"),
    (r"消耗|兑换|返还|退回|找回|领取.{0,10}任务", "direction: what is spent, received or restored?"),
    (r"限购|每(?:次|日|天|周|月|单|轮|赛季|个?账[户号])|首次|剩余次数", "reset: when and for which unit does this apply?"),
    (r"资格|概率|机会|必得|未拥有|以下之一|随机", "promise: eligibility, chance, choice or guarantee?"),
    (r"放弃|取消|失去|损失|不可撤", "consequence: what exactly is lost or irreversible?"),
    (r"解锁|可选|无需|不要求|必须|任意|任何|用完", "gate: optional, unlocked, required, or exhausted?"),
    (r"半价|折扣|立即|即刻|延迟", "offer: exact cost and time of fulfilment?"),
    (r"受到.{0,8}伤害|造成.{0,8}伤害", "combat: who deals or takes the damage?"),
    (r"(?:后|时)[，,。]\s*(?:本轮|本回合)|此后|届时|该格|其余|剩余(?:奖励|物品)|下(?:一)?轮",
     _CONTINUITY),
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
_DIRECT = {
    "en": re.compile(r"\b(?:awards? (?:a |the )?rewards?|a total of)\b", re.I),
    "pt": re.compile(r"\bpara (?:usar|utilizar) [^.!?;:\n]{1,42} para (?:trocar|resgatar|obter|receber)\b", re.I),
    "th": re.compile(r"ใหม่เอี่ยม"),
}
_LINKS = {
    "en": {"of", "the", "with"}, "fr": {"de", "du", "la", "des", "le", "les", "à"},
    "es": {"de", "del", "la", "las", "el", "los"}, "pt": {"de", "da", "do", "das", "dos"},
    "de": {"mit", "am", "im", "der", "des", "von"},
}


def _watch_only(source: str, text: str, locale: str, role: str, layout: str, issues: list[str]) -> bool:
    """A pressure signal stays in QA even when it does not warrant a rewrite comparison."""
    if locale in {"zh", "ja", "ko", "th", "lo", "my", "km"} or "ui_break" in issues:
        return False
    words = re.findall(r"[^\W\d_]+", text)
    if "ui_variable" in issues:
        # A numeric label is already compact. A long user name still needs a stress check.
        return (layout == "unknown" and len(words) <= 2 and
                bool(re.fullmatch(r"(?:关卡|等级|阶段|波次|层数|第)\s*(?:\{\d+\}|<@\d+>|%d)\s*"
                                  r"(?:完成|结束|开启|关|层|波|级)?", source.strip())))
    if len(words) == 1:
        return True
    if layout != "unknown":
        return False
    if len(words) <= 2 and len(text.strip()) <= 20:
        return True
    if len(words) == 3 and re.fullmatch(r"[IVX]{1,5}", words[-1]) and source.rstrip().endswith(words[-1]):
        return True  # A matching tier is not filler.
    content = [word for word in words if word.casefold() not in _LINKS.get(locale, ())]
    if role in {"name", "title"}:
        return (len(words) <= 4 and len(content) <= 2) or (len(words) == 3 and len(text.strip()) <= 20)
    return (role == "general" and len(content) <= 4 and len(words) <= 8
            and bool(re.fullmatch(r"(?:累计|共)?(?:完成|击败|通关|收集|赢得)\s*\d+\s*[次场件张个][\u3400-\u9fff]*", source)))


def spoken_check(source: str) -> str:
    """Flag an effect to listen for, never assign an identity or invent a joke."""
    cues = []
    if re.search(r"…|\.{3}|——|才怪|说错了|我是说|开玩笑|当我没说", source):
        cues.append("Does the listener hear the pause, correction or punchline in the right turn, without explanation?")
    if re.search(r"[他她它].{0,18}[他她它]|告诉[他她]|替[他她]|转告|那个人|那家伙", source):
        cues.append("Who acts and who is referred to? Keep intentional uncertainty; do not guess gender or speaker.")
    return " ".join(cues)


def player_checks(source: str, role: str) -> list[str]:
    if role not in {"general", "control", "counter", "rule", "commerce", "notice", "instruction"}:
        return []
    checks = [question for pattern, question in _READINGS if pattern.search(source)]
    if role == "instruction" and re.search(r"点击|点按|长按|轻触|滑动|拖动|拖到|拖拽", source):
        checks.append("gesture: can the player tell how to act, on which object and where?")
    return checks


def gameplay_questions(questions: list[str]) -> bool:
    # A turn reference alone does not turn a short untyped control into prose.
    return any(question != _CONTINUITY for question in questions)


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
    issues = (fit_risk(source, target, lang, fit_role, layout, stress_unknown=include_layout_watch)
              if compact or likely_ui else [])
    text = visible_text(target)
    locale = lang.lower().replace("_", "-").split("-")[0]
    if issues and not include_layout_watch and _watch_only(source, text, locale, role, layout, issues):
        issues.clear()
    # A complete label ("Tempo restante: {0}") is not removable filler.
    padded = _PADDED.search(text) or (locale in _DIRECT and _DIRECT[locale].search(text))
    if ((padded and re.search(r"[^\W\d_]", re.sub(r"%[sd]", "", text[:padded.start()] + text[padded.end():])))
            or (locale == "th" and role in {"control", "badge"} and re.fullmatch(r".+สิ้นสุดแล้ว", text.strip()))):
        issues.append("compare_direct")
    if 36 <= len(text) <= 220 and "\n" not in text and r"\n" not in text:
        words = [word.rstrip("s") if locale in {"en", "fr", "es", "pt"} else word
                 for word in _WORD.findall(text.casefold())]
        if len(words) != len(set(words)):
            issues.append("compare_repetition")
    return issues


def comparison_guide(rows: list[dict]) -> str:
    guide = ""
    if any(row.get("name_words") for row in rows):
        guide += (" Only for each listed name_words language, prefer one or two words within max."
                  " The cap is not a target. Exclude only standalone prepositions; count articles,"
                  " contractions, numbers and invented hyphenated parts. Keep a correct short draft."
                  " Retain the core object and its identifying detail. No clipping, forced compounds"
                  " or lost distinctions. Flag irreducible conflicts rather than sacrificing meaning.")
    if any(row.get("player_checks") for row in rows):
        guide += (" Read back player_checks from the target as a player before deciding. Compare to the"
                  " source. Trace conditions and pronouns across clauses, especially after a reset or an exception."
                  " Preserve ambiguity if unresolved. Do not introduce new rules or explanations.")
    if any(row.get("fit_checks") or row.get("layout") for row in rows):
        guide += (" For compare_* check for redundant wording even below budget. ui_* are pressure"
                  " estimates, not measured overflow or a reason by themselves to change a good short draft."
                  " Test long variable values. fixed: work within the slot;"
                  " unknown: assume no UI changes; flexible: natural wording can take room. Never invent"
                  " wrapping or remove a referent without explicit same-screen evidence. A wide single word"
                  " may already be ideal; do not invent abbreviations. Retain useful repeats,"
                  " and keep the draft if shortening loses clarity or meaning.")
    return guide
