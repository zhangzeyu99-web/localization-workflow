"""Exercise packing, prompt projection and advisory-only comparisons without a relay."""
import json
from types import SimpleNamespace

import pytest
from openpyxl import Workbook

from process_language import run_machine_review
from utils.ai_checker import (
    BatchInfo, collect_recheck_rows, format_batch_prompt, format_recheck_prompt,
    merge_review_batches, write_review_files,
)
from utils.editorial_focus import focus_reasons
from utils.large_text_multilingual_pack import prepare_pack
from utils.large_text_multilingual_proofread import _language_review_row, _review_item_key
from utils.localization_tradeoffs import role_payload, transport_row, validate_new_expansion
from utils.project_ui_policy import load_ui_policy
from utils.translation_harness import _update_translation_cache, apply_translation_response, prepare_translation_harness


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
    state.issues.append(SimpleNamespace(check_type="term_missing"))
    batches = [BatchInfo(1, 1, [state.row_id])]
    recheck = collect_recheck_rows(states, batches)
    assert recheck[0]["context"] == state.ui_context
    for build in (format_batch_prompt, format_recheck_prompt):
        prompt = build(recheck, 1, 1)
        assert "ui_wide" in prompt and "fixed" in prompt
    write_review_files(batch, batches, states, batch_type="main", lang="en",
                       input_path=str(path), ai_scope="all")
    (batch / "batch_1_response.txt").write_text("1 | FIX | Menu", encoding="utf8")
    state.ui_context = {}
    with pytest.raises(ValueError, match="UI context"):
        merge_review_batches(batch, states)
    assert state.fixed_translation == "Open options"


def test_cache_preserves_different_uses_and_does_not_prefill_a_conflicting_edit(tmp_path):
    book = Workbook()
    path = tmp_path / "demo.xlsx"
    book.active.append(["ID", "CN", "EN", "用途", "界面"])
    for number, usage, screen in [(1, "按钮", "Icon"), (2, "按钮", "Popup"),
                                  (3, "短提示", "Popup"), (4, "按钮", "Other")]:
        book.active.append([number, "领取奖励", None, usage, screen])
    book.save(path)
    profile = tmp_path / "localization_ui.json"
    def set_layout(mode):
        profile.write_text(json.dumps({"project": tmp_path.name, "default": "flexible",
                                      "screens": {"Icon": {"EN": mode}}}), encoding="utf8")

    def prepare():
        pack = prepare_translation_harness(path)
        return [json.loads(line) for line in pack.workpack_path.read_text(encoding="utf8").splitlines()]

    set_layout("fixed")
    expected = ["Claim", "Get reward", "Claim the reward", "Collect"]
    _update_translation_cache(tmp_path, "en", prepare(), dict(enumerate(expected, 1)))
    assert [row["cached_translation"] for row in prepare()] == expected
    prepared = prepare_translation_harness(path)
    set_layout("flexible")
    with pytest.raises(ValueError, match="UI context drift"):
        apply_translation_response(path, prepared.manifest_path, prepared.response_template_path)
    assert [row["cached_translation"] for row in prepare()] == ["", *expected[1:]]
    book.active["C3"] = "Claim"
    book.save(path)
    book.close()
    assert not prepare()[1]["cache_hit"]


@pytest.mark.parametrize("screens", [["Home", "Popup"], ['="Home"']])
def test_ambiguous_or_calculated_screen_only_uses_default(tmp_path, screens):
    path = tmp_path / "demo.xlsx"
    book = Workbook()
    book.active.append(["ID", "CN", "EN", "用途", *(["界面"] * len(screens))])
    book.active.append([1, "领取", "Claim", "按钮", *screens])
    book.save(path)
    book.close()
    (tmp_path / "localization_ui.json").write_text(json.dumps({
        "project": tmp_path.name, "default": "flexible", "screens": {"Home": {"EN": "fixed"}}
    }), encoding="utf8")
    pack = prepare_translation_harness(path)
    item = json.loads(pack.workpack_path.read_text(encoding="utf8"))
    assert item["layout"] == {"en": "flexible"} and "screen" not in item["ui_context"]
    assert run_machine_review(str(path), auto_fix=False)[2][1].ui_context == item["ui_context"]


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


