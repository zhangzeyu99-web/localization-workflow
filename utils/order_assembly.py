"""Stage one CN workbook from disjoint, Excel-verified native runs. No API or publication."""
from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
import shutil
import tempfile

from openpyxl import load_workbook

from utils import large_text_multilingual_gate as gate
from utils import xlsx_translation_writeback as xlsx


def cell_matrix(rows: list, languages: list, books: set[str]) -> dict:
    # Split runs may rename a single book or compact rows. Never guess among
    # multiple books or repeated business keys using just a physical row number.
    source_books = {row["source_file"] for row in rows}
    if len(books) == len(source_books) == 1:
        single = next(iter(books))
    else:
        single = None
    matrix = {}
    for row in rows:
        if row.get("id") is None or not str(row["id"]).strip():
            raise ValueError("publication measurement requires a business ID")
        for lang in languages:
            key = (single or row["source_file"], row["sheet"], str(row["id"]), row["cn"], lang)
            if key in matrix:
                raise ValueError("ambiguous repeated business key in order scope")
            matrix[key] = row["translations"][lang]
    return matrix


def _version(path: Path) -> dict:
    stat = path.stat()
    return {"path": str(path.resolve()), "size": stat.st_size, "mtime_ns": stat.st_mtime_ns}


def native_cache(path: Path) -> tuple[list, list]:
    """Use a fresh receipt, or check older native runs in Excel without touching their outputs."""
    from utils.large_text_multilingual_runner import read_json, workflow_status
    from utils.xlsx_layout_probe import verify_excel_values

    path = path.resolve(strict=True)
    root = path.parent
    manifest = read_json(path)
    config = root / "run_config.json"
    run = read_json(config)
    snapshots = run["source_snapshot"]
    languages = manifest["inputs"]["target_languages"]
    gate_result = read_json(root / "readback_gate.json")
    if (Path(manifest["work_dir"]).resolve() != root or not workflow_status(manifest)["delivery"]["complete"]
            or len(run["arguments"]["inputs"]) != 1 or not snapshots
            or not gate_result.get("readback_verified") or gate_result.get("hard_blockers") != 0):
        raise ValueError(f"expected one completed, verified native workbook: {path}")
    source = Path(snapshots[0]["path"])
    artifacts = manifest["artifacts"]
    cache = Path(artifacts.get("final_cache") or artifacts["initial_cache"]).resolve(strict=True)
    directory = Path(manifest["delivery_dir"]).resolve(strict=True)
    bound = gate_result["cache_readback"]
    if (not cache.is_relative_to(root) or Path(bound["cache_jsonl"]).resolve() != cache
            or not bound.get("cache_matches_delivery") or bound.get("hard_blockers") != 0
            or languages != bound["target_languages"] or not languages or len(set(languages)) != len(languages)):
        raise ValueError("unbound native cache")
    files = [directory / source.name, directory / "QA摘要.xlsx"]
    paths = [path, config, cache, *files, *(Path(s["path"]) for s in snapshots)]
    versions = [_version(p) for p in paths]
    if versions[-len(snapshots):] != snapshots:
        raise ValueError("native source snapshot changed")
    receipt = root / "native_excel_acceptance.json"
    if receipt.exists():
        record = read_json(receipt)
        if (record.get("readback_verified") is not True or record.get("inputs") != versions
                or record.get("cache_readback") != bound):
            raise ValueError(f"stale native Excel receipt: {path}")
    else:
        # Older native runners have no receipt command. Require the same live checks.
        check = xlsx.verify_translation_cache(directory, cache, languages, inputs=[source])
        if check["hard_blockers"] or not check["checked_target_cells"]:
            raise ValueError("native readback mismatch")
        verify_excel_values(files)
    rows = gate.read_jsonl(cache)
    if (not rows or len(rows) != bound["checked_rows"] or len(rows) * len(languages) != gate_result["checked_target_cells"]
            or [_version(p) for p in paths] != versions):
        raise ValueError("incomplete or changed native evidence")
    return rows, languages


