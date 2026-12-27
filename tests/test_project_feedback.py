"""Only explicit, current project evidence follows a cell into translation and QA."""
from __future__ import annotations

from copy import deepcopy
import json
import os
from pathlib import Path

from openpyxl import Workbook, load_workbook
import pytest

from utils.large_text_multilingual_pack import prepare_pack, term_impact
from utils.large_text_multilingual_proofread import (
    _language_review_row, _review_item_key, _review_row, _validate_suggestions, _validate_audit,
)
from utils.localization_tradeoffs import role_payload


def workbook(path, rows):
    book = Workbook()
    book.active.title = "Game"
    for row in rows:
        book.active.append(row)
    book.save(path)
    book.close()
    return path


def terms(root, version="v3"):
    return workbook(root / "terms.xlsx", [
        ["ID", "CN", "EN", "FR", "类别", "概念ID", "版本", "批准来源", "用途", "适用界面", "EN2"],
        [1, "积分", "Points", "Points", "货币", "score", version, "PB", "道具名", "Arena", "Pts"],
        [2, "积分", "Tokens", "Jetons", "货币", "token", "v3", "PB", "道具名", "Shop"],
    ])


def pack(root, data, mode="review", scope="demo@25@en", **kwargs):
    evidence = root / "feedback.json"
    evidence.write_text(json.dumps(data), encoding="utf8")
    result = prepare_pack(inputs=[root / "game.xlsx"], work_dir=root / "pack", history_dirs=[],
                          term_base=root / "terms.xlsx", task_mode=mode, target_langs=["EN", "FR"],
                          lqa_scope=scope if data else None, lqa_evidence=evidence if data else None, **kwargs)
    return [json.loads(line) for line in result.items_jsonl.read_text(encoding="utf8").splitlines()]


@pytest.fixture
def sample(tmp_path):
    workbook(tmp_path / "game.xlsx", [
        ["ID", "CN", "EN", "FR", "用途", "界面", "场景", "说话人", "受话人"],
        ["reward", "领取", "Claim", "Obtenir", "按钮", "Shop"],
        ["score", "积分", "Points", "Points", "道具名", "Arena"],
        ["price", "积分", "Tokens", "Jetons", "道具名", "Shop"],
        ["talk", "等一下", "Wait", "Attends", "对白", None, "Door", "Ada", "Ben"],
        ["talk2", "等一下", "Wait", "Attends", "对白", None, "Door", "Ben", "Ada"],
    ])
    terms(tmp_path)
    return dict(schema="lqa-context-v1", scope="demo@25@en", review_revision="r16",
                writeback_approved=False, workbook="game.xlsx", lang="EN", observations=[],
                project_memory=[
                    dict(sheet="Game", key="reward", row=2, cn="领取", target="Claim", role="control",
                         text_type="按钮", screen="Shop", source_mode="cn", confirmed=True, copy="preserve",
                         layout="fixed"),
                    dict(sheet="Game", key="score", row=3, cn="积分", target="Points", role="name",
                         text_type="道具名", screen="Arena", source_mode="cn", confirmed=True,
                         term=dict(source="积分", concept_id="score", target="Points", version="v3")),
                    dict(sheet="Game", key="talk", row=5, cn="等一下", target="Wait", role="story",
                         text_type="对白", scene="Door", source_mode="cn", confirmed=True,
                         speaker="Ada", addressee="Ben", relationship="friends", address="familiar"),
                ])


def test_scope_and_role_are_not_authority_to_rewrite_other_cells(tmp_path, sample):
    old = pack(tmp_path, None)
    rows = pack(tmp_path, sample)
    assert rows[2] == old[2] and rows[4] == old[4]
    for i in (0, 1, 3):
        assert rows[i]["translations"] == old[i]["translations"]
        assert _review_item_key(rows[i], "EN") != _review_item_key(old[i], "EN")
        assert _review_item_key(rows[i], "FR") == _review_item_key(old[i], "FR")
    talk = _language_review_row(_review_row(rows[3], "a", ["EN", "FR"]), "EN")
    wire, guidance = role_payload(dict(rows=[talk]), "review")
    assert "friends" in str(wire) and "familiar" in str(wire) and "project_rules" in guidance
    assert "project_memory" not in str(wire) and "r16" not in str(wire)
    assert "friends" not in str(_language_review_row(rows[3], "FR")["context"])


