import json

import pytest
from openpyxl import Workbook

from utils.large_text_multilingual_pack import prepare_pack, term_impact
from utils.large_text_multilingual_proofread import _language_review_row, _requires_independent_audit


def _write(path, rows):
    book = Workbook()
    book.active.title = "UI"
    for row in rows:
        book.active.append(row)
    book.save(path)
    book.close()
    return path


def _pack(tmp_path, source, languages=("EN",), **kwargs):
    pack = prepare_pack(inputs=[source], history_dirs=kwargs.pop("history_dirs", []), work_dir=tmp_path / "work",
                        target_langs=list(languages), term_base=kwargs.pop("term_base", None), **kwargs)
    return [json.loads(line) for line in pack.items_jsonl.read_text(encoding="utf8").splitlines()]


def test_purpose_specific_context_without_importing_another_scene_or_old_targets(tmp_path):
    source = _write(tmp_path / "story.xlsx", [
        ["ID", "CN", "EN", "用途", "场景", "说话人", "界面", "系列", "备注"],
        ["a", "等等", "Wait", "对白", "one", "A", "unused", "s1", "guess"],
        ["b", "等等", "Old line", "对白", "one", "B"],
        ["c", "等等", "Wait", "对白", "two", "C"],
        ["d", "等等", "Wait", "按钮", "two", "Wrong", "Lobby"],
        ["e", "铜币", "Coin", "道具名", "two", "C", "Shop", "Basic"],
        ["f", "稍后", "Later", "旁白", "three"], ["g", "等等", "Wait", "对白", "three"]])
    rows = _pack(tmp_path, source, task_mode="review")
    first, second, third, button, name, narration, speech = [r["context"] for r in rows]
    assert "next_turn" not in narration and "previous_turn" not in speech
    assert first["next_turn"] == {"speaker": "B", "text": "等等"}
    assert "screen" not in first and "series" not in first and "Old line" not in str(first)
    assert "next_turn" not in second and "previous_turn" not in third
    assert "speaker" not in button and "scene" not in button and button["screen"] == "Lobby"
    assert name["series"] == "Basic"


def test_context_is_verified_and_scoped_to_one_language_not_a_seed(tmp_path):
    evidence = tmp_path / "evidence.json"
    scope = "game@r1@en"
    obs = dict(sheet="UI", key="a", cn="领取", role="control", screen="Shop", original="Claim reward",
               approved_reference="Claim", kind="translation", retest="passed", available_width_px=62)
    payload = dict(schema="lqa-context-v1", workbook="game.xlsx", scope=scope, lang="EN",
                   review_revision="23", writeback_approved=False, observations=[obs])
    evidence.write_text(json.dumps(payload), encoding="utf8")
    source = _write(tmp_path / "game.xlsx", [
        ["ID", "CN", "EN", "FR", "用途", "界面"], ["a", "领取", None, None, "按钮", "Shop"],
        ["b", "领取", None, None, "按钮", "Shop"]])
    def pack(scope=scope):
        return _pack(tmp_path, source, ("EN", "FR"), lqa_evidence=evidence, lqa_scope=scope)
    from utils.large_text_multilingual_proofread import _review_item_key
    baseline, _ = _pack(tmp_path, source, ("EN", "FR"))
    a, b = pack()
    assert _review_item_key(a, "FR") == _review_item_key(baseline, "FR")
    assert _review_item_key(a, "EN") != _review_item_key(baseline, "EN")
    def audit_route(row):
        fix = dict(_language_review_row(row, "FR"), status="KEEP", current="Prendre", lang="FR")
        return _requires_independent_audit(fix, low_risk_sample_rate=0)
    assert audit_route(a) == audit_route(baseline) == (True, "action_or_negation")
    assert a["seed_origin"] == "api" and b["seed_origin"] == "api"
    assert "screen_evidence" not in b["context"]
    assert "Claim" in str(_language_review_row(a, "EN")["context"])
    assert "Claim" not in str(_language_review_row(a, "FR")["context"])
    assert _requires_independent_audit(dict(a, status="KEEP"), low_risk_sample_rate=0)[0]
    for wrong in ["game@r2@en", "game@r1@fr", "other@r1@en"]:
        with pytest.raises(ValueError, match="scope"):
            pack(wrong)
    payload["observations"] = [dict(obs, lang="FR")]
    evidence.write_text(json.dumps(payload), encoding="utf8")
    with pytest.raises(ValueError, match="scope"):
        pack()
    for wrong in [dict(cn="旧文"), dict(screen="Other"), dict(role="name")]:
        payload["observations"] = [{**obs, **wrong}]
        evidence.write_text(json.dumps(payload), encoding="utf8")
        with pytest.raises(ValueError, match="changed"):
            pack()


