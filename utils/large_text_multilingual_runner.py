from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from utils.large_text_multilingual_gate import parse_langs, preflight
from utils.source_reference import normalize_source_mode


WORKFLOW_VERSION = "large_text_multilingual_v1"
MANIFEST_NAME = "large_text_multilingual_manifest.json"
DEFAULT_CHAT_SUFFIXES = ["/v1/chat/completions", "/chat/completions"]
RISK_FLAGS = [
    "long_text",
    "placeholder_dense",
    "term_dense",
    "tm_conflict",
    "qa_failed_once",
    "model_uncertain",
]


def read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write_json(path: Path, payload: dict[str, Any]) -> None:
    from utils.relay_runtime import atomic_json
    atomic_json(path, payload)


def _flatten_settings(data: dict[str, Any]) -> dict[str, Any]:
    for key in ("lws_settings", "openai", "provider", "translation_provider"):
        nested = data.get(key)
        if isinstance(nested, dict):
            merged = dict(nested)
            for override in ("base_url", "model", "provider", "protocol"):
                if data.get(override) not in (None, ""):
                    merged[override] = data[override]
            return merged
    return data


def load_sanitized_relay_config(path: Path | None) -> dict[str, Any]:
    if not path:
        return {
            "source": "",
            "configured": False,
            "base_url_host": "",
            "base_url_path": "",
            "model": "",
        }
    data = _flatten_settings(read_json(path))
    base_url = str(data.get("base_url") or "").strip()
    parsed = urlparse(base_url)
    return {
        "source": str(path),
        "configured": bool(base_url and data.get("model")),
        "provider": str(data.get("provider") or "openai-chat"),
        "protocol": str(data.get("protocol") or "chat.completions"),
        "base_url_host": parsed.netloc,
        "base_url_path": parsed.path.rstrip("/"),
        "model": str(data.get("model") or ""),
    }


def build_api_strategy(relay: dict[str, Any], preflight_result: dict[str, Any]) -> dict[str, Any]:
    return {
        "mode": "relay_openai_compatible" if relay.get("configured") else "unconfigured_openai_compatible",
        "provider": relay.get("provider") or "openai-chat",
        "model": relay.get("model") or "",
        "base_url_host": relay.get("base_url_host") or "",
        "base_url_path": relay.get("base_url_path") or "",
        "smoke_required": True,
        "smoke_rows": 20,
        "chat_endpoint_suffixes": DEFAULT_CHAT_SUFFIXES,
        "translation_owner": "api",
        "semantic_only": True,
        "deterministic_qa_owner": "local_scripts",
        "shards": preflight_result.get("recommended_translation_shards", 1),
        "bucket_policy": {
            "short_ui_max_rows": 120,
            "normal_max_rows": 60,
            "long_text_max_rows": 5,
            "long_text_starts_with_main_translation": True,
        },
        "retry_policy": {
            "max_attempts_per_cell_stage": 3,
            "on_provider_500": "shared_backoff_no_split",
            "on_timeout": "shared_backoff_no_split",
            "on_json_error": "bounded_retry_no_split",
            "on_truncation": "split_with_remaining_budget",
            "cache_successful_keys": True,
        },
    }


def build_subagent_strategy(proofread_mode: str, preflight_result: dict[str, Any]) -> dict[str, Any]:
    mode = proofread_mode.lower()
    if mode not in {"basic", "sampled", "full"}:
        raise ValueError("proofread_mode must be one of: basic, sampled, full")
    if mode == "basic":
        return {
            "enabled": False,
            "mode": "not_triggered",
            "trigger": "explicit_deep_proofread_not_requested",
            "write_permission": "forbidden",
            "output_contract": "jsonl_review_suggestions_only",
            "owner": "none",
            "risk_flags": RISK_FLAGS,
        }

    shards = int(preflight_result.get("recommended_deep_proofread_shards") or preflight_result.get("recommended_translation_shards") or 2)
    parallel_agents = max(2, min(4, shards))
    scope = "all_rows" if mode == "full" else "high_risk_rows_plus_10_percent_low_risk_sample"
    return {
        "enabled": True,
        "mode": mode,
        "trigger": "explicit_deep_proofread_requested",
        "scope": scope,
        "parallel_agents": parallel_agents,
        "fresh_agent_per_batch": True,
        "fork_context": False,
        "write_permission": "forbidden",
        "output_contract": "jsonl_review_suggestions_only",
        "controller_merge_required": True,
        "risk_flags": RISK_FLAGS,
        "batch_policy": {
            "short_ui_rows": "30-80",
            "long_text_rows": "1-5",
            "no_overlapping_ids": True,
        },
    }


def critical_path_for(proofread_mode: str) -> list[str]:
    phases = [
        "preflight",
        "api_smoke",
        "api_translate",
        "incremental_cache_lint",
    ]
    if proofread_mode in {"sampled", "full"}:
        phases.extend(["subagent_review", "controller_merge", "final_cache_lint"])
    phases.extend(["apply_dry_run", "write_outputs", "readback_gate", "retro_metrics"])
    return phases


