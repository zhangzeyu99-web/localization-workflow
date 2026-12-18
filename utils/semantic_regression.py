"""Narrow source-conditioned regressions, not a general semantic quality score."""
import re

from utils.localization_quality_policy import requires_narrative_review

EN_SEARCH_COMMITMENT_DRIFT = 'en_antidote_search_became_commitment_to_find'
NARRATIVE_REPAIR_HINTS = {
    EN_SEARCH_COMMITMENT_DRIFT: "Use the intent to look for the antidote, not a promise to find it.",
    "narrative_alias_attachment": "Make it clear that the person is lying in wait, not part of the self-given alias. Separate the clauses if needed.",
    "narrative_weakness_calque": "For the speaker's physical weakness, use an idiomatic short line in the target language; avoid the literal whole-body syntax.",
}
_CN_ANTIDOTE_SEARCH = re.compile(r'(?:去[^，。！？；\n]{0,5}(?:找|寻找)|寻找|搜寻)(?:一[种份支])?解药')
_EN_ANTIDOTE_OUTCOME = re.compile(
    r"(?:^|[.!?]\s+)(?:I|we)(?:\s+will|['\u2019]ll)\s+(?:definitely\s+)?find\s+"
    r"(?:(?:you|him|her|them|us)\s+)?(?:an?|the)\s+antidote"
    r"(?:\s+for\s+(?:you|him|her|them|us))?(?=[.!?](?:\s|$)|\s*$)", re.I
)
_CN_ALIAS = re.compile(r'自称[“「"\u300e][^”」"\u300f]+[”」"\u300f]')
_CN_LYING_IN_WAIT = re.compile(r'虎视眈眈|埋伏|潜伏')
_ALIAS_WORDS = r"(?:[A-ZÀ-ÖØ-Þ][\w'-]*[ \t]+){1,4}"
_ALIAS_ATTACHMENT = {
    'EN': re.compile(r"(?i:\bcalling (?:himself|herself|themself|themselves)\s+(?:the\s+)?)"
                     + _ALIAS_WORDS + r"(?i:lurking\b|lying in wait\b)"),
    'ES': re.compile(r"(?i:\bse hace llamar\s+)" + _ALIAS_WORDS + r"(?i:acechando\b)"),
    'PT': re.compile(r"(?i:\bse autodenomina\s+)" + _ALIAS_WORDS + r"(?i:à espreita\b|espreitando\b)"),
}
_CN_WEAKNESS = re.compile(r'(?:我)?(?:感觉|感到)?(?:浑身|全身)无力[。！!…]*')
_WEAKNESS_CALQUES = {'ES': 'siento todo el cuerpo sin fuerzas', 'PT': 'sinto meu corpo todo sem forças'}


def known_semantic_regressions(row: dict, lang: str, target: str) -> list[str]:
    language = lang.upper()
    source = str(row.get('cn') or row.get('source_cn') or row.get('source') or row.get('translation_source') or '').strip()
    if (language in {'IDN', 'ID'} and re.search(r'次小|次大|第二[小大]', source)
            and re.search(r'\b(?:terkecil|terbesar)\s+segund[oa]\b', target, re.I)):
        return ['idn_spanish_ordinal_in_comparison']
    if language == 'EN' and row.get('source_mode') != 'en':
        action = re.fullmatch(r'(收起|展开)(?:该|此)?面板[。！!]?', source)
        if action:
            opposite = 'open|expand|show' if action[1] == '收起' else 'close|collapse|hide'
            if re.fullmatch(rf'(?:please\s+)?(?:{opposite})\s+(?:(?:the|this)\s+)?panel[.!]?', target.strip(), re.I):
                return ['en_panel_action_reversed']
        if (_CN_ANTIDOTE_SEARCH.search(source)
                and not re.search(r'(?:找到|找得到|寻得|找到[^，。！？；\n]{0,6})解药', source)
                and _EN_ANTIDOTE_OUTCOME.search(target.strip())):
            return [EN_SEARCH_COMMITMENT_DRIFT]
    if row.get('source_mode') != 'en' and (row.get('narrative_review_required') or requires_narrative_review(row)):
        attachment = _ALIAS_ATTACHMENT.get(language)
        alias = _CN_ALIAS.search(source) if attachment else None
        if (alias and attachment.search(target)
                and _CN_LYING_IN_WAIT.search(source[:alias.start()] + source[alias.end():])):
            return ['narrative_alias_attachment']
        if (_CN_WEAKNESS.fullmatch(source)
                and language in _WEAKNESS_CALQUES
                and target.strip().rstrip('.!…').casefold() == _WEAKNESS_CALQUES[language]):
            return ['narrative_weakness_calque']
    if lang.lower() in {'vi', 'vn'}:
        source = str(row.get('cn') or row.get('source_cn') or row.get('source') or '')
        problems = []
        if '发现' in source and re.search(r'\bgửi\s+hiện\b', target, re.I):
            problems.append('vi_discover_compound_corrupted')
        if re.search(r'武者|战士|武士|勇士', source) and re.search(r'\bchiến\s+bunh\b', target, re.I):
            problems.append('vi_warrior_spelling_corrupted')
        if '加特林' in source and re.search(r'\bgalting\b', target, re.I):
            problems.append('vi_gatling_spelling_corrupted')
        if re.search(r'工厂|车间',source) and re.search(r'\bxường\b',target,re.I):
            problems.append('vi_factory_spelling_corrupted')
        if '高血量' in source and '最高' not in source and re.search(r'\bHP\s+cao\s+nhất\b', target, re.I):
            problems.append('vi_high_health_scope_narrowed')
        return problems
    if lang.upper() != "FR" or row.get("source_mode") != "en":
        return []
    source = str(row.get("translation_source") or row.get("reference_en") or "")
    # 不将普通的头痛/头部健康句子，或正确的 fatigue ... avec ça 习语误拦。
    source_idiom = re.search(r"\bworry your (?:pretty )?(?:little )?head about (?:it|this|that)\b", source, re.I)
    wrong_object = re.search(r"\bsoucis?\s+pour\s+(?:ta|votre)\s+(?:jolie\s+)?(?:petite\s+)?t[êe]te\b", target, re.I)
    return ["fr_worry_idiom_object_drift"] if source_idiom and wrong_object else []


def narrative_repair_hints(row: dict, lang: str, target: str) -> list[str]:
    return [NARRATIVE_REPAIR_HINTS[code] for code in known_semantic_regressions(row, lang, target)
            if code in NARRATIVE_REPAIR_HINTS]
