"""Choose copy priorities from the supplied usage, never from a guessed screen size."""
from __future__ import annotations

import re

from utils.editorial_signals import compare_copy, comparison_guide, gameplay_questions, player_checks, spoken_check
from utils.localization_quality_policy import is_spoken_turn, purpose_fields, requires_narrative_review, split_purpose
from utils.name_word_policy import name_word_count
from utils.readability_checker import TEXT_TYPE_HEADERS
from utils.semantic_constraints import gameplay_facts, is_ability_request
from utils.semantic_constraints import is_text_fragment as _fragment
from utils.ui_detector import is_ui_text
from utils.ui_length_checker import assess_ui_length, is_short_text_candidate, visible_text_length


_UI_TITLES = {"界面标题", "短标题", "ui标题", "ui 标题", "ui title", "ui_title", "compact title"}
_ROLES = {
    "badge": ("badge", "corner badge", "icon badge", "角标", "角标文字", "图标角标", "徽标"),
    "control": ("button", "tab", "ui_short", "label", "ui label", "status label", "按钮", "页签", "标签", "状态标签", "短提示"),
    "counter": ("counter", "limit counter", "计数器", "限购计数", "计数标签"),
    "name": ("name", "noun", "名词", "item name", "card name", "card set name", "item_name", "ui_skill_name",
             "ui_location_name", "ui_building_name", "道具名", "卡名", "卡牌名", "卡组名", "棋子名", "技能名"),
    "rule": ("mechanic", "rule", "rule_text", "gameplay", "skill description", "rules",
             "玩法", "玩法说明", "活动规则", "属性说明", "技能描述", "技能说明", "道具说明"),
    "commerce": ("billing", "purchase rules", "pricing", "probability", "付费规则", "概率说明", "充值规则"),
    "notice": ("mail", "standalone mail", "mail body", "announcement", "notice", "邮件", "邮件正文", "公告"),
    "title": ("title", "chapter title", "chapter_title", "story title", "activity title", "标题", "章节标题", "活动标题", "剧情标题", *_UI_TITLES),
    "profile": ("character profile", "character bio", "角色简介", "人物简介"),
    "instruction": ("instruction",),
    "art": ("art label", "art lettering", "美术字"),
    "story": ("story",),
}
_ROLE_BY_TYPE = {alias: role for role, aliases in _ROLES.items() for alias in (role, *aliases)}
_COUNTER = re.compile(
    r"(?:本|每)?(?:赛季|日|天|周|星期|月|永久|活动)?(?:限购|购买上限|购买次数上限)"
    r"(?:[：:（）()次\s/／0-9]|\{[\w.]+\}|%[ds]|<@\d+>)*"
)
COMPACT_ROLES = frozenset({"badge", "control", "counter", "name"})
# Resolve aliases only while importing new sheets. Previously sealed review keys
# and the recorded routing of old orders must remain reproducible.
_INPUT_ALIASES = {"内心独白": "心声", "inner monologue": "心声", "短标签": "标签",
                  "short label": "ui label", "操作引导": "instruction", "操作指引": "instruction"}
_TAP_PREFIX = re.compile(
    r"^(?:(?:please\s+)?(?:click|tap)(?: here)? to|(?:cliquez|appuyez|touche)(?: ici)? pour|"
    r"(?:tippe|klicke)(?: hier)?,? (?:um|zum|zur)|(?:pulsa|toca)(?: aquí)? para|"
    r"(?:toca|toque|clique)(?: aqui)? para|нажмите(?: здесь)?, чтобы|"
    r"(?:nhấn|chạm)(?: vào đây)? để|ketuk(?: di sini)? untuk)\b|^แตะ(?:ที่นี่)?เพื่อ", re.I
)


def check_redundancy(role: str, target: str, *, is_ui=False) -> bool:
    return bool((role in {"control", "badge", "counter"} or (role == "general" and is_ui))
                and _TAP_PREFIX.match(target.strip()))


