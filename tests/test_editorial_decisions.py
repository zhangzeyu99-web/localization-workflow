"""Exercise packing, prompt projection and advisory-only comparisons without a relay."""
import json

import pytest
from openpyxl import Workbook

from process_language import run_machine_review
from utils.ai_checker import format_batch_prompt, format_recheck_prompt
from utils.editorial_focus import focus_reasons
from utils.large_text_multilingual_pack import prepare_pack
from utils.large_text_multilingual_proofread import _language_review_row, _review_item_key
from utils.localization_tradeoffs import role_payload, transport_row
from utils.project_ui_policy import load_ui_policy
from utils.translation_harness import prepare_translation_harness


def test_local_profile_isolated_per_screen_and_language_across_workflows(tmp_path):
    project = tmp_path / "Mock"
    batch = project / "_work" / "incoming" / "unit"
    batch.mkdir(parents=True)
    path = batch / "game.xlsx"
    book = Workbook()
    book.active.append(["ID", "CN", "EN", "FR", "用途", "界面"])
    book.active.append([1, "菜单", "Open options", "Options", "按钮", "Home"])
    book.active.append([2, "菜单", "Open options", "Options", "按钮", "Other"])
    book.save(path)
    book.close()

    def pack(name):
        info = prepare_pack(inputs=[path], history_dirs=[], work_dir=batch / name, term_base=None,
                            task_mode="review", target_langs=["EN", "FR"])
        return [json.loads(raw) for raw in info.items_jsonl.read_text(encoding="utf8").splitlines()]

    original, _ = pack("before")
    (project / "localization_ui.json").write_text(json.dumps({
        "project": "Mock", "screens": {"Home": {"*": "flexible", "EN": "fixed"}}
    }), encoding="utf8")
    home, other = pack("after")
    assert _review_item_key(original, "EN") != _review_item_key(home, "EN")
    assert "ui_layouts" not in other["context"]
    built, guide = role_payload(dict(rows=[home], target_languages=["EN", "FR"]), "translate")
    assert built["rows"][0]["layout"] == {"EN": "fixed", "FR": "flexible"}
    assert "fixed" in guide and "fit_checks" not in built["rows"][0]
    projected = _language_review_row(home, "EN")
    row = transport_row(projected, "review")
    assert row["layout"] == {"EN": "fixed"}
    assert row["fit_checks"] == {"EN": {"draft": ["ui_wide"]}}
    assert "ui_wide:EN" in focus_reasons(home)
    assert "flexible" not in str(row)
    assert "fit_checks" not in transport_row(other, "review")
    assert "fit_checks" not in home
    assert transport_row(home, "review")["fit_checks"] == row["fit_checks"]
    fix = dict(projected, lang="EN", current="Menu", suggested="Open options")
    audit, guide = role_payload({"suggestions": [fix]}, "audit")
    assert audit["suggestions"][0]["fit_checks"]["EN"] == {"candidate": ["ui_wide"]}
    assert "not measured overflow" in guide
    blind = {"rows": [{"text": "Menu"}]}
    assert role_payload(blind, "blind") == (blind, "")
    ordinary = prepare_translation_harness(path, lang="en", output_dir=batch / "ordinary")
    first = json.loads(ordinary.workpack_path.read_text(encoding="utf8").splitlines()[0])
    assert first["layout"] == {"en": "fixed"}
    _, _, states, _ = run_machine_review(str(path), auto_fix=False)
    state = next(iter(states.values()))
    for build in (format_batch_prompt, format_recheck_prompt):
        prompt = build([dict(original="菜单", translation="Open options", id=1, context=state.ui_context,
                             text_type=state.text_type)], 1, 1)
        assert "ui_wide" in prompt and "fixed" in prompt


@pytest.mark.parametrize("bad", ['{"project":"other"}', '{"project":"Mock","default":"wrap"}',
                                 '{"project":"Mock","screens":{"A":{"EN":"write"}}}',
                                 '{"project":"Mock","default":"fixed","default":"flexible"}'])