def assemble_rows(source: Path, languages: list[str], native: dict, edits: dict) -> tuple[list, dict]:
    """Map compact runs by ID + CN; never use run row numbers to address the original."""
    if not languages or len(set(languages)) != len(languages):
        raise ValueError("unique target languages required")
    if edits.get("output", source.name) != source.name:
        raise ValueError("edit workbook mismatch")
    changes = {}
    for change in edits.get("changes", []):
        if isinstance(change, dict):
            rid, lang, before, after, reason = (change[k] for k in ("id", "lang", "before", "after", "reason"))
            cn = change["cn"]
            if not isinstance(cn, str) or not cn.strip():
                raise ValueError("edit source missing")
        else:
            # Legacy positional edits are only bound when the complete grid is also verified.
            if not edits.get("expected"):
                raise ValueError("positional edits require the reviewed matrix")
            rid, lang, before, after, reason = change
            cn = None
        key = (str(rid), lang)
        if (key in changes or before == after or
                not all(isinstance(x, str) and x.strip() for x in (before, after, reason))):
            raise ValueError(f"duplicate or incomplete edit: {key}")
        changes[key] = cn, before, after
    book = load_workbook(source, read_only=True, data_only=False)
    try:
        if len(book.worksheets) != 1:
            raise ValueError("split assembly requires a single source sheet")
        sheet = book.worksheets[0]
        headers = xlsx._headers(sheet)
        ids = [i for i, h in enumerate(headers) if h in {"id", "key", "索引id"}]
        if len(ids) != 1:
            raise ValueError("one business ID column required")
        cn_col = xlsx._find_source_column(headers) - 1
        targets = xlsx._target_columns(headers, languages)
        grid = [list(row) for row in sheet.iter_rows(values_only=True)]
        title = sheet.title
    finally:
        book.close()
    rows, used, seen = [], set(), set()
    protected = Counter()
    revised = applied = 0
    for number, values in enumerate(grid[1:], 2):
        rid, cn = values[ids[0]], values[cn_col]
        if cn in (None, ""):
            continue
        if (rid is None or not str(rid).strip() or str(rid) in seen or not isinstance(cn, str)
                or not cn.strip() or cn.startswith("=") or str(rid).startswith("=")):
            raise ValueError(f"ambiguous source or ID: {title}!R{number}")
        seen.add(str(rid))
        result = {}
        for lang, col in targets.items():
            key = (source.name, title, str(rid), cn, lang)
            edit = changes.pop((str(rid), lang), None)
            value = values[col - 1]
            if value not in (None, ""):
                if key in native or edit or not isinstance(value, str) or value.startswith("="):
                    raise ValueError(f"protected target conflict: {rid}:{lang}")
                protected[lang] += 1
            else:
                value = native.get(key)
                if not isinstance(value, str) or not value.strip():
                    raise ValueError(f"missing native translation: {rid}:{lang}")
                used.add(key)
                if edit:
                    edit_cn, before, after = edit
                    if edit_cn is not None and cn != edit_cn:
                        raise ValueError(f"edit source mismatch: {rid}:{lang}")
                    if value == before:
                        value = after
                        revised += 1
                    elif value == after:
                        applied += 1  # The native run already incorporated this correction.
                    else:
                        raise ValueError(f"stale edit: {rid}:{lang}")
                values[col - 1] = value
            if not value.strip() or xlsx.cell_text_issues(value):
                raise ValueError(f"invalid translation: {rid}:{lang}")
            result[lang] = value
        rows.append({"key": f"{source.name}::{title}::{rid}::{number}", "source_file": source.name,
                     "sheet": title, "row": number, "id": str(rid), "cn": cn, "translations": result})
    if not rows or not used or used != native.keys() or changes:
        raise ValueError("empty scope, unrelated native translations or unused edits")
    if "expected" in edits and grid != edits["expected"]:
        raise ValueError("assembled values differ from reviewed matrix")
    return rows, {"protected_by_language": dict(protected), "new_cells": len(used),
                  "post_translation_edits": revised, "already_applied_edits": applied}


