"""Read-only, original-order observation. No requests, retries, reminders or external delivery."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from statistics import median
from zipfile import BadZipFile

from utils import workflow_order as orders
from utils.order_outcomes import attach_verdicts, read_accepted, scored_sample, transitions


@dataclass
class _Cohort:
    rows: list
    groups: dict
    sources: set
    invalid: int
    followup: dict
    workload: dict


def _at(value):
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        raise ValueError("observation requires time zones")
    return stamp


def _timeline(state, now):
    history = state["history"]
    if (len(history) != state["revision"] or not history or history[0]["event"] != "open"
            or history[0]["at"] != state["created"] or now.tzinfo is None):
        raise ValueError("missing opening event")
    last = _at(state["created"])
    due = history[0].get("promised_by")
    wait = Counter()
    events = Counter()
    active = "queue"
    stopped = False
    held = offered = False
    first_risk = None

    def accumulate(at):
        if at < last or at > now:
            raise ValueError("unordered events")
        name = "handoff" if offered else "hold" if held else active
        if at != last and not stopped:
            wait[name] += (at - last).total_seconds()

    last_run = max((e["revision"] for e in history if e["event"] in {"start", "resume"}), default=0)
    for i, event in enumerate(history, 1):
        at, name = _at(event["at"]), event["event"]
        if event["revision"] != i:
            raise ValueError("revision gap")
        accumulate(at)
        last = at
        events[name] += 1
        if name == "report":
            if not first_risk and {"deadline_at_risk_no_eta", "forecast_exceeds_promise"} & set(event.get("alerts", [])):
                first_risk = at.isoformat()
        elif name == "offer":
            offered = True
        elif name in {"accept", "withdraw"}:
            offered = False
        elif name in {"hold", "release"}:
            held = name == "hold"
        elif name in {"start", "resume"}:
            run = state["runs"].get(event["manifest"], {})
            active = "repair" if run.get("repair") else "native"
        elif name == "interrupted":
            active = "recovery_wait"
        elif name in {"native_done", "reconcile"}:
            pending = i < last_run or any(r["phase"] == "planned" for r in state["runs"].values())
            active = "queue" if pending or event.get("new_task_dir") else "acceptance"
        elif name == "repair":
            active = "repair_queue"
        elif name == "local":
            stopped = state["endpoint"] == "local"
            active = "review_wait" if state["endpoint"] == "review_first" else "delivery_wait"
        elif name == "delivered":
            stopped = True
        elif name not in {"open", "plan"}:
            raise ValueError("unknown event")
        if name == "delivered" or (stopped and name == "local"):
            end = at
    accumulate(now)
    if (events["local"] != int(bool(state["local"])) or events["delivered"] != int(bool(state["delivery"]))
            or events["open"] != 1 or held != bool(state["hold"]) or offered != bool(state["offer"])):
        raise ValueError("history conflicts with order")
    return {"elapsed_seconds": sum(wait.values()), "seconds": dict(wait), "original_due_at": due,
            "original_late": (end if stopped else now) > _at(due) if due else None,
            "first_risk_report": first_risk, "handoffs": events["accept"], "resumes": events["resume"],
            "repair_rounds": events["repair"], "finished_at": end.isoformat() if stopped else None}


def _ratio(values):
    known = [v for v in values if v is not None]
    return {"passed": sum(known), "known": len(known), "unknown": len(values) - len(known),
            "rate": round(sum(known) / len(known), 6) if known and len(known) == len(values) else None}


def _facts(row, evidence, now):
    """A system alert or a local report entry alone is not evidence the user was warned."""
    if not evidence:
        return
    if (row["source_revision"] != evidence.get("source_revision") or row["revision"] != evidence.get("revision")
            or type(evidence.get("revision")) is not int
            or not isinstance(evidence.get("reference"), str) or not evidence["reference"].strip()):
        raise ValueError("stale or unscoped evidence")
    if "eligible" in evidence:
        if type(evidence["eligible"]) is not bool:
            raise ValueError("invalid eligibility evidence")
        row["eligible"] = evidence["eligible"]
    if "reminders" in evidence:
        count = evidence["reminders"]
        if type(count) is not int or count < 0 or row.get("eligible") is not True:
            raise ValueError("invalid reminder evidence")
        if row["completed"] or row["original_late"] or count:
            row["unprompted"] = row["completed"] and count == 0
    if "foreseeable_at" in evidence:
        if not row["original_due_at"] or not row["original_late"]:
            raise ValueError("delay evidence requires an original missed deadline")
        when = _at(evidence["foreseeable_at"])
        due = _at(row["original_due_at"])
        if not _at(row["created"]) <= when < due or when > now:
            raise ValueError("invalid delay evidence")
        if "warning_at" in evidence:
            warning = _at(evidence["warning_at"])
            if (not when <= warning <= now or evidence.get("no_warning_verified") is True
                    or row["finished_at"] and warning > _at(row["finished_at"])):
                raise ValueError("invalid warning evidence")
            row["early_warning"] = warning < due
        elif evidence.get("no_warning_verified") is True and now >= due:
            row["early_warning"] = False
    elif "warning_at" in evidence or "no_warning_verified" in evidence:
        raise ValueError("missing foreseeable evidence")


def _summary(cohort):
    rows = cohort.rows
    missing = [None] * cohort.invalid
    return {"orders": len(rows), "invalid_records": cohort.invalid,
            "completed": sum(r["completed"] for r in rows),
            "delivered": sum(r["phase"] == "delivered" for r in rows),
            "accepted_cells": sum(r["accepted_cells"] for r in rows),
            "final_evidence_cells": sum(r["final_evidence_cells"] for r in rows),
            "unresolved_releases": sum(r["phase"] in {"inspect_release", "stale_evidence"} for r in rows),
            "unprompted": _ratio(missing + [r.get("unprompted") for r in rows if r.get("eligible") is not False]),
            "early_warning": _ratio(missing + [r.get("early_warning") for r in rows if r["original_late"] is True]),
            "phases": dict(Counter(r["phase"] for r in rows))}


def _editing(cases):
    """Describe actual paired drafts. A longer or shorter value is not a verdict."""
    groups = defaultdict(list)
    for cell in cases.values():
        groups[cell.group].append(cell)
    return [{**_group(group), "cells": len(cells), "stages": transitions(cells),
             "raw_chars": {step: sum(len(getattr(c, step)) for c in cells)
                           for step in ("draft", "proposed", "audited", "local")},
             "reverted_to_draft": sum(
                 (c.proposed != c.draft or c.audited != c.draft) and c.local == c.draft for c in cells),
             "growth_remaining": sum(len(c.local) > len(c.draft) for c in cells)}
            for group, cells in sorted(groups.items())]


def _inspect(state, now):
    view = orders.snapshot(state, now=now, runtime=state["runtime"])
    phase = view["phase"]
    row = {key: state[key] for key in ("key", "source_revision", "revision", "endpoint", "created")}
    row.update(_timeline(state, now), project=Path(state["project"]).name, version=state["runtime"]["base"],
               phase=phase, completed=phase in {"delivered", "local_accepted"}, accepted_cells=0,
               planned_sample_cells=0, held_out_cells=None, settlement=None, final_evidence_cells=0)
    cases = {}
    if state["local"] and phase != "stale_evidence":
        try:
            cases, runs = read_accepted(state)
        except (OSError, ValueError, KeyError, IndexError, AttributeError, TypeError, BadZipFile):
            row.update(phase="inspect_release", completed=False)
        else:
            row.update(accepted_cells=len(cases), stages=transitions(cases.values()), runs=runs,
                       final_evidence_cells=sum(c.bound for c in cases.values()),
                       repair_cells=sum(c.correction is not None for c in cases.values()),
                       planned_sample_cells=sum(c.sampled for c in cases.values()))
            if row["final_evidence_cells"] != len(cases):
                row.update(phase="inspect_release", completed=False)
            else:
                row["editing"] = _editing(cases)
    if not row["completed"]:
        row["finished_at"] = None
    if row["phase"] in {"inspect_release", "stale_evidence"}:
        row["action"] = "check_evidence"
    elif view["action"]:
        row["action"] = view["action"]
    row["report_now"] = view["report_now"] or row["phase"] == "inspect_release"
    row["next_check_at"] = view["next_check_at"]
    return row, cases


def _followup(row, cases, facts, now, followup):
    """Only a closed observation window with complete feedback can establish a zero."""
    check = facts.get("followup") if facts else None
    if check is None:
        return
    days = check.get("days")
    if (type(days) is not int or days not in range(1, 366) or not row["completed"]
            or check.get("complete") is not True or not isinstance(check.get("issues"), list)
            or not _at(row["finished_at"]) + timedelta(days=days) <= _at(check["checked_until"]) <= now):
        raise ValueError("invalid or incomplete followup window")
    by_id = {(book, sheet, rid, lang): case for (book, sheet, rid, _, lang), case in cases.items()}
    if len(by_id) != len(cases):
        raise ValueError("ambiguous issue location")
    seen = set()
    start = _at(row["finished_at"])
    end = start + timedelta(days=days)
    for issue in check["issues"]:
        key = tuple(issue[k] for k in ("book", "sheet", "id", "lang"))
        kind = issue["kind"]
        if (key not in by_id or kind not in {"ui", "language"} or (key, kind) in seen
                or not issue.get("reported_at") or not start <= _at(issue["reported_at"]) < end):
            raise ValueError("duplicate or unmatched issue")
        seen.add((key, kind))
        followup[(by_id[key].group, row["endpoint"], days)][kind] += 1
    for case in cases.values():
        followup[(case.group, row["endpoint"], days)]["cells"] += 1


def _group(group):
    project, lang, role, mode, origin, locale = group
    return {"project": Path(project).name, "language": lang, "role": role, "source_mode": mode,
            "origin": origin, "locale": locale, "review": "full/all"}


def _rework(current, prior):
    def rates(counts, total):
        if not counts:
            return None
        return {"cells": counts["cells"], "eligible_cells": total,
                **{kind: round(1000 * counts[kind] / total, 3) if counts["cells"] == total else None
                   for kind in ("ui", "language")}}

    groups, previous = current.followup, prior.followup
    denominators = [Counter((group, row["endpoint"]) for group, entries in cohort.groups.items()
                            for _, row in entries) for cohort in (current, prior)]
    comparable = _comparable(current, prior)
    result = []
    for key in sorted(groups.keys() | previous.keys()):
        group, endpoint, days = key
        recent, old = groups[key], previous[key]
        a, b = (denom[group, endpoint] for denom in denominators)
        matched = comparable and recent["cells"] == a and old["cells"] == b and a and b
        delta = {kind: (round(recent[kind] * b / (a * old[kind]) - 1, 6)
                        if matched and old[kind] else None) for kind in ("ui", "language")}
        result.append({**_group(group), "endpoint": endpoint, "days": days, "unit": "per_1000_cells",
                       "baseline": rates(old, b), "current": rates(recent, a),
                       "change_fraction": delta})
    return result


def _comparable(current, prior):
    return bool(not current.invalid and not prior.invalid and current.rows and prior.rows
                and all(r["completed"] for r in current.rows + prior.rows)
                and min(_at(r["created"]) for r in current.rows) >= max(_at(r["finished_at"]) for r in prior.rows))


def _speed(current, prior):
    """Never allocate mixed-order time pro rata across languages or roles."""
    def metrics(rows):
        def per_order(key):
            totals = []
            for row in rows:
                if any(run[key] is None for run in row["runs"]):
                    return None
                totals.append(sum(run[key] for run in row["runs"]))
            return median(totals)

        return {"orders": len(rows), "median_elapsed_seconds": median(r["elapsed_seconds"] for r in rows),
                "median_handoff_seconds": median(r["seconds"].get("handoff", 0) for r in rows),
                "median_repair_cells": median(r["repair_cells"] for r in rows),
                "median_requests": per_order("sent_requests"),
                "median_repeat_requests": per_order("requests_repeating_any_key"),
                "median_reported_tokens": per_order("reported_tokens"), "settlement": None}

    if not _comparable(current, prior):
        return []
    comparisons = []
    for key in sorted(current.workload.keys() & prior.workload.keys()):
        endpoint, groups = key
        comparisons.append({"endpoint": endpoint, "mix": [{**_group(g), "cells": n} for g, n in groups],
                            "baseline": metrics(prior.workload[key]), "current": metrics(current.workload[key])})
    return comparisons


def _cohort(paths, facts, now, faces):
    rows, grouped, sources, followup = [], defaultdict(list), set(), defaultdict(Counter)
    workload = defaultdict(list)
    broken = 0
    for path in paths:
        try:
            version = orders._file_version(path)
            state = orders.load_order(path)
            row, cases = _inspect(state, now)
            if version != orders._file_version(path):
                raise ValueError("order changed; inspect again")
        except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError, OverflowError):
            broken += 1
            continue
        note = facts.pop((Path(state["project"]), state["key"]), None)
        _facts(row, note, now)
        _followup(row, cases, note, now, followup)
        if note and "sample_verdicts" in note:
            attach_verdicts(cases, note["sample_verdicts"])
        if row["planned_sample_cells"]:
            row["sample"] = scored_sample([c for c in cases.values() if c.sampled])
        if faces and "editing" in row:
            from utils.editorial_width import width_report
            row["font_checks"] = [width_report(cases, face) for face in faces]
        rows.append(row)
        if row["completed"]:
            mix = Counter(c.group for c in cases.values())
            workload[row["endpoint"], tuple(sorted(mix.items()))].append(row)
        for case in cases.values():
            sources.update(case.family)
            if row["completed"]:
                grouped[case.group].append((case, row))
    return _Cohort(rows, grouped, sources, broken, followup, workload)


def _compare(current, prior):
    known = prior.sources
    if not known or not _comparable(current, prior):
        return []
    for row in current.rows:
        if row["planned_sample_cells"]:
            row["held_out_cells"] = 0
    result = []
    for group, entries in sorted(current.groups.items()):
        fresh = []
        for case, row in entries:
            if (row["held_out_cells"] is not None and case.sampled
                    and case.family and not known.intersection(case.family)):
                row["held_out_cells"] += 1
                fresh.append(case)
        previous = [c for c, r in prior.groups.get(group, []) if c.sampled]
        if fresh and previous:
            result.append({**_group(group), "baseline": scored_sample(previous), "current": scored_sample(fresh)})
    return result


def observe(paths, *, baseline=(), evidence=(), now=None, fonts=()):
    """An explicit earlier cohort, not everything a local file search happens to find."""
    now = now or orders._now()
    current_paths, old_paths = [{Path(p).resolve() for p in group} for group in (paths, baseline)]
    if current_paths & old_paths:
        raise ValueError("same order in both cohorts")
    facts = {}
    for item in evidence:
        key = (Path(item["project"]).resolve(strict=True), item["key"])
        if key in facts:
            raise ValueError("duplicate evidence")
        facts[key] = item
    from utils.editorial_width import local_font
    faces = [local_font(path) for path in fonts]
    if len({name.casefold() for name, _ in faces}) != len(faces):
        raise ValueError("duplicate comparison font name")
    prior = _cohort(sorted(old_paths), facts, now, faces)
    current = _cohort(sorted(current_paths), facts, now, faces)
    if facts:
        raise ValueError("unmatched evidence")
    queue = [{k: row[k] for k in ("project", "key", "action", "report_now", "next_check_at")}
             for row in current.rows if "action" in row]
    queue.sort(key=orders.attention_priority)
    return {"external_action_authorized": False, "invalid_records": current.invalid + prior.invalid,
            "current": _summary(current), "baseline": _summary(prior), "orders": current.rows,
            "action_queue": queue, "comparisons": _compare(current, prior),
            "speed": _speed(current, prior), "followup": _rework(current, prior)}
