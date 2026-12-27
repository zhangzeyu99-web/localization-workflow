"""High-confidence, source-bound constraints, scoped to supported language pairs.

Findings block acceptance and require correction or contextual review. They do
not claim to establish semantic equivalence for unrestricted natural language.
"""
import re
from utils.player_relations import contrary_reading, player_relations
from utils.quantity_guard import visible_text
from utils.structured_text_template import parse_template, tokenize_template
from utils.text_normalize import GENERIC_BBCODE_TAG_PATTERN

ENTITY_WORDS = {
    '编队': {'en': r'formation|squad', 'es': r'formación|escuadrón', 'pt': r'formação|esquadrão'},
    '队伍': {'en': r'team|squad', 'es': r'equipo|escuadrón', 'pt': r'equipe|esquadrão'},
    'VIP': {'en': 'VIP', 'es': 'VIP', 'pt': 'VIP'},
}
ROMAN = ('', 'I', 'II', 'III', 'IV', 'V', 'VI', 'VII', 'VIII', 'IX', 'X')
CONDITION_VERBS = {
    'en': {'attack': r'\b(?:attacking|attack|attacks|assaulting|assault)\b', 'defend': r'\b(?:defending|defend|defends|defense|defence)\b'},
    'es': {'attack': r'\b(?:atacar|ataca|atacan|atacando|ataques?)\b', 'defend': r'\b(?:defender|defiende|defienden|defendiendo|defensa|defensiv[oa]s?)\b'},
    'pt': {'attack': r'\b(?:atacar|ataca|atacam|atacando|ataques?)\b', 'defend': r'\b(?:defender|defende|defendem|defendendo|defesa)\b'},
}
ENEMY = {'en': r'\b(?:enem(?:y|ies)|opponent|opposing|hostile)\b', 'es': r'\b(?:enemig[oa]s?|oponentes?|rival(?:es)?)\b', 'pt': r'\b(?:inimig[oa]s?|oponentes?|adversári[oa]s?|riva(?:l|is))\b'}
NEGATION = {'en': r"\b(?:not|no|never|cannot|can't|unable|unavailable|impossible|without|disabled|banned|prohibited|forbidden|muted)\b|n't\b", 'es': r'\b(?:no|sin|nunca|imposible|inhabilitad[oa]|prohibid[oa]|bloquead[oa]|silenciad[oa])\b', 'pt': r'\b(?:não|nao|sem|nunca|impossível|indisponível|desativad[oa]|proibid[oa]|proibição|silenciad[oa])\b'}
RESTRICTION_EQUIVALENTS = {
    'en': (
        (r'未通关第[1一]关不能扫荡', r'(?:you )?must clear (?:stage|level) 1 before (?:you can raid|raiding)[.!]?'),
        (r'不相邻无法前往', r'(?:you )?can only (?:travel|go) to adjacent areas[.!]?'),
    ),
    'es': (
        (r'随机获得(?:一个|1个)宝石[（(](?:无法|不能)获得环宝石[）)]',
         r'(?:obtén|consigue|recibe) (?:una|1) gema aleatoria\s*\(excepto (?:las )?gemas de anillo\)[.!]?'),
    ),
    'pt': (
        (r'体力不足无法助战', r'(?:vigor|energia) insuficiente para (?:prestar assistência|ajudar)[.!]?'),
    ),
}


GAMEPLAY_CHECKS = frozenset({
    'semantic_limit_period_changed', 'semantic_limit_period_missing', 'semantic_action_condition_missing',
    'semantic_reward_guarantee_changed', 'semantic_reward_selection_changed', 'semantic_card_eligibility_unverified',
    'semantic_opportunity_changed', 'semantic_exchange_direction_changed',
    'semantic_price_changed',
})