def test_retested_hint_cannot_remove_a_variable_or_reuse_another_locale(tmp_path):
    path = tmp_path / "ui.xlsx"
    evidence = tmp_path / "evidence.json"
    scope = "game@1@pt-PT"
    obs = dict(sheet="UI", key="a", cn="领取{0}", role="control", screen="Shop",
               original="Obter {0}", kind="translation", retest="passed")
    for locale, text, issue in [("pt-BR", "Receber {0}", "changed"), ("pt-PT", "Receber", "integrity"),
                                ("pt-PT", "Receber {0}", None)]:
        _write(path, [["ID", "CN", "PT", "用途", "界面", "地区语言"],
                      ["a", obs["cn"], obs["original"], "按钮", "Shop", locale]])
        data = dict(schema="lqa-context-v1", workbook=path.name, scope=scope, lang="PT", review_revision=1,
                    writeback_approved=False, observations=[dict(obs, approved_reference=text)])
        evidence.write_text(json.dumps(data), encoding="utf8")
        kwargs = dict(task_mode="review", lqa_scope=scope, lqa_evidence=evidence)
        if issue:
            with pytest.raises(ValueError, match=issue):
                _pack(tmp_path, path, ("PT",), **kwargs)
        else:
            row, = _pack(tmp_path, path, ("PT",), **kwargs)
            assert row["context"]["screen_evidence"]["translations"]["PT"]["retested_text"] == text
            assert row["translations"]["PT"] == obs["original"]


@pytest.mark.parametrize("role", ["rule", "commerce", "story", "notice"])
def test_screen_can_bind_evidence_without_polluting_other_rows(tmp_path, role):
    path = _write(tmp_path / "game.xlsx", [
        ["ID", "CN", "EN", "用途", "界面"], ["a", "领取", None, role, "Shop"],
        ["b", "领取", None, role, "Shop"]])
    evidence = tmp_path / "observations.json"
    scope = "game@r1@en"
    obs = dict(sheet="UI", key="a", cn="领取", role=role, screen="Shop", original="Claim reward",
               approved_reference="Claim", kind="translation", retest="passed")
    payload = dict(schema="lqa-context-v1", workbook="game.xlsx", scope=scope, lang="EN",
                   review_revision="23", writeback_approved=False, observations=[obs])
    evidence.write_text(json.dumps(payload), encoding="utf8")
    bound, other = _pack(tmp_path, path, lqa_evidence=evidence, lqa_scope=scope)
    assert "screen_evidence" in bound["context"] and "Shop" not in str(other)
    obs["screen"] = "Other"
    evidence.write_text(json.dumps(payload), encoding="utf8")
    with pytest.raises(ValueError, match="changed"):
        _pack(tmp_path, path, lqa_evidence=evidence, lqa_scope=scope)


def test_unscoped_history_does_not_decide_button_or_noun(tmp_path):
    old = tmp_path / "old"
    old.mkdir()
    _write(old / "history.xlsx", [["ID", "CN", "EN"], ["x", "装备", "Equipment"], ["y", "领取", "Claim"]])
    path = _write(tmp_path / "game.xlsx", [
        ["ID", "CN", "EN", "文本类型"], ["a", "装备", None, "按钮"],
        ["b", "装备", None, "名词"], ["c", "领取"]])
    rows = _pack(tmp_path, path, history_dirs=[old])
    assert [r["seed_origin"] for r in rows] == ["api", "api", "history"]