def test_misbound_or_ambiguous_policy_fails_locally(tmp_path, bad):
    project = tmp_path / "Mock"
    project.mkdir()
    (project / "localization_ui.json").write_text(bad, encoding="utf8")
    with pytest.raises(ValueError):
        load_ui_policy(project / "in.xlsx")
    assert not load_ui_policy(tmp_path / "other" / "in.xlsx")


def test_reading_is_a_question_not_an_inferred_rule():
    row = dict(cn="集中领取任务", text_type="玩法说明", translations={"EN": "Claim stored quests"})
    for stage in ["translate", "review", "audit"]:
        built = transport_row(row, stage, ["EN"])
        assert len(built["player_checks"]) == 2
        assert all(question.endswith("?") for question in built["player_checks"])
        assert "gameplay_facts" not in built
    for extra in (dict(source_mode="en", reference_en="Accept"),
                  dict(text_type="剧情对白"), dict(review_key="id:segment:1")):
        wire = transport_row(dict(row, **extra), "review")
        assert not {"player_checks", "fit_checks"} & wire.keys()


def test_compare_repetition_without_changing_target_or_limiting_prose():
    draft = "The same prize can be won twice, but only once per prize tier."
    row = dict(cn="每轮可领取一次", text_type="玩法说明", translations={"EN": draft})
    wire = transport_row(row, "review")
    assert wire["fit_checks"]["EN"]["draft"] == ["compare_repetition"]
    assert wire["translations"]["EN"] == draft
    assert "ui_length" not in wire
    for role in ("剧情对白", "公告", "角色简介"):
        assert "fit_checks" not in transport_row(dict(row, text_type=role), "review")


def test_mixed_slot_scope_checked_after_render_and_on_receipt_replay(tmp_path):
    from utils.large_text_multilingual_proofread import _review_signature, _write_jsonl
    from utils.large_text_multilingual_runner import _verify_review_targets
    from utils.semantic_constraints import validate_mixed_scope
    from utils.structured_text_template import aligned_review_slots, render_reviewed_target

    source = "<b>每个账号</b><color=#fff>限领一次</color>！"
    target = "<b>Each account can </b><color=#fff>claim once</color>!"
    draft = dict(cn=source, translations={"EN": target})
    template, slots = aligned_review_slots(source, target)
    first = {"0": "You can", "1": "claim once per account"}
    mixed = {"0": "You can", "1": "claim once"}
    validate_mixed_scope(slots, "EN", first, first)
    validate_mixed_scope(slots, "EN", {"0": "Each account may", "1": "claim once only"},
                         {"0": "Each account may", "1": "claim once"})
    with pytest.raises(ValueError, match="lost scope"):
        validate_mixed_scope(slots, "EN", first, mixed)
    sig = _review_signature(draft, ["EN"])
    receipts = {(f"{sig}:segment:{i}", "EN"): ("FIX", first[str(i)], {
        "decision": "ACCEPT" if i == 0 else "REVERT", "final": mixed[str(i)]}) for i in range(2)}
    original, result = tmp_path / "draft", tmp_path / "final"
    _write_jsonl(original, [draft])
    _write_jsonl(result, [dict(draft, translations={"EN": render_reviewed_target(template, slots, mixed)})])
    with pytest.raises(ValueError, match="lost scope"):
        _verify_review_targets(original, result, ["EN"], 1, receipts)
    fix = dict(review_key=f"{sig}:segment:1", lang="EN", cn="限领一次", current="claim once",
               context={"whole_cell_source": ["每个账号限领一次"], "segment_context": {"text_type": "按钮"}})
    wire = transport_row(fix, "audit")
    assert wire["player_checks"][0].startswith("reset:")
    assert "ui_length" not in wire and "fit_checks" not in wire
