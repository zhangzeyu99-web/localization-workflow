"""No production clients, business workbooks or real delivery involved."""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest

from scripts.run_workflow_order import main as order_cli
from test_large_text_style_hint import RecordingClient, source_workbook
from utils import workflow_order as orders
from utils.large_text_multilingual_pipeline import resume_pipeline, run_pipeline
from utils.large_text_multilingual_runner import main as runner, verify_excel_delivery
from utils.relay_runtime import FatalRelayError, atomic_json, task_lock

NOW = datetime(2026, 12, 27, 2, 0, tzinfo=timezone.utc)
ACTOR = "execution"
RUNTIME = {"root": "offline", "base": "test", "protocol": orders.SCHEMA, "build": "one"}


@pytest.fixture(autouse=True)
def no_external_dependencies(monkeypatch):
    monkeypatch.setattr(orders, "runtime_identity", lambda: dict(RUNTIME))
    monkeypatch.setattr(orders, "_now", lambda: NOW)
    with patch("utils.large_text_multilingual_pipeline.OpenAICompatibleClient.__init__") as client:
        client.side_effect = AssertionError("no live clients")
        yield
        client.assert_not_called()


@pytest.fixture
def project(tmp_path):
    (tmp_path / "_work").mkdir()
    return tmp_path


def open_job(project, **kwargs):
    return orders.open_order(project, "case-1", "v7", ACTOR, now=NOW, **kwargs)


def status(path, minutes=0):
    return orders.snapshot(orders.load_order(path), now=NOW + timedelta(minutes=minutes))


def plan_job(project, **kwargs):
    task = project / "_work" / "sample"
    order = open_job(project, task_dirs=[task], cells=2, **kwargs)
    return order, task, orders._manifest(task)


def test_two_phase_offer_freezes_execution_and_rejects_stale_claims(project):
    order, task, manifest = plan_job(project)
    with pytest.raises(ValueError, match="already registered"):
        open_job(project)
    with pytest.raises(ValueError, match="owner"):
        orders.update(order, "offer", "other", 1, to="next", note="x")
    orders.update(order, "offer", ACTOR, 1, to="next", note="read local handoff")
    assert status(order)["owner"] == ACTOR
    assert status(order, 9)["alerts"] == []
    assert status(order, 10)["new_alerts"] == ["handoff_unacknowledged"]
    with pytest.raises(ValueError, match="handed"):
        run_pipeline(task_dir=task, order=order, actor=ACTOR, order_revision=2)
    assert not manifest.parent.exists()
    with pytest.raises(ValueError, match="revision"):
        orders.update(order, "accept", "next", 1)
    with pytest.raises(ValueError, match="owner"):
        orders.update(order, "accept", ACTOR, 2)
    orders.update(order, "accept", "next", 2)
    assert status(order)["owner"] == "next"
    with pytest.raises(ValueError):
        orders.update(order, "accept", "next", 3)
    assert status(order)["revision"] == 3


def test_live_lock_and_drift_block_handover(project):
    order, _, manifest = plan_job(project)
    with task_lock(manifest.parent):
        with pytest.raises(ValueError, match="live process"):
            orders.update(order, "offer", ACTOR, 1, to="next", note="x")
    with patch.object(orders, "runtime_identity", return_value={**RUNTIME, "build": "changed"}):
        assert status(order)["phase"] == "version_mismatch"
        with pytest.raises(ValueError, match="build drift"):
            orders.update(order, "offer", ACTOR, 1, to="next", note="x")
    assert status(order)["revision"] == 1


def test_open_rejects_out_of_project_or_reused_run_and_bad_clock(project):
    work = project / "_work" / "existing"
    orders._manifest(work).parent.mkdir(parents=True)
    orders._manifest(work).write_text("{}", encoding="utf-8")
    for paths in [[project.parent / "other"], [work], [work, work]]:
        with pytest.raises(ValueError):
            open_job(project, task_dirs=paths, cells=2)
    with pytest.raises(ValueError, match="timezone"):
        open_job(project, promised_by="2026-12-27T12:00")
    assert not list(orders.watch([project]))


def test_no_eta_early_warning_actual_reports_and_late_escalation(project):
    at = lambda mins: (NOW + timedelta(minutes=mins)).isoformat()  # noqa: E731
    order = open_job(project, promised_by=at(45), next_report_at=at(60))
    assert not status(order)["report_now"]
    assert status(order)["next_check_at"] == at(15)
    assert status(order, 15)["new_alerts"] == ["deadline_at_risk_no_eta"]
    assert status(order, 16)["report_now"]  # Polling is not reporting.
    orders.update(order, "report", ACTOR, 1, now=NOW + timedelta(minutes=17), reason="waiting for scope")
    assert not status(order, 18)["report_now"]
    assert status(order, 45)["new_alerts"] == ["promised_time_reached"]
    assert "checkpoint_due" in status(order, 47)["alerts"]
    assert orders.load_order(order)["history"][-1]["reason"] == "waiting for scope"