def stage_order(source: Path, manifests: list[Path], languages: list[str], work_dir: Path,
                term_base: Path, edits_path: Path | None = None) -> dict:
    from utils.large_text_multilingual_pack import _load_terms, _term_hits, _write_jsonl
    from utils.large_text_multilingual_runner import write_json
    from utils.xlsx_layout_probe import verify_excel_values

    work_dir = work_dir.resolve()
    project_work = next((p for p in reversed(work_dir.parents) if p.name == "_work"), None)
    if project_work is None or work_dir.exists():
        raise ValueError("stage-order requires a new directory under _work")
    source = source.resolve(strict=True)
    if (not source.is_relative_to(project_work.parent) or not manifests
            or any(not p.resolve().is_relative_to(project_work) for p in manifests)
            or (edits_path and not edits_path.resolve().is_relative_to(project_work.parent))):
        raise ValueError("source, native runs and reviewed edits must belong to the same project")
    inputs = [p for p in (source, term_base, edits_path) if p is not None]
    before = [_version(p) for p in inputs]
    edits = json.loads(edits_path.read_text(encoding="utf-8-sig")) if edits_path else {}
    if edits_path and (not isinstance(edits, dict) or not isinstance(edits.get("changes"), list)):
        raise ValueError("expected a reviewed changes list")
    name = edits.get("output", source.name)
    if Path(name).name != name or ":" in name or not name.lower().endswith(".xlsx"):
        raise ValueError("invalid output name")
    native, contexts = {}, {}
    for path in manifests:
        batch, langs = native_cache(path)
        if len({row["source_file"] for row in batch}) != 1:
            raise ValueError("split assembly requires a single workbook per batch")
        cells = cell_matrix(batch, langs, {name})
        if native.keys() & cells.keys():
            raise ValueError("overlapping native batches")
        native.update(cells)
        for row in batch:
            if row.get("source_mode", "cn") not in {"cn", "cn+en"} or gate.unresolved_review_detail(row):
                raise ValueError("unresolved review or non-CN native scope")
            key = (row["sheet"], str(row["id"]), row["cn"])
            ctx = row.get("context") or {}
            if key in contexts:
                prior = contexts[key]
                if (isinstance(prior, dict) and isinstance(ctx, dict)
                        and any(prior.get(k) != ctx.get(k) for k in ("text_type", "screen", "locale"))):
                    raise ValueError(f"conflicting native contexts: {row['id']}")
            contexts[key] = ctx
    terms = _load_terms(term_base, languages)
    work_dir.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=work_dir.parent) as tmp:
        stage = Path(tmp) / "order"
        bound = stage / "source_binding" / name
        bound.parent.mkdir(parents=True)
        shutil.copyfile(source, bound)
        rows, counts = assemble_rows(bound, languages, native, edits)
        for row in rows:
            ctx = contexts.get((row["sheet"], row["id"], row["cn"]), {})
            row.update(context=ctx, term_hits=_term_hits(row["cn"], terms))
        cache = stage / "assembled.jsonl"
        _write_jsonl(cache, rows)
        lint = gate.cache_lint(cache, target_langs=languages, term_base=term_base)
        if lint["hard_blockers"]:
            raise ValueError(f"assembly lint blocked: {lint['hard_by_type']} {lint['issues'][:2]}")
        out = stage / "candidate"
        written = xlsx.write_translation_workbooks(inputs=[bound], cache_jsonl=cache, target_langs=languages,
                                                   output_dir=out, fill_blanks_only=True)
        checks = gate.readback_gate(out, target_langs=languages)
        bind = xlsx.verify_translation_cache(out, cache, languages, inputs=[bound])
        if (written.written_cells != counts["new_cells"] or checks["hard_blockers"]
                or not bind["cache_matches_delivery"] or bind["hard_blockers"]
                or checks["checked_target_cells"] != len(rows) * len(languages)
                or bind["checked_target_cells"] != checks["checked_target_cells"]):
            raise ValueError(f"assembly readback failed: {checks['hard_by_type']} {bind['issues'][:2]}")
        normal, = verify_excel_values([out / name])
        if not normal.get("normal_open") or not normal.get("cells"):
            raise ValueError("missing Excel readback")
        result = {"state": "candidate", **counts, "checked_target_cells": bind["checked_target_cells"],
                  "checked_protected_cells": bind["checked_protected_cells"], "normal_open": normal["normal_open"],
                  "excel_cells": normal["cells"], "candidate": str(work_dir / "candidate" / name)}
        if [_version(p) for p in inputs] != before:
            raise ValueError("assembly inputs changed during readback")
        write_json(stage / "assembly.json", result)
        stage.rename(work_dir)
    return result