def test_single_button_term_is_not_a_noun_or_a_global_seed(tmp_path):
    terms = _write(tmp_path / "terms.xlsx", [
        ["CN", "EN", "用途"], ["装备", "Equip", "按钮"]])
    source = _write(tmp_path / "input.xlsx", [
        ["ID", "CN", "EN", "用途"], ["a", "装备", None, "按钮"],
        ["b", "装备", None, "名词"], ["c", "装备"], ["d", "装备", None, "按钮：背包"]])
    a, b, c, d = _pack(tmp_path, source, term_base=terms)
    assert a["term_hits"][0]["translations"] == d["term_hits"][0]["translations"] == {"EN": "Equip"}
    for row in (b, c):
        assert "Equip" not in str(row["term_hits"]) and row["seed_origin"] == "api"
        assert row["term_hits"][0]["ambiguous_languages"] == ["EN"]


def test_language_and_sense_specific_term_impact_with_version_lineage(tmp_path):
    source = _write(tmp_path / "input.xlsx", [
        ["ID", "CN", "EN", "PT", "用途", "地区语言"],
        ["a", "屏幕", None, None, "名词", "pt-PT"], ["b", "屏幕", None, None, "名词", "pt-BR"]])
    def terms(version, pt):
        return _write(tmp_path / (version+".xlsx"), [
            ["概念ID", "CN", "EN", "PT", "用途", "地区语言", "版本", "批准来源"],
            ["display", "屏幕", "Screen", pt, "名词", "pt-PT", version, "review"],
            ["display", "屏幕", "Screen", "Tela", "名词", "pt-BR", version, "review"]])
    a, b = _pack(tmp_path, source, ["EN", "PT"], term_base=terms("v1", "Ecrã"))
    assert [r["term_hits"][0]["translations"]["PT"] for r in (a,b)] == ["Ecrã", "Tela"]
    ledger = json.loads((tmp_path/"work"/"term_ledger.json").read_text(encoding="utf8"))
    assert ledger["terms"][0]["approval"] == "review" and ledger["terms"][0]["version"] == "v1"
    manifest = dict(manifest_path="manifest.json", inputs=dict(
        target_languages=["EN","PT"], items_jsonl=str(tmp_path/"work"/"items.jsonl")))
    assert term_impact(manifest, terms("v2", "Ecrã"))["review_required_cells"] == 0
    diff = term_impact(manifest, terms("v3", "Visor"))
    assert [(x["id"], x["lang"]) for x in diff["changes"]] == [("a", "PT")]
    assert diff["writeback_approved"] is False