def test_pending_batch_does_not_hide_a_known_delay(project):
    one, two = [project / "_work" / name for name in ("one", "two")]
    order = open_job(project, task_dirs=[one, two], cells=4, tail_seconds=90,
                     promised_by=(NOW + timedelta(hours=1)).isoformat())
    state = orders.load_order(order)
    running = {"state": "running", "remaining": [2100, 4500], "recovery": "none"}
    planned = {"state": "planned", "recovery": "none"}
    with patch.object(orders, "_trace", side_effect=[(running, {"status": "running"}), (planned, None)]):
        view = orders.snapshot(state, now=NOW)
    assert "forecast_exceeds_promise" in view["new_alerts"]
    assert view["forecast"]["estimated_readback_at"] is None
    assert view["forecast"]["state"] == "native_only"
    running["remaining"] = [30, 60]
    assert not orders._forecast(state, [running, planned], [{}], NOW)["report_alerts"]


def test_heartbeat_during_startup_and_new_incidents(project):
    order, _, manifest = plan_job(project)
    state = orders.load_order(order)
    state["runs"][str(manifest)].update(phase="active", pid=os.getpid(), started=NOW.isoformat())
    assert "check_heartbeat" in orders.snapshot(state, now=NOW + timedelta(minutes=16))["alerts"]
    orders.update(order, "hold", ACTOR, 1, reason="missing source")
    orders.update(order, "report", ACTOR, 2, reason="reported missing source")
    assert not status(order)["report_now"]
    orders.update(order, "release", ACTOR, 3, reason="received")
    orders.update(order, "hold", ACTOR, 4, reason="different blocker")
    assert "blocked" in status(order)["new_alerts"]


def test_report_and_status_cli_and_broken_neighbor(project, capsys):
    assert order_cli(["open", "--project", str(project), "--key", "case-1", "--source-revision", "v7",
                      "--actor", ACTOR]) == 0
    order = Path(json.loads(capsys.readouterr().out)["order"])
    assert order_cli(["hold", "--order", str(order), "--actor", ACTOR,
                      "--revision", "1", "--reason", "pending source"]) == 0
    assert status(order)["phase"] == "blocked"
    neighbor = order.parent.parent / "job-broken" / "order.json"
    neighbor.parent.mkdir()
    neighbor.write_text("{", encoding="utf-8")
    views = list(orders.watch([project, project], now=NOW))
    assert {v["phase"] for v in views} == {"blocked", "inspect_record"}
    assert len(views) == 2
    orders.update(order, "release", ACTOR, 2, reason="source confirmed")
    assert status(order)["phase"] == "awaiting_scope"


def test_protected_legacy_and_blocked_reset(project):
    source = project / "test.xlsx"
    source_workbook(source)
    task = project / "_work" / "legacy"
    client = RecordingClient()
    result = run_pipeline(inputs=[source], term_base=None, history_dirs=[], target_langs=["EN"],
                          task_dir=task, relay_config=None, translation_client=client, reviewer=client, auditor=client)
    assert orders.native_link(result.manifest)["phase"] == "unbound"
    journal = result.manifest.parent / "relay_requests.jsonl"
    journal.write_text('{"event":"send","keys":["one"],"stage":"review"}\n' * 3, encoding="utf-8")
    before = journal.read_bytes()
    source.write_bytes(b"new revision")
    with pytest.raises(ValueError, match="source/terminology"):
        resume_pipeline(result.manifest, retry_failed=True)
    assert journal.read_bytes() == before


def run_job(project, order, task, client, book="source.xlsx"):
    source = project / book
    if not source.is_file():
        source_workbook(source)
    return run_pipeline(task_dir=task, inputs=[source], history_dirs=[], target_langs=["EN"], relay_config=None,
                        term_base=None, translation_client=client, reviewer=client, auditor=client,
                        order=order, actor=ACTOR, order_revision=status(order)["revision"], api_concurrency=2)


def fail_audit(project, order, task, client, reason="unavailable"):
    with patch.object(client, "audit_batch", side_effect=FatalRelayError(reason, "no private details")), \
            pytest.raises(FatalRelayError):
        run_job(project, order, task, client)