@pytest.mark.parametrize("which,delta", [
    (0, dict(screen="Lobby")), (0, dict(target="Collect")), (0, dict(row=3)), (0, dict(key="other")),
    (0, dict(cn="领取全部")), (0, dict(confirmed="true")), (0, dict(writeback_approved=True)),
    (0, dict(source_mode="en")), (0, dict(layout="other")), (0, dict(text_type="角标")),
    (1, dict(term=dict(source="积分", target="Tokens", concept_id="token", version="v3"))),
    (1, dict(term=dict(source="积分", target="Points", concept_id="score", version="v2"))),
    (2, dict(scene="Tower")), (2, dict(speaker="Ben")), (2, dict(addressee="Eva")),
    (2, dict(relationship="guess")), (2, dict(address="undecided")), (2, dict(layout="fixed")),
])
def test_mismatched_or_overbroad_reference_stops_before_translation(tmp_path, sample, which, delta):
    sample["project_memory"][which].update(delta)
    with pytest.raises(ValueError, match="project memory"):
        pack(tmp_path, sample)
    assert not (tmp_path / "pack/items.jsonl").exists()


def test_protected_copy_is_audited_and_cannot_be_overwritten(tmp_path, sample):
    row = _review_row(pack(tmp_path, sample)[0], "r", ["EN", "FR"])
    key = dict(review_key="r", lang="EN")
    _validate_suggestions([row], [dict(key, status="KEEP")], ["EN"])
    with pytest.raises(ValueError, match="locked"):
        _validate_suggestions([row], [dict(key, status="FIX", suggested="Get")], ["EN"])
    fix = dict(row, lang="EN", status="KEEP", current="Claim")
    _validate_audit([fix], [dict(key, decision="ACCEPT")])
    with pytest.raises(ValueError, match="locked"):
        _validate_audit([fix], [dict(key, decision="REVISE", final="Get")])
    _validate_suggestions([row], [dict(key, lang="FR", status="FIX", suggested="Prendre")], ["FR"])
    other = deepcopy(sample)
    other["review_revision"] = "r17"
    changed = _review_row(pack(tmp_path, other)[0], "r", ["EN", "FR"])
    assert _review_item_key(changed, "EN") != _review_item_key(row, "EN")
    assert _review_item_key(changed, "FR") == _review_item_key(row, "FR")
    wire, _ = role_payload(dict(target_languages=["FR"], rows=[row]), "translate")
    assert "project_rules" not in str(wire) and "fixed" not in str(wire)


def test_version_only_recheck_targets_only_explicitly_pinned_term(tmp_path, sample):
    pack(tmp_path, sample)
    manifest = dict(manifest_path="manifest.json", inputs=dict(
        target_languages=["EN", "FR"], items_jsonl=str(tmp_path / "pack/items.jsonl")))
    assert not term_impact(manifest, terms(tmp_path))["changes"]
    result = term_impact(manifest, terms(tmp_path, "v4"))
    assert [(c["id"], c["lang"], c.get("reason")) for c in result["changes"]] == [
        ("score", "EN", "project_term_evidence_changed")]
    assert result["writeback_approved"] is False


def test_cache_rejects_discarded_decision_or_changed_term_receipt(tmp_path, sample):
    from utils.large_text_multilingual_gate import cache_lint

    rows = pack(tmp_path, sample)
    path = tmp_path / "cache.jsonl"

    def check():
        path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf8")
        return cache_lint(path, target_langs=["EN", "FR"], term_base=tmp_path / "terms.xlsx")["hard_by_type"]

    assert not check()
    rows[1]["translations"]["EN"] = "Pts"
    assert not check()
    rows[1]["translations"]["EN"] = "Tokens"
    assert check()["project_name_changed"] == 1
    rows[1]["translations"]["EN"] = "Points"
    rows[3]["context"]["speaker"] = "Ben"
    assert check()["project_binding_changed"] == 1
    rows[3]["context"]["speaker"] = "Ada"
    rows[0]["translations"]["EN"] = "Get"
    assert check()["project_lock_changed"] == 1
    rows[0]["translations"]["EN"] = "Claim"
    terms(tmp_path, "v4")
    assert check()["project_term_evidence_changed"] == 1
    del rows[0]["project_memory"]
    assert check()["project_binding_changed"] == 1


@pytest.mark.parametrize("usage", ["按钮", "道具名"])
def test_ledger_checks_only_the_selected_usage(tmp_path, sample, usage):
    pack(tmp_path, sample)
    path = tmp_path / "terms.xlsx"
    book = load_workbook(path)
    book.active.append([3, "积分", "Points", "Points", "货币", "score", "v2", "PB", usage, "Arena"])
    book.save(path)
    book.close()
    manifest = dict(manifest_path="manifest.json", inputs=dict(
        target_languages=["EN", "FR"], items_jsonl=str(tmp_path / "pack/items.jsonl")))
    result = term_impact(manifest, path)
    if usage == "按钮":
        assert result["changes"] == []
        assert pack(tmp_path, sample)[1]["project_memory"]["EN"]["term"]["version"] == "v3"
    else:
        assert [(item["id"], item["lang"]) for item in result["changes"]] == [("score", "EN")]
        with pytest.raises(ValueError, match="term sense"):
            pack(tmp_path, sample)


