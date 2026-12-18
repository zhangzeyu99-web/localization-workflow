import json

import pytest
from openpyxl import Workbook

from utils.ai_checker import format_batch_prompt, format_recheck_prompt
from utils.large_text_multilingual_pack import prepare_pack
from utils.localization_tradeoffs import copy_role, role_payload


def test_compound_purpose_keeps_scene_and_routes_only_typed_prose(tmp_path):
    from utils.large_text_multilingual_proofread import _review_row
    from utils.translation_harness import prepare_translation_harness

    book = Workbook()
    sheet = book.active
    sheet.append(["ID", "CN", "EN", "文案类型", "用途", "场景"])
    sheet.append([1, "再见。", None, "dialogue: scene 8: last turn", "按钮", "8"])
    sheet.append([2, "归途", None, "title: story chapter title. Opening dialogue: See you", None, "8"])
    sheet.append([3, "选择等级", None, None, "界面标题：剧情对白设置"])
    sheet.append([4, "继续", None, "UI: opens dialogue", None, "8"])
    sheet.append([5, "重逢", None, "剧情标题", "对白"])
    source = tmp_path / "types.xlsx"
    book.save(source)
    book.close()
    pack = prepare_pack(inputs=[source], term_base=None, history_dirs=[], target_langs=["EN"],
                        work_dir=tmp_path / "v2")
    rows = [json.loads(s) for s in pack.items_jsonl.read_text(encoding="utf8").splitlines()]
    expected = ["story", "title", "title", "general", "title"]
    assert [copy_role(r) for r in rows] == expected
    assert rows[0]["context"]["scene"] == "8"
    assert "scene" not in rows[1]["context"]
    review = [_review_row(r, str(i), ["EN"]) for i, r in enumerate(rows)]
    assert [bool(r.get("narrative_review_required")) for r in review] == [True, False, False, False, False]
    sent = role_payload({"rows": review, "target_languages": ["EN"]}, "review")[0]["rows"]
    assert sent[0]["context"]["text_type"] == "dialogue"
    assert sent[0]["context"]["type_detail"] == "scene 8: last turn"
    assert sent[1]["context"]["type_detail"].endswith("Opening dialogue: See you")
    assert not sent[1].get("ui_length")
    assert copy_role({"context": '{"text_type":"对白｜场景：门口"}'}) == "story"
    assert copy_role({"context": {"text_type": "备注：对白", "project_style": "dialogue"}}) == "general"
    assert copy_role({"context": {"text_type": "按钮：对白设置", "type": "dialogue"}}) == "control"
    ordinary = prepare_translation_harness(source, lang="en", output_dir=tmp_path / "ordinary")
    plain = [json.loads(s) for s in ordinary.workpack_path.read_text(encoding="utf8").splitlines()]
    assert [r["copy_role"] for r in plain] == expected
    assert plain[2]["ui_length_meta"]["policy"] == "hard"
    assert not plain[1]["ui_length_meta"]
    for build in (format_batch_prompt, format_recheck_prompt):
        prompt = build([dict(id=1, original="再见。", translation="Bye.",
                             text_type="dialogue: scene 8: last turn | context\nonly"),
                        dict(id=2, original="参与即可领奖", translation="Join to claim")], 1, 1)
        assert 'ROLE:story' in prompt and r'scene 8: last turn \u007c context\nonly' in prompt
        assert 'participation alone' in prompt
    from utils.large_text_multilingual_proofread import _attach_dialogue_evidence
    from utils.large_text_multilingual_executor import _request_row, _request_signature
    mixed = [dict(cn="好。", text_type=ty, context={"type": "dialogue", "scene": "X"})
             for ty in ("对白：结尾", "界面标题：对白页", "角色简介", "旁白：结尾")]
    evidence = _attach_dialogue_evidence(mixed)
    assert [bool(r.get("dialogue_evidence")) for r in evidence] == [True, False, False, True]
    assert [copy_role(_request_row(r, "k")) for r in mixed] == ["story", "title", "profile", "story"]
    assert len({_request_signature(r) for r in mixed}) == len(mixed)