def test_offline_end_to_end_recovery_without_repeating_translation_or_keep(project, capsys):
    order, task, manifest = plan_job(project)
    client = RecordingClient()
    fail_audit(project, order, task, client)
    blocked = status(order)
    assert blocked["runs"][0]["recovery"] == "resume_once"
    assert blocked["phase"] == "blocked"
    assert "no private details" not in order.read_text(encoding="utf-8")
    assert runner(["status", "--manifest", str(manifest)]) == 0
    assert json.loads(capsys.readouterr().out)["coordination"]["owner"] == ACTOR
    with pytest.raises(ValueError, match="reserved"):
        resume_pipeline(manifest, order=order, actor=ACTOR, order_revision=blocked["revision"], api_concurrency=4)
    with pytest.raises(ValueError, match="coordinated"):
        resume_pipeline(manifest)
    with pytest.raises(ValueError, match="evidence"):
        resume_pipeline(manifest, order=order, actor=ACTOR, order_revision=blocked["revision"], retry_failed=True)
    assert [len(c) for c in client.contexts.values()] == [2, 2, 0]

    def offline(**kwargs):
        return run_pipeline(**kwargs, translation_client=client, reviewer=client, auditor=client)

    with patch("utils.large_text_multilingual_pipeline.run_pipeline", side_effect=offline):
        assert runner(["resume", "--manifest", str(manifest), "--order", str(order), "--actor", ACTOR,
                       "--order-revision", str(blocked["revision"])]) == 0
    assert [len(c) for c in client.contexts.values()] == [2, 2, 2]
    assert status(order)["phase"] == "awaiting_acceptance"
    assert status(order)["runs"][0]["coverage"]["independent_cells"] == 2
    with pytest.raises(ValueError, match="resume refused"):
        resume_pipeline(manifest, order=order, actor=ACTOR, order_revision=status(order)["revision"])


@pytest.mark.parametrize("cause", ["balance", "auth_or_balance", "configuration", "response"])
def test_not_a_transport_error_requires_diagnosis(project, cause):
    order, task, manifest = plan_job(project)
    fail_audit(project, order, task, RecordingClient(), cause)
    assert status(order)["runs"][0]["recovery"] == "diagnose"
    with pytest.raises(ValueError, match="evidence"):
        resume_pipeline(manifest, order=order, actor=ACTOR, order_revision=3)



def test_interrupted_run_checks_source_and_pause_before_recovery(project):
    order, task, manifest = plan_job(project)
    fail_audit(project, order, task, RecordingClient())
    orders.update(order, "hold", ACTOR, 3, reason="user pause")
    assert status(order)["runs"][0]["recovery"] == "none"
    with pytest.raises(ValueError, match="held"):
        resume_pipeline(manifest, order=order, actor=ACTOR, order_revision=4)
    orders.update(order, "release", ACTOR, 4, reason="resumed by owner")
    atomic_json(manifest.parent / "relay_progress.json",
                {"cooldown_remaining_seconds": 120, "updated_at": NOW.isoformat()})
    assert status(order)["runs"][0]["recovery"] == "cooldown"
    assert status(order, 2)["runs"][0]["recovery"] == "resume_once"
    (project / "source.xlsx").write_bytes(b"changed")
    assert status(order, 3)["runs"][0]["recovery"] == "changed_source"
    with pytest.raises(ValueError, match="changed_source"):
        resume_pipeline(manifest, order=order, actor=ACTOR, order_revision=5)


def verify_fixture(result):
    with patch("utils.xlsx_layout_probe.verify_excel_values",
               side_effect=lambda files: [{"normal_open": True, "path": str(p.resolve())} for p in files]):
        assert verify_excel_delivery(result.manifest)["readback_verified"]


