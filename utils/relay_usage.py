"""Read the native runner's usage journal without starting or resuming any requests."""
from __future__ import annotations

from collections import Counter
import json
import math
from pathlib import Path


def _journal_event(line: str) -> dict:
    event = json.loads(line)
    if not isinstance(event, dict) or event.get("event") not in (
            "send", "result", "error", "reset_exhausted", "validation"):
        raise ValueError("unknown request event")
    kind, stage = event["event"], event.get("stage")
    if kind != "reset_exhausted" and not (isinstance(stage, str) and stage.strip()):
        raise ValueError("missing request stage")
    if kind in ("send", "reset_exhausted"):
        keys = event.get("keys")
        # Retrying after a local gate failure can legitimately reset zero exhausted cells.
        if (not isinstance(keys, list) or (kind == "send" and not keys)
                or not all(isinstance(k, str) and k for k in keys)):
            raise ValueError("invalid request keys")
    for key in ("slot_wait", "elapsed"):
        value = event.get(key)
        if value is None:
            event.pop(key, None)
        elif type(value) not in (float, int) or value < 0 or not math.isfinite(value):
            raise ValueError("invalid request timing")
    usage = event.get("usage")
    if usage is not None and (not isinstance(usage, dict) or any(
            (k.endswith("_tokens") and v is not None and type(v) is not int)
            or (type(v) is int and v < 0) for k, v in usage.items())):
        raise ValueError("invalid usage")
    if type(event.get("failed_cells", 0)) is not int or event.get("failed_cells", 0) < 0:
        raise ValueError("invalid failed cell count")
    return event


def journal_usage(path: Path) -> dict:
    sent, pending = Counter(), Counter()
    malformed = tokens = receipts = 0
    with path.open(encoding="utf-8-sig") as stream:
        for line in stream:
            try:
                event = _journal_event(line)
            except (ValueError, OverflowError):
                malformed += 1
                continue
            kind, stage = event["event"], event.get("stage")
            if kind == "send":
                pending[stage] += 1
                sent[stage] += 1
            elif kind in {"result", "error"}:
                if not pending[stage]:
                    malformed += 1
                    continue
                pending[stage] -= 1
                usage = event.get("usage") or {}
                total = usage.get("total_tokens")
                parts = [usage[k] for k in ("prompt_tokens", "completion_tokens") if usage.get(k) is not None]
                if total is not None and (sum(parts) == total if len(parts) == 2 else sum(parts) <= total):
                    receipts += 1
                    tokens += total
            # reset_exhausted (including an empty reset) and validation are not sends.
    complete = not malformed and not any(pending.values())
    return {"stage_requests": dict(sent), "sent_requests": sum(sent.values()),
            "journal_complete": complete, "malformed_journal_lines": malformed,
            "unresolved_requests": sum(pending.values()), "reported_tokens": tokens if receipts else None,
            "usage_complete": bool(sent and complete and receipts == sum(sent.values()))}
