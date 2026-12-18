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