@pytest.mark.parametrize("wrong", ["project", "build", None])
def test_order_carries_project_retest_and_rejects_lost_feedback(project, wrong):
    from test_project_feedback import workbook

    order, task, _ = plan_job(project, endpoint="review_first")
    source = workbook(project / "source.xlsx", [
        ["ID", "CN", "EN", "用途", "界面"], ["intro", "欢迎", None, "提示", "Home"],
        ["entry", "入口", None, "按钮", "Home"]])
    evidence = project / "lqa.json"
    scope = ("other" if wrong == "project" else project.name) + ("@v6@en" if wrong == "build" else "@v7@en")
    atomic_json(evidence, dict(
        schema="lqa-context-v1", scope=scope, workbook=source.name, lang="EN", review_revision="1",
        writeback_approved=False, observations=[dict(sheet="Game", key="entry", cn="入口", screen="Home",
            issue_id="01", original="Enter", role="control", kind="layout", retest="pending")],
        project_memory=[dict(sheet="Game", key="entry", row=3, cn="入口", screen="Home", target="",
            role="control", text_type="按钮", copy="review", layout="fixed", source_mode="cn", confirmed=True)]))
    client = RecordingClient()
    args = dict(task_dir=task, inputs=[source], history_dirs=[], target_langs=["EN"], relay_config=None,
                term_base=None, translation_client=client, reviewer=client, auditor=client, order=order,
                actor=ACTOR, order_revision=1, lqa_scope=scope, lqa_evidence=evidence)
    if wrong:
        with pytest.raises(ValueError, match="scope"):
            run_pipeline(**args)
        assert not any(client.contexts.values())
        return
    result = run_pipeline(**args)
    for stage in ("translate", "review", "audit"):
        assert sum("project_rules" in str(x) for x in client.contexts[stage]) == 1
    check = status(order)["runs"][0]["project_feedback"]
    assert check["retest_cells"] == 1 and check["writeback_approved"] is False
    verify_fixture(result)
    pub = task / "publication.json"
    atomic_json(pub, dict(key="case-1", source_revision="v7", hard_blockers=0, pending=[],
                          files=[orders._file_version(result.delivery_dir / source.name)],
                          qa=str(result.delivery_dir / "QA摘要.xlsx"), status="accepted_local",
                          project_gates_verified=True, readback_verified=True,
                          target_cells=2, reviewed=2, independent=2))
    candidate = orders._read(pub)
    from openpyxl import load_workbook
    other = result.delivery_dir / "other.xlsx"
    book = load_workbook(candidate["qa"])
    for label, value in book.active.iter_rows(max_col=2):
        if label.value == "Game retest still needed (cells)":
            value.value = 0
    book.save(other)
    book.close()
    atomic_json(pub, {**candidate, "qa": str(other)})
    with pytest.raises(ValueError, match="feedback.*QA"):
        orders.update(order, "local", ACTOR, 3, receipt=pub)
    atomic_json(pub, candidate)
    orders.update(order, "local", ACTOR, 3, receipt=pub)
    assert status(order)["phase"] == "awaiting_user_review"
    policy = project / "localization_ui.json"
    atomic_json(policy, dict(project=project.name, default="flexible"))
    assert status(order)["phase"] == "stale_evidence"
    with pytest.raises(ValueError, match="local receipt changed"):
        orders.update(order, "offer", ACTOR, 4, to="intake", note="check candidate")
    policy.unlink()
    assert status(order)["phase"] == "awaiting_user_review"
    atomic_json(Path(check["report"]), {})
    assert status(order)["phase"] == "stale_evidence"


@pytest.mark.parametrize("drift", [None, "run_config.json", "native_excel_acceptance.json"])
def test_evidence_not_claims_and_versioned_delivery(project, drift):
    order, task, _ = plan_job(project, endpoint="forward")
    result = run_job(project, order, task, RecordingClient())
    delivered = result.delivery_dir / "source.xlsx"
    pub = task / "publication.json"
    local = {"key": "case-1", "source_revision": "v7", "hard_blockers": 0, "pending": [],
             "files": [orders._file_version(delivered)], "qa": str(result.delivery_dir / "QA摘要.xlsx"),
             "status": "accepted_local", "project_gates_verified": True, "readback_verified": True,
             "target_cells": 2, "reviewed": 2, "independent": 2}
    local.update(receipt_id="offline", authorization_ref="test only", endpoint="forward", target_verified=True)
    atomic_json(pub, local)
    with pytest.raises(ValueError, match="Excel"):
        orders.update(order, "local", ACTOR, 3, receipt=pub)
    verify_fixture(result)
    for change in ({"independent": 1}, {"hard_blockers": 1}, {"key": "another"},
                   {"source_revision": "v6"}, {"status": "accepted_local_candidate"}):
        atomic_json(pub, {**local, **change})
        with pytest.raises(ValueError):
            orders.update(order, "local", ACTOR, 3, receipt=pub)
    atomic_json(pub, local)
    orders.update(order, "local", ACTOR, 3, receipt=pub)
    with pytest.raises(ValueError, match="authorized endpoint|readback"):
        orders.update(order, "delivered", ACTOR, 4, receipt=pub)
    if drift:
        atomic_json(result.manifest.parent / drift, {"changed": True})
        assert status(order)["phase"] == "stale_evidence"
        with pytest.raises(ValueError, match="receipt changed"):
            orders.update(order, "offer", ACTOR, 4, to="forwarder", note="do not send")
        return
    orders.update(order, "offer", ACTOR, 4, to="forwarder", note="publication.json")
    assert status(order)["phase"] == "awaiting_ack"
    orders.update(order, "accept", "forwarder", 5)
    assert status(order)["phase"] == "awaiting_receipt"
    receipt = task / "delivery.json"
    ack = {"key": "case-1", "source_revision": "v7", "endpoint": "forward", "target_verified": True,
           "receipt_id": "offline", "authorization_ref": "test only", "readback_verified": True, "files": local["files"]}
    for change in ({"readback_verified": False}, {"target_verified": False}, {"receipt_id": None},
                   {"files": [orders._file_version(pub)]}, {"endpoint": "writeback"}, {"source_revision": "v8"}):
        atomic_json(receipt, {**ack, **change})
        with pytest.raises(ValueError):
            orders.update(order, "delivered", "forwarder", 6, receipt=receipt)
    for change in ({"status": "failed"}, {"pending": ["check"]}, {"hard_blockers": 1}, {"receipt_id": " "}):
        atomic_json(receipt, {"status": "sent", "coordination": {**ack, **change}})
        with pytest.raises(ValueError):
            orders.update(order, "delivered", "forwarder", 6, receipt=receipt)
    atomic_json(receipt, ack)
    orders.update(order, "delivered", "forwarder", 6, receipt=receipt)
    assert status(order)["phase"] == "delivered"
    assert not status(order)["external_action_authorized"]
    assert not list(orders.watch([project]))
    with pytest.raises(ValueError, match="do not resend"):
        orders.update(order, "delivered", "forwarder", 7, receipt=receipt)
    delivered.write_bytes(b"modified")
    assert status(order)["phase"] == "stale_evidence"


