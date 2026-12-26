from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from openpyxl import Workbook, load_workbook

from utils.large_text_multilingual_pipeline import run_pipeline
from utils.structured_text_template import technical_tokens


LANGS = ["EN", "IDN", "DE", "FR", "ES", "PT", "RU", "IT", "TR", "TH"]


def create_source(path: Path, start_id: int, rows: int) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "UI" if "UI" in path.stem else "Language"
    sheet.append(["ID", "CN", *LANGS])
    for offset in range(rows):
        sheet.append([start_id + offset, f"Text {offset % 7}", *([None] * len(LANGS))])
    workbook.save(path)
    workbook.close()


class Translator:
    def translate_batch(self, rows, target_langs):  # type: ignore[no-untyped-def]
        return [
            {
                "request_key": row["request_key"],
                "translations": {
                    lang: f"{lang} {row['cn']}" for lang in target_langs
                },
            }
            for row in rows
        ]


class Reviewer:
    def review_batch(self, rows, target_langs):  # type: ignore[no-untyped-def]
        return [
            {
                "review_key": row["review_key"],
                "lang": lang,
                "status": "KEEP",
                "suggested": row["translations"][lang],
                "reason": "ok",
            }
            for row in rows
            for lang in target_langs
        ]


class Auditor:
    def audit_batch(self, suggestions):  # type: ignore[no-untyped-def]
        self.audited = suggestions
        return [dict(review_key=row['review_key'], lang=row['lang'], decision='ACCEPT',
                     final=row['suggested'], reason='independently verified unchanged text') for row in suggestions]


