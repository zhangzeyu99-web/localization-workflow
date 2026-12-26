"""Offline checks for controller fallbacks versus actual auditor decisions."""
import json
from pathlib import Path

import pytest

from utils import large_text_multilingual_proofread as proof
from utils import large_text_multilingual_runner as runner
from utils.editorial_focus import review_coverage
from utils.large_text_multilingual_executor import OpenAICompatibleClient


class OfflineAuditor(OpenAICompatibleClient):
    def __init__(self, *answers):
        self.answers = iter(answers)
        self.calls = []

    def _chat_json(self, system, payload, *, stage):
        rows = payload.get("suggestions") or payload["rows"]
        self.calls.append((stage, [r["review_key"] for r in rows]))
        return {"rows": next(self.answers)}


CELL = dict(review_key="panel", lang="EN")
FIX = dict(CELL, cn="收起面板", status="FIX", current="Close shop", suggested="Hide panel")
BAD = dict(CELL, decision="REVISE", final="Open panel", reason="Use an action")
AUTO = dict(CELL, decision="REVERT", final=FIX["current"], rejected_model_decision=BAD,
            reason="Known semantic regression blocked: en_panel_action_reversed")


@pytest.mark.parametrize("action", ["ACCEPT", "REVISE"])
def test_wrong_action_only_retries_bad_cell_not_automatic_revert(tmp_path, action):
    fix = dict(FIX, suggested=BAD["final"]) if action == "ACCEPT" else FIX
    sibling = dict(FIX, review_key="other", status="KEEP", current="Hide panel")
    client = OfflineAuditor(
        [dict(BAD, decision=action), dict(CELL, review_key="other", decision="ACCEPT", reason="Correct")],
        [dict(BAD, final="Hide panel", reason="Collapse the panel, not the shop")],
    )
    keys = {(r["review_key"], "EN"): r["review_key"] for r in (fix, sibling)}
    results = proof._retry_validated_cells(
        [fix, sibling], client.audit_batch, proof._audit_receipt, tmp_path / "audit.jsonl", keys, phase="audit")
    assert client.calls == [("audit", ["panel", "other"]), ("audit", ["panel"])]
    assert [(r["decision"], r["final"]) for r in results] == [("REVISE", "Hide panel"), ("ACCEPT", "Hide panel")]


def test_real_reread_is_reusable_but_a_second_bad_decision_is_not(tmp_path):
    fix = dict(FIX, current="Collapse panel", semantic_check_required=True, risk_flags=["idiom"])
    reading = dict(CELL, meaning="Collapse the panel", predicate_object="panel", tone="neutral")
    real = dict(CELL, decision="REVERT", reason="Original describes the panel action")
    client = OfflineAuditor([reading], [BAD.copy()], [reading], [real])
    chosen, = client.audit_batch([fix])
    assert [stage for stage, _ in client.calls] == ["blind", "audit", "blind", "audit"]
    record = proof._audit_receipt(fix, chosen)
    assert record["rejected_model_decision"]["final"] == "Open panel"
    assert record["final"] == "Collapse panel"
    path = tmp_path / "audit.jsonl"
    proof._write_jsonl(path, [dict(record, cache_key=proof._audit_item_key(fix))])
    assert proof._load_audit_item_checkpoints(tmp_path, [fix])[("panel", "EN")] == record
    for invalid in (dict(record, reason=AUTO["reason"]), dict(record, independent_target_reading=reading)):
        with pytest.raises(ValueError, match="independent"):
            proof._audit_receipt(fix, invalid)
    repeat = OfflineAuditor([reading], [BAD.copy()], [reading], [BAD.copy()])
    with pytest.raises(ValueError):
        proof._audit_receipt(fix, repeat.audit_batch([fix])[0])


