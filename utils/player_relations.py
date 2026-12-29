"""Source-bound player outcomes and explicit contrary readings, not preferred wording."""
from __future__ import annotations

import re


def player_relations(source: str) -> dict[str, str]:
    """A question, changed rule or multiple possible referents needs a reader."""
    if re.search(r"[?？]|改为|调整为|变更为|取消|失效|废止|已移除|旧规则|原本|过去|原先|除外|例外|但|除了|并非|不是|禁止|不再要求", source):
        return {}
    facts = {}
    if re.fullmatch(r"(?:立即|直接)?解锁(?:活动|赛季|挑战|关卡|任务)?进度[!！。]?", source):
        facts["access"] = "unlock progress; not complete it"
    if (re.search(r"(?:兑换|换取)(?:任意|任何)(?:一张)?卡[片牌]?"
                  r"(?:[.，,。；;\s]+有效期[为：:\s]*\d+\s*(?:小时|天|[hHdD]))?[。.!！]?$", source)
            and not re.search(r"不|无法|只能|仅限|限定|稀有度|品质|指定|未拥有|卡池|范围内|"
                              r"卡(?:片|牌)?(?:中|内|里)|(?:普通|稀有|史诗|传说)卡[：:，,]", source)
            and len(re.findall(r"兑换|换取", source)) == 1):
        facts["card_pool"] = "any card; do not add a rarity restriction"
    if (re.search(r"(?:不要求|不需要|无须|无需)(?:先|提前|预先)?完成"
                  r"(?:线索|每日|每周|日常|主线|支线|新手|引导|该|这个|此)?任务", source)
            and source.count("任务") == 1 and not re.search(r"必[须做]|仍需|前提|除非|无需完成任务的", source)
            and len(re.findall(r"主线|支线|每日|每周|日常|新手|引导|线索", source)) < 2):
        facts["task_gate"] = "task completion is not required first"
    if (re.search(r"(?:剩余|可用)?次数(?:用完|耗尽|用尽)(?:后|时)[，,。；;\s]*"
                  r"(?:本轮|本回合)(?:将)?(?:不再|无法再|不能再)(?:抽中|抽到)(?:该|此|同一)格", source)
            and not re.search(r"重置|恢复|下轮|下一轮|其他格|其余格|另一个", source)):
        facts["depleted"] = "no more hits on the exhausted slot this round"
    if re.fullmatch(r"(?:战斗中)?(?:减少|降低)(?:我方)?英雄(?:受到|所受)的?(?:全部|所有)?伤害[!！。]?", source):
        facts["damage_recipient"] = "heroes take the damage, not deal it"
    if (re.search(r"(?:^|[，,。！!；;]\s*)(?:合并|合成)(?:后)?(?:可(?:以)?|会|将)?"
                  r"(?:累加(?:剩余)?使用次数|(?:剩余)?使用次数(?:会|将)?(?:相加|累加))[。！!.\s]*$", source)
            and source.count("次数") == 1):
        facts["merge_uses"] = "combine the use counts by addition; not just more uses or a doubling"
    if (re.search(r"(?:立即|立刻|即刻)(?:获得|领取|收到)(?:赠送|额外|所有)?(?:奖励|赠礼|礼物)", source)
            and not re.search(r"次日|明[天早晚日晨]|翌日|第二天|延迟|下[一周月]|无法|不|未|取消|可在|之前", source)
            and len(re.findall(r"奖励|赠礼|礼物", source)) == 1):
        facts["payout_now"] = "receive the reward immediately; not on a later day"
    return facts