def build_manifest(
    *,
    work_dir: Path,
    items_jsonl: Path,
    source_rows_jsonl: Path | None,
    target_langs: list[str],
    workbook_count: int,
    relay_config: Path | None,
    proofread_mode: str = "full",
    source_mode: str = "cn",
) -> dict[str, Any]:
    work_dir.mkdir(parents=True, exist_ok=True)
    source_mode = normalize_source_mode(source_mode)
    detected_modes = {
        normalize_source_mode(json.loads(line).get("source_mode", "cn"))
        for line in items_jsonl.read_text(encoding="utf-8-sig").split('\n')
        if line.strip()
    }
    if len(detected_modes) > 1:
        raise ValueError(f"items_jsonl contains mixed source modes: {sorted(detected_modes)}")
    detected_source_mode = next(iter(detected_modes), "cn")
    if detected_source_mode != source_mode:
        raise ValueError(
            f"manifest source_mode {source_mode} does not match items_jsonl mode "
            f"{detected_source_mode}"
        )
    preflight_result = preflight(
        items_jsonl,
        target_langs=target_langs,
        source_rows_jsonl=source_rows_jsonl,
        workbook_count=workbook_count,
        full_proofread=proofread_mode == "full",
    )
    preflight_path = work_dir / "preflight.json"
    write_json(preflight_path, preflight_result)
    relay = load_sanitized_relay_config(relay_config)
    manifest_path = work_dir / MANIFEST_NAME
    manifest = {
        "workflow": WORKFLOW_VERSION,
        "status": "prepared",
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "updated_at": datetime.now().isoformat(timespec="seconds"),
        "reporting": {
            "next_report_at": (datetime.now().astimezone() + timedelta(minutes=30)).isoformat(timespec="seconds"),
            "policy": "report ETA and reason before yielding unfinished work; report again by agreed checkpoint",
        },
        "manifest_path": str(manifest_path),
        "work_dir": str(work_dir),
        "inputs": {
            "items_jsonl": str(items_jsonl),
            "source_rows_jsonl": str(source_rows_jsonl) if source_rows_jsonl else "",
            "target_languages": target_langs,
            "workbook_count": workbook_count,
            "proofread_mode": proofread_mode,
            "source_mode": source_mode,
        },
        "artifacts": {
            "preflight": str(preflight_path),
            "cache_lint": str(work_dir / "cache_lint.json"),
            "apply_dry_run": str(work_dir / "apply_dry_run.json"),
            "readback_gate": str(work_dir / "readback_gate.json"),
            "retro_dir": str(work_dir / "retro"),
        },
        "preflight": preflight_result,
        "api_strategy": build_api_strategy(relay, preflight_result),
        "subagent_strategy": build_subagent_strategy(proofread_mode, preflight_result),
        "critical_path": critical_path_for(proofread_mode),
        "phase_status": {
            "preflight": "done",
            "api_smoke": "pending",
            "api_translate": "pending",
            "incremental_cache_lint": "pending",
            "subagent_review": "pending" if proofread_mode in {"sampled", "full"} else "skipped",
            "controller_merge": "pending" if proofread_mode in {"sampled", "full"} else "skipped",
            "final_cache_lint": "pending" if proofread_mode in {"sampled", "full"} else "skipped",
            "apply_dry_run": "pending",
            "write_outputs": "pending",
            "readback_gate": "pending",
            "retro_metrics": "pending",
        },
    }
    write_json(manifest_path, manifest)
    return manifest


def load_manifest(path: Path) -> dict[str, Any]:
    manifest = read_json(path)
    if not manifest:
        raise FileNotFoundError(path)
    return manifest


def save_manifest(manifest: dict[str, Any]) -> None:
    manifest["updated_at"] = datetime.now().isoformat(timespec="seconds")
    write_json(Path(manifest["manifest_path"]), manifest)


def record_api_smoke(
    manifest_path: Path,
    *,
    ok: bool,
    latency_ms: int,
    schema_ok: bool,
    model_returned: str,
    endpoint_suffix: str,
    error: str,
) -> dict[str, Any]:
    manifest = load_manifest(manifest_path)
    manifest["api_smoke"] = {
        "ok": ok,
        "latency_ms": latency_ms,
        "schema_ok": schema_ok,
        "model_returned": model_returned,
        "endpoint_suffix": endpoint_suffix,
        "error": error,
        "recorded_at": datetime.now().isoformat(timespec="seconds"),
    }
    manifest["phase_status"]["api_smoke"] = "done" if ok and schema_ok else "failed"
    manifest["status"] = "api_smoke_passed" if ok and schema_ok else "api_smoke_failed"
    save_manifest(manifest)
    return manifest


def workflow_status(manifest: dict[str, Any]) -> dict[str, Any]:
    from utils.workflow_progress import delivery_status
    delivery = delivery_status(manifest)
    return {
        "workflow": manifest.get("workflow"),
        "status": manifest.get("status"),
        "next_phase": delivery['current_phase'],
        "api_model": (manifest.get("api_strategy") or {}).get("model", ""),
        "review_coverage": manifest.get("review_coverage"),
        "subagent_mode": (manifest.get("subagent_strategy") or {}).get("mode", "not_triggered"),
        "subagent_enabled": (manifest.get("subagent_strategy") or {}).get("enabled", False),
        "delivery": delivery,
    }


def _report_status(manifest: dict, manifest_path: Path, history: Path | None) -> dict:
    payload = workflow_status(manifest)
    reporting = manifest.setdefault("reporting", {})
    sample = reporting.get("acceptance_sample")
    if not history and not sample:
        return payload
    from utils.workflow_measurement import acceptance_inputs, acceptance_sample
    from utils.workflow_progress import readback_forecast

    delivery = payload["delivery"]
    try:
        if history:
            sample = acceptance_sample(history)
        runs, readback_at = acceptance_inputs(manifest_path, sample)
        forecast = readback_forecast(runs, sample["after_last_native_seconds"],
                                     promised_by=delivery["promised_by"], readback_at=readback_at)
    except (OSError, ValueError, KeyError, TypeError, OverflowError) as exc:
        if history:
            raise ValueError(f"cannot use requested acceptance history: {exc}") from exc
        # A stale optional reference must not hide current progress or suppress a checkpoint.
        forecast = {"state": "evidence_unavailable", "estimated_readback_at": None,
                    "report_alerts": ["check_readback_evidence"], "reason": str(exc)}
    else:
        reporting["acceptance_sample"] = sample
    delivery["order_readback"] = forecast
    if forecast["state"] != "verified_readback":
        delivery["report_required"] = True
    if forecast["report_alerts"]:
        delivery["report_alerts"] = list(dict.fromkeys(delivery["report_alerts"] + forecast["report_alerts"]))
        delivery["report_now"] = True
    return payload


def _file_version(path: Path) -> dict:
    stat = path.stat()
    return {"path": str(path.resolve()), "size": stat.st_size, "mtime_ns": stat.st_mtime_ns}


def project_feedback_status(manifest: dict, *, base: Path = Path("."), preparing=False, config=None) -> dict:
    """UI observations do not prove that a final workbook fits the game."""
    inputs = manifest["inputs"]
    root = (base / manifest["work_dir"]).resolve()
    if config is None:
        config = read_json(root / "run_config.json")
    from utils.project_feedback import validate_feedback_pack
    pinned = validate_feedback_pack(root, config)
    path = manifest.get("artifacts", {}).get("project_followup")
    if (not path and "project_followup" not in manifest and "feedback_pack" not in inputs
            and (not pinned or preparing)):
        return {}
    report = root / "project_followup.json"
    pack = base / inputs["items_jsonl"]
    receipt = manifest.get("project_followup", {})
    if (not path or not pinned or inputs.get("feedback_pack") != pinned
            or (base / path).resolve() != report or not report.is_file()
            or receipt.get("version") != _file_version(report)
            or not pack.is_file() or inputs.get("feedback_pack") != _file_version(pack)):
        raise ValueError("Missing or stale project feedback report")
    return {"report": str(report), "retest_cells": receipt["retest_cells"],
            "client_fit_verified": False, "writeback_approved": False}


