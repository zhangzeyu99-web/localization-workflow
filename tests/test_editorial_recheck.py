import json
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest
from openpyxl import Workbook, load_workbook

from utils import process_language_review as review
from utils.editorial_focus import compare_basic_drafts, focus_plan
from utils.large_text_multilingual_pipeline import run_pipeline
from utils.localization_tradeoffs import (
    compact_budget, copy_role, needs_expansion_review, role_payload, validate_new_expansion,
)
from utils.process_language_outputs import _build_result_full, write_outputs
from utils.semantic_constraints import gameplay_issues, validate_gameplay


def test_recheck_keeps_baseline_and_exports_only_selected_language(tmp_path):
    frame = pd.DataFrame({"ID": [1, 2], "EN": ["Off", "OK"], "TR": ["Kapat", "Tamam"]})
    cols = {"id_col": "ID", "languages": [{"translation_col": col} for col in ("EN", "TR")]}
    state = review.RowState(1, "已关闭", "Kapat")
    state.text_type = "按钮"
    state.fixed_translation = "Kapalı"
    states = {1: state, 2: review.RowState(2, "确定", "Tamam")}
    for _ in range(2):
        states, groups = review.rerun_quality_review(states, term_lookup={}, lang="tr")
    assert states[1].translation == "Kapat"
    assert "compact_expansion_review" in {issue.check_type for issue in states[1].issues}
    assert not any(issue.severity == "error" for issue in states[1].issues)
    result = write_outputs(frame, cols, states, groups, "input.xlsx", "tr", tmp_path, lang_index=None)
    assert (result["auto_fixed"], result["no_change"]) == (1, 1)
    for path, sheet, offset, expected in [
        (result["result_path"], "完整结果", 1, ("Off", "Kapalı")),
        (result["report_path"], "详细记录", 2, ("Kapat", "Kapalı")),
    ]:
        book = load_workbook(path, read_only=True)
        try:
            assert list(book[sheet].values)[1][offset:offset + 2] == expected
        finally:
            book.close()
    with pytest.raises(ValueError, match="duplicate ID"):
        _build_result_full(frame.assign(ID=[1, 1]), cols, states, 1)


def test_large_ids_and_blank_rows_do_not_share_corrections():
    first = 2**53
    frame = pd.DataFrame({"ID": [str(first), None, str(first + 1)],
                          "CN": ["开启", "", "关闭"], "EN": ["On", "", "Off"]})
    cols = {"id_col": "ID", "original_col": "CN", "languages": [{"translation_col": "EN"}]}
    states = {first: review.RowState(first, "开启", "On"),
              first + 1: review.RowState(first + 1, "关闭", "Off")}
    states[first].fixed_translation = "Enable"
    states[first + 1].fixed_translation = "Disable"
    assert _build_result_full(frame, cols, states)["EN"].tolist() == ["Enable", "", "Disable"]
    with pytest.raises(ValueError, match="duplicate ID"):
        _build_result_full(frame.assign(ID=[str(first), None, str(first)]), cols, {})
    with pytest.raises(ValueError, match="changed since review"):
        _build_result_full(frame.assign(CN=["开启", "", "已关闭"]), cols, states)


def test_style_consistency_does_not_overwrite_a_short_button(monkeypatch):
    state = review.RowState(1, "活动结束", "อีเวนต์จบแล้ว")
    state.text_type = "按钮"
    issue = SimpleNamespace(row_id=1, confidence=0.99, auto_fix="อีเวนต์สิ้นสุดแล้ว", message="统一措辞")
    monkeypatch.setattr(review, "detect_patterns", lambda *a, **k: ([], [issue]))
    review._run_pattern_checks({1: state}, True)
    assert state.fixed_translation == state.translation and state.needs_human_review
    row = {"key": "one", "id": 1, "row": 5, "cn": state.original, "text_type": "按钮",
           "translations": {"TH": state.translation}}
    edited = {**row, "translations": {"TH": issue.auto_fix}}
    assert compare_basic_drafts([row], [edited], ["TH"])["unresolved"] == 1
    receipt = {"before": state.translation, "after": issue.auto_fix, "reason": "meaning: 两处活动结束提示统一。"}
    edited["expansion_reviews"] = {"TH": receipt}
    assert compare_basic_drafts([row], [edited], ["TH"])["unresolved"] == 1
    assert not compare_basic_drafts([row], [row], ["TH"])["checks"]
    with pytest.raises(ValueError, match="source mismatch"):
        compare_basic_drafts([row], [{**edited, "row": 6}], ["TH"])
    with pytest.raises(ValueError, match="source mismatch"):
        compare_basic_drafts([row], [{**edited, "text_type": "对白"}], ["TH"])