def test_legacy_observation_without_issue_id_still_requires_retest(tmp_path, frame):
    from utils.project_feedback import feedback_report

    frame.pop("project_memory")
    frame["observations"][0].pop("issue_id")
    rows = pack(tmp_path, frame)
    assert feedback_report(rows, rows)["retest_cells"] == 1


def test_repair_preserves_feedback_and_counts_only_latest_physical_cell():
    from utils.project_feedback import merge_followup

    bound = {}
    observation = dict(scope="demo@1@en", kind="layout", screen="UI", issue_id="bug1")
    cell = dict(sheet="Game", id="entry", row=4, lang="EN", retest_needed=True, observations=[observation])
    scope = {("", "Game", "entry", None, "EN")}
    merge_followup(bound, dict(cells=[cell]), scope, single_book=True)
    with pytest.raises(ValueError, match="omitted"):
        merge_followup(bound, dict(cells=[]), scope, single_book=True)
    unrelated = dict(cell, retest_needed=False, observations=[dict(observation, issue_id="bug2")])
    with pytest.raises(ValueError, match="scope"):
        merge_followup(bound, dict(cells=[unrelated]), scope, single_book=True)
    merge_followup(bound, dict(cells=[dict(cell, row=2, retest_needed=False)]), scope, single_book=True)
    assert len(bound) == 1 and not any(c["retest_needed"] for c in bound.values())


def test_locale_from_target_column_applies_even_without_locale_column(tmp_path, sample):
    source = workbook(tmp_path / "game.xlsx", [
        ["ID", "CN", "PT-BR", "用途", "界面"], ["reward", "领取", "Obter", "按钮", "Shop"]])
    sample.update(lang="PT", project_memory=[dict(sample["project_memory"][0], target="Obter")])

    def prepare(region):
        scope = f"demo@25@pt-{region}"
        evidence = tmp_path / "feedback.json"
        evidence.write_text(json.dumps(dict(sample, scope=scope)), encoding="utf8")
        return prepare_pack(inputs=[source], work_dir=tmp_path / "pack", history_dirs=[], term_base=None,
                            task_mode="review", target_langs=["PT"], lqa_scope=scope, lqa_evidence=evidence)

    with pytest.raises(ValueError, match="locale"):
        prepare("PT")
    assert prepare("BR").items_jsonl.is_file()


def test_term_and_observation_projection_in_text_slots_and_retries():
    from utils.large_text_multilingual_executor import _template_request_row
    from utils.structured_text_template import TranslationSlot

    row = {"cn": "限购<@1>/<@2>/<@3>", "context": {
        "screen_evidence": {"translations": {"EN": {"_binding": ["secret"], "available_width_px": 86,
                                                     "retested_text": "Cap <@1>/<@2>/<@3>"}}}},
        "term_hits": [{"source": "限购", "translations": {"EN": "Cap", "DE": "Limit", "FR": "Plafond"},
                       "accepted_variants": {"DE": ["Höchstzahl"], "FR": ["Limite"]}}]}
    request = _template_request_row(row, "k", TranslationSlot("a", (), 0, "限购", "", "", "json"))
    for lang in ("EN", "FR"):
        for stage in ("translate", "review", "audit"):
            payload, _ = role_payload(dict(target_languages=[lang], **{
                "suggestions" if stage == "audit" else "rows": [dict(request, lang=lang)]}), stage)
            assert not any(x in str(payload) for x in ("secret", "width_px", "Cap <", "Höchstzahl", "'DE'"))
            assert ("Limite" in str(payload)) == (lang == "FR")
    payload, _ = role_payload(dict(target_languages=["EN"], rows=[row]), "translate")
    assert "Cap <" in str(payload) and "width_px" not in str(payload)
    assert "Höchstzahl" not in str(_language_review_row(row, "FR"))


@pytest.fixture
def frame(tmp_path, sample):
    workbook(tmp_path / "game.xlsx", [
        ["ID", "CN", "EN", "FR", "用途", "界面"],
        ["reward", "领取{0}", "Claim {0}", "Obtenir {0}", "按钮", "Shop"],
    ])
    record = sample["project_memory"][0]
    sample["project_memory"] = [record]
    record.update(cn="领取{0}", target="Claim {0}", copy="review", fit=dict(
        issue_id="loc-1", control="PrizeClaim", font="Game UI Bold", font_px=20,
        width_px=102, longest_values=[["{0}", "9999"]], longest_confirmed=True, rendered="Claim 9999"))
    sample["observations"] = [dict(
        sheet="Game", key="reward", role="control", screen="Shop", cn=record["cn"], original=record["target"],
        issue_id="loc-1", timestamp="0:04", batch_id="frame-set", kind="layout", retest="failed",
        available_width_px=85)]
    return sample


