"""Real order and pipeline contracts on synthetic data; no paid client or external delivery."""
from datetime import timedelta
import json

from openpyxl import load_workbook
import pytest

from scripts.run_workflow_order import main
from test_workflow_order import (
    ACTOR, NOW, RecordingClient, no_external_dependencies, open_job,  # noqa: F401
    run_job, verify_fixture,
)
from utils import workflow_order as orders
from utils.order_observation import observe
from utils.relay_runtime import atomic_json


def at(minutes):
    return NOW + timedelta(minutes=minutes)


@pytest.fixture
def project(tmp_path):
    (tmp_path / "_work").mkdir()
    return tmp_path


class NewSource(RecordingClient):
    def translate_batch(self, rows, target_langs):
        return [{"request_key": row["request_key"],
                 "translations": {"EN": {"欢迎！": "Welcome!", "打开": "Open"}[row["cn"]]}}
                for row in rows]


def accepted(root, endpoint="local", *, final_edit=False, key="case-1", source=None):
    task = root / "_work" / key
    order = orders.open_order(root, key, "v7", ACTOR, task_dirs=[task], cells=2, endpoint=endpoint)
    if source:
        from test_large_text_style_hint import source_workbook
        source_workbook(root / f"{key}.xlsx")
        workbook = load_workbook(root / f"{key}.xlsx")
        try:
            workbook.active["B2"], workbook.active["B3"] = source
            workbook.save(root / f"{key}.xlsx")
        finally:
            workbook.close()
    result = run_job(root, order, task, NewSource() if source else RecordingClient(), book=f"{key}.xlsx")
    verify_fixture(result)
    book = result.delivery_dir / f"{key}.xlsx"
    if final_edit:
        revised = root / "other.xlsx"
        workbook = load_workbook(book)
        try:
            workbook.active["C2"] = "Changed at assembly"
            workbook.save(revised)
        finally:
            workbook.close()
        book = revised
    release = {"key": key, "source_revision": "v7", "hard_blockers": 0, "pending": [],
               "files": [orders._file_version(book)], "qa": str(result.delivery_dir / "QA摘要.xlsx"),
               "status": "accepted_local", "project_gates_verified": True, "readback_verified": True,
               "target_cells": 2, "reviewed": 2, "independent": 2}
    pub = task / "publication.json"
    atomic_json(pub, release)
    orders.update(order, "local", ACTOR, 3, receipt=pub, now=orders._now() + timedelta(minutes=1))
    return order, result.manifest, book


def confirmation(order, **extra):
    state = orders.load_order(order)
    return {k: state[k] for k in ("project", "key", "source_revision", "revision")} | {
        "reference": "test-only receipt", **extra}


def test_handoff_clock_and_original_promise_are_not_reset(project):
    order = open_job(project, promised_by=at(40).isoformat())
    orders.update(order, "offer", ACTOR, 1, now=at(3), to="two", note="check")
    orders.update(order, "accept", "two", 2, now=at(15))
    orders.update(order, "hold", "two", 3, now=at(18), reason="scope")
    orders.update(order, "report", "two", 4, now=at(22), reason="source pending",
                  promised_by=at(90).isoformat())
    orders.update(order, "release", "two", 5, now=at(31), reason="fixed")
    report = observe([order, order], now=at(45))
    assert report["current"]["orders"] == 1
    row, = report["orders"]
    assert row["original_due_at"] == at(40).isoformat()
    assert row["original_late"] and row["first_risk_report"] == at(22).isoformat()
    assert row["elapsed_seconds"] == sum(row["seconds"].values()) == 45 * 60
    assert row["seconds"] == {"queue": 20 * 60, "handoff": 12 * 60, "hold": 13 * 60}
    assert report["current"]["early_warning"]["rate"] is None
    assert report["current"]["unprompted"]["rate"] is None
    with pytest.raises(ValueError, match="cohorts"):
        observe([order], baseline=[order], now=at(45))