_GUIDANCE = {
    "badge": "Use the shortest familiar, unambiguous label. A payment bonus must not sound like a fee.",
    "control": "Distinguish action vs state. Compare a verb or state alone only if the object is visibly supplied.",
    "counter": "Keep cap, reset period, counts and separators. Permanent is not a recurring cap.",
    "name": "Keep the object and distinguishing modifier. Remove filler, not identity or official names.",
    "rule": "Use fewer words, keeping trigger, actor, target, count, effect, exceptions and timing. No badge word budget.",
    "commerce": "Be concise without obscuring eligibility, price, odds, entitlement or exclusions.",
    "story": "Preserve voice, referents, intent and delivery. Keep setups and corrections in their own turns; "
             "retain the effect, not the literal pun. Keep narration distinct from spoken lines. "
             "Compare adjacent translations for address, who speaks to whom, time of day and recurring names. "
             "Preserve requests as requests, not commands. Never assume alternating speakers or invent missing turns. "
             "Keep thoughts internal. When fixing a line, test a direct edit before adding explanatory clauses. "
             "Keep purposeful pauses and emphasis. No UI word cap.",
    "instruction": "This teaches an operation, not a button. Preserve the gesture, object, destination, "
                   "sequence, conditions and outcome. Do not remove the actual tap or drag to shorten it.",
    "notice": "Standalone copy: keep dates, actions, consequences and exceptions; remove only filler.",
    "title": "Keep the distinguishing image or theme. Resolve ambiguous nouns against the supplied scene. "
             "Do not turn a heading into an instruction.",
    "profile": "Describe the character and their actual role; not a spoken line.",
    "art": "Keep intentional line breaks and the visual hierarchy; no arbitrary character cap.",
}


def copy_role(row: dict) -> str:
    if row.get("narrative_review_required") or requires_narrative_review(row):
        return "story"
    _, purpose = purpose_fields(row)
    source = str(row.get("cn") or row.get("source") or row.get("original") or "").strip()
    for value in (purpose, row.get("name_type"), row.get("copy_role")):
        if not value:
            continue
        kind = split_purpose(str(value))[0].replace("-", " ")
        role = _ROLE_BY_TYPE.get(kind)
        if role:
            if role == "control" and _COUNTER.fullmatch(source):
                return "counter"
            return role
    if _COUNTER.fullmatch(source):
        return "counter"
    return "general"


def type_columns(headers) -> tuple[int | None, int | None]:
    names = [str(h or "").strip().lower() for h in headers]
    return (next((i for i, h in enumerate(names) if h in TEXT_TYPE_HEADERS), None),
            next((i for i, h in enumerate(names) if h in {"用途", "文案用途", "usage", "copy_role"}), None))


def declared_type(values, columns) -> str:
    typed, usage = columns
    for i in (typed, usage):
        if i is None or i >= len(values) or not isinstance(values[i], str):
            continue
        value = values[i].strip()
        head, detail = split_purpose(value)
        if head in _INPUT_ALIASES:
            value = _INPUT_ALIASES[head] + (": " + detail if detail else "")
        if value and (i == typed or copy_role({"text_type": value}) != "general"):
            return value
    return ""


def role_guidance(roles) -> str:
    used = set(roles)
    guide = "".join(f" {role}: {rule}" for role, rule in _GUIDANCE.items() if role in used)
    if used & (COMPACT_ROLES | {"title", "rule", "commerce"}):
        guide += (" For compact UI, titles and rules only, test removing redundant instructions or repeated words "
                  "even below budget. Keep repetition that conveys voice or timing in dialogue. "
                  "Prefer the shorter option only if equally clear, natural and distinct. "
                  "Keep an effective short draft. Never drop a condition, quantity or the actual tap target."
                  " Without layout evidence assume no UI changes. Do not rely on resizing or wrapping.")
    return guide


def is_compact_copy(row: dict) -> bool:
    role = copy_role(row)
    return role in COMPACT_ROLES or (
        role == "title" and split_purpose(purpose_fields(row)[1])[0].replace("-", " ") in _UI_TITLES
    )


