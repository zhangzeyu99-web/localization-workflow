"""Short-control budgets on review wire copies and selected targets, not on blind reads."""
from __future__ import annotations

import json
import re

from utils.ui_detector import is_ui_text
from utils.ui_length_checker import assess_ui_length, visible_text_length


_COMPACT_TYPES = {
    "badge", "corner badge", "icon badge", "角标", "角标文字", "图标角标", "徽标",
    "control", "button", "tab", "ui_short", "label", "ui label", "status label", "按钮", "页签", "标签", "短提示",
    "counter", "limit counter", "计数器", "限购计数", "计数标签",
    "name", "noun", "名词", "item name", "card name", "card set name", "item_name", "ui_skill_name",
    "ui_location_name", "ui_building_name", "道具名", "卡名", "卡牌名", "卡组名", "棋子名", "技能名",
}
_COUNTER = re.compile(
    r"(?:本|每)?(?:赛季|日|天|周|星期|月|永久|活动)?(?:限购|购买上限|购买次数上限)"
    r"(?:[：:（）()次\s/／0-9]|\{[\w.]+\}|%[ds]|<@\d+>)*"
)


def _review_budget(row: dict, lang: str, current: str):
    if not current or row.get("narrative_review_required") or ":segment:" in str(row.get("review_key", "")):
        return None
    context = row.get("context")
    if isinstance(context, str) and context.lstrip().startswith("{"):
        try:
            context = json.loads(context)
        except ValueError:
            return None
    if not isinstance(context, dict):
        context = {"type": context}
    if "segment_context" in context or "segment_source_context" in context:
        return None
    source = str(row.get("cn") or "")
    role = row.get("text_type") or context.get("text_type") or row.get("copy_role") or context.get("type")
    kind = str(role or "").strip().casefold().replace("-", " ")
    if kind not in _COMPACT_TYPES and not (kind in {"", "none", "language", "ui"} and _COUNTER.fullmatch(source)):
        return None
    ui, _, _ = is_ui_text(source, current)
    result = assess_ui_length(row.get("id"), source, current, ui, lang)
    return result if result and result.policy != "exempt" else None


def _with_review_budget(row: dict, stage: str) -> dict:
    values = row.get("translations") if stage == "review" else {row.get("lang"): row.get("current")}
    limits = {}
    for lang, current in (values or {}).items():
        if lang and (limit := _review_budget(row, lang, current)):
            limits[lang] = {"budget": limit.budget, "current": limit.target_length, "policy": limit.policy}
            if stage == "audit" and row.get("suggested"):
                limits[lang]["suggested"] = visible_text_length(row["suggested"])
    return dict(row, ui_length=limits) if limits else row


def validate_review_length(row: dict, lang: str, current: str, selected: str) -> None:
    if current == selected:
        return  # Existing text still goes through the final whole-cell gate.
    limit = _review_budget(row, lang, current)
    if limit and limit.policy == "hard" and visible_text_length(selected) > limit.budget:
        raise ValueError(f"ui_length_overflow: {lang} max {limit.budget} visible characters; "
                         "keep a correct abbreviation or fix within budget without dropping meaning.")


def review_payload(payload: dict, stage: str) -> tuple[dict, str]:
    if stage not in {"review", "audit"}:
        return payload, ""
    field = "suggestions" if stage == "audit" else "rows"
    rows = [_with_review_budget(row, stage) for row in payload.get(field) or []]
    if not any(row.get("ui_length") for row in rows):
        return payload, ""
    return {**payload, field: rows}, (
        " ui_length is per language, in visible characters excluding whitespace, tags and variables."
        " Respect hard budgets when revising. Soft budgets are advisory. Preserve clear short translations;"
        " never expand for style alone or truncate gameplay conditions. Report an unresolved issue if necessary."
    )
