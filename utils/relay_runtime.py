"""Bounded local relay execution shared by translation, review and audit."""
from __future__ import annotations

import hashlib
import json
import os
import random
import tempfile
import threading
import time
import urllib.error
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path


class RelayError(RuntimeError):
    def __init__(self, category: str, message: str, retry_after: float = 0):
        super().__init__(message)
        self.category = category
        self.retry_after = retry_after


class FatalRelayError(RelayError):
    pass


class ResponseTooLarge(ValueError):
    pass


class RequestBudgetExceeded(ValueError):
    def __init__(self, message: str, cells=None):
        super().__init__(message)
        self.cells = set(cells or [])


class IncompletePhase(ValueError):
    pass


MAX_API_CONCURRENCY = 5


def concurrency(value: int) -> int:
    if not 1 <= value <= MAX_API_CONCURRENCY:
        raise ValueError(f"API concurrency must be between 1 and {MAX_API_CONCURRENCY}")
    return value


def atomic_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = tempfile.NamedTemporaryFile(mode="w", dir=path.parent, suffix=".tmp", encoding="utf-8", delete=False)
    temporary = Path(stream.name)
    try:
        with stream:
            stream.write(text)
        # A Windows reader can block replace briefly. Retry the checkpoint, not the API call.
        for delay in (0.02, 0.05, 0.1, 0.2, None):
            try:
                temporary.replace(path)
                return
            except PermissionError as exc:
                if delay is None or getattr(exc, "winerror", None) not in (5, 32, 33):
                    raise
                time.sleep(delay)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def atomic_json(path: Path, value: object) -> None:
    atomic_text(path, json.dumps(value, ensure_ascii=False, indent=2))


