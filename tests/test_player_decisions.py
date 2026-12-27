"""Adversarial neighbors: classify the relation, not a substring or a word count."""
import pytest

from utils.editorial_focus import focus_reasons
from utils.large_text_multilingual_gate import pair_integrity_issues
from utils.large_text_multilingual_executor import _validate_response
from utils.large_text_multilingual_proofread import _segment_review_row, _validate_audit, _validate_suggestions
from utils.localization_tradeoffs import role_payload, transport_row, validate_new_expansion
from utils.semantic_constraints import gameplay_issues, validate_gameplay, validate_segment_selection
from utils.structured_text_template import aligned_review_slots
from utils.source_reference import classify_english_reference
from utils.translation_harness import _newline_shape, _validate_response_surface


def test_explicit_primary_source_survives_final_workbook_scan(tmp_path):
    from openpyxl import Workbook
    from utils.quality_harness import scan_workbook

    path = tmp_path / "primary.xlsx"
    wb = Workbook()
    sheet = wb.active
    sheet.append(["ID", "CN", "EN", "PT"])
    sheet.append([1, "解锁赛季进度", "Complete season progress", "Conclua o progresso da temporada"])
    sheet.append([2, "获得{0}个", "Get {0}", "Recebe {0}"])
    wb.save(path)

    def scan(mode):
        return scan_workbook(path, lang="pt", auto_discover_terms=False, source_mode=mode)

    for mode in ("cn", "cn+en"):
        assert scan(mode).issue_counts["semantic_action_condition_missing"] == 1
    result = scan("en")
    assert result.passed and result.rows_scanned == 2
    sheet["D3"] = "Recebe"
    wb.save(path)
    assert not scan("en").passed
    for invalid in (None, "中文", "=C3", "#N/A"):
        sheet["C2"] = invalid
        wb.save(path)
        with pytest.raises(ValueError, match="usable English"):
            scan("en")
    sheet["E1"] = "English"
    wb.save(path)
    with pytest.raises(ValueError, match="distinct English"):
        scan("en")


@pytest.mark.parametrize("start,end", [
    ("<b>", "</b>"), ("<color=#<@1>>", "</color>"), ("[color=#123456]", "[/color]"),
])
def test_inline_styles_do_not_hide_the_recipient_or_change_source_priority(start, end):
    cn = f"降低{start}英雄{end}受到的伤害"
    wrong = f"Reduces damage dealt by {start}heroes{end}"
    right = f"Reduces damage taken by {start}heroes{end}"
    row = dict(cn=cn, translations={"EN": wrong})
    assert classify_english_reference(wrong, primary_cn=cn).status.startswith("conflict:")
    assert classify_english_reference(right, primary_cn=cn).text == right
    assert classify_english_reference(wrong).text == wrong
    assert transport_row(row, "review")["gameplay_facts"].get("damage_recipient")
    assert not pair_integrity_issues(row, "EN", right)
    assert "semantic_action_condition_missing" in {k for k, _ in pair_integrity_issues(row, "EN", wrong)}
    with pytest.raises(ValueError, match="gameplay facts"):
        validate_gameplay(row, "EN", wrong)
    validate_gameplay(dict(row, source_mode="en", translation_source=wrong), "EN", wrong)
    assert pair_integrity_issues(row, "EN", right.replace(end, ""))


def test_relative_time_belongs_to_the_whole_string_not_an_isolated_styled_span():
    cn = "<b>明日登录：</b>立即领取奖励<br>"
    translated = "<b>Ao entrar:</b> Receba a recompensa amanhã<br>"
    template, slots = aligned_review_slots(cn, translated)
    slot = slots[1]
    row = _segment_review_row({"cn": cn}, "root:segment:1", {"PT": slot}, ["PT"])
    assert not transport_row(row, "review").get("gameplay_facts", {}).get("payout_now")
    key = dict(review_key=row["review_key"], lang="PT")
    _validate_suggestions([row], [dict(key, status="KEEP")], ["PT"])
    _validate_audit([dict(row, status="KEEP", lang="PT", current=slot.target)], [dict(key, decision="ACCEPT")])
    values = {s.slot_key: s.target for s in slots}
    validate_segment_selection(template, slots, "PT", values, values)
    _, changed = aligned_review_slots(cn.replace("明日", ""), translated)
    with pytest.raises(ValueError, match="gameplay facts"):
        validate_segment_selection(template, changed, "PT", values, values)


def test_neighboring_json_entries_cannot_cancel_each_others_time_conditions():
    cn = '{"date":"明天领取奖励","offer":["现在购买立即领取奖励"]}'
    good = '{"offer":["Compre e receba a recompensa agora."],"date":"Receba a recompensa amanhã."}'
    bad = good.replace("agora", "amanhã")
    assert not gameplay_issues(cn, good, "pt")
    assert gameplay_issues(cn, bad, "pt")
    assert "semantic_action_condition_missing" in {kind for kind, _ in pair_integrity_issues({"cn": cn}, "PT", bad)}