class LargeTextMultilingualPipelineTests(unittest.TestCase):
    def test_structured_row_passes_full_pipeline_without_model_owned_tags(self) -> None:
        class StructuredTranslator:
            checkpoint_identity = "structured-translator"

            def translate_batch(self, rows, target_langs):  # type: ignore[no-untyped-def]
                for row in rows:
                    self.assert_plain(str(row["cn"]))
                return [
                    {
                        "request_key": row["request_key"],
                        "translations": {
                            lang: f"{lang} " + ("Daily Pack" if row["cn"] == "今日打包" else "Chapter I")
                            for lang in target_langs
                        },
                    }
                    for row in rows
                ]

            @staticmethod
            def assert_plain(value: str) -> None:
                if any(token in value for token in ("<", "{", "[")):
                    raise AssertionError(f"translator received structure: {value}")

        class StructuredReviewer:
            checkpoint_identity = "structured-reviewer"

            def review_batch(self, rows, target_langs):  # type: ignore[no-untyped-def]
                for row in rows:
                    StructuredTranslator.assert_plain(str(row["cn"]))
                return [
                    {
                        "review_key": row["review_key"],
                        "lang": lang,
                        "status": "KEEP",
                        "suggested": row["translations"][lang],
                        "reason": "ok",
                    }
                    for row in rows
                    for lang in target_langs
                ]

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source_path = root / "structured.xlsx"
            source_text = json.dumps(
                ["<color=#<@1>><@2>今日打包</color>", "章节一"],
                ensure_ascii=False,
            )
            workbook = Workbook()
            sheet = workbook.active
            sheet.title = "Language"
            sheet.append(["ID", "CN", *LANGS])
            sheet.append([1, source_text, *([None] * len(LANGS))])
            workbook.save(source_path)
            workbook.close()

            result = run_pipeline(
                inputs=[source_path],
                term_base=None,
                history_dirs=[],
                target_langs=LANGS,
                task_dir=root,
                relay_config=None,
                proofread_mode="full",
                translation_client=StructuredTranslator(),
                reviewer=StructuredReviewer(),
                auditor=Auditor(),
            )

            delivered = load_workbook(result.delivery_dir / source_path.name, read_only=True)
            try:
                translated = str(delivered["Language"]["C2"].value)
            finally:
                delivered.close()
            self.assertEqual(technical_tokens(translated), technical_tokens(source_text))
            self.assertEqual(json.loads(translated)[1], "EN Chapter I")
            self.assertEqual(result.hard_blockers, 0)
            report = json.loads(result.retro_metrics.read_text(encoding="utf-8"))["measurement"]
            self.assertEqual(report["review_coverage"]["independent_cells"], len(LANGS))
            self.assertEqual(report["review"]["audited_cells"], 2 * len(LANGS))

    def test_default_two_pass_blocks_missing_keep_receipt_even_with_complete_counts(self):
        from unittest.mock import patch
        from utils.large_text_multilingual_runner import main, verify_excel_delivery, standard_review_status

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "small.xlsx"
            create_source(source, 1, 2)
            result = run_pipeline(inputs=[source], term_base=None, history_dirs=[], target_langs=["EN"],
                                  task_dir=root, relay_config=None, translation_client=Translator(),
                                  reviewer=Reviewer(), auditor=Auditor())
            path = result.manifest
            manifest = json.loads(path.read_text(encoding="utf8"))
            self.assertEqual(manifest["review_coverage"]["independent_cells"], 2)
            self.assertFalse(standard_review_status(path)["verified"])
            with patch("utils.xlsx_layout_probe.verify_excel_values",
                       lambda files: [{"normal_open": True, "path": str(f.resolve())} for f in files]):
                verify_excel_delivery(path)
            self.assertEqual(main(["verify-standard", "--manifest", str(path)]), 0)
            audit = path.parent / "deep_proofread" / "audit_decisions.jsonl"
            audit.write_text(audit.read_text(encoding="utf8").splitlines()[0] + "\n", encoding="utf8")
            self.assertEqual(main(["verify-standard", "--manifest", str(path)]), 1)
            with self.assertRaisesRegex(ValueError, "evidence"):
                verify_excel_delivery(path)

    def test_full_review_requires_the_actual_draft_keys_and_audited_text(self):
        from utils.large_text_multilingual_runner import full_review_evidence

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "small.xlsx"
            create_source(source, 1, 8)  # Last physical row repeats the first translation.
            result = run_pipeline(inputs=[source], term_base=None, history_dirs=[], target_langs=["EN"],
                                  task_dir=root, relay_config=None, translation_client=Translator(),
                                  reviewer=Reviewer(), auditor=Auditor())
            manifest = json.loads(result.manifest.read_text(encoding="utf8"))
            cache = Path(manifest["artifacts"]["final_cache"])
            summary = Path(manifest["artifacts"]["proofread_summary"])
            versions = manifest.pop("review_evidence")
            self.assertEqual(full_review_evidence(manifest, cache, 8), versions)
            first = cache.parent / "review_suggestions.jsonl"
            second = cache.parent / "audit_decisions.jsonl"
            originals = {p: p.read_text(encoding="utf8") for p in (first, second, cache)}
            original_proof = json.loads(summary.read_text(encoding="utf8"))
            for case in ("foreign_pair", "changed_keep", "wrong_output", "wrong_revert", "missing_reason"):
                with self.subTest(case=case):
                    proof = dict(original_proof)
                    rows = {p: [json.loads(line) for line in text.splitlines()] for p, text in originals.items()}
                    key = rows[first][0]["review_key"]
                    audit = next(r for r in rows[second] if r["review_key"] == key)
                    if case == "foreign_pair":
                        rows[first][0]["review_key"] = audit["review_key"] = "unrelated"
                    elif case == "changed_keep":
                        rows[first][0]["suggested"] = audit["final"] = "Not the draft"
                        rows[cache][0]["translations"]["EN"] = "Not the draft"
                    elif case == "missing_reason":
                        audit.pop("reason")
                    elif case == "wrong_revert":
                        rows[first][0]["status"] = "FIX"
                        audit.update(decision="REVERT", final="Not the draft")
                        proof["audited_keep_cells"] -= 1
                    else:
                        rows[cache][-1]["translations"]["EN"] = "Not the audited text"
                    for path, records in rows.items():
                        path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf8")
                    summary.write_text(json.dumps(proof), encoding="utf8")
                    with self.assertRaisesRegex(ValueError, "review evidence|independent audit receipt"):
                        full_review_evidence(manifest, cache, 8)

    def test_standard_evidence_checks_narrative_receipts_not_just_matching_text(self):
        from narrative_fixtures import narrative_receipts
        from utils.large_text_multilingual_proofread import _review_signature
        from utils.large_text_multilingual_runner import _verify_review_targets

        with tempfile.TemporaryDirectory() as tmp:
            draft = Path(tmp) / "draft.jsonl"
            row = {"key": "line", "cn": "等一下！", "context": {"type": "dialogue"},
                   "translations": {"EN": "Wait!"}}
            draft.write_text(json.dumps(row) + "\n", encoding="utf8")
            key = _review_signature(row, ["EN"])
            fix = dict(row, review_key=key, lang="EN", current="Wait!")
            audit = dict(decision="ACCEPT", final="Wait!", **narrative_receipts(fix))
            receipts = {(key, "EN"): ("KEEP", "Wait!", audit)}
            _verify_review_targets(draft, draft, ["EN"], 1, receipts)
            for field in ("semantic_check", "independent_target_reading", "narrative_check"):
                with self.subTest(field=field):
                    saved = audit.pop(field)
                    with self.assertRaises(ValueError):
                        _verify_review_targets(draft, draft, ["EN"], 1, receipts)
                    audit[field] = saved

    def test_explicit_basic_on_existing_draft_cannot_start_paid_review(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "small.xlsx"
            create_source(source, 1, 1)
            with self.assertRaisesRegex(ValueError, "ordinary CLI for basic QA"):
                run_pipeline(inputs=[source], term_base=None, history_dirs=[], target_langs=["EN"],
                             task_dir=root, relay_config=None, task_mode="review", proofread_mode="basic")

    def test_basic_has_local_focus_only_and_no_deep_review_claim(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "simple.xlsx"
            create_source(source, 1, 4)
            result = run_pipeline(inputs=[source], term_base=None, history_dirs=[],
                                  target_langs=LANGS, task_dir=root, relay_config=None,
                                  proofread_mode="basic", translation_client=Translator())
            manifest = json.loads(result.manifest.read_text(encoding="utf-8"))
            from utils.large_text_multilingual_runner import standard_review_status
            self.assertFalse(standard_review_status(result.manifest)["verified"])
            self.assertEqual(manifest["review_coverage"], dict(requested="basic", level="basic",
                             target_cells=40, reviewed_cells=0, independent_cells=0))
            plan = json.loads(Path(manifest["artifacts"]["editorial_focus"]).read_text(encoding="utf-8"))
            self.assertEqual(plan["spot_checks"], 1)
            qa = load_workbook(result.delivery_dir / "QA摘要.xlsx", read_only=True)
            try:
                metrics = dict(qa.active.values)
                self.assertEqual(metrics["Review level"], "basic")
                self.assertEqual(metrics["Independent audit (physical cells)"], 0)
                self.assertEqual(metrics["Machine checked cells"], 40)
            finally:
                qa.close()

    def test_pipeline_rejects_input_named_like_qa_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "QA摘要.xlsx"
            create_source(source, 1, 1)

            with self.assertRaisesRegex(ValueError, "reserved delivery file name"):
                run_pipeline(
                    inputs=[source],
                    term_base=None,
                    history_dirs=[],
                    target_langs=LANGS,
                    task_dir=root,
                    relay_config=None,
                    proofread_mode="basic",
                    translation_client=Translator(),
                )

    def test_full_pipeline_delivers_clean_workbooks_with_all_gates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = root / "7.13.xlsx"
            second = root / "7.13UI.xlsx"
            create_source(first, 1000, 20)
            create_source(second, 2000, 5)

            result = run_pipeline(
                inputs=[first, second],
                term_base=None,
                history_dirs=[],
                target_langs=LANGS,
                task_dir=root,
                relay_config=None,
                proofread_mode="full",
                translation_client=Translator(),
                reviewer=Reviewer(),
                auditor=Auditor(),
            )

            self.assertEqual(result.source_rows, 25)
            self.assertEqual(result.unique_items, 7)
            self.assertEqual(result.hard_blockers, 0)
            self.assertLess(result.elapsed_seconds, 30)
            self.assertEqual(
                sorted(path.name for path in result.delivery_dir.iterdir()),
                ["7.13.xlsx", "7.13UI.xlsx", "QA摘要.xlsx"],
            )
            delivered = load_workbook(result.delivery_dir / "7.13.xlsx", read_only=True)
            try:
                self.assertEqual(delivered["Language"]["C2"].value, "EN Text 0")
                self.assertEqual(delivered["Language"]["L2"].value, "TH Text 0")
            finally:
                delivered.close()
            manifest = json.loads(result.manifest.read_text(encoding="utf-8"))
            self.assertEqual(manifest["status"], "complete")
            self.assertEqual(manifest["review_coverage"]["level"], "full_two_pass")
            self.assertEqual(manifest["review_coverage"]["independent_cells"], 25 * len(LANGS))
            self.assertTrue(all(value in {"done", "skipped"} for value in manifest["phase_status"].values()))
            self.assertTrue(result.retro_metrics.exists())
            from utils.large_text_multilingual_pipeline import resume_pipeline
            from utils.large_text_multilingual_runner import _file_version
            config = result.manifest.parent / 'run_config.json'
            original = _file_version(config)
            self.assertEqual(resume_pipeline(result.manifest).delivery_dir, result.delivery_dir)
            self.assertEqual(_file_version(config), original)


if __name__ == "__main__":
    unittest.main()