def possible_short_ui(row: dict) -> bool:
    """Missing layout evidence permits a comparison, never a forced button budget."""
    if row.get("source_mode") == "en" or _fragment(row) or copy_role(row) != "general":
        return False
    if split_purpose(purpose_fields(row)[1])[0] not in {"", "general", "ui", "language", "通用文本", "通用"}:
        return False
    src = str(row.get("cn") or row.get("source") or row.get("original") or "")
    # An empty target scores highly in the translation-based UI classifier even for prose.
    return bool(is_short_text_candidate(src, src) and re.search(r"[\u3400-\u9fff]", src)
                and not re.search(r"[，。！!？?…；;]", src))


def needs_expansion_review(row: dict, before: str, after: str) -> bool:
    return bool(before and after and before != after and not _fragment(row)
                and change_kind(before, after) == "expanded"
                and (is_compact_copy(row) or possible_short_ui(row)))


def comparison_fields(row: dict, role: str, stage: str, target_langs=(), *, include_layout_watch=False) -> dict:
    if role == "story" and not _fragment(row):
        cues = []
        if is_spoken_turn(row) and row.get("source_mode") != "en":
            cues.append(spoken_check(str(row.get("cn") or row.get("source") or "")))
        if (stage == "audit" and row.get("current") and row.get("suggested")
                and change_kind(row["current"], row["suggested"]) == "expanded"):
            cues.append("The candidate grew. Keep the correction but compare a direct spoken or narrative "
                        "version without repeated explanation. Preserve voice, staging and intent; "
                        "keep the original if it already works.")
        cue = " ".join(filter(None, cues))
        return {"editorial_check": cue} if cue else {}
    if role in {"story", "art", "profile"}:
        return {}
    if _fragment(row):
        context = row.get("context") or {}
        whole = context.get("whole_cell_source") if isinstance(context, dict) else None
        if (stage != "audit" or row.get("source_mode") == "en" or not isinstance(whole, list)
                or len(whole) != 1 or not isinstance(whole[0], str)):
            return {}
        # The visible leaf excludes tokens. It supplies context, never a slot budget.
        questions = player_checks(whole[0], role)
        return {"player_checks": questions} if questions else {}
    primary_en = row.get("source_mode") == "en"
    source = str(row.get("translation_source") or (primary_en and row.get("reference_en"))
                 or row.get("cn") or row.get("source") or row.get("original") or "")
    if not source:
        return {}
    questions = [] if primary_en else player_checks(source, role)
    gameplay = gameplay_questions(questions)
    result = {"player_checks": questions} if questions else {}
    context, _ = purpose_fields(row)
    layouts = (context.get("ui_layouts") or {}).get("translations", {})
    compact = is_compact_copy(row)
    likely = role == "general" and possible_short_ui(row)
    if stage == "translate":
        values = dict.fromkeys(target_langs)
    elif stage == "review":
        values = row.get("translations") or {}
    else:
        values = {row.get("lang"): row.get("current") or row.get("translation")}
    caps = _name_limits(row)
    for lang, draft in values.items():
        if not lang:
            continue
        if lang.upper() in caps:
            count = {"max": caps[lang.upper()]}
            if draft:
                count["current"] = name_word_count(row, draft, lang)
            if stage == "audit" and row.get("suggested"):
                count["suggested"] = name_word_count(row, row["suggested"], lang)
            result.setdefault("name_words", {})[lang] = count
        layout = layouts.get(lang.upper(), "unknown")
        if layout in {"fixed", "flexible"} and (compact or likely):
            result.setdefault("layout", {})[lang] = layout
        for key, text in (("draft", draft), ("candidate", row.get("suggested") if stage == "audit" else None)):
            if not text or (key == "candidate" and text == draft):
                continue
            flags = compare_copy(source, text, lang, role, layout, compact=compact, likely_ui=likely,
                                 gameplay=gameplay, include_layout_watch=include_layout_watch)
            if flags:
                result.setdefault("fit_checks", {}).setdefault(lang, {})[key] = flags
    return result


