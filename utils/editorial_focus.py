"""Advisory review routing, not permission to rewrite a target or to call a model."""
from __future__ import annotations

from collections import Counter, defaultdict
import re

from utils.localization_quality_policy import known_label, purpose_fields, requires_name_semantic_check
from utils.localization_tradeoffs import (
    check_redundancy, compact_budget, comparison_fields, copy_role, is_compact_copy, needs_expansion_review,
    possible_short_ui, validate_new_expansion, validate_review_length,
)
from utils.semantic_constraints import gameplay_facts, has_prohibition, is_ability_request
from utils.ui_length_checker import assess_ui_length, visible_text_length


_ACTION_RISK = re.compile(
    r"收起|展开|打开|关闭|开启|禁用|启用|隐藏|显示|取消|删除|领取|丢弃|卸下|解除|购买|出售|"
    r"消耗|撤回|请勿|不要|不可|不允许|仅限|除外|限购|参与即|参加即|击杀后|胜利后|"
    r"放弃|必得|未拥有|每天|每日|首[次箱充]|第一个|达到|达标|解锁|兑换|返还|自动转换|排名奖励|限量|上限|至少|至多"
)
_VALUE = re.compile(r"\d+\s*(?:[%％/次点分秒时天周月级个张份枚倍箱轮名]|[:：]\d)|[%％]|\{[^{}]+\}|<[^>]+>")


def action_risk(cn: str) -> bool:
    return bool(_ACTION_RISK.search(cn) or has_prohibition(cn))


def focus_reasons(row: dict, *, include_narrow: bool = False) -> list[str]:
    """Use the same source risks in basic triage, sampled review and tiered KEEP audit."""
    ctx, purpose = purpose_fields(row)
    role = copy_role(row)
    cn = str(row.get("cn") or "")
    primary_en = row.get("source_mode") == "en"
    source = str(row.get("translation_source") or (primary_en and row.get("reference_en")) or cn)
    reasons = []
    if row.get("risk_flags") or row.get("unresolved_issues"):
        reasons.append("reported_risk")
    if ctx.get("editorial_hint") or ctx.get("screen_evidence"):
        reasons.append("screen_evidence")
    if ctx.get("project_rules"):
        reasons.append("project_rules")
    if str(row.get("reference_en_status") or "").startswith("conflict:"):
        reasons.append("source_conflict")
    evidence = row.get("dialogue_evidence")
    if role == "story" or (isinstance(evidence, dict) and any(evidence.values())):
        reasons.append("scene")
        if re.search(r"早上|晚上|下午|凌晨|[零一二两三四五六七八九十\d]+点[零一二三四五六七八九十半\d]", source):
            reasons.append("scene_clock")
        if re.search(r"我.{0,24}你|你.{0,24}我", cn):
            reasons.append("address")
    if role == "title" and (ctx.get("scene") or re.search(r"剧情|章节|\b(?:story|chapter|scene)\b", purpose, re.I)):
        reasons.append("title_in_context")
    if row.get("name_semantic_check_required") or requires_name_semantic_check(row):
        reasons.append("name")
    if role in {"rule", "commerce", "counter", "notice", "instruction"} or (not primary_en and gameplay_facts(source)):
        reasons.append("gameplay")
    if action_risk(cn) or (primary_en and re.search(
            r"\b(?:must|cannot|never|only|guaranteed|unless|per day|first|daily|weekly|claim|exchange|purchase)\b",
            source, re.I)):
        reasons.append("action_or_condition")
    if not primary_en and is_ability_request(cn):
        reasons.append("request_tone")
    if row.get("protected_tokens") or row.get("tokens") or _VALUE.search(source):
        reasons.append("quantity_or_format")
    if len(row.get("term_hits") or []) >= 3:
        reasons.append("dense_terms")
    targets = row.get("translations") or {row.get("lang"): row.get("current")}
    checks = comparison_fields(row, role, "review" if row.get("translations") else "audit", include_layout_watch=True)
    reasons.extend("player:" + question.partition(":")[0] for question in checks.get("player_checks", []))
    if len(source) > 80 or any(len(str(t or "")) > 180 for t in targets.values()) or any(
            re.search(r"[\r\n]|\\n", str(t or "")) for t in (source, *targets.values())):
        reasons.append("long_or_multiline")
    if role in {"badge", "control", "name", "counter", "title", "general"}:
        ui_hint = row.get("is_ui") or (role == "general" and possible_short_ui(row))
        for lang, target in targets.items():
            if not lang or not target:
                continue
            # Untyped legacy rows can raise the existing soft watch, never a new UI constraint.
            if role == "general" and not primary_en and ":segment:" not in str(row.get("review_key", "")):
                limit = assess_ui_length(row.get("id"), cn, target, False, lang)
            else:
                limit = compact_budget(row, lang, target)
            if limit and limit.policy != "exempt" and limit.overflow:
                reasons.append(f"length:{lang}")
            if check_redundancy(role, target, is_ui=ui_hint):
                reasons.append(f"check_redundancy:{lang}")
    for lang, flags in checks.get("fit_checks", {}).items():
        reasons.extend(f"{flag}:{lang}" for flag in flags.get("draft", [])
                       if (flag != "ui_wide" or f"length:{lang}" not in reasons)
                       and (include_narrow or flag != "ui_narrow"))
    return reasons


