"""Language guidance learned from reviewed copy; project names stay in private glossaries."""

import json
import re

QUALITY_POLICY_VERSION = "native-baseline-v3-shared-name-terms"
TRANSLATION_ERROR_VALUES = frozenset({
    "#N/A", "#REF!", "#VALUE!", "#DIV/0!", "#NAME?", "#NUM!", "#NULL!", "#SPILL!", "#CALC!",
})

SOURCE_REVIEW_POLICY = (
    "Cross-check the supplied Chinese and reference at the level of gameplay facts: "
    "trigger thresholds, ranking criteria, fallback win conditions, actor/target ownership, "
    "negation, quantities, and duration. A fluent reference can still omit a rule. "
    "Keep an approved concise baseline, but restore gameplay-critical missing facts. "
    "Human-reviewed wording is a language baseline, not permission to copy spreadsheet error "
    "values, misspellings, foreign-language residue, or damaged tokens. Protect token spelling, "
    "case, numbering, multiplicity, and markup separately from prose capitalization. "
    "Translate the intended meaning, not a sequence of source words. For names and epithets, "
    "identify the head noun and what each modifier describes; do not invent a place, faction, "
    "or other entity by attaching a modifier to the wrong noun. Read the target on its own for "
    "natural game usage. Keep established proper names and justified concise wording; never "
    "ban a grammatical construction such as 'of' or restore omitted decorative words mechanically. "
    "Use supplied project explanations to resolve meaning. Glossary presence proves consistency, "
    "not semantic correctness: report a concrete source/glossary conflict in unresolved_issues "
    "for scoped glossary correction, rather than silently retaining the error or renaming it.\n"
)

UI_BREVITY_POLICY = (
    "Ask even below the limit: can players read this faster with fewer words and the same meaning? "
    "Remove boilerplate, repeated subjects and verified on-screen duplication only when clearer. "
    "Keep equally readable originals; do not trade voice, humour or clarity for a shorter synonym. "
    "Default to compact, natural wording for clear UI roles: "
    "buttons, badges, tabs, labels, status/error prompts, and counters. Keep necessary actions, "
    "objects, scope, counts, and counter token order and separators. For a limit counter, keep a "
    "short limit label unless the visible UI already identifies it as a cap. Express a repeating "
    "limit as per period, not as a one-off duration; a bare total does not mean a permanent cap. "
    "Never substitute a week for a season, winning for participating, or a duration for a trigger. "
    "Only omit information that is redundant or already clear from verified context. Use approved or established game "
    "shorthand only when clear in the target language. In prose, remove filler while preserving "
    "rules and voice; do not apply UI budgets to dialogue or mail. For counters, purchase limits, "
    "gameplay and pricing, use fewer words unless needed to preserve the facts. Keep guarantees, "
    "eligibility, exchange direction and losing a chance vs losing an owned reward distinct. "
    "Use explicit hard limits only "
    "for their assigned fields and languages; do not infer one from source length. Never clip "
    "words, drop necessary meaning, or change protected syntax to fit. In review, use the supplied "
    "short suggestion as the baseline if specified, otherwise use the current translation. Keep "
    "accurate, natural short copy unchanged unless there is a concrete defect.\n"
)

VIETNAMESE_REVIEW_POLICY = (
    "Vietnamese: use the project's approved Vietnamese glossary and reviewed complete sentences. "
    "Prefer natural mobile-game usage and concise condition-action-effect descriptions. "
    "Use only approved, recognizable game abbreviations; do not invent new ones or abbreviate "
    "a proper name as if it were an attribute. Respect diacritics and Vietnamese word order. "
    "Apply approved Title Case to UI/feature/proper names, and natural sentence case to ordinary "
    "verbs and prose; never Title Case program tokens. Distinguish self/our side from allies, "
    "skill activation from owning a skill, rerolling from refining, and vouchers from discount "
    "coupons using the supplied mechanics. Keep narrative voice natural without changing the "
    "speaker, intent, or implied action. Review compound words as words, not by global substring "
    "replacement; for example, discovering is 'phát hiện', not 'gửi hiện'.\n"
)

NARRATIVE_REVIEW_POLICY = (
    "For narrative_review_required=true, compare what is attempted, promised, possible or completed; "
    "do not conflate a plan to search with a guarantee of finding. Identify who acts, who is affected "
    "and what each clause or pronoun refers to. Check whether the target introduces a plausible wrong "
    "reading the source does not have. Read dialogue aloud mentally in the target language and in its "
    "register; flag concrete stiffness, calques or broken syntax, not alternate natural phrasing. "
    "Preserve intentional hesitations, fragments, ambiguity and concise phrasing. "
    "Read adjacent turns together: preserve setup, misunderstanding, self-correction, sarcasm, "
    "flirtation, threat intensity and each speaker's voice where present. Preserve the effect "
    "without explaining a joke, inventing a punchline or making a serious line playful. "
)