def test_observed_frame_is_local_and_cannot_validate_a_rewording(tmp_path, frame):
    from utils.project_feedback import feedback_report

    rows = pack(tmp_path, frame)
    assert "measured_reference" not in str(rows[0]["context"])
    result = feedback_report(rows, rows)
    assert result["retest_cells"] == 1 and result["frame_status"] == {"review_overflow": 1}
    selected = deepcopy(rows)
    selected[0]["translations"]["EN"] = "Get {0}"
    report = feedback_report(rows, selected)
    assert report["frame_status"] == {"remeasure_changed_text": 1}
    assert report["cells"][0]["observations"][0]["timestamp"] == "0:04"
    assert not report["writeback_approved"]
    with pytest.raises(ValueError, match="binding"):
        feedback_report(rows, [])
    with pytest.raises(ValueError, match="ambiguous"):
        feedback_report(rows, rows + rows)
    frame["observations"][0].update(kind="translation", retest="passed", approved_reference="Get {0}")
    rows = pack(tmp_path, frame)
    wire, guide = role_payload(dict(rows=rows), "review")
    assert "too_wide" in str(wire) and "measured_reference" in guide
    assert all(key not in str(wire) for key in ("longest_values", "frame-set", "Game UI Bold", "loc-1", "9999"))


@pytest.mark.parametrize("where,delta", [
    ("fit", dict(issue_id="loc-2")), ("fit", dict(control="unknown")), ("fit", dict(font="")),
    ("fit", dict(longest_confirmed=False)), ("fit", dict(longest_values=[])),
    ("fit", dict(longest_values=[["{1}", "9999"]])), ("fit", dict(rendered="Claim 9")),
    ("fit", dict(width_px=True)), ("obs", dict(timestamp=None)), ("obs", dict(available_width_px=-1)),
])
def test_invalid_frame_cannot_claim_a_measurement(tmp_path, frame, where, delta):
    record = frame["project_memory"][0]["fit"] if where == "fit" else frame["observations"][0]
    record.update(delta)
    with pytest.raises(ValueError, match="project memory"):
        pack(tmp_path, frame)