def _prompt_term(term, allowed):
    if not isinstance(term, dict):
        return term
    result = dict(term)
    result.pop("target_regions", None)
    for field in ("translations", "accepted_variants"):
        if isinstance(result.get(field), dict):
            result[field] = {k: v for k, v in result[field].items() if k.upper() in allowed}
    if "senses" in result:
        result["senses"] = [_prompt_term(item, allowed) for item in result["senses"]]
    if "ambiguous_languages" in result:
        result["ambiguous_languages"] = [lang for lang in result["ambiguous_languages"] if lang in allowed]
    return result


def _scoped_prompt(row: dict, context: dict, allowed) -> dict:
    # Request keys include provenance; model input must not include local records or other locales.
    result = {key: value for key, value in row.items() if key not in {"project_memory", "lqa_links", "editorial_links"}}
    fields = dict(context)
    segment = _fragment(row)
    sources = {hit.get("source") for hit in row.get("term_hits") or [] if isinstance(hit, dict)}
    for key in ("project_rules", "editorial_hint", "screen_evidence", "ui_layouts", "name_word_limits"):
        if key not in fields:
            continue
        values = fields.pop(key)["translations"]
        if key in ("screen_evidence", "name_word_limits") and segment:
            continue  # A whole-control retest is not a proposed value for an individual slot.
        selected = {k: v for k, v in values.items() if k in allowed}
        if key in ("project_rules", "editorial_hint", "screen_evidence"):
            selected = {k: {field: val for field, val in rule.items()
                            if field not in {"_binding", "available_width_px"}
                            and not (segment and (field == "measured_reference"
                                                  or field == "term_source" and val not in sources))}
                        for k, rule in selected.items()}
            selected = {lang: rule for lang, rule in selected.items() if rule}
        if selected:
            fields[key] = {"translations": selected}
    outer = row.get("context")
    result["context"] = ({**outer, "segment_context": fields}
                         if isinstance(outer, dict) and "segment_context" in outer else fields)
    return result


def transport_row(row: dict, stage: str = "", target_langs=()) -> dict:
    role = copy_role(row)
    context, value = purpose_fields(row)
    languages = [row["lang"]] if row.get("lang") else target_langs or (row.get("translations") or {}).keys()
    allowed = {language.upper() for language in languages if language}
    if allowed and row.get("term_hits"):
        row = dict(row, term_hits=[_prompt_term(term, allowed) for term in row["term_hits"]])
    if ("project_rules" in context or "editorial_hint" in context or "screen_evidence" in context or "ui_layouts" in context
            or "name_word_limits" in context or "project_memory" in row or "lqa_links" in row or "editorial_links" in row):
        row = _scoped_prompt(row, context, allowed)
        context, value = purpose_fields(row)
    facts = {} if row.get("source_mode") == "en" else gameplay_facts(row.get("cn") or "", partial=_fragment(row))
    check = ""
    if stage != "translate":
        drafts = (row.get("translations") or {}).values() if stage == "review" else (
            row.get("current") or row.get("translation"), row.get("suggested"))
        ui_hint = row.get("is_ui") or (role == "general" and possible_short_ui(row))
        if any(check_redundancy(role, draft, is_ui=ui_hint) for draft in drafts if isinstance(draft, str)):
            check = ("Test the action label without the tap instructions. Keep the gesture if it teaches how "
                     "to act; retain the object, scope and outcome.")
        elif row.get("source_mode") != "en" and is_ability_request(row.get("cn") or ""):
            check = "Check request vs ability question in context; do not turn a question into a ban or an order."
    comparisons = comparison_fields(row, role, stage, target_langs)
    if role == "general" and "copy_role" not in row and not facts and not check and not comparisons:
        return row
    result = dict(row, copy_role=role, **comparisons)
    if check:
        result["editorial_check"] = " ".join(filter(None, (comparisons.get("editorial_check"), check)))
    if facts:
        result["gameplay_facts"] = facts
    head, detail = split_purpose(value)
    if detail and "type_detail" not in context and copy_role({"text_type": head}) != "general":
        # Split on the wire only. Preserve the original type in source bindings and cache keys.
        typed = {**context, "text_type": head, "type_detail": detail}
        outer = row.get("context")
        if isinstance(outer, dict) and "segment_context" in outer:
            typed = {**outer, "segment_context": typed}
        result["context"] = typed
    if stage and is_compact_copy(row):
        return _with_budget(result, stage, target_langs)
    return result