def compare_basic_drafts(drafts: list[dict], revised: list[dict], languages: list[str]) -> dict:
    """Bind post-translation edits to the exact source and draft, never the business ID alone."""
    originals = {row["key"]: row for row in drafts}
    if len(originals) != len(drafts) or len(drafts) != len(revised):
        raise ValueError("Ambiguous or incomplete basic draft comparison")
    binding = ("source_file", "sheet", "row", "id", "cn", "source_mode", "translation_source", "reference_en",
               "text_type", "context", "copy_role", "name_type", "reference_en_status")
    checks = []
    for row in revised:
        original = originals.pop(row["key"], None)
        if original is None or any(original.get(k) != row.get(k) for k in binding):
            raise ValueError(f"Basic draft source mismatch: {row['key']}")
        for lang in languages:
            before = original["translations"][lang]
            after = row["translations"][lang]
            if before != after:
                validate_review_length(original, lang, before, after)
            if not needs_expansion_review(original, before, after):
                continue
            check = {"key": row["key"], "lang": lang, "before": before, "after": after,
                     "visible_delta": visible_text_length(after) - visible_text_length(before),
                     "raw_delta": len(after) - len(before)}
            receipt = (row.get("expansion_reviews") or {}).get(lang) or {}
            if receipt.get("before") != before or receipt.get("after") != after:
                check["status"] = "needs_reason" if is_compact_copy(original) else "advisory"
            else:
                check["reason"] = receipt.get("reason", "")
                try:
                    validate_new_expansion({**original, "current": before},
                                           {"final": after, "reason": check["reason"]}, "audit")
                except ValueError as exc:
                    check.update(status="needs_reason", detail=str(exc))
                else:
                    check["status"] = "reason_recorded" if is_compact_copy(original) else "advisory"
            checks.append(check)
    return {"rows": len(revised), "checks": checks,
            "unresolved": sum(c["status"] == "needs_reason" for c in checks)}


_SKILL_LABEL = re.compile(
    r"([\u3400-\u9fff]{2,8}?)(?:普攻|英雄碎片|内政技能|(?:被动|必杀)(?:技|测试|强化必杀|替换必杀|点燃|自疗|附加效果|基础属性效果)?)"
)
_ACTOR_PATTERNS = {
    "en": re.compile(r"(.{2,48}?)(?:\s+|:\s*)(?:Basic Attack|Hero Shards?|Passive|Ultimate|Administration Skill)\b.*", re.I),
    "idn": re.compile(r"(?:(?:Tes|Uji) )?(?:Pasif|Ultimate|(?:Jurus )?Pamungkas|Serangan Biasa|Pecahan Pahlawan) "
                      r"([^:]{2,48})(?::.*)?", re.I),
}


def _actor_variants(rows: list[dict]) -> dict[int, list[str]]:
    """Advisory only: a skill family can share a character even when its full labels differ."""
    families = defaultdict(dict)
    for index, row in enumerate(rows):
        match = _SKILL_LABEL.fullmatch(str(row.get("cn") or "").strip())
        if not match or row.get("source_mode") == "en" or copy_role(row) in {"story", "profile", "notice"}:
            continue
        for language, target in (row.get("translations") or {}).items():
            lang = str(language).lower().replace("_", "-").split("-")[0]
            pattern = _ACTOR_PATTERNS.get("idn" if lang == "id" else lang)
            if pattern and (actor := pattern.fullmatch(str(target or "").strip())):
                scope = (row.get("source_file"), row.get("sheet"), match[1], language)
                name = actor[1].strip().casefold()
                families[scope][index] = re.sub(r"['’]s$", "", name) if lang == "en" else name
    flags = defaultdict(list)
    for (_, _, name, lang), candidates in families.items():
        if len(set(candidates.values())) > 1:
            for index in candidates:
                flags[index].append(f"check_actor:{lang}:{name}")
    return flags