def test_legacy_relative_evidence_is_readable_from_another_directory_but_not_rebound(tmp_path, monkeypatch):
    from utils.large_text_multilingual_runner import _evidence_base, standard_review_status, verify_excel_delivery

    monkeypatch.chdir(tmp_path)
    source_workbook(Path("original.xlsx"))
    client = RecordingClient()
    result = run_pipeline(task_dir=Path("local_run"), inputs=[Path("original.xlsx")], term_base=None, history_dirs=[],
                          target_langs=["EN"], relay_config=None, translation_client=client, reviewer=client, auditor=client)
    path = result.manifest.resolve()
    with patch("utils.xlsx_layout_probe.verify_excel_values",
               side_effect=lambda files: [{"normal_open": True, "path": str(p.resolve())} for p in files]):
        verify_excel_delivery(path)
    before = path.read_bytes()
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.chdir(other)
    assert standard_review_status(path, rescan=True)["verified"]
    with pytest.raises(ValueError, match="working directory"):
        resume_pipeline(path)
    assert not (other / "local_run").exists()
    assert before == path.read_bytes()
    for wrong in ("../wrong", "other", "/ambiguous/../folder"):
        with pytest.raises((ValueError, OSError)):
            _evidence_base({"work_dir": wrong, "manifest_path": "unrelated"}, path)
    (tmp_path / "original.xlsx").write_bytes(b"new")
    assert not standard_review_status(path, rescan=True)["verified"]


def test_managed_profile_refuses_implicit_route_without_touching_source(project, monkeypatch):
    profile = project / "order-runtime.json"
    monkeypatch.setattr(orders, "PROFILE", profile)
    atomic_json(profile, {"workspace": str(project), "runtime": {**RUNTIME, "base": "other"}})
    task = project / "_work" / "sample"
    with pytest.raises(ValueError, match="requires an order"):
        run_pipeline(task_dir=task, inputs=[project / "source.xlsx"])
    with pytest.raises(ValueError, match="validated build"):
        plan_job(project)
    assert not task.exists()
    atomic_json(profile, {"workspace": str(project), "runtime": RUNTIME})
    order, task, _ = plan_job(project)
    with pytest.raises(ValueError, match="full/all"):
        run_pipeline(task_dir=task, order=order, actor=ACTOR, order_revision=1, proofread_mode="basic")


def test_live_stalled_and_orphan_are_never_automatic_retries(project):
    order, task, manifest = plan_job(project)
    fail_audit(project, order, task, RecordingClient())
    state = orders.load_order(order)
    run = state["runs"][str(manifest)]
    run.update(phase="active", pid=os.getpid(), started=NOW.isoformat())
    atomic_json(order, state)
    with patch("utils.large_text_multilingual_proofread._pid_is_running", return_value=True):
        at = datetime.now(timezone.utc) + timedelta(hours=2)
        view = orders.snapshot(state, now=at)
        assert "check_heartbeat" in view["new_alerts"]
        assert view["runs"][0]["recovery"] == "none"
        with pytest.raises(ValueError, match="busy"):
            resume_pipeline(manifest, order=order, actor=ACTOR, order_revision=3)
    with patch("utils.large_text_multilingual_proofread._pid_is_running", return_value=False):
        assert status(order)["runs"][0]["recovery"] == "diagnose"
        with pytest.raises(ValueError, match="evidence"):
            resume_pipeline(manifest, order=order, actor=ACTOR, order_revision=3)


