"""Regression coverage for narrative-only routing and final-text QA."""
from collections import Counter
from pathlib import Path

import pytest
from narrative_fixtures import narrative_receipts

from utils.large_text_multilingual_executor import OpenAICompatibleClient, _read_jsonl, _write_jsonl
from utils.large_text_multilingual_proofread import (
    _review_row,
    _requires_independent_audit,
    _validate_audit,
    run_deep_proofread,
)
from utils.large_text_multilingual_runner import build_manifest
from utils.relay_runtime import RelayRuntime


@pytest.mark.parametrize("context,required", [
    ({"type": "language", "text_type": "剧情对白"}, True),
    ({"text_type": "剧情说明"}, True),
    ({"type": "dialogue"}, True),
    ({"text_type": "剧情标题", "project_style": "natural dialogue"}, False),
    ({"type": "ui", "project_style": "narration guidance"}, False),
])
def test_route_depends_on_explicit_type_not_project_prompt(context, required):
    row = _review_row({"context": context, "cn": "稍等一下。", "translations": {"EN": "Wait a moment."}}, "row", ["EN"])
    assert bool(row.get("narrative_review_required")) is required


def sample():
    text = "No tengo fuerzas."
    return {"review_key": "row", "lang": "ES", "status": "KEEP", "cn": "我浑身没力气。",
            "current": text, "suggested": text, "narrative_review_required": True, "semantic_check_required": True}


@pytest.mark.parametrize("field,reason", [
    ("speech_act_preserved", "commitment"),
    ("no_new_ambiguity", "referents"),
    ("natural_target", "naturalness"),
])
def test_positive_evidence_required_for_each_narrative_dimension(field, reason):
    fix = sample()
    response = {"review_key": "row", "lang": "ES", "decision": "ACCEPT", "final": fix["current"],
                **narrative_receipts(fix)}
    assert _validate_audit([fix], [response])[("row", "ES")]["final"] == fix["current"]
    response["narrative_check"][field] = False
    with pytest.raises(ValueError, match=reason):
        _validate_audit([fix], [response])


@pytest.mark.parametrize("field,bad,override,reason", [
    ("referent_status", "ambiguous", "referent_override_reason", "referent ambiguity"),
    ("fluency", "concrete_issue", "fluency_override_reason", "fluency issue"),
])
def test_blind_issue_cannot_be_accepted_without_explanation(field, bad, override, reason):
    fix = sample()
    response = {"review_key": "row", "lang": "ES", "decision": "ACCEPT", "final": fix["current"],
                **narrative_receipts(fix)}
    response["independent_target_reading"][field] = bad
    with pytest.raises(ValueError, match=reason):
        _validate_audit([fix], [response])
    response["narrative_check"][override] = "The scene confirms the unusual form is intentional."
    assert _validate_audit([fix], [response])[("row", "ES")]["final"] == fix["current"]


def test_stale_reading_and_silent_accept_rewrite_fail():
    fix = sample()
    changed = "Ya no tengo fuerzas."
    response = {"review_key": "row", "lang": "ES", "decision": "ACCEPT", "final": changed,
                **narrative_receipts(fix, changed)}
    with pytest.raises(ValueError, match="must preserve the suggestion"):
        _validate_audit([fix], [response])
    response["decision"] = "REVISE"
    with pytest.raises(ValueError, match="requires a concrete defect"):
        _validate_audit([fix], [response])
    response["independent_target_reading"]["text"] = fix["current"]
    with pytest.raises(ValueError, match="not bound"):
        _validate_audit([fix], [response])


def test_blind_cache_keeps_legacy_and_narrative_evidence_separate(tmp_path):
    class Client(OpenAICompatibleClient):
        def __init__(self):
            self.runtime = RelayRuntime(tmp_path)
            self.checkpoint_identity = "test-scope"
            self.cases = []

        def _chat_json(self, prompt, payload, *, stage):
            assert stage == "blind"
            self.cases.append(payload["rows"])
            return {"rows": [{**narrative_receipts({**r, "cn": "", "current": r["text"]})["independent_target_reading"]}
                             for r in payload["rows"]]}

    c = Client()
    normal = {"review_key": "ordinary", "lang": "ES", "text": "No tengo fuerzas."}
    narrative = {**normal, "review_key": "narrative", "narrative_review_required": True}
    c._read_target_texts([normal])
    first = c._read_target_texts([narrative])
    assert c._read_target_texts([narrative]) == first
    assert c.cases == [[normal], [narrative]]