def _verify_review_targets(initial: Path, final: Path, languages: list[str], cells: int, receipts: dict,
                           observe=None) -> None:
    """Bind paired receipts to the actual draft, including repeated rows and template slots."""
    from utils.large_text_multilingual_executor import _read_jsonl
    from utils.large_text_multilingual_proofread import (
        _attach_dialogue_evidence, _requires_semantic_check, _review_row, _review_signature,
        _segment_review_row, _target_neighbors, _validate_audit,
    )
    from utils.structured_text_template import aligned_review_slots, render_reviewed_target, should_use_template
    from utils.semantic_constraints import validate_segment_selection

    rows = _attach_dialogue_evidence(_read_jsonl(initial))
    if len(rows) * len(languages) != cells:
        raise ValueError("review evidence does not cover the physical input")
    used = set()

    def selected(key, original, trusted):
        if key not in receipts:
            raise ValueError(f"missing review evidence for {key}")
        status, suggested, audit = receipts[key]
        decision, text = audit["decision"], audit["final"]
        if (status == "KEEP" and suggested != original) or (decision == "REVERT" and text != original):
            raise ValueError(f"review evidence does not match the original target for {key}")
        if key not in used:
            fix = {**trusted, "lang": key[1], "status": status, "current": original, "suggested": suggested,
                   "semantic_check_required": _requires_semantic_check(trusted)}
            if trusted.get("narrative_review_required"):
                fix["target_neighbors"] = _target_neighbors(trusted.get("dialogue_evidence") or {}, key[1])
            # Reuse live selection checks, not just the evidence shape. Replaying
            # an old journal must not turn a known bad action into a valid KEEP.
            _validate_audit([fix], [{"review_key": key[0], "lang": key[1], **audit}])
        used.add(key)
        return text

    with final.open(encoding="utf-8-sig") as stream:
        delivered = (json.loads(line) for line in stream if line.strip())
        for row, result in zip(rows, delivered, strict=True):
            signature = _review_signature(row, languages)
            structured = should_use_template(row)
            trusted = None if structured else _review_row(row, signature, languages)
            translations = dict(row["translations"])
            proposals = {}
            for lang in languages:
                original = translations[lang]
                if structured:
                    source = row.get("translation_source") or row.get("cn") or ""
                    template, slots = aligned_review_slots(source, original)
                    if not slots:
                        raise ValueError("missing structured review evidence")
                    values = {}
                    proposed = {}
                    for i, slot in enumerate(slots):
                        key = f"{signature}:segment:{i}"
                        part = _segment_review_row(row, key, {lang: slot}, [lang])
                        values[slot.slot_key] = selected((key, lang), slot.target, part)
                        proposed[slot.slot_key] = receipts[(key, lang)][1]
                    validate_segment_selection(template, slots, lang, proposed, values)
                    translations[lang] = render_reviewed_target(template, slots, values)
                    if observe is not None:
                        proposals[lang] = render_reviewed_target(template, slots, proposed)
                else:
                    translations[lang] = selected((signature, lang), original, trusted)
                    if observe is not None:
                        proposals[lang] = receipts[(signature, lang)][1]
            if result != {**row, "translations": translations}:
                raise ValueError(f"final cache differs from review evidence for {row.get('key')}")
            if observe is not None:
                observe(row, proposals, translations)
    if len(used) != len(receipts):
        raise ValueError("review evidence includes unbound cells")


def full_review_evidence(manifest: dict, cache: Path, cells: int, *, rescan: bool = False,
                         base: Path = Path("."), observe=None) -> list[dict]:
    """Bind both review stages to this task, including KEEP and structured slots."""
    from utils.editorial_focus import review_coverage

    root = (base / manifest["work_dir"]).resolve() / "deep_proofread"
    summary = root / "proofread_apply_summary.json"
    first, second = root / "review_suggestions.jsonl", root / "audit_decisions.jsonl"
    initial = root.parent / "initial_cache.jsonl"
    paths = (summary, first, second, cache, initial)
    try:
        versions = [_file_version(p) for p in paths]
    except OSError as exc:
        raise ValueError("missing full/all review evidence") from exc
    proof = read_json(summary)
    inputs = manifest["inputs"]
    feedback = project_feedback_status(manifest, base=base)
    if feedback and rescan:
        from utils.large_text_multilingual_executor import _read_jsonl
        from utils.project_feedback import feedback_report

        expected = feedback_report(_read_jsonl(base / inputs["items_jsonl"]), _read_jsonl(cache))
        if (read_json(Path(feedback["report"])) != expected or manifest["project_followup"]["cells"] != len(expected["cells"])
                or feedback["retest_cells"] != expected["retest_cells"]):
            raise ValueError("Project feedback report does not match the selected targets")
        from utils.project_feedback import check_feedback_qa
        check_feedback_qa(base / manifest["delivery_dir"] / "QA摘要.xlsx", manifest["project_followup"])
    languages = inputs["target_languages"]
    saved = manifest.get("review_evidence")
    # v2 rejected controller-generated REVERTs but did not bind the gameplay
    # check to the actual selection. Upgrade prior evidence by local replay.
    previous = versions.copy()
    previous[2] = {**versions[2], "selection_version": 2}
    verified = versions.copy()
    verified[2] = {**versions[2], "selection_version": 3}
    coverage = review_coverage("full", cells, proof, requested_policy="all")
    if (inputs.get("proofread_mode") != "full" or inputs.get("audit_policy", "all") != "all"
            or coverage["level"] != "full_two_pass" or manifest.get("review_coverage") != coverage
            or (base / (manifest["artifacts"].get("initial_cache") or "")).resolve() != initial
            or (base / (manifest["artifacts"].get("proofread_summary") or "")).resolve() != summary
            or any((base / (proof.get(k) or "")).resolve() != p.resolve() for k, p in (
                ("final_cache", cache), ("suggestions_jsonl", first), ("audit_jsonl", second)))
            or cache.resolve() != root / "final_cache.jsonl"
            or any(v["mtime_ns"] > versions[0]["mtime_ns"] for v in versions[1:])
            or proof.get("audit_auto_accepted_low_risk_cells") != 0
            or ("review_evidence" in manifest and saved not in (verified, previous, versions, versions[:-1]))):
        raise ValueError("missing, stale or incomplete full/all review evidence")
    # Only the controller stores versions, after validating both complete files.
    # Status polling and Excel readback should not rescan a large audit journal.
    # Older receipts did not bind the draft. Recheck those locally without API requests.
    if saved == verified and not rescan and observe is None:
        return verified

    def records(path):
        with path.open(encoding="utf-8-sig") as stream:
            for line in stream:
                if line.strip():
                    row = json.loads(line)
                    yield (row["review_key"], row["lang"]), row

    pending = {}
    for key, row in records(first):
        if (not key[0] or key[1] not in languages or key in pending or row.get("status") not in {"KEEP", "FIX"}
                or not isinstance(row.get("suggested"), str) or not row["suggested"].strip() or row.get("unresolved_issues")):
            raise ValueError("invalid first review receipt")
        pending[key] = (row["status"], row["suggested"])
    if (not pending or {k[1] for k in pending} != set(languages)
            or any(proof.get(k) != len(pending) for k in ("reviewed_cells", "audited_cells", "audit_api_cells"))
            or sum(status == "KEEP" for status, _ in pending.values()) != proof.get("audited_keep_cells")):
        raise ValueError("first review coverage or KEEP count mismatch")
    receipts = {}
    for key, row in records(second):
        decision = row.get("decision")
        item = pending.pop(key, None)
        if (not item or row.get("audit_tier") != "independent" or row.get("unresolved_issues")
                or not isinstance(row.get("reason"), str) or not row["reason"].strip()
                or decision not in {"ACCEPT", "REVISE", "REVERT"}
                or not isinstance(row.get("final"), str) or not row["final"].strip()
                or (decision == "ACCEPT" and row["final"] != item[1])
                or (item[0] == "KEEP" and decision == "REVERT")):
            raise ValueError("invalid independent audit receipt")
        receipts[key] = (*item, row)
    _verify_review_targets(initial, cache, languages, cells, receipts, observe=observe)
    if pending or versions != [_file_version(p) for p in paths]:
        raise ValueError("missing independent audit or changed evidence")
    return verified


