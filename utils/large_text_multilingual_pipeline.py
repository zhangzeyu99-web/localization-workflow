"""One-command orchestration for large multilingual XLSX localization packs."""
from __future__ import annotations

import json
import time
from collections import Counter
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from utils.editorial_focus import compare_basic_drafts, focus_plan, review_coverage, scene_drafts

from utils.large_text_multilingual_executor import (
    ExecutionSummary,
    OpenAICompatibleClient,
    TranslationClient,
    _atomic_write_text,
    _read_jsonl,
    _write_jsonl,
    complete_phase,
    fail_phase,
    start_phase,
    translate_manifest,
)
from utils.large_text_multilingual_gate import add_issue, apply_dry_run, cache_lint, readback_gate
from utils.large_text_multilingual_pack import (
    RETRANSLATE_MARKER_POLICY, PackArtifacts, _load_terms, _term_hits, load_style_hint, prepare_pack,
)
from utils.relay_runtime import MAX_API_CONCURRENCY, RelayRuntime, atomic_json, concurrency, task_lock
from utils.large_text_multilingual_proofread import AuditClient, ReviewClient, run_deep_proofread
from utils.large_text_residue_repair import repair_cache_residue
from utils.large_text_multilingual_runner import _file_version, build_manifest, full_review_evidence, load_manifest, save_manifest
from utils.workflow_order_binding import prepared_versions, service_identity, service_versions, verify_client
from utils.xlsx_translation_writeback import verify_translation_cache, write_translation_workbooks
from utils.quality_harness import scan_cache_surface


@dataclass(frozen=True)
class PipelineResult:
    manifest: Path
    delivery_dir: Path
    retro_metrics: Path
    source_rows: int
    unique_items: int
    hard_blockers: int
    elapsed_seconds: float


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    _atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2, default=str))


def _run_gate_phase(
    manifest_path: Path,
    phase: str,
    callback: Any,
) -> Any:
    manifest = load_manifest(manifest_path)
    started = time.perf_counter()
    start_phase(manifest, phase)
    try:
        result = callback()
        complete_phase(manifest, phase, started=started)
        return result
    except BaseException as exc:
        fail_phase(manifest, phase, exc)
        raise


def _qa_summary(
    path: Path,
    *,
    source_rows: int,
    unique_items: int,
    target_langs: list[str],
    cache_result: dict[str, Any],
    readback_result: dict[str, Any] | None,
    proof_summary: Any,
    coverage: dict,
    usage: dict,
    focus: dict,
    followup: dict | None = None,
) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Summary"
    sheet.append(["Metric", "Value"])
    values = [
        ("Source rows", source_rows),
        ("Unique items", unique_items),
        ("Target languages", ", ".join(target_langs)),
        ("Estimated target cells", source_rows * len(target_langs)),
        ("Cache hard blockers", cache_result.get("hard_blockers", 0)),
        ("Readback hard blockers", (readback_result or {}).get("hard_blockers", "pending")),
        ("Review level", coverage["level"]),
        ("Machine checked cells", cache_result["checked_items"] * len(target_langs)),
        ("First review (physical cells)", coverage["reviewed_cells"]),
        ("Independent audit (physical cells)", coverage["independent_cells"]),
        ("Risk rows (advisory only)", focus["risk_rows"]),
        ("Spot checks suggested (not reviews)", focus["spot_checks"]),
        ("Relay requests incl. retries", usage["sent_requests"]),
        ("Repeated keys (requests)", usage["requests_repeating_any_key"]),
        ("Rate limited requests", usage["rate_limit_events"]),
        ("Reported tokens (not cost)", usage["reported_tokens"]),
        ("Token receipts complete", usage["usage_complete"]),
        ("In-game UI fit", "not measured"),
        ("Suggested changes", getattr(proof_summary, "suggested_changes", 0)),
        ("Reverted changes", getattr(proof_summary, "reverted_changes", 0)),
        ("Final changed cells", getattr(proof_summary, "changed_cells", 0)),
    ]
    if followup:
        from utils.project_feedback import qa_metrics
        values.extend(qa_metrics(followup).items())
    for row in values:
        sheet.append(row)
    sheet.column_dimensions["A"].width = 43
    sheet.column_dimensions["B"].width = max(30, len(", ".join(target_langs)) + 4)
    path.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(path)
    workbook.close()


def _readback_targets(directory: Path, cache: Path, languages: list[str], task: str, source: str) -> dict:
    # Review skips blank-source baselines. verify_translation_cache still compares all protected cells.
    return readback_gate(directory, target_langs=languages,
                         scope_cache=cache if task == "review" else None,
                         source_cache=cache if source == "en" else None)


