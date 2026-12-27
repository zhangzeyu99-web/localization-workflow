"""Build the smallest relevant context from explicit columns and confirmed LQA records."""
from __future__ import annotations

from collections import Counter, defaultdict
from pathlib import Path
import re

from utils.localization_quality_policy import is_spoken_turn, known_label, split_purpose
from utils.localization_tradeoffs import COMPACT_ROLES, copy_role, is_compact_copy
from utils.structured_text_template import _strict_json_loads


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
        fields = ("screen", "feature", "series")
    elif role in {"commerce", "rule", "notice"}:
        fields = ("feature", "series")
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
        if not isinstance(ctx, dict) or ctx.get("type") != "dialogue" or not known_label(ctx.get("scene")):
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


def _apply_editorial_cases(data, lookup, lang, locale, counts):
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

    for case in data.get("editorial_cases", []):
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
                or kind == "layout" and not (is_compact_copy(origin) and is_compact_copy(target))
                or role not in lesson[1] or copy_role(target) != role or origin["sheet"] != target["sheet"]
                or origin.get("source_mode") != target.get("source_mode")):
            raise ValueError("Editorial case purpose or source scope mismatch")
        position = "scene" if role == "story" else "screen"
        for row in (origin, target):
            ctx = row["context"]
            actual = ctx.get(position) or (row.get("_binding_screen") if position == "screen" else None)
            if (not known_label(case.get(position)) or actual != case[position] or not case.get("text_type")
                    or split_purpose(ctx.get("text_type", ""))[0] != case["text_type"]):
                raise ValueError("Editorial case screen, scene or copy type mismatch")
        left, right = origin["context"], target["context"]
        if any(left.get(k) != right.get(k) for k in ("feature", "series", "speaker", "addressee")):
            raise ValueError("Editorial case feature, series or speaker direction changed")
        for side, ctx in ((case["origin"], left), (case["apply_to"], right)):
            if any(side.get(k, case.get(k)) != ctx.get(k) or case.get(k, ctx.get(k)) != ctx.get(k)
                   for k in ("feature", "series", "speaker", "addressee")):
                raise ValueError("Editorial case feature, series or speaker direction changed since approval")
        if role == "story" and (not all(known_label(left.get(k)) for k in ("speaker", "addressee"))
                                or left["speaker"] == left["addressee"]):
            raise ValueError("Editorial case needs a known speaker and listener")
        if kind == "function" and not known_label(left.get("feature")) and (
                origin["translation_source"] != target["translation_source"]):
            raise ValueError("Editorial case needs the same feature or source meaning")
        if target.get("project_memory", {}).get(lang, {}).get("copy") == "preserve":
            raise ValueError("Editorial case cannot override protected wording")
        hint = {"principle": lesson[2], "exception": lesson[3],
                "_binding": [data["scope"], data["review_revision"], origin["key"], target["key"]]}
        hints = target["context"].setdefault("editorial_hint", {"translations": {}})["translations"]
        if lang in hints:
            raise ValueError("Duplicate editorial case for the same target")
        hints[lang] = hint
        target.setdefault("editorial_links", {})[lang] = {
            "scope": data["scope"], "review_revision": data["review_revision"],
            "origin": origin["key"], "kind": kind, "lesson": case["lesson"],
        }
        counts["editorial_bound"] += 1


def apply_feedback(rows: list[dict], path: Path | None, scope: str | None, languages: list[str], *,
                   ledger=(), projects=None) -> dict:
    if path is None and not scope:
        return {}
    if not path or not scope or len(scope.split("@")) != 3:
        raise ValueError("LQA evidence requires project@build@locale")
    payload = _strict_json_loads(path.read_text(encoding="utf-8-sig"))
    exports = payload if isinstance(payload, list) else [payload]
    project, build, requested = scope.split("@")
    locales = requested.split(",")
    if (not known_label(project) or not known_label(build) or len(exports) != len(locales)
            or any(not isinstance(data, dict) or not all(isinstance(data.get(k), str)
                                                         for k in ("scope", "workbook", "lang")) for data in exports)
            or any(not re.fullmatch(r"[A-Za-z]{2,3}(?:-[A-Z]{2})?", code) for code in locales)
            or len({data.get("workbook") for data in exports}) != 1
            or len({data.get("lang") for data in exports}) != len(locales)):
        raise ValueError("LQA scope needs one export per requested target in one workbook")
    counts = Counter()
    expected = {f"{project}@{build}@{code}" for code in locales}
    for data in exports:
        if data.get("scope") not in expected:
            raise ValueError("LQA scope, version or locale mismatch")
        expected.remove(data["scope"])
        workbook = data.get("workbook")
        if (not workbook or not any(row["source_file"] == workbook for row in rows)
                or (projects or {}).get(workbook, project) != project):
            raise ValueError("LQA scope does not match the input workbook or project")
        _apply_export(data, rows, languages, ledger, counts)
    return dict(counts)


