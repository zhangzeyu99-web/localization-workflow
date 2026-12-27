"""Offline checks of editorial choices, not an assertion of live translation quality."""
import json
from pathlib import Path

import pytest

from narrative_fixtures import narrative_receipts
from utils.large_text_multilingual_executor import OpenAICompatibleClient, _write_jsonl
from utils.large_text_multilingual_proofread import (
    _attach_dialogue_evidence, _target_neighbors, _validate_audit, run_deep_proofread,
)
from utils.large_text_multilingual_runner import build_manifest
from utils.localization_tradeoffs import validate_new_expansion
from utils.quality_harness import score_review_predictions
from utils.relay_runtime import RelayRuntime


def test_shortening_is_a_readability_choice_not_a_score_for_removed_characters():
    cases = [
        dict(name="button", cn="领取", lang="EN", text_type="按钮", target="Click to claim", reference="Claim",
             expected_action="FIX"),
        dict(name="badge", cn="奥", lang="EN", text_type="角标", target="Ult", reference="Ult", expected_action="KEEP"),
        dict(name="rule", cn="参与即可领奖", lang="EN", text_type="玩法说明", target="Join to claim",
             reference="Join to claim", expected_action="KEEP"),
    ]
    replies = [{"name": "button", "status": "FIX", "suggested": "Claim"},
               {"name": "badge", "status": "KEEP"}, {"name": "rule", "status": "KEEP"}]
    good = score_review_predictions({"review_cases": cases}, replies)
    assert good.passed and good.to_dict()["review_metrics"]["verified_shortening"] == 1
    replies[1].update(status="FIX", suggested="Ultimate")
    replies[2].update(status="FIX", suggested="Win")
    bad = score_review_predictions({"review_cases": cases}, replies)
    assert not bad.passed
    assert bad.review_metrics["changed_good_text"] == 2
    assert bad.review_metrics["compact_keep_expanded"] == bad.review_metrics["shortened_with_fact_risk"] == 1
    row = dict(cases[0], translations={"EN": "Click to claim"})
    fix = dict(lang="EN", suggested="Claim", reason="The button itself supplies the click action.")
    validate_new_expansion(row, fix, "review")
    with pytest.raises(ValueError, match="reading benefit"):
        validate_new_expansion(row, dict(fix, reason="shorter"), "review")


def test_blind_read_keeps_only_adjacent_spoken_targets_and_does_not_assume_speakers():
    def turn(index, kind="对白", scene="one", sheet="A"):
        return dict(key=str(index), cn="未公开原文", row=index, sheet=sheet, source_file="game.xlsx",
                    context={"text_type": kind, "scene": scene}, translations={"EN": "Wait!", "FR": "Attends !"})
    rows = [turn(2), turn(3), turn(4, "旁白"), turn(5), turn(6, scene="two"), turn(7, sheet="B")]
    windows = [_target_neighbors(row["dialogue_evidence"], "EN") for row in _attach_dialogue_evidence(rows)]
    assert windows == [{"after": {"speaker": "unknown", "text": "Wait!"}},
                       {"before": {"speaker": "unknown", "text": "Wait!"}}, {}, {}, {}, {}]
    dup = _attach_dialogue_evidence([turn(1), turn(2), turn(2)])
    assert not any(_target_neighbors(r["dialogue_evidence"], "EN") for r in dup)


def test_unknown_scene_cannot_invent_adjacency_or_share_review_keys():
    from utils.large_text_multilingual_executor import _request_row, _request_signature
    from utils.large_text_multilingual_proofread import _review_signature, _review_row, _review_item_key
    from utils.localization_context import add_scene_context

    for scene in ("未知", "unknown scene", "N/A", "待定", ""):
        rows = [dict(source_file="dialogue.xlsx", sheet=sheet, row=i, id=i, cn=cn, translation_source=cn,
                     context=dict(type="dialogue", scene=scene), translations={"EN": target})
                for sheet, first in [("A", "He's here."), ("B", "She's here.")]
                for i, (cn, target) in enumerate([("到了。", first), ("真的？", "Really?")], 2)]
        add_scene_context(rows)
        for row in rows:
            assert not {"previous_turn", "next_turn"} & row["context"].keys()
        for row in (rows[1], rows[3]):
            row["context"]["previous_turn"] = {"text": "到了。"}  # Legacy pack.
            assert "previous_turn" not in _request_row(row, "key")["context"]
        linked = _attach_dialogue_evidence(rows)
        assert all(not item.get("dialogue_evidence") for item in linked)
        pair = (linked[1], linked[3])
        assert len({_request_signature(row) for row in pair}) == 2
        assert len({_review_signature(row, ["EN"]) for row in pair}) == 2
        assert len({_review_item_key(_review_row(row, "key", ["EN"]), "EN") for row in pair}) == 2
        assert _request_signature(pair[0]) == _request_signature(rows[1])


