import json
import os
from datetime import datetime, timedelta, timezone

from openpyxl import Workbook, load_workbook
import pytest

from utils import large_text_multilingual_proofread as proof
from utils import order_assembly as assembly
from utils import xlsx_translation_writeback as xlsx
from utils.language_config import workbook_headers
from utils.large_text_multilingual_pack import _language_columns, _load_terms, _term_hits
from utils.review_ui_budget import review_payload
from utils.quality_harness_rules import _check_person_name_terms
from utils.quality_harness_terms import _detect_columns, name_category_from_note
from utils.relay_usage import journal_usage
from utils.workflow_measurement import _checked_assembly


def test_review_and_audit_wire_budget_without_network(tmp_path, monkeypatch):
    from utils.large_text_multilingual_executor import OpenAICompatibleClient

    config = tmp_path / "offline.json"
    config.write_text('{"base_url":"https://example.invalid","model":"offline"}', encoding="utf8")
    client = OpenAICompatibleClient(config)
    sent = []

    def capture(url, body, headers):
        system, content = json.loads(body)["messages"]
        sent.append((system["content"], json.loads(content["content"])))
        return json.dumps({"choices": [{"message": {"content": '{"rows":[]}'}}]})

    monkeypatch.setattr(client, "_post_json_bytes", capture)
    item = dict(review_key="a", cn="领取", context={"text_type": "按钮"}, translations={"EN": "Claim"})
    client.review_batch([item], ["EN"])
    client.audit_batch([dict(item, lang="EN", status="KEEP", current="Claim", suggested="Claim")])
    assert len(sent) == 2
    for (system, payload), key in zip(sent, ["rows", "suggestions"]):
        assert "ui_length" in system and payload[key][0]["ui_length"]["EN"]["current"] == 5
    assert "ui_length" not in item


def test_button_budget_in_both_reviews_without_changing_blind_or_rules():
    current = "Desbloq. todas las funciones"
    row = dict(id="button_2", cn="解锁所有功能", context={"text_type": "button"},
               review_key="a", translations={"ES": current, "PT": "Liberar todas as funções"})
    rule = dict(row, context={"text_type": "玩法说明"})
    review = review_payload({"rows": [row, rule]}, "review")[0]["rows"]
    assert review[0]["ui_length"]["ES"] == dict(budget=26, current=25, policy="hard")
    assert review[0]["ui_length"]["PT"]["current"] == 21
    assert "ui_length" not in row and "ui_length" not in review[1]
    assert review_payload({"rows": [row]}, "blind") == ({"rows": [row]}, "")
    fix = dict(row, lang="ES", current=current, status="KEEP", suggested=current)
    audit = review_payload({"suggestions": [fix]}, "audit")[0]["suggestions"][0]
    assert audit["ui_length"]["ES"] == dict(review[0]["ui_length"]["ES"], suggested=25)
    long = "Desbloquear todas las funciones"
    response = dict(review_key="a", lang="ES", reason="meaning: restore verb")
    with pytest.raises(ValueError, match="ui_length_overflow"):
        proof._validate_suggestions([row], [dict(response, status="FIX", suggested=long)], ["ES"])
    with pytest.raises(ValueError, match="ui_length_overflow"):
        proof._validate_audit([fix], [dict(response, decision="REVISE", final=long)])
    assert proof._validate_suggestions([row], [dict(response, status="KEEP")], ["ES"])[0]["suggested"] == current


def test_full_glossary_match_only_shields_the_name_inside_it():
    def check(cn, text, term="Ivory Ship"):
        return _check_person_name_terms(1, cn, text, [("白鸦", "Raven")], "en", {"白鸦号": term})

    assert not check("白鸦号", "Ivory Ship")
    assert not check("白鸦登上白鸦号", "Raven boards the Ivory Ship")
    assert check("白鸦登上白鸦号", "Boards the Ivory Ship")
    assert check("白鸦号", "Ship")
    assert check("白鸦号", "Ship", "")
    assert check("白鸦", "Ivory Ship")
    terms = [{"source": "白鸦号"}, {"source": "白鸦", "strict": True}]
    assert _term_hits("白鸦号，白鸦号", terms) == terms[:1]
    assert _term_hits("白鸦号上的白鸦", terms) == terms
    assert check("白鸦号上的白鸦", "Ivory Ship")
    ordinary = [{"source": "庆典徽章"}, {"source": "徽章", "strict": False}]
    assert _term_hits("庆典徽章，购买徽章", ordinary) == ordinary[:1]
    assert name_category_from_note("外观") == ""
    assert name_category_from_note("外观", include_items=True) == "外观"


