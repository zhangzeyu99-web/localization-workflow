"""Build the smallest relevant context from explicit columns and confirmed LQA records."""
from __future__ import annotations

from collections import Counter, defaultdict
import json
from pathlib import Path

from utils.localization_quality_policy import is_spoken_turn, split_purpose
from utils.localization_tradeoffs import COMPACT_ROLES, copy_role


_FIELDS = {
    "locale": {"地区语言", "locale"},
    "scene": {"场景", "场景id", "scene", "scene_id"},
    "speaker": {"说话人", "说话角色", "speaker"},
    "addressee": {"说话对象", "受话人", "addressee"},
    "screen": {"界面", "界面位置", "screen", "screen_id"},
    "series": {"系列", "系列名", "series"},
    "feature": {"功能", "玩法名称", "feature"},
}


def context_columns(headers: list[str]) -> dict[str, int]:
    result = {}
    for field, aliases in _FIELDS.items():
        columns = [i for i, header in enumerate(headers) if header in aliases]
        if len(columns) == 1:
            result[field] = columns[0]
    return result


def enrich_context(context, source, columns, values):
    role = copy_role({"context": context, "cn": source})
    if role == "story":
        fields = ("scene", "speaker", "addressee")
    elif role in COMPACT_ROLES | {"art", "title"}:
        fields = ("screen", "feature", "series") if role in {"name", "title"} else ("screen", "feature")
    elif role in {"commerce", "rule", "notice"}:
        fields = ("feature",)
    else:
        fields = ()
    details = {}
    for field in (*fields, "locale"):
        index = columns.get(field)
        if index is None or index >= len(values) or values[index] is None:
            continue
        value = str(values[index]).strip()
        if value and not value.startswith("="):
            details[field] = value
    if not details:
        return context
    enriched = {**(context if isinstance(context, dict) else {"type": context}), **details}
    if is_spoken_turn({"context": context}) and "scene" in details:
        enriched["type"] = "dialogue"
    return enriched


def add_scene_context(rows: list[dict]) -> None:
    # Translation sees only immediately adjacent lines in the same explicit scene.
    for index, row in enumerate(rows):
        ctx = row["context"]
        if not isinstance(ctx, dict) or ctx.get("type") != "dialogue" or not ctx.get("scene"):
            continue
        for delta, name in ((-1, "previous_turn"), (1, "next_turn")):
            if not 0 <= index + delta < len(rows):
                continue
            adjacent = rows[index + delta]
            other = adjacent["context"]
            if (adjacent["source_file"] != row["source_file"] or adjacent["sheet"] != row["sheet"]
                    or adjacent["row"] != row["row"] + delta or not isinstance(other, dict)
                    or other.get("type") != "dialogue" or other.get("scene") != ctx["scene"]):
                continue
            ctx[name] = {"speaker": other.get("speaker", "unknown"), "text": adjacent["translation_source"]}


# The private examples stay local. A model only sees a bounded principle and its counterexample.
_EDITORIAL_LESSONS = {
    "omit_repeated_label": (
        "layout", {"control", "badge", "counter", "title", "name"},
        "Omit information repeated on this screen only if the action and object remain clear.",
        "Keep a qualifier that distinguishes adjacent options, prices or reset periods.",
    ),
    "preserve_conditions": (
        "function", {"rule", "commerce", "counter", "control"},
        "Keep eligibility, direction, frequency and the strength of a promise.",
        "Do not infer ownership from newness or require victory for participation.",
    ),
    "keep_spoken_effect": (
        "style", {"story"},
        "Carry the conversational effect through the exchange in the character's voice.",
        "Do not add a joke or change the strength of a threat or promise.",
    ),
}


