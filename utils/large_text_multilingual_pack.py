"""Fast workbook extraction for large multilingual localization packs."""
from __future__ import annotations

import json
import re
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Iterable

from openpyxl import load_workbook

from utils.language_config import (
    SOURCE_HEADERS, normalize_language_code, target_header_candidates, variant_header_candidates, workbook_headers,
)
from utils.large_text_multilingual_gate import protected_tokens
from utils.localization_tradeoffs import declared_type, type_columns
from utils.localization_quality_policy import requires_narrative_review, split_purpose
from utils.localization_context import add_scene_context, apply_feedback, context_columns, enrich_context
from utils.project_ui_policy import bind_layout, load_ui_policy
from utils.quality_harness_terms import (
    CHARACTER_NAME_CATEGORIES, TERM_CATEGORY_HEADERS, _split_term_variants, is_pending_term,
    name_category_from_note, term_enforcement_kind,
)
from utils.source_reference import (
    EnglishReferenceStatus,
    classify_english_reference,
    normalize_source_mode,
)


STRICT_TERM_CATEGORIES = CHARACTER_NAME_CATEGORIES


@dataclass(frozen=True)
class PackArtifacts:
    items_jsonl: Path
    source_rows_jsonl: Path
    prepare_stats: Path
    source_rows: int
    unique_items: int
    estimated_target_cells: int
    elapsed_seconds: float


def stable_row_key(source_file: str, sheet: str, row: int, row_id: object) -> str:
    return f"{source_file}::{sheet}::{row_id}::{row}"


