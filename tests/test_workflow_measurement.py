import json
from datetime import datetime, timedelta, timezone

from openpyxl import Workbook, load_workbook
import pytest

from utils.large_text_multilingual_runner import MANIFEST_NAME, _file_version, main
from utils.workflow_measurement import _relay, measure_publication, measure_run


def test_resume_measurement_distinguishes_elapsed_rework_and_provider_settlement(tmp_path):
    m = dict(work_dir=str(tmp_path), inputs=dict(target_languages=["FR"]), status="complete",
             created_at="2026-12-12T09:00:00+08:00", phase_events=[
                 dict(event="start", phase="review", at="2026-12-12T09:00:00+08:00"),
                 dict(event="done", phase="review", at="2026-12-12T09:01:00+08:00", seconds=60),
                 dict(event="done", phase="audit", at="2026-12-12T09:01:30+08:00", seconds=60)])
    (tmp_path / "readback_gate.json").write_text(json.dumps(dict(
        checked_target_cells=200, readback_verified=True, hard_blockers=0,
        cache_readback=dict(checked_target_cells=200, hard_blockers=0,
                            target_languages=["FR"], cache_matches_delivery=True))), encoding="utf8")
    sent = dict(stage="audit", event="send", keys=["k"])
    events = [sent, dict(event="error", stage="audit", category="rate_limit", elapsed=3),
              dict(event="reset_exhausted", keys=["k"]), dict(sent, slot_wait=1),
              dict(event="result", stage="audit", usage=dict(total_tokens=100), elapsed=4)]
    journal = tmp_path / "relay_requests.jsonl"
    journal.write_text("\n".join(map(json.dumps, events)) + "\n", encoding="utf8")
    result = measure_run(m)
    assert result["seconds_per_1000"] == 450
    assert result["settlement"] is None and not result["relay"]["usage_complete"]
    assert result["relay"]["reported_tokens"] == 100
    assert result["relay"]["repeat_request_fraction"] == 0.5
    assert result["relay"]["rate_limit_events"] == 1
    assert result["relay"]["stages"]["audit"]["slot_wait_seconds"] is None
    receipt = dict(basis="provider_settlement", currency="USD", receipt_id="r-1",
                   amount="1.23", scope=result["scope"])
    assert measure_run(m, settlement=receipt)["settlement"]["cost_per_1000"] == "6.150000"
    for invalid in [dict(amount="-1"), dict(amount="NaN"), dict(basis="estimate"),
                    dict(scope=dict(result["scope"], readback_cells=199))]:
        with pytest.raises(ValueError):
            measure_run(m, settlement={**receipt, **invalid})
    with journal.open("a", encoding="utf8") as stream:
        stream.write("{")
    with pytest.raises(ValueError):
        measure_run(m, settlement=receipt)
    assert measure_run(dict(m, status="running"))["seconds_per_1000"] is None


def test_legacy_count_needs_matching_readback_and_exact_language_scope(tmp_path):
    m = dict(work_dir=str(tmp_path), inputs=dict(target_languages=["EN", "ES"]),
             status="complete", created_at="2026-12-01T10:00:00+08:00")
    cache = dict(cache_matches_delivery=True, hard_blockers=0, checked_rows=5, target_languages=["EN", "ES"])
    for override, expected in [
            ({}, 10), ({"checked_rows": 4}, 0), ({"target_languages": ["FR", "EN"]}, 0),
            ({"checked_target_cells": 10, "target_languages": ["FR", "EN"]}, 0),
            ({"checked_target_cells": 10, "cache_matches_delivery": None}, 0),
            ({"checked_target_cells": 10, "cache_matches_delivery": False}, 0)]:
        (tmp_path / "readback_gate.json").write_text(json.dumps(dict(
            checked_target_cells=10, readback_verified=True, hard_blockers=0,
            cache_readback={**cache, **override})), encoding="utf8")
        assert measure_run(m)["scope"]["readback_cells"] == expected


def _log(path, events):
    path.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf8")


def _save(path, data):
    path.write_text(json.dumps(data), encoding="utf8")