def test_full_offline_run_binds_followup_to_final_selection(tmp_path, frame):
    from test_large_text_multilingual_pipeline import Reviewer, Auditor, Translator
    from utils.large_text_multilingual_pipeline import run_pipeline
    from utils.large_text_multilingual_runner import full_review_evidence, standard_review_status, verify_excel_delivery

    evidence = tmp_path / "evidence.json"
    evidence.write_text(json.dumps(frame), encoding="utf8")
    audited = []

    class RecordingAuditor(Auditor):
        def audit_batch(self, suggestions):
            audited.extend(suggestions)
            return super().audit_batch(suggestions)

    result = run_pipeline(inputs=[tmp_path / "game.xlsx"], task_mode="review", task_dir=tmp_path,
                          target_langs=["EN", "FR"], history_dirs=[], term_base=None,
                          lqa_scope=frame["scope"], lqa_evidence=evidence, relay_config=None,
                          translation_client=Translator(), reviewer=Reviewer(), auditor=RecordingAuditor())
    manifest = json.loads(result.manifest.read_text(encoding="utf8"))
    assert manifest["review_coverage"]["independent_cells"] == 2
    assert [t["lang"] for t in audited if "project_rules" in str(t["context"])] == ["EN"]
    cache = Path(manifest["artifacts"]["final_cache"])
    report = Path(manifest["artifacts"]["project_followup"])
    assert manifest["project_followup"]["retest_cells"] == 1
    assert json.loads(report.read_text(encoding="utf8"))["cells"][0]["id"] == "reward"
    qa = load_workbook(result.delivery_dir / "QA摘要.xlsx", read_only=True)
    try:
        counts = dict(qa.active.values)
        assert counts["Game retest still needed (cells)"] == 1
        assert counts["In-game UI fit"] == "not measured"
    finally:
        qa.close()
    full_review_evidence(manifest, cache, 2, rescan=True)
    if os.getenv("LOCALIZATION_TEST_NATIVE_EXCEL") == "1":
        assert verify_excel_delivery(result.manifest)["readback_verified"]
        status = standard_review_status(result.manifest, rescan=True)
        assert status["verified"]
        assert status["project_feedback"] == dict(report=str(report.resolve()), retest_cells=1,
                                                   client_fit_verified=False, writeback_approved=False)
    stripped = deepcopy(manifest)
    del stripped["project_followup"], stripped["artifacts"]["project_followup"]
    with pytest.raises(ValueError, match="stale project feedback"):
        full_review_evidence(stripped, cache, 2)
    del stripped["inputs"]["feedback_pack"]
    with pytest.raises(ValueError, match="project feedback"):
        full_review_evidence(stripped, cache, 2, rescan=True)
    config_path = result.manifest.parent / "run_config.json"
    original = config_path.read_bytes()
    cfg = json.loads(original)
    del cfg["arguments"]["lqa_evidence"], cfg["feedback_binding"]
    for key in (None, "lqa_scope"):
        if key:
            del cfg["arguments"][key]
        config_path.write_text(json.dumps(cfg), encoding="utf8")
        with pytest.raises(ValueError, match="feedback"):
            full_review_evidence(stripped, cache, 2, rescan=True)
    config_path.write_bytes(original)
    with pytest.raises(ValueError, match="does not match"):
        full_review_evidence(dict(manifest, project_followup=dict(manifest["project_followup"], retest_cells=0)),
                             cache, 2, rescan=True)
    policy = tmp_path / "localization_ui.json"
    policy.write_text(json.dumps(dict(project=tmp_path.name, default="flexible")), encoding="utf8")
    with pytest.raises(ValueError, match="layout policy"):
        full_review_evidence(manifest, cache, 2)
    policy.unlink()
    qa_path = result.delivery_dir / "QA摘要.xlsx"
    book = load_workbook(qa_path)
    for label, value in book.active.iter_rows(max_col=2):
        if label.value == "Game retest still needed (cells)":
            value.value = 0
    book.save(qa_path)
    book.close()
    with pytest.raises(ValueError, match="feedback.*QA"):
        verify_excel_delivery(result.manifest)
    report.write_text("{}", encoding="utf8")
    with pytest.raises(ValueError, match="stale project feedback"):
        full_review_evidence(manifest, cache, 2)
    assert not standard_review_status(result.manifest)["verified"]


def test_interrupted_feedback_pack_must_not_be_replaced_before_retry(tmp_path, frame, monkeypatch):
    from test_large_text_style_hint import RecordingClient
    from utils import large_text_multilingual_pipeline as pipeline
    from utils.large_text_multilingual_runner import main

    evidence = tmp_path / "evidence.json"
    evidence.write_text(json.dumps(frame), encoding="utf8")
    client = RecordingClient()
    args = dict(inputs=[tmp_path / "game.xlsx"], task_mode="review", task_dir=tmp_path,
                target_langs=["EN", "FR"], history_dirs=[], term_base=None, relay_config=None,
                lqa_scope=frame["scope"], lqa_evidence=evidence, translation_client=client,
                reviewer=client, auditor=client)
    with monkeypatch.context() as m:
        def stop(*a, **kw):
            raise RuntimeError("offline stop")
        m.setattr(pipeline, "cache_lint", stop)
        with pytest.raises(RuntimeError, match="offline stop"):
            pipeline.run_pipeline(**args)
    work = tmp_path / "_work/large_text_multilingual"
    with pytest.raises(ValueError, match="cannot replace"):
        main(["prepare-pack", "--work-dir", str(work), "--input", str(tmp_path / "game.xlsx"),
              "--target-langs", "EN,FR", "--task-mode", "review"])
    (work / "items.jsonl").write_text("", encoding="utf8")
    with pytest.raises(ValueError, match="feedback pack"):
        pipeline.run_pipeline(**args, retry_failed=True)
    assert not any(client.contexts.values())


def test_unrelated_locale_and_local_evidence_never_reach_a_retried_language(tmp_path, sample):
    from utils.large_text_multilingual_executor import _request_row

    workbook(tmp_path / "game.xlsx", [
        ["ID", "CN", "EN", "FR", "用途", "场景", "说话人", "受话人"],
        ["talk", "等一下", None, None, "对白", "Door", "Ada", "Ben"],
    ])
    sample["project_memory"] = [dict(sample["project_memory"][2], row=2, target="")]
    fr = deepcopy(sample)
    fr.update(scope="demo@25@fr", lang="FR", review_revision="r12")
    fr["project_memory"][0].update(address="neutral")
    row, = pack(tmp_path, [fr, sample], "translate", "demo@25@en,fr")
    only, = pack(tmp_path, sample, "translate")
    assert _review_item_key(row, "EN") == _review_item_key(only, "EN")
    assert _review_item_key(row, "FR") != _review_item_key(only, "FR")
    request = _request_row(row, "x")
    en, guide = role_payload(dict(rows=[request], target_languages=["EN"]), "translate")
    assert "friends" in str(en) and "familiar" in str(en) and "relationship" in guide
    assert not any(k in str(en) for k in ("neutral", "_binding", "r16", "r12", "demo@25", "project_memory"))
    fr_wire, _ = role_payload(dict(suggestions=[dict(request, lang="FR")]), "audit")
    assert "neutral" in str(fr_wire) and "familiar" not in str(fr_wire)
    with pytest.raises(ValueError, match="scope"):
        pack(tmp_path, [fr, sample], "translate", "demo@26@en,fr")
    with pytest.raises(ValueError, match="scope"):
        pack(tmp_path, [fr, fr], "translate", "demo@25@en,fr")


