"""Project-bound name budgets, including unchanged drafts and reassembled audits."""
import json

import pytest
from openpyxl import Workbook

from utils.large_text_multilingual_pack import prepare_pack
from utils.large_text_multilingual_proofread import _language_review_row, _review_item_key
from utils.localization_tradeoffs import role_payload, validate_review_length
from utils.project_ui_policy import load_ui_policy, ordinary_ui_context


def test_workbook_uses_bound_limits_and_instruction_role_only(tmp_path):
    from utils.quality_harness import scan_workbook
    src = tmp_path / "published.xlsx"
    book = Workbook()
    book.active.append(["ID", "CN", "EN", "FR", "用途"])
    for purpose in ("卡名", "道具说明"):
        book.active.append([purpose, "蓝色宝石戒指", "Blue gem ring", "Bague à la pierre bleue", purpose])
    for purpose in ("操作引导", "按钮"):
        book.active.append([purpose, "点击这里切换倍数", "Switch multiplier", "Changer le multiplicateur", purpose])
    book.save(src)
    book.close()
    (tmp_path / "localization_ui.json").write_text(json.dumps({
        "project": tmp_path.name, "name_words": {"卡名": {"FR": 3}}}), encoding="utf8")

    def findings(lang, mode="cn"):
        result = scan_workbook(src, lang=lang, source_mode=mode, auto_discover_terms=False)
        return [(i["row"], i["check_type"]) for i in result.issues
                if i["check_type"] in {"name_word_overflow", "instruction_gesture_missing"}]

    assert findings("fr") == [(2, "name_word_overflow"), (4, "instruction_gesture_missing")]
    assert findings("en") == [(4, "instruction_gesture_missing")]
    assert findings("fr", "en") == [(2, "name_word_overflow")]


def test_named_budget_shared_by_translation_review_and_audit(tmp_path):
    src = tmp_path / "source.xlsx"
    book = Workbook()
    book.active.append(["ID", "CN", "EN", "FR", "ES", "用途"])
    book.active.append(["a", "蓝色宝石戒指", "Blue Gem Ring", "Bague de pierre bleue", "Anillo azul", "卡名"])
    book.active.append(["b", "蓝色宝石戒指", "Blue Gem Ring", "Bague de pierre bleue", "Anillo azul", "道具名"])
    book.save(src)
    book.close()

    def pack(name):
        path = prepare_pack(inputs=[src], history_dirs=[], work_dir=tmp_path / name, term_base=None,
                            task_mode="review", target_langs=["FR", "ES"], source_mode="en").items_jsonl
        return [json.loads(line) for line in path.read_text(encoding="utf8").splitlines()]

    before, _ = pack("before")
    (tmp_path / "localization_ui.json").write_text(json.dumps({
        "project": tmp_path.name, "name_words": {"卡名": {"FR": 3}}}), encoding="utf8")
    card, other = pack("after")
    assert _review_item_key(before, "FR") != _review_item_key(card, "FR")
    assert _review_item_key(before, "ES") == _review_item_key(card, "ES")
    tr, guide = role_payload({"rows": [card, other], "target_languages": ["FR", "ES"]}, "translate")
    assert tr["rows"][0]["name_words"] == {"FR": {"max": 3}}
    assert "standalone" in guide and "name_words" not in tr["rows"][1]
    row = _language_review_row(card, "FR")
    review, _ = role_payload({"rows": [row]}, "review")
    assert review["rows"][0]["name_words"]["FR"]["current"] == 3
    current = card["translations"]["FR"]
    long = "Bague à la pierre bleue"
    audit = dict(row, current=current, suggested=long, lang="FR")
    wire, _ = role_payload({"suggestions": [audit]}, "audit")
    assert wire["suggestions"][0]["name_words"]["FR"] == {"max": 3, "current": 3, "suggested": 4}
    for first in ("", current, long):
        with pytest.raises(ValueError, match="name_word_overflow"):
            validate_review_length(audit, "FR", first, long)
    validate_review_length(audit, "FR", current, current)
    validate_review_length(other, "FR", current, long)
    validate_review_length(card, "ES", "", "Anillo de la piedra azul")
    from utils.quality_harness import scan_cache_surface
    too_long = dict(card, translations={"FR": long})
    gate = scan_cache_surface([too_long, other], ["FR"])
    assert [(i["id"], i["auto_fix"]) for i in gate["issues"] if i["check_type"] == "name_word_overflow"] == [("a", "")]
    assert gate["hard_blockers"] == 1
    assert not scan_cache_surface([card], ["FR"])["hard_blockers"]
    ordinary = ordinary_ui_context(load_ui_policy(src), "fr", None, "卡名", "戒指", "cn")
    from utils.translation_harness import _validate_response_surface
    item = dict(id=1, source="戒指", ui_context=ordinary, newline_shape={"actual": 0, "escaped": 0})
    with pytest.raises(ValueError, match="name_word_overflow"):
        _validate_response_surface([item], {1: long}, "fr")
    _validate_response_surface([item], {1: current}, "fr")
    mixed = dict(item, source="选择关卡", context={"text_type": "界面标题"}, ui_context={"screen": "lobby"})
    with pytest.raises(ValueError, match="ui_length_overflow"):
        _validate_response_surface([mixed], {1: "Select the stage you would like to play"}, "en")
    _validate_response_surface([mixed], {1: "Select stage"}, "en")
    assert mixed["context"] == {"text_type": "界面标题"}