def test_action_queue_priority_and_damaged_neighbor(project, capsys, monkeypatch):
    a = open_job(project)
    b = orders.open_order(project, "case-2", "v1", "observed")
    orders.update(b, "offer", "observed", 1, to="new", note="check")
    invalid = a.parent.parent / "job-damaged" / "order.json"
    invalid.parent.mkdir()
    invalid.write_bytes(b"{")
    monkeypatch.setattr(orders, "_now", lambda: at(12))
    assert main(["observe", "--project", str(project)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["invalid_records"] == 1 and result["current"]["orders"] == 2
    assert result["current"]["unprompted"]["rate"] is None
    assert result["action_queue"][0]["key"] == "case-2"
    assert result["action_queue"][0]["action"] == "confirm_handoff"
    assert not result["external_action_authorized"]
    assert orders.load_order(b)["revision"] == 2


@pytest.mark.parametrize("endpoint", ["forward", "review_first", "local", "writeback"])
def test_no_delivery_guess_and_no_false_zero(project, endpoint):
    order, manifest, book = accepted(project, endpoint)
    original = order.read_bytes()
    result = observe([order, order], now=at(8))
    assert result["current"]["accepted_cells"] == 2
    assert result["current"]["completed"] == int(endpoint == "local")
    assert result["current"]["delivered"] == 0
    assert result["current"]["unprompted"]["rate"] is None
    row, = result["orders"]
    assert row["stages"]["draft_to_first"] == {"same": 2}
    assert row["stages"]["audit_to_local"] == {"same": 2}
    assert sum(g["cells"] for g in row["editing"]) == 2
    assert all(g["raw_chars"]["local"] == g["raw_chars"]["draft"] for g in row["editing"])
    assert not any(g["reverted_to_draft"] for g in row["editing"])
    assert row["planned_sample_cells"] == 2 and row["held_out_cells"] is None
    assert row["settlement"] is None
    assert row["elapsed_seconds"] == (60 if endpoint == "local" else 480)
    if endpoint == "review_first":
        assert row["seconds"]["review_wait"] == 420
    assert original == order.read_bytes()
    if endpoint in {"forward", "writeback"}:
        receipt = manifest.parent / "external.json"
        atomic_json(receipt, {"key": "case-1", "source_revision": "v7", "endpoint": endpoint, "target_verified": True,
                              "receipt_id": "test", "authorization_ref": "test", "readback_verified": True,
                              "files": [orders._file_version(book)]})
        orders.update(order, "delivered", ACTOR, 4, now=at(10), receipt=receipt)
        evidence = [confirmation(order, eligible=True, reminders=0)]
        done = observe([order], now=at(30), evidence=evidence)
        assert done["current"]["unprompted"]["rate"] == 1
        assert done["current"]["delivered"] == 1
        assert done["orders"][0]["seconds"]["delivery_wait"] == 540
    book.write_bytes(b"stale")
    stale = observe([order], now=at(40))
    assert stale["current"]["completed"] == stale["current"]["accepted_cells"] == 0
    assert stale["orders"][0]["phase"] == "stale_evidence"


def test_candidate_is_compared_with_real_local_cells_and_no_identical_holdout(project):
    old = project / "old"
    (old / "_work").mkdir(parents=True)
    baseline, _, _ = accepted(old)
    order, manifest, book = accepted(project, final_edit=True)
    result = observe([order], baseline=[baseline], now=at(25))
    row, = result["orders"]
    assert row["stages"]["audit_to_local"] == {"same": 1, "longer": 1}
    assert row["final_evidence_cells"] == 1
    assert "editing" not in row
    assert not row["completed"] and result["comparisons"] == []
    assert "Changed at assembly" not in json.dumps(result)
    with pytest.raises(ValueError, match="evidence"):
        observe([order], evidence=[confirmation(order, revision=1)], now=at(25))
    state = orders.load_order(order)
    state["runs"][str(manifest)].pop("observation_plan")
    atomic_json(order, state)
    assert observe([order], now=at(25))["orders"][0]["planned_sample_cells"] == 0


def test_real_rescan_is_single_pass_and_preserves_corruption_block(project, monkeypatch):
    from utils import large_text_multilingual_runner as runner
    order, manifest, _ = accepted(project)
    real = runner._verify_review_targets
    calls = []

    def counted(*args, **kwargs):
        calls.append(True)
        return real(*args, **kwargs)

    monkeypatch.setattr(runner, "_verify_review_targets", counted)
    row, = observe([order], now=at(2))["orders"]
    assert row["final_evidence_cells"] == 2 and len(calls) == 1
    journal = manifest.parent / "deep_proofread" / "audit_decisions.jsonl"
    journal.write_text("", encoding="utf-8")
    assert not runner.standard_review_status(manifest, rescan=True)["verified"]
    assert not observe([order], now=at(2))["current"]["completed"]


def test_same_cohort_different_sources_matching_window_and_no_invented_zero(project, monkeypatch):
    baseline, _, _ = accepted(project)
    monkeypatch.setattr(orders, "_now", lambda: at(10))
    order, _, _ = accepted(project, key="second", source=("欢迎！", "打开"))
    report = observe([order], baseline=[baseline], now=at(20))
    assert report["orders"][0]["held_out_cells"] == 1
    assert sum(r["current"]["cells"] for r in report["comparisons"]) == 1
    match, = report["speed"]
    assert match["baseline"]["orders"] == 1
    assert match["current"]["median_elapsed_seconds"] == 60
    assert match["current"]["settlement"] is None
    assert observe([baseline], baseline=[order], now=at(20))["speed"] == []
    assert report["followup"] == []
    past = {"days": 1, "checked_until": at(1500).isoformat(), "complete": True}
    issue = {"book": "case-1.xlsx", "sheet": "UI", "id": "1", "lang": "EN", "kind": "ui",
             "reported_at": at(30).isoformat()}
    facts = [confirmation(baseline, followup={**past, "issues": [issue]}),
             confirmation(order, followup={**past, "issues": []})]
    with pytest.raises(ValueError, match="window"):
        observe([order], baseline=[baseline], now=at(100), evidence=facts)
    report = observe([order], baseline=[baseline], now=at(1600), evidence=facts)
    assert sum(v["current"]["cells"] for v in report["followup"]) == 2
    assert any(v["change_fraction"]["ui"] == -1 for v in report["followup"])
    assert all(v["change_fraction"]["language"] is None for v in report["followup"])
    facts[1]["followup"] = {"days": 2, "checked_until": at(2950).isoformat(), "complete": True, "issues": []}
    mismatch = observe([order], baseline=[baseline], now=at(3000), evidence=facts)
    assert all(v["change_fraction"]["ui"] is None for v in mismatch["followup"])
    issue["reported_at"] = at(1470).isoformat()
    with pytest.raises(ValueError, match="issue"):
        observe([order], baseline=[baseline], now=at(3000), evidence=facts)
    issue["reported_at"] = at(30).isoformat()
    facts[0]["followup"]["issues"].append(issue)
    with pytest.raises(ValueError, match="issue"):
        observe([order], baseline=[baseline], now=at(3000), evidence=facts)


def test_early_warning_does_not_use_due_date_after_renegotiation(project):
    order = open_job(project, promised_by=at(40).isoformat())
    orders.update(order, "report", ACTOR, 1, now=at(22), reason="source pending",
                  promised_by=at(90).isoformat())
    for notified, expected in [(39, 1), (40, 0), (42, 0)]:
        facts = confirmation(order, foreseeable_at=at(21).isoformat(), warning_at=at(notified).isoformat())
        result = observe([order], now=at(45), evidence=[facts])
        assert result["current"]["early_warning"]["rate"] == expected
    assert observe([order], now=at(45))["current"]["early_warning"]["known"] == 0


def test_remapped_source_requires_exact_native_key_and_physical_target(tmp_path):
    from openpyxl import Workbook
    from utils.order_outcomes import Outcome, _read_local

    book = tmp_path / "restored.xlsx"
    w = Workbook()
    w.active.title = "Prefabs"
    w.active.append(["中文key", "EN", "PT-BR"])
    w.active.append(["欢迎", "Welcome", "Olá"])
    w.active.append(["入口", "Entrance", "Entrada"])
    w.save(book)
    w.close()
    addr = {"book": book.name, "sheet": "Prefabs", "row": 2}
    position = (book.name, "temporary", "1", "欢迎", "PT")

    def result(key):
        return Outcome((), frozenset(), "Olá", "Olá", "Olá", True, native_key=key)

    cell = result("a")
    _read_local([book], {position: cell}, {"a": addr})
    assert cell.bound and cell.group[-1] == "pt-br"
    for invalid in ({"b": addr}, {"a": {**addr, "row": 3}}, {"a": {**addr, "row": 1}}):
        with pytest.raises(ValueError):
            _read_local([book], {position: result("a")}, invalid)
    duplicate = (book.name, "temporary", "2", "欢迎", "PT")
    with pytest.raises(ValueError, match="duplicate"):
        _read_local([book], {position: result("a"), duplicate: result("b")}, {"a": addr, "b": addr})


def test_renamed_books_bind_only_on_unique_full_source_identity(tmp_path):
    from openpyxl import Workbook
    from utils.order_outcomes import Outcome, _read_local

    def book(name, rid, cn, reference):
        w = Workbook()
        w.active.title = "Main"
        w.active.append(["ID", "CN", "EN", "FR"])
        w.active.append([rid, cn, reference, "Court"])
        w.save(tmp_path / name)
        w.close()
        return tmp_path / name

    def cases():
        return {(name, "Main", rid, cn, "FR"):
                Outcome((), frozenset(), "Court", "Court", "Court", False, reference_en=ref)
                for name, rid, cn, ref in [("left.xlsx", "a", "短", "Short"), ("right.xlsx", "b", "短", "Brief")]}

    a = book("B.xlsx", "a", "短", "Short")
    b = book("A.xlsx", "b", "短", "Brief")
    records = cases()
    _read_local([b, a], records)
    assert all(c.bound for c in records.values())
    for data in [("b", "长", "Brief"), ("b", "短", "Short"), ("a", "短", "Short")]:
        with pytest.raises(ValueError):
            _read_local([a, book("C.xlsx", *data)], cases())
    ambiguous = cases()
    ambiguous["right.xlsx", "Main", "a", "短", "FR"] = ambiguous.pop(("right.xlsx", "Main", "b", "短", "FR"))
    with pytest.raises(ValueError):
        _read_local([a, book("C.xlsx", "a", "短", "Short")], ambiguous)


def test_double_id_requires_native_pair_for_every_serial(tmp_path):
    from openpyxl import Workbook
    from utils.order_outcomes import Outcome, _read_local

    def run(serial, cn, rid):
        book = tmp_path / "done.xlsx"
        w = Workbook()
        w.active.title = "Main"
        w.active.append(["ID", "CN", "EN", "ID"])
        w.active.append([1, "法术", "Spell", "spell_10"])
        w.active.append([serial, cn, "Jump", rid])
        w.save(book)
        w.close()
        records = {(book.name, "Main", k, source, "EN"):
                   Outcome((), frozenset(), text, text, text, False)
                   for k, source, text in [("spell_10", "法术", "Spell"), ("jump", "跳", "Jump")]}
        _read_local([book], records)
        return [c.bound for c in records.values()]

    assert run(2, "跳", "jump") == [True, True]
    for bad in [(4, "跳", "jump"), (2, "跳", "spell_10"), (2, "跳", "Lompat"), (2, "跑", "jump")]:
        with pytest.raises(ValueError):
            run(*bad)


def test_no_retroactive_selection_and_unchanged_checkpoint(project):
    expected = orders.observation_plan(120)
    assert expected["indices"] == [7, 22, 37, 52, 67, 82, 97, 112]
    assert orders.observation_plan(1)["indices"] == [0]
    order, manifest, _ = accepted(project)
    state = orders.load_order(order)
    run = state["runs"][str(manifest)]
    run["observation_plan"]["indices"] = [1]
    atomic_json(order, state)
    view = observe([order], now=at(5))
    assert view["orders"][0]["phase"] == "inspect_release"
    assert view["current"]["completed"] == 0


def test_samples_never_infer_editorial_success_from_shortening(project):
    from utils.order_outcomes import Outcome, attach_verdicts, scored_sample

    order, _, _ = accepted(project)
    base = {"book": "case-1.xlsx", "sheet": "UI", "id": "1", "lang": "EN", "cn": "欢迎",
            "draft": "Welcome.", "local": "Welcome.", "judgment": "good_unchanged",
            "mechanism": "na", "naturalness": "same", "reason": "Synthetic greeting reads naturally"}
    proof = confirmation(order, sample_verdicts=[base])
    row, = observe([order], evidence=[proof], now=at(4))["orders"]
    assert row["sample"]["ungraded"] == 1
    assert row["sample"]["judgment"] == {"good_unchanged": 1}
    assert base["reason"] not in json.dumps(row)
    for updates in ({"draft": "Old"}, {"local": "New"}, {"judgment": "shortened_intact"},
                    {"naturalness": "better"}, {"judgment": "fixed"}, {"reason": ""}):
        with pytest.raises(ValueError, match="verdict"):
            observe([order], evidence=[confirmation(order, sample_verdicts=[base | updates])], now=at(4))

    base.update(id="2", cn="赢了才能拿卡")
    key = tuple(base[k] for k in ("book", "sheet", "id", "cn", "lang"))
    cell = Outcome((), frozenset(), "Win to get a card", "Get a card", "Get a card", True, "Get a card")
    challenge = {**base, "draft": cell.draft, "local": cell.local, "mechanism": "lost",
                 "judgment": "shortened_intact", "reason": "Winning requirement missing"}
    assert scored_sample([cell])["ungraded"] == 1
    with pytest.raises(ValueError, match="contradictory"):
        attach_verdicts({key: cell}, [challenge])
    challenge["judgment"] = "shortened_lost"
    attach_verdicts({key: cell}, [challenge])
    assert scored_sample([cell])["mechanism"] == {"lost": 1}
    with pytest.raises(ValueError, match="duplicate"):
        attach_verdicts({key: cell}, [challenge])


def test_width_diagnostics_skip_unbound_unknown_and_prose():
    from utils.order_outcomes import Outcome
    from utils.editorial_width import _static_label, width_report

    assert _static_label("Bonus +20%")
    for marker in ("%1$d", "%s", "%.2f", "{0}", "##12", "&#10;", "&amp;", "\n", "<@1>"):
        assert not _static_label("Level " + marker)

    def case(a, b, *, compact=True, release=None):
        return Outcome(("Project", "FR"), frozenset(), a, a, b, False, local=release or b, compact=compact)

    result = width_report(dict(narrow=case("iiii", "WW"), unchanged=case("WW", "WW"),
                               variable=case("??", "WW"), unverified=case("iiii", "WW", release="W"),
                               long=case("iiii", "WW", compact=False)),
                          ("test", {"iiii": 4, "WW": 10}.get))
    assert result["totals"] == {"measured": 2, "skipped": 1, "wider": 1, "shorter_but_wider": 1, "equal": 1,
                                "draft_px": 14, "local_px": 20}
    assert result["device_fit"] is None and "iiii" not in json.dumps(result)
