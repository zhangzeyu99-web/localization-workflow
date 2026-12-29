"""Suggestion-only deep proofreading with controller-owned audit and apply."""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from collections import Counter, deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from utils.relay_runtime import (
    FatalRelayError,
    IncompletePhase,
    MAX_API_CONCURRENCY,
    RequestBudgetExceeded,
    ResponseTooLarge,
    bounded_results,
)
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Protocol

from utils.large_text_multilingual_executor import (
    _atomic_write_text,
    _read_jsonl,
    _write_jsonl,
    _partition_requests,
    complete_phase,
    fail_phase,
    start_phase,
    record_progress,
)
from utils.large_text_multilingual_runner import load_manifest
from utils.language_config import SUPPORTED_TRANSLATION_LANGUAGES
from utils.editorial_focus import action_risk, focus_reasons
from utils.localization_quality_policy import (
    is_spoken_turn, known_label, purpose_fields, requires_name_semantic_check, requires_narrative_review, source_context, split_purpose,
)
from utils.localization_tradeoffs import change_kind, copy_role, validate_new_expansion, validate_review_length
from utils.semantic_constraints import gameplay_facts, mixed_scope_conflicts, validate_gameplay, validate_segment_selection
from utils.quality_harness_terms import is_fixed_glossary_seed
from utils.relay_wire_integrity import wire_markers_changed
from utils.semantic_regression import narrative_repair_hints
from utils.structured_text_template import (
    ParsedTemplate,
    ReviewSlot,
    _strict_json_loads,
    aligned_review_slots,
    parse_template,
    render_reviewed_target,
    should_use_template,
)


class ReviewClient(Protocol):
    def review_batch(
        self,
        rows: list[dict[str, object]],
        target_langs: list[str],
    ) -> list[dict[str, object]]: ...


class AuditClient(Protocol):
    def audit_batch(
        self,
        suggestions: list[dict[str, object]],
    ) -> list[dict[str, object]]: ...


@dataclass(frozen=True)
class ProofreadSummary:
    final_cache: Path
    suggestions_jsonl: Path
    audit_jsonl: Path
    summary_json: Path
    reviewed_rows: int
    reviewed_cells: int
    suggested_changes: int
    reverted_changes: int
    changed_rows: int
    changed_cells: int
    elapsed_seconds: float


_LEGACY_SCENE = re.compile(r"^dialogue:\s*spoken game line in scene ([\w.-]+),\s", re.I)
_NUMBERED_SCENE = re.compile(r"\.\s+([a-z]+\d+[a-z]+)\s+[^|\n]+\. Neighbors only, not to translate: (.+)$", re.I)


def _numbered_turn(row, kind):
    """Accept an explicit scene and signed neighbour list, never a key prefix alone."""
    match = _NUMBERED_SCENE.search(kind)
    if not match or not is_spoken_turn(row):
        return None
    sequence = re.fullmatch(re.escape(match[1]) + r"(\d+)", str(row.get("id") or ""))
    if not sequence:
        return None
    turns = {}
    for part in match[2].split(" | "):
        marker, _, text = part.partition(": ")
        if marker in turns or not re.fullmatch(r"[+-][1-9]\d*", marker) or not text:
            return None
        turns[marker] = text
    return match[1], int(sequence[1]), turns


def _turn_agrees(context, direction, other):
    supplied = context.get(direction)
    text = supplied.get("text") if isinstance(supplied, dict) else supplied
    return not text or text == (other.get("translation_source") or other["cn"])