def test_explained_edit_is_bound_to_draft_and_language():
    row = {"key": "A", "cn": "解锁新菜", "text_type": "界面标题", "translations": {"ES": "Platos"}}
    edit = {**row, "translations": {"ES": "Platos desbloqueados"}}
    receipt = {"before": "Platos", "after": "Platos desbloqueados", "reason": "meaning: restore unlocked state"}
    edit["expansion_reviews"] = {"ES": receipt}
    assert compare_basic_drafts([row], [edit], ["ES"])["unresolved"] == 0
    with pytest.raises(ValueError, match="ui_length_overflow"):
        compare_basic_drafts([row], [{**edit, "translations": {"ES": "Platos desbloqueados " * 5}}], ["ES"])
    receipt["before"] = "Otros"
    assert compare_basic_drafts([row], [edit], ["ES"])["unresolved"] == 1
    for why in ("term: 与另一处结束提示统一。", "meaning: Match the other event popup", "term: 为保持一致",
                "meaning: for consistency with other popups",
                "meaning: Match the other event popup for consistency."):
        with pytest.raises(ValueError, match="Longer compact"):
            validate_new_expansion({**row, "current": "Platos"}, {"final": receipt["after"], "reason": why}, "audit")
    for why in ("grammar: 与宾语的性数不一致", "term: 与标准术语保持一致", "meaning: 与原文的获奖条件不一致"):
        validate_new_expansion({**row, "current": "Platos"}, {"final": receipt["after"], "reason": why}, "audit")


def test_unknown_layout_is_a_hint_not_a_limit():
    row = {"cn": "领取", "context": {"type": "language"}}
    assert copy_role(row) == "general" and compact_budget(row, "en", None) is None
    assert needs_expansion_review(row, "Claim", "Tap to claim")
    assert "untyped short" in role_payload({"rows": [row]}, "translate")[1]
    for more in ({"text_type": "对白"}, {"text_type": "技能说明"}, {"source_mode": "en"},
                 {"review_key": "a:segment:1"}, {"cn": "别走！"}):
        assert not needs_expansion_review({**row, **more}, "Go", "Please stay!")


@pytest.mark.parametrize("cn,lang,bad,good", [
    ("已关闭", "tr", "Kapat", "Kapalı"),
    ("已开启", "tr", "Aç", "Açık"),
    ("已开启", "en", "Disabled", "On"),
    ("已关闭", "tr", "Açık", "Kapalı"),
    ("已开启", "pl", "Wyłączone", "Włączone"),
    ("每日任务首个宝箱可获得加速道具，使用后24小时内开始的大世界采集速度提升",
     "en", "Every daily task chest", "The first daily task chest grants a boost for gathering started within 24h."),
    ("不满足升星条件", "pl", "Brak wymagań awansu.", "Nie spełniasz wymagań awansu."),
    ("25%%概率攻击1个随机额外目标", "pl", "25%% szans na trafienie 1 dodatkowego celu.",
     "25%% szans na trafienie 1 losowego dodatkowego celu."),
    ("25%%概率攻击1个随机额外目标", "tr", "%%25 şansla 1 ek hedefi vurur.",
     "%%25 şansla rastgele 1 ek hedefi vurur."),
    ("24小时内开始的大世界采集速度提升", "tr", "24 saat boyunca toplama hızı artar.",
     "İlk 24 saatte başlayan toplamalarda hız artar."),
    ("持续时间内开始的采集速度提升", "pl", "Po użyciu tempo zbiorów wzrasta.",
     "Tempo zbiorów rozpoczętych w trakcie efektu wzrasta."),
])
def test_conditions_survive_shortening(cn, lang, bad, good):
    assert gameplay_issues(cn, bad, lang)[0][0] == "semantic_action_condition_missing"
    assert not gameplay_issues(cn, good, lang)
    validate_gameplay({"cn": cn, "source_mode": "en"}, lang, bad)


def test_commands_and_continuous_buffs_are_valid_in_their_own_context():
    assert not gameplay_issues("25%%概率攻击1个随机额外目标",
                               "25%% szans na trafienie 1 dodatkowego celu na chybił trafił.", "pl")
    assert not gameplay_issues("关闭", "Kapat", "tr")
    assert not gameplay_issues("24小时内采集速度提升", "24 saat boyunca toplama hızı artar.", "tr")