def test_dialogue_relationship_and_scene_completeness_require_evidence():
    def line(number, speaker, **context):
        return dict(key=str(number), row=number, sheet="lines", source_file="story.xlsx",
                    context={"type": "dialogue", "scene": "setup", "speaker": speaker, **context},
                    cn="等一下", translations={"EN": "Wait...", "FR": "Attends…"})

    for speaker in ("?", "？？？", "未知", "Unknown", "  ", None, "未标注"):
        for other in (speaker, "A"):
            first, _ = _attach_dialogue_evidence([line(1, speaker), line(2, other)])
            assert _target_neighbors(first["dialogue_evidence"], "EN") == {
                "after": {"text": "Wait...", "speaker": "unknown"}}
    left, middle, right = _attach_dialogue_evidence([line(1, "A"), line(2, "A"), line(3, "B")])
    assert left["dialogue_evidence"]["complete_scene"]
    known = _target_neighbors(middle["dialogue_evidence"], "FR")
    assert known["before"]["speaker"] == "same" and known["after"]["speaker"] == "other"
    for pair in ([line(1, "A"), line(3, "B")], [line(1, "A", next_turn="再见"), line(2, "B")]):
        for row in _attach_dialogue_evidence(pair):
            assert not row["dialogue_evidence"]["complete_scene"]
            assert not _target_neighbors(row["dialogue_evidence"], "EN")
    head, _ = _attach_dialogue_evidence([line(2, "A", previous_turn={"text": "等等"}), line(3, "B")])
    assert not head["dialogue_evidence"]["complete_scene"]
    assert "after" in _target_neighbors(head["dialogue_evidence"], "EN")
    assert all(not item.get("dialogue_evidence") for item in _attach_dialogue_evidence(
        [line(1, "A", scene="未知"), line(2, "A", scene="未知")]))


class ExchangeReplay(OpenAICompatibleClient):
    def __init__(self, root):
        self.calls = []
        self.checkpoint_identity = "exchange-replay"
        root.mkdir(exist_ok=True)
        self.runtime = RelayRuntime(root)

    def _chat_json(self, system, payload, *, stage):
        self.calls.append(stage)
        if stage == "review":
            assert "self-correction" in system and "even below the limit" in system
            return {"rows": [dict(review_key=r["review_key"], lang="EN", status="KEEP") for r in payload["rows"]]}
        if stage == "blind":
            assert "reader_effect" in system
            for row in payload["rows"]:
                assert set(row) == {"review_key", "lang", "narrative_review_required", "text", "target_neighbors"}
                assert not any("\u4e00" <= ch <= "\u9fff" for ch in str(row))
            return {"rows": [dict(review_key=r["review_key"], lang="EN", meaning=r["text"], tone="serious",
                                  predicate_object="refusal", speech_act="a reply", referents="speaker",
                                  referent_status="clear", fluency="natural", fluency_reason="idiomatic",
                                  reader_effect="A curt response to " + str(r["target_neighbors"]))
                             for r in payload["rows"]]}
        assert stage == "audit" and "interaction_preserved" in system
        rows = []
        for r in payload["suggestions"]:
            evidence = narrative_receipts(r)
            assert r["independent_target_reading"]["target_neighbors"] == r["target_neighbors"]
            rows.append(dict(review_key=r["review_key"], lang="EN", decision="ACCEPT", final=r["suggested"],
                             reason="Matches the exchange.",
                             semantic_check=evidence["semantic_check"], narrative_check=evidence["narrative_check"]))
        return {"rows": rows}


