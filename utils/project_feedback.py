"""Bind reviewed decisions to one project revision and physical translation cell.

Only bounded rules belong in language prompts. Provenance, measurements and
writeback decisions stay in the local pack and its read-only follow-up report.
"""
from __future__ import annotations

from collections import Counter, defaultdict
import re

from utils.localization_quality_policy import is_spoken_turn, known_label, purpose_fields
from utils.localization_tradeoffs import copy_role, is_compact_copy

_FIELDS = {"sheet", "key", "row", "cn", "target", "role", "text_type", "source_mode", "reference_en",
           "screen", "scene", "speaker", "addressee", "feature", "series", "confirmed",
           "copy", "layout", "term", "relationship", "address", "fit"}
_IDENTITY = ("scene", "speaker", "addressee", "feature", "series")
_RELATIONS = {"friends", "siblings", "colleagues", "strangers", "rivals", "parent_to_child",
              "child_to_parent", "superior_to_subordinate", "subordinate_to_superior"}


def _require(condition, message):
    if not condition:
        raise ValueError("Invalid project memory: " + message)


def layout_snapshot(sources):
    from pathlib import Path
    from utils.project_ui_policy import load_ui_policy

    return [load_ui_policy(Path(source)) for source in sources]


def validate_feedback_pack(root, config):
    """The launch record is independent of the replaceable manifest and report."""
    from utils.large_text_multilingual_runner import read_json
    from utils.workflow_order_binding import prepared_versions

    args = config.get("arguments", {})
    if not args.get("lqa_evidence") and "feedback_binding" not in config:
        expected = len(args.get("inputs", [])) + sum(bool(args.get(k)) for k in ("term_base", "glossary_receipt"))
        if (args.get("lqa_scope") or len(config.get("source_snapshot", [])) > expected
                or "lqa_reference_counts" in read_json(root / "prepare_stats.json")):
            raise ValueError("Missing project feedback binding")
        return None
    receipt = config.get("feedback_binding", {})
    sources = [entry["path"] for entry in config["source_snapshot"][:len(args["inputs"])]]
    if not args.get("lqa_evidence") or not sources or receipt.get("layouts") != layout_snapshot(sources):
        raise ValueError("Project feedback layout policy changed; verify the original controls")
    if (receipt.get("scope") != args.get("lqa_scope") or not receipt.get("scope")
            or receipt.get("pack") != prepared_versions(root)):
        raise ValueError("Missing or changed project feedback pack; inspect before recovery")
    return receipt["pack"][0]


def qa_metrics(receipt):
    return {"Bound project feedback (cells)": receipt["cells"],
            "Game retest still needed (cells)": receipt["retest_cells"]}


def check_feedback_qa(path, receipt):
    from openpyxl import load_workbook

    expected = qa_metrics(receipt)
    book = load_workbook(path, read_only=True, data_only=False)
    try:
        matches = [(key, value) for key, value in book["Summary"].iter_rows(max_col=2, values_only=True)
                   if key in expected]
        if (len(matches) != len(expected) or any(type(v) is not int for _, v in matches)
                or dict(matches) != expected):
            raise ValueError("Project feedback differs from QA summary")
    finally:
        book.close()


def merge_followup(bound, report, scope, *, single_book):
    """Same identity as the ordered physical scope, with later repairs replacing one cell only."""
    def issues(item):
        return {(obs["scope"], obs["kind"], obs["screen"], obs.get("issue_id") or obs["original"])
                for obs in item.get("observations", [])}

    selected = {}
    for item in report["cells"]:
        key = ("" if single_book else item["source_file"], item["sheet"], str(item["id"]).strip())
        cell = (*key, None, item["lang"])
        if cell not in scope:
            cell = (*key, item["row"], item["lang"])
        _require(cell in scope and cell not in selected, "ambiguous feedback cell in handoff")
        if cell in bound:
            previous = bound[cell]
            _require(issues(previous) <= issues(item) and previous.get("cn") == item.get("cn"),
                     "repair changed the original feedback scope")
            if previous.get("decision", {}).get("copy") == "preserve":
                _require(previous["final"] == item["final"], "repair changed protected text")
        selected[cell] = item
    _require((bound.keys() & scope) <= selected.keys(), "repair omitted the original feedback")
    bound.update(selected)