def _apply_export(data, rows, languages, ledger, counts):
    fields = ("editorial_cases", "observations", "project_memory")
    if (not any(field in data for field in fields)
            or not all(isinstance(data.get(field, []), list) for field in fields)):
        raise ValueError("Expected editorial_cases, observations or project_memory lists")
    lang = data.get("lang")
    scope = data["scope"]
    locale = scope.split("@")[2]
    language = locale.split("-")[0].upper()
    if (data.get("schema") != "lqa-context-v1" or not known_label(data.get("review_revision"))
            or data.get("writeback_approved") is not False or lang not in languages
            or lang != {"ID": "IDN"}.get(language, language)
            or (lang == "PT" and locale not in {"pt-PT", "pt-BR"})):
        raise ValueError("LQA scope, version or locale mismatch")
    lookup = defaultdict(list)
    for row in rows:
        if row["source_file"] == data["workbook"] and row.get("id") and row["id"] != "None":
            if (row.get("_binding_regions", {}).get(lang, locale.lower()) != locale.lower()
                    or any(hit.get("target_regions", {}).get(lang, locale.lower()) != locale.lower()
                           for hit in row.get("term_hits", []))):
                raise ValueError("LQA locale conflicts with the target or glossary column")
            lookup[(row["sheet"], row["id"])].append(row)
    seen_issues = set()
    for obs in data.get("observations", []):
        if not isinstance(obs, dict) or any(field in obs for field in
                                            ("scope", "workbook", "lang", "locale", "review_revision")):
            raise ValueError("LQA observation cannot override the workbook or language scope")
        if "issue_id" in obs:
            if not known_label(obs["issue_id"]) or obs["issue_id"] in seen_issues:
                raise ValueError("Missing or ambiguous LQA issue ID")
            seen_issues.add(obs["issue_id"])
        matches = lookup.get((obs["sheet"], obs["key"]), [])
        if not matches:
            counts["out_of_scope"] += 1
            continue
        if len(matches) != 1:
            raise ValueError("Ambiguous LQA binding; specify a unique field")
        row, = matches
        context = row["context"]
        role = copy_role(row)
        if (row.get("_missing_business_id") or row["cn"] != obs["cn"] or row.get("retranslate_marked") or role == "general"
                or role != obs["role"] or not isinstance(context, dict) or not known_label(obs.get("screen"))
                or row.get("_binding_locale", context.get("locale", locale)) != locale
                or (row.get("source_mode") in {"en", "cn+en"} and obs.get("reference_en") != row.get("reference_en"))
                or context.get("screen", row.get("_binding_screen")) != obs["screen"]
                or (row["translations"].get(lang) and row["translations"][lang] not in
                    (obs["original"], obs.get("approved_reference")))):
            raise ValueError("LQA screen, current target, purpose or source changed; reconfirm the affected record")
        state, kind = obs["retest"], obs["kind"]
        if state not in ("pending", "failed", "passed") or kind not in ("translation", "layout", "assembly"):
            raise ValueError("Invalid LQA evidence class")
        counts[kind + "_" + state] += 1
        # Legacy observations can lack an issue ID. Keep them visible, never use them to pin a frame.
        row.setdefault("lqa_links", {}).setdefault(lang, []).append({
            "scope": scope, "review_revision": data["review_revision"],
            **{key: obs.get(key) for key in ("issue_id", "kind", "screen", "timestamp", "batch_id",
                                            "original", "retest", "approved_reference")},
        })
        if kind != "translation" or state != "passed":
            continue
        text = obs.get("approved_reference")
        width = obs.get("available_width_px")
        if not isinstance(text, str) or not text.strip() or (width is not None and (type(width) is not int or width <= 0)):
            raise ValueError("Missing verified text or invalid measured width")
        from utils.large_text_multilingual_gate import pair_integrity_issues
        if pair_integrity_issues(row, lang, text):
            raise ValueError("LQA retested text fails integrity checks for the current source")
        reference = {"locale": locale, "retested_text": text, "available_width_px": width,
                     "_binding": [scope, data["review_revision"], row["key"]]}
        existing = context.setdefault("screen_evidence", {"translations": {}})["translations"]
        if existing.setdefault(lang, reference) != reference:
            raise ValueError("Conflicting retested wording or display widths")
        if row["seed_origin"] == "history":
            row["seed_origin"] = "api"
    if data.get("project_memory"):
        from utils.project_feedback import bind_memory
        bind_memory(data, lookup, ledger, counts)
    _apply_editorial_cases(data, lookup, lang, locale, counts)