def run_pipeline(*, task_dir: Path, api_concurrency: int = 4, retry_failed: bool = False,
                 style_hint_file: Path | None = None, order: Path | None = None, actor: str | None = None,
                 order_revision: int | None = None, diagnosis: Path | None = None,
                 _resuming: bool = False, **kwargs) -> PipelineResult:
    from utils.workflow_order import execution

    concurrency(api_concurrency)
    kwargs.setdefault("proofread_mode", "full")
    if order:
        order = order.resolve(strict=True)
        if kwargs["proofread_mode"] != "full" or kwargs.get("audit_policy", "all") != "all":
            raise ValueError("coordinated native translation requires full/all")
        task_dir = task_dir.resolve()
        for key in ("inputs", "history_dirs"):
            kwargs[key] = [Path(p).resolve() for p in kwargs.get(key, [])]
        for key in ("term_base", "glossary_receipt", "relay_config", "review_relay_config",
                    "audit_relay_config", "delivery_dir", "lqa_evidence"):
            if kwargs.get(key) is not None:
                kwargs[key] = Path(kwargs[key]).resolve()
    style_hint_path = Path(style_hint_file).resolve() if style_hint_file is not None else None
    style_hint = load_style_hint(style_hint_path)
    work_dir = task_dir / "_work" / "large_text_multilingual"
    if kwargs.get("task_mode") == "review" and kwargs["proofread_mode"] == "basic":
        # Only historical runs with an already established full review can
        # have basic in run_config and full in the actual manifest.
        if not ((work_dir / "run_config.json").is_file() and (work_dir / "prepare_stats.json").is_file()
                and _legacy_mode(work_dir / "large_text_multilingual_manifest.json") == "full"):
            raise ValueError("review mode requires proofreading; use the ordinary CLI for basic QA")
    scope = kwargs.get("inputs") if kwargs["proofread_mode"] == "full" else None
    with execution(work_dir, order, actor, order_revision, resuming=_resuming, retry_failed=retry_failed,
                   managed_inputs=scope,
                   languages=kwargs.get("target_langs", ()), diagnosis=diagnosis) as binding, task_lock(work_dir):
        config = {key: value for key, value in kwargs.items()
                  if key not in {"translation_client", "reviewer", "auditor"}}
        config.update(task_dir=task_dir, api_concurrency=api_concurrency)
        if style_hint_path is not None:
            config['style_hint_file'] = style_hint_path
        serializable = json.loads(json.dumps(config, default=str))
        snapshot = []
        for path in [*kwargs.get('inputs', []), kwargs.get('term_base'), kwargs.get('glossary_receipt'),
                     kwargs.get('lqa_evidence')]:
            if path is not None:
                stat = Path(path).stat()
                snapshot.append({'path': str(Path(path).resolve()), 'size': stat.st_size, 'mtime_ns': stat.st_mtime_ns})
        saved_config = work_dir / 'run_config.json'
        reuse_prepared = saved_config.exists()
        if binding and kwargs.get("lqa_evidence"):
            scope = (kwargs.get("lqa_scope") or "").split("@")
            if scope[:2] != [Path(binding["project"]).name, binding["source_revision"]]:
                raise ValueError("Project feedback scope differs from the order project or source revision")
        services = service_identity(serializable) if binding else None
        if saved_config.exists():
            previous = json.loads(saved_config.read_text(encoding='utf-8'))
            if previous.get("order") != binding:
                raise ValueError("order binding changed; inspect original run")
            if binding and previous.get("services") != services:
                raise ValueError("relay service changed before recovery")
            if previous.get('style_hint', '') != style_hint:
                raise ValueError('project style hint changed; use a new task directory, existing checkpoints preserved')
            if previous.get('source_snapshot') != snapshot:
                raise ValueError('source/terminology changed; use a new task directory, existing checkpoints preserved')
            legacy_mode = "basic"
            if "proofread_mode" not in previous["arguments"]:
                legacy_mode = _legacy_mode(work_dir / "large_text_multilingual_manifest.json")
            for field, default in [('task_mode', 'translate'), ('source_mode', 'cn'),
                                   ('proofread_mode', legacy_mode), ('audit_policy', 'all'),
                                   ('retranslate_marked', False), ('target_langs', []), ('lqa_scope', None)]:
                if previous['arguments'].get(field, default) != serializable.get(field, default):
                    raise ValueError(f'task binding changed: {field}; use a new task directory')
            if kwargs.get("lqa_evidence") and ("feedback_binding" in previous
                                              or (work_dir / "large_text_multilingual_manifest.json").exists()):
                from utils.project_feedback import validate_feedback_pack
                if not validate_feedback_pack(work_dir, previous):
                    raise ValueError("Missing project feedback pack")
        # Do not reopen exhausted budgets before validating the original input and task.
        runtime = RelayRuntime(work_dir, limit=api_concurrency, retry_failed=False)
        try:
            previous_result = work_dir / 'pipeline_result.json'
            previous_manifest = work_dir / 'large_text_multilingual_manifest.json'
            if previous_result.exists() and previous_manifest.exists():
                saved_manifest = load_manifest(previous_manifest)
                if saved_manifest.get('status') == 'complete':
                    accepted = json.loads(previous_result.read_text(encoding='utf-8'))
                    directory = Path(accepted['delivery_dir'])
                    languages = kwargs['target_langs']
                    cache = Path(saved_manifest['artifacts'].get('final_cache') or saved_manifest['artifacts']['initial_cache'])
                    saved = saved_manifest["inputs"]
                    if saved.get("proofread_mode") == "full" and saved.get("audit_policy", "all") == "all":
                        full_review_evidence(saved_manifest, cache, saved_manifest["review_coverage"]["target_cells"])
                    readback = _readback_targets(directory, cache, languages, saved.get("task_mode", "translate"),
                                                 saved.get("source_mode", "cn"))
                    exact = verify_translation_cache(directory, cache, languages, inputs=kwargs['inputs'])
                    if readback.get('hard_blockers') or exact.get('hard_blockers'):
                        raise ValueError('completed delivery changed or failed readback; inspect before regenerating')
                    atomic_json(work_dir / 'resume_verification.json', {'readback': readback, 'exact': exact, 'new_api_requests': 0})
                    for field in ('manifest', 'delivery_dir', 'retro_metrics'):
                        accepted[field] = Path(accepted[field])
                    return PipelineResult(**accepted)
            # A completed delivery's Excel receipt binds the original config modification time.
            record = {'arguments': serializable, 'source_snapshot': snapshot, 'style_hint': style_hint}
            if kwargs.get("lqa_evidence") and reuse_prepared and "feedback_binding" in previous:
                record["feedback_binding"] = previous["feedback_binding"]
            if binding:
                record.update(order=binding, services=services, service_versions=service_versions(serializable))
            if not binding or not reuse_prepared:
                atomic_json(saved_config, record)
            if retry_failed and not binding:
                runtime.reopen_exhausted()
            result = _run_pipeline(task_dir=task_dir, runtime=runtime, reuse_prepared=reuse_prepared,
                                   style_hint=style_hint, order=order, services=services,
                                   config_version=_file_version(saved_config) if binding else None,
                                   retry_failed=retry_failed, **kwargs)
            atomic_json(work_dir / 'pipeline_result.json', json.loads(json.dumps(asdict(result), default=str)))
            return result
        finally:
            runtime.progress(force=True)