def _apply_editorial_cases(cases, lookup, lang, locale, counts):
    """Bind both sides of an explicit review example within this workbook and revision."""
    from utils.large_text_multilingual_gate import pair_integrity_issues

    def resolve(binding):
        candidates = lookup.get((binding["sheet"], binding["key"]), [])
        if (len(candidates) != 1 or any(field in binding for field in
                                      ("scope", "workbook", "lang", "locale", "review_revision"))):
            raise ValueError("Editorial case missing, ambiguous or overriding scope")
        row, = candidates
        ctx = row["context"]
        if (type(binding.get("row")) is not int or row["row"] != binding["row"]
                or row.get("_missing_business_id") or not str(row["id"]).strip()
                or row.get("retranslate_marked") or row.get("seed_origin") != "existing"
                or row["cn"] != binding.get("cn") or not isinstance(ctx, dict)
                or (row.get("source_mode") in {"en", "cn+en"} and binding.get("reference_en") != row.get("reference_en"))
                or row.get("_binding_locale", locale) != locale
                or not str(binding.get("target") or "").strip() or row["translations"].get(lang) != binding["target"]):
            raise ValueError("Editorial case position, source or current translation changed")
        return row

    for case in cases:
        # Scope comes exclusively from the checked envelope; reject conflicting local overrides.
        if any(field in case for field in ("scope", "workbook", "lang", "locale", "review_revision")):
            raise ValueError("Editorial case cannot override the LQA scope")
        kind = case["kind"]
        if kind not in {"function", "layout", "style", "source_change", "suspect_shortening"}:
            raise ValueError("Unknown editorial case category")
        counts["editorial_" + kind] += 1
        if (kind in {"source_change", "suspect_shortening"} or case.get("confirmed") is not True
                or case.get("reusable") is not True):
            counts["editorial_not_applied"] += 1
            continue
        lesson = _EDITORIAL_LESSONS.get(case.get("lesson"))
        if not lesson or kind != lesson[0]:
            raise ValueError("Editorial case needs a matching approved principle")
        origin = resolve(case["origin"])
        target = resolve(case["apply_to"])
        before = case.get("before")
        approved = origin["translations"][lang]
        if (not isinstance(before, str) or not before.strip() or before == approved or origin is target
                or origin["source_file"] != target["source_file"]
                or pair_integrity_issues(origin, lang, approved)):
            raise ValueError("Editorial example needs a distinct, valid revision and a different target")
        role = copy_role(origin)
        if (role == "story" and not (is_spoken_turn(origin) and is_spoken_turn(target))
                or role not in lesson[1] or copy_role(target) != role or origin["sheet"] != target["sheet"]
                or origin.get("source_mode") != target.get("source_mode")):
            raise ValueError("Editorial case purpose or source scope mismatch")
        position = "scene" if role == "story" else "screen"
        for row in (origin, target):
            ctx = row["context"]
            actual = ctx.get(position) or (row.get("_binding_screen") if position == "screen" else None)
            if (not case.get(position) or actual != case[position] or not case.get("text_type")
                    or split_purpose(ctx.get("text_type", ""))[0] != case["text_type"]):
                raise ValueError("Editorial case screen, scene or copy type mismatch")
        hint = {"principle": lesson[2], "exception": lesson[3]}
        hints = target["context"].setdefault("editorial_hint", {"translations": {}})["translations"]
        if lang in hints:
            raise ValueError("Duplicate editorial case for the same target")
        hints[lang] = hint
        counts["editorial_bound"] += 1


def apply_feedback(rows: list[dict], path: Path | None, scope: str | None, languages: list[str]) -> dict:
    if path is None and not scope:
        return {}
    if not path or not scope or len(scope.split("@")) != 3:
        raise ValueError("LQA evidence requires project@build@locale")
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict) or not isinstance(data.get("editorial_cases"), list):
        raise ValueError("Expected an editorial_cases list")
    lang = data.get("lang")
    project, build, locale = scope.split("@")
    language = locale.split("-")[0].upper()
    if (data.get("schema") != "lqa-context-v1" or data.get("scope") != scope
            or not project.strip() or not build.strip() or not locale.strip() or not str(data.get("review_revision") or "").strip()
            or data.get("writeback_approved") is not False or lang not in languages
            or lang != {"ID": "IDN"}.get(language, language)
            or (lang == "PT" and locale not in {"pt-PT", "pt-BR"})):
        raise ValueError("LQA scope, version or locale mismatch")
    lookup = defaultdict(list)
    for row in rows:
        if row["source_file"] == data["workbook"] and row.get("id") and row["id"] != "None":
            lookup[(row["sheet"], row["id"])].append(row)
    counts = Counter()
    if data.get("observations"):
        raise ValueError("This review input supports editorial_cases only; keep video observations separate")
    _apply_editorial_cases(data.get("editorial_cases", []), lookup, lang, locale, counts)
    return dict(counts)
