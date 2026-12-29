"""Small, project-local coordination record; native manifests remain the source of work progress."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from functools import partial
from pathlib import Path

from utils.large_text_multilingual_runner import MANIFEST_NAME, _file_version, project_feedback_status, standard_review_status
from utils.relay_runtime import RelayError, atomic_json
from utils.workflow_order_binding import cells, pack_versions, service_identity, service_versions
from utils.workflow_progress import _time, delivery_status, readback_forecast

ROOT = Path(__file__).resolve().parents[1]
PROFILE = ROOT / ".local" / "order-runtime.json"
SCHEMA = "localization-order-v1"
ENDPOINTS = ("local", "review_first", "forward", "writeback")
INTERVAL = timedelta(minutes=30)
HANDOFF_GRACE = timedelta(minutes=10)
HEARTBEAT_GRACE = timedelta(minutes=15)
STOPPED = {"delivered", "local_accepted", "awaiting_user_review"}


def runtime_identity():
    """Pin the local build, including uncommitted executable edits, without copying sources or secrets."""
    git = subprocess.run(["git", "--no-optional-locks", "rev-parse", "--short=12", "HEAD"],
                         cwd=ROOT, capture_output=True, text=True, timeout=10, check=True)
    files = [p.stat() for folder in (ROOT, ROOT / "scripts", ROOT / "utils") for p in folder.glob("*.py")]
    return {"root": str(ROOT), "base": git.stdout.strip(), "protocol": SCHEMA,
            "build": f"{len(files)}:{sum(s.st_size for s in files)}:{sum(s.st_mtime_ns for s in files)}",
            "python": str(Path(sys.executable).resolve()), "python_version": sys.version.split()[0]}


def _read(path):
    result = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(result, dict):
        raise ValueError(f"expected object: {path.name}")
    return result


def _managed(paths):
    if not PROFILE.is_file():
        return False
    root = Path(_read(PROFILE)["workspace"]).resolve(strict=True)
    return any(Path(p).resolve().is_relative_to(root) for p in paths)


def _now():
    return datetime.now(timezone.utc).replace(microsecond=0)


def _iso(value):
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        raise ValueError("timestamp requires an explicit timezone")
    return dt.isoformat(timespec="seconds")


def _path(project, key):
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,119}", key):
        raise ValueError("use a stable, lower-case source order key")
    work = project.resolve() / "_work"
    path = work / ".orders" / ("job-" + key) / "order.json"
    if not work.is_dir() or path.resolve() != path:
        raise ValueError("missing project _work or redirected order path")
    return path


def load_order(path):
    path = path.resolve()
    state = _read(path)
    if state["schema"] != SCHEMA or _path(Path(state["project"]), state["key"]) != path:
        raise ValueError("order file moved or unsupported")
    return state


def _within(state, path, *, work=True):
    root = Path(state["project"])
    if work:
        root = root / "_work"
    resolved = Path(path).resolve()
    if not resolved.is_relative_to(root) or resolved == root:
        raise ValueError("path outside order project")
    return resolved


def _manifest(task_dir):
    return Path(task_dir).resolve() / "_work" / "large_text_multilingual" / MANIFEST_NAME


def _plan(state, task_dirs, cells, *, repair=False):
    if (state["runs"] and not repair) or not task_dirs or type(cells) is not int or cells <= 0:
        raise ValueError("provide all new run directories and positive business cell count once")
    tasks = [_within(state, p) for p in task_dirs]
    if len(set(tasks)) != len(tasks) or any(t.is_relative_to(Path(state["project"]) / "_work" / ".orders")
                                          for t in tasks):
        raise ValueError("duplicate run directory")
    for task in tasks:
        manifest = _manifest(task)
        _within(state, manifest)
        if str(manifest) in state["runs"] or (manifest.parent.exists() and any(manifest.parent.iterdir())):
            raise ValueError("never adopt an existing run; inspect its original owner and build")
        state["runs"][str(manifest)] = {"phase": "planned", "repair": repair}
    state["target_cells"] = cells


def _save(path, state, event, actor, now, **detail):
    state["revision"] += 1
    state["history"].append({"event": event, "actor": actor, "at": now.isoformat(),
                             "revision": state["revision"], **detail})
    atomic_json(path, state)


@contextmanager
def _order_lock(directory, timeout=15):
    """Serialize short order writes, including reports racing with runner completion.

    Never unlink the lock file: the OS releases the byte on exit, so two contenders
    cannot both reclaim an abandoned PID file. Native task locks remain separate.
    """
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "order.lock").open("a+b") as stream:
        if os.name == "nt":
            import msvcrt
        else:
            import fcntl
        deadline = time.monotonic() + timeout
        while True:
            try:
                stream.seek(0)
                if os.name == "nt":
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if time.monotonic() >= deadline:
                    raise RuntimeError("busy order; reread status before retrying") from exc
                time.sleep(0.05)
        yield


def open_order(project, key, source_revision, actor, *, endpoint="local", task_dirs=(), cells=None,
               promised_by=None, next_report_at=None, tail_seconds=None, now=None):
    now = now or _now()
    path = _path(project, key)
    if not actor.strip() or not source_revision.strip() or endpoint not in ENDPOINTS:
        raise ValueError("owner, version and authorized endpoint required")
    if tail_seconds is not None and (type(tail_seconds) is not int or tail_seconds <= 0):
        raise ValueError("only a measured positive acceptance tail is usable")
    state = {"schema": SCHEMA, "project": str(project.resolve()), "key": key, "source_revision": source_revision,
             "runtime": runtime_identity(), "owner": actor, "endpoint": endpoint, "revision": 0, "history": [],
             "created": now.isoformat(), "runs": {}, "offer": None, "hold": None, "local": None, "delivery": None,
             "tail_seconds": tail_seconds, "promised_by": _iso(promised_by) if promised_by else None,
             "next_report_at": _iso(next_report_at) if next_report_at else (now + INTERVAL).isoformat()}
    if _managed([project]) and state["runtime"] != _read(PROFILE)["runtime"]:
        raise ValueError("local release has changed; new work must use the validated build")
    with _order_lock(path.parent):
        if path.exists():
            raise ValueError(f"order already registered; read status, do not open another run: {path}")
        if task_dirs or cells is not None:
            _plan(state, task_dirs, cells)
        _save(path, state, "open", actor, now, promised_by=state["promised_by"])
    return path


def _check(state, actor, revision, *, accepting=False):
    owner = (state["offer"] or {}).get("to") if accepting else state["owner"]
    if not actor or actor != owner or revision != state["revision"]:
        raise ValueError("stale revision or wrong owner; read order status")
    if state["runtime"] != runtime_identity():
        raise ValueError("execution build drift; use the pinned runtime")
    if state["delivery"]:
        raise ValueError("delivery already recorded; do not resend")


def _live_lock(path):
    from utils.large_text_multilingual_proofread import _pid_is_running
    for lock in (path.parent / "task.lock", path.parent / "deep_proofread" / "proofread.lock"):
        try:
            pid = int(_read(lock)["pid"])
        except FileNotFoundError:
            continue
        if pid <= 0:
            raise ValueError("invalid task lock")
        if _pid_is_running(pid):
            return True
    return False


def _busy(state):
    from utils.large_text_multilingual_proofread import _pid_is_running
    return any((run["phase"] == "active" and _pid_is_running(run["pid"])) or _live_lock(Path(key))
               for key, run in state["runs"].items())


def _binding(state):
    return {k: state[k] for k in ("project", "key", "source_revision", "runtime")}


def _bound_config(state, path, *, manifest=None):
    source = path.parent / "run_config.json"
    config = _read(source)
    run = state["runs"][str(path)]
    saved = run.get("config")
    if (config.get("order") != _binding(state)
            or (saved and saved != _file_version(source))
            or _manifest(config["arguments"]["task_dir"]) != path):
        raise ValueError("wrong task directory, order or build")
    if run.get("pack") and pack_versions(path, manifest if manifest is not None else _read(path), config) != run["pack"]:
        raise ValueError("prepared inputs changed; inspect this order")
    return config


def observation_plan(rows):
    """Fixed before translation: at most eight evenly spaced physical rows, every language."""
    count = min(rows, 8)
    return {"rule": "spread-v1", "rows": rows,
            "indices": [(2 * i + 1) * rows // (2 * count) for i in range(count)]}


def bind_prepared(order, manifest, config_version):
    """Persist immutable versions before requests, not just on graceful shutdown."""
    with _order_lock(order.parent):
        state = load_order(order)
        run = state["runs"][str(manifest)]
        if run["phase"] != "active" or run.get("pid") != os.getpid():
            raise ValueError("not the active order process")
        if run.get("config", config_version) != config_version:
            raise ValueError("configuration changed since original claim")
        run["config"] = config_version
        config = _bound_config(state, manifest)
        if run.get("pack"):
            return
        native = _read(manifest)
        pack = pack_versions(manifest, native, config)
        current = cells(manifest.parent / "source_rows.jsonl", native["inputs"]["target_languages"])
        primary = set()
        for key, other in state["runs"].items():
            if key == str(manifest) or other["repair"] or not other.get("pack"):
                continue
            prior = Path(key)
            previous = _read(prior)
            _bound_config(state, prior, manifest=previous)
            primary.update(cells(prior.parent / "source_rows.jsonl", previous["inputs"]["target_languages"]))
        if not run["repair"] and (current & primary or len(current | primary) > state["target_cells"]):
            raise ValueError("duplicate or excess primary business cells; no request sent")
        if run["repair"] and not current.issubset(primary):
            originals = {c[1:] for c in primary}
            if len(originals) != len(primary) or any(c[1:] not in originals for c in current):
                raise ValueError("ambiguous or unexpected repair scope; no request sent")
        if not run["repair"] and not run.get("resumed"):
            run["observation_plan"] = observation_plan(len(current) // len(native["inputs"]["target_languages"]))
        run["pack"] = pack
        atomic_json(order, state)


def _cooldown(path):
    progress = path.parent / "relay_progress.json"
    if progress.exists():
        relay = _read(progress)
        seconds = relay.get("cooldown_remaining_seconds", 0)
        if seconds > 0:
            return datetime.fromisoformat(relay["updated_at"]) + timedelta(seconds=seconds)


def _recovery(state, path, run, now):
    if run["phase"] not in {"interrupted", "active"} or not path.is_file():
        return "inspect"
    config = _bound_config(state, path)
    if config.get("source_snapshot") != [_file_version(Path(s["path"])) for s in config["source_snapshot"]]:
        return "changed_source"
    manifest = _read(path)
    if Path(manifest["manifest_path"]).resolve() != path or Path(manifest["work_dir"]).resolve() != path.parent:
        return "inspect"
    if manifest.get("status") == "complete":
        return "verify_only"
    if not run.get("pack") or not run.get("config"):
        return "inspect"
    until = _cooldown(path)
    if until and now < until:
        return "cooldown"
    if (run["phase"] == "active" or run.get("cause") not in {"transient", "rate_limit", "unavailable"}
            or run.get("resumed")
            or manifest.get("blockers") or manifest.get("pending_source_ids")):
        return "diagnose"
    if service_versions(config["arguments"]) != config.get("service_versions"):
        return "check_provider"
    return "resume_once"


def _begin(path, actor, revision, manifest, resuming, retry_failed, diagnosis, now, inputs, languages):
    with _order_lock(path.parent):
        state = load_order(path)
        _check(state, actor, revision)
        run = state["runs"].get(str(manifest))
        if not run or state["offer"] or state["hold"] or state["local"] or _busy(state):
            raise ValueError("unplanned, handed over, held, accepted or busy order")
        for key, other in state["runs"].items():
            if key == str(manifest) or other["phase"] == "planned":
                continue
            until = _cooldown(Path(key))
            if until and now < until:
                raise ValueError("another batch is in cooldown")
            if not resuming and not run["repair"] and not other["repair"] and other.get("config"):
                previous = _bound_config(state, Path(key))["arguments"]
                if ({Path(p).resolve() for p in inputs}.intersection(map(Path, previous["inputs"]))
                        and set(languages).intersection(str(s).upper() for s in previous["target_langs"])):
                    raise ValueError("overlapping primary input and language; inspect existing scope")
        if resuming:
            action = _recovery(state, manifest, run, now)
            if action in {"diagnose", "resume_once", "check_provider"}:
                config = _bound_config(state, manifest)
                if service_identity(config["arguments"]) != config.get("services"):
                    raise ValueError("relay model or endpoint changed; restore the pinned roles")
                if action == "check_provider":
                    action = "resume_once"
            if action not in {"diagnose", "resume_once"}:
                raise ValueError(f"resume refused: {action}")
            if action == "diagnose" or retry_failed:
                if not diagnosis:
                    raise ValueError("diagnosis/fix evidence required before reopening failed work")
                evidence = _read(_within(state, diagnosis))
                if (evidence.get("key") != state["key"] or evidence.get("source_revision") != state["source_revision"]
                        or evidence.get("revision") != revision or evidence.get("manifest") != str(manifest)
                        or not evidence.get("resolution") or evidence.get("confirmed_idle") is not True
                        or (retry_failed and evidence.get("retry_failed") is not True)):
                    raise ValueError("diagnosis must match this stopped attempt and permitted retry")
                run["diagnosis"] = str(diagnosis.resolve())
            run["resumed"] = True
        elif (run["phase"] != "planned" or retry_failed
              or manifest.parent.exists() and any(manifest.parent.iterdir())):
            raise ValueError("already started; inspect before resuming")
        run.update(phase="active", pid=os.getpid(), started=now.isoformat())
        _save(path, state, "resume" if resuming else "start", actor, now, manifest=str(manifest))
        return _binding(state)


@contextmanager
def execution(work_dir, order_path, actor, revision, *, resuming, retry_failed, diagnosis, managed_inputs, languages=()):
    """Take the order claim before the native task lock; a dead PID alone never authorizes a retry."""
    manifest = work_dir.resolve() / MANIFEST_NAME
    config = manifest.parent / "run_config.json"
    if not order_path:
        if managed_inputs and _managed([work_dir, *managed_inputs]):
            raise ValueError("new standard work requires an order; use the original release for legacy work")
        if (actor or revision is not None or diagnosis
                or config.exists() and _read(config).get("order")):
            raise ValueError("coordinated run requires its original order, owner and revision")
        yield None
        return
    path = order_path.resolve(strict=True)
    binding = _begin(path, actor, revision, manifest, resuming, retry_failed, diagnosis, _now(),
                     managed_inputs or [], [str(s).upper() for s in languages])
    cause = None
    try:
        yield binding
    except BaseException as exc:
        # Never serialize an exception body, request or user text to a shared status.
        cause = exc.category if isinstance(exc, RelayError) else type(exc).__name__
        raise
    finally:
        with _order_lock(path.parent, timeout=60):
            state = load_order(path)
            run = state["runs"][str(manifest)]
            if run.get("pid") != os.getpid() or run["phase"] != "active":
                raise ValueError("lost order claim; inspect native evidence")
            run.update(phase="interrupted" if cause else "native_done", cause=cause)
            if config.exists() and not run.get("config") and not run.get("pack"):
                run["config"] = _file_version(config)
            _save(path, state, run["phase"], actor, _now(), manifest=str(manifest), cause=cause)


def _trace(state, key, run, now):
    from utils.large_text_multilingual_proofread import _pid_is_running
    path = Path(key)
    phase = run["phase"]
    info = {"manifest": key, "state": phase, "repair": run["repair"], "recovery": "none"}
    if phase == "planned":
        if path.exists() or _live_lock(path):
            raise ValueError("unclaimed work exists")
        return info, None
    live = _live_lock(path) or phase == "active" and _pid_is_running(run["pid"])
    if live:
        info["state"] = "running"
    elif phase == "active":
        info.update(state="orphaned", recovery="diagnose")
    if not path.exists():
        if not live:
            info.update(state="missing_manifest", recovery="inspect")
        elif now - _time(run["started"]) >= HEARTBEAT_GRACE:
            info["state"] = "check_heartbeat"
        return info, None
    manifest = _read(path)
    config = _bound_config(state, path, manifest=manifest)
    if Path(manifest["manifest_path"]).resolve() != path or Path(manifest["work_dir"]).resolve() != path.parent:
        raise ValueError("mismatched manifest")
    status = delivery_status(manifest, now=now)
    if feedback := project_feedback_status(manifest, config=config,
                                           preparing=phase in {"active", "interrupted"} and not status["complete"]):
        info["project_feedback"] = feedback
    info.update(current_phase=status["current_phase"], coverage=manifest.get("review_coverage"),
                progress=status["accepted_progress"], remaining=status["estimated_active_remaining_seconds"])
    if live:
        relay = path.parent / "relay_progress.json"
        stamps = [run.get("started"), manifest.get("updated_at")]
        stamps.extend(p.get("updated_at") for p in status["accepted_progress"].values())
        if relay.exists():
            stamps.append(_read(relay).get("updated_at"))
        newest = max(t for s in stamps if (t := _time(s)))
        if now - newest >= HEARTBEAT_GRACE:
            info["state"] = "check_heartbeat"
    elif phase in {"active", "interrupted"}:
        info.update(cause=run.get("cause"), recovery=_recovery(state, path, run, now))
        if info["recovery"] == "cooldown":
            info["retry_after"] = _cooldown(path).isoformat()
    elif phase == "native_done" and (not status["complete"] or status["blockers"]):
        info.update(state="incomplete_evidence", recovery="verify_only")
    return info, manifest


def _intact(artifacts):
    return bool(artifacts) and all(_file_version(Path(f["path"])) == f for f in artifacts)


def _reconcile(state, manifest, reason, new_task_dir=None):
    """Recover bookkeeping after process death. Never replay a request or alter native files."""
    manifest = _within(state, manifest)
    run = state["runs"].get(str(manifest))
    if (not run or run["phase"] not in {"active", "interrupted"}
            or not reason.strip() or state["hold"]):
        raise ValueError("inspect a stopped attempt and record the cause before reconciliation")
    if manifest.is_file():
        _bound_config(state, manifest)
        if new_task_dir or not standard_review_status(manifest, rescan=True)["verified"]:
            raise ValueError("verify completed native full/all and Excel evidence before reconciliation")
        run.update(phase="native_done", cause=None, config=_file_version(manifest.parent / "run_config.json"))
        return

    # A missing manifest by itself is not proof that nothing was sent.
    present = {p.name for p in manifest.parent.iterdir()} if manifest.parent.is_dir() else set()
    if (not new_task_dir or run.get("resumed") or present - {"task.lock", "run_config.json", "relay_progress.json"}
            or ("relay_progress.json" in present and _read(manifest.parent / "relay_progress.json").get("requests") != 0)):
        raise ValueError("only a pre-request startup failure can be replanned in an empty new directory")
    if run.get("config") or "run_config.json" in present:
        _bound_config(state, manifest)
    _plan(state, [new_task_dir], state["target_cells"], repair=True)
    state["runs"][str(_manifest(new_task_dir))]["repair"] = run["repair"]
    del state["runs"][str(manifest)]


def _signals(state, phase, runs, forecast, now):
    if phase in STOPPED:
        return [], None
    alerts = []
    due = _time(state["next_report_at"])
    promised = _time(state.get("promised_by"))
    checks = [due, now + INTERVAL]
    if phase in {"blocked", "stale_evidence", "version_mismatch"}:
        alerts.append(phase)
    if state["offer"]:
        ack = _time(state["offer"]["at"]) + HANDOFF_GRACE
        if now >= ack:
            alerts.append("handoff_unacknowledged")
        else:
            checks.append(ack)
    if any(run["state"] == "check_heartbeat" for run in runs):
        alerts.append("check_heartbeat")
    if phase == "running":
        checks.append(now + timedelta(minutes=5))
    for run in runs:
        if run["recovery"] == "cooldown":
            checks.append(_time(run["retry_after"]))
        if run["recovery"] == "resume_once":
            alerts.append("recovery_ready")
    alerts.extend(forecast.get("report_alerts", []))
    if forecast.get("state") == "awaiting_readback":
        checks.append(_time(forecast["estimated_readback_at"][1]))
    if promised:
        if now >= promised:
            alerts.append("promised_time_reached")
        else:
            warning = promised - INTERVAL
            if now < warning:
                checks.append(warning)
            elif not forecast.get("estimated_readback_at") and "forecast_exceeds_promise" not in alerts:
                alerts.append("deadline_at_risk_no_eta")
            checks.append(promised)
    if now >= due:
        alerts.append("checkpoint_due")
    return list(dict.fromkeys(alerts)), min(checks).isoformat()


def _forecast(state, runs, manifests, now):
    if state["local"] or state["hold"] or state["offer"] or not runs:
        return {}
    if any(r["state"] not in {"running", "native_done", "planned"} for r in runs):
        return {}
    if state["tail_seconds"] and len(runs) == len(manifests):
        return readback_forecast(manifests, state["tail_seconds"], promised_by=state["promised_by"], now=now)
    # Known work can exceed the deadline even when later batches have no measurements.
    ranges = [r["remaining"] for r in runs if r["state"] == "running" and r.get("remaining") is not None]
    promise = _time(state["promised_by"])
    if ranges:
        low = now + timedelta(seconds=max(r[0] for r in ranges))
        high = now + timedelta(seconds=sum(r[1] for r in ranges))
        return {"state": "native_only", "estimated_native_at": [low.isoformat(), high.isoformat()],
                "scope": "measured_running_batches_only",
                "estimated_readback_at": None,
                "report_alerts": ["forecast_exceeds_promise"] if promise and now < promise < high else []}
    return {}


def _next_action(phase, fresh):
    if phase in STOPPED:
        return None
    return {"awaiting_ack": "confirm_handoff", "awaiting_receipt": "verify_receipt",
            "awaiting_acceptance": "finish_readback", "blocked": "inspect_blocker",
            "stale_evidence": "check_evidence", "version_mismatch": "use_pinned_version",
            "awaiting_scope": "check_scope", "ready": "check_claim"}.get(
                phase, "check_progress" if fresh else "watch")


def attention_priority(view):
    due = _time(view.get("next_check_at"))
    return (not view["report_now"], view.get("action") in {"watch", None},
            due or datetime.max.replace(tzinfo=timezone.utc))


def snapshot(state, *, now=None, runtime=None):
    now = now or _now()
    if now.tzinfo is None:
        raise ValueError("clock must include timezone")
    runs, manifests = [], []
    errors = (OSError, KeyError, ValueError, TypeError, AttributeError, OverflowError)
    drift = state["runtime"] != (runtime or runtime_identity())
    for key, run in state["runs"].items():
        try:
            info, manifest = _trace(state, key, run, now)
            if manifest:
                manifests.append(manifest)
        except errors:
            info = {"manifest": key, "state": "incomplete_evidence", "recovery": "inspect"}
        runs.append(info)
    try:
        intact = all(_intact(e["versions"]) for e in (state["local"], state["delivery"]) if e)
    except errors:
        intact = False
    phases = {r["state"] for r in runs}
    if not intact or (state["local"] and "incomplete_evidence" in phases):
        phase = "stale_evidence"
    elif state["delivery"]:
        phase = "delivered"
    elif state["offer"]:
        phase = "version_mismatch" if drift else "awaiting_ack"
    elif state["local"] and state["endpoint"] in {"local", "review_first"}:
        phase = "local_accepted" if state["endpoint"] == "local" else "awaiting_user_review"
    elif drift:
        phase = "version_mismatch"
    elif state["hold"] or phases - {"running", "planned", "native_done", "check_heartbeat"}:
        phase = "blocked"
    elif state["local"]:
        phase = "awaiting_receipt"
    elif phases & {"running", "check_heartbeat"}:
        phase = "running"
    elif phases == {"native_done"}:
        phase = "awaiting_acceptance"
    else:
        phase = "ready" if runs else "awaiting_scope"
    if drift or state["hold"] or state["offer"] or state["local"] or phases & {"running", "check_heartbeat"}:
        for r in runs:
            r["recovery"] = "none"
    try:
        forecast = _forecast(state, runs, manifests, now)
    except errors:
        forecast = {"report_alerts": ["check_readback_evidence"]}
    alerts, check = _signals(state, phase, runs, forecast, now)
    # Only an actual recorded report suppresses an identical reason until the next checkpoint.
    last = state.get("reported", {})
    incident = [[i, r.get("cause"), r["state"]] for i, r in enumerate(runs) if r["state"] not in {"planned", "native_done"}]
    if state["hold"] or state["offer"] or phase == "blocked":
        # A second handoff or failure of the same kind is a new incident.
        incident.append(["event", next((e["revision"] for e in reversed(state["history"])
                                        if e["event"] != "report"), None)])
    seen = last.get("alerts", []) if last.get("phase") == phase and last.get("incident") == incident else []
    fresh = [x for x in alerts if x == "checkpoint_due" or x not in seen]
    return {**{k: state.get(k) for k in ("key", "source_revision", "revision", "runtime", "owner", "offer",
                                           "hold", "endpoint", "target_cells", "promised_by", "next_report_at")},
            "phase": phase, "runtime_matches": not drift, "runs": runs, "forecast": forecast, "alerts": alerts,
            "incident": incident, "last_report": last or None,
            "report_now": bool(fresh), "new_alerts": fresh, "next_check_at": check,
            "action": _next_action(phase, fresh),
            "local_receipt": (state["local"] or {}).get("path"), "delivery_receipt": (state["delivery"] or {}).get("path"),
            "external_action_authorized": False}


def _verified_scope(state, files, versions, *, observe=None):
    """Count actual native cells, never repeated main batches or out-of-scope fixes."""
    primary = set()
    repairs = set()
    feedback = {}
    has_feedback = False
    for key, run in state["runs"].items():
        manifest = Path(key)
        _bound_config(state, manifest)
        excel = manifest.parent / "native_excel_acceptance.json"
        gate = manifest.parent / "readback_gate.json"
        if run["phase"] != "native_done" or not excel.is_file():
            raise ValueError("every planned run needs native Excel verification")
        versions.extend(run["pack"])
        versions.extend(_file_version(p) for p in (manifest, excel, gate))
        collect = partial(observe, manifest) if observe is not None else None
        if not standard_review_status(manifest, rescan=True, observe=collect)["verified"]:
            raise ValueError("every planned run needs full/all evidence and native Excel verification")
        native = _read(manifest)
        versions.extend(_read(excel)["inputs"])
        versions.extend(_file_version(Path(f["path"])) for f in native["review_evidence"])
        languages = native["inputs"]["target_languages"]
        scope = cells(Path(native["artifacts"]["final_cache"]), languages, single_book=len(files) == 1)
        if "project_followup" in native:
            from utils.project_feedback import merge_followup
            has_feedback = True
            versions.append(native["project_followup"]["version"])
            merge_followup(feedback, _read(Path(native["artifacts"]["project_followup"])), scope,
                           single_book=len(files) == 1)
        elif feedback.keys() & scope:
            raise ValueError("repair omitted the original project feedback")
        if len(scope) != native["review_coverage"]["target_cells"]:
            raise ValueError("incomplete native scope")
        if not run["repair"] and primary & scope:
            raise ValueError("duplicate primary business cell")
        (repairs if run["repair"] else primary).update(scope)
    if len(primary) != state["target_cells"] or not repairs.issubset(primary):
        raise ValueError("native business coverage mismatch; check main and repair scope")
    if has_feedback:
        return {"cells": len(feedback), "retest_cells": sum(c["retest_needed"] for c in feedback.values())}


def _reject_conflict(record, state, delivery):
    statuses = ({"delivered", "sent", "verified", "success", "complete", "completed", "accepted", "ok"}
                if delivery else {"accepted", "accepted_local", "accepted_local_candidate", "complete", "completed"})
    return (record.get("hard_blockers") or record.get("pending")
            or record.get("readback_verified", True) is not True
            or record.get("target_verified" if delivery else "project_gates_verified", True) is not True
            or ("status" in record and record["status"] not in statuses)
            or record.get("key", state["key"]) != state["key"]
            or record.get("source_revision", state["source_revision"]) != state["source_revision"]
            or record.get("endpoint", state["endpoint"]) != state["endpoint"])


def _receipt(state, receipt, *, delivery=False, observe=None):
    if delivery and (state["endpoint"] not in {"forward", "writeback"} or not state["local"]):
        raise ValueError("no authorized delivery endpoint or verified local receipt")
    path = _within(state, receipt)
    original = _file_version(path)
    evidence = _read(path)
    link = evidence.get("coordination", evidence)
    if (not isinstance(link, dict) or any(_reject_conflict(r, state, delivery) for r in (evidence, link))
            or link.get("key") != state["key"] or link.get("source_revision") != state["source_revision"]
            or link.get("readback_verified") is not True):
        raise ValueError("receipt without scoped verified readback")
    files = link.get("files")
    if (not isinstance(files, list) or not _intact(files)
            or len({Path(f["path"]) for f in files}) != len(files)):
        raise ValueError("missing or superseded delivery files")
    for file in files:
        artifact = _within(state, file["path"], work=False)
        if not file["size"] or not artifact.is_file() or artifact == path:
            raise ValueError("invalid delivery file")
    versions = [original, *files]
    if delivery:
        if (not _intact(state["local"]["versions"]) or files != state["local"]["files"]
                or path.samefile(state["local"]["path"])
                or link.get("endpoint") != state["endpoint"] or link.get("target_verified") is not True
                or any(not isinstance(link.get(k), str) or not link[k].strip()
                       for k in ("receipt_id", "authorization_ref"))):
            raise ValueError("receipt must match the authorized endpoint and exact local release")
    else:
        cells = state.get("target_cells")
        if (not cells or link.get("status") not in {"accepted", "accepted_local", "accepted_local_candidate"}
                or ("accepted_local_candidate" in {link["status"], evidence.get("status")}
                    and state["endpoint"] != "review_first")
                or link.get("hard_blockers") != 0 or link.get("pending") != []
                or link.get("project_gates_verified") is not True
                or any(type(link.get(k)) is not int or link[k] != cells
                       for k in ("target_cells", "reviewed", "independent"))):
            raise ValueError("local release missing project gates, business coverage or final decision")
        feedback = _verified_scope(state, files, versions, observe=observe)
        qa = _within(state, link["qa"], work=False)
        if not qa.is_file() or not qa.stat().st_size or qa == path or qa in {Path(f["path"]) for f in files}:
            raise ValueError("separate QA required")
        versions.append(_file_version(qa))
        if feedback:
            from utils.project_feedback import check_feedback_qa
            check_feedback_qa(qa, feedback)
    if not _intact(versions):
        raise ValueError("evidence changed during acceptance")
    return {"path": str(path), "files": files, "versions": versions}


def update(path, action, actor, revision, *, now=None, **args):
    """Owner changes are two-phase. A pending offer freezes execution without abandoning ownership."""
    now = now or _now()
    path = path.resolve(strict=True)
    with _order_lock(path.parent):
        state = load_order(path)
        _check(state, actor, revision, accepting=action == "accept")
        if state["offer"] and action not in {"accept", "withdraw", "report"}:
            raise ValueError("first accept or withdraw the pending offer")
        if action != "report" and _busy(state):
            raise ValueError("live process: no handoff or recovery")
        if state["local"] and action not in {"offer", "accept", "withdraw", "report", "delivered"}:
            raise ValueError("local scope is closed; do not rerun")
        if (state["local"] and action in {"offer", "accept", "delivered"}
                and snapshot(state, now=now, runtime=state["runtime"])["phase"] == "stale_evidence"):
            raise ValueError("local receipt changed; verify before handing over")
        if action == "plan":
            _plan(state, args["task_dirs"], args["cells"])
        elif action == "reconcile":
            _reconcile(state, **args)
        elif action == "repair":
            if (not args["reason"].strip() or state["hold"] or not state["runs"]
                    or any(r["phase"] != "native_done" for r in state["runs"].values())):
                raise ValueError("finish planned batches before recording scoped corrections")
            _plan(state, args["task_dirs"], state["target_cells"], repair=True)
        elif action == "offer":
            if not args["to"].strip() or args["to"] == actor:
                raise ValueError("offer requires a different receiving owner")
            state["offer"] = {"to": args["to"], "at": now.isoformat(), "note": args["note"]}
        elif action in {"accept", "withdraw"}:
            if not state["offer"]:
                raise ValueError("no outstanding offer")
            if action == "accept":
                state["owner"] = actor
            state["offer"] = None
        elif action == "hold":
            if not args["reason"].strip():
                raise ValueError("hold reason required")
            state["hold"] = args["reason"]
        elif action == "release":
            if not state["hold"] or not args["reason"].strip():
                raise ValueError("record what resolved the hold")
            state["hold"] = None
        elif action == "report":
            current = snapshot(state, now=now, runtime=state["runtime"])
            deadline = _iso(args["next_report_at"]) if args.get("next_report_at") else (now + INTERVAL).isoformat()
            if _time(deadline) <= now or not args["reason"].strip():
                raise ValueError("give the actual report reason and a future checkpoint")
            state["reported"] = {"phase": current["phase"], "incident": current["incident"],
                                 "alerts": current["alerts"], "at": now.isoformat(), "reason": args["reason"]}
            state["next_report_at"] = deadline
            if args.get("promised_by"):
                state["promised_by"] = _iso(args["promised_by"])
        elif action in {"local", "delivered"}:
            if state["hold"]:
                raise ValueError("resolve hold before accepting evidence")
            state["local" if action == "local" else "delivery"] = _receipt(
                state, args["receipt"], delivery=action == "delivered")
        else:
            raise ValueError("unknown order action")
        detail = {k: str(v) for k, v in args.items() if v and k in {
            "to", "note", "reason", "promised_by", "next_report_at", "manifest", "new_task_dir"}}
        if action == "report":
            detail["alerts"] = current["alerts"]
        _save(path, state, action, actor, now, **detail)
        return state["revision"]


def watch(projects, *, now=None):
    """Only read the named projects' new orders. A damaged record must not hide healthy orders."""
    runtime = runtime_identity()
    seen = set()
    for project in projects:
        root = project.resolve(strict=True) / "_work" / ".orders"
        for path in sorted(root.glob("job-*/order.json")):
            if path in seen:
                continue
            seen.add(path)
            try:
                state = load_order(path)
                view = snapshot(state, now=now, runtime=runtime)
                if view["phase"] not in {"local_accepted", "delivered"}:
                    yield {"order": str(path), **view}
            except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
                yield {"order": str(path), "phase": "inspect_record", "report_now": True,
                       "action": "check_evidence",
                       "external_action_authorized": False}


def native_link(manifest):
    """Project current ownership into the normal runner status without claiming legacy tasks."""
    try:
        config = manifest.resolve().parent / "run_config.json"
        bound = _read(config).get("order") if config.exists() else None
        if not bound:
            from utils.large_text_multilingual_runner import _evidence_base
            legacy = _read(manifest)
            result = {"phase": "unbound", "automatic_resume": False}
            if legacy.get("work_dir") and not Path(legacy["work_dir"]).is_absolute():
                result["original_cwd"] = str(_evidence_base(legacy, manifest))
            return result
        path = _path(Path(bound["project"]), bound["key"])
        state = load_order(path)
        if _binding(state) != bound or str(manifest.resolve()) not in state["runs"]:
            raise ValueError("mismatched order")
        return {"order": str(path), **snapshot(state)}
    except (OSError, KeyError, ValueError, TypeError, AttributeError, OverflowError):
        return {"phase": "inspect_record", "report_now": True, "automatic_resume": False}