def _legacy_mode(manifest_path: Path) -> str:
    # A historical resume must never silently add a paid review stage.
    if not manifest_path.is_file():
        return "basic"
    return load_manifest(manifest_path).get("inputs", {}).get("proofread_mode", "basic")


def resume_pipeline(manifest_path: Path, *, retry_failed: bool = False,
                    api_concurrency: int | None = None, order: Path | None = None, actor: str | None = None,
                    order_revision: int | None = None, diagnosis: Path | None = None) -> PipelineResult:
    config = json.loads((manifest_path.parent / 'run_config.json').read_text(encoding='utf-8'))['arguments']
    if (Path(config["task_dir"]) / "_work" / "large_text_multilingual" /
            "large_text_multilingual_manifest.json").resolve() != manifest_path.resolve():
        raise ValueError("resume requires the original manifest and working directory")
    if "proofread_mode" not in config:
        config["proofread_mode"] = _legacy_mode(manifest_path)
    for name in ('task_dir', 'term_base', 'glossary_receipt', 'relay_config', 'review_relay_config',
                 'audit_relay_config', 'delivery_dir', 'style_hint_file', 'lqa_evidence'):
        if config.get(name) is not None:
            config[name] = Path(config[name])
    for name in ('inputs', 'history_dirs'):
        config[name] = [Path(path) for path in config.get(name, [])]
    if api_concurrency is not None:
        if order and api_concurrency > config["api_concurrency"]:
            raise ValueError("recovery cannot increase a reserved concurrency allowance")
        config['api_concurrency'] = api_concurrency
    return run_pipeline(**config, retry_failed=retry_failed, order=order, actor=actor,
                        order_revision=order_revision, diagnosis=diagnosis, _resuming=True)