def test_legacy_controller_revert_is_not_a_checkpoint_or_standard_evidence(tmp_path):
    draft = dict(cn=FIX["cn"], translations={"EN": FIX["current"]})
    key = proof._review_signature(draft, ["EN"])
    fix = dict(FIX, review_key=key)
    root = tmp_path / "deep_proofread"
    root.mkdir()
    initial, cache = tmp_path / "initial_cache.jsonl", root / "final_cache.jsonl"
    first, second = root / "review_suggestions.jsonl", root / "audit_decisions.jsonl"
    summary = root / "proofread_apply_summary.json"
    for path in (initial, cache):
        proof._write_jsonl(path, [draft])
    proof._write_jsonl(first, [fix])
    stats = dict(proofread_mode="full", audit_policy="all", scope_physical_cells=1,
                 reviewed_physical_cells=1, independent_physical_cells=1, audited_keep_cells=0,
                 reviewed_cells=1, audited_cells=1, audit_api_cells=1, audit_auto_accepted_low_risk_cells=0,
                 final_cache=str(cache), suggestions_jsonl=str(first), audit_jsonl=str(second))
    manifest = dict(work_dir=str(tmp_path), inputs=dict(target_languages=["EN"], proofread_mode="full"),
                    artifacts=dict(initial_cache=str(initial), proofread_summary=str(summary)),
                    review_coverage=review_coverage("full", 1, stats))
    for automatic in (True, False):
        verdict = dict(AUTO, review_key=key, rejected_model_decision=dict(BAD, review_key=key),
                       audit_tier="independent", cache_key=proof._audit_item_key(fix))
        if not automatic:
            verdict.pop("rejected_model_decision")
            verdict["reason"] = "Auditor explicitly selected the original"
        proof._write_jsonl(second, [verdict])
        summary.write_text(json.dumps(stats), encoding="utf-8")
        manifest["review_evidence"] = [runner._file_version(p) for p in (summary, first, second, cache, initial)]
        assert bool(proof._load_audit_item_checkpoints(root, [fix])) is not automatic
        if automatic:
            with pytest.raises(ValueError, match="independent"):
                runner.full_review_evidence(manifest, cache, 1)
        else:
            assert runner.full_review_evidence(manifest, cache, 1)


@pytest.mark.parametrize("cn,wrong,good", [
    ("收起面板", "Open panel", "Hide panel"),
    ("半价购买", "Buy at full price", "Buy at half price"),
    ("每日可领奖一次", "One claim per week.", "One claim per day."),
])
def test_unversioned_and_prior_approvals_recheck_actual_final(tmp_path, cn, wrong, good):
    root = tmp_path / "deep_proofread"
    root.mkdir()
    initial, cache = tmp_path / "initial_cache.jsonl", root / "final_cache.jsonl"
    first, second = root / "review_suggestions.jsonl", root / "audit_decisions.jsonl"
    summary = root / "proofread_apply_summary.json"
    stats = dict(proofread_mode="full", audit_policy="all", scope_physical_cells=1,
                 reviewed_physical_cells=1, independent_physical_cells=1, audited_keep_cells=1,
                 reviewed_cells=1, audited_cells=1, audit_api_cells=1, audit_auto_accepted_low_risk_cells=0,
                 final_cache=str(cache), suggestions_jsonl=str(first), audit_jsonl=str(second))
    manifest = dict(work_dir=str(tmp_path), inputs=dict(target_languages=["EN"], proofread_mode="full"),
                    artifacts=dict(initial_cache=str(initial), proofread_summary=str(summary)),
                    review_coverage=review_coverage("full", 1, stats))
    for text in (wrong, good):
        draft = dict(cn=cn, translations={"EN": text})
        cell = dict(review_key=proof._review_signature(draft, ["EN"]), lang="EN", reason="Correct")
        for path in (initial, cache):
            proof._write_jsonl(path, [draft])
        proof._write_jsonl(first, [dict(cell, status="KEEP", suggested=text)])
        proof._write_jsonl(second, [dict(cell, decision="ACCEPT", final=text, audit_tier="independent")])
        summary.write_text(json.dumps(stats), encoding="utf-8")
        evidence = [runner._file_version(p) for p in (summary, first, second, cache, initial)]
        for rescan in (True, False):
            manifest["review_evidence"] = evidence
            if text == wrong:
                with pytest.raises(ValueError, match="gameplay condition|known semantic regression"):
                    runner.full_review_evidence(manifest, cache, 1, rescan=rescan)
            else:
                assert runner.full_review_evidence(manifest, cache, 1, rescan=rescan)[2]["selection_version"] > 2
            evidence[2]["selection_version"] = 2