@pytest.mark.parametrize("lang,label", [
    ("PT", "Recompensas"), ("DE", "Ausrüstung"), ("RU", "Поздравляем!"),
    ("FR", "Collection complète"), ("PT", "Tempo restante"), ("PT", "Tempo restante: {0}"),
])
def test_short_labels_do_not_get_rewrite_requests_from_width_alone(lang, label):
    row = dict(cn="奖励", text_type="标签", translations={lang: label})
    if label.startswith("Tempo"):
        row["cn"] = "剩余时间" + (": {0}" if "{0}" in label else "")
    assert "fit_checks" not in transport_row(row, "review")
    assert "fit_checks" not in transport_row(dict(row, current=label, lang=lang, suggested=label), "audit")
    if label == "Recompensas":
        assert "ui_wide:PT" in focus_reasons(row)
        for phase in ("review", "audit"):
            response = dict(lang=lang, reason="meaning: ui_wide", final="Rec.", suggested="Rec.")
            with pytest.raises(ValueError, match="concrete"):
                validate_new_expansion(dict(row, current=label), response, phase)
            validate_new_expansion(dict(row, current=label), dict(response, reason="term: official short name"), phase)


def test_compact_compare_still_checks_direct_taps_and_wordy_labels():
    row = dict(cn="拯救美梦倒计时", text_type="标签", translations={"PT": "Bons sonhos: tempo restante:"})
    assert "compare_direct" in transport_row(row, "review")["fit_checks"]["PT"]["draft"]
    assert "editorial_check" in transport_row(dict(row, translations={"EN": "Tap to play"}), "review")


def test_default_layout_never_changes_prose_and_other_screens_do_not_share_untyped_ui(tmp_path):
    path = tmp_path / "game.xlsx"
    book = Workbook()
    book.active.append(["ID", "CN", "EN", "FR", "用途", "界面"])
    for i, purpose in enumerate(["剧情对白", "章节标题", "公告", "玩法说明", "", ""], 1):
        book.active.append([i, "奖励", "Rewards", "Récompenses", purpose, "B" if i == 6 else "A"])
    book.save(path)
    book.close()

    def pack(name):
        info = prepare_pack(inputs=[path], history_dirs=[], work_dir=tmp_path / name, term_base=None,
                            task_mode="review", target_langs=["EN", "FR"])
        return [json.loads(raw) for raw in info.items_jsonl.read_text(encoding="utf8").splitlines()]

    before = pack("original")
    (tmp_path / "localization_ui.json").write_text(json.dumps({
        "project": tmp_path.name, "default": "fixed", "screens": {"A": {"FR": "unknown"}}
    }), encoding="utf8")
    updated = pack("updated")
    for old, new in zip(before[:4], updated[:4]):
        assert new["context"] == old["context"]
        assert "layout" not in transport_row(new, "review")
    assert _review_item_key(before[4], "FR") == _review_item_key(updated[4], "FR")
    assert _review_item_key(updated[4], "EN") != _review_item_key(updated[5], "EN")
    assert "ui_layouts" not in run_machine_review(str(path), auto_fix=False)[2][1].ui_context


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
    from utils.semantic_constraints import validate_segment_selection
    from utils.structured_text_template import aligned_review_slots, render_reviewed_target

    source = "<b>每个账号</b><color=#fff>限领一次</color>！"
    target = "<b>Each account can </b><color=#fff>claim once</color>!"
    draft = dict(cn=source, translations={"EN": target})
    template, slots = aligned_review_slots(source, target)
    first = {"0": "You can", "1": "claim once per account"}
    mixed = {"0": "You can", "1": "claim once"}
    validate_segment_selection(template, slots, "EN", first, first)
    validate_segment_selection(template, slots, "EN", {"0": "Each account may", "1": "claim once only"},
                         {"0": "Each account may", "1": "claim once"})
    with pytest.raises(ValueError, match="lost scope"):
        validate_segment_selection(template, slots, "EN", first, mixed)
    other, chunks = aligned_review_slots("<b>每日</b><i>限领奖励一次</i>",
                                         "Once a day, <b>claim your </b><i>daily reward</i>")
    validate_segment_selection(other, chunks, "EN", {"0": "claim your daily", "1": "reward"},
                         {"0": "claim your", "1": "reward"})
    sig = _review_signature(draft, ["EN"])
    receipts = {(f"{sig}:segment:{i}", "EN"): ("FIX", first[str(i)], {
        "review_key": f"{sig}:segment:{i}", "lang": "EN",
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
