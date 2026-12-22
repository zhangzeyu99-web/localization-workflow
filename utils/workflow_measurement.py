"""Read-only, task-scoped measurements. Provider usage is not a paid invoice."""
from __future__ import annotations

from collections import Counter
from datetime import datetime
from decimal import Decimal, InvalidOperation
import json
import math
from pathlib import Path
import re

from utils.large_text_multilingual_gate import SUPPORT_WORKBOOK_NAMES, read_jsonl
from utils.order_assembly import assemble_rows, cell_matrix as _matrix, native_cache
from utils.relay_runtime import RelayRuntime
from utils.editorial_focus import review_coverage
from utils.relay_usage import _journal_event


def _read(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() else {}
    if not isinstance(data, dict):
        raise ValueError(f"expected a JSON object: {path.name}")
    return data


def _relay(path: Path) -> dict:
    # Replay only accounting events. Do not run preflight, resume, or load blind text.
    runtime = RelayRuntime()
    seen = set()
    pending = Counter()
    missing_wait_stages = set()
    totals, splits, sends = Counter(), Counter(), Counter()
    valid_tokens = 0
    send_count = reworked = missing_wait = malformed = 0
    if path.exists():
        with path.open(encoding="utf-8-sig") as stream:
            for line in stream:
                try:
                    event = _journal_event(line)
                except (ValueError, OverflowError):
                    malformed += 1
                    continue
                kind, stage = event["event"], event.get("stage")
                if kind in ("error", "result"):
                    if not pending[stage]:
                        malformed += 1
                        continue
                    pending[stage] -= 1
                    # Check each receipt: opposite discrepancies can cancel in a stage sum.
                    usage = event.get("usage") or {}
                    total = usage.get("total_tokens")
                    known = [usage[k] for k in ("prompt_tokens", "completion_tokens") if usage.get(k) is not None]
                    if total is not None and (sum(known) == total if len(known) == 2 else sum(known) <= total):
                        totals[stage] += 1
                        valid_tokens += total
                        splits[stage] += int(len(known) == 2)
                if kind == "send":
                    keys = set(event["keys"])
                    sends[stage] += 1
                    send_count += 1
                    pending[stage] += 1
                    reworked += bool(seen.intersection(keys))
                    seen.update(keys)
                    if "slot_wait" not in event:
                        missing_wait += 1
                        missing_wait_stages.add(stage)
                runtime.replay_event(event)
    stages = runtime.stage_totals
    # A missing whole send/result pair cannot be detected by pairing alone.
    snapshot = _read(path.with_name("relay_progress.json")).get("task_stage_totals")
    matches = snapshot == stages if snapshot is not None else None
    outstanding = sum(pending.values())
    complete = path.is_file() and not malformed and not outstanding and matches is not False
    for stage in missing_wait_stages:
        stages[stage]["slot_wait_seconds"] = None
    return {"stages": stages, "stage_requests": dict(sends), "sent_requests": send_count if path.exists() else None,
            "rate_limit_events": runtime.rate_limits if path.exists() else None,
            "total_receipts": dict(totals), "split_receipts": dict(splits),
            "journal_complete": complete, "unresolved_requests": outstanding,
            "matches_recorded_totals": matches,
            "requests_repeating_any_key": reworked if path.exists() else None,
            "repeat_request_fraction": round(reworked / send_count, 6) if send_count else None,
            "malformed_journal_lines": malformed, "requests_without_wait_sample": missing_wait,
            "reported_tokens": valid_tokens if totals else None,
            "usage_complete": bool(send_count and complete and sum(totals.values()) == send_count
                                   and sum(s["requests"] for s in stages.values()) == send_count
                                   and all(s["usage_unknown_or_pending"] == 0 for s in stages.values()))}


def _settled_cost(receipt: dict, binding: dict, cells: int) -> dict:
    if (not cells or receipt.get("basis") != "provider_settlement" or receipt.get("scope") != binding
            or not isinstance(receipt.get("receipt_id"), str) or not receipt["receipt_id"].strip()
            or not re.fullmatch("[A-Z]{3}", str(receipt.get("currency", "")))):
        raise ValueError("settlement requires an exact verified run scope, currency and provider receipt")
    try:
        amount = Decimal(str(receipt["amount"]))
    except (KeyError, InvalidOperation) as exc:
        raise ValueError("invalid settlement amount") from exc
    if not amount.is_finite() or amount < 0 or amount.adjusted() > 15:
        raise ValueError("invalid settlement amount")
    return {"basis": "supplied_provider_settlement", "currency": receipt["currency"],
            "amount": str(amount), "cost_per_1000": str(round(amount * 1000 / cells, 6))}


def measure_run(manifest: dict, *, settlement: dict | None = None) -> dict:
    root = Path(manifest["work_dir"])
    events = manifest.get("phase_events", [])
    gate = _read(root / "readback_gate.json")
    mode = manifest.get("inputs", {}).get("proofread_mode", "")
    summary_path = manifest.get("artifacts", {}).get("proofread_summary")
    summary = {} if mode == "basic" else _read(
        Path(summary_path) if summary_path else root / "deep_proofread" / "proofread_apply_summary.json")
    accepted = (manifest.get("status") == "complete" and gate.get("readback_verified") is True
                and gate.get("hard_blockers") == 0)
    exact = gate.get("cache_readback")
    count_basis = "workbook_readback"
    if exact is not None:
        languages = manifest["inputs"]["target_languages"]
        counted = exact.get("checked_target_cells")
        count_basis = "exact_cells"
        if counted is None and type(exact.get("checked_rows")) is int:
            counted = exact["checked_rows"] * len(languages)
            count_basis = "legacy_rows_times_languages"
        accepted = (accepted and exact.get("hard_blockers") == 0
                    and exact.get("cache_matches_delivery") is True
                    and exact.get("target_languages") == languages
                    and gate.get("target_languages", languages) == languages
                    and type(counted) is int
                    and counted == gate.get("checked_target_cells"))
    cells = gate.get("checked_target_cells", 0) if accepted else 0
    if type(cells) is not int or cells <= 0:
        cells = 0
    proof = summary
    if mode in {"full", "sampled"} and (not exact or not exact.get("cache_jsonl") or not summary.get("final_cache")
            or Path(summary["final_cache"]).resolve() != Path(exact["cache_jsonl"]).resolve()):
        proof = {}
    timings = Counter()
    for event in events:
        if event.get("event") in ("done", "failed") and event.get("seconds") is not None:
            timings[event["phase"]] += event["seconds"]
    # Parallel stages overlap. Never add their durations to estimate wall time.
    start = next((e["at"] for e in events if e.get("event") == "start" and e.get("at")), None)
    end = next((e["at"] for e in reversed(events) if e.get("event") == "done" and e.get("at")), None)
    wall = None
    if cells and start and end:
        elapsed = (datetime.fromisoformat(end).astimezone() - datetime.fromisoformat(start).astimezone()).total_seconds()
        if elapsed >= 0:
            wall = elapsed
    relay = _relay(root / "relay_requests.jsonl")
    scope = {"work_dir": str(root.resolve()), "created_at": manifest["created_at"],
             "target_languages": manifest["inputs"]["target_languages"], "readback_cells": cells,
             "sent_requests": relay["sent_requests"], "last_phase_at": end}
    cost = None
    if settlement is not None:
        if not relay["sent_requests"] or not relay["journal_complete"] or count_basis != "exact_cells":
            raise ValueError("settlement requires a complete request journal and exact cache readback")
        cost = _settled_cost(settlement, scope, cells)
    return {
        "scope": scope, "basis": "native_run_only_not_publication",
        "cache_bound": bool(cells and exact is not None), "cell_count_basis": count_basis if cells else None,
        "native_wall_seconds_including_interruptions": wall,
        "seconds_per_1000": round(wall * 1000 / cells, 3) if wall is not None else None,
        "recorded_phase_seconds_nonadditive": {k: round(v, 3) for k, v in timings.items()},
        "phase_failures": sum(e.get("event") == "failed" for e in events),
        "relay": relay, "settlement": cost,
        "review_coverage": review_coverage(mode, cells, proof, requested_policy=manifest["inputs"].get("audit_policy")),
        "review": {key: summary.get(key) for key in (
            "reviewed_cells", "audited_cells", "changed_cells", "reverted_changes",
            "audit_auto_accepted_low_risk_cells", "copy_decisions_by_role")},
    }


def _published_matrix(root: Path, publication: dict, accepted: datetime) -> tuple[list, list]:
    from utils.xlsx_translation_writeback import verify_translation_cache

    gate, bind = publication["gate"], publication["bind"]
    directory = Path(gate["delivery_dir"]).resolve(strict=True)
    cache = Path(bind["cache_jsonl"]).resolve(strict=True)
    langs = bind["target_languages"]
    if (not isinstance(langs, list) or not langs or len(set(langs)) != len(langs) or gate["target_languages"] != langs
            or not cache.is_relative_to(root) or Path(gate["scope_cache"]).resolve() != cache
            or (bind.get("checked_protected_cells") or 0) <= 0 or bind.get("cache_matches_delivery") is not True
            or gate.get("readback_verified") is not True or gate.get("hard_blockers") != 0
            or bind.get("hard_blockers") != 0):
        raise ValueError("publication requires matching protected source and target readback")
    files = {item["name"]: item["bytes"] for item in gate["files"]}
    qa = {name for name in files if name.lower() in SUPPORT_WORKBOOK_NAMES}
    opened = {Path(item["path"]).resolve(strict=True) for item in publication["normal"]
              if item.get("normal_open") is True and item.get("cells", 0) > 0}
    if (not qa or len(files) != len(gate["files"]) or len(opened) != len(publication["normal"])
            or opened != {directory / name for name in files}
            or any(p.parent != directory or p.stat().st_size != files[p.name] for p in opened)
            or any(p.stat().st_mtime >= accepted.timestamp() + 1 for p in (*opened, cache))):
        raise ValueError("publication Excel receipt missing or stale")
    current = verify_translation_cache(directory, cache, langs)
    if (not current["cache_matches_delivery"] or current["checked_rows"] != bind["checked_rows"]
            or current["checked_target_cells"] != bind["checked_target_cells"]
            or current["checked_target_cells"] != gate["checked_target_cells"]):
        raise ValueError("published workbook no longer matches its accepted cache")
    rows = read_jsonl(cache)
    if not rows or {row["source_file"] for row in rows} != files.keys() - qa:
        raise ValueError("published workbook missing from Excel readback")
    return rows, langs


def _checked_assembly(root, publication, accepted, books, languages, native, final):
    """Recognize protected EN and documented edits, never infer approval from a final cache."""
    from utils.xlsx_translation_writeback import verify_translation_cache

    missing = ValueError("published value not found in native or applied review evidence")
    if (len(books) != 1 or publication.get("status") != "accepted"
            or publication.get("hard_blockers_after_adjudication") != 0):
        raise missing
    name, = books
    source = root / "source_binding" / name
    matrix = root / "matrix.json"
    if any(not p.is_file() or p.resolve() != p or p.stat().st_mtime >= accepted.timestamp() + 1
           for p in (source, matrix)):
        raise missing
    edits = _read(matrix)
    if edits.get("output") != name or not edits.get("expected"):
        raise missing
    rows, counts = assemble_rows(source, languages, native, edits)
    protected = counts["protected_by_language"]
    if (protected.keys() - {"EN"} or protected.get("EN", 0) != publication.get("preserved_existing_en")
            or counts["new_cells"] != publication.get("new_cells") or _matrix(rows, languages, books) != final):
        raise missing
    result = verify_translation_cache(Path(publication["gate"]["delivery_dir"]),
                                      Path(publication["bind"]["cache_jsonl"]), languages, inputs=[source])
    if not result["cache_matches_delivery"] or result["hard_blockers"]:
        raise missing
    return counts


def _order_run(path: Path, accepted: datetime, books: set[str], final: dict) -> tuple:
    root = path.parent
    manifest = _read(path)
    if Path(manifest["work_dir"]).resolve() != root:
        raise ValueError(f"missing or stale native Excel receipt: {path}")
    result = measure_run(manifest)
    scope, relay = result["scope"], result["relay"]
    rows, languages = native_cache(path, require_receipt=True)
    receipt = _read(root / "native_excel_acceptance.json")
    if (result["cell_count_basis"] != "exact_cells" or not relay["journal_complete"]
            or relay["matches_recorded_totals"] is not True
            or languages != scope["target_languages"]
            or result["native_wall_seconds_including_interruptions"] is None):
        raise ValueError(f"missing or inconsistent native evidence: {path}")
    start = datetime.fromisoformat(next(e["at"] for e in manifest["phase_events"] if e["event"] == "start")).astimezone()
    end = datetime.fromisoformat(scope["last_phase_at"]).astimezone()
    if not start <= end <= datetime.fromisoformat(receipt["recorded_at"]).astimezone() <= accepted:
        raise ValueError("publication predates native completion")
    cache = Path(receipt["cache_readback"]["cache_jsonl"]).resolve(strict=True)
    native = _matrix(rows, languages, books)
    if len(native) != scope["readback_cells"] or not native.keys() <= final.keys():
        raise ValueError("native source does not match the published order")
    hits = {key for key, value in native.items() if final[key] == value}
    # A project may explicitly select a reviewed variant over its native export.
    variants = set()
    proof = root / "deep_proofread"
    applied = (None if manifest["inputs"].get("proofread_mode") == "basic"
               else _read(proof / "proofread_apply_summary.json").get("final_cache"))
    if applied and Path(applied).resolve() != cache and len(hits) < len(native):
        candidate = Path(applied).resolve(strict=True)
        if not candidate.is_relative_to(proof) or candidate.stat().st_mtime >= accepted.timestamp() + 1:
            raise ValueError("stale or unrelated proofread evidence")
        reviewed = _matrix(read_jsonl(candidate), scope["target_languages"], books)
        if reviewed.keys() != native.keys():
            raise ValueError("proofread source does not match the native run")
        variants = {key for key, value in reviewed.items() if final[key] == value}
    return result, (start, end), hits, variants, native


def _native_paths(root: Path) -> list[Path]:
    from utils.large_text_multilingual_runner import MANIFEST_NAME

    paths = sorted(root.rglob(f"_work/large_text_multilingual/{MANIFEST_NAME}"))
    if any(p.resolve() != p or not p.is_relative_to(root) for p in paths):
        raise ValueError("order requires original native paths")
    return paths


def measure_publication(path: Path, *, settlement: dict | None = None) -> dict:
    """Measure one assembled order; never turn native or partial runs into publication."""
    path = path.resolve(strict=True)
    root, publication = path.parent, _read(path)
    # Legacy receipts omit status. Explicit blockers take precedence over cell coverage.
    if (any(publication[k] not in ("accepted", "complete", "published", "verified")
            for k in ("state", "status") if k in publication)
            or publication.get("hard_blockers_after_adjudication", publication.get("hard_blockers", 0)) != 0):
        raise ValueError("publication has unresolved blockers or is not accepted")
    accepted = datetime.fromisoformat(publication["accepted_at"])
    if not accepted.tzinfo or accepted > datetime.now(accepted.tzinfo):
        raise ValueError("publication time requires a timezone and must not be in the future")
    rows, languages = _published_matrix(root, publication, accepted)
    books = {row["source_file"] for row in rows}
    final = _matrix(rows, languages, books)
    paths = _native_paths(root)
    if not paths or {p.parent for p in paths} != {p.parent for p in root.rglob("relay_requests.jsonl")}:
        raise ValueError("an order needs a complete set of native runs and request journals")
    scopes, intervals = [], []
    matched, variants = set(), set()
    native, assembly = {}, {}
    sends, repeats, reported = Counter(), 0, []
    reviews, rate_limits = [], 0
    totals, splits, usage = Counter(), Counter(), {}
    waits, failed = [], 0
    for manifest_path in paths:
        result, interval, hits, other, batch = _order_run(manifest_path, accepted, books, final)
        native.update(batch)
        matched.update(hits)
        variants.update(other)
        scopes.append(result["scope"])
        intervals.append(interval)
        relay = result["relay"]
        # Rechecks overlap, so their review counts must not be added to the order's cell count.
        reviews.append({"work_dir": result["scope"]["work_dir"], **result["review_coverage"]})
        rate_limits += relay["rate_limit_events"]
        sends.update({stage: data["requests"] for stage, data in relay["stages"].items()})
        totals.update(relay["total_receipts"])
        splits.update(relay["split_receipts"])
        for stage, data in relay["stages"].items():
            usage.setdefault(stage, Counter()).update(data["usage"])
        waits.extend(data["slot_wait_seconds"] for data in relay["stages"].values())
        failed += sum(data["failed_requests"] for data in relay["stages"].values())
        repeats += relay["requests_repeating_any_key"]
        if relay["reported_tokens"] is not None:
            reported.append(relay["reported_tokens"])
    if final.keys() - matched - variants:
        if variants or len(native) != sum(s["readback_cells"] for s in scopes):
            raise ValueError("published value not found in native or applied review evidence")
        assembly = _checked_assembly(root, publication, accepted, books, languages, native, final)
    intervals.sort()
    first = last = intervals[0][0]
    active = 0
    for start, end in intervals:
        active += max(0, (end - max(last, start)).total_seconds())
        last = max(last, end)
    wall = (accepted - first).total_seconds()
    cells = len(final)
    scope = {"publication": str(path), "accepted_at": publication["accepted_at"],
             "workbooks": sorted(books), "target_languages": languages, "readback_cells": cells,
             "sent_requests": sum(sends.values()), "runs": scopes}
    if settlement is not None and not scope["sent_requests"]:
        raise ValueError("no requests in order")
    by_stage = {}
    for stage, requests in sends.items():
        if not requests:
            continue
        by_stage[stage] = {
            "total_receipts": totals[stage], "split_receipts": splits[stage],
            "total_tokens": usage[stage]["total_tokens"] if totals[stage] == requests else None,
            "prompt_tokens": usage[stage]["prompt_tokens"] if splits[stage] == requests else None,
            "completion_tokens": usage[stage]["completion_tokens"] if splits[stage] == requests else None,
        }
    usage_complete = bool(by_stage) and all(item["total_tokens"] is not None for item in by_stage.values())
    return {
        "basis": "verified_publication", "scope": scope,
        "review_by_native_run": reviews,
        "repeat_readback_cells": sum(s["readback_cells"] for s in scopes) - len(native),
        **assembly,
        "applied_variant_cells": len(variants - matched),
        "wall_seconds_to_acceptance": wall, "native_intervals_union_seconds": active,
        "outside_native_intervals_seconds": wall - active, "after_last_native_seconds": (accepted - last).total_seconds(),
        "seconds_per_1000": round(wall * 1000 / cells, 3),
        "relay": {"stage_requests": dict(sends), "requests_repeating_any_key": repeats,
                  "usage_by_stage": by_stage, "rate_limit_events": rate_limits,
                  "tokens_per_1000": round(sum(reported) * 1000 / cells, 3) if usage_complete else None,
                  "failed_requests": failed, "slot_wait_seconds": None if None in waits else round(sum(waits), 3),
                  "repeat_request_fraction": round(repeats / scope["sent_requests"], 6) if scope["sent_requests"] else None,
                  "reported_tokens": sum(reported) if reported else None, "usage_complete": usage_complete},
        "settlement": _settled_cost(settlement, scope, cells) if settlement is not None else None,
    }


def acceptance_sample(publication: Path) -> dict:
    """Verify only on explicit selection. Routine status polls do not rescan historical workbooks."""
    from utils.large_text_multilingual_runner import _file_version

    result = measure_publication(publication)
    scope = result["scope"]
    return {"receipt": _file_version(publication), "accepted_at": scope["accepted_at"],
            "after_last_native_seconds": result["after_last_native_seconds"],
            "languages": scope["target_languages"], "native_cells": sum(r["readback_cells"] for r in scope["runs"])}


def acceptance_inputs(manifest_path: Path, sample: dict) -> tuple[list[dict], str | None]:
    from utils.large_text_multilingual_runner import _file_version

    receipt = Path(sample["receipt"]["path"]).resolve(strict=True)
    workspace = receipt.parent.parent
    anchor = manifest_path.resolve(strict=True)
    if (workspace.name != "_work" or not anchor.is_relative_to(workspace)
            or _file_version(receipt) != sample["receipt"]):
        raise ValueError("acceptance history must be unchanged and in the same project")
    order = workspace / anchor.relative_to(workspace).parts[0]
    if order == receipt.parent:
        raise ValueError("cannot forecast using this order's own publication")
    paths = _native_paths(order)
    if anchor not in paths:
        raise ValueError("missing native order manifest")
    manifests = []
    languages = set()
    cells = 0
    accepted = datetime.fromisoformat(sample["accepted_at"])
    now = datetime.now().astimezone()
    for path in paths:
        m = _read(path)
        if (Path(m["work_dir"]).resolve() != path.parent
                or not accepted <= datetime.fromisoformat(m["created_at"]).astimezone() <= now):
            raise ValueError("unbound manifest or future acceptance history")
        languages.update(m["inputs"]["target_languages"])
        cells += m["preflight"]["estimated_target_cells"]
        manifests.append(m)
    if (languages != set(sample["languages"])
            or not 0 < sample["native_cells"] / 2 <= cells <= 2 * sample["native_cells"]
            or not 0 < sample["after_last_native_seconds"] < math.inf):
        raise ValueError("acceptance sample needs matching languages, similar volume and measured timing")
    current = order / "publication.json"
    readback_at = measure_publication(current)["scope"]["accepted_at"] if current.exists() else None
    return manifests, readback_at