_LIMIT_PERIODS = {
    # A novel abbreviation is not evidence that a standalone cap has lost its period.
    'en': (r'season(?:al)?', r'day|daily', r'week(?:ly)?', r'month(?:ly)?'),
    'ru': (r'сезон\w*', r'день|сутки|ежеднев\w*', r'недел\w*|еженедел\w*', r'месяц\w*|ежемесяч\w*'),
    'de': (r'saison\w*', r'tag|tages\w*|täglich\w*', r'woche\w*|wöchentlich\w*', r'monat\w*'),
    'fr': (r'saison\w*', r'jour|quotidien\w*|journalier\w*', r'semaine|hebdo\w*', r'mois|mensuel\w*'),
    'es': (r'temporada', r'día|diari[oa]', r'semana[l]?', r'mes|mensual'),
    'pt': (r'temporada', r'dia|diári[oa]', r'semana[l]?', r'mês|mensal'),
    'vi': (r'mùa', r'ngày', r'tuần', r'tháng'),
    'idn': (r'musim', r'hari(?:an)?', r'minggu(?:an)?', r'bulan(?:an)?'),
}
_BARE_LIMIT = {
    'en': r'(?:(?:purchase|buy|buying) )?(?:limit|cap)', 'ru': r'(?:лимит|ограничение)(?: покупок)?',
    'de': r'(?:kauf)?limit', 'fr': r"limite(?: d['’]achat)?", 'es': r'límite(?: de compras?)?',
    'pt': r'limite(?: de compras?)?', 'vi': r'giới hạn(?: mua)?', 'idn': r'batas(?: pembelian)?',
}
_PERMANENT = {
    'en': r'lifetime|permanent', 'ru': r'навсегда|постоянн\w*', 'de': r'dauerhaft\w*|lebenslang\w*',
    'fr': r'à vie|permanente?', 'es': r'permanente|de por vida', 'pt': r'permanente|vitalíci[ao]',
    'vi': r'vĩnh viễn', 'idn': r'permanen|seumur hidup',
}
_CAP = re.compile(r'(?:本|每)?(赛季|日|天|周|星期|月|永久)(?:可购买|限购|购买上限|购买次数上限)[\s:：/／×\d次()（）]*')
_WIN_REQUIRED = {
    'en': (r'^win(?=[.!]?$)|win the (?:match|game|round)|win (?:to|and)|(?:must|have to|need to) win'
           r'(?: the (?:match|game|round))?(?=[.!,:;]|$)|(?:only if|after|once) you win|'
           r'(?:victory|winning|a win) (?:is )?required|(?:after|by|upon) winning|requires? (?:a win|victory)'),
    'fr': r'gagne[rz]? (?:la partie|le match|pour)|victoire (?:requise|obligatoire)|après (?:une|la) victoire',
    'de': r'gewinne (?:das spiel|um|und)|(?:nach|bei) einem sieg|sieg erforderlich|musst gewinnen',
    'es': r'gana[rs]? (?:la partida|el partido|para)|tras (?:una|la) victoria|solo si ganas',
    'pt': r'ganh[ae]r? (?:a partida|o jogo|para)|vence[r]? (?:a partida|para)|após (?:uma|a) vitória',
    'ru': r'победите|выиграйте|после победы|необходимо победить',
}
_UNCERTAIN_REWARD = {
    'en': r'(?:may|might|could) (?:get|receive|win)|chance (?:of|to)|not guaranteed',
    'de': r'chance (?:auf|eine)|vielleicht|nicht garantiert',
    'fr': r"chance (?:de|d['’])|peut-être|pas garantie?",
    'es': r'(?:posibilidad|probabilidad) de|puede que|quizás|no (?:está |se )?garantizad[oa]',
    'pt': r'(?:hipótese|possibilidade|chance) de|talvez|não (?:é )?garantid[oa]',
    'ru': r'шанс|возможно|не гарантирован\w*',
}
_NEW_ONLY = {
    'en': r'new card', 'de': r'neue karte', 'fr': r'nouvelle carte|carte (?:nouvelle|inédite)', 'es': r'carta nueva|nueva carta',
    'pt': r'carta nova|nova carta', 'ru': r'новая карта|новую карту',
}
_MISSING_CARD = {
    'en': (r"missing|unowned|not (?:yet )?owned|don['’]t|haven['’]t|do not|lack|not in|"
           r"never (?:owned|had|collected)|yet to (?:get|own|collect)|new to your collection"),
    'de': r'fehl\w*|nicht|keine', 'fr': r'manqu\w*|pas|jamais|absente',
    'es': r'falta\w*|no|sin', 'pt': r'falta\w*|não|sem', 'ru': r'нет|не|недостающ\w*',
}
_LOSE_ITEM = {
    'en': r'lose (?:your|the|a) (?:gold(?:en)? )?(?:reward|prize|(?:wild )?card|wildcard)',
    'de': r'verlierst (?:du )?(?:deine|die) (?:goldene )?(?:belohnung|karte|wild card)',
    'fr': r'perdras (?:ta|la) (?:récompense|carte)', 'es': r'perderás (?:tu|el|la) (?:recompensa|comodín|carta)',
    'pt': r'perderás (?:a |o )?(?:tua |teu )?(?:recompensa|jóquer|carta)',
}
_REVERSED_TRADE = {
    'en': r'(?:trade|exchange|redeem) (?:a|your|one) missing card for',
    'de': r'tausch(?:e|en sie)? (?:eine |die )?fehlende karte gegen',
    'fr': r'échang(?:e|ez|er) (?:une|la) carte manquante contre',
    'es': r'(?:inter)?cambia(?:r)? (?:una|la) carta (?:que te falt[ae]|faltante) por',
    'pt': r'troc(?:a|e|ar) (?:uma|a) carta (?:que te falt[ae]|em falta) por',
}

# Only unambiguous contradictions for an explicitly scoped source. Do not
# require one canonical translation for a valid abbreviation or paraphrase.
_CHOOSE_REWARD = {
    'en': r'(?:choose|pick|select) (?:one|any|your|a card)',
    'de': r'(?:wähle|wähl|wählen sie|such dir) (?:eine\w*|dein\w*|1)',
    'fr': r"(?:choisis|choisissez|choisir) (?:une?|l['’]un\w*|ta|votre|1)",
    'es': r'(?:elige|escoge|selecciona) (?:un[ao]?|tu|1)',
    'pt': r'(?:escolhe|escolha|seleciona|selecione) (?:um[ao]?|a tua|1)',
}
_EVERY_CHEST = {
    'en': r'(?:each|every|all) (?:daily (?:quest |mission |task )?)?chests?',
    'de': r'jed(?:e|er|en) truhe|alle[n]? truhen',
    'fr': r'chaque coffre|tous les coffres',
    'es': r'cada cofre|todos los cofres',
    'pt': r'cada (?:baú|cofre)|todos os (?:baús|cofres)',
}
_CLAIM_BARE = {
    'en': 'claim|collect', 'de': 'abholen|einsammeln', 'fr': 'récupérer|recevoir|collecter',
    'es': 'reclamar|recoger|recibir', 'pt': 'recolher|receber|resgatar|reivindicar', 'ru': 'забрать|получить',
}
_QUIT_BARE = {
    'en': 'give up|quit|abandon', 'de': 'aufgeben|abbrechen', 'fr': 'abandonner|quitter',
    'es': 'abandonar|rendirse|salir', 'pt': 'desistir|abandonar|sair', 'ru': 'сдаться|выйти',
}


