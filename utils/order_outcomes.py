"""Read-only candidate and accepted-file comparison for registered orders."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
import re
import unicodedata

from openpyxl import load_workbook

from utils import workflow_order as orders
from utils import xlsx_translation_writeback as xlsx
from utils.large_text_multilingual_gate import read_jsonl
from utils.large_text_multilingual_pack import _regions
from utils.language_config import SOURCE_HEADERS
from utils.localization_tradeoffs import copy_role, is_compact_copy
from utils.workflow_measurement import measure_run


def source_family(text):
    # Ignore case, number variants, punctuation and placeholder indices. This is
    # overlap against the named reference set, never a claim about model training.
    return re.sub(r"[\W\d_]+", "", unicodedata.normalize("NFKC", text).casefold())


@dataclass
class Outcome:
    group: tuple
    family: frozenset
    draft: str
    proposed: str
    audited: str
    sampled: bool
    local: str = ""
    correction: str | None = None
    native_key: str = ""
    verdict: dict | None = None
    reference_en: str = ""
    compact: bool = False

    @property
    def bound(self):
        return self.local == (self.correction if self.correction is not None else self.audited)


def _sample(run, path):
    plan = run.get("observation_plan")
    if plan is None:
        return set()
    rows = read_jsonl(path.parent / "source_rows.jsonl")
    if run["repair"] or plan != orders.observation_plan(len(rows)):
        raise ValueError("observation plan drift")
    return {rows[i]["key"] for i in plan["indices"]}


def _observed_headers(sheet, expected):
    """Resolve a legacy serial/ID pair only against the complete native key set."""
    try:
        return xlsx._headers(sheet)
    except ValueError:
        raw = [c.value for c in sheet[1]]
        if (not expected or len(raw) < 4 or raw[0] != "ID" or raw[-1] != "ID"
                or str(raw[1]).lower() not in SOURCE_HEADERS
                or any(str(h).lower() in {"id", "key", "索引id"} for h in raw[1:-1])):
            raise
        seen = set()
        for values in sheet.iter_rows(min_row=2, values_only=True):
            if not any(v not in ("", None) for v in values):
                continue
            rid = values[-1]
            if (str(values[0]) != str(len(seen) + 1) or not isinstance(rid, str)
                    or not rid.strip() or rid.startswith("=") or rid.isdecimal()
                    or (rid, values[1]) not in expected or rid in seen):
                raise
            seen.add(rid)
        if len(seen) != len(expected):
            raise
        return ["sequence", *(str(h or "").strip().lower() for h in raw[1:])]


def _book_names(files, wanted, explicit):
    """A rename must have one exact counterpart. No similarity or target text matching."""
    original = {name for name, _ in wanted}
    names = {p.name for p in files}
    if names == original:
        return {name: name for name in names}
    if explicit or len(original) != len(files) or len(names) != len(files):
        raise ValueError("ambiguous order books")
    matched = {name: name for name in names & original}
    signatures = {name: {title: set(keys) for (book, title), keys in wanted.items() if book == name}
                  for name in original - names}
    for path in files:
        if path.name in matched:
            continue
        wb = load_workbook(path, read_only=True, data_only=False)
        try:
            actual = {}
            for title in {t for signature in signatures.values() for t in signature} & set(wb.sheetnames):
                sheet = wb[title]
                headers = xlsx._headers(sheet)
                ids = [i for i, h in enumerate(headers) if h in {"id", "key", "索引id"}]
                sources = [i for i, h in enumerate(headers) if h in SOURCE_HEADERS or h == "中文key"]
                if len(ids) != 1 or len(sources) != 1:
                    raise ValueError("ambiguous renamed book schema")
                pairs = [(str(r[ids[0]]), r[sources[0]]) for r in sheet.iter_rows(min_row=2, values_only=True)
                         if any(v not in (None, "") for v in r)]
                if len(set(pairs)) != len(pairs):
                    raise ValueError("duplicate renamed source row")
                actual[title] = set(pairs)
            choices = [name for name, expected in signatures.items() if expected == actual]
            if len(choices) != 1 or choices[0] in matched.values():
                raise ValueError("ambiguous order books")
            matched[path.name] = choices[0]
        finally:
            wb.close()
    return matched


def _read_local(files, outcomes, mapping=None):
    """Never use a model cache as a proxy for local edits or assembly."""
    wanted = defaultdict(lambda: defaultdict(set))
    if mapping is not None and (not isinstance(mapping, dict)
                                or set(mapping) != {c.native_key for c in outcomes.values()}):
        raise ValueError("incomplete assembly map")
    for key, case in outcomes.items():
        book, sheet, rid, cn, lang = key
        if mapping is not None:
            entry = mapping[case.native_key]
            book, sheet, rid = entry["book"], entry["sheet"], entry["row"]
            if type(rid) is not int or rid < 2:
                raise ValueError("invalid physical location")
        wanted[book, sheet][rid, cn].add(key)
    by_file = _book_names(files, wanted, mapping is not None)
    for path in files:
        workbook = load_workbook(path, read_only=True, data_only=False)
        try:
            for (name, title), keys in wanted.items():
                if name != by_file[path.name]:
                    continue
                sheet = workbook[title]
                headers = _observed_headers(sheet, keys if mapping is None else None)
                ids = [i for i, h in enumerate(headers) if h in {"id", "key", "索引id"}]
                sources = [i for i, h in enumerate(headers) if h in SOURCE_HEADERS or h == "中文key"]
                if len(sources) != 1 or len(ids) > 1 or (not ids and mapping is None):
                    raise ValueError("ambiguous source or ID column")
                languages = {key[-1] for group in keys.values() for key in group}
                columns = xlsx._target_columns(headers, sorted(languages))
                english = None
                if "EN" not in languages and any(outcomes[k].reference_en for group in keys.values() for k in group):
                    english = xlsx._target_columns(headers, ["EN"])["EN"] - 1
                regions = _regions(headers, {k: v - 1 for k, v in columns.items()})
                for number, values in enumerate(sheet.iter_rows(min_row=2, values_only=True), 2):
                    rid = number if mapping is not None else str(values[ids[0]])
                    used = set()
                    for key in keys.get((rid, values[sources[0]]), ()):
                        lang, cell = key[-1], outcomes[key]
                        if (lang in used or (ids and str(values[ids[0]]) != key[2])):
                            raise ValueError("duplicate physical target or ID mismatch")
                        used.add(lang)
                        if english is not None and cell.reference_en and values[english] != cell.reference_en:
                            raise ValueError("reference English changed")
                        value = values[columns[lang] - 1]
                        if cell.local or not isinstance(value, str) or not value.strip() or value.startswith("="):
                            raise ValueError("ambiguous, non-text or missing local target")
                        cell.local = value
                        cell.group += (regions.get(lang, lang),)
        finally:
            workbook.close()
    if not all(c.local for c in outcomes.values()):
        raise ValueError("missing physical readback")


def _run_metrics(manifest, repair):
    report = measure_run(manifest)
    relay = report["relay"]
    exact = relay["journal_complete"] and relay["matches_recorded_totals"] is True
    return {"repair": repair, "phase_seconds_nonadditive": report["recorded_phase_seconds_nonadditive"],
            "active_seconds_nonadditive": {key: val["active_seconds"] for key, val in
                                            manifest.get("phase_progress", {}).items() if "active_seconds" in val},
            "run_seconds": report["native_wall_seconds_including_interruptions"],
            "request_stages": relay["stages"] if exact else None,
            "sent_requests": relay["sent_requests"] if exact else None,
            "requests_repeating_any_key": relay["requests_repeating_any_key"] if exact else None,
            "reported_tokens": relay["reported_tokens"] if exact and relay["usage_complete"] else None}


def read_accepted(state):
    """Use the same paired replay as the local gate, once per run. Keep no public raw text."""
    files = [orders._within(state, f["path"], work=False) for f in state["local"]["files"]]
    if not files or len({p.name for p in files}) != len(files):
        raise ValueError("indistinguishable local books")
    outcomes, samples, runs = {}, {}, []

    def collect(path, row, proposals, selected):
        run = state["runs"][str(path)]
        if path not in samples:
            samples[path] = _sample(run, path)
        book = files[0].name if len(files) == 1 else row["source_file"]
        family = frozenset(source_family(v) for v in {row["cn"], row.get("translation_source")} if v) - {""}
        origin = row.get("seed_origin", "unknown")
        role = copy_role(row)
        for lang, final in selected.items():
            key = (book, row["sheet"], str(row["id"]), row["cn"], lang)
            if run["repair"]:
                # Appended runs are chronological. A repair must be backed by the
                # same source and business cell, never just the same row number.
                outcomes[key].correction = final
                continue
            if key in outcomes or not key[2].strip():
                raise ValueError("non-unique publication key")
            group = (state["project"], lang, role, row["source_mode"], origin)
            outcomes[key] = Outcome(group, family, row["translations"][lang], proposals[lang],
                                    final, row["key"] in samples[path], native_key=row["key"], compact=is_compact_copy(row),
                                    reference_en=row.get("reference_en", "") if row.get("reference_en_status") == "usable" else "")
        samples[path].discard(row["key"])

    if orders._receipt(state, state["local"]["path"], observe=collect) != state["local"]:
        raise ValueError("registered release versions changed")
    if state["delivery"] and orders._receipt(state, state["delivery"]["path"], delivery=True) != state["delivery"]:
        raise ValueError("registered delivery changed")
    if len(outcomes) != state["target_cells"] or any(samples.values()):
        raise ValueError("incomplete observation")
    release = orders._read(Path(state["local"]["path"]))
    mapping = release.get("coordination", release).get("observation_map")
    _read_local(files, outcomes, mapping)
    for key, run in state["runs"].items():
        path = Path(key)
        runs.append(_run_metrics(orders._read(path), run["repair"]))
    if not all(orders._intact(v["versions"]) for v in (state["local"], state["delivery"]) if v):
        raise ValueError("evidence changed while measuring")
    return outcomes, runs


def transitions(values):
    def classify(before, after):
        if before == after:
            return "same"
        if len(before) == len(after):
            return "reworded"
        return "longer" if len(after) > len(before) else "shorter"

    label = {"proposed": "first", "audited": "audit"}
    return {f"{label.get(start, start)}_to_{label.get(end, end)}": dict(Counter(
        classify(getattr(v, start), getattr(v, end)) for v in values))
        for start, end in (("draft", "proposed"), ("proposed", "audited"), ("audited", "local"), ("draft", "local"))}


def attach_verdicts(outcomes, judgments):
    """Optional existing human decisions. Never infer semantic improvement from edit distance."""
    if not isinstance(judgments, list):
        raise ValueError("expected sampled verdicts")
    labels = {"good_unchanged", "good_equivalent", "unnecessary_growth", "good_harmed",
              "shortened_intact", "shortened_lost", "still_long", "fixed", "missed", "uncertain"}
    for item in judgments:
        key = tuple(item[k] for k in ("book", "sheet", "id", "cn", "lang"))
        cell = outcomes.get(key)
        if (cell is None or not cell.sampled or not cell.bound or cell.verdict is not None
                or (item.get("draft"), item.get("local")) != (cell.draft, cell.local)
                or not isinstance(item.get("reason"), str) or not item["reason"].strip()):
            raise ValueError("unbound or duplicate sampled verdict")
        label, mechanism, natural = (item[k] for k in ("judgment", "mechanism", "naturalness"))
        same = cell.local == cell.draft
        if (label not in labels or mechanism not in {"na", "intact", "repaired", "lost", "unresolved", "unknown"}
                or natural not in {"better", "same", "worse", "unknown"}
                or label == "good_unchanged" and not same
                or same and (label not in {"good_unchanged", "still_long", "missed", "uncertain"}
                             or mechanism in {"lost", "repaired"} or natural in {"better", "worse"})
                or label.startswith("shortened_") and len(cell.local) >= len(cell.draft)
                or label == "unnecessary_growth" and len(cell.local) <= len(cell.draft)
                or label in {"good_unchanged", "good_equivalent", "shortened_intact", "fixed"}
                and (mechanism not in {"na", "intact", "repaired"} or natural not in {"same", "better"})):
            raise ValueError("contradictory sampled verdict")
        cell.verdict = {k: item[k] for k in ("judgment", "mechanism", "naturalness")}


def scored_sample(values):
    judgments = [v.verdict for v in values if v.verdict]
    return {"cells": len(values), "stages": transitions(values), "ungraded": len(values) - len(judgments),
            **{k: dict(Counter(v[k] for v in judgments)) for k in ("judgment", "mechanism", "naturalness")}}