def test_header_budgets_translate_review_audit_and_keep_protection():
    from utils.large_text_multilingual_executor import _validate_response
    from utils.large_text_multilingual_proofread import _validate_suggestions, _validate_audit
    row = dict(cn="选择关卡", context={"text_type": "界面标题"}, request_key="k", review_key="k")
    long = "Select the stage you would like to play"
    short = "Select stage"
    pre = role_payload(dict(rows=[row], target_languages=["EN", "VI"]), "translate")[0]["rows"][0]
    assert pre["ui_length"]["EN"] == {"budget": 22, "policy": "hard"}
    assert pre["ui_length"]["VI"]["budget"] == 23
    assert "ui_length" not in row
    for text in (long, short):
        target = dict(row, translations={"EN": text})
        fix = dict(row, current=text, lang="EN", status="KEEP", suggested=text)
        tests = [
            lambda: _validate_response([row], [dict(request_key="k", translations={"EN": text})], ["EN"]),
            lambda: _validate_suggestions([target], [dict(review_key="k", lang="EN", status="KEEP")], ["EN"]),
            lambda: _validate_audit([fix], [dict(review_key="k", lang="EN", decision="ACCEPT", final=text)]),
        ]
        for check in tests:
            if text == long:
                with pytest.raises(ValueError, match="ui_length_overflow"):
                    check()
            else:
                check()
    for ctx in [{"text_type": "章节标题"}, {"text_type": "剧情对白"}, {"text_type": "玩法说明"},
                {"text_type": "界面标题", "segment_source_context": "part"}]:
        assert "ui_length" not in role_payload({"target_languages": ["EN"], "rows": [
            dict(row, context=ctx)]}, "translate")[0]["rows"][0]
    soft = dict(row, cn="故事集")
    _validate_suggestions([dict(soft, translations={"EN": long})],
                          [dict(review_key="k", lang="EN", status="KEEP")], ["EN"])
    assert "ui_length" not in role_payload({"rows": [row]}, "blind")[0]["rows"][0]
    from utils.quality_harness import scan_cache_surface
    from utils.translation_harness import _validate_response_surface
    from utils.process_language_review import RowState, _run_ui_length_checks
    for kind in ("界面标题：选择", "章节标题：选择", "旁白", "玩法说明"):
        entry = dict(row, id=1, context={"text_type": kind}, translations={"EN": long})
        state = RowState(1, entry["cn"], long)
        state.text_type = kind
        _run_ui_length_checks({1: state}, "en")
        hard = kind.startswith("界面")
        assert (state.short_text_length_policy == "hard") == hard
        assert bool(scan_cache_surface([entry], ["EN"])["hard_blockers"]) == hard
    with pytest.raises(ValueError, match="ui_length_overflow"):
        _validate_response_surface([dict(row, id=1, source=row["cn"], newline_shape={"actual": 0, "escaped": 0})],
                                   {1: long}, "en")


def test_stale_draft_rechecks_only_one_failure_and_keeps_good_language(tmp_path):
    from utils.large_text_multilingual_executor import _execute_batch
    row = dict(cn="赛季限购", request_key="k", context={"text_type": "计数标签"})
    old = dict(request_key="k", translations={"EN": "Limit", "FR": "Limite de saison"})
    (tmp_path / "existing.json").write_text(json.dumps({"rows": [old]}), encoding="utf8")
    calls = []

    class Offline:
        def translate_batch(self, batch, langs):
            calls.append(langs)
            return [dict(request_key="k", translations={"EN": "Season limit"})]

    for repeat in (False, True):
        values, reused = _execute_batch(Offline(), [row], ["EN", "FR"], tmp_path, 2)
        assert values["k"] == {"EN": "Season limit", "FR": "Limite de saison"}
        assert reused == repeat
    assert calls == [["EN"]]


