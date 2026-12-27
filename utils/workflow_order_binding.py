"""Immutable inputs of one coordinated run. Never read relay secrets on status/watch."""
from __future__ import annotations

from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit

from utils.large_text_multilingual_gate import read_jsonl
from utils.large_text_multilingual_runner import _file_version, read_json


def service_versions(args):
    return [_file_version(Path(args[k])) for k in ("relay_config", "review_relay_config", "audit_relay_config")
            if args.get(k)]


def service_identity(args):
    """Compare role-specific checkpoint identities. A new API key alone is not a new model."""
    from utils.large_text_multilingual_executor import QUALITY_POLICY_VERSION, _flatten_config

    identities = {}
    for role in ("relay_config", "review_relay_config", "audit_relay_config"):
        path = args.get(role) or args.get("relay_config")
        if path:
            config = _flatten_config(read_json(Path(path)))
            url = str(config.get("base_url") or "").rstrip("/")
            parts = urlsplit(url)
            model = str(config.get("model") or "")
            if (not model or not parts.hostname or parts.username is not None or parts.password is not None
                    or parts.query or parts.fragment or parts.scheme not in {"http", "https"}):
                raise ValueError("coordinated work requires a credential-free endpoint and explicit model")
            identities[role] = f"openai-compatible:{url}:{model}:{QUALITY_POLICY_VERSION}"
    return identities


def verify_client(client, role, services):
    if services and role in services and getattr(client, "checkpoint_identity", None) != services[role]:
        raise ValueError("active relay does not match the pinned role")


def pack_versions(path, manifest, config):
    from utils.large_text_multilingual_runner import critical_path_for

    args = config["arguments"]
    native = manifest["inputs"]
    root = path.parent
    expected = {
        "proofread_mode": "full", "audit_policy": "all",
        "source_mode": args.get("source_mode", "cn"), "task_mode": args.get("task_mode", "translate"),
        "target_languages": [str(lang).upper() for lang in args["target_langs"]],
        "workbook_count": len(args["inputs"]), "items_jsonl": str(root / "items.jsonl"),
        "source_rows_jsonl": str(root / "source_rows.jsonl"),
    }
    phases = [p for p in manifest["critical_path"] if p != "glossary_enrichment"]
    if (any(native.get(k) != v for k, v in expected.items()) or not expected["target_languages"]
            or phases != critical_path_for("full") or native.get("style_hint", "") != config["style_hint"]
            or manifest["manifest_path"] != str(path) or manifest["work_dir"] != str(root)):
        raise ValueError("manifest drift: verify original pack, review policy and target languages")
    stats = read_json(root / "prepare_stats.json")
    if any(Path(stats[k]).resolve() != root / name for k, name in (
            ("items_jsonl", "items.jsonl"), ("source_rows_jsonl", "source_rows.jsonl"),
            ("prepare_stats", "prepare_stats.json"))):
        raise ValueError("redirected pack contents")
    return prepared_versions(root)


def prepared_versions(root):
    return [_file_version(root / name) for name in (
        "items.jsonl", "source_rows.jsonl", "prepare_stats.json", "seed_memory.json")]


def cells(path, languages, *, single_book=False):
    """A renumbered split still represents the same business ID, never a new unit."""
    rows = read_jsonl(path)

    def identity(row):
        book = "" if single_book else row["source_file"]
        rid = "" if row.get("id") is None else str(row["id"]).strip()
        return book, row["sheet"], rid

    counts = Counter(map(identity, rows))
    scope = set()
    for row in rows:
        business = identity(row)
        position = row["row"] if not business[-1] or counts[business] > 1 else None
        for lang in languages:
            scope.add((*business, position, lang))
    if not scope or len(scope) != len(rows) * len(languages):
        raise ValueError("duplicate or empty physical scope")
    return scope