def test_skill_family_advisory_is_sheet_language_and_usage_scoped():
    def skill(i, source, en, idn, **info):
        return dict(id=i, cn=source, translations={"EN": en, "IDN": idn}, **info)
    rows = [skill(1, "猎手被动", "Hunter Passive", "Pasif Pemburu"),
            skill(2, "猎手必杀测试", "Ranger Ultimate Test", "Tes Ultimate Pemburu"),
            skill(3, "猎手普攻", "Hunter Basic Attack", "Serangan Biasa Pemburu", sheet="Other"),
            skill(4, "猎手普攻", "Hunter Basic Attack", "Serangan Biasa Lain", text_type="对白")]
    flags = [(r["id"], reason) for r in focus_plan(rows)["priority"]
             for reason in r["reasons"] if reason.startswith("check_actor:")]
    assert flags == [(1, "check_actor:EN:猎手"), (2, "check_actor:EN:猎手")]
    assert rows[1]["translations"]["EN"] == "Ranger Ultimate Test"
    rows[0]["translations"]["EN"] = "Ranger’s Passive"
    assert not any(r.startswith("check_actor:") for item in focus_plan(rows)["priority"] for r in item["reasons"])


class _ButtonClient:
    def translate_batch(self, rows, target_langs):
        return [dict(request_key=r["request_key"], translations={"EN": "Claim"}) for r in rows]

    def review_batch(self, rows, target_langs):
        assert all(":segment:" in r["review_key"] for r in rows)
        return [dict(review_key=r["review_key"], lang="EN", status="FIX", suggested="Claim now",
                     reason="style") for r in rows]

    def audit_batch(self, suggestions):
        return [dict(review_key=r["review_key"], lang="EN", decision="ACCEPT", final=r["suggested"],
                     reason="meaning: restore immediacy") for r in suggestions]


def _run_button(tmp_path, cn, mode):
    source = tmp_path / "ui.xlsx"
    wb = Workbook()
    wb.active.append(["ID", "CN", "EN", "文本类型"])
    wb.active.append([1, cn, None, "按钮"])
    wb.save(source)
    wb.close()
    client = _ButtonClient()
    return run_pipeline(inputs=[source], term_base=None, history_dirs=[], target_langs=["EN"],
                        task_dir=tmp_path, relay_config=None, proofread_mode=mode,
                        translation_client=client, reviewer=client, auditor=client)


def test_structured_expansion_checks_review_reason_on_whole_button(tmp_path):
    with pytest.raises(ValueError, match="Longer compact"):
        _run_button(tmp_path, "<b><i><u><color=#FF0000>立即领取</color></u></i></b>", "full")


def test_native_basic_repair_keeps_draft_and_bound_reason(tmp_path, monkeypatch):
    monkeypatch.setattr("utils.large_text_residue_repair.repair_text",
                        lambda text, row, lang: ("Collect", ["term:领取"]))
    result = _run_button(tmp_path, "领取", "basic")
    artifacts = json.loads(result.manifest.read_text(encoding="utf8"))["artifacts"]
    read = lambda field: json.loads(Path(artifacts[field]).read_text(encoding="utf8"))
    assert read("basic_draft")["translations"]["EN"] == "Claim"
    assert read("initial_cache")["translations"]["EN"] == "Collect"
    assert read("basic_expansions")["checks"][0]["status"] == "reason_recorded"
def test_scene_reversal_uses_both_final_decisions_and_real_rows():
    from utils.editorial_focus import focus_plan, scene_drafts

    def story(row, cn, word, scene="hall", book="a", purpose="旁白"):
        return dict(key=str(row), id=f"line{row}", row=row, sheet="Events", source_file=book, cn=cn,
                    context=dict(text_type=purpose, scene=scene), translations={"FR": word, "ES": "capa"})

    def flags(first="cape", last="manteau", selected=None, cn="他拿走红色披肩。", **fields):
        drafts = [story(11, "她披上红色披肩。", first), story(27, cn, last, **fields)]
        finals = [dict(drafts[i], translations={"FR": text, "ES": "capa"})
                  for i, text in enumerate((last, selected or first))]
        report = focus_plan(finals, originals=scene_drafts(drafts))
        return {r for r in report["by_reason"] if r.startswith("check_scene_swap:")}

    assert flags() == {"check_scene_swap:FR:R27", "check_scene_swap:FR:R11"}
    assert not flags(selected="manteau")
    assert not flags(cn="另一个人打开了门。")
    assert not flags(scene="outside")
    assert not flags(scene="unknown")
    assert not flags(book="b")
    assert not flags(purpose="卡名")
    assert not flags(first="chapeau", last="chapeaux")