def test_mechanics_survive_every_selection_even_revert_and_keep():
    from utils.large_text_multilingual_executor import _validate_response
    from utils.large_text_multilingual_proofread import _validate_suggestions, _validate_audit
    from utils.quality_harness_rules import DEFAULT_HARD_ISSUES, check_row

    source, bad, good = "赛季限购：{0}/{1}", "Limit: {0}/{1}", "Season limit: {0}/{1}"
    row = dict(cn=source, translations={"EN": bad}, request_key="k", review_key="k")
    kind = "semantic_limit_period_missing"
    assert kind in {c.check_type for c in check_row("l", source, bad)} & DEFAULT_HARD_ISSUES
    from utils.process_language_review import RowState, _run_readability_checks
    state = RowState(1, source, bad)
    _run_readability_checks({1: state}, "en")
    assert kind in {c.check_type for c in state.issues}
    for phase in ("translate", "review", "audit"):
        field = "suggestions" if phase == "audit" else "rows"
        wire = role_payload({field: [row]}, phase)[0][field][0]
        assert wire["gameplay_facts"] == {"purchase_period": "赛季"}
        reference = dict(row, source_mode="en", translation_source="Limit: {0}/{1}")
        assert "gameplay_facts" not in role_payload({field: [reference]}, phase)[0][field][0]
    with pytest.raises(ValueError, match=kind):
        _validate_response([row], [dict(request_key="k", translations={"EN": bad})], ["EN"])
    with pytest.raises(ValueError, match=kind):
        _validate_suggestions([row], [dict(review_key="k", lang="EN", status="KEEP")], ["EN"])
    issue = dict(review_key="k", lang="EN", status="FIX", suggested=good, reason="meaning: season lost")
    _validate_suggestions([row], [issue], ["EN"])
    fix = dict(issue, cn=source, current=bad)
    answer = dict(review_key="k", lang="EN", decision="ACCEPT", final=good)
    _validate_audit([fix], [answer])
    with pytest.raises(ValueError, match=kind):
        _validate_audit([fix], [dict(answer, decision="REVERT")])
    with pytest.raises(ValueError, match=kind):
        _validate_audit([fix], [dict(answer, decision="REVISE", final=bad)])


@pytest.mark.parametrize("source,target,issue", [
    ("赛季限购：{0}/{1}", "{0}/{1}", "semantic_limit_period_missing"),
    ("必得此新卡！", "A random new card is guaranteed!", "semantic_reward_selection_changed"),
    ("必得以下之一", "All rewards guaranteed!", "semantic_reward_selection_changed"),
    ("必得一张未拥有的卡", "A card you already own is guaranteed.", "semantic_card_eligibility_unverified"),
    ("参与即可领奖", "Win the match!", "semantic_action_condition_missing"),
    ("参与即可领奖", "No charge. You must win.", "semantic_action_condition_missing"),
    ("参与即可领奖", "Win rewards just for taking part!", ""),
    ("必得此新卡！", "Get this new card, not a chance to get it.", ""),
    ("必得此新卡！", "This new card is guaranteed!", ""),
    ("必得以下之一", "One of these rewards is guaranteed.", ""),
    ("赛季限购：{0}/{1}", "Season cap: {0}/{1}", ""),
])
def test_facts_distinguish_positive_negative_and_terse(source, target, issue):
    from utils.semantic_constraints import gameplay_issues

    assert [kind for kind, _ in gameplay_issues(source, target, "EN")] == ([issue] if issue else [])


def test_scene_cannot_authorize_retranslation_or_discard_a_veto():
    from utils.large_text_multilingual_pack import _is_retranslate_marked

    assert not _is_retranslate_marked(["重译"], "dialogue: 不重译")
    assert not _is_retranslate_marked([], "剧情对白：旧版【中文修改】")
    assert _is_retranslate_marked(["重译"], "对白：重逢")