def test_scope_fails_on_malformed_or_ambiguous_project_bindings(tmp_path, sample):
    for scope in ("demo@25@en-ZZZ", "demo@25@en,en", "demo@?@en"):
        with pytest.raises(ValueError, match="scope"):
            pack(tmp_path, dict(sample, scope=scope), scope=scope)
    for wrong in (dict(review_revision=True), dict(writeback_approved=True), dict(workbook="other.xlsx")):
        with pytest.raises(ValueError, match="scope"):
            pack(tmp_path, {**sample, **wrong})
    (tmp_path / "localization_ui.json").write_text(json.dumps(dict(project=tmp_path.name)), encoding="utf8")
    with pytest.raises(ValueError, match="project"):
        pack(tmp_path, sample)
    project_scope = tmp_path.name + "@25@en"
    assert pack(tmp_path, dict(sample, scope=project_scope), scope=project_scope)[0]["project_memory"]["EN"]


def test_declared_control_and_frame_must_agree(tmp_path, frame):
    workbook(tmp_path / "game.xlsx", [
        ["ID", "CN", "EN", "FR", "用途", "界面", "控件ID"],
        ["reward", "领取{0}", "Claim {0}", "Obtenir {0}", "按钮", "Shop", "OtherControl"],
    ])
    with pytest.raises(ValueError, match="control"):
        pack(tmp_path, frame)
    frame["project_memory"][0]["fit"]["control"] = "OtherControl"
    row, = pack(tmp_path, frame)
    assert "_binding_control" not in row
    frame["observations"].append(dict(frame["observations"][0]))
    with pytest.raises(ValueError, match="ambiguous"):
        pack(tmp_path, frame)


@pytest.mark.parametrize("control,observed", [(None, "PrizeClaim"), ("PrizeClaim", "Other")])
def test_declared_control_cannot_be_missing_or_conflict(tmp_path, frame, control, observed):
    workbook(tmp_path / "game.xlsx", [
        ["ID", "CN", "EN", "FR", "用途", "界面", "控件ID"],
        ["reward", "领取{0}", "Claim {0}", "Obtenir {0}", "按钮", "Shop", control]])
    frame["observations"][0]["control"] = observed
    with pytest.raises(ValueError, match="control"):
        pack(tmp_path, frame)


def test_single_line_measurement_and_layout_do_not_apply_to_prose(tmp_path, sample):
    from utils.ui_fit_risk import measured_sample

    for newline in ("&#10;", "&#x0a;", "&#13;", "\n", r"\n", "<br>"):
        with pytest.raises(ValueError, match="measured"):
            measured_sample("Buy" + newline + "now", [])
    workbook(tmp_path / "game.xlsx", [
        ["ID", "CN", "EN", "FR", "用途", "界面"], ["reward", "领取", "Claim", "Obtenir", "章节标题", "Shop"]])
    sample["project_memory"] = [dict(sample["project_memory"][0], role="title", text_type="章节标题")]
    with pytest.raises(ValueError, match="layout"):
        pack(tmp_path, sample)


def test_must_reconcile_a_retest_that_contradicts_a_copy_lock(tmp_path, frame):
    frame["project_memory"][0]["copy"] = "preserve"
    frame["observations"][0].update(kind="translation", retest="passed", approved_reference="Get {0}")
    with pytest.raises(ValueError, match="preserved"):
        pack(tmp_path, frame)