def _evidence_base(manifest: dict, manifest_path: Path) -> Path:
    """Reconstruct a legacy launch directory only from an exact relative manifest suffix."""
    work = Path(manifest["work_dir"])
    if work.is_absolute():
        return Path(".")
    actual = manifest_path.resolve(strict=True)
    recorded = Path(manifest["manifest_path"])
    if (work.anchor or ".." in work.parts or not work.parts or recorded != work / MANIFEST_NAME
            or len(actual.parts) <= len(recorded.parts)):
        raise ValueError("ambiguous relative native manifest")
    base = actual.parents[len(recorded.parts) - 1]
    if (base / recorded).resolve(strict=True) != actual:
        raise ValueError("relative manifest does not match its original location")
    return base


def _excel_binding(manifest_path: Path, *, rescan=False, observe=None) -> tuple:
    """Derive expected files from the run, not from a potentially partial receipt."""
    manifest_path = manifest_path.resolve(strict=True)
    root = manifest_path.parent
    manifest = load_manifest(manifest_path)
    base = _evidence_base(manifest, manifest_path)
    config_path = root / "run_config.json"
    config = read_json(config_path)
    snapshots = config["source_snapshot"]
    count = len(config["arguments"]["inputs"])
    languages = manifest["inputs"]["target_languages"]
    if ((base / manifest["work_dir"]).resolve() != root or not workflow_status(manifest)["delivery"]["complete"]
            or not count or len(snapshots) < count or not languages or len(set(languages)) != len(languages)):
        raise ValueError("Excel acceptance requires a completed native pipeline and its source snapshot")
    sources = [Path(item["path"]) for item in snapshots[:count]]
    artifacts = manifest["artifacts"]
    cache = (base / (artifacts.get("final_cache") or artifacts["initial_cache"])).resolve(strict=True)
    directory = (base / manifest["delivery_dir"]).resolve(strict=True)
    files = [directory / source.name for source in sources] + [directory / "QA摘要.xlsx"]
    gate = read_json(root / "readback_gate.json")
    bound = gate["cache_readback"]
    if (not cache.is_relative_to(root) or (base / bound["cache_jsonl"]).resolve() != cache
            or gate.get("readback_verified") is not True or gate.get("hard_blockers") != 0
            or bound.get("cache_matches_delivery") is not True or bound.get("hard_blockers") != 0
            or bound.get("target_languages") != languages or gate.get("target_languages", languages) != languages
            or not bound.get("checked_rows") or bound["checked_rows"] * len(languages) != gate["checked_target_cells"]
            or bound.get("checked_target_cells", gate["checked_target_cells"]) != gate["checked_target_cells"]):
        raise ValueError("native cache and readback scope mismatch")
    if manifest.get("review_evidence") is not None or rescan:
        full_review_evidence(manifest, cache, gate["checked_target_cells"], base=base, rescan=rescan, observe=observe)
    else:
        project_feedback_status(manifest, base=base, config=config)
    paths = [manifest_path, config_path, cache, *files, *(Path(item["path"]) for item in snapshots)]
    versions = [_file_version(p) for p in paths]
    if versions[-len(snapshots):] != snapshots:
        raise ValueError("native source snapshot changed")
    return sources, files, cache, languages, bound, versions


def excel_receipt_status(manifest_path: Path, *, rescan=False, observe=None) -> dict:
    path = manifest_path.resolve().parent / "native_excel_acceptance.json"
    try:
        receipt = read_json(path)
        if receipt.get("readback_verified") is not True:
            return {"state": "not_verified", "readback_verified": False}
        _, files, _, _, bound, versions = _excel_binding(manifest_path, rescan=rescan, observe=observe)
        if (receipt.get("state") == "verified" and receipt.get("engine") == "Microsoft Excel"
                and receipt["inputs"] == versions and receipt["cache_readback"] == bound
                and len(receipt["files"]) == len(files)
                and all(record.get("normal_open") is True and record.get("path") == str(file.resolve())
                        for record, file in zip(receipt["files"], files))):
            return {"state": "verified", "readback_verified": True, "receipt": str(path)}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return {"state": "stale", "readback_verified": False}