def test_serial_business_key_and_indonesian_are_disjoint():
    book = Workbook()
    ws = book.active
    ws.append(["ID", "CN", "EN", "ES", "PT", "ID", "备注"])
    ws.append([1, "动作", "Move", "Mover", "Mover", "btn_1", "A"])
    assert _detect_columns(ws, "en") == (5, 1, 2)
    assert _detect_columns(ws, "idn") == (5, 1, None)
    assert xlsx._headers(ws)[0] == "sequence"
    assert ws["A1"].value == "ID" and ws["F1"].value == "ID"
    ws.append([2, "动作", "", "", "", "btn_1", "B"])
    with pytest.raises(ValueError, match="ambiguous ID"):
        xlsx._headers(ws)
    ws["F3"] = "123"
    with pytest.raises(ValueError, match="ambiguous ID"):
        xlsx._headers(ws)
    headers = workbook_headers(["ID", "Cn", "Type", "en", "id", "vn"])
    assert _language_columns(headers, ["IDN", "VI"]) == {"IDN": 4, "VI": 5}
    assert xlsx._target_columns(headers, ["IDN"]) == {"IDN": 5}
    with pytest.raises(ValueError, match="missing target"):
        _language_columns(workbook_headers(["ID", "CN", "EN"]), ["IDN"])
    with pytest.raises(ValueError, match="ambiguous"):
        workbook_headers(["ID", "CN", "EN", "id", "IDN"])
    sea = book.create_sheet()
    sea.append(["ID", "CN", "EN", "TH", "VI", "ID"])
    sea.append([1, "领取奖励", "Claim", None, None, "Klaim Hadiah"])
    assert _detect_columns(sea, "idn") == (0, 1, 5)
    sea.append([2, "领取奖励", "Claim", None, None, "reward_id"])
    with pytest.raises(ValueError, match="ambiguous"):
        xlsx._headers(sea)
    sea["F1"] = "id"
    sea["F2"] = "reward_key"
    with pytest.raises(ValueError, match="ambiguous"):
        xlsx._headers(sea)
    sea["G1"] = "备注"
    with pytest.raises(ValueError, match="ambiguous"):
        xlsx._headers(sea)


def test_ambiguous_language_is_not_treated_as_missing_reference(tmp_path):
    wb = Workbook()
    wb.active.append(["ID", "CN", "IDN", "Indonesian"])
    wb.active.append([1, "确认", "Ya", "OK"])
    path = tmp_path / "glossary.xlsx"
    wb.save(path)
    with pytest.raises(ValueError, match="ambiguous target"):
        _detect_columns(wb.active, "idn")
    with pytest.raises(ValueError, match="ambiguous target"):
        _load_terms(path, ["IDN"])


def _split(tmp_path):
    source = tmp_path / "source.xlsx"
    book = Workbook()
    sheet = book.active
    sheet.append(["ID", "CN", "en", "id", "备注"])
    sheet.append([41, "确认", "OK", None, "A"])
    sheet.append([53, "取消", None, None, "B"])
    book.save(source)
    rows = [dict(source_file="one.xlsx", id="53", row=2, sheet="Sheet", cn="取消", translations={"EN": "Cancel"}),
            dict(source_file="two.xlsx", id="41", row=2, sheet="Sheet", cn="确认", translations={"IDN": "Konfirmasi"}),
            dict(source_file="two.xlsx", id="53", row=3, sheet="Sheet", cn="取消", translations={"IDN": "Batal"})]
    edits = {"changes": [dict(id=53, cn="取消", lang="EN", before="Undo", after="Cancel", reason="already fixed"),
                         dict(id=41, cn="确认", lang="IDN", before="Konfirmasi", after="Ya", reason="reviewed")]}
    return source, rows, edits


