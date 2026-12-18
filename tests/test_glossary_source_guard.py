"""Regression checks for the same glossary at intake, review and archive lookup."""
import json

import pytest
from openpyxl import Workbook

from utils.announcement_docx_terms import load_announcement_terms
from utils.large_text_multilingual_pack import _load_terms
from utils.process_language_terms import _load_term_base
from utils.quality_harness_terms import _collect_term_context, _resolve_term_base_paths


def _write_terms(path, *rows):
    book = Workbook()
    book.active.title = "Glossary"
    for row in rows:
        book.active.append(row)
    book.save(path)
    book.close()
    return path


def test_missing_language_and_cells_do_not_inherit_english_or_nan(tmp_path):
    path = _write_terms(tmp_path / "terms.xlsx",
                        ["ID", "CN", "EN", "EN2", "FR"],
                        [1, "紫雾", "Mist", "Haze", "Brume"],
                        [2, "空格", "Blank", None, None],
                        [3, None, "Unused", None, "Absent"],
                        [4, "字母代码", "Code", None, "NA"])
    assert "紫雾" not in _load_term_base(str(path), "pt")
    fr = _load_term_base(str(path), "fr")
    assert fr["紫雾"]["primary"] == "Brume"
    assert fr["紫雾"]["variants"] == []
    assert not {"空格", "nan"}.intersection(fr)
    assert fr["字母代码"]["primary"] == "NA"
    assert _load_term_base(str(path), "en")["紫雾"]["variants"] == ["Haze"]


def test_generic_target_still_works_without_a_language_header(tmp_path):
    path = _write_terms(tmp_path / "terms.xlsx", ["ID", "CN", "译文"], [1, "紫雾", "Brume"])
    assert _load_term_base(str(path), "fr")["紫雾"]["primary"] == "Brume"


def test_pending_is_auditable_but_never_overrides_a_confirmed_entry(tmp_path):
    path = _write_terms(tmp_path / "terms.xlsx",
                        ["ID", "CN", "EN", "分类", "备注"],
                        [1, "紫雾", "Mist", "技能名", "图标待确认"],
                        [2, "紫雾", "Fog", "待确认", ""],
                        [3, "月灯", "Lantern", " 待确认 ", ""])
    ledger = []
    terms = _load_terms(path, ["EN"], ledger=ledger)
    assert [t["translations"] for t in terms] == [{"EN": "Mist"}]
    assert [(r["id"], r["required"]) for r in ledger if r["enforcement"] == "pending"] == [
        ("2", False), ("3", False)]
    assert "月灯" not in _load_term_base(str(path))
    notice = load_announcement_terms(path)
    assert {e.target for group in notice.by_language.values() for e in group.values()} == {"Mist"}
    context = _collect_term_context(Workbook(), path)
    assert "月灯" not in context["strong"] and "月灯" not in context["soft"]
    assert context["strong"]["紫雾"]["primary"] == "Mist"
    assert not context["strong"]["紫雾"]["variants"]


def test_blank_tabs_do_not_hide_terms_but_real_delivery_tabs_stay_protected(tmp_path):
    path = tmp_path / "terms.xlsx"
    book = Workbook()
    book.active.append(["ID", "CN", "EN", "备注"])
    book.active.append([1, "花园", "Garden", "玩法术语"])
    book.create_sheet()
    other = book.create_sheet()
    book.save(path)
    assert "花园" in _collect_term_context(Workbook(), path)["strong"]
    other.append(["ID", "CN", "EN"])
    other.append([2, "回家", "Go home"])
    book.save(path)
    book.close()
    assert not _collect_term_context(Workbook(), path)["strong"]


def test_approval_snapshot_is_not_a_flat_lookup_or_a_receipt(tmp_path):
    path = tmp_path / "approved.json"
    path.write_text(json.dumps({"schema": "approved-name-snapshot-v1", "terms": [
        {"source": "紫雾", "translations": {"FR": "Brume"}, "category": "技能名",
         "accepted_variants": {"FR": ["Brumes"]}},
        {"source": "月灯", "translations": {"FR": "Lanterne"}, "category": "待确认"},
    ]}), encoding="utf-8-sig")
    ledger = []
    assert [t["source"] for t in _load_terms(path, ["FR"], ledger=ledger)] == ["紫雾"]
    assert ledger[1]["enforcement"] == "pending"
    fr = _load_term_base(str(path), "fr")
    assert fr["紫雾"]["primary"] == "Brume" and fr["紫雾"]["variants"] == ["Brumes"]
    assert not {"月灯", "schema", "terms"}.intersection(fr)
    assert set(_collect_term_context(Workbook(), path, "fr")["strong"]) == {"紫雾"}
    with pytest.raises(ValueError, match="missing requested language"):
        _load_term_base(str(path), "pt")
    path.write_text(json.dumps({"schema": "term-ledger-v1", "terms": []}), encoding="utf-8")
    with pytest.raises(ValueError, match="ledger"):
        _collect_term_context(Workbook(), path)
    path.write_text(json.dumps({"lookup": {"紫雾": {"en": "Mist"}}}), encoding="utf-8")
    assert not _collect_term_context(Workbook(), path, "pt")["strong"]


def test_explicit_and_registered_sources_beat_local_copies(tmp_path):
    project = tmp_path / "region"
    project.mkdir()
    shared = tmp_path / "shared"
    shared.mkdir()
    master = shared / "terms.xlsx"
    master.touch()
    source = project / "request.xlsx"
    old = project / "old-terms.xlsx"
    old.touch()
    index = tmp_path / "localization-glossaries.json"
    index.write_text(json.dumps({"region": "shared/terms.xlsx"}), encoding="utf-8")
    assert _resolve_term_base_paths(source, None, True) == [master]
    assert _resolve_term_base_paths(source, old, True) == [old]
    assert _resolve_term_base_paths(source, None, False) == []
    assert _resolve_term_base_paths(project / "output" / "result.xlsx", None, True) == [master]
    assert _resolve_term_base_paths(project / "batch42" / "input.xlsx", None, True) == [master]
    assert not _resolve_term_base_paths(project / "_work" / "input.xlsx", None, True)
    assert not _resolve_term_base_paths(tmp_path / "unrelated.xlsx", None, True)
    for value in ("shared/gone.xlsx", "../terms.xlsx", "shared/_archive/terms.xlsx", "_work/terms.xlsx"):
        index.write_text(json.dumps({"region": value}), encoding="utf-8")
        with pytest.raises(ValueError):
            _resolve_term_base_paths(source, None, True)


def test_no_automatic_history_or_ledger_lookup(tmp_path):
    for folder in ("_archive", "归档"):
        archive = tmp_path / folder / "glossaries"
        archive.mkdir(parents=True)
        old = archive / "terms.xlsx"
        old.touch()
        assert not _resolve_term_base_paths(archive / "old.xlsx", None, True)
        assert _resolve_term_base_paths(archive / "old.xlsx", old, True) == [old]
    (tmp_path / "term_ledger.json").touch()
    assert not _resolve_term_base_paths(tmp_path / "current.xlsx", None, True)
