"""Local coordination only. No model calls, delivery, scheduling or writes to business files."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from utils import workflow_order as orders  # noqa: E402


def parse(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("version")
    watch = sub.add_parser("watch", help="Read new orders under selected projects; never start work")
    observe = sub.add_parser("observe", help="Offline comparison of scoped orders, no execution or writes")
    observe.add_argument("--baseline", type=Path, action="append", default=[], help="Prior order.json")
    observe.add_argument("--evidence", type=Path, help="Optional scoped, independently verified follow-up facts")
    observe.add_argument("--compare-font", type=Path, action="append", default=[],
                         help="Optional local TTF/OTF for paired static short-label widths, not device fit")
    for command in (watch, observe):
        scope = command.add_mutually_exclusive_group(required=True)
        scope.add_argument("--project", type=Path, action="append", dest="projects")
        scope.add_argument("--workspace", type=Path, help="Only immediate project children with a new order directory")
        if command is observe:
            scope.add_argument("--order", type=Path, action="append", dest="paths")
    create = sub.add_parser("open")
    create.add_argument("--project", type=Path, required=True)
    create.add_argument("--key", required=True)
    create.add_argument("--source-revision", required=True)
    create.add_argument("--endpoint", choices=orders.ENDPOINTS, default="local")
    create.add_argument("--tail-seconds", type=int, help="Measured time from last native completion to acceptance")
    for action in ("status", "plan", "repair", "reconcile", "offer", "accept", "withdraw", "hold", "release",
                   "report", "local", "delivered"):
        cmd = sub.add_parser(action)
        cmd.add_argument("--order", type=Path, required=True, dest="path")
        if action != "status":
            cmd.add_argument("--actor", required=True)
            cmd.add_argument("--revision", type=int, required=True)
        if action == "offer":
            cmd.add_argument("--to", required=True)
            cmd.add_argument("--note", required=True, help="Next step and evidence location, no customer content")
        if action in ("hold", "release", "report", "repair", "reconcile"):
            cmd.add_argument("--reason", required=True)
        if action == "reconcile":
            cmd.add_argument("--manifest", required=True, type=Path)
            cmd.add_argument("--new-task-dir", type=Path, help="Only for a failed startup without native work")
        if action == "repair":
            cmd.add_argument("--task-dir", type=Path, action="append", dest="task_dirs", required=True)
        if action in ("local", "delivered"):
            cmd.add_argument("--receipt", required=True, type=Path)
        if action == "plan":
            plan = cmd
        if action == "report":
            report = cmd
    create.add_argument("--actor", required=True)
    for cmd in (create, report):
        cmd.add_argument("--promised-by", help="Actual commitment with timezone")
        cmd.add_argument("--next-report-at", help="Actual checkpoint with timezone; default +30 min")
    for cmd in (create, plan):
        cmd.add_argument("--task-dir", type=Path, action="append", dest="task_dirs", required=cmd is plan, default=[])
        cmd.add_argument("--cells", type=int, required=cmd is plan, help="Expected physical business cells, not API units")
    return vars(parser.parse_args(argv))


def main(argv=None):
    args = parse(argv)
    action = args.pop("action")
    try:
        if action == "version":
            result = orders.runtime_identity()
        elif action == "open":
            result = {"order": str(orders.open_order(**args)), "revision": 1}
        elif action == "status":
            result = orders.snapshot(orders.load_order(args["path"]))
        elif action in {"watch", "observe"}:
            workspace = args["workspace"]
            if workspace and not workspace.is_dir():
                raise ValueError("workspace directory unavailable")
            projects = args["projects"] if not workspace else [
                d.parent.parent for d in workspace.resolve(strict=True).glob("*/_work/.orders") if d.is_dir()]
            if action == "watch":
                result = sorted(orders.watch(projects), key=orders.attention_priority)
            else:
                from utils.order_observation import observe
                paths = args["paths"] or [p for d in projects for p in
                                          sorted((d.resolve(strict=True) / "_work" / ".orders").glob("job-*/order.json"))]
                facts = orders._read(args["evidence"])["orders"] if args["evidence"] else []
                result = observe(paths, baseline=args["baseline"], evidence=facts, fonts=args["compare_font"])
        else:
            result = {"revision": orders.update(action=action, **args)}
    except (OSError, KeyError, ValueError, TypeError, RuntimeError, subprocess.SubprocessError) as exc:
        print(json.dumps({"error": str(exc), "action": action, "accepted": False}, ensure_ascii=False))
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