@pytest.mark.parametrize("bad", [{"卡名": {"FR": True}}, {"*": {"ES": 3}}, {"对白": {"FR": 3}},
                                {"卡组名": {"TH": 3}}, {"卡名": {"FR": 0}}, {"卡名": {"*": 3}}])
def test_word_rules_cannot_spill_over(tmp_path, bad):
    (tmp_path / "localization_ui.json").write_text(json.dumps({
        "project": tmp_path.name, "name_words": bad}), encoding="utf8")
    with pytest.raises(ValueError):
        load_ui_policy(tmp_path / "source.xlsx")
    assert not load_ui_policy(tmp_path.parent / "elsewhere" / "source.xlsx")


def test_count_preserves_names_distinctions_and_articles():
    from utils.name_word_policy import name_tokens

    assert name_tokens("Caisse de pommes vertes", "FR") == ["caisse", "pommes", "vertes"]
    assert name_tokens("Bola de la suerte", "ES") == ["bola", "la", "suerte"]
    assert name_tokens("Porta-chaves de flores", "PT") == ["porta-chaves", "flores"]
    assert len(name_tokens("Winter-Kugel-mit-Stern", "DE")) == 4
    assert len(name_tokens("Capa do álbum II", "PT")) == 4
    assert len(name_tokens("T-Shirt für Zwei", "DE")) == 2
    assert len(name_tokens("<b>Árbol</b> de Navidad 3", "ES")) == 3
    assert name_tokens("<size=<@1>><color=#FFAABB>Clé</color></size> {0}", "FR") == ["clé"]
    assert len(name_tokens("Chaise de la terrasse", "FR")) == 3
    assert name_tokens("E\u0301crin de fe\u0302te doré", "FR") == ["écrin", "fête", "doré"]
    assert name_tokens("Lot %1$d %s ##12 <@2> %.2f 50%", "FR") == ["lot", "50"]


def test_name_budget_is_per_display_string_not_whole_serialized_template():
    context = {"text_type": "卡名", "name_word_limits": {"translations": {"FR": 3}}}
    row = dict(cn='{"a":"小戒指","b":"蓝项链","icon":"blue_icon"}', context=context)
    ok = '{"a":"Petite bague","b":"Collier bleu","icon":"blue_icon"}'
    bad = ok.replace("Petite bague", "Petite bague en or rouge")
    with pytest.raises(ValueError, match="name_word_overflow"):
        validate_review_length(row, "FR", "", bad)
    validate_review_length(row, "FR", "", ok)
    other = dict(row, cn='["小戒指",12,"blue_icon","蓝项链"]')
    validate_review_length(other, "FR", "", '["Petite bague",12,"blue_icon","Collier bleu"]')
    wire = role_payload({"rows": [dict(row, translations={"FR": ok})]}, "review")[0]["rows"][0]
    assert wire["name_words"]["FR"]["current"] == 2