def test_recovery_once_then_scoped_diagnosis_and_no_budget_reset(project):
    order, task, manifest = plan_job(project)
    client = RecordingClient()
    fail_audit(project, order, task, client)
    with patch("utils.large_text_multilingual_pipeline._run_pipeline", side_effect=FatalRelayError("unavailable", "")):
        with pytest.raises(FatalRelayError):
            resume_pipeline(manifest, order=order, actor=ACTOR, order_revision=3)
    assert status(order)["runs"][0]["recovery"] == "diagnose"
    evidence = task / "diagnosis.json"
    proof = {"key": "case-1", "source_revision": "v7", "revision": 5, "manifest": str(manifest),
             "confirmed_idle": True, "resolution": "mock service restored"}
    for record in (proof, {**proof, "retry_failed": True, "revision": 3},
                   {**proof, "retry_failed": True, "key": "wrong"}):
        atomic_json(evidence, record)
        with pytest.raises(ValueError, match="diagnosis"):
            resume_pipeline(manifest, order=order, actor=ACTOR, order_revision=5, diagnosis=evidence, retry_failed=True)
    assert not (manifest.parent / "relay_requests.jsonl").exists()
    atomic_json(evidence, proof)
    with patch("utils.large_text_multilingual_pipeline.run_pipeline",
               side_effect=lambda **kw: run_pipeline(**kw, translation_client=client, reviewer=client, auditor=client)):
        resume_pipeline(manifest, order=order, actor=ACTOR, order_revision=5, diagnosis=evidence)
    assert [len(c) for c in client.contexts.values()] == [2, 2, 2]


def test_forecast_is_shared_and_includes_final_acceptance_once(project, capsys):
    order, task, manifest = plan_job(project, tail_seconds=240)
    run_job(project, order, task, RecordingClient())
    native = orders._read(manifest)
    at = orders._time(native["phase_events"][-1]["at"])
    state = orders.load_order(order)
    state.update(next_report_at=(at + timedelta(hours=1)).isoformat(),
                 promised_by=(at + timedelta(minutes=5)).isoformat())
    atomic_json(order, state)
    a = orders.snapshot(state, now=at)
    b = orders.snapshot(state, now=at + timedelta(seconds=90))
    assert "forecast_exceeds_promise" in a["new_alerts"]
    assert a["forecast"]["estimated_readback_at"] == b["forecast"]["estimated_readback_at"]
    assert "acceptance_overrun" in orders.snapshot(state, now=at + timedelta(minutes=8))["alerts"]
    later = {**state, "promised_by": None}
    assert orders.snapshot(later, now=at)["next_check_at"] == (at + timedelta(seconds=420)).isoformat()
    with patch.object(orders, "_now", return_value=at):
        assert runner(["record-report", "--manifest", str(manifest), "--reason", "test only",
                       "--next-report-at", (at + timedelta(minutes=8)).isoformat(), "--order", str(order),
                       "--actor", ACTOR, "--order-revision", "3"]) == 0
        ack = json.loads(capsys.readouterr().out)
        assert not ack["report_now"]
        assert not manifest.with_suffix(".reporting.json").exists()
        assert runner(["status", "--manifest", str(manifest)]) == 0
        report = json.loads(capsys.readouterr().out)
        assert report["delivery"]["promised_by"] == state["promised_by"]
        assert not report["delivery"]["report_now"]


def test_multiple_batches_and_repair_keep_one_business_denominator(project):
    first, second, repair = (project / "_work" / part for part in ("first", "second", "repair"))
    order = open_job(project, task_dirs=[first, second], cells=4)
    run_job(project, order, first, RecordingClient())
    assert status(order)["phase"] == "ready"
    with pytest.raises(ValueError, match="finish planned"):
        orders.update(order, "repair", ACTOR, 3, task_dirs=[repair], reason="scope")
    client = RecordingClient()
    with pytest.raises(ValueError, match="overlapping primary"):
        run_job(project, order, second, client)
    assert not any(client.contexts.values())
    run_job(project, order, second, client, "second.xlsx")
    assert status(order)["phase"] == "awaiting_acceptance"
    orders.update(order, "repair", ACTOR, 5, task_dirs=[repair], reason="two changed cells only")
    assert status(order)["phase"] == "ready"
    run_job(project, order, repair, RecordingClient())
    view = status(order)
    assert view["target_cells"] == 4
    assert view["phase"] == "awaiting_acceptance"
    assert [r["repair"] for r in view["runs"]] == [False, False, True]