@pytest.mark.parametrize("cn,lang,target", [
    ("解锁关卡进度", "pt-BR", "Conclua o nível para desbloquear o progresso."),
    ("完成挑战进度", "EN", "Complete the challenge progress."),
    ("材料可兑换任意稀有卡片。", "ES", "Canjéalo por cualquier carta rara."),
    ("代币可兑换任意卡片。", "ES", "Canjéalo por cualquier carta común o rara."),
    ("可兑换任意卡片。", "ES", "Cámbialo por cualquier carta rara. O por una común."),
    ("可兑换任意卡片。", "ES", "Canjéalo hasta por cualquier carta común."),
    ("可兑换任意卡片，只限普通品级。", "PT", "Troque por qualquer carta comum."),
    ("代币可兑换任意卡片。", "EN", "Exchange for any card, not just for any common card."),
    ("代币可兑换任意卡片。", "PT", "Troque por qualquer carta, seja comum ou rara."),
    ("从稀有卡中兑换任意一张卡片。", "EN", "Exchange for any rare card."),
    ("<b>仅限稀有卡</b>：<i>可兑换任意卡片</i>", "EN", "<b>Rare cards only</b>: <i>Trade for any rare card</i>"),
    ("在普通卡池内可兑换任意卡牌", "PT", "Troque por qualquer carta comum."),
    ("代币可兑换任意卡片。", "ES", "No canjees las fichas solo por cualquier carta rara."),
    ("无需完成支线任务，主线必做。", "IDN", "Misi sampingan opsional. Misi utama wajib."),
    ("无需完成任务的规则已失效", "IDN", "Misi wajib."),
    ("已取消“次数用尽后，本轮无法再抽中该格”的限制。", "EN",
     "The restriction is gone. Once the slot reaches its limit, you can still land on it this round."),
    ("无需先完成新手任务", "IDN", "Misi ini tidak wajib."),
    ("无需完成任务？", "ID", "Tugas ini wajib?"),
    ("无需完成任务", "IDN", "Tidak ada tugas wajib."),
    ("领奖并非无需完成任务", "IDN", "Misi ini wajib."),
    ("不要求完成所有任务", "IDN", "Misi utama wajib."),
    ("次数耗尽后，本轮无法再抽中该格。", "EN", "Once a slot reaches its limit, you can still land on another slot."),
    ("次数耗尽后，本轮无法再抽中该格。", "EN", "Once a slot reaches its limit, you can't land on it again this round."),
    ("次数耗尽后，本轮无法再抽中该格。", "EN", "You can still land on it this round until the slot reaches its limit."),
    ("次数耗尽后，本轮无法再抽中该格。", "EN", "It's false that once the slot reaches its limit, you can still land on it this round."),
    ("降低英雄受到的伤害", "PT", "Reduz o dano que os inimigos causam aos heróis."),
    ("降低英雄受到的伤害", "EN", "Reduces damage taken by your heroes."),
    ("降低英雄造成的全部伤害", "ES", "Reduce el daño que los héroes causan."),
    ("立即获得奖励", "PT", "Recebe a recompensa e volta amanhã."),
    ("购买后立即获得奖励", "PT", "Recebe a recompensa agora. Volta para receber a recompensa amanhã."),
    ("禁止立即领取奖励", "PT", "Recebe a recompensa amanhã."),
    ("明早登录立即领取奖励", "PT", "Recebe a recompensa amanhã."),
    ("立即获得奖励，明天可再领一份", "pt-PT", "Recebe o prémio agora e recebe o presente amanhã."),
    ("购买后立即获得奖励", "PT", "Não precisas de esperar para receber a recompensa amanhã."),
])
def test_do_not_block_legitimate_paraphrases_or_unrelated_conditions(cn, lang, target):
    assert not gameplay_issues(cn, target, lang)