_INLINE_STYLE = re.compile(r"</?(?:b|i|u|s|font|color|c|size|outline|strong|em)(?=[\s=>])", re.I)


def mechanic_text(value: str) -> str:
    """Inline styles are zero-width. Never join across variables, icons or line breaks."""
    value = str(value or "")
    if "<" in value:
        try:
            parts = tokenize_template(value)
        except ValueError:
            return visible_text(value)  # Malformed markup belongs to structural checks.
        value = "".join(p.value for p in parts if p.kind == "text" or not _INLINE_STYLE.match(p.value))
    if "[" in value:
        value = GENERIC_BBCODE_TAG_PATTERN.sub("", value)
    return visible_text(value)


def is_text_fragment(row: dict) -> bool:
    context = row.get("context")
    return bool(row.get("template_segment") is True or ":segment:" in str(row.get("review_key", ""))
                or row.get("segment_source_context") or (
        isinstance(context, dict) and ("segment_context" in context or "segment_source_context" in context)))


def gameplay_facts(source: str, *, partial: bool = False) -> dict[str, str]:
    """Describe only propositions anchored in the current source, never a reference or a note."""
    return _visible_facts(mechanic_text(source), partial=partial)


def _visible_facts(src: str, *, partial: bool = False) -> dict[str, str]:
    src = re.sub(r'%[sd]', ' ', src).strip()
    facts = _core_facts(src)
    # Adjacent styled spans can carry a condition. Check these relations on reassembly.
    if not partial:
        facts.update(player_relations(src))
    # Scope rule changes to the proposition, not unrelated later instructions.
    first = re.split(r'[，,。；;！!\n]', src, maxsplit=1)[0]
    revised = r'[?？]|改为|调整为|变更为|替换为|取消|失效|不再|已移除|已废止'
    if (re.match(r'^(?:现在|立即|限时|首次|首单|可用于|可|以)*(?:半价|五折)(?:购买|买入|订阅|续费|解锁)', src)
            and not re.search(revised, first)
            and not re.search(r'原价|全价|标准价|退款|返还|差价|下次|之后|到期|续订|[，,。].*续费', src)):
        facts['price'] = 'pay half the price for this offer'
    if re.search(r'概率攻击\s*1\s*个随机额外目标', src):
        facts['extra_target'] = 'one random extra target; proc chance alone does not imply random selection'
    if window := re.search(r'(持续时间|[0-9]+\s*小时)内开始的(?:大世界)?采集', src):
        facts['gathering'] = f'only gathering started within {window[1]}; not every gathering in progress'
    if (re.search(r'(?:^|[，,：:后便就即也都])有机会(?:获得|赢取|赢得|抽中)', src)
            and not re.search(r'必得|必定|保证|保底|100\s*%|都会获得|一定能|[?？]', src)
            and len(re.findall(r'获得|赢取|赢得|抽中', src)) == 1):
        facts['chance'] = 'a chance to win, not a guaranteed reward'
    if re.search(r'(?:^|[，,后])每(?:单|一?[个笔]?订单)(?:可?获得的?|可得)?(?:额外|更多)?积分', src):
        facts['order_points'] = 'points per order, not per day or first order only'
    if obj := re.match(r'完成(订单|任务)[，,]?(?:即?可以?|后)?(?:领取|获得|收集|得)', src):
        facts['completion'] = 'complete orders' if obj[1] == '订单' else 'complete tasks'
    if (re.match(r'参[与加]攻城(?:战|活动)?(?:(?:和|或|以及)(?:大地图)?(?:攻打|攻击|挑战)[\u4e00-\u9fff]{1,8}?)?'
                 r'[，,]?(?:即?可|就能|后)?(?:获得|领奖|可得)', src)
            and not re.search(r'胜|赢|成功|才能|击败|攻克|占领|不|无法|[?？]', src)):
        facts['siege'] = 'participate in sieges; victory not required'
    if (re.match(r'(?:每轮)?抽奖(?:之)?前[，,]?(?:请|需|须)?先?'
                 r'(?:从[^，。；\n]{0,10}奖励中选[择取]|选[择取](?:一项)?(?:本轮)?(?:目标)?奖励(?=$|[，,。；！!（(\n]))', src)
            and not re.search(revised, first)):
        facts['draw_order'] = 'select the reward before drawing'
    if (re.match(r'(?:每人)?每[日天](?:可|限|成功)?(?:领奖|领取奖励)\s*[一1]\s*次(?=$|[\s·，,。；！!（(])', src)
            and not re.search(revised, first)):
        facts['claim_period'] = 'one claim per day'
    payout = re.search(r'(?:^|[，,。])(?:本轮|所有|全部)?剩余奖励(?:会|将)?一次性(?:发放|发给|结算)'
                       r'(?=$|[给您你至到在，,。；！!（(\n])[^，,。；;！!\n]*', src)
    if payout and not re.search(revised, payout[0]):
        facts['payout'] = 'remaining rewards paid all at once'
    if re.fullmatch(r'(?:该|本|此)?技能(?:无法|不能|不可)与其[他它]技能同时生效[。！!]?', src):
        facts['exclusive'] = 'cannot be active alongside other skills'
    return facts