def test_live_proofread_lock_and_config_drift_block_an_unattended_restart(project):
    order, task, manifest = plan_job(project)
    fail_audit(project, order, task, RecordingClient())
    lock = manifest.parent / "deep_proofread" / "proofread.lock"
    atomic_json(lock, {"pid": os.getpid()})
    assert status(order)["runs"][0]["recovery"] == "none"
    with pytest.raises(ValueError, match="busy"):
        resume_pipeline(manifest, order=order, actor=ACTOR, order_revision=3)
    lock.unlink()
    config_path = manifest.parent / "run_config.json"
    config = orders._read(config_path)
    config["arguments"]["target_langs"] = ["FR"]
    atomic_json(config_path, config)
    assert status(order)["runs"][0]["state"] == "incomplete_evidence"
    with pytest.raises(ValueError, match="wrong task"):
        resume_pipeline(manifest, order=order, actor=ACTOR, order_revision=3)


def test_failed_before_first_request_can_be_replanned_but_not_after_use(project):
    order, task, manifest = plan_job(project)
    with pytest.raises(FileNotFoundError):
        run_pipeline(task_dir=task, order=order, actor=ACTOR, order_revision=1, inputs=[project / "missing.xlsx"])
    assert status(order)["runs"][0]["state"] == "missing_manifest"
    fresh = project / "_work" / "fresh"
    args = dict(manifest=manifest, new_task_dir=fresh, reason="fixed missing workbook")
    atomic_json(manifest.parent / "relay_progress.json", {"requests": 1})
    with pytest.raises(ValueError, match="pre-request"):
        orders.update(order, "reconcile", ACTOR, 3, **args)
    atomic_json(manifest.parent / "relay_progress.json", {"requests": 0})
    orders.update(order, "reconcile", ACTOR, 3, **args)
    assert status(order)["runs"][0]["manifest"] == str(orders._manifest(fresh))
    assert run_job(project, order, fresh, RecordingClient()).manifest == orders._manifest(fresh)


def test_order_finalization_after_interrupted_publication_is_verify_only(project):
    order, task, manifest = plan_job(project)
    client = RecordingClient()
    result = run_job(project, order, task, client)
    state = orders.load_order(order)
    state["runs"][str(manifest)].update(phase="interrupted", cause="OSError")
    atomic_json(order, state)
    assert status(order)["runs"][0]["recovery"] == "verify_only"
    with pytest.raises(ValueError, match="verify completed"):
        orders.update(order, "reconcile", ACTOR, 3, manifest=manifest, reason="startup verification")
    verify_fixture(result)
    assert order_cli(["reconcile", "--order", str(order), "--revision", "3", "--actor", ACTOR,
                      "--manifest", str(manifest), "--reason", "completed before interruption"]) == 0
    assert status(order)["phase"] == "awaiting_acceptance"
    assert [len(c) for c in client.contexts.values()] == [2, 2, 2]


@pytest.mark.parametrize("role", ["relay_config", "review_relay_config", "audit_relay_config"])
def test_changed_model_refused_but_key_rotation_reuses_checkpoint(project, role):
    from utils.workflow_order_binding import service_identity

    order, task, manifest = plan_job(project)
    source = project / "source.xlsx"
    source_workbook(source)
    service = project / "offline.json"
    values = dict(model="offline", base_url="https://example.invalid/v1", api_key="old-secret")
    atomic_json(service, values)
    configs = {"relay_config": None, role: service}
    client = RecordingClient()
    client.checkpoint_identity = service_identity(configs)[role]
    with patch.object(client, "audit_batch", side_effect=FatalRelayError("unavailable", "offline")), \
            pytest.raises(FatalRelayError):
        run_pipeline(task_dir=task, inputs=[source], target_langs=["EN"], term_base=None, history_dirs=[],
                     order=order, actor=ACTOR, order_revision=1, translation_client=client, reviewer=client,
                     auditor=client, **configs)
    for artifact in (order, manifest, manifest.parent / "run_config.json"):
        assert "old-secret" not in artifact.read_text(encoding="utf-8")
    atomic_json(service, {**values, "model": "different-model"})
    assert status(order)["runs"][0]["recovery"] == "check_provider"
    with pytest.raises(ValueError, match="relay model"):
        resume_pipeline(manifest, order=order, actor=ACTOR, order_revision=3)
    assert status(order)["revision"] == 3
    atomic_json(service, {**values, "api_key": "new-secret"})
    with patch("utils.large_text_multilingual_pipeline.run_pipeline",
               side_effect=lambda **kw: run_pipeline(**kw, translation_client=client, reviewer=client, auditor=client)):
        resume_pipeline(manifest, order=order, actor=ACTOR, order_revision=3)
    assert [len(c) for c in client.contexts.values()] == [2, 2, 2]


