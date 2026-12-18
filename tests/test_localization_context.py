import json

import pytest
from openpyxl import Workbook

from utils.large_text_multilingual_pack import prepare_pack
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