@pytest.mark.parametrize("source,lang,bad,good", [
    ("解锁挑战进度", "EN", "Finish your challenge progress", "Unlock challenge progress"),
    ("解锁<color=red>赛季</color>进度", "EN", "Complete <color=red>season</color> progress",
     "Unlock <color=red>season</color> progress"),
    ("代币可在活动中兑换任意卡片。", "PT", "Troca fichas no evento por qualquer carta rara.",
     "Troca fichas no evento por qualquer carta."),
    ("购买后立即领取奖励", "PT", "Compra agora e recebe a recompensa amanhã.", "Compra e recebe a recompensa já."),
    ("减少英雄受到的伤害", "EN", "Reduces the damage dealt by heroes", "Reduces the damage taken by heroes"),
    ("可换取任何卡片", "PT", "Troque por qualquer carta comum.", "Troque por qualquer carta."),
    ("可换取任何卡片", "ES", "Cámbialo por cualquier carta rara.", "Cámbialo por cualquier carta."),
    ("无需完成主线任务", "IDN", "Misi utama wajib.", "Misi utama tidak wajib."),
    ("剩余次数用尽后，本轮不能再抽到此格", "EN", "When this slot hits its limit, you can land on it again this round.",
     "When this slot hits its limit, it is out for this round."),
    ("减少我方英雄受到的伤害", "ES", "Reduce el daño que los héroes infligen.", "Reduce el daño que reciben tus héroes."),
    ("立刻领取赠礼", "PT", "Recebe o presente no dia seguinte.", "Recebe o presente já."),
])
def test_same_relation_at_review_audit_and_reversion(source, lang, bad, good):
    key = dict(review_key="example", lang=lang)
    row = dict(cn=source, translations={lang: bad}, review_key=key["review_key"], text_type="玩法说明")
    for stage in ["translate", "review", "audit"]:
        request = transport_row(dict(row, current=bad, lang=lang), stage, [lang])
        assert request["gameplay_facts"]
    validate_gameplay(dict(row, source_mode="en", reference_en=bad), lang, bad)
    ordinary = [dict(source=source, id=1, newline_shape=_newline_shape(source), text_type="玩法说明")]
    batch = [dict(row, request_key="one")]
    reply = [dict(request_key="one", translations={lang: bad})]
    with pytest.raises(ValueError, match="gameplay facts"):
        _validate_response_surface(ordinary, {1: bad}, lang)
    _validate_response_surface(ordinary, {1: good}, lang)
    with pytest.raises(ValueError, match="gameplay facts"):
        _validate_response(batch, reply, [lang])
    # A user-supplied flawed baseline must still reach review for correction.
    assert _validate_response(batch, reply, [lang], structural_only=True)["one"][lang] == bad
    with pytest.raises(ValueError, match="gameplay facts"):
        _validate_suggestions([row], [dict(key, status="KEEP")], [lang])
    _validate_suggestions([row], [dict(key, status="FIX", suggested=good)], [lang])
    fix = dict(key, cn=source, current=bad, status="FIX", suggested=good)
    _validate_audit([fix], [dict(key, decision="ACCEPT")])
    for decision in ["REVISE", "REVERT"]:
        with pytest.raises(ValueError, match="gameplay condition"):
            _validate_audit([fix], [dict(key, decision=decision, final=bad)])


@pytest.mark.parametrize("source,kind,lang,before,after", [
    ("集齐所有新图纸！", "界面标题", "TH", "สะสมแบบแปลนใหม่เอี่ยมทั้งหมด!", "สะสมแบบแปลนใหม่ทั้งหมด!"),
    ("挑战结束", "状态标签", "TH", "การท้าทายสิ้นสุดแล้ว", "การท้าทายจบแล้ว"),
    ("使用代币换奖", "玩法说明", "PT", "Toque para usar as fichas para resgatar prémios.", "Troque fichas por prémios."),
    ("每回合获得奖励", "玩法说明", "EN", "Each round awards a reward.", "Earn a reward each round."),
])
def test_below_limit_comparison_separates_draft_and_short_candidate(source, kind, lang, before, after):
    row = dict(cn=source, text_type=kind, lang=lang, translations={lang: before}, current=before, suggested=after)
    for stage in ["review", "audit"]:
        fields = transport_row(row, stage)
        flags = fields["fit_checks"][lang]
        assert "compare_direct" in flags["draft"]
        assert "compare_direct" not in flags.get("candidate", [])
        assert fields["translations"][lang] == before and row["suggested"] == after
    for prose in ["对白", "公告", "角色简介"]:
        assert "fit_checks" not in transport_row(dict(row, text_type=prose), "review")


@pytest.mark.parametrize("kind,source,lang,draft", [
    ("道具名", "光之堂", "FR", "Temple de la lumière"),
    ("界面标题", "风暴门", "ES", "Puerta de la tormenta"),
    ("棋子名", "玫瑰园", "DE", "Garten mit Wildrosen"),
    ("", "强化护盾III", "EN", "Advanced Barriers III"),
])
def test_compact_names_keep_width_in_qa_not_a_rewrite_prompt(kind, source, lang, draft):
    row = dict(text_type=kind, cn=source, translations={lang: draft})
    assert "ui_wide:" + lang in focus_reasons(row)
    assert "fit_checks" not in transport_row(row, "review")
    fixed = dict(row, context={"text_type": kind, "ui_layouts": {"translations": {lang: "fixed"}}})
    assert "ui_wide" in transport_row(fixed, "review")["fit_checks"][lang]["draft"]