@pytest.mark.parametrize("line_break", ["\n", r"\n"])
def test_single_line_control_cannot_bypass_budget_with_a_line_break(line_break):
    from utils.localization_tradeoffs import validate_review_length

    row = {"cn": "选择关卡", "text_type": "界面标题"}
    split = "Select" + line_break + "stage"
    with pytest.raises(ValueError, match="ui_length_overflow"):
        validate_review_length(row, "EN", split, split)
    validate_review_length(dict(row, cn="选择" + line_break + "关卡"), "EN", split, split)
    validate_review_length(row, "EN", split, "Select stage")


@pytest.mark.parametrize("decision", ["ACCEPT", "REVERT", "REVISE"])
def test_routed_dialogue_needs_evidence_for_the_actual_selection(decision):
    from utils.large_text_multilingual_proofread import _validate_audit

    fix = dict(review_key="r", lang="EN", cn="小心！", current="Careful!", suggested="Watch out!",
               semantic_check_required=True, narrative_review_required=True)
    selected = fix["current"] if decision == "REVERT" else fix["suggested"]
    receipt = dict(review_key="r", lang="EN", decision=decision, final=selected)
    with pytest.raises(ValueError, match="semantic evidence"):
        _validate_audit([fix], [receipt])
    receipt["semantic_check"] = dict(target_text=selected, source_meaning="a warning", final_meaning="a warning",
                                     meaning_preserved=True, roles_preserved=True, tone_preserved=True)
    reading = dict(text="Wait!", meaning="a warning", predicate_object="warning", tone="urgent")
    receipt["independent_target_reading"] = reading
    with pytest.raises(ValueError, match="selected final"):
        _validate_audit([fix], [receipt])
    reading["text"] = selected
    _validate_audit([fix], [receipt])


def test_editorial_constraints_reach_all_three_transports_without_contaminating_blind_read(tmp_path, monkeypatch):
    from utils.large_text_multilingual_executor import OpenAICompatibleClient, _partition_requests

    config = tmp_path / "offline.json"
    config.write_text('{"base_url":"https://example.invalid","model":"offline"}', encoding="utf8")
    client = OpenAICompatibleClient(config)
    sent = []

    def capture(url, body, headers):
        system, content = json.loads(body)["messages"]
        sent.append((system["content"], json.loads(content["content"])))
        return json.dumps({"choices": [{"message": {"content": '{"rows":[]}'}}]})

    monkeypatch.setattr(client, "_post_json_bytes", capture)
    rows = [dict(cn="奥", context={"text_type": "角标"}),
            dict(cn="必得一张新卡", context={"text_type": "玩法说明"})]
    client.translate_batch([dict(row, request_key=str(i)) for i, row in enumerate(rows)], ["EN"])
    review = [dict(row, review_key=str(i), translations={"EN": "Ult"}) for i, row in enumerate(rows)]
    client.review_batch(review, ["EN"])
    client.audit_batch([dict(row, lang="EN", status="KEEP", current="Ult", suggested="Ult") for row in review])
    assert len(sent) == 3
    for index, (policy, payload) in enumerate(sent):
        delivered = payload.get("rows", payload.get("suggestions"))
        assert [row["copy_role"] for row in delivered] == ["badge", "rule"]
        assert "ui_length" not in delivered[1]
        if index:
            limit = delivered[0]["ui_length"]["EN"]
            assert limit["policy"] == "soft" and limit["current"] == 3 and limit["budget"] > 3
            assert ("suggested" in limit) == (index == 2)
        assert "No badge word budget" in policy
        assert delivered[1]["gameplay_facts"]["reward"] == "guaranteed"
        assert "ui_length" in delivered[0]
    assert all("copy_role" not in row for row in review)
    assert role_payload({"rows": review}, "blind") == ({"rows": review}, "")
    budget = len(json.dumps({"rows": review}, ensure_ascii=False, separators=(",", ":")))
    assert _partition_requests(review, max_rows=4, max_chars=budget) == [[review[0]], [review[1]]]
    assert all("copy_role" not in row for row in review)