def _core_facts(src: str) -> dict[str, str]:
    if cap := _CAP.fullmatch(src):
        return {'purchase_period': cap[1]}
    if src in {'已开启', '已关闭'}:
        return {'state': 'enabled' if src == '已开启' else 'disabled'}
    if re.fullmatch(r'不满足升星条件[。！!]?', src):
        return {'promotion': 'requirements not met, not absence of requirements'}
    if re.fullmatch(r'(?:全部领取|领取全部)[!！]?', src):
        return {'claim': 'all, not a single claim'}
    if re.search(r'每日任务的?(?:第[一1]个|首个)宝箱', src) and not re.search(r'不|除外|以外|每个|所有', src):
        return {'chest': 'the first daily-task chest; not every chest or the first task'}
    if re.fullmatch(r'完成收集目标(?:即可|可|后)?获得排名奖励[！!。]?', src):
        return {'eligibility_goal': 'meet the collection goal for ranking rewards; collecting alone is insufficient'}
    if rank := re.fullmatch(r'(倒计时结束时[，,]?)?前(\d+)名晋级(?:下一轮)?[！!。]?', src):
        return {'advance': f'top {rank[2]} advance' + (' when the timer ends' if rank[1] else '')}
    if re.fullmatch(r'参[与加](?:活动|比赛)?即(?:可|能)(?:领取|获得|领奖)(?:奖励)?[!！。]?', src):
        return {'eligibility': 'participation alone; no victory required'}
    if (re.fullmatch(r'(?:必得|必定获得|保证获得)[^，。；！？\n]{1,24}[!！。]?', src)
            and not re.search(r'机会|概率|可能|不一定|是否|[?？]', src)):
        reward = {'reward': 'guaranteed'}
        if '未拥有' in src and '卡' in src:
            reward['ownership'] = 'not owned; new alone is not sufficient evidence'
        elif '以下之一' in src:
            reward['selection'] = 'one of the following, not all'
            if re.fullmatch(r'(?:必得|必定获得|保证获得)以下之一[!！。:：]?', src):
                reward['agency'] = 'no player choice stated; do not add one'
        elif '此新卡' in src:
            reward['card'] = 'this specific new card'
        return reward
    if re.search(r'(?:^|[?？。！])\s*放弃(?:后|将|会|将会)?失去获得[^，。；！？\n]{1,20}的机会', src):
        return {'loss': 'opportunity to obtain, not an owned item'}
    if (re.match(r'(?:使?用(?:普通|黄金)?万能卡来?)?兑换(?:您|你)?(?:缺少|缺失|没有|未拥有)的(?:任意)?卡', src)
            or re.match(r'(?:您|你)?(?:可以?)?(?:自行)?选择(?:缺失|未拥有)的卡[片牌]?并使?用万能卡(?:进行)?兑换', src)):
        return {'receive': 'a missing card, not the item paid'}
    return {}


_PRICE = {
    # Require a positive full-price purchase and no reference to the actual discount.
    'en': (r'(?:buy|purchase|subscribe|renew|unlock).{0,65}(?:at|for) (?:the )?full price',
           r'half|discount|not|instead|without|rather|save|never'),
    'es': (r'(?:compra|comprar|suscríbete|renueva|desbloquea).{0,65}(?:a|por el) precio completo',
           r'mitad|medio|descuento|no|en vez|sin|ahorra'),
    'pt': (r'(?:compre|compra|comprar|assine|renove|desbloqueie).{0,65}(?:a|pelo|por) preço (?:integral|total)',
           r'metade|meio|desconto|não|nunca|em vez|sem|poupe'),
    'fr': (r'(?:achète|achetez|acheter|débloquez|renouvelez).{0,65}(?:au plein tarif|au prix fort)',
           r'moitié|demi|réduction|pas|jamais|au lieu|sans'),
}