def test_unknown_wait_is_local_to_the_stage_and_unbalanced_journals_are_not_billable(tmp_path):
    journal = tmp_path / "relay_requests.jsonl"
    send = dict(event="send", stage="audit", keys=["a"])
    done = dict(event="result", stage="audit", usage=dict(total_tokens=10))
    events = [send, dict(send, stage="review", slot_wait=1.5, keys=["b"]),
              dict(done, stage="review"), done]
    _log(journal, events)
    measured = _relay(journal)
    assert measured["journal_complete"] and measured["usage_complete"]
    _log(journal, [send, dict(done, usage=dict(total_tokens=3, prompt_tokens=9))])
    assert _relay(journal)["reported_tokens"] is None and not _relay(journal)["usage_complete"]
    _log(journal, [dict(event="reset_exhausted", keys=[]), *events])
    assert _relay(journal) == measured
    assert measured["stages"]["audit"]["slot_wait_seconds"] is None
    assert measured["stages"]["review"]["slot_wait_seconds"] == 1.5
    for bad in [[send], [done, send], [send, dict(done, stage="review")], [done],
                [dict(send, keys=[]), done], [dict(event="reset_exhausted", keys=None)],
                [[], None, {}, dict(send, keys="x")], [send, dict(done, usage={"total_tokens": -3})]]:
        _log(journal, events + bad)
        assert not _relay(journal)["journal_complete"]
    _save(tmp_path / "relay_progress.json", {"task_stage_totals": measured["stages"]})
    _log(journal, events[1:3])
    assert not _relay(journal)["matches_recorded_totals"]


@pytest.fixture
def order(tmp_path):
    work = tmp_path / "_work" / "order"
    work.mkdir(parents=True)

    book = tmp_path / "final.xlsx"
    wb = Workbook()
    wb.active.title = "UI"
    wb.active.append(["ID", "CN", "EN"])
    wb.active.append(["a", "领取", "Claim"])
    wb.active.append(["b", "打开", "Open"])
    wb.save(book)
    wb.close()
    qa = tmp_path / "QA摘要.xlsx"
    wb = Workbook()
    wb.active.append(["QA", "OK"])
    wb.save(qa)
    wb.close()
    rows = [dict(id=k, cn=cn, sheet="UI", source_file=book.name, row=i, translations={"EN": text})
            for i, (k, cn, text) in enumerate([("a", "领取", "Claim"), ("b", "打开", "Open")], 2)]
    matrix = work / "matrix.jsonl"
    _log(matrix, rows)
    bind = dict(cache_jsonl=str(matrix), checked_rows=2, checked_target_cells=2, checked_protected_cells=4,
                target_languages=["EN"], hard_blockers=0, cache_matches_delivery=True)
    gate = dict(delivery_dir=str(tmp_path), target_languages=["EN"], readback_verified=True, hard_blockers=0,
                scope_cache=str(matrix), checked_target_cells=2,
                files=[dict(name=p.name, bytes=p.stat().st_size) for p in (book, qa)])
    receipt = work / "publication.json"
    # Model the actual order: save the delivery, QA and matrix before recording acceptance.
    accepted = datetime.now(timezone.utc)

    def at(seconds):
        stamp = accepted - timedelta(seconds=seconds)
        # Older native runs recorded local phase times; the receipt includes its offset.
        return stamp.astimezone().replace(tzinfo=None).isoformat() if seconds == 100 else stamp.isoformat()

    _save(receipt, dict(accepted_at=at(0), gate=gate, bind=bind,
                        normal=[dict(path=str(p), cells=n, normal_open=True) for p, n in ((book, 9), (qa, 2))]))
    for label, start, end, data in [
            ("main", 100, 30, [rows[0], dict(rows[1], translations={"EN": "Unlock"})]),
            ("focus", 40, 10, [dict(rows[1], row=2)])]:
        run = work / label / "_work" / "large_text_multilingual"
        run.mkdir(parents=True)
        path, cache = run / MANIFEST_NAME, run / "final_cache.jsonl"
        _log(cache, [dict(r, source_file=label + ".xlsx") for r in data])
        source, directory = run / (label + ".xlsx"), run / "delivery"
        directory.mkdir()
        for name in (source, directory / source.name, directory / "QA摘要.xlsx"):
            wb = Workbook()
            if name.name == source.name:
                wb.active.append(["ID", "CN", "EN"])
                for row in data:
                    wb.active.append([row["id"], row["cn"], None if name == source else row["translations"]["EN"]])
            wb.save(name)
            wb.close()
        config = run / "run_config.json"
        _save(config, dict(arguments=dict(inputs=[str(source)]), source_snapshot=[_file_version(source)]))
        _save(path, dict(work_dir=str(run), inputs=dict(target_languages=["EN"]), status="complete",
                         artifacts=dict(final_cache=str(cache)), delivery_dir=str(directory),
                         created_at=at(start), phase_events=[dict(event="start", phase="review", at=at(start)),
                                                            dict(event="done", phase="review", at=at(end))]))
        bound = dict(bind, cache_jsonl=str(cache), checked_rows=len(data), checked_target_cells=len(data))
        _save(run / "readback_gate.json", dict(checked_target_cells=len(data), readback_verified=True,
                                                hard_blockers=0, cache_readback=bound))
        _save(run / "native_excel_acceptance.json", dict(
            state="verified", engine="Microsoft Excel", readback_verified=True,
            recorded_at=at(end - 1), cache_readback=bound,
            files=[dict(path=str(f), normal_open=True) for f in (directory / source.name, directory / "QA摘要.xlsx")],
            inputs=list(map(_file_version, (path, config, cache, directory / source.name,
                                            directory / "QA摘要.xlsx", source)))))
        journal = run / "relay_requests.jsonl"
        _log(journal, [dict(event="send", stage="review", keys=[label], slot_wait=0.1),
                       dict(event="result", stage="review", usage=dict(
                           total_tokens=120, prompt_tokens=90, completion_tokens=30,
                           prompt_tokens_details={"cached_tokens": 70},
                           completion_tokens_details={"reasoning_tokens": 10}))])
        _save(run / "relay_progress.json", {"task_stage_totals": _relay(journal)["stages"]})
    return receipt, book, run