def index_terms(ledger):
    entries = defaultdict(list)
    for row in ledger:
        entries[row["source"]].append(row)
    return entries


def resolve_term(term, hits, ledger, lang, locale, screen):
    """Check actual selected sense AND its version; a matching spelling is insufficient."""
    if not isinstance(term, dict) or set(term) != {"source", "target", "concept_id", "version"}:
        return False
    if not all(isinstance(v, str) and v.strip() for v in term.values()):
        return False

    def matches(item):
        return (item.get("source") == term["source"] and item.get("concept_id") == term["concept_id"]
                and item.get("translations", {}).get(lang) == term["target"]
                and item.get("enforcement") != "pending" and lang not in item.get("ambiguous_languages", ())
                and item.get("locale", locale) == locale and item.get("screen", screen) == screen
                and item.get("target_regions", {}).get(lang, locale.lower()) == locale.lower())

    active = [hit for hit in hits if matches(hit)]
    if len(active) != 1:
        return False
    candidates = [entry for entry in ledger.get(term["source"], ()) if matches(entry)
                  and all(entry.get(field, "") == active[0].get(field, "")
                          for field in ("category", "usage", "screen", "locale"))]
    return len(candidates) == 1 and candidates[0].get("version") == term["version"]


def _name_matches(record, hits, lang, target):
    """Only a confirmed standalone display name pins the literal form, never a word in dialogue."""
    term = record["term"]
    if record["role"] != "name" or record["cn"] != term["source"]:
        return True
    return target == term["target"] or any(
        hit["source"] == term["source"] and hit.get("concept_id") == term["concept_id"]
        and target in hit.get("accepted_variants", {}).get(lang, ()) for hit in hits)


def _resolve(record, lookup, lang, locale):
    _require(isinstance(record, dict) and not set(record) - _FIELDS
             and record.get("confirmed") is True, "unconfirmed or unexpected scope")
    _require(all(isinstance(record.get(k), str) and record[k].strip() for k in
                 ("sheet", "key", "cn", "text_type", "source_mode", "role")), "missing identity")
    candidates = lookup.get((record["sheet"], record["key"]), ())
    _require(len(candidates) == 1, "missing or ambiguous business ID")
    row, = candidates
    ctx, text_type = purpose_fields(row)
    role = copy_role(row)
    expected = dict(cn=row["cn"], source_mode=row["source_mode"], role=role, text_type=text_type,
                    target=row["translations"].get(lang, ""))
    if row["source_mode"] in ("en", "cn+en"):
        _require(row.get("reference_en_status") == "usable", "unresolved English reference")
        expected["reference_en"] = row["reference_en"]
    if ctx.get("screen") or row.get("_binding_screen"):
        expected["screen"] = ctx.get("screen") or row["_binding_screen"]
    for key in _IDENTITY:
        if key in ctx:
            expected[key] = ctx[key]
    _require(type(record.get("row")) is int and row["row"] == record["row"]
             and not row.get("_missing_business_id") and not row.get("retranslate_marked")
             and isinstance(row["context"], dict) and role != "general"
             and row.get("_binding_locale", ctx.get("locale", locale)) == locale
             and all(record.get(k) == v for k, v in expected.items())
             and not (set(record) & ({*_IDENTITY, "screen", "reference_en"} - set(expected))),
             "position, source, locale, type, context or target changed")
    if role == "story":
        _require(known_label(ctx.get("scene")), "missing scene")
    else:
        _require(known_label(expected.get("screen")) or known_label(expected.get("feature")), "missing use")
    _require(lang not in row.get("project_memory", {}), "duplicate decision")
    return row