def _reward_issue(facts: dict, dst: str, lang: str) -> tuple[str, str] | None:
    dst = ' '.join(dst.split()).lstrip('¡¿')

    def matches(patterns):
        return lang in patterns and re.search(rf'\b(?:{patterns[lang]})\b', dst, re.I)

    if 'price' in facts and lang in _PRICE:
        full, exception = _PRICE[lang]
        if re.search(rf'\b{full}\b', dst, re.I) and not re.search(
                rf'\b(?:{exception})\b|50\s*%|(?:½|1\s*/\s*2)\s*(?:price|off)\b|[?]|n[’\x27]t\b', dst, re.I):
            return 'semantic_price_changed', 'Half-price purchase changed to full price'

    if 'claim' in facts and lang in _CLAIM_BARE and re.fullmatch(rf'(?:{_CLAIM_BARE[lang]})[!.]?', dst, re.I):
        return 'semantic_action_condition_missing', 'Claim all lost its scope; a bare claim may mean one item'
    if 'loss' in facts and lang in _QUIT_BARE and re.fullmatch(rf'(?:{_QUIT_BARE[lang]})\s*[?!.]?', dst, re.I):
        return 'semantic_action_condition_missing', 'A bare quit prompt loses the consequence: missing the opportunity'
    if 'chest' in facts and matches(_EVERY_CHEST) and not re.search(
            r'\b(?:not|never|nicht|pas|no|não|first|erste[nmrs]?|premi(?:er|èr)\w*|primer\w*|primeir\w*)\b', dst, re.I):
        return 'semantic_action_condition_missing', 'First daily-task chest changed to every chest'
    if 'agency' in facts and (choice := matches(_CHOOSE_REWARD)) and choice.start() == 0:
        return 'semantic_reward_selection_changed', 'A guaranteed reward does not imply player choice'
    if 'eligibility' in facts and lang in _WIN_REQUIRED:
        for clause in re.split(r'[.!?;,:]+', dst):
            if (re.search(rf'\b(?:{_WIN_REQUIRED[lang]})\b', clause.strip(), re.I)
                    and not re.search(r"\b(?:not|never|no|without|nicht|pas|sin|sem|não|не)\b|n['’]t\b", clause, re.I)):
                return 'semantic_action_condition_missing', 'Participation does not require winning'
    if ('chance' in facts and lang == 'en'
            and re.search(r"\b(?:guarantees? (?:that )?you(?: will|'ll)?|guaranteed to) (?:win|get|receive)\b", dst, re.I)
            and not re.search(r"\b(?:not|no|never|cannot|chance|opportunity|attempt|entry|spin|draw|without)\b|n['’]t\b|\?", dst, re.I)):
        return 'semantic_reward_guarantee_changed', facts['chance']
    if ('reward' in facts and (risk := matches(_UNCERTAIN_REWARD))
            and not re.search(r"(?:100\s*%|\bnot (?:just )?a)\s*$", dst[:risk.start()], re.I)):
        return 'semantic_reward_guarantee_changed', 'Guaranteed reward described as uncertain'
    if 'card' in facts and re.search(
            r'\b(?:random (?:new )?card|carte (?:nouvelle )?aléatoire|(?:nueva |nova )?carta (?:nueva |nova )?'
            r'(?:aleatoria|aleatória)|zufällige (?:neue )?karte)\b', dst, re.I):
        return 'semantic_reward_selection_changed', 'A specific card is guaranteed, not a random card'
    if 'selection' in facts and re.match(
            r'(?:you get )?(?:all (?:cards|rewards|of these|of the following)|toutes ces cartes|todas estas cartas|alle diese karten)\b',
            dst, re.I):
        return 'semantic_reward_selection_changed', 'Only one of the listed rewards is guaranteed'
    if 'ownership' in facts and lang == 'en' and re.search(
            r"\bcard (?:that )?you already own\b", dst, re.I) and not matches(_MISSING_CARD):
        return 'semantic_card_eligibility_unverified', 'Already owned is the opposite of not owned'
    if 'ownership' in facts and matches(_NEW_ONLY) and not matches(_MISSING_CARD):
        return 'semantic_card_eligibility_unverified', 'Verify that new means not owned; otherwise retain the qualifier'
    if 'loss' in facts and matches(_LOSE_ITEM) and not re.search(r"\b(?:not|never|no|nicht|pas|não)\b|n['’]t\b", dst, re.I):
        return 'semantic_opportunity_changed', 'Losing the opportunity is not losing an owned reward'
    if 'receive' in facts:
        reversed_choice = lang == 'pt' and re.match(
            r'(?:podes? )?escolh(?:e|er|a) uma carta (?:que te falt[ae]|em falta) e (?:trocá-la|troca-a|troque-a) '
            r'por um (?:jóquer|curinga)\b', dst, re.I)
        reversal = matches(_REVERSED_TRADE) or reversed_choice
        negative = {'en': r"not|never|don['’]t", 'pt': r'não|nunca', 'de': r'nicht|keine',
                    'fr': r'ne|pas|jamais', 'es': r'no|nunca'}
        if reversal and not re.search(rf"\b(?:{negative[lang]})\b", dst[:reversal.start()], re.I):
            return 'semantic_exchange_direction_changed', 'Missing card is the output, not the cost'
    return None


_DAMAGE_REDUCTION_LABEL = {
    'en': r'(?:player\s+)?(?:(?:damage|dmg)\s+taken\s+reduction|reduced\s+(?:damage|dmg)\s+taken)',
    'vi': r'giảm\s+(?:sát thương|st)\s+(?:nhận vào|phải chịu|gánh chịu)',
}