def _attach_dialogue_evidence(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    # Group only declared scenes; the legacy format already carries longer source-side context.
    groups = {}
    contexts = {}
    spoken = set()
    numbered = {}
    for index, row in enumerate(rows):
        context, kind = purpose_fields(row)
        legacy = _LEGACY_SCENE.match(kind)
        scene = context.get("scene") or (legacy and legacy[1])
        if "neighbors only, not to translate:" in kind.lower() and is_spoken_turn(row):
            turn = _numbered_turn(row, kind)
            if not turn or (scene and str(scene) != turn[0]):
                continue
            numbered[index] = turn
            scene = turn[0]
        if not known_label(scene) or not requires_narrative_review(row) or should_use_template(row):
            continue
        contexts[index] = context
        if is_spoken_turn(row) and (not legacy or legacy[1] == scene):
            spoken.add(index)
        key = (str(row.get("source_file") or ""), str(row.get("sheet") or ""), str(scene),
               index in numbered or not context.get("scene"))
        groups.setdefault(key, []).append(index)
    result = [dict(row) for row in rows]
    for (file, sheet, scene, legacy), indices in groups.items():
        indices.sort(key=lambda index: (int(rows[index].get("row") or index), index))
        positions = Counter(rows[i].get("row") for i in indices)
        neighbors = {}
        complete = bool(not legacy and file and sheet and type(rows[indices[0]].get("row")) is int
                        and not contexts[indices[0]].get("previous_turn")
                        and not contexts[indices[-1]].get("next_turn"))
        for left, right in zip(indices, indices[1:]):
            a, b = rows[left].get("row"), rows[right].get("row")
            if left in numbered or right in numbered:
                if left not in numbered or right not in numbered:
                    continue
                _, seq, previous = numbered[left]
                _, following, current = numbered[right]
                if (following != seq + 1 or previous.get("+1") != rows[right].get("cn")
                        or current.get("-1") != rows[left].get("cn")):
                    continue
            linked = (type(a) is int and type(b) is int and b == a + 1 and positions[a] == positions[b] == 1
                      and _turn_agrees(contexts[left], "next_turn", rows[right])
                      and _turn_agrees(contexts[right], "previous_turn", rows[left]))
            complete = complete and linked
            if file and sheet and left in spoken and right in spoken and linked:
                neighbors.setdefault(left, {})["after"] = right
                neighbors.setdefault(right, {})["before"] = left
        for position, index in enumerate(indices):
            adjacent = neighbors.get(index, {})
            if index in numbered and not adjacent:
                continue
            if legacy:
                selected = sorted([index, *adjacent.values()], key=lambda i: rows[i].get("row") or 0)
            else:
                selected = indices if len(indices) <= 48 else indices[max(0, position - 8):position + 9]
            context = contexts[index]
            turns = []
            for item in selected:
                turn = {field: rows[item].get(field) for field in (
                    "key", "id", "row", "cn", "translation_source", "reference_en", "translations"
                )}
                if item in spoken:
                    turn["speaker"] = contexts[item].get("speaker") or "unknown"
                turns.append(turn)
            result[index]["dialogue_evidence"] = {
                **({"adjacent": {side: selected.index(i) for side, i in adjacent.items()}} if adjacent else {}),
                "scene": scene, "complete_scene": complete and len(selected) == len(indices),
                "speaker": context.get("speaker", "unknown"),
                "addressee": context.get("addressee", "unknown"),
                "turns": turns,
            }
    return result


def _review_signature(row: dict[str, Any], target_langs: list[str]) -> str:
    raw = json.dumps(
        {
            "cn": row.get("cn", ""),
            "translation_source": row.get("translation_source", row.get("cn", "")),
            "source_mode": row.get("source_mode", "cn"),
            "reference_en": row.get("reference_en", ""),
            "reference_en_status": row.get("reference_en_status", "not_requested"),
            "context": source_context(row),
            **({"narrative_review_version": 2} if row.get("narrative_review_required")
               or requires_narrative_review(row) else {}),
            "dialogue_evidence": row.get("dialogue_evidence") or {},
            "risk_flags": row.get("risk_flags") or [],
            "tokens": row.get("tokens") or [],
            "term_hits": row.get("term_hits") or [],
            "seed_origin": row.get("seed_origin", ""),
            "translations": {
                lang: (row.get("translations") or {}).get(lang, "") for lang in target_langs
            },
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _language_evidence(evidence: object, lang: str) -> dict:
    if not isinstance(evidence, dict):
        return {}
    return {**evidence, "turns": [
        {**turn, "translations": {lang: (turn.get("translations") or {}).get(lang, "")}}
        for turn in evidence.get("turns", [])
    ]}


def _target_neighbors(evidence: dict, lang: str) -> dict:
    """Only contiguous, unambiguous spoken turns in the selected language, never source labels."""
    speaker = evidence.get("speaker") or "unknown"
    window = {}
    for side, position in evidence.get("adjacent", {}).items():
        turn = evidence["turns"][position]
        text = (turn.get("translations") or {}).get(lang)
        if not isinstance(text, str) or not text.strip():
            continue
        relation = "unknown"
        if known_label(speaker) and known_label(turn.get("speaker")):
            relation = "same" if turn["speaker"] == speaker else "other"
        window[side] = {"text": text, "speaker": relation}
    return window


def _language_context(value: Any, lang: str, *, english_reference: bool = False) -> Any:
    def project(node: Any) -> Any:
        if isinstance(node, list):
            return [project(item) for item in node]
        if isinstance(node, dict):
            result = {}
            for field, item in node.items():
                if field in ('editorial_hint', 'screen_evidence', 'ui_layouts', 'project_rules', 'name_word_limits') and (
                        not isinstance(item, dict) or lang not in item.get('translations', {})):
                    continue
                if (field in ('translations', 'accepted_variants') and isinstance(item, dict)
                        and all(str(key).lower() in SUPPORTED_TRANSLATION_LANGUAGES for key in item)):
                    wanted = {lang, 'EN'} if english_reference and field == 'translations' else {lang}
                    result[field] = {key: text for key, text in item.items() if str(key).upper() in wanted}
                else:
                    result[field] = project(item)
            return result
        return node

    if isinstance(value, str):
        try:
            parsed = _strict_json_loads(value)
        except (ValueError, TypeError):
            return value
        if not isinstance(parsed, (dict, list)):
            return value
        projected = project(parsed)
        return value if projected == parsed else json.dumps(projected, ensure_ascii=False, sort_keys=True)
    return project(value)


def _language_review_row(row: dict[str, Any], lang: str) -> dict[str, Any]:
    current = (row.get('translations') or {}).get(lang, '')
    hints = narrative_repair_hints(row, lang, current) if row.get('narrative_review_required') else []
    return {**row, 'translations': {lang: current},
            **({'confirmed_defect_hints': hints} if hints else {}),
            'context': _language_context(row.get('context') or '', lang),
            'term_hits': _language_context(row.get('term_hits') or [], lang, english_reference=True),
            'dialogue_evidence': _language_evidence(row.get('dialogue_evidence'), lang)}


def _review_item_key(row: dict[str, Any], lang: str) -> str:
    projected = _language_review_row(row, lang)
    projected['tokens'] = row.get('tokens') or row.get('protected_tokens') or []
    return _review_signature(projected, [lang])


def _review_row(row: dict[str, Any], review_key: str, target_langs: list[str]) -> dict[str, object]:
    return {
        "review_key": review_key,
        "cn": str(row.get("cn") or ""),
        "translation_source": str(row.get("translation_source") or row.get("cn") or ""),
        "source_mode": str(row.get("source_mode") or "cn"),
        "reference_en": str(row.get("reference_en") or ""),
        "reference_en_status": str(row.get("reference_en_status") or "not_requested"),
        "context": source_context(row),
        "dialogue_evidence": row.get("dialogue_evidence") or {},
        "risk_flags": row.get("risk_flags") or [],
        "protected_tokens": row.get("tokens") or [],
        "term_hits": row.get("term_hits") or [],
        "seed_origin": row.get("seed_origin") or "",
        "name_semantic_check_required": requires_name_semantic_check(row),
        **({"narrative_review_required": True} if requires_narrative_review(row) else {}),
        "translations": {
            lang: str((row.get("translations") or {}).get(lang) or "") for lang in target_langs
        },
    }


def _segment_review_row(row: dict, review_key: str, slots: dict, target_langs: list[str]) -> dict:
    source_slot = slots[target_langs[0]].source
    term_hits = [
        hit
        for hit in (row.get("term_hits") or [])
        if isinstance(hit, dict)
        and str(hit.get("source") or hit.get("CN") or hit.get("term") or "")
        in source_slot
    ]
    context = source_context(row)
    slot_context = {**context, 'segment_source_context': slots[target_langs[0]].source_context} if isinstance(context, dict) else slots[target_langs[0]].source_context
    slot_name_check = requires_name_semantic_check({**row, 'cn': source_slot, 'term_hits': term_hits})
    return {
        "review_key": review_key,
        "cn": source_slot,
        "translation_source": source_slot,
        "source_mode": "cn",
        "reference_en": "",
        "reference_en_status": "not_requested",
        "context": slot_context,
        "seed_origin": row.get('seed_origin') or '',
        "name_semantic_check_required": slot_name_check,
        **({"narrative_review_required": True} if requires_narrative_review(row) else {}),
        "risk_flags": row.get("risk_flags") or [],
        "protected_tokens": [],
        "term_hits": term_hits,
        "translations": {lang: slots[lang].target for lang in target_langs},
    }


def _is_high_risk_review_row(row: dict[str, object]) -> bool:
    return bool(focus_reasons(row))


def _select_sampled_rows(rows: list[dict[str, object]]) -> list[dict[str, object]]:
    high_risk, low_risk = [], []
    for row in rows:
        (high_risk if _is_high_risk_review_row(row) else low_risk).append(row)
    sample_count = max(1, (len(low_risk) + 9) // 10) if low_risk else 0
    sampled_low = sorted(low_risk, key=lambda row: str(row["review_key"]))[:sample_count]
    selected = {str(row["review_key"]) for row in [*high_risk, *sampled_low]}
    return [row for row in rows if str(row["review_key"]) in selected]


def _preserves_protected_tokens(before: str, after: str, tokens: object) -> bool:
    if not isinstance(tokens, list):
        return True
    from utils.large_text_multilingual_gate import _protected_text_parts, protected_token_counts, protected_tokens
    if not _protected_text_parts(before)[0]:
        return all(before.count(str(token)) == after.count(str(token)) for token in tokens if str(token))
    normalized = protected_tokens({'cn': before, 'tokens': tokens})
    return protected_token_counts(before, normalized) == protected_token_counts(
        after, normalized, reference=before)


def _validate_selected_tokens(row: dict, selected: str) -> None:
    source = str(row.get("cn") or row.get("translation_source") or "")
    if source and not _preserves_protected_tokens(source, selected, row.get("protected_tokens") or []):
        raise ValueError("selected text must preserve the source placeholders and literal formatting tokens")


def _batch_checkpoint(path: Path, version: str, rows: list[dict[str, Any]]) -> Path:
    raw = json.dumps(
        {"version": version, "rows": rows},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return path / f"{hashlib.sha256(raw.encode('utf-8')).hexdigest()[:20]}.jsonl"


def _client_checkpoint_identity(client: object) -> str:
    return str(
        getattr(
            client,
            "checkpoint_identity",
            f"{type(client).__module__}.{type(client).__qualname__}",
        )
    )


def _pid_is_running(pid: int) -> bool:
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel.GetExitCodeProcess.restype = wintypes.BOOL
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.CloseHandle.restype = wintypes.BOOL
        # Windows os.kill is not a read-only process probe. Query without signaling.
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return ctypes.get_last_error() == 5
        try:
            code = wintypes.DWORD()
            if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)):
                return True
            return code.value == 259
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _acquire_proofread_lock(proof_dir: Path) -> Path:
    lock_path = proof_dir / "proofread.lock"
    payload = json.dumps({"pid": os.getpid(), "started_at": time.time()})
    for _ in range(2):
        try:
            descriptor = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                existing = json.loads(lock_path.read_text(encoding="utf-8"))
                existing_pid = int(existing.get("pid") or 0)
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                existing_pid = 0
            if _pid_is_running(existing_pid):
                raise RuntimeError(
                    f"deep proofreading is already running under pid {existing_pid}"
                )
            lock_path.unlink(missing_ok=True)
            continue
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(payload)
        return lock_path
    raise RuntimeError("could not acquire deep proofreading lock")


def _release_proofread_lock(lock_path: Path) -> None:
    try:
        existing = json.loads(lock_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return
    if int(existing.get("pid") or 0) == os.getpid():
        lock_path.unlink(missing_ok=True)


def _position_key(parent: dict, lang: str, review_key: str, projected: str, parent_keys: dict) -> str:
    signature, _, index = review_key.partition(':segment:')
    location = [parent.get(k) for k in ('source_file', 'sheet', 'row', 'key', 'id')]
    if not any(location):
        return projected
    # A sibling-language edit must not invalidate this language, but a change
    # elsewhere in the same structured target can change a fragment's meaning.
    whole = projected
    if index:
        if (signature, lang) not in parent_keys:
            parent_keys[signature, lang] = _review_item_key(_review_row(parent, signature, [lang]), lang)
        whole = parent_keys[signature, lang]
    return 'pos1:' + _batch_checkpoint(Path('.'), 'located-cell-v1', [
        dict(location=location, whole=whole, segment=index, projected=projected)
    ]).stem


def _checkpoint_slot(cache_key: str, review_key: str, lang: str) -> tuple[str, str, str]:
    # Older projections contain no location. They require the exact original key.
    return cache_key, lang, review_key.partition(':segment:')[2] if cache_key.startswith('pos1:') else review_key


def _load_review_item_checkpoints(
    checkpoint_dir: Path,
    target_langs: list[str],
) -> dict[tuple[str, str, str], dict[str, Any]]:
    reusable: dict[tuple[str, str, str], dict[str, Any]] = {}
    conflicts: set[tuple[str, str, str]] = set()
    allowed_langs = set(target_langs)
    for checkpoint in sorted(checkpoint_dir.glob("*.jsonl")):
        try:
            rows = _read_jsonl(checkpoint)
        except (OSError, ValueError, json.JSONDecodeError):
            continue
        for row in rows:
            review_key = str(row.get("review_key") or "")
            lang = str(row.get("lang") or "").upper()
            if not review_key or lang not in allowed_langs:
                continue
            try:
                normalized = _validate_suggestions(
                    [{"review_key": review_key}],
                    [row],
                    [lang],
                )[0]
            except ValueError:
                continue
            cache_key = str(row.get('cache_key') or review_key)
            normalized.update(review_key=cache_key, cache_key=cache_key)
            item_key = _checkpoint_slot(cache_key, review_key, lang)
            previous = reusable.get(item_key)
            if previous is not None and previous != normalized:
                conflicts.add(item_key)
                continue
            reusable[item_key] = normalized
    for item_key in conflicts:
        reusable.pop(item_key, None)
    return reusable


def _audit_item_key(fix: dict[str, Any]) -> str:
    payload = {key: value for key, value in fix.items() if key not in {'review_key', 'cache_key'}}
    return _batch_checkpoint(Path('.'), 'audit-cell-v1', [payload]).stem


def _rekey_audit(row: dict[str, Any], review_key: str) -> dict[str, Any]:
    result = {**row, 'review_key': review_key}
    for field in ('independent_target_reading', 'rejected_model_decision'):
        if isinstance(result.get(field), dict) and 'review_key' in result[field]:
            result[field] = {**result[field], 'review_key': review_key}
    return result


def _index_audit_checkpoints(checkpoint_dir: Path) -> dict[tuple[str, str, str], list[dict]]:
    indexed: dict[tuple[str, str, str], list[dict]] = {}
    for checkpoint in sorted(checkpoint_dir.glob('*.jsonl')):
        try:
            records = _read_jsonl(checkpoint)
        except (OSError, ValueError, json.JSONDecodeError):
            continue
        for record in records:
            key = str(record.get('cache_key') or '')
            review_key = str(record.get('review_key') or '')
            lang = str(record.get('lang') or '').upper()
            if key and review_key and lang:
                indexed.setdefault(_checkpoint_slot(key, review_key, lang), []).append(record)
    return indexed


def _complete_saved_audit(record: dict, normalized: dict) -> bool:
    # Saved receipts, unlike live ACCEPT replies, must already contain the final text.
    if (record.get('audit_tier', 'independent') != 'independent'
            or record.get('final') != normalized['final'] or not isinstance(record.get('reason'), str)
            or not record['reason'].strip()):
        return False
    for field in ('independent_target_reading', 'rejected_model_decision'):
        if field not in record:
            continue
        evidence = record[field]
        if (not isinstance(evidence, dict) or evidence.get('review_key') != record['review_key']
                or str(evidence.get('lang', '')).upper() != normalized['lang']):
            return False
    return True


def _load_audit_item_checkpoints(
    checkpoint_dir: Path, fixes: list[dict[str, Any]], *, indexed=None, cache_keys=None,
) -> dict[tuple[str, str], dict[str, Any]]:
    indexed = _index_audit_checkpoints(checkpoint_dir) if indexed is None else indexed
    reusable: dict[tuple[str, str], dict[str, Any]] = {}
    for fix in fixes:
        cell = (fix['review_key'], fix['lang'])
        legacy_key = _audit_item_key(fix)
        key = cache_keys[cell] if cache_keys else legacy_key
        records = indexed.get(_checkpoint_slot(key, *cell), [])
        if key != legacy_key:
            records = records + indexed.get(_checkpoint_slot(legacy_key, *cell), [])
        for record in records:
            candidate = _rekey_audit(record, cell[0])
            try:
                normalized = _validate_audit([fix], [candidate])[cell]
            except ValueError:
                continue
            if not _complete_saved_audit(record, normalized):
                continue
            if cell in reusable and reusable[cell] != normalized:
                del reusable[cell]
                break
            reusable[cell] = normalized
    return reusable


def _validate_suggestions(
    request_rows: list[dict[str, object]],
    suggestions: list[dict[str, object]],
    target_langs: list[str],
) -> list[dict[str, Any]]:
    trusted_by_key = {str(row["review_key"]): row for row in request_rows}
    current_by_cell = {
        (str(row["review_key"]), lang): str(
            ((row.get("translations") or {}).get(lang) or "")
        )
        for row in request_rows
        for lang in target_langs
    }
    expected = {
        (str(row["review_key"]), lang) for row in request_rows for lang in target_langs
    }
    actual = {
        (str(row.get("review_key") or ""), str(row.get("lang") or "").upper())
        for row in suggestions
    }
    if expected != actual or len(suggestions) != len(expected):
        raise ValueError(
            f"review coverage mismatch: missing={sorted(expected - actual)}, extras={sorted(actual - expected)}"
        )
    validated: list[dict[str, Any]] = []
    for row in suggestions:
        from utils.review_findings import unresolved_review_detail
        unresolved = unresolved_review_detail(row)
        if unresolved:
            raise ValueError(unresolved)
        status = str(row.get("status") or "").upper()
        if status not in {"KEEP", "FIX"}:
            raise ValueError(f"invalid review status: {status}")
        if row.get('suggested') is not None and not isinstance(row['suggested'], str):
            raise ValueError('review suggestion must be text, not context references or objects')
        suggested = str(row.get("suggested") or "")
        if not suggested.strip():
            cell = (str(row["review_key"]), str(row["lang"]).upper())
            if status == "KEEP":
                suggested = current_by_cell.get(cell, "")
            if not suggested.strip():
                raise ValueError("review suggestion cannot be blank")
        current = current_by_cell.get((str(row["review_key"]), str(row["lang"]).upper()), "")
        if status == "KEEP" and current and suggested != current:
            raise ValueError("KEEP must preserve the current target exactly; use FIX for a change")
        from utils.structured_text_template import json_structure_issues
        from utils.xlsx_translation_writeback import cell_text_issues
        if storage := cell_text_issues(suggested):
            raise ValueError(f'review suggestion storage integrity failed: {storage}')
        trusted = trusted_by_key[str(row['review_key'])]
        source = str(trusted.get('cn') or '')
        # Checkpoint indexing has no source; cached results are revalidated against the real row.
        if "cn" in trusted and wire_markers_changed(source, suggested):
            raise ValueError('review suggestion changed relay context markers')
        integrity = json_structure_issues(source, suggested)
        if integrity:
            raise ValueError(f"review suggestion JSON integrity failed: {integrity}")
        _validate_selected_tokens(trusted, suggested)
        validate_review_length(trusted, row["lang"], current, suggested)
        validate_gameplay(trusted, row["lang"], suggested)
        validated.append(
            {
                "review_key": str(row["review_key"]),
                "lang": str(row["lang"]).upper(),
                "status": status,
                "suggested": suggested,
                "reason": str(row.get("reason") or ""),
                "owner": str(row.get("owner") or "api"),
            }
        )
    return validated


def _requires_semantic_check(row: dict) -> bool:
    return (bool(row.get("narrative_review_required") or row.get("dialogue_evidence")
                 or row.get("name_semantic_check_required"))
            or any("dialogue" in str(flag).lower() or "idiom" in str(flag).lower()
                   for flag in row.get("risk_flags") or []))


def _validate_semantic_evidence(fix: dict, row: dict, selected: str, decision: str) -> None:
    # Old controllers could emit their own REVERT as if the auditor had picked it.
    # A genuine follow-up may also retain the rejected decision for traceability.
    if str(row.get("reason") or "").startswith("Known semantic regression blocked:"):
        raise ValueError("automatic regression fallback is not an independent audit")
    if "rejected_model_decision" in row:
        reading = row.get("independent_target_reading")
        rejected = row["rejected_model_decision"]
        if (not fix.get("semantic_check_required") or selected != fix.get("current")
                or not isinstance(rejected, dict) or not isinstance(reading, dict)
                or any(item.get("review_key") != fix["review_key"]
                       or str(item.get("lang", "")).upper() != fix["lang"] for item in (reading, rejected))
                or reading.get("text") != selected or any(
                    not isinstance(reading.get(k), str) or not reading[k].strip()
                    for k in ("meaning", "predicate_object", "tone"))):
            raise ValueError("rejected model decision requires an independent rereading of the selected text")
    check = row.get("semantic_check")
    if fix.get("narrative_review_required") or (fix.get("semantic_check_required") and decision in {"ACCEPT", "REVISE"}):
        if not isinstance(check, dict) or any(
            not isinstance(check.get(field), str) or not check[field].strip()
            for field in ("source_meaning", "final_meaning")
        ) or any(check.get(field) is not True for field in (
            "meaning_preserved", "roles_preserved", "tone_preserved"
        )):
            raise ValueError("dialogue semantic evidence missing or contradicts accepted change")
    if fix.get('name_semantic_check_required'):
        if not isinstance(check, dict) or check.get('target_text') != selected or any(
            not isinstance(check.get(field), str) or not check[field].strip()
            for field in ('source_meaning', 'final_meaning')
        ) or any(check.get(field) is not True for field in (
            'meaning_preserved', 'roles_preserved', 'tone_preserved',
            'head_and_modifiers_preserved', 'no_invented_entities', 'natural_target'
        )):
            raise ValueError('name semantic evidence missing or contradicts selected final')
        reading = row.get('independent_target_reading')
        if not isinstance(reading, dict) or reading.get('text') != selected or any(
            not isinstance(reading.get(field), str) or not reading[field].strip()
            for field in ('meaning', 'predicate_object', 'tone')
        ):
            raise ValueError('name semantic reading must be bound to the selected final text')
    if fix.get("narrative_review_required"):
        _validate_narrative_selection(fix, row, selected, decision)


def _validate_audit(
    fixes: list[dict[str, Any]],
    decisions: list[dict[str, object]],
) -> dict[tuple[str, str], dict[str, Any]]:
    expected = {(row["review_key"], row["lang"]) for row in fixes}
    actual = {
        (str(row.get("review_key") or ""), str(row.get("lang") or "").upper())
        for row in decisions
    }
    if expected != actual or len(decisions) != len(expected):
        raise ValueError(
            f"audit coverage mismatch: missing={sorted(expected - actual)}, extras={sorted(actual - expected)}"
        )
    result: dict[tuple[str, str], dict[str, Any]] = {}
    trusted_fixes = {(row["review_key"], row["lang"]): row for row in fixes}
    for row in decisions:
        from utils.review_findings import unresolved_review_detail
        unresolved = unresolved_review_detail(row)
        if unresolved:
            raise ValueError(unresolved)
        decision = str(row.get("decision") or "").upper()
        if decision not in {"ACCEPT", "REVERT", "REVISE"}:
            raise ValueError(f"invalid audit decision: {decision}")
        if row.get('final') is not None and not isinstance(row['final'], str):
            raise ValueError('audit final must be text, not context references or objects')
        fix = trusted_fixes[(str(row["review_key"]), str(row["lang"]).upper())]
        current = fix.get("current", fix.get("original"))
        proposed = current if fix.get("status") == "KEEP" else fix.get("suggested")
        # An ACCEPT is a pointer, not another translation. Validate legacy echoes too.
        selected = current if decision == "REVERT" else row.get("final")
        if decision == "ACCEPT" and selected is None:
            selected = proposed
        if not isinstance(selected, str) or not selected.strip():
            raise ValueError(f"audit {decision} requires a nonblank selected text")
        from utils.structured_text_template import json_structure_issues
        from utils.xlsx_translation_writeback import cell_text_issues
        if storage := cell_text_issues(selected):
            raise ValueError(f'audit final storage integrity failed: {storage}')
        source = str(fix.get('cn') or '')
        if wire_markers_changed(source, selected):
            raise ValueError('audit final changed relay context markers')
        integrity = json_structure_issues(source, selected)
        if integrity:
            raise ValueError(f"audit {decision} JSON integrity failed: {integrity}")
        _validate_selected_tokens(fix, selected)
        validate_review_length(fix, row["lang"], current, selected)
        if fix.get('status') == 'KEEP' and decision == 'REVERT':
            raise ValueError('A KEEP audit must ACCEPT the current target or REVISE it; REVERT is unresolved')
        if is_fixed_glossary_seed(fix) and selected != str(fix.get('current') or ''):
            raise ValueError('glossary_semantic_conflict: do not silently change or restore an exact glossary seed. '
                             'For style-only edits, audit the current term; for a meaning defect, report '
                             'unresolved_issues, resolve the actual glossary, and recheck the affected scope '
                             'in a new task directory when the source snapshot changes.')
        from utils.semantic_regression import known_semantic_regressions

        if known_semantic_regressions(fix, str(row["lang"]), selected):
            raise ValueError("known semantic regression in accepted audit final")
        if fix.get("source_mode") != "en":
            from utils.quantity_guard import quantity_issues
            from utils.semantic_constraints import is_text_fragment, semantic_constraint_issues
            language = str(row["lang"]).lower().replace("_", "-").split("-")[0]
            defects = semantic_constraint_issues(source, selected, language, partial=is_text_fragment(fix))
            defects.extend(quantity_issues(source, selected, language))
            if defects:
                raise ValueError(f"decision changes a gameplay condition: {defects}")
        check = row.get("semantic_check")
        _validate_semantic_evidence(fix, row, selected, decision)
        if decision == "ACCEPT" and selected != proposed:
            raise ValueError("ACCEPT must preserve the suggestion verbatim; changed wording needs REVISE")
        normalized = {
            "review_key": str(row["review_key"]),
            "lang": str(row["lang"]).upper(),
            "decision": decision,
            "final": selected,
            "reason": str(row.get("reason") or ""),
            **({"semantic_check": check} if isinstance(check, dict) else {}),
            **({"narrative_check": row["narrative_check"]} if fix.get("narrative_review_required") else {}),
            **({"independent_target_reading": row["independent_target_reading"]}
               if isinstance(row.get("independent_target_reading"), dict) else {}),
            **({"rejected_model_decision": row["rejected_model_decision"]}
               if isinstance(row.get("rejected_model_decision"), dict) else {}),
        }
        result[(normalized["review_key"], normalized["lang"])] = normalized
    return result


def _audit_receipt(fix: dict, decision: dict) -> dict:
    # A compact ACCEPT may omit the selected text, but a persisted independent
    # verdict needs a concrete reason, just like a recovered checkpoint.
    result = _validate_audit([fix], [decision])[(fix["review_key"], fix["lang"])]
    if not isinstance(decision.get("reason"), str) or not decision["reason"].strip():
        raise ValueError("independent audit requires a reason")
    return result


def _retry_validated_cells(
    batch: list[dict[str, Any]],
    request: Callable[[list[dict[str, Any]]], list[dict[str, Any]]],
    validate: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]],
    checkpoint: Path,
    cache_keys: dict[tuple[str, str], str],
    *, phase: str = 'review', max_attempts: int = 3, runtime=None,
) -> list[dict[str, Any]]:
    """Checkpoint sound cells immediately; retry only unresolved input cells."""
    def cell(row):
        return str(row.get('review_key') or ''), str(row.get('lang') or '').upper()

    trusted = {cell(row): row for row in batch}
    if len(trusted) != len(batch):
        raise ValueError(f'{phase} coverage mismatch: duplicate input cells')
    accepted: dict[tuple[str, str], dict[str, Any]] = {}
    feedback: dict[tuple[str, str], str] = {}
    blocked: set[tuple[str, str]] = set()
    for attempt in range(max_attempts):
        previous_feedback = feedback
        pending = {key: row for key, row in trusted.items() if key not in accepted and key not in blocked}
        if not pending:
            break
        wire_rows = [{**row, **({'validation_feedback': feedback[key]} if key in feedback else {})}
                     for key, row in pending.items()]
        try:
            response = request(wire_rows)
            if not isinstance(response, list):
                raise ValueError(f'{phase} coverage mismatch: response must be an array of cell objects')
            bound = [row for row in response if isinstance(row, dict) and cell(row) in pending]
            counts = Counter(cell(row) for row in bound)
            if len(bound) != len(response) and all(counts[k] == 1 for k in pending):
                # There is no identifiable failed cell to retry. Fail closed
                # without resending the entire batch or inventing an owner.
                break
        except RequestBudgetExceeded as exc:
            blocked.update(exc.cells or pending.keys())
            feedback.update({key: str(exc) for key in blocked})
            continue
        except ResponseTooLarge:
            if len(wire_rows) <= 1 or attempt + 1 >= max_attempts:
                raise
            midpoint = len(wire_rows) // 2
            for suffix, child in (('left', wire_rows[:midpoint]), ('right', wire_rows[midpoint:])):
                values = _retry_validated_cells(child, request, validate,
                    checkpoint.with_name(checkpoint.stem + '.' + suffix + '.jsonl'), cache_keys,
                    phase=phase, max_attempts=max_attempts - attempt - 1, runtime=runtime)
                accepted.update({cell(row): row for row in values})
            _write_jsonl(checkpoint, [{**row, 'cache_key': cache_keys[key]} for key, row in accepted.items()])
            if not blocked:
                return [accepted[key] for key in trusted]
            break
        except IncompletePhase:
            raise
        except ValueError as exc:
            feedback = {key: str(exc) for key in pending}
        else:
            by_cell = {cell(row): row for row in bound}
            feedback = {}
            for key, row in pending.items():
                if counts[key] != 1:
                    feedback[key] = f'{phase} coverage mismatch: expected exactly one result for {key}, got {counts[key]}'
                    continue
                try:
                    normalized = validate(row, by_cell[key])
                    # Locked glossary proposals still go to the auditor, who must
                    # retain the bound term or flag a conflict, never publish the FIX.
                    if phase != "review" or not is_fixed_glossary_seed(row):
                        validate_new_expansion(row, normalized, phase)
                    accepted[key] = normalized
                except ValueError as exc:
                    feedback[key] = str(exc)
            if accepted:
                _write_jsonl(checkpoint, [{**row, 'cache_key': cache_keys[key]} for key, row in accepted.items()])
            if not feedback and not blocked:
                return [accepted[key] for key in trusted]
        if runtime:
            runtime.note_validation(phase, feedback)
        if feedback == previous_feedback:
            break
    raise ValueError(f'{phase} coverage mismatch: cell validation failed after {attempt + 1} attempts: '
                     f'{feedback}; exhausted={sorted(blocked)}')


def _validate_narrative_selection(fix: dict, row: dict, selected: str, decision: str) -> None:
    reading = row.get("independent_target_reading")
    verdict = row.get("narrative_check")
    if (not isinstance(reading, dict) or reading.get("text") != selected
            or str(reading.get("review_key")) != str(fix["review_key"])
            or reading.get("lang") != fix["lang"]
            or not all(isinstance(reading.get(k), str) and reading[k].strip()
                       for k in ("meaning", "predicate_object", "tone", "speech_act", "referents", "fluency_reason"))
            or reading.get("fluency") not in ("natural", "concrete_issue")
            or reading.get("referent_status") not in ("clear", "ambiguous")):
        raise ValueError("narrative blind reading missing or not bound to selected final text")
    semantic = row.get("semantic_check")
    if (not isinstance(semantic, dict) or semantic.get("target_text") != selected
            or not all(isinstance(semantic.get(k), str) and semantic[k].strip()
                       for k in ("source_meaning", "final_meaning"))
            or any(semantic.get(k) is not True for k in ("meaning_preserved", "roles_preserved", "tone_preserved"))):
        raise ValueError("narrative semantic evidence missing or not bound to selected final text")
    if (not isinstance(verdict, dict) or verdict.get("target_text") != selected
            or any(verdict.get(k) is not True for k in ("speech_act_preserved", "no_new_ambiguity", "natural_target"))):
        raise ValueError("narrative audit unresolved: check commitment, referents and naturalness")
    if fix.get("target_neighbors"):
        if (reading.get("target_neighbors") != fix["target_neighbors"]
                or not isinstance(reading.get("reader_effect"), str) or not reading["reader_effect"].strip()):
            raise ValueError("dialogue effect must be read with the selected language's adjacent turns")
        if (verdict.get("interaction_preserved") is not True
                or not isinstance(verdict.get("interaction_reason"), str) or not verdict["interaction_reason"].strip()):
            raise ValueError("dialogue interaction unresolved: compare the intended effect with the target reading")
    if reading["fluency"] == "concrete_issue" and not (
        isinstance(verdict.get("fluency_override_reason"), str) and verdict["fluency_override_reason"].strip()
    ):
        raise ValueError("narrative blind reading found a concrete fluency issue")
    if reading["referent_status"] == "ambiguous" and not (
        isinstance(verdict.get("referent_override_reason"), str) and verdict["referent_override_reason"].strip()
    ):
        raise ValueError("narrative blind reading found unresolved referent ambiguity")
    if decision == "ACCEPT" and selected != fix.get("suggested"):
        raise ValueError("narrative ACCEPT must preserve the suggestion; changed wording needs REVISE")
    if selected != fix.get("current") and not (
        isinstance(verdict.get("change_reason"), str) and verdict["change_reason"].strip()
    ):
        raise ValueError("narrative change requires a concrete defect in the original")


VALID_AUDIT_POLICIES = ("all", "risk_tiered")
_NUMERIC_OR_SYMBOL_RISK_RE = re.compile(r"(?:\d|%|％|\{[^{}]*\}|<[^>]+>)")
_NARRATIVE_CONTEXT_RE = re.compile(
    r"(?<![a-z])(?:dialogue|story|narration|narrative|cutscene|scene|announcement)(?![a-z])"
    r"|对白|台词|剧情|旁白|心声|公告", re.I
)


def _has_narrative_context(context: object) -> bool:
    fields, purpose = purpose_fields({"context": context})
    return (
        any(fields.get(key) for key in ("scene", "speaker", "addressee", "dialogue_type"))
        or bool(_NARRATIVE_CONTEXT_RE.search(split_purpose(purpose)[0]))
    )


def _requires_independent_audit(
    fix: dict[str, Any],
    *,
    low_risk_sample_rate: float = 0.10,
) -> tuple[bool, str]:
    """Classify whether a reviewed cell requires independent LLM audit under risk_tiered policy."""
    if str(fix.get("status") or "").upper() != "KEEP":
        return True, "reviewer_fix"
    if fix.get("unresolved_issues"):
        return True, "unresolved_issues"
    if fix.get("semantic_check_required") or fix.get("name_semantic_check_required"):
        return True, "semantic_check_required"
    if str(fix.get("seed_origin") or "") == "glossary_exact":
        return True, "glossary_exact"
    if str(fix.get("source_mode") or "cn") != "cn":
        return True, "multi_source"
    if fix.get("risk_flags") or any(purpose_fields(fix)[0].get(k) for k in ("editorial_hint", "screen_evidence", "project_rules")):
        return True, "risk_flags"
    if fix.get("term_hits"):
        return True, "term_hits"
    if fix.get("protected_tokens"):
        return True, "protected_tokens"
    review_key = str(fix.get("review_key") or "")
    context = fix.get("context")
    if ":segment:" in review_key or (isinstance(context, dict) and "whole_cell_proposed" in context):
        return True, "structured_segment"
    evidence = fix.get("dialogue_evidence")
    if isinstance(evidence, dict) and any(evidence.values()):
        return True, "dialogue_evidence"
    source = str(fix.get("cn") or "")
    current = str(fix.get("current") or "")
    if _NUMERIC_OR_SYMBOL_RISK_RE.search(source) or _NUMERIC_OR_SYMBOL_RISK_RE.search(current):
        return True, "numeric_or_markup"
    if _has_narrative_context(context):
        return True, "narrative_or_announcement"
    if action_risk(source):
        return True, "action_or_negation"
    if gameplay_facts(source) or copy_role(fix) in {"rule", "commerce", "counter", "notice"}:
        return True, "gameplay_or_entitlement"
    if len(source) > 80 or len(current) > 180 or any(
        separator in text for separator in ("\n", "\r", r"\n") for text in (source, current)
    ):
        return True, "long_or_multiline"
    if focus_reasons(fix):
        return True, "editorial_focus"
    rate = max(0.0, min(1.0, float(low_risk_sample_rate)))
    if rate > 0.0:
        bucket = hashlib.sha256(f"{review_key}:{fix.get('lang', '')}".encode("utf-8")).digest()[0] / 256.0
        if bucket < rate:
            return True, "low_risk_sample"
    return False, "auto_keep_low_risk"


def run_deep_proofread(
    manifest_path: Path,
    *,
    initial_cache: Path,
    reviewer: ReviewClient,
    auditor: AuditClient,
    batch_size: int = 60,
    workers: int = 4,
    audit_policy: str = "all",
    low_risk_audit_sample_rate: float = 0.10,
) -> ProofreadSummary:
    if audit_policy not in VALID_AUDIT_POLICIES:
        raise ValueError(f"unsupported audit_policy: {audit_policy}; expected one of {VALID_AUDIT_POLICIES}")
    overall_started = time.perf_counter()
    manifest = load_manifest(manifest_path)
    target_langs = [str(lang).upper() for lang in manifest["inputs"]["target_languages"]]
    rows = _attach_dialogue_evidence(_read_jsonl(initial_cache))
    signatures = [_review_signature(row, target_langs) for row in rows]
    representatives: dict[str, dict[str, Any]] = {}
    for row, signature in zip(rows, signatures, strict=True):
        representatives.setdefault(signature, row)
    source_review_rows = [
        _review_row(row, signature, target_langs)
        for signature, row in representatives.items()
    ]
    sampled = manifest.get("inputs", {}).get("proofread_mode") == "sampled"
    if sampled:
        source_review_rows = _select_sampled_rows(source_review_rows)
    selected_signatures = [str(row["review_key"]) for row in source_review_rows]
    review_rows: list[dict[str, object]] = []
    structured_cells: dict[
        tuple[str, str], tuple[ParsedTemplate, list[ReviewSlot]]
    ] = {}
    structured_signatures: set[str] = set()
    for signature in selected_signatures:
        row = representatives[signature]
        if not should_use_template(row):
            review_rows.append(_review_row(row, signature, target_langs))
            continue
        per_language: dict[str, tuple[ParsedTemplate, list[ReviewSlot]]] = {}
        source_text = str(row.get("translation_source") or row.get("cn") or "")
        for lang in target_langs:
            target_text = str((row.get("translations") or {}).get(lang) or "")
            per_language[lang] = aligned_review_slots(source_text, target_text)
        slot_count = len(per_language[target_langs[0]][1])
        if not slot_count or any(len(value[1]) != slot_count for value in per_language.values()):
            raise ValueError(f"structured review slot mismatch for source row {row.get('key')}")
        structured_signatures.add(signature)
        for lang, value in per_language.items():
            structured_cells[(signature, lang)] = value
        for index in range(slot_count):
            slots = {lang: per_language[lang][1][index] for lang in target_langs}
            source_slot = slots[target_langs[0]].source
            if any(slot.source != source_slot for slot in slots.values()):
                raise ValueError(f"structured review source slot mismatch for row {row.get('key')}")
            review_key = f"{signature}:segment:{index}"
            review_rows.append(_segment_review_row(row, review_key, slots, target_langs))
    proof_dir = Path(manifest["work_dir"]) / "deep_proofread"
    proof_dir.mkdir(parents=True, exist_ok=True)
    proofread_lock = _acquire_proofread_lock(proof_dir)
    suggestions_path = proof_dir / "review_suggestions.jsonl"
    audit_path = proof_dir / "audit_decisions.jsonl"
    final_cache = proof_dir / "final_cache.jsonl"
    summary_path = proof_dir / "proofread_apply_summary.json"

    review_started = time.perf_counter()
    try:
        start_phase(manifest, "subagent_review")
        suggestions: list[dict[str, object]] = []
        review_scope = hashlib.sha256(
            f"review-v8-contextual-ui-brevity:{_client_checkpoint_identity(reviewer)}".encode("utf-8")
        ).hexdigest()[:16]
        review_checkpoint_dir = proof_dir / "review_batches" / review_scope
        review_checkpoint_dir.mkdir(parents=True, exist_ok=True)
        saved_items = _load_review_item_checkpoints(review_checkpoint_dir, target_langs)
        review_cache_keys = {}
        parent_keys = {}
        reusable: dict[tuple[str, str], dict[str, Any]] = {}
        for row in review_rows:
            for lang in target_langs:
                cell = (str(row['review_key']), lang)
                parent = representatives[cell[0].partition(':segment:')[0]]
                projected = _review_item_key(row, lang)
                key = review_cache_keys[cell] = _position_key(parent, lang, cell[0], projected, parent_keys)
                cached = saved_items.get(_checkpoint_slot(key, *cell))
                if cached is None:
                    cached = saved_items.get(_checkpoint_slot(projected, *cell))
                if cached is None and ':segment:' not in cell[0]:
                    cached = saved_items.get((cell[0], lang, cell[0]))  # Legacy plain cells.
                if cached is None:
                    continue
                try:
                    reusable[cell] = _validate_suggestions([row], [{**cached, 'review_key': cell[0]}], [lang])[0]
                except ValueError:
                    continue
        if reusable:
            _write_jsonl(review_checkpoint_dir / 'reused_items.jsonl', [
                {**row, 'cache_key': review_cache_keys[cell]} for cell, row in reusable.items()
            ])
        reused_review_cells = len(reusable)
        def review_progress():
            record_progress(manifest, 'subagent_review', total=len(review_cache_keys),
                            accepted=len(reusable), reused=reused_review_cells, started=review_started)
        review_progress()
        review_jobs: list[tuple[list[dict[str, object]], str, Path]] = []
        for lang in target_langs:
            missing = [
                _language_review_row(row, lang)
                for row in review_rows
                if (str(row["review_key"]), lang) not in reusable
            ]
            for batch in _partition_requests(missing, max_rows=batch_size, max_chars=48000, output_languages=1,
                                             stage="review"):
                checkpoint = _batch_checkpoint(
                    review_checkpoint_dir,
                    f"review-v2:{lang}",
                    batch,
                )
                review_jobs.append((batch, lang, checkpoint))

        def review_missing(
            job: tuple[list[dict[str, object]], str, Path],
        ) -> list[dict[str, Any]]:
            batch, lang, checkpoint = job
            return _retry_validated_cells(
                [{**row, 'lang': lang} for row in batch],
                lambda pending: reviewer.review_batch(pending, [lang]),
                lambda row, suggestion: _validate_suggestions([row], [suggestion], [lang])[0],
                checkpoint, review_cache_keys,
                runtime=getattr(reviewer, 'runtime', None),
            )

        # Prepare audit helpers early so multi-language runs can stream finished languages
        # directly into audit without waiting for slow sibling languages to finish review.
        trusted_rows = {str(row['review_key']): row for row in review_rows}
        audit_scope = hashlib.sha256(
            f"audit-v11-contextual-ui-brevity:{_client_checkpoint_identity(auditor)}".encode("utf-8")
        ).hexdigest()[:16]
        audit_checkpoint_dir = proof_dir / "audit_batches" / audit_scope
        audit_checkpoint_dir.mkdir(parents=True, exist_ok=True)
        audit_index = _index_audit_checkpoints(audit_checkpoint_dir)

        def plain_leaves(text: str) -> list[str]:
            return [''.join(part.value for part in parts if part.kind == 'text')
                    for parts in parse_template(text).leaves.values()]

        def build_lang_audit_plan(
            lang: str,
            lang_validated: list[dict[str, Any]],
        ) -> tuple[
            list[dict[str, Any]],
            dict[tuple[str, str], dict[str, Any]],
            list[dict[str, Any]],
            list[dict[str, object]],
            list[tuple[list[dict[str, Any]], Path]],
            dict[tuple[str, str], str],
            Counter[str],
            int,
            int,
        ]:
            suggested_cells = {(row['review_key'], row['lang']): row['suggested'] for row in lang_validated}
            whole_contexts: dict[tuple[str, str], dict[str, Any]] = {}
            for (signature, cell_lang), (template, slots) in structured_cells.items():
                if cell_lang != lang:
                    continue
                values = {slot.slot_key: suggested_cells[(f'{signature}:segment:{index}', lang)]
                          for index, slot in enumerate(slots)}
                proposed = render_reviewed_target(template, slots, values)
                whole_contexts[(signature, lang)] = {
                    'whole_cell_source': plain_leaves(str(representatives[signature].get('translation_source') or representatives[signature]['cn'])),
                    'whole_cell_proposed': plain_leaves(proposed),
                }
            lang_fixes: list[dict[str, Any]] = []
            lang_legacy_fixes: dict[tuple[str, str], dict[str, Any]] = {}
            for suggestion in lang_validated:
                trusted = trusted_rows[suggestion['review_key']]
                fix = {
                    **suggestion,
                    **{field: trusted.get(field) for field in (
                        'cn', 'translation_source', 'source_mode', 'reference_en',
                        'reference_en_status', 'context', 'risk_flags',
                        'protected_tokens', 'term_hits', 'dialogue_evidence',
                        'seed_origin', 'name_semantic_check_required',
                    )},
                    'current': (trusted.get('translations') or {}).get(suggestion['lang'], ''),
                    'dialogue_evidence': _language_evidence(trusted.get('dialogue_evidence'), suggestion['lang']),
                    **({'narrative_review_required': True} if trusted.get('narrative_review_required') else {}),
                    'semantic_check_required': _requires_semantic_check(trusted),
                }
                lang_legacy_fixes[(fix['review_key'], fix['lang'])] = {**fix, 'context': str(fix.get('context') or '')}
                fix['context'] = _language_context(fix.get('context') or '', fix['lang'])
                signature = str(fix['review_key']).split(':segment:')[0]
                if (signature, fix['lang']) in whole_contexts:
                    fix['context'] = {'segment_context': fix['context'], **whole_contexts[(signature, fix['lang'])]}
                fix['term_hits'] = _language_context(fix.get('term_hits') or [], fix['lang'], english_reference=True)
                if fix.get('narrative_review_required'):
                    neighbors = _target_neighbors(fix['dialogue_evidence'], fix['lang'])
                    if neighbors:
                        fix['target_neighbors'] = neighbors
                    for field in ('current', 'suggested'):
                        hints = narrative_repair_hints(fix, fix['lang'], fix[field])
                        if hints:
                            fix[f'{field}_confirmed_defect_hints'] = hints
                lang_fixes.append(fix)

            lang_decisions: list[dict[str, object]] = []
            lang_tiers: Counter[str] = Counter()
            lang_api_fixes: list[dict[str, Any]] = []
            lang_auto_low = 0
            lang_sampled_low = 0
            if audit_policy == "risk_tiered" and not sampled:
                for fix in lang_fixes:
                    needs_api, tier = _requires_independent_audit(
                        fix, low_risk_sample_rate=low_risk_audit_sample_rate
                    )
                    lang_tiers[tier] += 1
                    if needs_api:
                        if tier == "low_risk_sample":
                            lang_sampled_low += 1
                        lang_api_fixes.append(fix)
                    else:
                        lang_auto_low += 1
                        lang_decisions.append(
                            {
                                "review_key": fix["review_key"],
                                "lang": fix["lang"],
                                "decision": "ACCEPT",
                                "final": fix["current"],
                                "reason": "Auto-accepted low-risk KEEP under risk_tiered audit policy.",
                                "audit_tier": tier,
                            }
                        )
            else:
                lang_api_fixes = list(lang_fixes)
                # A sample is already a reduction. Never sample the selected KEEP cells again.
                lang_tiers["all_selected_sample" if sampled else "all_full_audit"] = len(lang_fixes)

            lang_cache_keys = {}
            for fix in lang_api_fixes:
                key = fix['review_key']
                parent = representatives[key.partition(':segment:')[0]]
                lang_cache_keys[(key, lang)] = _position_key(parent, lang, key, _audit_item_key(fix), parent_keys)
            lang_reusable_audits = _load_audit_item_checkpoints(
                audit_checkpoint_dir, lang_api_fixes, indexed=audit_index, cache_keys=lang_cache_keys)
            # A locally valid decision can cancel a qualifier moved into another
            # span. Retry that leaf with an explicit whole-sentence constraint,
            # leaving both the original receipts and unrelated decisions intact.
            if lang_reusable_audits and whole_contexts:
                by_key = {f['review_key']: f for f in lang_api_fixes}
            # Separate cache identity for each corrective pass. A third invalid
            # choice still blocks; never keep submitting unchanged requests.
            for attempt in (1, 2):
                if not lang_reusable_audits or not whole_contexts:
                    break
                retries = []
                for signature, _ in whole_contexts:
                    template, slots = structured_cells[(signature, lang)]
                    cells = {s.slot_key: (f'{signature}:segment:{i}', lang) for i, s in enumerate(slots)}
                    proposed = {k: suggested_cells[cell] for k, cell in cells.items()}
                    selected = {k: lang_reusable_audits[cell]['final'] for k, cell in cells.items()
                                if cell in lang_reusable_audits}
                    conflicts = dict(mixed_scope_conflicts(template, slots, lang, proposed, selected))
                    for slot in slots:
                        if slot.path not in conflicts:
                            continue
                        cell = cells[slot.slot_key]
                        fix = by_key[cell[0]]
                        note = ("Check the fixed prefix and suffix; a change in another span may move the "
                                "qualifier. " if attempt == 2 else "")
                        fix['context'] = {**fix['context'], 'scope_recheck': note + (
                            f"Mixed choices lost the scope '{conflicts[slot.path]}'. Keep its meaning once "
                            "across this whole string. Judge this segment together with the other changes.")}
                        lang_cache_keys[cell] = _position_key(
                            representatives[signature], lang, cell[0], _audit_item_key(fix), parent_keys)
                        del lang_reusable_audits[cell]
                        retries.append(fix)
                if not retries:
                    break
                lang_reusable_audits.update(_load_audit_item_checkpoints(
                    audit_checkpoint_dir, retries, indexed=audit_index, cache_keys=lang_cache_keys))
            lang_audit_jobs: list[tuple[list[dict[str, Any]], Path]] = []
            for batch in _partition_requests(lang_api_fixes, max_rows=batch_size, max_chars=48000, output_languages=1,
                                             stage="audit"):
                missing = [row for row in batch if (row['review_key'], row['lang']) not in lang_reusable_audits]
                if missing:
                    legacy = _batch_checkpoint(
                        audit_checkpoint_dir,
                        'audit-v1',
                        [lang_legacy_fixes[(row['review_key'], row['lang'])] for row in batch],
                    )
                    if legacy.exists():
                        records = _read_jsonl(legacy)
                        if not any('cache_key' in row for row in records):
                            # Legacy identity is the exact batch. Promote only unambiguous, valid cells.
                            by_cell = {}
                            for record in records:
                                cell = (record.get('review_key'), str(record.get('lang', '')).upper())
                                by_cell.setdefault(cell, []).append(record)
                            accepted = {}
                            for fix in missing:
                                cell = (fix['review_key'], fix['lang'])
                                # Legacy batches lack the whole-cell proposed context for segments.
                                if ':segment:' in cell[0]:
                                    continue
                                hits = by_cell.get(cell, [])
                                if len(hits) != 1:
                                    continue
                                try:
                                    normalized = _validate_audit([fix], hits)[cell]
                                    if _complete_saved_audit(hits[0], normalized):
                                        accepted[cell] = normalized
                                except ValueError:
                                    continue
                            if accepted:
                                _write_jsonl(_batch_checkpoint(audit_checkpoint_dir, 'audit-v1', batch), [
                                    {**row, 'cache_key': lang_cache_keys[cell]} for cell, row in accepted.items()
                                ])
                                lang_reusable_audits.update(accepted)
                                missing = [r for r in missing if (r['review_key'], r['lang']) not in accepted]
                for row in batch:
                    cached = lang_reusable_audits.get((row['review_key'], row['lang']))
                    if cached is not None:
                        lang_decisions.append(cached)
                if missing:
                    lang_audit_jobs.append((missing, _batch_checkpoint(audit_checkpoint_dir, 'audit-v1', missing)))
            if audit_policy == "all" and len(lang_audit_jobs) > 1:
                # Prioritize ready batches, without repacking checkpoints or omitting KEEP.
                lang_audit_jobs.sort(key=lambda job: -sum(
                    _requires_independent_audit(fix, low_risk_sample_rate=0)[0] for fix in job[0]))
            return (
                lang_fixes,
                lang_legacy_fixes,
                lang_api_fixes,
                lang_decisions,
                lang_audit_jobs,
                lang_cache_keys,
                lang_tiers,
                lang_auto_low,
                lang_sampled_low,
            )

        # Keep whole-cell evidence together. Plain batches already carry complete scene context.
        stream_batches = not structured_cells and audit_policy != "risk_tiered" and len(review_jobs) > 1
        streaming_pipeline = (len(target_langs) > 1 or stream_batches) and workers > 1 and bool(review_jobs)
        manifest["review_audit_overlap"] = streaming_pipeline
        streamed_audit_state: dict[str, Any] = {
            "enabled": False,
            "fixes": [],
            "api_audit_fixes": [],
            "decisions": [],
            "audit_jobs": [],
            "audit_failures": [],
            "audit_tier_breakdown": Counter(),
            "auto_accepted_low_risk_cells": 0,
            "sampled_low_risk_cells": 0,
            "merge_started": None,
            "reused_audit_cells": 0,
        }

        if streaming_pipeline:
            streamed_audit_state["enabled"] = True
            streamed_audit_state["merge_started"] = review_started
            pool_workers = max(1, min(MAX_API_CONCURRENCY, workers))
            remaining_by_lang: Counter[str] = Counter(lang for _, lang, _ in review_jobs)
            failed_langs: set[str] = set()
            review_failures: list[dict[str, str]] = []
            audit_failures: list[dict[str, str]] = []
            audit_cache_keys_all: dict[tuple[str, str], str] = {}
            queued_reviews = deque(review_jobs)
            queued_audits = deque()
            def streamed_progress() -> None:
                record_progress(manifest, "controller_merge", total=len(review_cache_keys),
                                accepted=len(streamed_audit_state["decisions"]),
                                reused=streamed_audit_state["reused_audit_cells"], started=review_started)

            def enqueue_lang_audit(lang: str, ready_rows: list[dict]) -> None:
                if not ready_rows or lang in failed_langs:
                    return
                lang_suggestions = [reusable[(str(row["review_key"]), lang)] for row in ready_rows]
                lang_validated = _validate_suggestions(ready_rows, lang_suggestions, [lang])
                (
                    lang_fixes,
                    _lang_legacy,
                    lang_api_fixes,
                    lang_decisions,
                    lang_audit_jobs,
                    lang_cache_keys,
                    lang_tiers,
                    lang_auto_low,
                    lang_sampled_low,
                ) = build_lang_audit_plan(lang, lang_validated)
                streamed_audit_state["fixes"].extend(lang_fixes)
                streamed_audit_state["api_audit_fixes"].extend(lang_api_fixes)
                streamed_audit_state["decisions"].extend(lang_decisions)
                streamed_audit_state["reused_audit_cells"] += len(lang_decisions) - lang_auto_low
                streamed_audit_state["audit_jobs"].extend(lang_audit_jobs)
                streamed_audit_state["audit_tier_breakdown"].update(lang_tiers)
                streamed_audit_state["auto_accepted_low_risk_cells"] += lang_auto_low
                streamed_audit_state["sampled_low_risk_cells"] += lang_sampled_low
                audit_cache_keys_all.update(lang_cache_keys)
                queued_audits.extend(lang_audit_jobs)
                if lang_decisions:
                    streamed_progress()

            def run_streamed_audit(job: tuple[list[dict[str, Any]], Path]) -> list[dict[str, object]]:
                batch, checkpoint = job
                return _retry_validated_cells(
                    batch,
                    auditor.audit_batch,
                    _audit_receipt,
                    checkpoint,
                    audit_cache_keys_all,
                    phase='audit',
                    runtime=getattr(auditor, 'runtime', None),
                )

            streamed_progress()
            for lang in target_langs:
                if remaining_by_lang[lang] == 0:
                    enqueue_lang_audit(lang, review_rows)
                elif stream_batches and reused_review_cells:
                    enqueue_lang_audit(lang, [row for row in review_rows if (row["review_key"], lang) in reusable])

            pool = ThreadPoolExecutor(max_workers=pool_workers)
            pending_futures: dict[Any, tuple[str, Any]] = {}
            try:
                def fill_pool() -> None:
                    while len(pending_futures) < pool_workers and (queued_audits or queued_reviews):
                        if queued_audits:
                            kind, job, fn = "audit", queued_audits.popleft(), run_streamed_audit
                        else:
                            kind, job, fn = "review", queued_reviews.popleft(), review_missing
                        pending_futures[pool.submit(fn, job)] = (kind, job)

                fill_pool()
                while pending_futures:
                    done, _ = wait(pending_futures, return_when=FIRST_COMPLETED)
                    for future in done:
                        kind, job = pending_futures.pop(future)
                        try:
                            output = future.result()
                        except FatalRelayError:
                            raise
                        except Exception as exc:
                            if kind == "review":
                                _, lang, checkpoint = job
                                failed_langs.add(lang)
                                remaining_by_lang[lang] -= 1
                                review_failures.append({'checkpoint': str(checkpoint), 'error': str(exc)})
                            else:
                                audit_failures.append({'checkpoint': str(job[1]), 'error': str(exc)})
                        else:
                            if kind == "review":
                                _, lang, _ = job
                                for suggestion in output:
                                    reusable[(suggestion["review_key"], suggestion["lang"])] = suggestion
                                remaining_by_lang[lang] -= 1
                                review_progress()
                                if stream_batches:
                                    enqueue_lang_audit(lang, [trusted_rows[item["review_key"]] for item in output])
                                elif remaining_by_lang[lang] == 0:
                                    enqueue_lang_audit(lang, review_rows)
                            else:
                                streamed_audit_state["decisions"].extend(output)
                                streamed_progress()
                    fill_pool()
            finally:
                for future in pending_futures:
                    future.cancel()
                pool.shutdown(wait=True, cancel_futures=True)

            streamed_audit_state["audit_failures"] = audit_failures
            _atomic_write_text(proof_dir / 'review_failures.json', json.dumps(review_failures, ensure_ascii=False))
            if review_failures:
                raise IncompletePhase(
                    f"{len(review_failures)} review batches unresolved; healthy cells saved; {review_failures[0]['error']}"
                )
        elif review_jobs:
            failures = []
            for job, batch_suggestions, error in bounded_results(review_missing, review_jobs, workers=workers):
                if error:
                    failures.append({'checkpoint': str(job[2]), 'error': str(error)})
                else:
                    for suggestion in batch_suggestions:
                        reusable[(suggestion["review_key"], suggestion["lang"])] = suggestion
                review_progress()
            _atomic_write_text(proof_dir / 'review_failures.json', json.dumps(failures, ensure_ascii=False))
            if failures:
                raise IncompletePhase(f"{len(failures)} review batches unresolved; healthy cells saved; {failures[0]['error']}")
        suggestions = [
            reusable[(str(row["review_key"]), lang)]
            for row in review_rows
            for lang in target_langs
        ]
        validated = _validate_suggestions(review_rows, suggestions, target_langs)
        _write_jsonl(suggestions_path, validated)
        complete_phase(
            manifest,
            "subagent_review",
            started=review_started,
            metrics={
                "reviewed_unique_rows": len(source_review_rows),
                "reviewed_text_segments": len(review_rows),
                "reviewed_cells": len(validated),
                "review_api_batches": len(review_jobs),
                "review_reused_cells": len(validated)
                - sum(len(batch) for batch, _, _ in review_jobs),
                "streaming_language_pipeline": streamed_audit_state["enabled"],
                "streaming_review_batches": streamed_audit_state["enabled"] and stream_batches,
            },
        )
    except BaseException as exc:
        fail_phase(manifest, "subagent_review", exc)
        _release_proofread_lock(proofread_lock)
        raise

    merge_started = streamed_audit_state["merge_started"] or time.perf_counter()
    try:
        start_phase(manifest, "controller_merge")
        if streamed_audit_state["enabled"]:
            fixes = streamed_audit_state["fixes"]
            api_audit_fixes = streamed_audit_state["api_audit_fixes"]
            decisions = streamed_audit_state["decisions"]
            audit_jobs = streamed_audit_state["audit_jobs"]
            audit_tier_breakdown = streamed_audit_state["audit_tier_breakdown"]
            auto_accepted_low_risk_cells = streamed_audit_state["auto_accepted_low_risk_cells"]
            sampled_low_risk_cells = streamed_audit_state["sampled_low_risk_cells"]
            reused_audit_cells = streamed_audit_state["reused_audit_cells"]
            audit_failures = streamed_audit_state["audit_failures"]
            record_progress(manifest, 'controller_merge', total=len(fixes),
                            accepted=len(decisions), reused=reused_audit_cells, started=merge_started)
            _atomic_write_text(proof_dir / 'audit_failures.json', json.dumps(audit_failures, ensure_ascii=False))
            if audit_failures:
                raise IncompletePhase(
                    f"{len(audit_failures)} audit batches unresolved; healthy cells saved; {audit_failures[0]['error']}"
                )
        else:
            fixes = []
            api_audit_fixes = []
            decisions = []
            audit_jobs = []
            audit_cache_keys: dict[tuple[str, str], str] = {}
            audit_tier_breakdown = Counter()
            auto_accepted_low_risk_cells = 0
            sampled_low_risk_cells = 0
            for lang in target_langs:
                lang_validated = [item for item in validated if item["lang"] == lang]
                (
                    lang_fixes,
                    _lang_legacy,
                    lang_api_fixes,
                    lang_decisions,
                    lang_audit_jobs,
                    lang_cache_keys,
                    lang_tiers,
                    lang_auto_low,
                    lang_sampled_low,
                ) = build_lang_audit_plan(lang, lang_validated)
                fixes.extend(lang_fixes)
                api_audit_fixes.extend(lang_api_fixes)
                decisions.extend(lang_decisions)
                audit_jobs.extend(lang_audit_jobs)
                audit_cache_keys.update(lang_cache_keys)
                audit_tier_breakdown.update(lang_tiers)
                auto_accepted_low_risk_cells += lang_auto_low
                sampled_low_risk_cells += lang_sampled_low

            def audit_missing(
                job: tuple[list[dict[str, Any]], Path],
            ) -> list[dict[str, object]]:
                batch, checkpoint = job
                return _retry_validated_cells(
                    batch, auditor.audit_batch,
                    _audit_receipt,
                    checkpoint, audit_cache_keys, phase='audit', runtime=getattr(auditor, 'runtime', None),
                )

            reused_audit_cells = len(decisions) - auto_accepted_low_risk_cells
            def audit_progress():
                record_progress(manifest, 'controller_merge', total=len(fixes),
                                accepted=len(decisions), reused=reused_audit_cells, started=merge_started)
            audit_progress()
            if audit_jobs:
                failures = []
                for job, batch_decisions, error in bounded_results(audit_missing, audit_jobs, workers=workers):
                    if error:
                        failures.append({'checkpoint': str(job[1]), 'error': str(error)})
                    else:
                        decisions.extend(batch_decisions)
                    audit_progress()
                _atomic_write_text(proof_dir / 'audit_failures.json', json.dumps(failures, ensure_ascii=False))
                if failures:
                    raise IncompletePhase(f"{len(failures)} audit batches unresolved; healthy cells saved; {failures[0]['error']}")
        audit = _validate_audit(fixes, decisions)
        independent_keys = {(row["review_key"], row["lang"]) for row in api_audit_fixes}
        for key, decision in audit.items():
            decision["audit_tier"] = "independent" if key in independent_keys else "auto_keep_low_risk"
        _write_jsonl(audit_path, list(audit.values()))
        suggestions_by_cell = {
            (row["review_key"], row["lang"]): row for row in validated
        }
        changed_rows = 0
        changed_cells = 0
        changed_by_lang: Counter[str] = Counter()
        copy_decisions: dict[str, Counter] = {}
        term_candidates = []
        output_rows: list[dict[str, Any]] = []
        issues: list[dict[str, Any]] = []
        reviewed_physical = independent_physical = 0
        selected_set = set(selected_signatures)
        for row, signature in zip(rows, signatures, strict=True):
            translations = dict(row.get("translations") or {})
            role = copy_role(row)
            row_changed = False
            for lang in target_langs:
                if signature not in selected_set:
                    continue
                reviewed_physical += 1
                before = str(translations.get(lang) or "")
                reasons: list[str] = []
                audit_reasons: list[str] = []
                if signature in structured_signatures:
                    target_template, slots = structured_cells[(signature, lang)]
                    independent_physical += int(all(
                        (f"{signature}:segment:{i}", lang) in independent_keys for i in range(len(slots))
                    ))
                    values = {slot.slot_key: slot.target for slot in slots}
                    growth_reasons = []
                    for index, slot in enumerate(slots):
                        review_key = f"{signature}:segment:{index}"
                        suggestion = suggestions_by_cell[(review_key, lang)]
                        decision = audit[(review_key, lang)]
                        if decision["decision"] == "REVERT":
                            continue
                        values[slot.slot_key] = decision["final"] or suggestion["suggested"]
                        if change_kind(slot.target, values[slot.slot_key]) == "expanded":
                            if decision["decision"] == "ACCEPT":
                                growth_reasons.append(suggestion["reason"])
                            growth_reasons.append(decision["reason"])
                        reasons.append(suggestion["reason"])
                        audit_reasons.append(decision["reason"])
                    final_text = render_reviewed_target(target_template, slots, values)
                    proposed = {slot.slot_key: suggestions_by_cell[(f"{signature}:segment:{i}", lang)]["suggested"]
                                for i, slot in enumerate(slots)}
                    validate_segment_selection(target_template, slots, lang, proposed, values)
                else:
                    independent_physical += int((signature, lang) in independent_keys)
                    suggestion = suggestions_by_cell[(signature, lang)]
                    decision = audit[(signature, lang)]
                    final_text = decision["final"] or suggestion["suggested"]
                    reasons.append(suggestion["reason"])
                    audit_reasons.append(decision["reason"])
                # Never restore a different, unaudited draft after counting the decision.
                if not _preserves_protected_tokens(str(row.get('cn') or row.get('translation_source') or before),
                                                   final_text, row.get("tokens") or []):
                    raise ValueError(f"final token mismatch after assembly: {row.get('key')} {lang}")
                if signature in structured_signatures:
                    validate_review_length(row, lang, before, final_text)
                    # A segment has no independent UI budget. Judge net growth on the rendered cell.
                    if change_kind(before, final_text) == "expanded":
                        for reason in growth_reasons:
                            validate_new_expansion({**row, "current": before},
                                                   {"final": final_text, "reason": reason}, "audit")
                kind = change_kind(before, final_text)
                copy_decisions.setdefault(role, Counter())[kind] += 1
                if final_text != before:
                    issues.append(
                        {
                            "key": row.get("key"),
                            "lang": lang,
                            "copy_role": role,
                            "change_kind": kind,
                            "before": before,
                            "after": final_text,
                            "reason": "; ".join(dict.fromkeys(reasons)),
                            "audit_reason": "; ".join(dict.fromkeys(audit_reasons)),
                        }
                    )
                    translations[lang] = final_text
                    if role == "name" or any(hit.get("source") == row.get("cn")
                                             for hit in row.get("term_hits") or []):
                        term_candidates.append({
                            **{key: row.get(key) for key in ("key", "source_file", "sheet", "row", "id", "cn")},
                            "role": role, "lang": lang, "before": before, "candidate": final_text,
                            "reason": issues[-1]["reason"], "audit_reason": issues[-1]["audit_reason"],
                            "status": "needs_term_review",
                        })
                    changed_cells += 1
                    changed_by_lang[lang] += 1
                    row_changed = True
            changed_rows += int(row_changed)
            output_rows.append({**row, "translations": translations})
        if (not sampled and reviewed_physical != len(rows) * len(target_langs)) or (
                (sampled or audit_policy == "all") and independent_physical != reviewed_physical):
            raise ValueError("incomplete physical cell coverage for requested review policy")
        _write_jsonl(final_cache, output_rows)
        _atomic_write_text(proof_dir / "term_candidates.json", json.dumps({
            "schema": "review-term-candidates-v1", "approved": False, "candidates": term_candidates,
        }, ensure_ascii=False, indent=2))
        elapsed = round(time.perf_counter() - overall_started, 3)
        summary = ProofreadSummary(
            final_cache=final_cache,
            suggestions_jsonl=suggestions_path,
            audit_jsonl=audit_path,
            summary_json=summary_path,
            reviewed_rows=len(source_review_rows),
            reviewed_cells=len(validated),
            suggested_changes=sum(row["status"] == "FIX" for row in fixes),
            reverted_changes=sum(1 for row in fixes if row["status"] == "FIX" and audit[(row["review_key"], row["lang"])]["decision"] == "REVERT"),
            changed_rows=changed_rows,
            changed_cells=changed_cells,
            elapsed_seconds=elapsed,
        )
        payload = {
            **asdict(summary),
            "final_cache": str(final_cache),
            "suggestions_jsonl": str(suggestions_path),
            "audit_jsonl": str(audit_path),
            "summary_json": str(summary_path),
            "audit_policy": audit_policy,
            "proofread_mode": "sampled" if sampled else "full",
            "reviewed_physical_cells": reviewed_physical,
            "independent_physical_cells": independent_physical,
            "scope_physical_cells": len(rows) * len(target_langs),
            "review_reused_cells": reused_review_cells,
            "audited_cells": len(api_audit_fixes),
            "controller_decided_cells": len(audit),
            "audit_api_cells": len(api_audit_fixes),
            "audit_auto_accepted_low_risk_cells": auto_accepted_low_risk_cells,
            "audit_sampled_low_risk_cells": sampled_low_risk_cells,
            "audit_tier_breakdown": dict(sorted(audit_tier_breakdown.items())),
            "audit_reused_cells": len(api_audit_fixes) - sum(len(batch) for batch, _ in audit_jobs),
            "audited_keep_cells": sum(row["status"] == "KEEP" for row in api_audit_fixes),
            "changed_by_language": dict(sorted(changed_by_lang.items())),
            "copy_decisions_by_role": copy_decisions,
            "dialogue_effect_cells": sum(bool(row.get("target_neighbors")) for row in api_audit_fixes),
            "term_candidate_count": len(term_candidates),
            "protected_reverts": [],
            "issues": issues,
        }
        _atomic_write_text(summary_path, json.dumps(payload, ensure_ascii=False, indent=2))
        manifest.setdefault("artifacts", {})["final_cache"] = str(final_cache)
        manifest["artifacts"]["proofread_summary"] = str(summary_path)
        complete_phase(
            manifest,
            "controller_merge",
            started=merge_started,
            metrics={
                "audit_policy": audit_policy,
                "suggested_changes": summary.suggested_changes,
                "reverted_changes": summary.reverted_changes,
                "changed_cells": summary.changed_cells,
                "audited_cells": len(api_audit_fixes),
                "controller_decided_cells": len(audit),
                "audit_api_batches": len(audit_jobs),
                "audit_api_cells": len(api_audit_fixes),
                "audit_auto_accepted_low_risk_cells": auto_accepted_low_risk_cells,
                "audit_sampled_low_risk_cells": sampled_low_risk_cells,
                "audit_reused_cells": len(api_audit_fixes) - sum(len(batch) for batch, _ in audit_jobs),
            },
        )
        _release_proofread_lock(proofread_lock)
        return summary
    except BaseException as exc:
        fail_phase(manifest, "controller_merge", exc)
        _release_proofread_lock(proofread_lock)
        raise