def test_immutable_native_pack_and_shared_cooldown(project):
    one, two = [project / "_work" / name for name in ("first", "second")]
    order = open_job(project, task_dirs=[one, two], cells=4)
    client = RecordingClient()
    fail_audit(project, order, one, client)
    m = orders._manifest(one)
    atomic_json(m.parent / "relay_progress.json", {"cooldown_remaining_seconds": 120, "updated_at": NOW.isoformat()})
    with pytest.raises(ValueError, match="cooldown"):
        run_job(project, order, two, client, "separate.xlsx")
    native = orders._read(m)
    for change in ({"proofread_mode": "sampled"}, {"target_languages": ["FR"]},
                   {"source_mode": "en"}, {"audit_policy": "risk_tiered"}):
        atomic_json(m, {**native, "inputs": {**native["inputs"], **change}})
        with pytest.raises(ValueError, match="manifest drift"):
            resume_pipeline(m, order=order, actor=ACTOR, order_revision=3)
    atomic_json(m, native)
    with pytest.raises(ValueError, match="coordinated native"):
        runner(["prepare", "--work-dir", str(m.parent), "--items-jsonl", str(m.parent / "items.jsonl"),
                "--target-langs", "FR", "--proofread-mode", "sampled"])
    (m.parent / "items.jsonl").write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError, match="prepared inputs"):
        resume_pipeline(m, order=order, actor=ACTOR, order_revision=3)
    assert [len(c) for c in client.contexts.values()] == [2, 2, 0]
    assert status(order)["revision"] == 3


def test_no_new_acceptance_after_budget_or_config_changes(project):
    order, task, manifest = plan_job(project)
    fail_audit(project, order, task, RecordingClient())
    state = orders.load_order(order)
    state["runs"][str(manifest)].update(phase="active", pid=1234)
    atomic_json(order, state)
    config = orders._read(manifest.parent / "run_config.json")
    config["arguments"]["api_concurrency"] = 5
    atomic_json(manifest.parent / "run_config.json", config)
    with patch("utils.large_text_multilingual_proofread._pid_is_running", return_value=False):
        assert status(order)["runs"][0]["state"] == "incomplete_evidence"
        with pytest.raises(ValueError, match="wrong task"):
            resume_pipeline(manifest, order=order, actor=ACTOR, order_revision=3, retry_failed=True)
    assert not (manifest.parent / "relay_requests.jsonl").exists()


def test_review_first_cannot_be_recorded_as_delivery_and_missing_evidence_stays_visible(project):
    order, task, _ = plan_job(project, endpoint="review_first")
    result = run_job(project, order, task, RecordingClient())
    delivered = result.delivery_dir / "source.xlsx"
    pub = task / "publication.json"
    candidate = {"key": "case-1", "source_revision": "v7", "hard_blockers": 0, "pending": [],
                 "files": [orders._file_version(delivered)], "qa": str(result.delivery_dir / "QA摘要.xlsx"),
                 "status": "accepted_local_candidate", "project_gates_verified": True, "readback_verified": True,
                 "target_cells": 2, "reviewed": 2, "independent": 2}
    verify_fixture(result)
    for issue in ({"hard_blockers": 1}, {"pending": ["unconfirmed"]}, {"readback_verified": False}):
        atomic_json(pub, {**issue, "coordination": candidate})
        with pytest.raises(ValueError):
            orders.update(order, "local", ACTOR, 3, receipt=pub)
    atomic_json(pub, candidate)
    orders.update(order, "local", ACTOR, 3, receipt=pub)
    assert status(order, 120)["phase"] == "awaiting_user_review"
    assert not status(order, 120)["report_now"]
    assert len(list(orders.watch([project]))) == 1
    orders.update(order, "offer", ACTOR, 4, to="preparer", note="for user review")
    orders.update(order, "accept", "preparer", 5)
    receipt = task / "delivery.json"
    atomic_json(receipt, {**candidate, "receipt_id": "none", "target_verified": True,
                          "endpoint": "review_first", "authorization_ref": "not authorized"})
    with pytest.raises(ValueError, match="endpoint"):
        orders.update(order, "delivered", "preparer", 6, receipt=receipt)
    delivered.write_bytes(b"new candidate")
    with pytest.raises(ValueError, match="receipt changed"):
        orders.update(order, "offer", "preparer", 6, to="forwarder", note="misroute")
    assert status(order)["phase"] == "stale_evidence"