def test_editorial_example_is_scoped_and_never_injects_reference_text(tmp_path):
    from utils.large_text_multilingual_proofread import _review_item_key
    from utils.localization_tradeoffs import role_payload

    path = _write(tmp_path / "game.xlsx", [
        ["ID", "CN", "EN", "FR", "用途", "界面"],
        ["a", "关闭", "Close", "Fermer", "按钮", "Shop"],
        ["b", "领取", "Tap to claim", "Recevoir", "按钮", "Shop"],
        ["c", "确认", "OK", "OK", "按钮", "Lobby"],
        ["d", "领取奖励", "Claim", "Obtenir", "标题", "Shop"],
    ])
    origin = dict(sheet="UI", row=2, key="a", cn="关闭", target="Close")
    candidate = dict(sheet="UI", row=3, key="b", cn="领取", target="Tap to claim")
    case = dict(kind="layout", before="Click to close", origin=origin, apply_to=candidate, confirmed=True,
                reusable=True, text_type="按钮", screen="Shop", lesson="omit_repeated_label")
    scope = "game@23@en"
    evidence = tmp_path / "editorial.json"

    def pack(*cases, selected_scope=scope):
        data = dict(schema="lqa-context-v1", workbook=path.name, scope=scope, lang="EN", review_revision="14",
                    writeback_approved=False, observations=[], editorial_cases=cases)
        evidence.write_text(json.dumps(data), encoding="utf8")
        return _pack(tmp_path, path, ("EN", "FR"), task_mode="review", lqa_scope=selected_scope, lqa_evidence=evidence)

    baseline = pack()
    rows = pack(case)
    assert rows[0] == baseline[0] and rows[2:] == baseline[2:]
    assert rows[1]["translations"] == baseline[1]["translations"]
    assert _review_item_key(rows[1], "FR") == _review_item_key(baseline[1], "FR")
    assert _review_item_key(rows[1], "EN") != _review_item_key(baseline[1], "EN")
    english = _language_review_row(rows[1], "EN")
    french = _language_review_row(rows[1], "FR")
    assert "editorial_hint" not in french["context"]
    assert _requires_independent_audit(dict(english, status="KEEP"), low_risk_sample_rate=0)[0]
    wire, prompt = role_payload({"rows": [english]}, "review")
    assert "Test the exception first" in prompt
    assert "Close" not in str(wire) and "Click to close" not in str(wire)
    assert "exception" in wire["rows"][0]["context"]["editorial_hint"]["translations"]["EN"]
    assert pack(dict(case, confirmed=False), dict(case, reusable=False),
                dict(case, kind="source_change"), dict(case, kind="suspect_shortening")) == baseline
    for mismatch in ("game@24@en", "other@23@en", "game@23@fr"):
        with pytest.raises(ValueError, match="scope"):
            pack(case, selected_scope=mismatch)
    for mismatch in (dict(row=5), dict(cn="领取新奖"), dict(sheet="Else"), dict(key="missing"),
                     dict(target="Hand-edited"), dict(row=4, key="c", cn="确认", target="OK"),
                     dict(row=5, key="d", cn="领取奖励", target="Claim")):
        with pytest.raises(ValueError, match="Editorial case"):
            pack(dict(case, apply_to={**candidate, **mismatch}))
    with pytest.raises(ValueError, match="scope"):
        pack(dict(case, lang="PT"))
    with pytest.raises(ValueError, match="scope"):
        pack(dict(case, origin={**origin, "scope": "older@22@en"}))
    with pytest.raises(ValueError, match="Duplicate"):
        pack(case, case)


def test_editorial_cases_do_not_join_two_different_workbooks_with_the_same_name(tmp_path):
    folder = tmp_path / "other"
    folder.mkdir()
    header = ["ID", "CN", "EN", "用途", "界面"]
    first = _write(tmp_path / "game.xlsx", [header, ["a", "关闭", "Close", "按钮", "Shop"]])
    second = _write(folder / "game.xlsx", [header, ["b", "领取", "Claim", "按钮", "Shop"]])
    evidence = tmp_path / "editorial.json"
    case = dict(kind="layout", before="Click to close", confirmed=True, reusable=True,
                text_type="按钮", screen="Shop", lesson="omit_repeated_label",
                origin=dict(sheet="UI", row=2, key="a", cn="关闭", target="Close"),
                apply_to=dict(sheet="UI", row=2, key="b", cn="领取", target="Claim"))
    evidence.write_text(json.dumps(dict(schema="lqa-context-v1", lang="EN", scope="game@1@en",
                                        workbook=first.name, review_revision="1", writeback_approved=False,
                                        observations=[], editorial_cases=[case])), encoding="utf8")
    with pytest.raises(ValueError, match="Ambiguous workbook names"):
        prepare_pack(inputs=[first, second], term_base=None, history_dirs=[], target_langs=["EN"],
                     work_dir=tmp_path / "work", task_mode="review", lqa_evidence=evidence, lqa_scope="game@1@en")