_NARRATIVE_TYPES = frozenset({
    "dialogue", "dialogue line", "story dialogue", "narrative", "narration", "cutscene", "dossier description",
    "剧情对白", "剧情台词", "剧情说明", "剧情叙述", "档案描述", "对白", "台词", "旁白", "心声",
})


def purpose_fields(row: dict) -> tuple[dict, str]:
    """Read explicit types before container defaults; keep scene notes out of routing."""
    context = row.get("context")
    if isinstance(context, str):
        if context.lstrip().startswith("{"):
            try:
                context = json.loads(context)
            except ValueError:
                context = {}
        else:
            context = {"type": context}
    if not isinstance(context, dict):
        context = {}
    if isinstance(context.get("segment_context"), dict):
        context = context["segment_context"]
    kind = row.get("text_type") or context.get("text_type") or context.get("type")
    return context, str(kind or "").strip()


def split_purpose(value: str) -> tuple[str, str]:
    parts = re.split(r"[:：|｜]", value, maxsplit=1)
    return parts[0].strip().casefold(), parts[1].strip() if len(parts) > 1 else ""


def known_label(value) -> bool:
    return (isinstance(value, (str, int)) and not isinstance(value, bool)
            and not re.fullmatch(r"(?:[?？\-]+|unknown(?: scene)?|n/?a|tbd|未知(?:场景|角色|说话人)?|不详|未标注|未提供|待定)?",
                                 str(value).strip(), re.I))


def source_context(row: dict):
    """Keep an explicit top-level type when building V2 signatures and request rows."""
    raw = row.get("context") or ""
    if isinstance(raw, dict) and not known_label(raw.get("scene")) and is_spoken_turn(row):
        # Old packs may still carry synthetic neighbours for a placeholder scene.
        if "scene" in raw:
            raw = {k: v for k, v in raw.items() if k not in {"previous_turn", "next_turn"}}
        if row.get("source_file") and row.get("sheet") and type(row.get("row")) is int:
            # Keep unlinked turns distinct through request, review and projected checkpoint keys.
            position = [str(row["source_file"]).replace("\\", "/").rsplit("/", 1)[-1],
                        row["sheet"], row["row"], row.get("id")]
            raw = {**raw, "unlinked_turn": position}
    if not row.get("text_type"):
        return raw
    context, value = purpose_fields({**row, "context": raw})
    return {**context, "text_type": value}


def is_spoken_turn(row: dict) -> bool:
    return split_purpose(purpose_fields(row)[1])[0] in {
        "dialogue", "dialogue line", "story dialogue", "剧情对白", "剧情台词", "对白", "台词",
    }


def requires_narrative_review(row: dict) -> bool:
    """Only the declared head, never a scene description or an adjacent line, selects prose."""
    _, value = purpose_fields(row)
    return split_purpose(value)[0] in _NARRATIVE_TYPES


def localization_quality_policy(languages) -> str:
    if isinstance(languages, str):
        languages = [languages]
    normalized = {str(lang).strip().lower().replace('_', '-').split('-')[0] for lang in languages}
    return SOURCE_REVIEW_POLICY + UI_BREVITY_POLICY + (
        VIETNAMESE_REVIEW_POLICY if normalized & {'vi', 'vn', 'vie', 'vietnamese'} else ''
    )


def requires_name_semantic_check(row: dict) -> bool:
    """Use explicit types or an exact glossary name, never source length/word shapes."""
    from utils.name_policy import classify_name_type
    from utils.quality_harness_terms import CHARACTER_NAME_CATEGORIES

    name_types = {
        'name', 'character', 'character name', 'hero', 'hero name',
        'person', 'person name', 'epithet', 'title', 'character title',
        'ui_skill_name', 'ui_location_name', 'ui_building_name',
        '人名', '人物名', '角色', '角色名', '英雄名', '称号', '角色称号', '头衔',
    }
    def is_name(value):
        text = str(value or '').strip().casefold()
        return text in name_types or text in CHARACTER_NAME_CATEGORIES or bool(classify_name_type(text))

    flags = row.get('risk_flags') or []
    if isinstance(flags, str):
        flags = [flags]
    if set(flags) & {'name_semantics', 'literal_translation', 'modifier_attachment'}:
        return True
    context = row.get('context') or {}
    if isinstance(context, str):
        try:
            context = json.loads(context)
        except (ValueError, TypeError):
            context = {}
    if isinstance(context, dict) and any(is_name(context.get(key)) for key in ('type', 'text_type')):
        return True
    if is_name(row.get('text_type')):
        return True
    source = str(row.get('cn') or '').strip()
    return any(
        isinstance(hit, dict) and source == str(hit.get('source') or hit.get('CN') or '').strip()
        and is_name(hit.get('category')) for hit in row.get('term_hits') or []
    )