def standard_review_status(manifest_path: Path, *, rescan: bool = False, observe=None) -> dict:
    """A native completion or an Excel receipt by itself is not a release gate."""
    try:
        manifest = load_manifest(manifest_path)
        if manifest["inputs"].get("proofread_mode") != "full" or manifest["inputs"].get("audit_policy", "all") != "all":
            raise ValueError("standard review requires full/all")
        # Validate the exact workbook and both journals in one pass. Legacy jobs still
        # need a full replay, even when no new observation was requested.
        replay = rescan or observe is not None or manifest.get("review_evidence") is None
        if not excel_receipt_status(manifest_path, rescan=replay, observe=observe)["readback_verified"]:
            raise ValueError("missing or stale review/Excel evidence")
        status = {"verified": True, "scope": "native_only", "coverage": manifest["review_coverage"]}
        if feedback := project_feedback_status(manifest, base=_evidence_base(manifest, manifest_path)):
            status["project_feedback"] = feedback
        return status
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        return {"verified": False, "reason": str(exc)}


def verify_excel_delivery(manifest_path: Path) -> dict:
    """Issue an Excel receipt for a specific native run, not a publication authorization."""
    from utils.xlsx_layout_probe import verify_excel_values
    from utils.xlsx_translation_writeback import verify_translation_cache

    receipt_path = manifest_path.resolve().parent / "native_excel_acceptance.json"
    sources, files, cache, languages, bound, inputs = _excel_binding(manifest_path)
    manifest = load_manifest(manifest_path)
    if manifest.get("project_followup"):
        base = _evidence_base(manifest, manifest_path)
        if manifest["inputs"].get("proofread_mode") == "full" and manifest["inputs"].get("audit_policy", "all") == "all":
            full_review_evidence(manifest, cache, bound["checked_rows"] * len(languages), base=base, rescan=True)
        else:
            from utils.project_feedback import check_feedback_qa
            check_feedback_qa(files[-1], manifest["project_followup"])
    write_json(receipt_path, {"state": "not_verified", "readback_verified": False})
    result = verify_translation_cache(files[0].parent, cache, languages, inputs=sources)
    if result["hard_blockers"] or not result["checked_target_cells"]:
        raise ValueError(f"source/cache readback failed: {result['issues'][:3]}")
    # The first readback may use Windows' short path for the same task folder.
    if {**bound, "cache_jsonl": str(cache)} != result:
        raise ValueError("native cache readback scope changed")
    readback = verify_excel_values(files)
    if inputs != _excel_binding(manifest_path)[-1]:
        raise ValueError("delivery changed during Excel verification")
    receipt = {'state': 'verified', 'engine': 'Microsoft Excel', 'readback_verified': True,
               'recorded_at': datetime.now().astimezone().isoformat(timespec='seconds'),
               'inputs': inputs, 'files': readback, 'cache_readback': bound,
               'formal_visual_acceptance': False, 'publication_authorized': False}
    write_json(receipt_path, receipt)
    return receipt


def finalize_recovered_manifest(
    manifest_path: Path,
    *,
    final_cache: Path,
    final_cache_lint: Path,
    proofread_summary: Path | None,
    apply_dry_run: Path,
    readback_gate: Path,
    delivery_dir: Path,
    reason: str,
) -> dict[str, Any]:
    manifest = load_manifest(manifest_path)
    previous_status = str(manifest.get("status") or "unknown")
    lint = read_json(final_cache_lint)
    readback = read_json(readback_gate)
    dry_run = read_json(apply_dry_run)
    proofread_mode = str(manifest.get("inputs", {}).get("proofread_mode") or "basic")
    if not final_cache.exists() or final_cache.stat().st_size == 0:
        raise ValueError("final cache is missing or empty")
    if lint.get("hard_blockers") != 0 or lint.get("ok_to_apply") is not True:
        raise ValueError("final cache-lint is not verified")
    if dry_run.get("ok") is not True:
        raise ValueError("apply dry-run is not verified")
    if readback.get("hard_blockers") != 0 or readback.get("readback_verified") is not True:
        raise ValueError("readback gate is not verified")
    if not delivery_dir.is_dir() or not any(path.is_file() for path in delivery_dir.iterdir()):
        raise ValueError("delivery directory is missing or empty")
    from utils.editorial_focus import review_coverage

    proof = read_json(proofread_summary) if proofread_mode != "basic" and proofread_summary else {}
    languages = manifest["inputs"]["target_languages"]
    preflight = manifest["preflight"]
    cells = (preflight.get("source_rows") or preflight["unique_items"]) * len(languages)
    coverage = review_coverage(proofread_mode, cells, proof,
                               requested_policy=manifest["inputs"].get("audit_policy", "all"))
    if proofread_mode != "basic":
        bound = readback.get("cache_readback") or {}
        if (coverage["level"] == "unverified" or proofread_summary is None
                or Path(readback.get("delivery_dir") or "").resolve() != delivery_dir.resolve()
                or final_cache.stat().st_mtime_ns > min(proofread_summary.stat().st_mtime_ns,
                                                       final_cache_lint.stat().st_mtime_ns,
                                                       readback_gate.stat().st_mtime_ns)
                or readback.get("checked_target_cells") != cells or bound.get("checked_target_cells") != cells
                or bound.get("target_languages") != languages or readback.get("target_languages") != languages
                or bound.get("cache_matches_delivery") is not True or bound.get("hard_blockers") != 0
                or Path(proof.get("final_cache") or "").resolve() != final_cache.resolve()
                or Path(bound.get("cache_jsonl") or "").resolve() != final_cache.resolve()):
            raise ValueError("proofread summary and readback must cover the requested scope and same final cache")
    manifest["review_coverage"] = coverage
    if proofread_mode == "full" and manifest["inputs"].get("audit_policy", "all") == "all":
        manifest.setdefault("artifacts", {})["proofread_summary"] = str(proofread_summary)
        manifest["review_evidence"] = full_review_evidence(manifest, final_cache, cells)

    completed_at = datetime.now().isoformat(timespec="seconds")
    recovery_retro = Path(manifest["work_dir"]) / "recovery_retro.json"
    evidence = {
        "final_cache": str(final_cache),
        "final_cache_lint": str(final_cache_lint),
        "proofread_summary": str(proofread_summary) if proofread_summary else "",
        "apply_dry_run": str(apply_dry_run),
        "readback_gate": str(readback_gate),
        "delivery_dir": str(delivery_dir),
    }
    write_json(
        recovery_retro,
        {
            "status": "complete",
            "previous_status": previous_status,
            "reason": reason,
            "completed_at": completed_at,
            "evidence": evidence,
        },
    )
    for phase in manifest.get("critical_path") or []:
        if manifest.setdefault("phase_status", {}).get(phase) != "skipped":
            manifest["phase_status"][phase] = "done"
    manifest.setdefault("phase_events", []).append(
        {
            "phase": "recovery_reconcile",
            "event": "done",
            "at": completed_at,
            "previous_status": previous_status,
            "reason": reason,
        }
    )
    manifest.setdefault("artifacts", {}).update(
        {
            **evidence,
            "recovery_retro": str(recovery_retro),
        }
    )
    manifest["recovery"] = {
        "previous_status": previous_status,
        "reason": reason,
        "completed_at": completed_at,
    }
    manifest["delivery_dir"] = str(delivery_dir)
    manifest["status"] = "complete"
    save_manifest(manifest)
    return manifest