# Require both the changed predicate and its argument. E.g. a task may
# unlock progress after completion, and a slot may be available next round.
_COMPLETE = {
    "pt": r"(?:conclu(?:a|i|ir)|complet(?:a|e|ar)|finaliz(?:a|e|ar)) (?:o )?progresso(?: d[ao] \w+)?",
    "es": r"(?:completar?|finalizar?) (?:el )?progreso(?: del? (?:la )?\w+)?",
    "en": r"(?:complete|finish) (?:the |your )?(?:(?:event|season|challenge|quest|level) )?progress",
}
_RARITY = {
    "es": r"(?:canj[eé]a|(?:inter)?c[aá]mbia)\w* [^.;!?]{0,48}\bpor cualquier carta (?:común|normal|rara|épica|legendaria)",
    "pt": r"(?:troca|troque|permut|resgat)\w* [^.;!?]{0,48}\bpor qualquer carta (?:comum|normal|rara|épica|lendária)",
    "en": r"(?:exchange|redeem|trade)\w* [^.;!?]{0,48}\bfor any (?:common|normal|rare|epic|legendary) card",
}
_OUTGOING = {
    "pt": (r"(?:reduz|reduzir|diminui) (?:todo )?o dano (?:que (?:os )?heróis (?:causam|infligem)"
           r"|(?:causado|infligido) pelos heróis)(?: em (?:combate|batalha))?"),
    "es": r"reduce (?:todo )?el daño (?:que (?:los )?héroes (?:causan|infligen)|(?:causado|infligido) por los héroes)",
    "en": r"reduces? (?:all )?(?:the )?damage (?:dealt by (?:the |your )?heroes|(?:the |your )?heroes deal)(?: in battle)?",
}
_UNSPECIFIED_MERGE = {
    "en": (r"merge(?: them)? (?:for more uses|to (?:get more uses|"
           r"(?:double|increase) (?:the |their )?(?:number of )?uses))"),
    "fr": r"fusionn(?:ez|e|er) pour (?:obtenir )?plus d['’]utilisations",
    "es": r"(?:combina|fusiona) para (?:obtener |tener )?más usos",
    "pt": r"(?:combin[ae]|fund[ae]|junt[ae]) para (?:obter |ter )?mais usos",
    "de": r"(?:kombiniere|fusioniere|verschmelze) für mehr (?:einsätze|anwendungen|nutzungen)",
    "tr": r"daha fazla kullanım için birleştir",
    "ru": r"объедините(?: их)?, чтобы получить больше использований",
    "vi": r"(?:ghép|hợp nhất) để có thêm lượt (?:dùng|sử dụng)",
    "th": r"(?:รวม|ผสาน)เพื่อเพิ่มจำนวนครั้ง(?:ใน)?การใช้(?:งาน)?",
}
_SUM_EVIDENCE = {
    "en": (r"\b(?:uses?|counts?)\b.{0,42}\b(?:added|sum(?:s|med)?|stack\w*|combin\w*|together)\b|"
           r"\b(?:add\w*|sum(?:s|med)?|stack\w*|combin\w*)\b.{0,42}\b(?:uses?|counts?)\b"),
    "fr": r"\b(?:cumul|addition|ajout|somme)\w*",
    "es": r"\b(?:sum|acumul)\w*",
    "pt": r"\b(?:som|acumul)\w*",
    "de": r"\w*(?:addier|zusammen|summier)\w*",
    "tr": r"\b(?:topla|ekle)\w*",
    "ru": r"\b(?:сумм|склад|слож)\w*",
    "vi": "cộng",
    "th": "รวมกัน|บวก",
}
_DEPLETED = re.compile(
    r"(?:^|[.!;] )(?:(?:once|after|when) (?:a|the|this|that) slot (?:reaches|hits|has reached) its limit"
    r"|(?:the|this|that) slot has reached its limit)[.,;: ]+"
    r"you can (?:still )?land on (?:it|(?:the same|this|that) slot) (?:again )?(?:in )?this round$"
)
_MANDATORY = re.compile(
    r"(?:^|[.;:·!]\s*)(?:tugas|misi)(?: (?:petunjuk|harian|mingguan|utama|ini|itu))? "
    r"(?:wajib(?: diselesaikan)?|harus diselesaikan)(?: dulu| terlebih dahulu)?"
    r"(?=$|[.!;]| untuk (?:menge?)?klaim hadiah\b)"
)
_DELAYED = re.compile(
    r"(?:^|[.,;:] | e | para )(?:receba|recebe|receber|ganhe|ganhar|obtenha|obter) "
    r"(?:uma? |o |a )?(?:recompensa|brinde|presente|prémio|prêmio) (?:só )?(?:amanhã|no dia seguinte)(?:[!.]|$)"
)


def contrary_reading(facts: dict, target: str, lang: str) -> str:
    """Return the first contradicted fact. Absence of a term proves nothing."""
    if not facts.keys() & {"access", "damage_recipient", "card_pool", "task_gate", "depleted", "payout_now", "merge_uses"}:
        return ""
    text = " ".join(target.casefold().split()).strip("¡!.")
    if "?" in text:
        return ""
    if "merge_uses" in facts and lang in _UNSPECIFIED_MERGE:
        # A separate description can carry the sum. Only flag a bare replacement instruction.
        action = re.split(r"[.!]\s+", text)[-1].lstrip("¡")
        prefix = text[:-len(action)]
        if (re.fullmatch(_UNSPECIFIED_MERGE[lang], action)
                and ("double" in action or not re.search(_SUM_EVIDENCE[lang] + r"|[+=]", prefix))):
            return facts["merge_uses"]
    for key, patterns in (("access", _COMPLETE), ("damage_recipient", _OUTGOING)):
        if key in facts and lang in patterns and re.fullmatch(patterns[lang], text):
            return facts[key]
    if ("card_pool" in facts and lang in _RARITY
            and re.search(rf"\b{_RARITY[lang]}(?:[.;!] (?:v[aá]lid\w*|expires?) .*)?$", text)
            and not (lang != "pt" and re.search(r"\bno\b", text))
            and not re.search(r"\b(?:not|never|não|nunca|including|inclu\w*|hasta|até|even|except\w*|exceto|"
                              r"instead|rather)\b|n['’]t\b", text)):
        return facts["card_pool"]
    if "task_gate" in facts and lang == "idn" and _MANDATORY.search(text):
        return facts["task_gate"]
    if "depleted" in facts and lang == "en" and _DEPLETED.search(text):
        return facts["depleted"]
    if ("payout_now" in facts and lang == "pt" and (delayed := _DELAYED.search(text))
            and not re.search(r"\b(?:não|nunca|sem|se|nem|em vez)\b", text)
            # 'Compra agora' does not make a next-day payout immediate.
            and not re.search(r"\b(?:receb|ganh|obt)\w* [^.;!]{0,40}\b(?:já|agora|imediatamente|hoje)\b",
                              text[:delayed.start()])):
        return facts["payout_now"]
    return ""