def test_stage_order_is_local_and_keeps_existing_targets(tmp_path, monkeypatch):
    source, rows, edits = _split(tmp_path)
    path = tmp_path / "matrix.json"
    path.write_text(json.dumps(edits), encoding="utf8")
    dest = tmp_path / "_work" / "merged"
    batches = {dest.parent / "en": (rows[:1], ["EN"]), dest.parent / "idn": (rows[1:], ["IDN"])}
    monkeypatch.setattr(assembly, "native_cache", lambda path: batches[path])
    monkeypatch.setattr("utils.xlsx_layout_probe.verify_excel_values",
                        lambda paths: [{"normal_open": True, "cells": 15}])
    args = (source, list(batches), ["EN", "IDN"], dest, None, path)
    with pytest.raises(ValueError, match="project"):
        assembly.stage_order(source, [tmp_path / "other" / "_work" / "en"], *args[2:])
    assert not dest.exists()
    stage = assembly.stage_order(*args)
    assert stage["protected_by_language"] == {"EN": 1}
    assert stage["post_translation_edits"] == stage["already_applied_edits"] == 1
    assert stage["checked_target_cells"] == 4 and stage["new_cells"] == 3
    assert stage["state"] == "candidate" and not (dest / "publication.json").exists()
    assert list(load_workbook(stage["candidate"]).active.values)[1:] == [
        (41, "确认", "OK", "Ya", "A"), (53, "取消", "Cancel", "Batal", "B")]
    assert load_workbook(source).active["D2"].value is None
    with pytest.raises(ValueError, match="new directory"):
        assembly.stage_order(*args)
    books, langs = {source.name}, ["EN", "IDN"]
    edits.update(output=source.name, expected=list(load_workbook(stage["candidate"]).active.values))
    (dest / "matrix.json").write_text(json.dumps(edits), encoding="utf8")
    cache = dest / "assembled.jsonl"
    publication = dict(status="accepted", hard_blockers_after_adjudication=0, new_cells=3,
                       preserved_existing_en=1, gate=dict(delivery_dir=str(dest / "candidate")),
                       bind=dict(cache_jsonl=str(cache)))
    native = {k: v for batch, ls in batches.values() for k, v in assembly.cell_matrix(batch, ls, books).items()}
    final = assembly.cell_matrix(assembly.gate.read_jsonl(cache), langs, books)
    when = datetime.now(timezone.utc)
    assert _checked_assembly(dest, publication, when, books, langs, native, final)["post_translation_edits"] == 1
    with pytest.raises(ValueError, match="published value"):
        _checked_assembly(dest, publication, when - timedelta(days=1), books, langs, native, final)
    with pytest.raises(ValueError, match="published value"):
        _checked_assembly(dest, dict(publication, preserved_existing_en=2), when, books, langs, native, final)


def test_stage_order_rechecks_compact_edits_before_creating_candidate(tmp_path, monkeypatch):
    source, rows, _ = _split(tmp_path)
    dest = tmp_path / "_work" / "merged"
    rows[0]["text_type"] = "按钮"
    rows[2]["context"] = "language"
    rows[0]["translations"]["EN"] = "Undo"
    batches = {dest.parent / "en": (rows[:1], ["EN"]), dest.parent / "idn": (rows[1:], ["IDN"])}
    monkeypatch.setattr(assembly, "native_cache", lambda path: batches[path])
    monkeypatch.setattr("utils.xlsx_layout_probe.verify_excel_values",
                        lambda paths: [{"normal_open": True, "cells": 15}])
    path = tmp_path / "edits.json"
    edit = dict(id=53, cn="取消", lang="EN", before="Undo", after="Cancel",
                reason="meaning: match the other button")

    def stage():
        path.write_text(json.dumps({"changes": [edit]}), encoding="utf8")
        return assembly.stage_order(source, list(batches), ["EN", "IDN"], dest, None, path)

    with pytest.raises(ValueError, match="53:EN: Longer compact"):
        stage()
    batches = dict(reversed(list(batches.items())))
    with pytest.raises(ValueError, match="53:EN: Longer compact"):
        stage()
    assert not dest.exists()
    edit["reason"] = "meaning: cancel the operation, not undo the previous action"
    result = stage()
    assert result["short_expansions"][0]["after"] == "Cancel"
    assert (dest / "editorial_focus.json").is_file()


def test_input_changing_during_excel_readback_does_not_expose_candidate(tmp_path, monkeypatch):
    source, rows, _ = _split(tmp_path)
    dest = tmp_path / "_work" / "trial"
    runs = {dest.parent / "en": (rows[:1], ["EN"]), dest.parent / "idn": (rows[1:], ["IDN"])}
    monkeypatch.setattr(assembly, "native_cache", lambda path: runs[path])

    def concurrent_edit(paths):
        with source.open("ab") as stream:
            stream.write(b" ")
        return [{"normal_open": True, "cells": 15}]

    monkeypatch.setattr("utils.xlsx_layout_probe.verify_excel_values", concurrent_edit)
    with pytest.raises(ValueError, match="inputs changed"):
        assembly.stage_order(source, list(runs), ["EN", "IDN"], dest, None)
    assert not dest.exists()