def _run_pipeline(
    *,
    inputs: list[Path],
    term_base: Path | None,
    history_dirs: list[Path],
    target_langs: list[str],
    task_dir: Path,
    relay_config: Path | None,
    proofread_mode: str = "full",
    translation_client: TranslationClient | None = None,
    reviewer: ReviewClient | None = None,
    auditor: AuditClient | None = None,
    delivery_dir: Path | None = None,
    batch_size: int = 60,
    workers: int = 4,
    proofread_batch_size: int | None = None,
    proofread_workers: int | None = None,
    source_mode: str = "cn",
    glossary_receipt: Path | None = None,
    task_mode: str = 'translate',
    review_relay_config: Path | None = None,
    audit_relay_config: Path | None = None,
    audit_policy: str = "all",
    retranslate_marked: bool = False,
    runtime: RelayRuntime | None = None,
    reuse_prepared: bool = False,
    order: Path | None = None,
    config_version: dict | None = None,
    services: dict | None = None,
    retry_failed: bool = False,
    style_hint: str = "",
    lqa_evidence: Path | None = None,
    lqa_scope: str | None = None,
) -> PipelineResult:
    started = time.perf_counter()
    target_langs = [str(lang).upper() for lang in target_langs]
    if task_mode == 'review' and proofread_mode == 'basic':
        proofread_mode = 'full'
    glossary_acceptance = None
    if glossary_receipt is not None:
        from utils.glossary_enrichment import verify_receipt
        glossary_acceptance = verify_receipt(
            glossary_receipt, inputs=inputs, term_base=term_base, target_langs=target_langs,
        )
    reserved_names = {"qa摘要.xlsx", "qa_summary.xlsx"}
    conflicts = sorted(path.name for path in inputs if path.name.casefold() in reserved_names)
    if conflicts:
        raise ValueError(f"input uses reserved delivery file name: {conflicts}")
    work_dir = task_dir / "_work" / "large_text_multilingual"
    existing_manifest = work_dir / 'large_text_multilingual_manifest.json'
    stats_path = work_dir / 'prepare_stats.json'
    if lqa_evidence:
        from utils.project_feedback import layout_snapshot, validate_feedback_pack
        config_path = work_dir / "run_config.json"
        config = json.loads(config_path.read_text(encoding="utf-8"))
        layouts = layout_snapshot(inputs)
        if "feedback_binding" in config and not (existing_manifest.is_file() and stats_path.is_file()):
            raise ValueError("Missing original project feedback pack manifest")
    reuse_prepared = reuse_prepared and existing_manifest.exists() and stats_path.exists()
    if reuse_prepared:
        stats = json.loads(stats_path.read_text(encoding='utf-8'))
        if retranslate_marked and task_mode == 'review':
            reuse_prepared = stats.get('retranslate_marker_policy') == RETRANSLATE_MARKER_POLICY
    if lqa_evidence and not reuse_prepared and "feedback_binding" in config:
        raise ValueError("Cannot replace a bound project feedback pack")
    if reuse_prepared:
        values = {field: stats[field] for field in PackArtifacts.__dataclass_fields__}
        for field in ('items_jsonl', 'source_rows_jsonl', 'prepare_stats'):
            values[field] = Path(values[field])
        pack = PackArtifacts(**values)
    else:
        pack = prepare_pack(
            inputs=inputs,
            term_base=term_base,
            history_dirs=history_dirs,
            target_langs=target_langs,
            work_dir=work_dir,
            source_mode=source_mode,
            task_mode=task_mode,
            style_hint=style_hint,
            lqa_evidence=lqa_evidence,
            lqa_scope=lqa_scope,
            retranslate_marked=retranslate_marked,
        )
    if lqa_evidence:
        if not reuse_prepared:
            config["feedback_binding"] = dict(layouts=layouts, scope=lqa_scope, pack=prepared_versions(work_dir))
            if config_version and _file_version(config_path) != config_version:
                raise ValueError("Configuration changed during preparation")
            atomic_json(config_path, config)
            config_version = _file_version(config_path)
        pinned = validate_feedback_pack(work_dir, config)
        if _file_version(pack.items_jsonl) != pinned:
            raise ValueError("Redirected project feedback pack")
    manifest = load_manifest(existing_manifest) if reuse_prepared else build_manifest(
        work_dir=work_dir,
        items_jsonl=pack.items_jsonl,
        source_rows_jsonl=pack.source_rows_jsonl,
        target_langs=target_langs,
        workbook_count=len(inputs),
        relay_config=relay_config,
        proofread_mode=proofread_mode,
        source_mode=source_mode,
    )
    manifest_path = Path(manifest["manifest_path"])
    manifest['execution_backend'] = 'relay'
    manifest['inputs']['task_mode'] = task_mode
    manifest['inputs']['audit_policy'] = audit_policy
    if style_hint:
        manifest['inputs']['style_hint'] = style_hint
    manifest['subagent_strategy'] = {'enabled': False, 'owner': 'relay_api', 'mode': proofread_mode}
    manifest['api_strategy']['concurrency_limit'] = runtime.limit if runtime else 4
    save_manifest(manifest)
    if glossary_acceptance is not None:
        if 'glossary_enrichment' not in manifest['critical_path']:
            manifest['critical_path'].insert(0, 'glossary_enrichment')
        manifest['phase_status']['glossary_enrichment'] = 'done'
        manifest.setdefault('artifacts', {})['glossary_receipt'] = str(glossary_receipt)
        manifest.setdefault('phase_metrics', {})['glossary_enrichment'] = {
            'approved_terms': glossary_acceptance['approved_terms'],
            'rejected_terms': glossary_acceptance['rejected_terms'],
        }
        save_manifest(manifest)
    if order:
        from utils.workflow_order import bind_prepared
        bind_prepared(order, manifest_path, config_version)
    shared_client = translation_client
    if shared_client is None:
        if relay_config is None:
            raise ValueError("relay_config is required for a real pipeline run")
        shared_client = OpenAICompatibleClient(relay_config, runtime=runtime)
    elif isinstance(shared_client, OpenAICompatibleClient) and runtime is not None:
        shared_client.runtime = runtime
    if order:
        verify_client(shared_client, "relay_config", services)
        reviewer = reviewer or (OpenAICompatibleClient(review_relay_config, runtime=runtime)
                                if review_relay_config else shared_client)
        auditor = auditor or (OpenAICompatibleClient(audit_relay_config, runtime=runtime)
                              if audit_relay_config else shared_client)
        verify_client(reviewer, "review_relay_config", services)
        verify_client(auditor, "audit_relay_config", services)
        if retry_failed:
            runtime.reopen_exhausted()
    if task_mode == 'review':
        existing_rows = _read_jsonl(pack.items_jsonl)
        marked_keys = {row['key'] for row in existing_rows if retranslate_marked and row.get('retranslate_marked')}
        unmarked_rows = [row for row in existing_rows if row['key'] not in marked_keys]
        gaps = [{'key': row['key'], 'lang': lang} for row in unmarked_rows for lang in target_langs
                if not str(row.get('translations', {}).get(lang, '')).strip()]
        atomic_json(work_dir / 'review_missing_cells.json', gaps)
        if gaps:
            raise ValueError(f'review-only input contains {len(gaps)} empty target cells; no implicit translation')
        cache = work_dir / 'initial_cache.jsonl'
        if marked_keys:
            retrans_dir = work_dir / 'retranslate_marked'
            retrans_dir.mkdir(parents=True, exist_ok=True)
            retrans_items = retrans_dir / 'items.jsonl'
            terms = _load_terms(term_base, target_langs)
            marked_rows = [
                {**row, 'translations': {}, 'seed_origin': 'api', 'source_mode': 'cn',
                 'translation_source': row['cn'], 'reference_en': '',
                 'reference_en_status': 'not_requested', 'term_hits': _term_hits(row['cn'], terms, context=row.get('context'))}
                for row in existing_rows
                if row['key'] in marked_keys
            ]
            _write_jsonl(retrans_items, marked_rows)
            retrans_manifest = build_manifest(
                work_dir=retrans_dir,
                items_jsonl=retrans_items,
                source_rows_jsonl=None,
                target_langs=target_langs,
                workbook_count=len(inputs),
                relay_config=relay_config,
                proofread_mode='basic',
                source_mode='cn',
            )
            retrans_summary = translate_manifest(
                Path(retrans_manifest['manifest_path']),
                relay_config=relay_config,
                client=shared_client,
                batch_size=batch_size,
                workers=min(workers, runtime.limit if runtime else MAX_API_CONCURRENCY),
            )
            retranslated_by_key = {row['key']: row for row in _read_jsonl(retrans_summary.cache_jsonl)}
            merged_rows = [
                {**retranslated_by_key[row['key']],
                 'risk_flags': list(dict.fromkeys([*(row.get('risk_flags') or []), 'retranslated_marked']))}
                if row['key'] in marked_keys else row
                for row in existing_rows
            ]
            _write_jsonl(cache, merged_rows)
            translation = ExecutionSummary(
                cache,
                retrans_summary.metrics_json,
                len(merged_rows),
                retrans_summary.unique_api_rows,
                retrans_summary.seeded_rows,
                retrans_summary.batch_count,
                retrans_summary.reused_batches,
                retrans_summary.elapsed_seconds,
            )
            manifest['phase_status']['api_translate'] = 'done'
            manifest['phase_status']['api_smoke'] = 'skipped'
            manifest.setdefault('phase_metrics', {})['api_translate'] = {
                'retranslated_marked_rows': len(marked_keys),
                'kept_existing_rows': len(unmarked_rows),
                'api_batches': retrans_summary.batch_count,
            }
            save_manifest(manifest)
        else:
            _write_jsonl(cache, existing_rows)
            translation = ExecutionSummary(cache, work_dir / 'translation_metrics.json', len(existing_rows), 0, 0, 0, 0, 0)
            manifest['phase_status']['api_translate'] = 'skipped'
            manifest['phase_status']['api_smoke'] = 'skipped'
            save_manifest(manifest)
    else:
        translation = translate_manifest(
            manifest_path,
            relay_config=relay_config,
            client=shared_client,
            batch_size=batch_size,
            workers=min(workers, runtime.limit if runtime else MAX_API_CONCURRENCY),
        )

    residue_report_path = work_dir / "local_residue_repairs.json"
    draft_path = work_dir / "initial_cache.jsonl"
    basic = proofread_mode == "basic"
    if basic and not draft_path.is_file():
        raise ValueError("Missing initial_cache.jsonl for basic draft comparison")
    separate_repairs = basic and draft_path.resolve() == Path(translation.cache_jsonl).resolve()
    repaired = work_dir / "basic_repaired.jsonl" if separate_repairs else None
    residue_report = repair_cache_residue(
        translation.cache_jsonl,
        target_langs=target_langs,
        report_path=residue_report_path,
        output_path=repaired,
    )
    if repaired and residue_report["changed_cells"]:
        translation = replace(translation, cache_jsonl=repaired)
    manifest = load_manifest(manifest_path)
    manifest.setdefault("artifacts", {})["initial_cache"] = str(translation.cache_jsonl)
    if basic:
        manifest["artifacts"]["basic_draft"] = str(draft_path)
        manifest["artifacts"].pop("basic_expansions", None)
        if draft_path.resolve() != Path(translation.cache_jsonl).resolve():
            manifest["artifacts"]["basic_expansions"] = str(work_dir / "basic_expansions.json")
    manifest.setdefault("artifacts", {})["local_residue_repairs"] = str(residue_report_path)
    manifest.setdefault("phase_metrics", {})["local_residue_repair"] = {
        "changed_cells": residue_report["changed_cells"]
    }
    save_manifest(manifest)

    initial_lint_path = work_dir / "cache_lint.json"

    focus = {}
    prior_scene_rows = []

    def lint_initial() -> dict[str, Any]:
        from utils.semantic_regression import NARRATIVE_REPAIR_HINTS

        result = cache_lint(
            translation.cache_jsonl,
            target_langs=target_langs,
            term_base=term_base,
        )
        deferred = [
            issue for issue in result["issues"]
            if proofread_mode == "full" and issue["type"] == "known_semantic_regression"
            and issue["detail"] in NARRATIVE_REPAIR_HINTS
        ]
        _write_json(initial_lint_path, {**result, **({"deferred_to_full_review": deferred} if deferred else {})})
        initial_rows = _read_jsonl(translation.cache_jsonl)
        if proofread_mode in {"sampled", "full"}:
            prior_scene_rows.extend(scene_drafts(initial_rows))
        if basic and draft_path.resolve() != Path(translation.cache_jsonl).resolve():
            growth = compare_basic_drafts(_read_jsonl(draft_path), initial_rows, target_langs)
            _write_json(work_dir / "basic_expansions.json", growth)
            if growth["unresolved"]:
                raise ValueError("Longer compact copy needs a bound reason; see basic_expansions.json")
        plan = focus_plan(initial_rows)
        focus.update(risk_rows=plan["risk_rows"], spot_checks=plan["spot_checks"])
        _write_json(work_dir / "editorial_focus.json", plan)
        surface = scan_cache_surface(initial_rows, target_langs)
        _write_json(work_dir / 'initial_surface_precheck.json', surface)
        if result["hard_blockers"] > len(deferred) and task_mode != 'review':
            raise ValueError(f"cache-lint failed with {result['hard_blockers']} hard blockers")
        if surface['hard_blockers'] and proofread_mode not in {'sampled', 'full'}:
            raise ValueError(f"surface precheck failed with {surface['hard_blockers']} hard blockers")
        return result

    lint_result = _run_gate_phase(manifest_path, "incremental_cache_lint", lint_initial)
    final_cache = translation.cache_jsonl
    proof_summary = None
    if proofread_mode in {"sampled", "full"}:
        effective_reviewer = reviewer or (OpenAICompatibleClient(review_relay_config, runtime=runtime) if review_relay_config else shared_client)
        effective_auditor = auditor or (OpenAICompatibleClient(audit_relay_config, runtime=runtime) if audit_relay_config else shared_client)
        for client in (effective_reviewer, effective_auditor):
            if isinstance(client, OpenAICompatibleClient) and runtime is not None:
                client.runtime = runtime
        if not hasattr(effective_reviewer, "review_batch") or not hasattr(effective_auditor, "audit_batch"):
            raise ValueError("deep proofreading requires reviewer and auditor clients")
        proof_summary = run_deep_proofread(
            manifest_path,
            initial_cache=translation.cache_jsonl,
            reviewer=effective_reviewer,  # type: ignore[arg-type]
            auditor=effective_auditor,  # type: ignore[arg-type]
            batch_size=proofread_batch_size or batch_size,
            workers=min(proofread_workers or workers, runtime.limit if runtime else MAX_API_CONCURRENCY),
            audit_policy=audit_policy,
        )
        final_cache = proof_summary.final_cache
        final_lint_path = work_dir / "final_cache_lint.json"

        def lint_final() -> dict[str, Any]:
            result = cache_lint(
                final_cache,
                target_langs=target_langs,
                term_base=term_base,
            )
            _write_json(final_lint_path, result)
            selected_rows = _read_jsonl(final_cache)
            _write_json(work_dir / "final_editorial_focus.json",
                        focus_plan(selected_rows, originals=prior_scene_rows))
            surface = scan_cache_surface(selected_rows, target_langs)
            _write_json(work_dir / 'final_surface_precheck.json', surface)
            if result["hard_blockers"]:
                raise ValueError(
                    f"final cache-lint failed with {result['hard_blockers']} hard blockers"
                )
            if surface['hard_blockers']:
                raise ValueError(f"surface precheck failed with {surface['hard_blockers']} hard blockers; repair affected cache cells before export")
            return result

        lint_result = _run_gate_phase(manifest_path, "final_cache_lint", lint_final)

    from utils.workflow_measurement import measure_run
    manifest = load_manifest(manifest_path)
    proof = json.loads(proof_summary.summary_json.read_text(encoding="utf-8")) if proof_summary else {}
    coverage = review_coverage(proofread_mode, pack.source_rows * len(target_langs), proof,
                               requested_policy=audit_policy)
    if coverage["level"] == "unverified":
        raise ValueError("missing or inconsistent physical review coverage before export")
    focus_path = work_dir / "editorial_focus.json"
    manifest["artifacts"]["editorial_focus"] = str(focus_path)
    if lqa_evidence:
        from utils.project_feedback import feedback_report

        report = feedback_report(_read_jsonl(pack.items_jsonl), _read_jsonl(final_cache))
        followup = work_dir / "project_followup.json"
        _write_json(followup, report)
        manifest["inputs"]["feedback_pack"] = validate_feedback_pack(work_dir, config)
        manifest["artifacts"]["project_followup"] = str(followup)
        manifest["project_followup"] = {"version": _file_version(followup), "cells": len(report["cells"]),
                                        "retest_cells": report["retest_cells"]}
    if proof_summary:
        manifest["artifacts"]["final_editorial_focus"] = str(work_dir / "final_editorial_focus.json")
    manifest["review_coverage"] = coverage
    if proofread_mode == "full" and audit_policy == "all":
        manifest.pop("review_evidence", None)
        manifest["review_evidence"] = full_review_evidence(manifest, final_cache, coverage["target_cells"])
    save_manifest(manifest)
    usage = dict.fromkeys(("sent_requests", "requests_repeating_any_key", "rate_limit_events",
                           "reported_tokens", "usage_complete"), "pending")
    dry_dir = work_dir / "apply_dry_run"
    dry_dir.mkdir(parents=True, exist_ok=True)

    def dry_run_all() -> list[dict[str, Any]]:
        results = [
            apply_dry_run(source, dry_dir / source.name)
            for source in inputs
        ]
        _write_json(work_dir / "apply_dry_run.json", {"ok": True, "files": results})
        return results

    _run_gate_phase(manifest_path, "apply_dry_run", dry_run_all)

    if delivery_dir is None:
        delivery_dir = task_dir / (
            f"{task_dir.name}_multilingual_delivery_{datetime.now():%Y%m%d_%H%M%S}"
        )
    if delivery_dir.exists() and any(delivery_dir.iterdir()):
        raise FileExistsError(f"delivery directory is not empty: {delivery_dir}")

    def write_outputs() -> Any:
        return write_translation_workbooks(
            inputs=inputs,
            cache_jsonl=final_cache,
            target_langs=target_langs,
            output_dir=delivery_dir,
        )

    write_result = _run_gate_phase(manifest_path, "write_outputs", write_outputs)
    qa_path = delivery_dir / "QA摘要.xlsx"
    _qa_summary(
        qa_path,
        source_rows=pack.source_rows,
        unique_items=pack.unique_items,
        target_langs=target_langs,
        cache_result=lint_result,
        readback_result=None,
        proof_summary=proof_summary,
        coverage=coverage, usage=usage, focus=focus, followup=manifest.get("project_followup"),
    )

    readback_path = work_dir / "readback_gate.json"

    def verify_delivery() -> dict[str, Any]:
        result = _readback_targets(delivery_dir, final_cache, target_langs, task_mode, source_mode)
        exact = verify_translation_cache(delivery_dir, final_cache, target_langs, inputs=inputs)
        result["cache_readback"] = exact
        result["issues"].extend(exact["issues"])
        result["hard_blockers"] += exact["hard_blockers"]
        if (result.get("checked_target_cells") != coverage["target_cells"]
                or exact.get("checked_target_cells") != coverage["target_cells"]):
            add_issue(result["issues"], "review_scope_mismatch", str(delivery_dir), "",
                      f"Expected {coverage['target_cells']} targets; read back {result.get('checked_target_cells')} "
                      f"and matched {exact.get('checked_target_cells')} against the final cache")
            result["hard_blockers"] += 1
        result["hard_by_type"] = dict(
            sorted(Counter(issue["type"] for issue in result["issues"]).items())
        )
        result["readback_verified"] = result["hard_blockers"] == 0
        _write_json(readback_path, result)
        if result["hard_blockers"]:
            raise ValueError(
                f"readback-gate failed with {result['hard_blockers']} hard blockers"
            )
        return result

    readback_result = _run_gate_phase(manifest_path, "readback_gate", verify_delivery)
    retro_dir = work_dir / "retro"
    retro_path = retro_dir / "large_text_multilingual_retro_metrics.json"
    manifest = load_manifest(manifest_path)
    retro_started = time.perf_counter()
    start_phase(manifest, "retro_metrics")
    complete_phase(manifest, "retro_metrics", started=retro_started)
    manifest = load_manifest(manifest_path)
    manifest["status"] = "complete"
    manifest["delivery_dir"] = str(delivery_dir)
    manifest.setdefault("artifacts", {})["retro_metrics"] = str(retro_path)
    measurement = measure_run(manifest)
    _qa_summary(
        qa_path,
        source_rows=pack.source_rows,
        unique_items=pack.unique_items,
        target_langs=target_langs,
        cache_result=lint_result,
        readback_result=readback_result,
        proof_summary=proof_summary,
        coverage=coverage, usage=measurement["relay"], focus=focus, followup=manifest.get("project_followup"),
    )
    retro = {
        "measurement": measurement,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "source_rows": pack.source_rows,
        "unique_items": pack.unique_items,
        "target_languages": target_langs,
        "estimated_target_cells": pack.estimated_target_cells,
        "prepare_seconds": pack.elapsed_seconds,
        "translation": asdict(translation),
        "proofread": asdict(proof_summary) if proof_summary else {"status": "not_triggered"},
        "writeback": asdict(write_result),
        "cache_lint": lint_result,
        "readback_gate": readback_result,
        "phase_metrics": manifest.get("phase_metrics", {}),
        "total_seconds": round(time.perf_counter() - started, 3),
    }
    _write_json(retro_path, retro)
    save_manifest(manifest)
    return PipelineResult(
        manifest=manifest_path,
        delivery_dir=delivery_dir,
        retro_metrics=retro_path,
        source_rows=pack.source_rows,
        unique_items=pack.unique_items,
        hard_blockers=int(readback_result["hard_blockers"]),
        elapsed_seconds=round(time.perf_counter() - started, 3),
    )