def _frame(record, observations):
    """A frame measures the observed text, not a later suggestion or an unrelated control."""
    from utils.ui_fit_risk import measured_sample

    fit = record["fit"]
    _require(isinstance(fit, dict) and set(fit) == {
        "issue_id", "control", "font", "font_px", "width_px", "longest_values", "longest_confirmed", "rendered",
    }, "expected a complete single-line measurement")
    _require(all(isinstance(fit[key], str) and known_label(fit[key]) for key in ("issue_id", "control", "font"))
             and all(type(fit[key]) is int and fit[key] > 0 for key in ("font_px", "width_px"))
             and fit["longest_confirmed"] is True and isinstance(fit["longest_values"], list)
             and record.get("layout") in ("fixed", "flexible"), "invalid control or font measurement")
    matching = [obs for obs in observations if obs.get("issue_id") == fit["issue_id"]]
    _require(len(matching) == 1, "missing or ambiguous video frame")
    obs, = matching
    _require(all(obs.get(field, fit["control"]) == fit["control"] for field in ("control", "control_id")),
             "observation control changed")
    _require(all(obs.get(k) == record[k] for k in ("key", "sheet", "cn", "role", "screen"))
             and record["target"] and record["target"] == obs.get("original")
             and isinstance(obs.get("batch_id"), str) and known_label(obs["batch_id"])
             and isinstance(obs.get("timestamp"), str)
             and re.fullmatch(r"\d+:[0-5]\d(?::[0-5]\d)?(?:\.\d+)?", obs["timestamp"])
             and type(obs.get("available_width_px")) is int and obs["available_width_px"] > 0,
             "frame, screen, observed text or available width changed")
    _require(measured_sample(record["target"], fit["longest_values"]) == fit["rendered"],
             "measured rendering does not match the longest values")
    return {**fit, **{k: obs[k] for k in ("batch_id", "timestamp", "available_width_px", "kind", "retest")}}


def bind_memory(data, lookup, ledger, counts):
    from utils.large_text_multilingual_gate import pair_integrity_issues

    lang = data["lang"]
    locale = data["scope"].split("@")[2]
    terms = index_terms(ledger)
    for record in data.get("project_memory", []):
        row = _resolve(record, lookup, lang, locale)
        ctx = row["context"]
        rule = {}
        if "copy" in record:
            policy = record["copy"]
            _require(policy in ("preserve", "review"), "unknown copy policy")
            if policy == "preserve":
                retest = ctx.get("screen_evidence", {}).get("translations", {}).get(lang, {})
                _require(row["seed_origin"] == "existing" and record["target"].strip()
                         and retest.get("retested_text", record["target"]) == record["target"]
                         and not pair_integrity_issues(row, lang, record["target"]),
                         "preserved wording is missing or conflicts with QA")
            rule["copy"] = policy
        if "layout" in record:
            layout = record["layout"]
            _require(is_compact_copy(row)
                     and known_label(record.get("screen")) and layout in ("fixed", "flexible"),
                     "layout needs a verified UI control")
            layouts = ctx.setdefault("ui_layouts", {"translations": {}})["translations"]
            _require(layouts.setdefault(lang, layout) == layout, "contradictory layout evidence")
            rule["layout"] = layout
        if "relationship" in record or "address" in record:
            _require(is_spoken_turn(row) and known_label(ctx.get("speaker")) and known_label(ctx.get("addressee"))
                     and ctx["speaker"] != ctx["addressee"] and isinstance(record.get("relationship"), str)
                     and record["relationship"] in _RELATIONS and record.get("address") in ("familiar", "formal", "neutral"),
                     "unknown or ambiguous speaker relationship")
            rule.update(relationship=record["relationship"], address=record["address"])
        if "term" in record:
            _require(resolve_term(record["term"], row["term_hits"], terms, lang, locale, record.get("screen")),
                     "term sense or version changed")
            if record.get("copy") == "preserve":
                _require(_name_matches(record, row["term_hits"], lang, record["target"]),
                         "protected name conflicts with its selected term")
            rule["term_source"] = record["term"]["source"]
        if "fit" in record:
            frame = _frame(record, data.get("observations", []))
            _require(row.get("_binding_control", frame["control"]) == frame["control"], "control changed")
            record = {**record, "fit": frame}
            counts["frames_bound"] += 1
            if frame["kind"] == "translation":
                rule["measured_reference"] = ("too_wide" if frame["width_px"] > frame["available_width_px"]
                                              else "within_width")
        _require(rule, "no applicable rule")
        revision = data["review_revision"]
        row.setdefault("project_memory", {})[lang] = {
            "scope": data["scope"], "review_revision": revision, **record,
        }
        # A changed source, authority or project revision invalidates only this language's proof.
        rule["_binding"] = [data["scope"], revision, row["key"], record.get("term", {}).get("version")]
        ctx.setdefault("project_rules", {"translations": {}})["translations"][lang] = rule
        if row["seed_origin"] == "history":
            row["seed_origin"] = "api"
        counts["memory_bound"] += 1