def test_identical_line_in_different_conversations_has_independent_effect_evidence(tmp_path):
    client = ExchangeReplay(tmp_path)
    first = dict(review_key="a", text="No.", lang="EN", narrative_review_required=True,
                 target_neighbors={"before": {"speaker": "other", "text": "You're joking?"}})
    second = dict(first, review_key="b", target_neighbors={"before": {"speaker": "other", "text": "Is he alive?"}})
    evidence = client._read_target_texts([first, second])
    assert evidence[("a", "EN")]["reader_effect"] != evidence[("b", "EN")]["reader_effect"]
    client._read_target_texts([dict(second, review_key="a")])
    assert client.calls == ["blind"]
    changed = dict(second, target_neighbors={"before": {"speaker": "other", "text": "Still here?"}})
    client._read_target_texts([changed])
    assert client.calls == ["blind", "blind"]


def test_failed_or_stale_effect_cannot_pass_even_with_a_fluent_target():
    fix = dict(review_key="x", lang="EN", cn="我说的是派！", current="I said pie!", suggested="I said pie!",
               target_neighbors={"before": {"text": "Did you say bye?", "speaker": "other"}},
               semantic_check_required=True, narrative_review_required=True)
    result = dict(review_key="x", lang="EN", decision="ACCEPT", final=fix["suggested"], **narrative_receipts(fix))
    receipt = _validate_audit([fix], [result])[("x", "EN")]
    assert _validate_audit([fix], [receipt])[("x", "EN")] == receipt
    with pytest.raises(ValueError, match="interaction unresolved"):
        _validate_audit([fix], [dict(result, narrative_check=dict(result["narrative_check"], interaction_preserved=False))])
    with pytest.raises(ValueError, match="adjacent turns"):
        _validate_audit([fix], [dict(result, independent_target_reading=dict(
            result["independent_target_reading"], target_neighbors={}))])
    with pytest.raises(ValueError, match="blind reading"):
        _validate_audit([fix], [dict(result, independent_target_reading=dict(
            result["independent_target_reading"], lang="DE"))])
    result["narrative_check"].update(interaction_preserved=False, interaction_reason="Explains the joke too early.")
    with pytest.raises(ValueError, match="interaction unresolved"):
        _validate_audit([fix], [result])
    result["independent_target_reading"]["target_neighbors"] = {}
    with pytest.raises(ValueError, match="adjacent turns"):
        _validate_audit([fix], [result])


def test_existing_review_and_audit_use_the_exchange_without_an_extra_round(tmp_path):
    client = ExchangeReplay(tmp_path / "relay")
    drafts = tmp_path / "drafts.jsonl"
    lines = [("你说的是再见？", "Did you say bye?"), ("我说的是派！", "I said pie!")]
    _write_jsonl(drafts, [dict(key=str(i), row=i, source_file="story.xlsx", sheet="lines", cn=cn,
                               context=dict(text_type="对白：改口", speaker=str(i), scene="cafe"), translations={"EN": t})
                          for i, (cn, t) in enumerate(lines, 2)])
    manifest = build_manifest(work_dir=tmp_path / "work", items_jsonl=drafts, source_rows_jsonl=None,
                              target_langs=["EN"], workbook_count=1, relay_config=None, proofread_mode="full")
    result = run_deep_proofread(Path(manifest["manifest_path"]), initial_cache=drafts,
                                reviewer=client, auditor=client)
    assert result.changed_cells == 0
    assert json.loads(result.summary_json.read_text(encoding="utf8"))["dialogue_effect_cells"] == 2
    assert client.calls == ["review", "blind", "audit"]


def test_shortened_novel_card_requires_ownership_evidence_only_for_unowned_source():
    from utils.semantic_constraints import gameplay_issues

    ambiguous = "Une carte inédite garantie !"
    source = "必得一张未拥有的卡"
    assert gameplay_issues(source, ambiguous, "fr")[0][0] == "semantic_card_eligibility_unverified"
    assert not gameplay_issues("必得一张新卡", ambiguous, "fr")
    assert not gameplay_issues(source, "Une carte inédite que tu ne possèdes pas, garantie !", "fr")