def _write_jsonl(path: Path, rows: Iterable[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
        encoding="utf-8",
    )


def _reset_stale_dimensions(sheet: Any) -> None:
    if sheet.max_row == 1 and sheet.max_column == 1 and hasattr(sheet, "reset_dimensions"):
        sheet.reset_dimensions()


def _find_header(headers: list[str], candidates: set[str]) -> int | None:
    return next((index for index, header in enumerate(headers) if header in candidates), None)


class _MissingLanguageColumn(ValueError):
    """An unrelated reference sheet may lack a requested locale. Ambiguity is fatal."""


def _language_columns(
    headers: list[str],
    target_langs: list[str],
    *,
    excluded_columns: set[int] | None = None,
    allow_partial: bool = False,
) -> dict[str, int]:
    excluded_columns = excluded_columns or set()
    columns: dict[str, int] = {}
    for raw_lang in target_langs:
        lang = normalize_language_code(raw_lang)
        candidates = target_header_candidates(lang)
        matches = [i for i, header in enumerate(headers) if i not in excluded_columns
                   and header not in {"id", "key", "索引id"} and header in candidates]
        if not matches:
            if allow_partial:
                continue
            raise _MissingLanguageColumn(f"missing target language column: {raw_lang}")
        if len(matches) != 1 or matches[0] in columns.values():
            raise ValueError(f"ambiguous target language column: {raw_lang}")
        columns[str(raw_lang).upper()] = matches[0]
    return columns


def _is_strict_term_category(value: object) -> bool:
    category = str(value or "").strip().casefold()
    return category in {item.casefold() for item in STRICT_TERM_CATEGORIES}


def _regions(headers, columns):
    return {lang: headers[index] for lang, index in columns.items()
            if re.fullmatch(r"[a-z]{2,3}-[a-z]{2}", headers[index])}


def _combine_term_rows(source: str, records: list[dict], *, resolved: bool = False) -> dict:
    """Combine complementary translations only within an unambiguous sense."""
    scopes = {(r["category"], r.get("usage", ""), r.get("concept_id"), r.get("locale"), r.get("screen"))
              for r in records}
    values: dict[str, set[str]] = {}
    for record in records:
        for lang, text in record["translations"].items():
            values.setdefault(lang, set()).add(text)
    ambiguous = [lang for lang, choices in values.items() if len(scopes) != 1 or len(choices) != 1]
    if len({r["reference_en"] for r in records if r["reference_en"]}) > 1:
        ambiguous = list(values)
    translations = {lang: next(iter(texts)) for lang, texts in values.items() if lang not in ambiguous}
    if ambiguous or (not resolved and any(r.get("locale") or r.get("screen") or r.get("usage") for r in records)):
        return {"source": source, "translations": translations, "senses": records,
                "ambiguous_languages": ambiguous, "required": bool(translations), "enforcement": "shared"}
    combined = {k: v for k, v in records[0].items() if k not in {"sheet", "row", "id", "usage"}}
    if resolved and records[0].get("usage"):
        combined["usage"] = records[0]["usage"]
    regions = {k: v for r in records for k, v in r.get("target_regions", {}).items()}
    if regions:
        combined["target_regions"] = regions
    combined["reference_en"] = next((r["reference_en"] for r in records if r["reference_en"]), "")
    for name in ("required", "strict"):
        combined[name] = any(r[name] for r in records)
    variants: dict[str, list] = {}
    for record in records:
        for lang, words in record.get("accepted_variants", {}).items():
            variants[lang] = list(dict.fromkeys(variants.get(lang, []) + list(words)))
    if variants:
        combined["accepted_variants"] = variants
    return {"source": source, **combined, "translations": translations}


def _load_terms(path: Path | None, target_langs: list[str], *, ledger: list | None = None) -> list[dict[str, Any]]:
    if path is None:
        return []
    if path.suffix.lower() == ".json":
        from utils.approved_name_snapshot import load_snapshot

        snapshot = load_snapshot(path, target_langs)
        active = []
        for term in snapshot:
            if is_pending_term(term.get("category")):
                if ledger is not None:
                    ledger.append({**term, "required": False, "strict": False, "enforcement": "pending"})
                continue
            active.append(term)
            if ledger is not None:
                ledger.append(term)
        return active
    workbook = load_workbook(path, read_only=True, data_only=True)
    terms: dict[str, list[dict]] = {}
    try:
        for sheet in workbook.worksheets:
            _reset_stale_dimensions(sheet)
            iterator = sheet.iter_rows(values_only=True)
            first = next(iterator, ())
            headers = workbook_headers(first, sheet=sheet)
            id_col = _find_header(headers, {"id", "key", "索引id"})
            source_col = _find_header(headers, {header.lower() for header in SOURCE_HEADERS})
            category_col = _find_header(headers, TERM_CATEGORY_HEADERS)
            usage_col = _find_header(headers, {"用途", "文本类型", "text_type", "usage"})
            metadata = {key: _find_header(headers, names) for key, names in {
                "concept_id": {"概念id", "concept_id"}, "version": {"版本", "version"},
                "approval": {"批准来源", "approval_source"}, "locale": {"地区语言", "locale"},
                "screen": {"适用界面", "screen"},
            }.items()}
            note_col = _find_header(headers, {"备注", "note", "notes"})
            english_col = _find_header(headers, target_header_candidates("en"))
            if source_col is None:
                continue
            language_columns = _language_columns(headers, target_langs, allow_partial=True)
            if not language_columns:
                continue
            regions = _regions(headers, language_columns)
            variant_columns = {lang: _find_header(headers, variant_header_candidates(lang))
                               for lang in language_columns}
            for row_number, values in enumerate(iterator, 2):
                source = values[source_col] if source_col < len(values) else None
                if source in (None, ""):
                    continue
                translations = {
                    lang: str((values[column] if column < len(values) else "") or "").strip()
                    for lang, column in language_columns.items()
                }
                translations = {lang: term for lang, term in translations.items() if term}
                if str(source).strip():
                    category = (
                        str((values[category_col] if category_col < len(values) else "") or "").strip()
                        if category_col is not None
                        else ""
                    )
                    if category_col is None and note_col is not None and note_col < len(values):
                        category = name_category_from_note(values[note_col])
                    reference_en = str((values[english_col] if english_col is not None and english_col < len(values) else "") or "").strip()
                    kinds = {term_enforcement_kind(str(source), target, category, reference_en=reference_en)
                             for target in translations.values()}
                    strict = 'person' in kinds
                    record = {
                        "sheet": sheet.title, "row": row_number,
                        "id": str(values[id_col]) if id_col is not None and id_col < len(values) else "",
                        "usage": str(values[usage_col] or "").strip() if usage_col is not None and usage_col < len(values) else "",
                        "translations": translations,
                        "category": category,
                        "required": bool(kinds & {'person', 'strong'}),
                        "strict": strict,
                        "reference_en": reference_en,
                        "enforcement": "pending" if is_pending_term(category) else "shared",
                    }
                    variants = {lang: _split_term_variants(values[column])
                                for lang, column in variant_columns.items()
                                if lang in translations and column is not None and column < len(values) and values[column]}
                    if variants:
                        record['accepted_variants'] = variants
                    if regions:
                        record["target_regions"] = {k: v for k, v in regions.items() if k in translations}
                    attributes = {key: str(values[col]).strip() for key, col in metadata.items()
                                  if col is not None and col < len(values) and values[col] not in (None, "")}
                    if ledger is not None:
                        ledger.append({"source": str(source).strip(), **record, **attributes,
                                       "missing_languages": [lang for lang in target_langs if lang not in translations]})
                    if not translations or record["enforcement"] == "pending":
                        continue
                    for key in ("concept_id", "locale", "screen"):
                        if key in attributes:
                            record[key] = attributes[key]
                    terms.setdefault(str(source).strip(), []).append(record)
        return [_combine_term_rows(source, terms[source]) for source in sorted(terms, key=len, reverse=True)]
    finally:
        workbook.close()


def _load_history(history_dirs: list[Path], target_langs: list[str]) -> dict[str, dict[str, str]]:
    memory: dict[str, dict[str, str]] = {}
    conflicts: set[str] = set()
    for directory in history_dirs:
        for path in sorted(directory.glob("*.xlsx")):
            workbook = load_workbook(path, read_only=True, data_only=True)
            try:
                for sheet in workbook.worksheets:
                    _reset_stale_dimensions(sheet)
                    iterator = sheet.iter_rows(values_only=True)
                    first = next(iterator, ())
                    headers = workbook_headers(first, sheet=sheet)
                    id_col = _find_header(headers, {"id", "key", "索引id"})
                    source_col = _find_header(headers, {header.lower() for header in SOURCE_HEADERS})
                    if source_col is None:
                        continue
                    try:
                        language_columns = _language_columns(
                            headers,
                            target_langs,
                            excluded_columns={id_col} if id_col is not None else set(),
                        )
                    except _MissingLanguageColumn:
                        continue
                    for values in iterator:
                        source = values[source_col] if source_col < len(values) else None
                        if source in (None, ""):
                            continue
                        translations = {
                            lang: str((values[column] if column < len(values) else "") or "")
                            for lang, column in language_columns.items()
                        }
                        if not all(value.strip() for value in translations.values()):
                            continue
                        source_text = str(source)
                        if source_text in memory and memory[source_text] != translations:
                            conflicts.add(source_text)
                        else:
                            memory[source_text] = translations
            finally:
                workbook.close()
    for source in conflicts:
        memory.pop(source, None)
    return memory


def _term_hits(text: str, terms: list[dict[str, Any]], limit: int = 12, *,
               source_en: str | None = None, context: Any = None) -> list[dict[str, Any]]:
    hits: list[dict[str, Any]] = []
    occupied: list[tuple[int, int]] = []
    for term in terms:
        source = term["source"]
        if term.get("senses") and source in text:
            # A broad context inferred from a filename is not an explicit term sense.
            ctx = context if isinstance(context, dict) else {}
            usage = ctx.get("text_type") if source == text else None
            matching = [r for r in term["senses"]
                        if all(not r.get(k) or r[k] == ctx.get(k) for k in ("screen", "locale"))]
            by_usage = [r for r in matching if usage and usage == (r["usage"] or r["category"])]
            if usage and not by_usage:
                # A scene suffix narrows the context, not the declared purpose.
                head = split_purpose(usage)[0]
                by_usage = [r for r in matching if head and (r["usage"] or r["category"]).casefold() == head]
            matching = by_usage or [r for r in matching if not r["usage"]]
            if matching:
                term = _combine_term_rows(source, matching, resolved=True)
                term.pop("senses", None)
            else:
                # A scoped term must not leak its target text to unrelated prompts or history seeds.
                term = {"source": source, "translations": {}, "required": False, "ambiguous_languages": sorted({
                    lang for r in term["senses"] for lang in r["translations"]})}
        english = str(term.get("reference_en") or "")
        # 英语主源已省略的人名，不从中文参考强行补回；cn/cn+en 保持原约束。
        if source_en is not None and term.get("strict") and english and not re.search(
            rf"(?<!\w){re.escape(english)}(?!\w)", source_en, flags=re.IGNORECASE
        ):
            continue
        if len(source) < 2 and source != text:
            continue
        if not source or source not in text:
            continue
        # Keep the normal first-hit policy for ordinary vocabulary. Character
        # names may have a separate mention after the longer item name.
        start = text.find(source)
        while start >= 0:
            end = start + len(source)
            if not any(start < right and end > left for left, right in occupied):
                break
            start = text.find(source, end) if term.get("strict") else -1
        if start < 0:
            continue
        hits.append(term)
        occupied.extend(match.span() for match in re.finditer(re.escape(source), text))
        if len(hits) >= limit:
            break
    return hits


_RETRANSLATE_HEADER_CANDIDATES = {
    "修改状态", "校对状态", "变更状态", "更新状态", "变更类型", "修订类型", "修改类型",
    "revision_status", "change_status", "revision_type", "change_type", "retranslate",
}
_RETRANSLATE_NOTE_HEADERS = {"备注", "remark", "remarks"}
_RETRANSLATE_VALUE_MARKERS = (
    "修改", "中文修改", "中文大改", "中文重译", "重译", "新增", "新增配置", "retranslate", "source_changed",
)
_RETRANSLATE_TEXT_TYPE_MARKERS = (
    "【中文修改】", "【中文大改】", "【新增】", "[retranslate]",
)
_NO_RETRANSLATE_RE = re.compile(r"(?:无需|无须|不需|不需要|不必|不要|不)\s*(?:重新翻译|重译)")
RETRANSLATE_MARKER_POLICY = 3


def _is_retranslate_marked(status_values: list[object], text_type: str) -> bool:
    values = [str(value or "").strip().lower() for value in status_values]
    # A scene note may veto retranslation but never opt a row into it.
    if any(_NO_RETRANSLATE_RE.search(value) for value in [*values, text_type]):
        return False
    return any(
        re.sub(r"^\d{1,2}[./-]\d{1,2}\s*", "", value) in _RETRANSLATE_VALUE_MARKERS
        for value in values
    ) or any(marker in split_purpose(text_type)[0] for marker in _RETRANSLATE_TEXT_TYPE_MARKERS)


def term_impact(manifest: dict, updated: Path) -> dict:
    """Re-resolve each original hit with its own sense. No cache or workbook writes."""
    from utils.project_feedback import index_terms, resolve_term

    languages = manifest["inputs"]["target_languages"]
    ledger = []
    terms = _load_terms(updated, languages, ledger=ledger)
    indexed = index_terms(ledger)
    changed = []

    def selected(hits, language):
        return [{
            "source": hit["source"], "target": hit["translations"].get(language),
            "ambiguous": language in hit.get("ambiguous_languages", []),
            "variants": sorted(hit.get("accepted_variants", {}).get(language, [])),
            "category": hit.get("category"), "concept_id": hit.get("concept_id"),
            "usage": hit.get("usage"), "screen": hit.get("screen"), "locale": hit.get("locale"),
            "target_region": hit.get("target_regions", {}).get(language),
            "required": hit.get("required"), "strict": hit.get("strict"),
        } for hit in hits if hit.get("translations", {}).get(language)
                or language in hit.get("ambiguous_languages", [])]

    with Path(manifest["inputs"]["items_jsonl"]).open(encoding="utf-8-sig") as stream:
        for line in stream:
            if not line.strip():
                continue
            row = json.loads(line)
            hits = _term_hits(row["cn"], terms, context=row.get("context"),
                              source_en=row.get("translation_source") if row.get("source_mode") == "en" else None)
            for language in languages:
                before = selected(row.get("term_hits", []), language)
                after = selected(hits, language)
                memory = row.get("project_memory", {}).get(language, {})
                stale = "term" in memory and not resolve_term(
                    memory["term"], hits, indexed, language, memory["scope"].split("@")[2], memory.get("screen"))
                if before != after or stale:
                    changed.append({k: row.get(k) for k in ("key", "source_file", "sheet", "id", "row", "cn")})
                    changed[-1].update(lang=language, before=before, after=after)
                    if stale:
                        changed[-1]["reason"] = "project_term_evidence_changed"
    return {"schema": "term-impact-v1", "manifest": manifest["manifest_path"],
            "proposed_glossary": str(updated.resolve()), "review_required_cells": len(changed),
            "changes": changed, "writeback_approved": False}


def load_style_hint(path: Path | None) -> str:
    return Path(path).read_text(encoding="utf-8-sig").strip() if path is not None else ""


def prepare_pack(
    *,
    inputs: list[Path],
    term_base: Path | None,
    history_dirs: list[Path],
    target_langs: list[str],
    work_dir: Path,
    source_mode: str = "cn",
    task_mode: str = "translate",
    style_hint: str = "",
    retranslate_marked: bool = False,
    lqa_evidence: Path | None = None,
    lqa_scope: str | None = None,
) -> PackArtifacts:
    started = time.perf_counter()
    target_langs = [str(lang).upper() for lang in target_langs]
    source_mode = normalize_source_mode(source_mode)
    if task_mode not in {"translate", "review"}:
        raise ValueError("task_mode must be translate or review")
    if source_mode != "cn" and "EN" in target_langs:
        raise ValueError("source_mode cn+en/en requires EN to be a reference, not a target language")
    ledger = []
    terms = _load_terms(term_base, target_langs, ledger=ledger)
    history = _load_history(history_dirs, target_langs)
    exact_terms = {term["source"]: term for term in terms}
    rows: list[dict[str, Any]] = []
    seed_memory: dict[str, dict[str, str]] = {}
    english_column_name = ""
    english_usable = 0
    english_empty = 0
    english_chinese = 0
    english_conflicts = 0
    projects = {}

    for input_path in inputs:
        ui_policy = load_ui_policy(input_path)
        if lqa_evidence:
            root = next((p.parent for p in input_path.resolve().parents if p.name == "_work"), None)
            if root:
                projects[input_path.name] = root.name
            elif ui_policy:
                projects[input_path.name] = ui_policy["project"]
        workbook = load_workbook(input_path, read_only=True, data_only=False)
        try:
            for sheet in workbook.worksheets:
                _reset_stale_dimensions(sheet)
                iterator = sheet.iter_rows(values_only=True)
                first = next(iterator, ())
                headers = workbook_headers(first, sheet=sheet)
                id_col = _find_header(headers, {"id", "key", "索引id"})
                source_col = _find_header(headers, {header.lower() for header in SOURCE_HEADERS})
                types = type_columns(headers)
                purpose_columns = context_columns(headers)
                binding_columns = {}
                if lqa_evidence:
                    for field, aliases in (("screen", {"界面", "界面位置", "screen", "screen_id"}),
                                           ("control", {"控件", "控件id", "control", "control_id"}),
                                           ("locale", {"地区语言", "locale"})):
                        hits = [i for i, header in enumerate(headers) if header in aliases]
                        if hits:
                            binding_columns[field] = hits[0] if len(hits) == 1 else None
                marker_cols = [
                    i for i, header in enumerate(headers)
                    if header in _RETRANSLATE_HEADER_CANDIDATES or header in _RETRANSLATE_NOTE_HEADERS
                ]
                if source_col is None:
                    continue
                english_col = _find_header(headers, target_header_candidates("en"))
                if source_mode != "cn" and english_col is None:
                    raise ValueError(
                        f"source_mode {source_mode} requires an English reference column: "
                        f"{input_path.name}:{sheet.title}"
                    )
                if english_col is not None:
                    english_column_name = str(first[english_col] or "")
                language_columns = _language_columns(
                    headers,
                    target_langs,
                    excluded_columns={id_col} if id_col is not None else set(),
                )
                regions = _regions(headers, language_columns) if lqa_evidence else {}
                context = "ui" if "ui" in f"{input_path.stem} {sheet.title}".lower() else "language"
                for row_index, values in enumerate(iterator, 2):
                    source = values[source_col] if source_col < len(values) else None
                    row_id = values[id_col] if id_col is not None and id_col < len(values) else row_index
                    if source in (None, "") and (row_id in (None, "") or task_mode == "review"):
                        continue
                    if source in (None, ""):
                        raise ValueError(f"blank source text: {input_path.name}:{sheet.title}!R{row_index}")
                    current_translations = {}
                    for lang, column in language_columns.items():
                        target = values[column] if column < len(values) else None
                        if task_mode == "review":
                            current_translations[lang] = str(target or "")
                        elif target not in (None, ""):
                            raise ValueError(
                                f"target column is not empty: {input_path.name}:{sheet.title}!R{row_index}:{lang}"
                            )
                    source_text = str(source)
                    text_type = declared_type(values, types)
                    row_marked = retranslate_marked and task_mode == "review" and _is_retranslate_marked(
                        [values[col] for col in marker_cols if col < len(values)],
                        declared_type(values, (types[0], None)),
                    )
                    use_current_cn = task_mode == "review" and retranslate_marked and row_marked
                    row_context = context
                    if style_hint or text_type:
                        row_context = {"type": context}
                        if style_hint:
                            row_context["project_style"] = style_hint
                        if text_type:
                            row_context["text_type"] = text_type
                    row_context = enrich_context(row_context, source_text, purpose_columns, values)
                    if ui_policy or "screen" in purpose_columns:
                        screen_col = purpose_columns.get("screen")
                        screen = values[screen_col] if screen_col is not None and screen_col < len(values) else None
                        row_context = bind_layout(row_context, ui_policy, target_langs, screen, source_text,
                                                  "cn" if use_current_cn else source_mode)
                    if source_mode == "cn" or use_current_cn:
                        reference_en = ""
                        reference_status = "not_requested"
                    else:
                        reference_raw = values[english_col] if english_col is not None and english_col < len(values) else None
                        reference = classify_english_reference(
                            reference_raw, primary_cn=source_text if source_mode == "cn+en" else "")
                        reference_en = reference.text
                        reference_status = reference.status
                        if reference_status == "usable":
                            english_usable += 1
                        elif reference_status == "missing":
                            english_empty += 1
                        elif reference_status.startswith("conflict:"):
                            english_conflicts += 1
                        else:
                            english_chinese += 1
                        if source_mode == "en" and reference_status != "usable":
                            raise ValueError(
                                "source_mode en requires complete usable English for every row: "
                                f"{input_path.name}:{sheet.title}!R{row_index} status={reference_status}"
                            )
                    translation_source = reference_en if source_mode == "en" and not use_current_cn else source_text
                    term_hits = _term_hits(source_text, terms, context=row_context,
                                           source_en=reference_en if source_mode == "en" and not use_current_cn else None)
                    exact = exact_terms.get(source_text)
                    seedable = source_mode == "cn" and not use_current_cn and task_mode == "translate"
                    if (seedable and exact and not exact.get("senses")
                            and all(exact["translations"].get(lang) for lang in target_langs)):
                        seed_memory[source_text] = exact["translations"]
                        seed_origin = "glossary_exact"
                    elif (seedable and source_text in history and not term_hits and not text_type
                          and not (isinstance(row_context, dict) and
                                   ("ui_layouts" in row_context or purpose_columns.keys() & row_context.keys()))):
                        seed_memory[source_text] = history[source_text]
                        seed_origin = "history"
                    else:
                        seed_origin = "api"
                    row = {
                        "key": stable_row_key(input_path.name, sheet.title, row_index, row_id),
                        "id": str(row_id),
                        "source_file": input_path.name,
                        "sheet": sheet.title,
                        "row": row_index,
                        "context": row_context,
                        "cn": source_text,
                        "translation_source": translation_source,
                        "source_mode": source_mode,
                        "reference_en": reference_en,
                        "reference_en_status": reference_status,
                        "tokens": protected_tokens({"cn": source_text}),
                        "term_hits": term_hits,
                        "seed_origin": "existing" if task_mode == "review" else seed_origin,
                        "translations": current_translations,
                        **({"retranslate_marked": True} if row_marked else {}),
                    }
                    if lqa_evidence:
                        if id_col is None or id_col >= len(values) or row_id in (None, ""):
                            row["_missing_business_id"] = True
                        for field, index in binding_columns.items():
                            val = "" if index is None or index >= len(values) else str(values[index] or "").strip()
                            if index is None or val or field == "control":
                                row["_binding_" + field] = "" if val.startswith("=") else val
                        if regions:
                            row["_binding_regions"] = regions
                    rows.append(row)
        finally:
            workbook.close()

    # Cases and dialogue turns use workbook basenames, not private absolute paths.
    if len({path.name.casefold() for path in inputs}) != len(inputs) and (
            lqa_evidence or any(requires_narrative_review(row) for row in rows)):
        raise ValueError("Ambiguous workbook names for editorial cases or dialogue context")

    add_scene_context(rows)
    feedback = apply_feedback(rows, lqa_evidence, lqa_scope, target_langs, ledger=ledger, projects=projects)
    if lqa_evidence:
        for row in rows:
            for field in ("_binding_screen", "_binding_control", "_binding_locale",
                          "_binding_regions", "_missing_business_id"):
                row.pop(field, None)

    work_dir.mkdir(parents=True, exist_ok=True)
    if term_base:
        stat = term_base.stat()
        from utils.relay_runtime import atomic_json
        atomic_json(work_dir / "term_ledger.json", {
            "schema": "term-ledger-v1", "source": str(term_base.resolve()),
            "mtime_ns": stat.st_mtime_ns, "size": stat.st_size,
            "languages": target_langs, "terms": ledger,
        })
    items_path = work_dir / "items.jsonl"
    source_rows_path = work_dir / "source_rows.jsonl"
    stats_path = work_dir / "prepare_stats.json"
    _write_jsonl(items_path, rows)
    _write_jsonl(
        source_rows_path,
        [
            {
                key: row[key]
                for key in (
                    "key",
                    "id",
                    "source_file",
                    "sheet",
                    "row",
                    "cn",
                    "translation_source",
                    "source_mode",
                    "reference_en",
                    "reference_en_status",
                )
            }
            for row in rows
        ],
    )
    (work_dir / "seed_memory.json").write_text(
        json.dumps(seed_memory, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    elapsed = time.perf_counter() - started
    result = PackArtifacts(
        items_jsonl=items_path,
        source_rows_jsonl=source_rows_path,
        prepare_stats=stats_path,
        source_rows=len(rows),
        unique_items=len({
            (row["cn"], row["translation_source"], row["source_mode"])
            for row in rows
        }),
        estimated_target_cells=len(rows) * len(target_langs),
        elapsed_seconds=elapsed,
    )
    stats_path.write_text(
        json.dumps(
            {
                **asdict(result),
                "items_jsonl": str(items_path),
                "source_rows_jsonl": str(source_rows_path),
                "prepare_stats": str(stats_path),
                "source_mode": source_mode,
                "retranslate_marker_policy": RETRANSLATE_MARKER_POLICY,
                "style_hint": style_hint,
                **({"lqa_reference_counts": feedback} if lqa_evidence else {}),
                "english_reference_status": (
                    EnglishReferenceStatus(
                        column=english_column_name,
                        total_rows=english_usable + english_empty + english_chinese + english_conflicts,
                        usable_rows=english_usable,
                        empty_rows=english_empty,
                        chinese_rows=english_chinese,
                        conflicting_rows=english_conflicts,
                    ).to_dict()
                    if source_mode != "cn"
                    else None
                ),
            },
            ensure_ascii=False,
            indent=2,
            default=str,
        ),
        encoding="utf-8",
    )
    return result