def test_stale_missing_and_conflicting_edits_never_stage(tmp_path):
    source, rows, edits = _split(tmp_path)
    langs = ["EN", "IDN"]
    native = {}
    for row in rows:
        native.update(assembly.cell_matrix([row], list(row["translations"]), {source.name}))
    with pytest.raises(ValueError, match="protected target"):
        assembly.assemble_rows(source, langs, {**native, (source.name, "Sheet", "41", "确认", "EN"): "OK"}, {})
    with pytest.raises(ValueError, match="missing native"):
        assembly.assemble_rows(source, langs, {}, {})
    with pytest.raises(ValueError, match="differ"):
        assembly.assemble_rows(source, langs, native, dict(edits, expected=[[]]))
    with pytest.raises(ValueError, match="require the reviewed matrix"):
        assembly.assemble_rows(source, langs, native, {"changes": [[41, "IDN", "Konfirmasi", "Ya", "old"]]})
    edits["changes"][1]["cn"] = "不确认"
    with pytest.raises(ValueError, match="edit source mismatch"):
        assembly.assemble_rows(source, langs, native, edits)
    edits["changes"][1].update(cn="确认", before="stale")
    with pytest.raises(ValueError, match="stale edit"):
        assembly.assemble_rows(source, langs, native, edits)


def test_usage_does_not_treat_empty_resets_as_requests_or_errors(tmp_path):
    journal = tmp_path / "relay_requests.jsonl"
    send = dict(event="send", stage="audit", keys=["r1"])
    done = dict(event="result", stage="audit", usage={"total_tokens": 12})
    reset = dict(event="reset_exhausted", keys=[])

    def report(*records):
        journal.write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf8")
        return journal_usage(journal)

    usage = report(send, done)
    assert report(reset, send, reset, done, reset) == usage
    assert usage["sent_requests"] == 1 and usage["reported_tokens"] == 12 and usage["usage_complete"]
    for events in ([dict(send, keys=[]), done], [dict(reset, keys=None)], [send, reset]):
        assert not report(*events)["journal_complete"]
    assert report(send, dict(done, usage={}))["reported_tokens"] is None
    assert not report(send, dict(done, usage=dict(total_tokens=4, prompt_tokens=5)))["usage_complete"]


@pytest.mark.skipif(os.getenv("LOCALIZATION_TEST_NATIVE_EXCEL") != "1", reason="requires Microsoft Excel")
def test_stage_from_real_disjoint_runs_and_refuse_drift(tmp_path):
    from utils.large_text_multilingual_pipeline import run_pipeline

    class Offline:
        def translate_batch(self, rows, target_langs):
            text = {"EN": {"取消": "Cancel"}, "IDN": {"确认": "Ya", "取消": "Batal"}}
            return [dict(request_key=r["request_key"], translations={lang: text[lang][r["cn"]]
                        for lang in target_langs}) for r in rows]

    original, _, _ = _split(tmp_path)
    manifests = []
    for lang in ["EN", "IDN"]:
        root = tmp_path / "_work" / lang
        root.mkdir(parents=True)
        src = root / (lang + ".xlsx")
        book = load_workbook(original)
        if lang == "EN":
            book.active.delete_rows(2)
        book.save(src)
        book.close()
        run = run_pipeline(inputs=[src], target_langs=[lang], term_base=None, history_dirs=[],
                           task_dir=root, relay_config=None, proofread_mode="basic", translation_client=Offline())
        manifests.append(run.manifest)
    with pytest.raises(ValueError, match="missing or stale native Excel"):
        assembly.native_cache(manifests[0], require_receipt=True)
    dest = tmp_path / "_work" / "joined"
    report = assembly.stage_order(original, manifests, ["EN", "IDN"], dest, None)
    assert report["normal_open"] and report["checked_target_cells"] == 4 and report["excel_cells"] == 15
    assert report["protected_by_language"] == {"EN": 1}
    with src.open("ab") as changed:
        changed.write(b" ")
    with pytest.raises(ValueError, match="source snapshot"):
        assembly.native_cache(manifests[-1])