def write_or_print(payload: dict[str, Any], out: Path | None = None) -> None:
    if out:
        write_json(out, payload)
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Unified runner manifest for large text multilingual localization packs.")
    sub = parser.add_subparsers(dest="command", required=True)

    pack = sub.add_parser("prepare-pack", help="Extract source workbooks into a deduplicated translation pack.")
    pack.add_argument("--input", action="append", required=True, type=Path)
    pack.add_argument("--term-base", type=Path)
    pack.add_argument("--history-dir", action="append", default=[], type=Path)
    pack.add_argument("--target-langs", required=True)
    pack.add_argument("--work-dir", required=True, type=Path)
    pack.add_argument("--source-mode", choices=["cn", "cn+en", "en"], default="cn")
    pack.add_argument("--style-hint-file", type=Path, help="UTF-8 project meaning, terminology and style guidance")
    pack.add_argument("--out", type=Path)

    prepare = sub.add_parser("prepare", help="Create workflow manifest and lightweight preflight artifacts.")
    prepare.add_argument("--work-dir", required=True, type=Path)
    prepare.add_argument("--items-jsonl", required=True, type=Path)
    prepare.add_argument("--source-rows-jsonl", type=Path)
    prepare.add_argument("--target-langs", required=True)
    prepare.add_argument("--workbook-count", type=int, default=1)
    prepare.add_argument("--relay-config", type=Path)
    prepare.add_argument("--proofread-mode", choices=["basic", "sampled", "full"], default="full")
    prepare.add_argument("--source-mode", choices=["cn", "cn+en", "en"], default="cn")
    prepare.add_argument("--out", type=Path)

    smoke = sub.add_parser("record-smoke", help="Record API smoke result after a small schema/latency test.")
    smoke.add_argument("--manifest", required=True, type=Path)
    smoke.add_argument("--ok", action="store_true")
    smoke.add_argument("--latency-ms", required=True, type=int)
    smoke.add_argument("--schema-ok", action="store_true")
    smoke.add_argument("--model-returned", default="")
    smoke.add_argument("--endpoint-suffix", default="/v1/chat/completions")
    smoke.add_argument("--error", default="")
    smoke.add_argument("--out", type=Path)

    status = sub.add_parser("status", help="Print next required workflow phase.")
    status.add_argument("--manifest", required=True, type=Path)
    status.add_argument("--out", type=Path)
    measure = sub.add_parser("measure", help="Read native or published order evidence without sending requests.")
    basis = measure.add_mutually_exclusive_group(required=True)
    basis.add_argument("--manifest", type=Path)
    basis.add_argument("--publication", type=Path, help="Final Excel receipt in a single order's work directory")
    measure.add_argument("--settlement", type=Path, help="Matched provider receipt; never infer charges from tokens")
    impact = sub.add_parser("term-impact", help="Identify only affected rows and languages without retranslation")
    impact.add_argument("--manifest", required=True, type=Path)
    impact.add_argument("--term-base", required=True, type=Path)
    impact.add_argument("--out", type=Path)
    excel = sub.add_parser("verify-excel", help="Read back native delivery and QA in Microsoft Excel without publishing.")
    excel.add_argument("--manifest", required=True, type=Path)
    standard = sub.add_parser("verify-standard", help="Require full/all including KEEP and current Excel receipts.")
    standard.add_argument("--manifest", required=True, type=Path)

    queue = sub.add_parser("queue-status", help="List independent ready tasks without launching API work.")
    queue.add_argument("--queue", required=True, type=Path)
    queue.add_argument("--out", type=Path)

    report = sub.add_parser("record-report", help="Record an actually delivered progress report and next checkpoint.")
    report.add_argument("--manifest", required=True, type=Path)
    report.add_argument("--reason", required=True)
    report.add_argument("--next-report-at", required=True)
    report.add_argument("--promised-by", help="Latest completion time actually shared, with timezone.")
    report.add_argument("--out", type=Path)
    for command in (status, report):
        command.add_argument("--acceptance-history", type=Path,
                             help="Prior comparable publication.json in the same project's _work directory")

    stage = sub.add_parser("stage-order", help="Join disjoint CN runs into an Excel-verified local candidate only.")
    stage.add_argument("--input", required=True, type=Path)
    stage.add_argument("--manifest", required=True, action="append", type=Path)
    stage.add_argument("--target-langs", required=True)
    stage.add_argument("--work-dir", required=True, type=Path)
    stage.add_argument("--term-base", required=True, type=Path)
    stage.add_argument("--edits", type=Path, help="Reviewed changes JSON: id, cn, lang, before, after, reason")

    layout = sub.add_parser("check-excel-layout", help="Inspect a local Excel candidate without modifying it.")
    layout.add_argument("--workbook", required=True, type=Path)
    layout.add_argument("--out", type=Path)

    from utils.relay_runtime import MAX_API_CONCURRENCY

    resume = sub.add_parser("resume", help="Resume saved API task without resending accepted cells.")
    resume.add_argument("--manifest", required=True, type=Path)
    resume.add_argument("--retry-failed", action="store_true")
    resume.add_argument("--api-concurrency", type=int, choices=range(1, MAX_API_CONCURRENCY + 1))
    resume.add_argument("--out", type=Path)

    reconcile = sub.add_parser(
        "reconcile",
        help="Close a recovered failed run from verified cache, QA, writeback, and readback artifacts.",
    )
    reconcile.add_argument("--manifest", required=True, type=Path)
    reconcile.add_argument("--final-cache", required=True, type=Path)
    reconcile.add_argument("--final-cache-lint", required=True, type=Path)
    reconcile.add_argument("--proofread-summary", type=Path)
    reconcile.add_argument("--apply-dry-run", required=True, type=Path)
    reconcile.add_argument("--readback-gate", required=True, type=Path)
    reconcile.add_argument("--delivery-dir", required=True, type=Path)
    reconcile.add_argument("--reason", required=True)
    reconcile.add_argument("--out", type=Path)

    run = sub.add_parser("run", help="Run extract, translate, QA, optional deep proofread, writeback, and readback.")
    run.add_argument("--input", action="append", required=True, type=Path)
    run.add_argument("--term-base", type=Path)
    run.add_argument("--glossary-receipt", type=Path, help="Require hash-bound reviewed glossary enrichment before any API call")
    run.add_argument("--history-dir", action="append", default=[], type=Path)
    run.add_argument("--target-langs", required=True)
    run.add_argument("--task-dir", required=True, type=Path)
    run.add_argument("--relay-config", required=True, type=Path)
    run.add_argument("--review-relay-config", type=Path)
    run.add_argument("--audit-relay-config", type=Path)
    run.add_argument("--task-mode", choices=["translate", "review"], default="translate")
    run.add_argument("--api-concurrency", type=int, choices=range(1, MAX_API_CONCURRENCY + 1), default=4)
    run.add_argument("--retry-failed", action="store_true")
    run.add_argument("--proofread-mode", choices=["basic", "sampled", "full"], default="full")
    run.add_argument("--audit-policy", choices=["all", "risk_tiered"], default="all")
    run.add_argument(
        "--retranslate-marked",
        action="store_true",
        help="In review mode, cleanly retranslate rows explicitly marked as source-changed/new instead of anchoring on stale translations.",
    )
    run.add_argument("--delivery-dir", type=Path)
    run.add_argument("--batch-size", type=int, default=60)
    run.add_argument("--workers", type=int, default=4)
    run.add_argument("--proofread-batch-size", type=int, default=50)
    run.add_argument("--proofread-workers", type=int, default=4)
    run.add_argument("--source-mode", choices=["cn", "cn+en", "en"], default="cn")
    run.add_argument("--style-hint-file", type=Path, help="UTF-8 project meaning, terminology and style guidance")
    run.add_argument("--out", type=Path)
    for command in (run, resume, report):
        command.add_argument("--order", type=Path, help="Shared order.json for a new coordinated run")
        command.add_argument("--actor", help="Current acknowledged owner")
        command.add_argument("--order-revision", type=int, help="Observed order revision before claiming this run")
    resume.add_argument("--diagnosis", type=Path, help="Local fix evidence; required before reopening failed work")
    pack.add_argument("--task-mode", choices=["translate", "review"], default="translate")
    for entry in (run, pack):
        entry.add_argument("--lqa-evidence", type=Path, help="Confirmed local LQA feedback JSON, never a writeback grant")
        entry.add_argument("--lqa-scope", help="Exact project@build@locale or project@build@en,fr for bundled exports")

    args = parser.parse_args(argv)
    if args.command in {"prepare", "prepare-pack", "record-smoke"}:
        root = args.manifest.parent if args.command == "record-smoke" else args.work_dir
        config = root / "run_config.json"
        if (root / "task.lock").exists() or (config.exists() and (
                args.command != "record-smoke" or read_json(config).get("order"))):
            raise ValueError("cannot replace an active or coordinated native run; use a fresh prepare directory")
    if args.command == "prepare-pack":
        from dataclasses import asdict

        from utils.large_text_multilingual_pack import load_style_hint, prepare_pack

        result = prepare_pack(
            inputs=args.input,
            term_base=args.term_base,
            history_dirs=args.history_dir,
            target_langs=parse_langs(args.target_langs),
            work_dir=args.work_dir,
            source_mode=args.source_mode,
            task_mode=args.task_mode,
            style_hint=load_style_hint(args.style_hint_file),
            lqa_evidence=args.lqa_evidence,
            lqa_scope=args.lqa_scope,
        )
        payload = asdict(result)
        write_or_print({key: str(value) if isinstance(value, Path) else value for key, value in payload.items()}, args.out)
        return 0
    if args.command == "prepare":
        manifest = build_manifest(
            work_dir=args.work_dir,
            items_jsonl=args.items_jsonl,
            source_rows_jsonl=args.source_rows_jsonl,
            target_langs=parse_langs(args.target_langs),
            workbook_count=args.workbook_count,
            relay_config=args.relay_config,
            proofread_mode=args.proofread_mode,
            source_mode=args.source_mode,
        )
        payload = {"manifest": manifest["manifest_path"], "status": workflow_status(manifest)}
        write_or_print(payload, args.out)
        return 0
    if args.command == "record-smoke":
        manifest = record_api_smoke(
            args.manifest,
            ok=args.ok,
            latency_ms=args.latency_ms,
            schema_ok=args.schema_ok,
            model_returned=args.model_returned,
            endpoint_suffix=args.endpoint_suffix,
            error=args.error,
        )
        payload = {"manifest": manifest["manifest_path"], "status": workflow_status(manifest)}
        write_or_print(payload, args.out)
        return 0 if manifest["status"] == "api_smoke_passed" else 1
    if args.command == "term-impact":
        from utils.large_text_multilingual_pack import term_impact
        impact = term_impact(load_manifest(args.manifest), args.term_base)
        if args.out:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            with args.out.open("x", encoding="utf-8") as out:
                json.dump(impact, out, ensure_ascii=False, indent=2)
        else:
            write_or_print(impact)
        return 0
    if args.command == "measure":
        from utils.workflow_measurement import measure_publication, measure_run
        settlement = read_json(args.settlement) if args.settlement else None
        if args.publication:
            write_or_print(measure_publication(args.publication, settlement=settlement))
            return 0
        manifest = load_manifest(args.manifest)
        if Path(manifest["work_dir"]).resolve() != args.manifest.resolve().parent:
            raise ValueError("measurement must use the original task directory")
        payload = measure_run(manifest, settlement=settlement)
        payload["excel_acceptance"] = excel_receipt_status(args.manifest)
        write_or_print(payload)
        return 0 if payload["relay"]["journal_complete"] else 1
    if args.command == "status":
        manifest = load_manifest(args.manifest)
        reporting_path = args.manifest.with_suffix('.reporting.json')
        manifest.setdefault('reporting', {}).update(read_json(reporting_path))
        payload = _report_status(manifest, args.manifest, args.acceptance_history)
        payload["excel_acceptance"] = excel_receipt_status(args.manifest)
        if manifest.get("status") == "complete":
            payload["standard_review"] = standard_review_status(args.manifest)
        progress = args.manifest.parent / 'relay_progress.json'
        if progress.exists():
            payload['relay'] = read_json(progress)
        from utils.workflow_order import native_link
        link = payload["coordination"] = native_link(args.manifest)
        if "order" in link:
            payload["delivery"].update(report_now=link["report_now"], report_alerts=link["alerts"],
                                       next_report_at=link["next_report_at"], promised_by=link["promised_by"],
                                       report_overdue="checkpoint_due" in link["alerts"])
        write_or_print(payload, args.out)
        return 0
    if args.command == "verify-standard":
        result = standard_review_status(args.manifest, rescan=True)
        write_or_print(result)
        return 0 if result["verified"] else 1
    if args.command == "verify-excel":
        write_or_print(verify_excel_delivery(args.manifest))
        return 0
    if args.command == "queue-status":
        from utils.workflow_progress import queue_status
        write_or_print(queue_status(read_json(args.queue)), args.out)
        return 0
    if args.command == "record-report":
        from utils.workflow_order import native_link, update
        link = native_link(args.manifest)
        if link["phase"] != "unbound" or args.order:
            if not args.order or str(args.order.resolve()) != link.get("order") or args.acceptance_history:
                raise ValueError("report against the original coordinated order, not an individual batch")
            update(args.order, "report", args.actor, args.order_revision, reason=args.reason,
                   promised_by=args.promised_by, next_report_at=args.next_report_at)
            write_or_print(native_link(args.manifest), args.out)
            return 0
        deadline = datetime.fromisoformat(args.next_report_at.replace('Z', '+00:00'))
        if deadline.tzinfo is None or deadline <= datetime.now().astimezone():
            raise ValueError('next report time must be in the future with an explicit timezone')
        manifest = load_manifest(args.manifest)
        reporting_path = args.manifest.with_suffix('.reporting.json')
        reporting = read_json(reporting_path)
        if args.promised_by:
            promised = datetime.fromisoformat(args.promised_by.replace('Z', '+00:00'))
            if promised.tzinfo is None:
                raise ValueError('promised completion time must have an explicit timezone')
            reporting['promised_by'] = promised.isoformat(timespec='seconds')
        reporting.update(
            last_reported_at=datetime.now().astimezone().isoformat(timespec='seconds'),
            last_report_reason=args.reason, next_report_at=deadline.isoformat(timespec='seconds'),
        )
        manifest.setdefault('reporting', {}).update(reporting)
        payload = _report_status(manifest, args.manifest, args.acceptance_history)
        if args.acceptance_history:
            reporting["acceptance_sample"] = manifest["reporting"]["acceptance_sample"]
        write_json(reporting_path, reporting)
        write_or_print(payload, args.out)
        return 0
    if args.command == "stage-order":
        from utils.order_assembly import stage_order
        result = stage_order(args.input, args.manifest, parse_langs(args.target_langs),
                             args.work_dir, args.term_base, args.edits)
        write_or_print(result, None)
        return 0
    if args.command == "check-excel-layout":
        from utils.xlsx_layout_probe import check_excel_layout
        if args.out and args.out.suffix.lower() != '.json':
            raise ValueError('layout report output must be a .json file')
        result = check_excel_layout(args.workbook)
        write_or_print(result, args.out)
        return 0 if result['no_height_risk'] else 1
    if args.command == "resume":
        from dataclasses import asdict
        from utils.large_text_multilingual_pipeline import resume_pipeline
        result = resume_pipeline(args.manifest, retry_failed=args.retry_failed, api_concurrency=args.api_concurrency,
                                 order=args.order, actor=args.actor, order_revision=args.order_revision,
                                 diagnosis=args.diagnosis)
        write_or_print({key: str(value) if isinstance(value, Path) else value for key, value in asdict(result).items()}, args.out)
        return 0
    if args.command == "reconcile":
        manifest = finalize_recovered_manifest(
            args.manifest,
            final_cache=args.final_cache,
            final_cache_lint=args.final_cache_lint,
            proofread_summary=args.proofread_summary,
            apply_dry_run=args.apply_dry_run,
            readback_gate=args.readback_gate,
            delivery_dir=args.delivery_dir,
            reason=args.reason,
        )
        write_or_print(
            {"manifest": manifest["manifest_path"], "status": workflow_status(manifest)},
            args.out,
        )
        return 0
    if args.command == "run":
        from dataclasses import asdict

        from utils.large_text_multilingual_pipeline import run_pipeline

        result = run_pipeline(
            order=args.order, actor=args.actor, order_revision=args.order_revision,
            inputs=args.input,
            term_base=args.term_base,
            history_dirs=args.history_dir,
            target_langs=parse_langs(args.target_langs),
            task_dir=args.task_dir,
            relay_config=args.relay_config,
            proofread_mode=args.proofread_mode,
            delivery_dir=args.delivery_dir,
            batch_size=args.batch_size,
            workers=args.workers,
            proofread_batch_size=args.proofread_batch_size,
            proofread_workers=args.proofread_workers,
            source_mode=args.source_mode,
            glossary_receipt=args.glossary_receipt,
            task_mode=args.task_mode,
            api_concurrency=args.api_concurrency,
            retry_failed=args.retry_failed,
            review_relay_config=args.review_relay_config,
            audit_relay_config=args.audit_relay_config,
            audit_policy=args.audit_policy,
            retranslate_marked=args.retranslate_marked,
            style_hint_file=args.style_hint_file,
            lqa_evidence=args.lqa_evidence,
            lqa_scope=args.lqa_scope,
        )
        payload = asdict(result)
        write_or_print({key: str(value) if isinstance(value, Path) else value for key, value in payload.items()}, args.out)
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