def test_untagged_scene_not_needed_for_blind_read_and_changed_only_recheck(tmp_path):
    samples = [
        ("我们去找解药。", "We'll find you an antidote.", "We'll look for an antidote."),
        ("有人在门外埋伏，自称灰狼。", "We saw someone calling himself Gray Wolf hiding outside.",
         "We saw someone hiding outside. He calls himself Gray Wolf."),
        ("感觉浑身没力气。", "I feel my whole body without strength.", "I feel completely drained."),
        ("你找到线索了吗？", "Did you find any clues?", "Did you find any clues?"),
    ]
    by_source = {cn: (before, after) for cn, before, after in samples}

    class Relay(OpenAICompatibleClient):
        def __init__(self):
            self.calls = Counter()
            self.read_texts = Counter()

        def _chat_json(self, system, payload, *, stage):
            self.calls[stage] += 1
            if stage == "review":
                assert "guarantee of finding" in system
                assert all(row["narrative_review_required"] for row in payload["rows"])
                return {"rows": [{"review_key": row["review_key"], "lang": "EN", "status": "KEEP"}
                                 for row in payload["rows"]]}
            if stage == "blind":
                self.read_texts.update(row["text"] for row in payload["rows"])
                assert all(set(row) == {"review_key", "lang", "text", "narrative_review_required"}
                           for row in payload["rows"])
                return {"rows": [narrative_receipts({**row, "cn": "", "current": row["text"]})[
                    "independent_target_reading"] for row in payload["rows"]]}
            answer = []
            for row in payload["suggestions"]:
                old, new = by_source[row["cn"]]
                selected = row.get("prior_audit", {}).get("final", old)
                assert row["independent_target_reading"]["text"] == selected
                receipt = narrative_receipts(row, new)
                if old != new:
                    receipt["narrative_check"]["change_reason"] = "The original has a concrete meaning or fluency defect."
                answer.append({"review_key": row["review_key"], "lang": "EN", "decision": "REVISE" if old != new else "ACCEPT",
                               "final": new, "reason": "Verified against source.", "semantic_check": receipt["semantic_check"],
                               "narrative_check": receipt["narrative_check"]})
            return {"rows": answer}

    drafts = tmp_path / "drafts.jsonl"
    _write_jsonl(drafts, [{"key": str(i), "cn": cn, "source_mode": "cn",
                           "context": {"type": "language", "text_type": "dialogue: spoken line in scene A" if i else "dialogue"},
                           "translations": {"EN": before}}
                          for i, (cn, before, _) in enumerate(samples)])
    work = build_manifest(work_dir=tmp_path / "work", items_jsonl=drafts, source_rows_jsonl=None,
                          target_langs=["EN"], workbook_count=1, relay_config=None, proofread_mode="sampled")
    client = Relay()
    assert _requires_independent_audit(sample()) == (True, "semantic_check_required")
    proof = run_deep_proofread(Path(work["manifest_path"]), initial_cache=drafts, reviewer=client, auditor=client,
                               audit_policy="risk_tiered")
    assert proof.reviewed_cells == 4 and proof.changed_cells == 3
    assert [row["translations"]["EN"] for row in _read_jsonl(proof.final_cache)] == [after for _, _, after in samples]
    assert client.calls == {"review": 1, "blind": 2, "audit": 2}
    assert set(client.read_texts.values()) == {1}


def test_only_full_review_may_repair_known_narrative_drift_before_export(tmp_path):
    from openpyxl import Workbook, load_workbook
    from utils.large_text_multilingual_pipeline import run_pipeline

    source = tmp_path / "scope.xlsx"
    book = Workbook()
    book.active.append(["ID", "CN", "EN", "text_type"])
    book.active.append([1, "我们去找解药。", None, "对白"])
    book.save(source)
    book.close()

    class Translator:
        def translate_batch(self, rows, target_langs):
            return [{"request_key": row["request_key"], "translations": {"EN": "We'll find you an antidote."}}
                    for row in rows]

    class Reviewer:
        def review_batch(self, rows, target_langs):
            assert rows[0]["confirmed_defect_hints"]
            return [{"review_key": row["review_key"], "lang": "EN", "status": "FIX",
                     "suggested": "We'll look for an antidote.", "reason": "Search is an attempt."} for row in rows]

    class Auditor:
        def audit_batch(self, rows):
            result = []
            for row in rows:
                assert row["current_confirmed_defect_hints"]
                assert "suggested_confirmed_defect_hints" not in row
                receipt = narrative_receipts(row, row["suggested"])
                receipt["narrative_check"]["change_reason"] = "The draft guaranteed a result."
                result.append({"review_key": row["review_key"], "lang": "EN", "decision": "ACCEPT",
                               "final": row["suggested"], "reason": "Matches the action.", **receipt})
            return result

    common = dict(inputs=[source], target_langs=["EN"], term_base=None, history_dirs=[], relay_config=None,
                  translation_client=Translator(), reviewer=Reviewer(), auditor=Auditor())
    with pytest.raises(ValueError, match="cache-lint failed"):
        run_pipeline(**common, task_dir=tmp_path/"basic", proofread_mode="basic")
    run = run_pipeline(**common, task_dir=tmp_path/"full", proofread_mode="full")
    book = load_workbook(run.delivery_dir / source.name, read_only=True)
    try:
        assert book.active["C2"].value == "We'll look for an antidote."
    finally:
        book.close()