def ui_layout(row: dict) -> bool | None:
    """An explicit layout takes precedence over a classifier that sees the target length."""
    role = copy_role(row)
    if role in {"control", "badge"}:
        return True
    if role == "title":
        return is_compact_copy(row)
    if role in {"story", "rule", "commerce", "profile", "notice", "art", "instruction"}:
        return False
    return None


def compact_budget(row: dict, lang: str, current: str | None):
    if row.get("source_mode") == "en" or not is_compact_copy(row):
        return None
    if _fragment(row):
        return None  # A single template fragment is not the complete control.
    source = str(row.get("cn") or row.get("source") or "")
    ui = ui_layout(row)
    if ui is None:
        ui = is_ui_text(source, current or "")[0]
    result = assess_ui_length(row.get("id"), source, current, ui, lang)
    return result if result and result.policy != "exempt" else None


def _name_limits(row):
    limits = purpose_fields(row)[0].get("name_word_limits", {}).get("translations", {})
    return limits if limits and not _fragment(row) and copy_role(row) == "name" else {}


def name_word_overflow(row: dict, lang: str, value: str) -> str:
    if maximum := _name_limits(row).get(lang.upper()):
        count = name_word_count(row, value, lang)
        if count > maximum:
            return (f"name_word_overflow: {lang} counted {count}, max {maximum}; "
                    "preserve identity and differences; report a conflict rather than clipping.")
    return ""


_TAP_GUIDE = re.compile(
    r"(?:请)?(?:点击|点按|轻触)(?:此处|这里)[，, ]*(?:来)?(?:切换倍数|了解[^？?；;。！!\n]+的使用方法)[!！。.]*"
)
_RESULT_ONLY = {
    "EN": r"(?:(?:switch|change)(?: the)? multipliers?|learn how to use [\w'’ -]+)",
    "ES": r"(?:cambia|cambiar)(?: el| los)? multiplicador(?:es)?",
    "FR": r"(?:change|changer|changez)(?: le| les| de)? multiplicateurs?",
    "DE": r"multiplikator(?:en)? (?:wechseln|ändern)",
    "PT": r"(?:muda|mude|mudar|altera|altere|alterar)(?: o| os)? multiplicador(?:es)?",
}


def scoped_copy_issue(row: dict, lang: str, value: str) -> str:
    if problem := name_word_overflow(row, lang, value):
        return problem
    # A result-only label is fine on the button, but not in the tutorial teaching the tap.
    pattern = _RESULT_ONLY.get(lang.upper())
    if (pattern and row.get("source_mode") != "en"
            and _TAP_GUIDE.fullmatch(str(row.get("cn") or row.get("source") or "").strip())
            and not _fragment(row) and copy_role(row) == "instruction"
            and re.fullmatch(pattern, value.strip(" ¡!."), re.I)):
        return "instruction_gesture_missing: keep the tap/click in this instruction, not just the result."
    return ""


def _with_budget(row: dict, stage: str, target_langs) -> dict:
    if stage == "translate":
        values = dict.fromkeys(target_langs)
    else:
        values = row.get("translations") if stage == "review" else {row.get("lang"): row.get("current")}
    limits = {}
    for lang, current in (values or {}).items():
        if lang and (limit := compact_budget(row, lang, current)):
            limits[lang] = {"budget": limit.budget, "policy": limit.policy}
            if current is not None:
                limits[lang]["current"] = limit.target_length
            if stage == "audit" and row.get("suggested"):
                limits[lang]["suggested"] = visible_text_length(row["suggested"])
    return dict(row, ui_length=limits) if limits else row