def _condition_conflict(facts: dict, dst: str, lang: str) -> str:
    """Reject known contrary readings, not unfamiliar synonyms."""
    text = dst.strip().rstrip('!.。！').strip()
    # Bind the contrary predicate to its object. A daily cap can coexist with
    # per-order points, and winning a reward need not mean winning a battle.
    if 'order_points' in facts:
        limits = {'en': r'\bpoints? (?:per day|only (?:on|for) (?:the|your) first order)\b',
                  'de': r'punkte nur (?:bei|mit) (?:der|deiner) ersten bestellung\b'}
        for clause in re.split(r'[.!?;,\n]+', text):
            if lang in limits and re.search(limits[lang], clause, re.I) and not re.search(
                    r"\b(?:not|no|never|nicht|keine|each|every|all orders|per (?:completed )?order|pro bestellung|"
                    r"je bestellung|max(?:imum)?|limit|cap(?:ped)?|up to|at most)\b|/\s*orders?\b|n['’]t\b", clause, re.I):
                return facts['order_points']
    if 'completion' in facts:
        order = facts['completion'] == 'complete orders'
        accept = {'en': r'accept orders?' if order else r'accept (?:tasks?|missions?|quests?)',
                  'es': r'acepta pedidos?' if order else r'acepta (?:tareas?|misión|misiones)'}
        if (lang in accept and re.match(rf'{accept[lang]} (?:to (?:get|earn|collect)|para (?:obtener|conseguir|ganar))\b',
                                        text.lstrip('¡'), re.I)
                and not re.search(r'\b(?:complet|finish|fulfil|termin|finaliz|entreg)\w*'
                                  r'|\b(?:when|after|upon|once (?:you|they|the)|if|until|al|cuando|tras|después|si)\b', text, re.I)):
            return facts['completion'] + ', not merely accept them'
    if ('siege' in facts and lang == 'en' and re.match(
            r'(?:(?:earn|get|gain) [\w ]{1,40} by winning sieges?|win sieges? to (?:get|earn|gain))\b', text, re.I)
            and not re.search(r'\b(?:not|never|no|joining|participating|taking part)\b', text, re.I)):
        return facts['siege']
    if ('draw_order' in facts and lang == 'en' and re.match(
            r'after (?:spinning|drawing|you spin|you draw|(?:your|the) (?:first )?(?:spin|draw))'
            r'(?: (?:in )?each round)?,? (?:select|choose|pick) [\w ]{0,40}\b(?:rewards?|prizes?)\b', text, re.I)
            and not re.search(r'\b(?:before|next|following|subsequent)\b', text, re.I)):
        return facts['draw_order']
    if 'claim_period' in facts and lang == 'en' and re.match(
            r'(?:one|1) (?:successful )?claim (?:per (?:player|user) )?per (?:week|month)\b', text, re.I):
        return facts['claim_period']
    if 'payout' in facts and lang == 'en' and re.search(
            r'(?:^|[.,] )(?:all |the )?remaining rewards (?:for (?:this|the) round )?are (?:granted|issued|given|paid out) '
            r'(?:one at a time|one by one)\b(?! no longer)', text, re.I):
        return facts['payout']
    if 'exclusive' in facts and lang == 'fr' and re.match(
            r"(?:cette|la) compétence peut (?:(?:faire|prendre) effet|être active|s['’]activer) en même temps que (?:les |d['’])autres\b",
            text, re.I):
        return facts['exclusive']
    if 'state' in facts:
        commands = {'tr': r'aç|kapat', 'pl': r'włącz|wyłącz', 'en': r'enable|disable|turn (?:on|off)'}
        if lang in commands and re.fullmatch(commands[lang], text, re.I):
            return f"Show the {facts['state']} state, not a command"
        opposite = {'enabled': {'en': 'off|disabled', 'tr': 'kapalı', 'pl': 'wyłączon[aye]'},
                    'disabled': {'en': 'on|enabled', 'tr': 'açık', 'pl': 'włączon[aye]'}}
        pattern = opposite[facts['state']].get(lang)
        if pattern and re.fullmatch(pattern, text, re.I):
            return f"Reversed state: expected {facts['state']}"
    if 'promotion' in facts and lang == 'pl' and re.fullmatch(r'brak wymagań (?:do )?awansu', text, re.I):
        return facts['promotion']
    if 'extra_target' in facts:
        omitted = {'tr': (r'\b1 ek hedef\w*\b', r'rastgele|rastlantısal|tesadüf|gelişigüzel|rasgele'),
                   'pl': (r'\b1 dodatkow\w* cel\w*\b', r'\blosow|wylosow|przypadkow|na chybił trafił')}
        if lang in omitted:
            target, random = omitted[lang]
            if re.search(target, text, re.I) and not re.search(random, text, re.I):
                return facts['extra_target']
    if 'gathering' in facts:
        continuous = {'tr': (r'(?:saat boyunca|etki süresince).{0,60}toplama hızı', r'başla|başlı|giriş'),
                      'pl': (r'(?:przez \d+ godz|po użyciu).{0,60}tempo zbiorów', r'rozpocz|zacz|start|inicj')}
        if lang in continuous:
            rate, start = continuous[lang]
            if re.search(rate, text, re.I) and not re.search(start, text, re.I):
                return facts['gathering']
    return ''


def mechanic_issues(src: str, dst: str, lang: str, *, primary_en: str = "",
                    partial: bool = False) -> list[tuple[str, str]]:
    """Bind JSON strings by path, never by order or concatenated text."""
    if src.lstrip().startswith(("{", "[")) and dst.lstrip().startswith(("{", "[")):
        try:
            left, right = parse_template(src), parse_template(dst)
        except ValueError:
            pass  # Structural validation reports malformed templates independently.
        else:
            if left.is_json and right.is_json:
                issues = []
                for path, parts in left.leaves.items():
                    if path not in right.leaves:
                        continue
                    source = mechanic_text("".join(p.value for p in parts))
                    target = mechanic_text("".join(p.value for p in right.leaves[path]))
                    issues.extend(_visible_issues(source, target, lang, primary_en, partial))
                return issues
    return _visible_issues(mechanic_text(src), mechanic_text(dst), lang, primary_en, partial)


def _visible_issues(src: str, dst: str, lang: str, primary_en: str, partial: bool) -> list[tuple[str, str]]:
    """Visible text only; complex multi-clause conditions still need independent review."""
    lang = {'vn': 'vi', 'id': 'idn'}.get(lang, lang)
    reduction = _DAMAGE_REDUCTION_LABEL.get(lang)
    if (reduction and re.fullmatch(r'(?:玩家)?(?:受到|所受)伤害基础\s*[-－]?\s*百分比投放', src.strip())
            and not re.fullmatch(_DAMAGE_REDUCTION_LABEL["en"], primary_en.strip(), re.I)
            and re.fullmatch(reduction, dst.strip(), re.I)):
        return [('semantic_damage_stat_changed', 'Base damage taken percentage is not damage reduction')]
    periods = _LIMIT_PERIODS.get(lang)
    facts = _visible_facts(src, partial=partial) if not primary_en else {}
    period = facts.get('purchase_period')
    if period and periods:
        expected = {'赛季': 0, '日': 1, '天': 1, '周': 2, '星期': 2, '月': 3, '永久': 4}[period]
        found = {i for i, pattern in enumerate((*periods, _PERMANENT[lang])) if re.search(rf'\b(?:{pattern})\b', dst, re.I)}
        if found and expected not in found:
            return [('semantic_limit_period_changed', f'Purchase cap period conflicts with {period}')]
        bare = re.sub(r'%[ds]', ' ', dst).strip()
        if not found and re.fullmatch(rf'(?:{_BARE_LIMIT[lang]})?[\s:：/／×\d()（）]*', bare, re.I):
            return [('semantic_limit_period_missing', f'Standalone cap lost its qualifier: {period}')]
    elif facts and (conflict := _condition_conflict(facts, dst, lang) or contrary_reading(facts, dst, lang)):
        return [('semantic_action_condition_missing', conflict)]
    elif facts and (issue := _reward_issue(facts, dst, lang)):
        return [issue]
    if lang == 'de' and re.fullmatch(r'(?:无法|不可|不能|禁止)购买[。！!]?', src.strip()):
        if re.fullmatch(r'(?:jetzt )?kaufen[.!]?', dst.strip(), re.I):
            return [('semantic_negation_missing', 'Purchase prohibition became a purchase command')]
    return []