def test_width_or_comparison_only_is_not_a_reason_to_edit():
    row = dict(cn="领取", text_type="按钮", translations={"EN": "Claim"})
    for reason in ("compare_direct", "meaning: compare_repetition", "fit_checks: ui_wide",
                   "meaning: ui_narrow", "meaning: ui_wide:EN", "format: ui_break:PT-BR, ui_variable:de"):
        with pytest.raises(ValueError, match="concrete"):
            validate_new_expansion(row, dict(reason=reason, lang="EN", suggested="Get"), "review")
        for decision in ("ACCEPT", "REVISE"):
            with pytest.raises(ValueError, match="concrete"):
                validate_new_expansion(dict(row, current="Claim"),
                                       dict(reason=reason, decision=decision, final="Claim rewards"), "audit")
    validate_new_expansion(row, dict(reason="meaning: the action claims all pending gifts", lang="EN",
                                     suggested="Claim all"), "review")
    assert role_payload({"rows": [row]}, "blind") == ({"rows": [row]}, "")


def test_player_question_never_hides_the_short_control_or_counter_comparison():
    for draft, cue in [("Start next round", "ui_wide"), ("Start\nnext round", "ui_break")]:
        row = dict(cn="下一轮", translations={"EN": draft})
        review = transport_row(row, "review")
        assert review["player_checks"] and cue in review["fit_checks"]["EN"]["draft"]
    row = dict(cn="赢得3场", translations={"EN": "Win a total of 3 games"})
    assert "compare_direct" in transport_row(row, "review")["fit_checks"]["EN"]["draft"]
    for draft in ("Win 3 games", "Win 3 matches"):
        assert "fit_checks" not in transport_row(dict(row, translations={"EN": draft}), "review")


def test_report_preserves_fixed_and_flexible_control_evidence():
    from utils.process_language_review import RowState
    from utils.process_language_outputs import _build_report_sheets

    states = {}
    for index, layout in enumerate(("fixed", "flexible", "unknown"), 1):
        state = RowState(index, "返回", "Return home")
        state.text_type = "按钮"
        state.ui_context = {"ui_layouts": {"translations": {"EN": layout}}}
        states[index] = state
    report = _build_report_sheets(states, [], "example.xlsx", "en")
    signals = report["复核建议"].set_index("ID")["核对项（不自动修改）"].to_dict()
    assert "ui_wide" in signals[1]
    assert "ui_" not in signals.get(2, "")
    assert "ui_narrow" in signals[3]


def test_spoken_effect_is_a_question_for_reviewers_never_a_fact_for_blind_readers():
    from utils.ai_checker import _review_roles

    row = dict(cn="告诉她……我是说，先问她。", text_type="对白：码头")
    for stage in ("translate", "review", "audit"):
        field = "suggestions" if stage == "audit" else "rows"
        payload = {field: [row]}
        wire, _ = role_payload(payload, stage)
        cue = wire[field][0]["editorial_check"]
        assert "pause" in cue and "referred to" in cue
        assert "ui_length" not in wire[field][0] and "editorial_check" not in row
        assert role_payload(payload, "blind") == (payload, "")
    labels, _ = _review_roles([dict(row, original=row["cn"])], "EN")
    assert "referred to" in labels[0]
    for extra in (dict(text_type="旁白"), dict(text_type="称号"), dict(source_mode="en"),
                  dict(cn="早安！"), dict(review_key="root:segment:1")):
        assert "editorial_check" not in transport_row(dict(row, **extra), "review")


def test_unknown_width_stays_local_but_explicit_pressure_is_still_visible():
    from utils.editorial_focus import focus_plan
    from utils.ui_fit_risk import fit_risk

    row = dict(cn="购买", text_type="按钮", translations={"EN": "Buy credits"})
    assert not fit_risk("购买", "Buy credits", "EN", "control")
    assert "ui_narrow:EN" in focus_plan([row])["by_reason"]
    assert "ui_narrow:EN" not in focus_reasons(row)
    assert "fit_checks" not in transport_row(row, "review")
    flexible = dict(row, context={"ui_layouts": {"translations": {"EN": "flexible"}}})
    assert "ui_narrow:EN" not in focus_plan([flexible])["by_reason"]
    assert "ui_narrow:EN" not in focus_plan([dict(row, text_type="对白")])["by_reason"]
    for text, flag in [("Buy\nnow", "ui_break"), ("Hi {player}", "ui_variable")]:
        control = dict(row, cn="嗨 {player}" if "{" in text else "购买", translations={"EN": text})
        assert flag in transport_row(control, "review")["fit_checks"]["EN"]["draft"]