def test_only_conflicting_leaf_reaudited_and_correction_reused(tmp_path):
    cn = '["每个账号<b>可以</b><i>领取一次</i>","<b>领取</b>"]'
    original = '["<b>Each account can </b><i>claim once</i>","<b>Claim</b>"]'
    initial = tmp_path / "initial_cache.jsonl"
    proof._write_jsonl(initial, [dict(key="scope", cn=cn, translations={"EN": original})])
    info = runner.build_manifest(work_dir=tmp_path / "work", items_jsonl=initial, source_rows_jsonl=None,
                                 target_langs=["EN"], workbook_count=1, relay_config=None, proofread_mode="full")
    class Mock:
        checkpoint_identity = "scope"

        def __init__(self, conflict):
            self.reviewed, self.audited = [], []
            self.conflict = conflict

        def review_batch(self, rows, target_langs):
            self.reviewed.extend(r["cn"] for r in rows)
            return [dict(review_key=r["review_key"], lang="EN", status="KEEP" if r["cn"] == "领取" else "FIX",
                         suggested={"可以": "You can", "领取一次": "claim once per account", "领取": "Claim"}[r["cn"]],
                         reason="meaning: preserve account limit") for r in rows]

        def audit_batch(self, rows):
            self.audited.extend(r["cn"] for r in rows)
            return [dict(review_key=r["review_key"], lang="EN", reason="meaning: keep account limit",
                         decision="REVERT" if r["cn"] == "领取一次" and self.conflict
                         else "ACCEPT") for r in rows]

    def run(client):
        result = proof.run_deep_proofread(Path(info["manifest_path"]), initial_cache=initial,
                                          reviewer=client, auditor=client)
        return result

    for attempt in range(2):
        client = Mock(True)
        with pytest.raises(ValueError, match="lost scope"):
            run(client)
        if attempt:
            assert not client.reviewed and sorted(client.audited) == sorted(["可以", "领取一次"])
    third = Mock(False)
    result = run(third)
    assert not third.reviewed and sorted(third.audited) == sorted(["可以", "领取一次"])
    assert "claim once per account" in result.final_cache.read_text(encoding="utf-8")
    reused = Mock(False)
    run(reused)
    assert not reused.reviewed and not reused.audited


def test_structured_receipt_checks_the_matching_leaf_not_the_container(tmp_path):
    initial, final = tmp_path / "initial", tmp_path / "final"
    for price, wrong in [("Buy at full price", True), ("Buy at half price", False)]:
        draft = dict(cn='["半价购买","全价购买"]', translations={"EN": json.dumps([price, "Buy at full price"])})
        for path in (initial, final):
            proof._write_jsonl(path, [draft])
        key = proof._review_signature(draft, ["EN"])
        receipts = {(f"{key}:segment:{i}", "EN"): ("KEEP", text, {
            "review_key": f"{key}:segment:{i}", "lang": "EN", "decision": "ACCEPT", "final": text})
                    for i, text in enumerate([price, "Buy at full price"])}
        if wrong:
            with pytest.raises(ValueError, match="gameplay condition|gameplay facts"):
                runner._verify_review_targets(initial, final, ["EN"], 1, receipts)
        else:
            runner._verify_review_targets(initial, final, ["EN"], 1, receipts)
            receipts[(f"{key}:segment:0", "EN")][2]["lang"] = "FR"
            with pytest.raises(ValueError, match="audit coverage mismatch"):
                runner._verify_review_targets(initial, final, ["EN"], 1, receipts)