def test_directed_relationship_and_example_do_not_transfer_to_reverse_dialogue(tmp_path, sample):
    from utils.project_feedback import feedback_report

    origin = dict(key="talk", sheet="Game", row=5, cn="等一下", target="Wait")
    target = dict(origin, key="talk2", row=6)
    example = dict(kind="style", before="Hold on", confirmed=True, reusable=True, text_type="对白",
                   scene="Door", origin=origin, apply_to=target, lesson="keep_spoken_effect")
    sample.update(editorial_cases=[example], project_memory=[])
    with pytest.raises(ValueError, match="direction"):
        pack(tmp_path, sample)
    workbook(tmp_path / "game.xlsx", [
        ["ID", "CN", "EN", "FR", "用途", "场景", "说话人", "受话人"],
        ["talk", "等一下", "Wait", "Attends", "对白", "Door", "Ada", "Ben"],
        ["talk2", "等一下", "Wait", "Attends", "对白", "Door", "Ada", "Ben"],
    ])
    origin.update(row=2, speaker="Ada", addressee="Ben")
    target.update(row=3, speaker="Ada", addressee="Ben")
    rows = pack(tmp_path, sample)
    assert feedback_report(rows, rows)["cells"][0]["example"]["origin"] == rows[0]["key"]
    wire, _ = role_payload(dict(rows=[_language_review_row(rows[1], "EN")]), "review")
    assert "editorial_hint" in str(wire)
    assert all(k not in str(wire) for k in ("editorial_links", "_binding", "Hold on", "demo@25@en"))
    newer = pack(tmp_path, dict(sample, review_revision="r17"))
    assert _review_item_key(rows[1], "EN") != _review_item_key(newer[1], "EN")
    assert _review_item_key(rows[1], "FR") == _review_item_key(newer[1], "FR")
    for side in (origin, target):
        side.update(speaker="Ben", addressee="Ada")
    with pytest.raises(ValueError, match="direction"):
        pack(tmp_path, sample)


@pytest.mark.parametrize("header", ["功能", "系列"])
def test_same_screen_is_not_the_same_gameplay(tmp_path, sample, header):
    workbook(tmp_path / "game.xlsx", [
        ["ID", "CN", "EN", "FR", "用途", "界面", header],
        ["claim", "领取", "Claim", "Obtenir", "按钮", "Shop", "Season"],
        ["buy", "购买", "Buy", "Acheter", "按钮", "Shop", "Daily"],
    ])
    sample.update(project_memory=[], editorial_cases=[
        dict(kind="layout", lesson="omit_repeated_label", before="Get", confirmed=True, reusable=True,
             text_type="按钮", screen="Shop",
             origin=dict(key="claim", sheet="Game", row=2, cn="领取", target="Claim"),
             apply_to=dict(key="buy", sheet="Game", row=3, cn="购买", target="Buy"))])
    with pytest.raises(ValueError, match="feature"):
        pack(tmp_path, sample)


def test_pt_term_column_and_term_scope_are_part_of_the_binding(tmp_path, sample):
    source = workbook(tmp_path / "game.xlsx", [
        ["ID", "CN", "PT", "用途", "界面", "地区语言"], ["score", "积分", "Pontos", "道具名", "Arena", "pt-PT"]])
    evidence = tmp_path / "feedback.json"
    term = dict(sample["project_memory"][1]["term"], target="Pontos")
    sample.update(lang="PT", scope="demo@25@pt-PT", project_memory=[
        dict(sample["project_memory"][1], row=2, target="Pontos", copy="preserve", term=term)])
    evidence.write_text(json.dumps(sample), encoding="utf8")

    def glossary(header, usage="道具名", screen="Arena"):
        return workbook(tmp_path / "terms.xlsx", [
            ["ID", "CN", header, "类别", "概念ID", "版本", "用途", "适用界面"],
            [1, "积分", "Pontos", "货币", "score", "v3", usage, screen]])

    def prepare(header):
        return prepare_pack(inputs=[source], work_dir=tmp_path / "pack", history_dirs=[], term_base=glossary(header),
                            task_mode="review", target_langs=["PT"], lqa_scope=sample["scope"], lqa_evidence=evidence)

    with pytest.raises(ValueError, match="locale|term sense"):
        prepare("PT-BR")
    result = prepare("PT")
    manifest = dict(manifest_path="m", inputs=dict(target_languages=["PT"], items_jsonl=str(result.items_jsonl)))
    for changed in [("PT", "", "Arena"), ("PT", "道具名", ""), ("PT-BR",)]:
        assert term_impact(manifest, glossary(*changed))["review_required_cells"] == 1