def gameplay_issues(source: str, target: str, lang: str, *, partial: bool = False) -> list[tuple[str, str]]:
    language = lang.lower().replace('_', '-').split('-')[0]
    return [i for i in mechanic_issues(source, target, language, partial=partial) if i[0] in GAMEPLAY_CHECKS]


def validate_gameplay(row: dict, lang: str, target: str) -> None:
    source = str(row.get('cn') or row.get('source') or '')
    if (source and row.get('source_mode') != 'en'
            and (issues := gameplay_issues(source, target, lang, partial=is_text_fragment(row)))):
        raise ValueError(f'gameplay facts require correction or review: {issues}')


_ACCOUNT = {'en': 'accounts?', 'de': 'konto|konten|accounts?', 'fr': 'comptes?', 'es': 'cuentas?',
            'pt': 'contas?', 'idn': 'akun', 'ru': r'аккаунт\w*', 'vi': 'tài khoản'}


def _leaf_slots(slots):
    leaves = {}
    for slot in slots:
        leaves.setdefault(slot.path, []).append(slot)
    return leaves.items()


def _readable_leaf(template, path, parts, values):
    replaced = {s.part_index: s.target_prefix + values[s.slot_key] + s.target_suffix for s in parts}
    return ''.join(replaced.get(i, part.value) for i, part in enumerate(template.leaves[path])
                   if part.kind == 'text')


def mixed_scope_conflicts(template, slots, lang: str, proposed: dict[str, str], selected: dict[str, str]):
    """Compare whole leaves, including fixed text and non-editable source spans."""
    language = lang.lower().replace('_', '-').split('-')[0]
    if language not in _ACCOUNT or len(slots) < 2:
        return
    for path, parts in _leaf_slots(slots):
        if not all(s.slot_key in selected for s in parts):
            continue  # Not all decision checkpoints for this leaf are available yet.
        pairs = [(s.target, proposed[s.slot_key], selected[s.slot_key]) for s in parts]
        if not (any(a != b and c == a for a, b, c in pairs)
                and any(a != b and c == b for a, b, c in pairs)
                and all(c in (a, b) for a, b, c in pairs)):
            continue  # No mixed selection or an independently rephrased fragment.
        source = parts[0].source_context
        scopes = [(r'每(?:一个|个)?(?:账号|帐号|账户)', _ACCOUNT[language])]
        scopes.extend(zip(('每赛季', '每[日天]', '每(?:周|星期)', '每月'), _LIMIT_PERIODS[language]))
        before = parts[0].target_context
        candidate = _readable_leaf(template, path, parts, proposed)
        final = _readable_leaf(template, path, parts, selected)
        for qualifier, term in scopes:
            if not re.search(qualifier, source):
                continue
            marker = re.compile(rf'\b(?:{term})\b', re.I)
            if (original := marker.search(before)) and marker.search(candidate) and not marker.search(final):
                yield path, original.group()
                break


def validate_segment_selection(template, slots, lang: str, proposed: dict[str, str], selected: dict[str, str]) -> None:
    if set(selected) != {s.slot_key for s in slots}:
        raise ValueError('incomplete segment selection')
    for path, lost in mixed_scope_conflicts(template, slots, lang, proposed, selected):
        raise ValueError(f'mixed segment selection lost scope: {lang} {path} {lost}')
    for path, parts in _leaf_slots(slots):
        validate_gameplay({'cn': parts[0].source_context}, lang, _readable_leaf(template, path, parts, selected))


_GEAR_TARGET_SLOTS = {
    'vi': (r'%s\s*(?:trang bị|món|chiếc)\b', r'\bbậc\s*%s', r'\bphẩm chất\s*%s'),
    'en': (r'%s\s*(?:items?|pieces?|gear)\b', r'\btier\s*%s', r'\b(?:quality|rarity)\s*%s'),
}
_TAGGED_RATE = re.compile(r'<color=[^>]+>\s*([+×-]?\d+(?:[.,]\d+)?%)\s*</color>', re.I)


def _misordered_gear_count(src: str, dst: str, lang: str) -> bool:
    # Identical, unnumbered printf slots consume arguments in order, irrespective of grammar.
    if (lang not in _GEAR_TARGET_SLOTS or src.count('%s') != 3 or dst.count('%s') != 3
            or '%%s' in src or '%%s' in dst or '装备' not in src):
        return False
    if not re.search(r'%s\s*阶[^%]*%s\s*品质[^%]*%s\s*[件个]', src):
        return False
    count, tier, quality = _GEAR_TARGET_SLOTS[lang]
    return bool(re.search(rf'{count}[^%]*{tier}[^%]*{quality}', dst, re.I))


_ABILITY = re.compile(r'(^|[我你他她它您谁们]|看看|试试)能不能(?!不|别)')