def test_numbered_neighbors_require_two_matching_sources_and_no_holes():
    def turn(n, text, neighbors, scene="S01B"):
        return dict(id=scene + str(n), row=n, cn=text, sheet="Scene", source_file="a",
                    translations={"FR": "Oui." if n == 2 else "Et toi ?"},
                    context={"text_type": f"dialogue: voice unknown. {scene} 演出. "
                             f"Neighbors only, not to translate: {neighbors}"})
    left = turn(2, "对。", "+1: 你呢？")
    right = turn(3, "你呢？", "-1: 对。")
    linked = _attach_dialogue_evidence([left, right])[0]['dialogue_evidence']
    assert _target_neighbors(linked, 'FR') == {'after': {'speaker': 'unknown', 'text': 'Et toi ?'}}
    assert not linked['complete_scene']
    for different in (dict(right, id="S01B4"), dict(right, cn="变更"),
                      turn(3, "你呢？", "-1: 不对。"), turn(3, "你呢？", "-1: 对。", "S02B")):
        assert not _attach_dialogue_evidence([left, different])[0].get('dialogue_evidence')
    for row in (left, right):
        row["context"]["scene"] = "S01B"
    assert _attach_dialogue_evidence([left, right])[0]["dialogue_evidence"]["adjacent"]
    assert not _attach_dialogue_evidence([left, dict(right, cn="另一句")])[0].get("dialogue_evidence")
    left["context"]["scene"] = right["context"]["scene"] = "other"
    assert not _attach_dialogue_evidence([left, right])[0].get("dialogue_evidence")


def test_editorial_hints_reach_review_and_audit_but_not_blind_reading():
    from utils.ai_checker import format_batch_prompt, format_recheck_prompt
    from utils.large_text_multilingual_executor import _prepare_wire_payload
    from utils.localization_tradeoffs import role_payload

    rows = [
        dict(cn="全部领取", text_type="按钮", translations={"DE": "Tippe zum Abholen"}),
        dict(cn="能不能等我？", text_type="对白", translations={"DE": "Wartest du auf mich?"}),
        dict(cn="跟我来", text_type="对白", translations={"DE": "Tippe zum Abholen"}),
        dict(cn="领取", text_type="按钮", translations={"DE": "Abholen"}),
        dict(cn="倒计时结束时，前4名晋级下一轮", translations={"DE": "Top 4 weiter"}),
    ]
    fixes = [dict(r, lang="DE", current=r["translations"]["DE"]) for r in rows]
    for stage, field, batch in (("review", "rows", rows), ("audit", "suggestions", fixes)):
        wire, guide = role_payload({field: batch}, stage)
        packed, *_ = _prepare_wire_payload(wire)
        control, question, spoken, short, rank = packed[field]
        assert "gesture" in control["editorial_check"] and "all" in control["gameplay_facts"]["claim"]
        assert "question" in question["editorial_check"] and "not a mandatory rewrite" in guide
        assert "editorial_check" not in spoken and "editorial_check" not in short
        assert "timer ends" in rank["gameplay_facts"]["advance"]
    assert role_payload({"rows": rows}, "blind") == ({"rows": rows}, "")
    assert all("editorial_check" not in r for r in rows)
    for format_prompt in (format_batch_prompt, format_recheck_prompt):
        prompt = format_prompt([dict(id=1, original="全部领取", translation="Tippe zum Abholen",
                                     text_type="按钮")], 1, 1, lang="de")
        assert "gesture" in prompt and "gameplay_facts" in prompt


def test_editorial_decisions_must_preserve_mechanics_and_tokens():
    from utils.large_text_multilingual_proofread import _validate_suggestions
    for cn, before, bad, lang, tokens in [
        ("领取{0}金币", "Claim {0} coins", "Claim coins", "EN", ["{0}"]),
        ("全部领取", "Claim all", "Claim", "EN", []),
        ("放弃将失去获得黄金万能卡的机会", "Quit and miss your chance at a Gold Joker?", "Quit?", "EN", []),
        ("必得以下之一", "One of these guaranteed", "Choose any of these", "EN", []),
        ("每日任务的第一个宝箱", "Primer cofre de las tareas diarias", "Cada cofre de las tareas diarias", "ES", []),
        ("每日任务的第一个宝箱有奖励", "Premio en el primer cofre de tareas diarias", "Premio en cada cofre", "ES", []),
    ]:
        row = dict(cn=cn, review_key="k", translations={lang: before}, protected_tokens=tokens)
        cell = dict(review_key="k", lang=lang)
        with pytest.raises(ValueError, match="gameplay|tokens"):
            _validate_suggestions([row], [dict(cell, status="FIX", suggested=bad)], [lang])
        fix = dict(row, current=before, lang=lang, status="KEEP")
        with pytest.raises(ValueError, match="gameplay|tokens"):
            _validate_audit([fix], [dict(cell, decision="REVISE", final=bad)])
        assert _validate_audit([fix], [dict(cell, decision="ACCEPT")])[("k", lang)]["final"] == before