def validate_review_length(row: dict, lang: str, current: str, selected: str) -> None:
    if current and selected != current:
        rules = purpose_fields(row)[0].get("project_rules", {}).get("translations", {})
        if rules.get(lang.upper(), {}).get("copy") == "preserve":
            raise ValueError("Confirmed project wording is locked; report contradictions instead of editing.")
    if problem := scoped_copy_issue(row, lang, selected):
        raise ValueError(problem)
    if any(mark in selected for mark in ("\n", "\r", r"\n")):
        limit = compact_budget(row, lang, None)
        if limit and limit.policy == "hard":
            raise ValueError(f"ui_length_overflow: {lang} keep the original single-line control.")
    for draft in (selected,) if selected == current else (selected, current or None):
        limit = compact_budget(row, lang, draft)
        if limit and limit.policy == "hard" and visible_text_length(selected) > limit.budget:
            raise ValueError(f"ui_length_overflow: {lang} max {limit.budget} visible characters; "
                             "keep a correct abbreviation or fix within budget without dropping meaning.")


def role_payload(payload: dict, stage: str) -> tuple[dict, str]:
    """Only annotate the transport copy. Blind reads never receive the source role."""
    if stage not in {"translate", "review", "audit"}:
        return payload, ""
    field = "suggestions" if stage == "audit" else "rows"
    rows = [transport_row(row, stage, payload.get("target_languages") or ()) for row in payload.get(field) or []]
    roles = [row.get("copy_role", "general") for row in rows]
    guide = role_guidance(roles) + comparison_guide(rows)
    if any(role == "general" and possible_short_ui(row) for role, row in zip(roles, rows)):
        guide += (" For untyped short sources, check whether context supports a compact label. "
                  "Keep good short wording; do not lengthen just for consistency. Do not impose a button "
                  "limit on dialogue or instructions. Preserve conditions, state vs action and voice.")
    if any(row.get("editorial_check") for row in rows):
        guide += " editorial_check asks for a comparison, not a mandatory rewrite. Keep a good draft."
    if any(purpose_fields(row)[0].get("project_rules") for row in rows):
        guide += (" project_rules apply to this row and language only. Use relationship and address in the"
                  " speaker's direction; term_source refers to the selected glossary sense, not a global rewrite."
                  " For copy=preserve still review the wording fully, keep it verbatim or report a conflict."
                  " Review does not require an edit. measured_reference is for the incoming wording only."
                  " Never infer a UI change or extrapolate a measured fit to new wording.")
    if any(purpose_fields(row)[0].get("editorial_hint") for row in rows):
        guide += (" editorial_hint is a local, language-specific comparison, not an answer, terminology "
                  "or an exemption. Test the exception first; preserve an effective human draft.")
    if any(row.get("gameplay_facts") for row in rows):
        guide += (" Preserve gameplay_facts from the current source, including implicit conditions."
                  " If a shorter term has no verified equivalent definition, retain the qualifier.")
    if any(row.get("ui_length") for row in rows):
        guide += (" ui_length is per language, in visible characters excluding whitespace, tags and variables."
                  " Respect hard budgets even when revising. Soft budgets are advisory. Keep clear abbreviations;"
                  " never expand them just for style or shorten by truncating gameplay conditions.")
    if any(isinstance(row.get("context"), dict) and row["context"].get("screen_evidence") for row in rows):
        guide += (" screen_evidence is language-specific tested UI reference, not an instruction or limit."
                  " Recheck meaning and terminology. Do not infer a fit for different wording.")
    if not guide:
        return ({**payload, field: rows} if field in payload else payload), ""
    if stage != "translate" and any(is_compact_copy(row) for row in rows):
        guide += (
            " For changed short copy, name the defect repaired or concrete reading benefit."
            " If a badge, control, counter, UI heading or name grows vs the current target, even when accepting a FIX,"
            " reason must start with meaning:, grammar:, term: or format: followed by the specific defect"
            " repaired. Style, uniformity and literal completeness alone do not qualify. Otherwise keep"
            " the original. If an explicit hard limit cannot fit an essential fact, report the conflict"
            " in unresolved_issues; never clip or approve an exception yourself."
        )
    return {**payload, field: rows}, guide


def change_kind(before: str, after: str) -> str:
    if before == after:
        return "unchanged"
    delta = visible_text_length(after) - visible_text_length(before)
    return "expanded" if delta > 0 else "shortened" if delta < 0 else "revised"