def is_ability_request(source: str) -> bool:
    return bool(_ABILITY.search(source))


def has_prohibition(source: str) -> bool:
    # A-not-A asks about ability. Restrict the left boundary: 技能不能使用 is a prohibition.
    clause = _ABILITY.sub(r'\1能', source)
    return bool(re.search(r'无法|不能|^不可|禁止', clause))


def semantic_constraint_issues(source: str, target: str, lang: str, *, primary_en: str = "",
                               partial: bool = False) -> list[tuple[str, str]]:
    lang = lang.lower().replace('_', '-').split('-')[0]
    if not target or not target.strip():
        return []  # Empty targets have their own structural blocker.
    issues = mechanic_issues(source, target, lang, primary_en=primary_en, partial=partial)
    src, dst = visible_text(source), visible_text(target)
    if not dst.strip():
        return issues
    if '%s' in src and _misordered_gear_count(src, dst, lang):
        issues.append(('semantic_printf_role_swapped', 'Keep unnumbered slots in order: tier, quality, count'))
    # A translated label can repeat the value already carried by a fixed colour span.
    if '%' in dst and '<color' in target.lower():
        for match in _TAGGED_RATE.finditer(target):
            rate = match[1]
            if dst.count(rate) <= src.count(rate):
                continue
            before = target[:match.start()].rstrip(' \t')
            after = target[match.end():].lstrip(' \t')
            if lang == 'en' and before.lower().endswith(' of'):
                before = before[:-3].rstrip(' \t')
            left = before.removesuffix(rate)
            adjacent = before != left and (not left or left[-1] not in '0123456789.,+×-')
            if adjacent or after.startswith(rate):
                issues.append(('duplicated_tagged_rate', f'Repeated rate next to a fixed span: {rate}'))
                break
    if lang not in CONDITION_VERBS:
        return issues
    for entity, words in ENTITY_WORDS.items():
        for match in re.finditer(re.escape(entity) + r'\s*(\d+)', src, re.I):
            number = int(match[1])
            forms = [str(number)] + ([ROMAN[number]] if 0 < number < len(ROMAN) else [])
            n = '(?:' + '|'.join(forms) + ')'
            label = '(?:' + words[lang] + ')'
            if not re.search(rf'\b{label}\s*(?:n[o.º°]*\s*)?{n}(?!\d|[A-Za-z])|(?<!\w){n}(?:st|nd|rd|th|\.?[ªº])?\s+{label}\b', dst, re.I):
                issues.append(('semantic_entity_number_missing', f'Numbered entity not preserved: {entity}{number}'))
    # Inspect action predicates, not the attack/defence stat names elsewhere.
    attack_matches = list(re.finditer(r'(?:攻击|进攻)(?!命中)[^，。；\n]{0,20}时(?!间)', src))
    attack = any(not re.search(r'(?:受到|被)[^，。；\n]{0,8}$', src[:m.start()]) for m in attack_matches)
    defend = bool(re.search(r'(?:防守|防御)[^，。；\n]{0,20}时', src))
    if attack != defend:
        expected = 'attack' if attack else 'defend'
        # Nominal stat words do not satisfy a condition; require a conditional
        # clause or an explicit action form such as "when attacking" / "al atacar".
        condition = {'en': r'\b(?:when|while|during|on|each|every)\s+(.+)', 'es': r'\b(?:al|cuando|mientras|durante|cada)\s+(.+)', 'pt': r'\b(?:ao|quando|enquanto|durante|cada)\s+(.+)'}[lang]
        clauses = re.findall(condition, dst, re.I)
        clauses = [clause for clause in clauses if any(re.search(verb,clause,re.I) for verb in CONDITION_VERBS[lang].values())]
        body = ' '.join(clauses) if clauses else dst
        if not re.search(CONDITION_VERBS[lang][expected], body, re.I):
            issues.append(('semantic_action_condition_missing', f'Expected {expected} action condition needs review'))
        if attack and re.search(r'(?:攻击|进攻)敌方', src) and not re.search(ENEMY[lang], body, re.I):
            issues.append(('semantic_enemy_scope_missing', 'Enemy ownership in attack condition is missing'))
    # Narrow explicit prohibitions. Negation elsewhere in a long sentence cannot
    # prove this proposition, so long/multi-clause content stays with deep review.
    equivalent_only = {'en': r'\bonly\s+(?:identical|matching)', 'es': r'\bsolo\b.*\bidéntic', 'pt': r'\b(?:só|somente)\b.*\bidêntic'}
    restriction_equivalent = '不是相同' in src and re.search(equivalent_only[lang], dst, re.I)
    # Rephrasing a restriction without an explicit negator must preserve both its condition and its action/object.
    restriction_equivalent = restriction_equivalent or any(
        re.fullmatch(source_pattern, src.strip()) and re.fullmatch(target_pattern, dst.strip(), re.I)
        for source_pattern, target_pattern in RESTRICTION_EQUIVALENTS[lang]
    )
    if len(src) <= 55 and not restriction_equivalent and not re.search(r'[，,；;。\n]', src) and has_prohibition(src):
        also_cannot = (lang == 'es' and re.search(r'也(?:不能|无法|不可)', src)
                       and re.match(r'^[^.!?;\n]*?\btampoco\s+(?:pued[eo]s?|pueden|podemos|podéis)\b', dst, re.I))
        if not also_cannot and not re.search(NEGATION[lang], dst, re.I):
            issues.append(('semantic_negation_missing', 'Explicit prohibition/negation needs review'))
    return list(dict.fromkeys(issues))