@pytest.mark.parametrize("label,kind,lesson", [
    ("章节标题", "layout", "omit_repeated_label"), ("玩法说明", "function", "preserve_conditions"),
])
def test_chapter_or_other_rule_series_does_not_inherit_a_ui_example(tmp_path, sample, label, kind, lesson):
    workbook(tmp_path / "game.xlsx", [
        ["ID", "CN", "EN", "FR", "用途", "界面", "功能", "系列"],
        ["one", "领取", "Claim", "Obtenir", label, "Shop", "Prizes", "Daily"],
        ["two", "领取", "Claim", "Obtenir", label, "Shop", "Prizes", "Daily" if kind == "layout" else "Season"]])
    first = dict(key="one", sheet="Game", row=2, cn="领取", target="Claim")
    case = dict(kind=kind, lesson=lesson, before="Get", confirmed=True, reusable=True, text_type=label,
                screen="Shop", feature="Prizes", series="Daily", origin=first, apply_to=dict(first, key="two", row=3))
    sample.update(project_memory=[], editorial_cases=[case])
    with pytest.raises(ValueError, match="purpose|series"):
        pack(tmp_path, sample)
    if kind == "function":
        workbook(tmp_path / "game.xlsx", [
            ["ID", "CN", "EN", "FR", "用途", "界面", "功能", "系列"],
            ["one", "领取", "Claim", "Obtenir", label, "Shop", "Prizes", "Daily"],
            ["two", "领取", "Claim", "Obtenir", label, "Shop", "Prizes", "Daily"]])
        assert pack(tmp_path, sample)[1]["editorial_links"]["EN"]


def test_fragment_term_rule_must_match_a_hit_in_that_slot():
    ctx = {"segment_source_context": "json", "project_rules": {"translations": {
        "EN": {"term_source": "积分", "copy": "preserve", "_binding": ["private"]}}}}
    for text, hits in (("获得积分", [{"source": "积分", "translations": {"EN": "Points"}}]), ("离开", [])):
        row = dict(cn=text, lang="EN", context=ctx, term_hits=hits)
        for stage in ("translate", "review", "audit"):
            packet, _ = role_payload({"suggestions" if stage == "audit" else "rows": [row]}, stage)
            assert "preserve" in str(packet) and "private" not in str(packet)
            assert ("term_source" in str(packet)) == bool(hits)


@pytest.mark.parametrize("role,label,source,good,bad", [
    ("counter", "计数标签", "赛季限购：{0}/{1}", "Season cap: {0}/{1}", "Weekly cap: {0}/{1}"),
    ("rule", "玩法说明", "参与即可领奖", "Join to claim", "You must win to claim"),
    ("control", "按钮", "领取{0}", "Claim {0}", "Claim"),
    ("badge", "角标", "奥", "Ult", "#VALUE!"),
])
def test_lock_is_not_a_waiver(tmp_path, sample, role, label, source, good, bad):
    for target in (good, bad):
        workbook(tmp_path / "game.xlsx", [
            ["ID", "CN", "EN", "FR", "用途", "界面"],
            ["sample", source, target, "Témoin", label, "Test"]])
        sample["project_memory"] = [dict(
            key="sample", sheet="Game", row=2, cn=source, target=target, text_type=label,
            screen="Test", role=role, source_mode="cn", confirmed=True, copy="preserve")]
        if target == good:
            row, = pack(tmp_path, sample)
            assert row["translations"]["EN"] == good
        else:
            with pytest.raises(ValueError, match="preserved"):
                pack(tmp_path, sample)


def test_indexed_variables_repeat_and_unindexed_variables_can_differ():
    from utils.ui_fit_risk import measured_sample

    assert measured_sample("Join %s/%s", [["%s", "99"], ["%s", "123"]]) == "Join 99/123"
    with pytest.raises(ValueError, match="inconsistent"):
        measured_sample("{0}/{0}", [["{0}", "5"], ["{0}", "99"]])
    with pytest.raises(ValueError, match="unsupported"):
        measured_sample("Press <color=red>here</color>", [])


def test_natural_form_inside_dialogue_is_not_a_display_name(tmp_path, sample):
    from utils.large_text_multilingual_gate import cache_lint

    workbook(tmp_path / "terms.xlsx", [
        ["ID", "CN", "EN", "FR", "概念ID", "版本"],
        [1, "积分", "Points", "Points", "score", "v3"],
    ])
    workbook(tmp_path / "game.xlsx", [
        ["ID", "CN", "EN", "FR", "用途", "场景", "说话人", "受话人"],
        ["talk", "我有一积分。", "I have one point.", "J’ai un point.", "对白", "Door", "Ada", "Ben"],
    ])
    sample["project_memory"] = [dict(sample["project_memory"][2], row=2, cn="我有一积分。",
                                     target="I have one point.", term=sample["project_memory"][1]["term"])]
    pack(tmp_path, sample)
    result = cache_lint(tmp_path / "pack/items.jsonl", target_langs=["EN", "FR"], term_base=tmp_path / "terms.xlsx")
    assert not result["hard_by_type"]