def memory_issue(row, lang, target, ledger):
    ctx, text_type = purpose_fields(row)
    decision = row.get("project_memory", {}).get(lang)
    rule = ctx.get("project_rules", {}).get("translations", {}).get(lang)
    if not decision and not rule:
        return None
    if (not decision or not rule or decision.get("key") != row.get("id") or decision.get("sheet") != row.get("sheet")
            or decision.get("cn") != row.get("cn") or decision.get("row") != row.get("row")
            or decision.get("text_type") != text_type or decision.get("role") != copy_role(row)
            or any(decision.get(key) != ctx.get(key) for key in _IDENTITY)
            or ("screen" in ctx and decision.get("screen") != ctx["screen"])
            or any(decision.get(k) != rule.get(k) for k in ("copy", "layout", "relationship", "address"))
            or decision.get("source_mode") != row.get("source_mode", "cn")
            or decision.get("reference_en", "") != row.get("reference_en", "")
            or rule.get("_binding") != [decision.get("scope"), decision.get("review_revision"), row.get("key"),
                                        decision.get("term", {}).get("version")]):
        return "project_binding_changed", "Project decision or binding no longer matches the cache"
    if decision.get("copy") == "preserve" and target != decision["target"]:
        return "project_lock_changed", "Protected target changed; resolve the conflict before publishing"
    if "term" in decision:
        if not resolve_term(decision["term"], row["term_hits"], ledger, lang,
                            decision["scope"].split("@")[2], decision.get("screen")):
            return "project_term_evidence_changed", "Reconfirm project term sense and version"
        if not _name_matches(decision, row["term_hits"], lang, target):
            return "project_name_changed", "Display name differs from the selected term and approved variants"
    return None


def feedback_report(originals, finals):
    """Join confirmed evidence to the actual chosen text, never to the draft alone."""
    fields = ("source_file", "sheet", "row", "id", "cn", "source_mode", "reference_en",
              "project_memory", "lqa_links", "editorial_links", "context")
    by_key = {row["key"]: row for row in finals}
    _require(len(by_key) == len(finals) and len({r["key"] for r in originals}) == len(originals),
             "ambiguous selection")
    _require(len(originals) == len(finals), "final binding changed")
    cells = []
    for origin in originals:
        decisions = origin.get("project_memory", {})
        observations = origin.get("lqa_links", {})
        examples = origin.get("editorial_links", {})
        for lang in sorted(set(decisions) | set(observations) | set(examples)):
            row = by_key.get(origin["key"])
            _require(row and all(origin.get(k) == row.get(k) for k in fields), "final binding changed")
            final = row["translations"].get(lang)
            _require(isinstance(final, str) and final.strip(), "missing final wording")
            decision = decisions.get(lang, {})
            before = origin.get("translations", {}).get(lang, "")
            _require(decision.get("copy") != "preserve" or before == final, "protected text changed")
            links = observations.get(lang, [])
            frame = decision.get("fit")
            status = "not_measured"
            if frame:
                if before != final:
                    status = "remeasure_changed_text"
                elif frame["width_px"] > frame["available_width_px"]:
                    status = "review_overflow"
                else:
                    status = "width_only"
            links = [{**link, "retest_matches_final": link["retest"] == "passed" and
                      (link["approved_reference"] if link["kind"] == "translation" else link["original"]) == final}
                     for link in links]
            cells.append({**{k: row[k] for k in ("source_file", "sheet", "row", "id", "key", "cn")},
                          "lang": lang, "before": before, "final": final, "decision": decision,
                          "frame_status": status, "observations": links, "example": examples.get(lang),
                          "retest_needed": status in {"remeasure_changed_text", "review_overflow"}
                          or any(not link["retest_matches_final"] for link in links)})
    return {"schema": "project-followup-v1", "writeback_approved": False,
            "retest_cells": sum(c["retest_needed"] for c in cells),
            "frame_status": dict(Counter(c["frame_status"] for c in cells)), "cells": cells}