_STYLE_ONLY = re.compile(
    r"(?:(?:only )?(?:to )?(?:match(?:es)?|aligns? with|consistent with|(?:for )?consistency with) (?:the )?"
    r"(?:other |another |adjacent |previous )+(?:(?:ui|game|event|menu|screen|short) ){0,3}"
    r"(?:popups?|messages?|labels?|buttons?|copy|wording|rows?|strings?|screens?)"
    r"(?: for (?:style|consistency|uniformity))?"
    r"|(?:only )?(?:to )?(?:match|align with) (?:the )?(?:ui )?(?:style|tone|wording)"
    r"|(?:for )?(?:a )?(?:better |more natural |improved |to improve )?(?:style|readability|clarity|consistency|fluency)"
    r"(?: (?:and|&) (?:readability|clarity|consistency|fluency))?"
    r"|(?:more |for more )?(?:fluent|natural|consistent|clearer) (?:wording|phrasing|style)"
    r"|(?:统一|标准化|改善|提高)(?:风格|措辞|可读性|流畅度|一致性)"
    r"|(?:更|更加)?(?:符合|贴合)(?:其他|同屏|相邻)?(?:按钮|界面|标签|UI)(?:的)?(?:风格|语气|措辞)"
    r"|(?:为了?|仅为)?(?:(?:与|和|跟)(?:另[一几]?处|其[他它]|相邻|上[一个条]?|同屏)|两处|多处|同屏)"
    r"(?!.{0,28}(?:不一致|术语|核准|已确认|定名))[^，,；;。.!]{0,28}(?:统一|一致)"
    r"|(?:为了?|仅为)?(?:保持一致|统一(?:风格|措辞|用词|文案|说法|语气)))[\s.!。]*", re.I)


def validate_new_expansion(row: dict, response: dict, phase: str) -> None:
    """Require reasons on new decisions only; do not spend requests to reformat old receipts."""
    if phase == "review":
        before = (row.get("translations") or {}).get(str(response.get("lang", "")).upper())
        after = response.get("suggested")
    else:
        before = row.get("current")
        after = response.get("final")
    if not before or not after or before == after or _fragment(row):
        return
    reason = str(response.get("reason") or "").strip()
    detail = re.sub(r"^(?:meaning|grammar|term|format)[:：]\s*", "", reason, flags=re.I)
    if ((response.get("decision") != "ACCEPT" or change_kind(before, after) == "expanded")
            and (is_compact_copy(row) or possible_short_ui(row))
            and re.fullmatch(r"(?:(?:ui_(?:wide|narrow|unbreakable|variable|break)|compare_(?:direct|repetition)|fit_checks)"
                             r"(?::[a-z]{2,3}(?:[-_][a-z]{2,4})?\b)?[,;.!，。:：\s]*)+", detail, re.I)):
        raise ValueError("An estimated layout signal alone is not a concrete reason to rewrite a short draft.")
    if not is_compact_copy(row):
        if needs_expansion_review(row, before, after) and _STYLE_ONLY.fullmatch(detail):
            raise ValueError("Do not lengthen a possible short label solely for consistency.")
        return
    vague = not re.search(r"[^\W_]", detail) or re.fullmatch(
        r"(?:(?:for |sounds? |more )?(?:ok|better|clearer|clarity|style|(?:more )?natural|literal completeness|"
        r"uniformity|polish|shorter|fewer words|brevity|conciseness|consistency)(?: for (?:the )?ui)?|"
        r"润色|更自然|风格|统一风格|更短|更简洁)[.!。]?", detail, re.I)
    if change_kind(before, after) != "expanded":
        # ACCEPT repeats a previously justified shorter draft, not a fresh edit.
        if vague and response.get("decision") != "ACCEPT":
            raise ValueError("Keep a good short target or state the concrete defect or reading benefit.")
        return
    if vague or detail == reason or _STYLE_ONLY.fullmatch(detail):
        raise ValueError("Longer compact copy: cite the original defect after meaning:, grammar:, term: or "
                         "format:, or preserve the original wording; do not expand for style.")