def test_focus_queue_is_not_a_fix_or_a_second_pass():
    from utils.editorial_focus import focus_reasons, review_coverage
    from utils.large_text_multilingual_proofread import _requires_independent_audit
    from utils.process_language_outputs import _build_report_sheets
    from utils.process_language_review import RowState

    row = dict(cn="回家", text_type="按钮", translations={"EN": "Tap to go home"})
    assert "check_redundancy:EN" in focus_reasons(row)
    assert not focus_reasons(dict(row, translations={"EN": "Home"}))
    assert "check_redundancy:EN" not in focus_reasons(dict(row, text_type="对白"))
    legacy = dict(cn="回家", translations={"DE": "Zurück zum eigenen Zuhause", "EN": "Home"})
    assert focus_reasons(legacy) == ["length:DE"]
    assert "length:DE" not in focus_reasons(dict(legacy, text_type="对白", is_ui=True))
    assert "length:DE" not in focus_reasons(dict(legacy, text_type="章节标题"))
    assert "quantity_or_format" in focus_reasons(dict(cn="前4名晋级"))
    assert "scene_clock" in focus_reasons(dict(cn="七点十五见。", text_type="对白"))
    assert "title_in_context" in focus_reasons(dict(cn="位置", text_type="title: short story chapter title"))
    assert focus_reasons(dict(cn="能不能再等等？")) == ["request_tone"]
    assert "scene" in focus_reasons(dict(cn="到啦！", narrative_review_required=True))
    assert "action_or_condition" in focus_reasons(dict(cn="限量 1"))
    assert _requires_independent_audit(dict(cn="每天首箱", status="KEEP"), low_risk_sample_rate=0)[0]
    states = {1: RowState(1, "回家", "Tap to go home"), 2: RowState(2, "每天首箱", "First daily chest")}
    states[1].text_type = "按钮"
    report = _build_report_sheets(states, [], "example.xlsx", "en", {2})
    assert report["复核建议"]["已有普通审校回执"].tolist() == ["否", "是"]
    assert report["详细记录"].empty and states[1].fixed_translation == "Tap to go home"
    partial = dict(proofread_mode="full", scope_physical_cells=10, reviewed_physical_cells=10,
                   independent_physical_cells=1)
    assert review_coverage("full", 10, partial)["level"] == "unverified"
    assert review_coverage("basic", 10, partial)["independent_cells"] == 0
    assert review_coverage("full", 10, dict(partial, audit_policy="risk_tiered"))["level"] == "full_review_tiered_audit"


def test_russian_running_names_not_aliases_or_changed_character_labels():
    from utils.quality_harness_rules import _check_person_name_terms
    for name, sentence in [('Лиза', 'Для Лизы'), ('Лиза', 'Поговори с Лизой.'), ('Иван', 'Жду Ивана.'),
                           ('Даниэль', 'Вижу Даниэля.'), ('Даниэль', 'С Даниэлем')]:
        assert not _check_person_name_terms(1, "问小明", sentence, [("小明", name)], "ru")
        assert _check_person_name_terms(1, "小明", sentence, [("小明", name)], "ru")
    for wrong in ['Лизу', 'Вижу Лизавету', 'Для Лизыных', 'Письмо для Элизы', 'Вижу Лиза-Анну']:
        assert _check_person_name_terms(1, "问小明", wrong, [("小明", 'Лиза')], "ru")
    assert _check_person_name_terms(1, "问小明", "Вижу Иванова.", [("小明", 'Иван')], "ru")


def test_only_explicit_legacy_scene_ids_link_and_conflicting_turns_are_not_paired():
    def turn(pos, scene):
        return dict(key=str(pos), row=pos, sheet="A", source_file="story.xlsx", cn="等一下",
                    translations={"EN": "Wait."}, context={"text_type": "dialogue: spoken game line in scene "
                                                          + scene + ", 'A'. Speaker unknown."})
    rows = [turn(i, "A" if i < 5 else "B") for i in range(2, 7)]
    rows[1]["context"]["next_turn"] = {"text": "Unrelated."}
    rows[-1]["context"]["text_type"] = "title: spoken game line in scene B, 'A'."
    linked = _attach_dialogue_evidence(rows)
    assert [set(r.get("dialogue_evidence", {}).get("adjacent", {})) for r in linked] == [
        {"after"}, {"before"}, set(), set(), set()]
    assert "dialogue_evidence" not in linked[-1]