def _retry_after(value: str | None) -> float:
    if not value:
        return 0
    try:
        return max(0, float(value))
    except ValueError:
        try:
            return max(0, (parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError):
            return 0


def classify_error(exc: Exception) -> RelayError:
    if isinstance(exc, RelayError):
        return exc
    if isinstance(exc, urllib.error.HTTPError):
        # Do not persist response bodies: gateways may echo credentials or customer text.
        code = ''
        if exc.code in {400, 429}:
            try:
                body = json.loads(exc.read().decode('utf-8'))
                error = body.get('error', {})
                code = str(error.get('code', '')) if isinstance(error, dict) else ''
            except (ValueError, OSError):
                pass
        if code in {'context_length_exceeded', 'input_too_large', 'max_tokens_exceeded'}:
            raise ResponseTooLarge('relay context/output limit exceeded') from exc
        if exc.code == 413:
            raise ResponseTooLarge("relay request exceeds provider size limit") from exc
        if exc.code in {401, 403, 402}:
            return FatalRelayError("auth_or_balance", f"relay HTTP {exc.code}; check credentials/balance")
        if exc.code == 429:
            if code in {"insufficient_quota", "quota_exceeded", "billing_hard_limit_reached",
                        "daily_limit_exceeded", "daily_quota_exceeded", "insufficient_balance"}:
                return FatalRelayError("balance", "relay quota exhausted")
            return RelayError("rate_limit", "relay HTTP 429", _retry_after(exc.headers.get("Retry-After")))
        if exc.code == 408 or 500 <= exc.code < 600:
            return RelayError("transient", f"relay HTTP {exc.code}")
        return FatalRelayError("configuration", f"relay HTTP {exc.code}; verify model and request settings")
    if isinstance(exc, (urllib.error.URLError, TimeoutError, ConnectionError, OSError)):
        return RelayError("transient", f"relay transport error: {type(exc).__name__}")
    return RelayError("response", f"invalid relay response: {type(exc).__name__}")


class RelayRuntime:
    def __init__(self, work_dir: Path | None = None, *, limit: int = 4,
                 max_attempts: int = 3, retry_failed: bool = False,
                 clock=time.monotonic, jitter=random.random,
                 backoff_base: float = 1, cooldown_seconds: float = 60):
        self.limit = concurrency(limit)
        self.effective_limit = self.limit
        self.max_attempts = max_attempts
        if not 1 <= max_attempts <= 3:
            raise ValueError('request attempts must be between 1 and 3')
        self.work_dir = work_dir
        self.clock, self.jitter = clock, jitter
        self.backoff_base, self.cooldown_seconds = backoff_base, cooldown_seconds
        self.condition = threading.Condition()
        self.active = self.peak_active = 0
        self.cooldown_until = 0.0
        self.rate_limits = self.rate_streak = 0
        self.pressure_epoch = 0
        self.outage_started: float | None = None
        self.failure_streak = self.success_streak = 0
        self.stable_since = None
        self.slow_recovery = False
        self.fatal: FatalRelayError | None = None
        self.attempts: dict[str, int] = {}
        self.requests = self.retries = self.failed_requests = 0
        self.stage_requests: dict[str, int] = {}
        self.stage_totals: dict[str, dict] = {}
        self.wire_chars_before = 0
        self.wire_chars_after = 0
        self.validation_failures = 0
        self.usage: dict[str, int] = {}
        self.usage_unknown = 0
        self.last_progress = 0.0
        self.blind_readings: dict[str, dict] = {}
        self.journal = work_dir / "relay_requests.jsonl" if work_dir else None
        blind_path = work_dir / 'blind_readings.jsonl' if work_dir else None
        if blind_path and blind_path.exists():
            for line in blind_path.read_text(encoding='utf-8').split('\n'):
                try:
                    record = json.loads(line)
                    self.blind_readings[record['key']] = record['value']
                except (ValueError, KeyError):
                    continue
        if self.journal and self.journal.exists():
            pressure = None
            for line in self.journal.read_text(encoding="utf-8").split('\n'):
                try:
                    event = json.loads(line)
                except ValueError:
                    continue  # A process may have stopped during the last append.
                self.replay_event(event)
                if "backpressure" in event:
                    pressure = event["backpressure"]
            if pressure:
                # Monotonic timestamps are process-local; only persist the wall-clock deadline.
                remaining = pressure["until"] - time.time()
                if remaining > -900:
                    self.cooldown_until = self.clock() + max(0.0, remaining)
                    self.effective_limit = min(self.limit, pressure["limit"])
                    self.rate_streak = pressure["streak"]
                    self.failure_streak = pressure.get("failures", self.rate_streak)
                    self.success_streak = pressure["successes"]
                    self.slow_recovery = pressure.get("slow_recovery", self.rate_streak > 1)
            if retry_failed:
                self.reopen_exhausted()

    def reopen_exhausted(self) -> None:
        exhausted = [key for key, count in self.attempts.items() if count >= self.max_attempts]
        self._append({"event": "reset_exhausted", "keys": exhausted})
        for key in exhausted:
            self.attempts[key] = 0

    def replay_event(self, event: dict) -> None:
        self._account(event)
        if event.get("event") == "reset_exhausted":
            for key in event["keys"]:
                self.attempts[key] = 0
        elif event.get("event") == "send":
            for key in event["keys"]:
                self.attempts[key] = self.attempts.get(key, 0) + 1

    def _account(self, event: dict) -> None:
        """Replay the same journal events on resume; resetting budgets never erases usage."""
        kind, stage = event.get("event"), event.get("stage")
        if not stage or kind not in {"send", "error", "result", "validation"}:
            return
        if kind == "error" and event.get("category") == "rate_limit":
            self.rate_limits += 1
        totals = self.stage_totals.setdefault(stage, {
            "requests": 0, "retries": 0, "failed_requests": 0, "validation_failed_cells": 0,
            "request_seconds": 0.0, "slot_wait_seconds": 0.0, "usage": {}, "usage_unknown_or_pending": 0,
        })
        if kind == "send":
            totals["requests"] += 1
            totals["retries"] += int(any(self.attempts.get(key, 0) for key in event["keys"]))
            totals["usage_unknown_or_pending"] += 1
            totals["slot_wait_seconds"] = round(totals["slot_wait_seconds"] + event.get("slot_wait", 0), 3)
        elif kind == "validation":
            totals["validation_failed_cells"] += event.get("failed_cells", 0)
        else:
            totals["request_seconds"] = round(totals["request_seconds"] + (event.get("elapsed") or 0), 3)
            totals["failed_requests"] += int(kind == "error")
            usage = event.get("usage")
            if isinstance(usage, dict) and any(type(v) is int for v in usage.values()):
                totals["usage_unknown_or_pending"] -= 1
                for name, value in usage.items():
                    if type(value) is int:
                        totals["usage"][name] = totals["usage"].get(name, 0) + value

    def _append(self, event: dict) -> None:
        if self.journal:
            event = {'at': datetime.now(timezone.utc).isoformat(timespec='seconds'), **event}
            self.journal.parent.mkdir(parents=True, exist_ok=True)
            with self.journal.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n")
        self._account(event)

    def keys(self, identity: str, stage: str, payload: dict) -> list[str]:
        keys = []
        for row in payload.get("rows", payload.get("suggestions", [])):
            trusted = {k: v for k, v in row.items() if k != "validation_feedback"}
            text = json.dumps(trusted, ensure_ascii=False, sort_keys=True)
            langs = [row["lang"]] if row.get("lang") else payload.get("target_languages", [""])
            for lang in langs:
                binding = json.dumps([identity, stage, lang], ensure_ascii=False) + text
                keys.append(hashlib.sha256(binding.encode("utf-8")).hexdigest())
        if not keys:
            binding = json.dumps([identity, stage, payload], ensure_ascii=False, sort_keys=True)
            keys.append(hashlib.sha256(binding.encode("utf-8")).hexdigest())
        return keys

    def save_blind_readings(self, records: dict[str, dict]) -> None:
        with self.condition:
            self.blind_readings.update(records)
            if self.work_dir and records:
                with (self.work_dir / 'blind_readings.jsonl').open('a', encoding='utf-8') as stream:
                    for key, value in records.items():
                        stream.write(json.dumps({'key': key, 'value': value}, ensure_ascii=False) + '\n')

    def note_validation(self, stage: str, feedback: dict) -> None:
        if not feedback:
            return
        with self.condition:
            self.validation_failures += len(feedback)
            self._append({'event': 'validation', 'stage': stage, 'failed_cells': len(feedback),
                          'reasons': list(dict.fromkeys(str(value)[:500] for value in feedback.values()))[:10]})

    def note_wire_compression(self, before_chars: int, after_chars: int) -> None:
        if before_chars <= 0 and after_chars <= 0:
            return
        with self.condition:
            self.wire_chars_before += max(0, int(before_chars))
            self.wire_chars_after += max(0, int(after_chars))

    def _backpressure(self) -> dict:
        if not (self.rate_limits or self.rate_streak):
            return {}
        return {"backpressure": {
            "limit": self.effective_limit, "streak": self.rate_streak,
            "until": time.time() + max(0, self.cooldown_until - self.clock()),
            "successes": self.success_streak, "failures": self.failure_streak,
            "slow_recovery": self.slow_recovery,
        }}

    def request(self, identity: str, stage: str, payload: dict, send):
        keys = self.keys(identity, stage, payload)
        while True:
            queued = self.clock()
            with self.condition:
                while True:
                    if self.fatal:
                        raise self.fatal
                    if self.outage_started is not None and self.clock() - self.outage_started >= 900:
                        self.fatal = FatalRelayError("unavailable", "relay unavailable for 15 minutes; resume later")
                        self.progress(force=True)
                        raise self.fatal
                    if any(self.attempts.get(key, 0) >= self.max_attempts for key in keys):
                        exhausted = []
                        for row in payload.get('rows', payload.get('suggestions', [])):
                            langs = [row['lang']] if row.get('lang') else payload.get('target_languages', [''])
                            for lang in langs:
                                single = {'rows': [row], 'target_languages': [lang]}
                                if any(self.attempts.get(key, 0) >= self.max_attempts for key in self.keys(identity, stage, single)):
                                    exhausted.append((str(row.get('request_key', row.get('review_key', ''))), str(lang)))
                        raise RequestBudgetExceeded("request budget exhausted; use explicit retry-failed after diagnosis", exhausted)
                    delay = self.cooldown_until - self.clock()
                    # After 429, let just one pending request test recovery across all roles.
                    if self.active < (1 if self.rate_streak else self.effective_limit) and delay <= 0:
                        break
                    self.condition.wait(timeout=min(max(delay, .05), 1.0))
                rate_epoch = self.pressure_epoch
                previous = max(self.attempts.get(key, 0) for key in keys)
                self._append({"event": "send", "stage": stage, "keys": keys,
                              "slot_wait": round(self.clock() - queued, 3)})
                for key in keys:
                    self.attempts[key] = self.attempts.get(key, 0) + 1
                self.active += 1
                self.peak_active = max(self.peak_active, self.active)
                self.requests += 1
                self.stage_requests[stage] = self.stage_requests.get(stage, 0) + 1
                self.retries += int(previous > 0)
                self.progress(force=True)
            started = self.clock()
            try:
                result, metadata = send()
            except ResponseTooLarge:
                with self.condition:
                    self.failed_requests += 1
                    self.usage_unknown += 1
                    self._append({'event': 'error', 'stage': stage, 'category': 'size',
                                  'elapsed': round(self.clock() - started, 3)})
                raise
            except Exception as exc:
                error = classify_error(exc)
                with self.condition:
                    self.failed_requests += 1
                    self.usage_unknown += 1
                    if isinstance(error, FatalRelayError):
                        self.fatal = error
                    elif error.category in {"transient", "rate_limit"}:
                        self.failure_streak += 1
                        self.success_streak = 0
                        self.stable_since = None
                        if self.outage_started is None:
                            self.outage_started = self.clock()
                        delay = max(error.retry_after, self.backoff_base * (min(30, 2 ** previous) + self.jitter()))
                        # A burst of responses from the same in-flight cohort is one
                        # capacity signal. Still honor every individual Retry-After.
                        if rate_epoch == self.pressure_epoch and (error.category == "rate_limit" or self.failure_streak == 3):
                            self.pressure_epoch += 1
                            if self.rate_streak or self.effective_limit < self.limit:
                                self.slow_recovery = True
                            self.effective_limit = max(1, self.effective_limit // 2)
                        if error.category == "rate_limit":
                            self.rate_streak += 1
                            floor = min(self.cooldown_seconds, 5 * 2 ** min(self.rate_streak - 1, 4))
                            delay = max(delay, floor)
                        if self.failure_streak >= 3:
                            delay = max(delay, self.cooldown_seconds)
                        self.cooldown_until = max(self.cooldown_until, self.clock() + delay)
                    self._append({"event": "error", "stage": stage, "category": error.category,
                                  "elapsed": round(self.clock() - started, 3),
                                  **self._backpressure()})
                if isinstance(error, FatalRelayError):
                    raise error from exc
                if previous + 1 >= self.max_attempts:
                    raise error from exc
                # Shared cooldown handles transport failures; malformed output has no fixed delay.
                continue
            else:
                with self.condition:
                    if rate_epoch == self.pressure_epoch:
                        self.rate_streak = self.failure_streak = 0
                        self.outage_started = None
                        self.success_streak += 1
                        if self.stable_since is None:
                            self.stable_since = self.clock()
                        sustained = (not self.slow_recovery and self.success_streak >= 8
                                     and self.clock() - self.stable_since >= 30)
                        if self.success_streak >= 20 or sustained:
                            self.effective_limit = min(self.limit, self.effective_limit + 1)
                            self.success_streak = 0
                            self.stable_since = None
                            if self.effective_limit == self.limit:
                                self.slow_recovery = False
                    usage = metadata.get("usage")
                    if isinstance(usage, dict) and usage:
                        for name, value in usage.items():
                            if isinstance(value, int):
                                self.usage[name] = self.usage.get(name, 0) + value
                    else:
                        self.usage_unknown += 1
                    self._append({"event": "result", "stage": stage,
                                  "elapsed": round(self.clock() - started, 3), "usage": usage,
                                  "model": metadata.get("model"), **self._backpressure()})
                return result
            finally:
                with self.condition:
                    self.active -= 1
                    self.condition.notify_all()
                    self.progress(force=self.fatal is not None or self.active == 0)

    def progress(self, *, force: bool = False) -> dict:
        saved = max(0, self.wire_chars_before - self.wire_chars_after)
        saved_ratio = round(saved / self.wire_chars_before, 4) if self.wire_chars_before > 0 else 0.0
        result = {"backend": "relay", "concurrency_limit": self.limit,
                  "pid": os.getpid(), "updated_at": datetime.now(timezone.utc).isoformat(timespec='seconds'),
                  "effective_concurrency": self.effective_limit, "active": self.active,
                  "rate_limit_events": self.rate_limits, "single_flight_recovery": bool(self.rate_streak),
                  "cooldown_remaining_seconds": round(max(0, self.cooldown_until - self.clock()), 3),
                  "peak_active": self.peak_active, "requests": self.requests,
                  "stage_requests": dict(sorted(self.stage_requests.items())),
                  "task_stage_totals": {stage: {**data, "usage": dict(data["usage"])}
                                        for stage, data in sorted(self.stage_totals.items())},
                  "usage_basis": "reported_usage_not_settlement",
                  "retries": self.retries,
                  "failed_requests": self.failed_requests, "usage": self.usage,
                  "context_compression": {
                      "wire_chars_before": self.wire_chars_before,
                      "wire_chars_after": self.wire_chars_after,
                      "wire_chars_saved": saved,
                      "saved_ratio": saved_ratio,
                  },
                  "validation_failed_cells": self.validation_failures,
                  "usage_unknown_requests": self.usage_unknown,
                  "stop_reason": self.fatal.category if self.fatal else None}
        if self.work_dir and (force or self.clock() - self.last_progress >= 30):
            atomic_json(self.work_dir / "relay_progress.json", result)
            self.last_progress = self.clock()
        return result


def bounded_results(function, jobs, *, workers: int):
    """At most 2 * workers queued jobs; isolate row failures, stop on global failures."""
    workers = max(1, min(MAX_API_CONCURRENCY, workers))
    iterator = iter(jobs)
    pool = ThreadPoolExecutor(max_workers=workers)
    pending = {}
    try:
        def fill():
            while len(pending) < 2 * workers:
                try:
                    job = next(iterator)
                except StopIteration:
                    break
                pending[pool.submit(function, job)] = job
        fill()
        while pending:
            done, _ = wait(pending, return_when=FIRST_COMPLETED)
            for future in done:
                job = pending.pop(future)
                try:
                    value = future.result()
                except FatalRelayError:
                    raise
                except Exception as exc:
                    yield job, None, exc
                else:
                    yield job, value, None
            fill()
    finally:
        for future in pending:
            future.cancel()
        pool.shutdown(wait=True, cancel_futures=True)


@contextmanager
def task_lock(work_dir: Path):
    from utils.large_text_multilingual_proofread import _pid_is_running
    work_dir.mkdir(parents=True, exist_ok=True)
    path = work_dir / "task.lock"
    for _ in range(2):
        try:
            descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except FileExistsError:
            try:
                owner = json.loads(path.read_text(encoding="utf-8"))
            except ValueError as exc:
                raise RuntimeError("task lock is unreadable; inspect it before resuming") from exc
            if _pid_is_running(int(owner.get("pid", 0))):
                raise RuntimeError(f"task already running under pid {owner['pid']}")
            path.unlink()
    else:
        raise RuntimeError("could not acquire task lock")
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        json.dump({"pid": os.getpid()}, stream)
    try:
        yield
    finally:
        path.unlink(missing_ok=True)