def scene_drafts(rows):
    """Retain only same-scene inputs from the initial pass, not a second copy of the full cache."""
    return [r for r in rows if known_label(purpose_fields(r)[0].get("scene")) and copy_role(r) == "story"]


def _scene_reversals(originals, rows):
    """Flag A->B / B->A after selection, never turn two editing decisions into an automatic substitution."""
    previous = {r["key"]: r for r in originals if r.get("key")}
    removed_index = defaultdict(list)
    flagged = defaultdict(set)
    for index, row in enumerate(rows):
        old = previous.get(row.get("key"))
        scene = purpose_fields(row)[0].get("scene")
        if (not old or not known_label(scene) or not row.get("sheet") or not row.get("source_file") or not row.get("row")
                or copy_role(row) != "story" or row.get("source_mode") == "en"
                or any(old.get(k) != row.get(k) for k in ("source_file", "sheet", "row", "id", "cn", "context"))):
            continue
        # Require overlapping source wording. Do not infer co-reference from adjacency alone.
        phrases = set(re.findall(r"(?=([\u3400-\u9fff]{3}))", str(row.get("cn") or "")))
        if not phrases:
            continue
        for lang, target in (row.get("translations") or {}).items():
            initial = old["translations"].get(lang)
            if not initial or initial == target:
                continue
            before, after = (set(re.findall(r"[^\W\d_]{4,}", v.casefold())) for v in (initial, target))
            removed, added = before - after, after - before
            if not (added and removed):
                continue
            scope = (row["source_file"], row["sheet"], scene, lang)
            for new in added:
                for other, anchors, inserted in removed_index.get((scope, new), ()):
                    if not anchors.isdisjoint(phrases) and any(w[:4] != new[:4] for w in inserted & removed):
                        flagged[index].add(f"check_scene_swap:{lang}:R{rows[other]['row']}")
                        flagged[other].add(f"check_scene_swap:{lang}:R{row['row']}")
            for word in removed:
                removed_index[scope, word].append((index, phrases, added))
    return flagged


def focus_plan(rows: list[dict], *, originals=None) -> dict:
    """A local checklist only. Keep physical coordinates even for duplicated business IDs."""
    flagged, ordinary = [], []
    reasons = Counter()
    variants = _actor_variants(rows)
    reversals = _scene_reversals(originals, rows) if originals else {}
    for index, row in enumerate(rows):
        item = {key: row[key] for key in ("source_file", "sheet", "row", "id", "key") if key in row}
        item["reasons"] = focus_reasons(row, include_narrow=True) + variants.get(index, [])
        item["reasons"].extend(sorted(reversals.get(index, ())))
        reasons.update(item["reasons"])
        (flagged if item["reasons"] else ordinary).append(item)
    sample = ordinary[::10]
    return {"basis": "advisory_only_not_review_evidence", "rows": len(rows),
            "risk_rows": len(flagged), "spot_checks": len(sample), "by_reason": dict(reasons),
            "priority": flagged, "sample": sample}


def review_coverage(mode: str, cells: int, proof: dict, *, requested_policy: str | None = None) -> dict:
    """Deduplication and structured slots prevent deriving physical counts from API units."""
    reviewed = proof.get("reviewed_physical_cells")
    independent = proof.get("independent_physical_cells")
    if mode == "basic":
        reviewed = independent = 0
        level = "basic"
    elif (mode not in {"full", "sampled"} or type(cells) is not int or cells <= 0
          or proof.get("proofread_mode") != mode or proof.get("protected_reverts")
          or type(proof.get("scope_physical_cells")) is not int or proof["scope_physical_cells"] != cells
          or type(reviewed) is not int
          or type(independent) is not int or not 0 <= independent <= reviewed <= cells
          or not reviewed or (mode == "full" and reviewed != cells)
          or proof.get("audit_policy") not in {"all", "risk_tiered"}
          or (proof.get("audit_policy") == "all" and proof.get("audit_auto_accepted_low_risk_cells", 0) != 0)
          or (requested_policy is not None and proof["audit_policy"] != requested_policy)
          or ((mode == "sampled" or proof["audit_policy"] == "all") and independent != reviewed)):
        reviewed = independent = None
        level = "unverified"
    elif mode == "sampled":
        level = "sampled"
    else:
        level = "full_two_pass" if independent == cells else "full_review_tiered_audit"
    return {"requested": mode, "level": level, "target_cells": cells,
            "reviewed_cells": reviewed, "independent_cells": independent}