def test_measure_publication_counts_compact_rechecks_once_but_charges_both_runs(order, capsys):
    path, _, _ = order
    assert main(["measure", "--publication", str(path)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["scope"]["readback_cells"] == 2 and result["repeat_readback_cells"] == 1
    assert result["relay"]["rate_limit_events"] == 0
    assert sorted(item["target_cells"] for item in result["review_by_native_run"]) == [1, 2]
    assert all(item["level"] == "unverified" for item in result["review_by_native_run"])
    assert result["scope"]["sent_requests"] == 2 and result["relay"]["reported_tokens"] == 240
    assert result["relay"]["tokens_per_1000"] == 120000
    assert result["relay"]["usage_by_stage"] == {
        "review": dict(total_receipts=2, split_receipts=2,
                       prompt_tokens=180, completion_tokens=60, total_tokens=240)}
    assert result["relay"]["slot_wait_seconds"] == 0.2
    assert result["wall_seconds_to_acceptance"] == 100
    assert result["native_intervals_union_seconds"] == 90 and result["outside_native_intervals_seconds"] == 10
    assert result["settlement"] is None
    receipt = dict(basis="provider_settlement", amount="1.20", currency="USD", receipt_id="one",
                   scope=result["scope"])
    assert measure_publication(path, settlement=receipt)["settlement"]["cost_per_1000"] == "600.000000"
    with pytest.raises(ValueError, match="scope"):
        measure_publication(path, settlement=dict(receipt, scope=result["scope"]["runs"][0]))


@pytest.mark.parametrize("usage,total", [
    ({"total_tokens": 120}, 240),
    ({"total_tokens": 120, "prompt_tokens": 95}, 240),
    ({"total_tokens": 120, "prompt_tokens": 95, "completion_tokens": 30}, None),
    (None, None),
])
def test_order_does_not_infer_missing_usage_or_treat_it_as_zero(order, usage, total):
    path, _, run = order
    journal = run / "relay_requests.jsonl"
    _log(journal, [dict(event="send", stage="review", keys=["focus"], slot_wait=0),
                   dict(event="result", stage="review", usage=usage)])
    _save(run / "relay_progress.json", {"task_stage_totals": _relay(journal)["stages"]})
    result = measure_publication(path)
    relay = result["relay"]
    stage = relay["usage_by_stage"]["review"]
    assert stage["total_tokens"] == total and stage["split_receipts"] == 1
    assert stage["prompt_tokens"] is None and stage["completion_tokens"] is None
    assert relay["usage_complete"] is (total is not None)
    assert relay["tokens_per_1000"] == (120000 if total is not None else None)
    assert result["settlement"] is None


def test_history_is_opt_in_same_project_and_keeps_native_completion_separate(order, capsys):
    history, _, previous = order
    current = history.parent.parent / "next" / "_work" / "large_text_multilingual"
    current.mkdir(parents=True)
    path = current / MANIFEST_NAME
    at = datetime.now(timezone.utc)
    # Use a prior fixture with a short acceptance tail; simulate the following order.
    data = dict(work_dir=str(current), created_at=at.isoformat(),
                inputs=dict(target_languages=["EN"]), preflight=dict(estimated_target_cells=2),
                critical_path=["write_outputs"], status="prepared", phase_status=dict(write_outputs="running"))
    _save(path, data)
    status = ["status", "--manifest", str(path)]
    ref = ["--acceptance-history", str(history)]
    assert main(status + ref) == 0
    first = json.loads(capsys.readouterr().out)["delivery"]
    assert first["order_readback"]["state"] == "processing"
    assert not path.with_suffix(".reporting.json").exists()
    assert main(["record-report", "--manifest", str(path), "--next-report-at",
                 (at + timedelta(hours=2)).isoformat(), "--reason", "sent",
                 "--promised-by", (at + timedelta(seconds=370)).isoformat(), *ref]) == 0
    recorded = json.loads(capsys.readouterr().out)["delivery"]
    assert recorded["report_now"] and "forecast_exceeds_promise" in recorded["report_alerts"]
    assert json.loads(path.read_text(encoding="utf8")) == data
    complete = dict(data, status="complete", phase_status=dict(write_outputs="done"),
                    phase_events=[dict(event="done", at=at.isoformat())])
    _save(path, complete)
    assert main(status) == 0
    waiting = json.loads(capsys.readouterr().out)["delivery"]
    assert waiting["complete"] and waiting["completion_scope"] == "native_pipeline_only"
    assert waiting["report_required"] and waiting["order_readback"]["state"] == "awaiting_readback"
    assert not waiting["order_readback"]["readback_at"]
    with pytest.raises(ValueError, match="own publication"):
        main(["status", "--manifest", str(previous / MANIFEST_NAME), *ref])
    unrelated = history.parents[2] / "another_project" / "_work" / "unrelated" / MANIFEST_NAME
    unrelated.parent.mkdir(parents=True)
    _save(unrelated, data)
    with pytest.raises(ValueError, match="same project"):
        main(["status", "--manifest", str(unrelated), *ref])
    for change in (dict(inputs=dict(target_languages=["FR"])), dict(preflight=dict(estimated_target_cells=100)),
                   dict(created_at="2020-01-01T00:00:00+00:00")):
        _save(path, {**data, **change})
        with pytest.raises(ValueError, match="acceptance history"):
            main(status + ref)
    _save(path, data)
    history.unlink()
    assert main(status) == 0
    last = json.loads(capsys.readouterr().out)["delivery"]
    assert last["order_readback"]["state"] == "evidence_unavailable"
    assert last["report_now"] and last["current_phase"] == "write_outputs"


def test_publication_rejects_missing_or_stale_evidence(order):
    path, _, run = order
    data = json.loads(path.read_text(encoding="utf8"))
    for wrong in [dict(status="blocked"), dict(state="awaiting_visual_acceptance"),
                  dict(status="accepted", hard_blockers_after_adjudication=1),
                  dict(normal=[]), dict(accepted_at="2000-01-01T00:00:00+00:00"),
                  dict(accepted_at=(datetime.now(timezone.utc) + timedelta(days=1)).isoformat()),
                  dict(normal=data["normal"][:1], gate=dict(data["gate"], files=data["gate"]["files"][:1])),
                  dict(bind=dict(data["bind"], checked_target_cells=3))]:
        _save(path, {**data, **wrong})
        with pytest.raises(ValueError):
            measure_publication(path)
    _save(path, data)
    journal = run / "relay_requests.jsonl"
    journal.write_text("", encoding="utf8")
    with pytest.raises(ValueError, match="inconsistent"):
        measure_publication(path)
    journal.unlink()
    with pytest.raises(ValueError, match="journals"):
        measure_publication(path)


def test_publication_checks_real_cells_even_if_recorded_size_matches(order):
    path, book, _ = order
    wb = load_workbook(book)
    wb.active["C2"] = "Take"
    wb.save(book)
    wb.close()
    data = json.loads(path.read_text(encoding="utf8"))
    data["gate"]["files"][0]["bytes"] = book.stat().st_size
    data["accepted_at"] = datetime.now(timezone.utc).isoformat()
    _save(path, data)
    with pytest.raises(ValueError, match="accepted cache"):
        measure_publication(path)


def test_published_variant_must_match_a_reviewed_value_for_the_same_source(order):
    path, _, run = order
    cache = run / "final_cache.jsonl"
    row = json.loads(cache.read_text(encoding="utf8"))
    _log(cache, [dict(row, translations={"EN": "Open now"})])
    with pytest.raises(ValueError, match="stale native Excel"):
        measure_publication(path)
    native = run / "native_excel_acceptance.json"
    receipt = json.loads(native.read_text(encoding="utf8"))
    receipt["inputs"][2] = _file_version(cache)
    _save(native, receipt)
    with pytest.raises(ValueError, match="published value not found"):
        measure_publication(path)
    proof = run / "deep_proofread"
    proof.mkdir()
    reviewed = proof / "final_cache.jsonl"
    _save(proof / "proofread_apply_summary.json", dict(final_cache=str(reviewed)))
    _log(reviewed, [dict(row, cn="关闭")])
    data = json.loads(path.read_text(encoding="utf8"))
    _save(path, dict(data, accepted_at=datetime.now(timezone.utc).isoformat()))
    with pytest.raises(ValueError, match="proofread source"):
        measure_publication(path)
    _log(reviewed, [row])
    _save(path, dict(data, accepted_at=datetime.now(timezone.utc).isoformat()))
    assert measure_publication(path)["applied_variant_cells"] == 1
