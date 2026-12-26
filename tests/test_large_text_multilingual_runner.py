from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import utils.large_text_multilingual_runner as runner
from utils.large_text_multilingual_runner import (
    build_manifest,
    load_sanitized_relay_config,
    record_api_smoke,
    workflow_status,
)


def write_jsonl(path: Path, rows: list[dict[str, object]]) -> None:
    path.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
        encoding="utf-8",
    )


class LargeTextMultilingualRunnerTests(unittest.TestCase):
    def test_finalize_recovered_manifest_requires_verified_artifacts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            items = root / "items.jsonl"
            write_jsonl(items, [{"key": "1", "cn": "短文本"}])
            manifest = build_manifest(
                work_dir=root / "work",
                items_jsonl=items,
                source_rows_jsonl=None,
                target_langs=["EN"],
                workbook_count=1,
                relay_config=None,
                proofread_mode="full",
            )
            manifest_path = Path(manifest["manifest_path"])
            manifest["status"] = "api_translate_failed"
            manifest["phase_status"]["api_translate"] = "failed"
            manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
            final_cache = root / "final_cache.jsonl"
            write_jsonl(final_cache, [{"key": "1", "translations": {"EN": "Text"}}])
            lint = root / "final_cache_lint.json"
            lint.write_text(json.dumps({"hard_blockers": 1, "ok_to_apply": False}), encoding="utf-8")
            proof = root / "proofread_summary.json"
            proof.write_text(json.dumps({"reviewed_rows": 1, "final_cache": str(final_cache)}), encoding="utf-8")
            dry_run = root / "apply_dry_run.json"
            dry_run.write_text(json.dumps({"ok": True}), encoding="utf-8")
            readback = root / "readback_gate.json"
            readback.write_text(json.dumps({"hard_blockers": 0, "readback_verified": True}), encoding="utf-8")
            delivery = root / "delivery"
            delivery.mkdir()
            (delivery / "result.xlsx").write_bytes(b"xlsx")

            with self.assertRaisesRegex(ValueError, "final cache-lint"):
                runner.finalize_recovered_manifest(
                    manifest_path,
                    final_cache=final_cache,
                    final_cache_lint=lint,
                    proofread_summary=proof,
                    apply_dry_run=dry_run,
                    readback_gate=readback,
                    delivery_dir=delivery,
                    reason="provider response truncated",
                )

    def test_finalize_recovered_manifest_closes_verified_failed_run(self) -> None:
        from utils.large_text_multilingual_proofread import _review_signature

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            items = root / "items.jsonl"
            write_jsonl(items, [{"key": "1", "cn": "短文本"}])
            manifest = build_manifest(
                work_dir=root / "work",
                items_jsonl=items,
                source_rows_jsonl=None,
                target_langs=["EN"],
                workbook_count=1,
                relay_config=None,
                proofread_mode="full",
            )
            manifest_path = Path(manifest["manifest_path"])
            manifest["status"] = "api_translate_failed"
            manifest["phase_status"]["api_translate"] = "failed"
            initial = manifest_path.parent / "initial_cache.jsonl"
            manifest.setdefault("artifacts", {})["initial_cache"] = str(initial)
            manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
            folder = manifest_path.parent / "deep_proofread"
            folder.mkdir()
            final_cache = folder / "final_cache.jsonl"
            row = {"key": "1", "cn": "短文本", "translations": {"EN": "Text"}}
            write_jsonl(initial, [row])
            write_jsonl(final_cache, [row])
            lint = root / "final_cache_lint.json"
            lint.write_text(json.dumps({"hard_blockers": 0, "ok_to_apply": True}), encoding="utf-8")
            proof = folder / "proofread_apply_summary.json"
            proof.write_text(json.dumps({"reviewed_rows": 1, "final_cache": str(final_cache)}), encoding="utf-8")
            dry_run = root / "apply_dry_run.json"
            dry_run.write_text(json.dumps({"ok": True}), encoding="utf-8")
            readback = root / "readback_gate.json"
            readback.write_text(json.dumps({"hard_blockers": 0, "readback_verified": True}), encoding="utf-8")
            delivery = root / "delivery"
            delivery.mkdir()
            (delivery / "result.xlsx").write_bytes(b"xlsx")

            inputs = dict(
                final_cache=final_cache,
                final_cache_lint=lint,
                proofread_summary=proof,
                apply_dry_run=dry_run,
                readback_gate=readback,
                delivery_dir=delivery,
                reason="provider response truncated",
            )
            bound = dict(checked_target_cells=1, target_languages=["EN"], cache_matches_delivery=True,
                         cache_jsonl=str(final_cache), hard_blockers=0)
            gate = dict(hard_blockers=0, readback_verified=True, checked_target_cells=1,
                        target_languages=["EN"], delivery_dir=str(delivery), cache_readback=bound)
            readback.write_text(json.dumps(gate), encoding="utf-8")
            valid = dict(scope_physical_cells=1, reviewed_physical_cells=1, independent_physical_cells=1,
                         final_cache=str(final_cache), audit_policy="all", proofread_mode="full")
            for invalid in ({"reviewed_rows": 1}, dict(valid, independent_physical_cells=0),
                            dict(valid, proofread_mode="sampled"), dict(valid, protected_reverts=[{"key": "1"}]),
                            {k: v for k, v in valid.items() if k != "proofread_mode"},
                            dict(valid, final_cache=str(items)), dict(valid, audit_policy="risk_tiered")):
                proof.write_text(json.dumps(invalid), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "proofread summary"):
                    runner.finalize_recovered_manifest(manifest_path, **inputs)
                self.assertEqual(runner.load_manifest(manifest_path)["status"], "api_translate_failed")
            proof.write_text(json.dumps(valid), encoding="utf-8")
            readback.write_text(json.dumps(dict(gate, delivery_dir=str(delivery.parent))), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "proofread summary"):
                runner.finalize_recovered_manifest(manifest_path, **inputs)
            readback.write_text(json.dumps(gate), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "review evidence"):
                runner.finalize_recovered_manifest(manifest_path, **inputs)
            self.assertEqual(runner.load_manifest(manifest_path)["status"], "api_translate_failed")
            first, second = folder / "review_suggestions.jsonl", folder / "audit_decisions.jsonl"
            cell = dict(review_key=_review_signature(row, ["EN"]), lang="EN", reason="ok")
            write_jsonl(first, [dict(cell, status="KEEP", suggested="Text")])
            write_jsonl(second, [dict(cell, decision="ACCEPT", final="Text", audit_tier="independent")])
            valid.update(suggestions_jsonl=str(first), audit_jsonl=str(second), reviewed_cells=1,
                         audited_cells=1, audit_api_cells=1, audited_keep_cells=1,
                         audit_auto_accepted_low_risk_cells=0)
            proof.write_text(json.dumps(valid), encoding="utf-8")
            updated = runner.finalize_recovered_manifest(manifest_path, **inputs)
            self.assertTrue(updated["review_evidence"])
            self.assertEqual(updated["review_coverage"]["level"], "full_two_pass")
            self.assertEqual(updated["status"], "complete")
            self.assertTrue(
                all(value in {"done", "skipped"} for value in updated["phase_status"].values())
            )
            self.assertEqual(updated["recovery"]["previous_status"], "api_translate_failed")
            self.assertTrue(Path(updated["artifacts"]["recovery_retro"]).exists())

    def test_load_sanitized_relay_config_keeps_host_and_drops_secret(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            relay = Path(tmp) / "relay-api-config.json"
            relay.write_text(
                json.dumps(
                    {
                        "base_url": "https://aicode-api3.gz4399.com/api",
                        "model": "gpt-5.5",
                        "api_key": "secret-token",
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            config = load_sanitized_relay_config(relay)

            self.assertEqual(config["source"], str(relay))
            self.assertEqual(config["base_url_host"], "aicode-api3.gz4399.com")
            self.assertEqual(config["base_url_path"], "/api")
            self.assertEqual(config["model"], "gpt-5.5")
            self.assertNotIn("api_key", config)

    def test_build_manifest_defaults_to_api_translation_without_subagent_full_proofread(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            items = root / "items.jsonl"
            source_rows = root / "source_rows.jsonl"
            relay = root / "relay-api-config.json"
            write_jsonl(items, [{"key": str(i), "cn": "短文本"} for i in range(3)])
            write_jsonl(source_rows, [{"key": str(i), "row": i} for i in range(3)])
            relay.write_text(
                json.dumps({"base_url": "https://aicode-api3.gz4399.com/api", "model": "gpt-5.5", "api_key": "secret"}),
                encoding="utf-8",
            )

            manifest = build_manifest(
                work_dir=root / "work",
                items_jsonl=items,
                source_rows_jsonl=source_rows,
                target_langs=["DE", "FR", "ES", "PT", "RU"],
                workbook_count=2,
                relay_config=relay,
                proofread_mode="basic",
            )

            self.assertEqual(manifest["workflow"], "large_text_multilingual_v1")
            self.assertEqual(manifest["status"], "prepared")
            self.assertIs(manifest["preflight"]["large_pack"], True)
            self.assertEqual(manifest["api_strategy"]["mode"], "relay_openai_compatible")
            self.assertEqual(manifest["api_strategy"]["model"], "gpt-5.5")
            self.assertNotIn("api_key", json.dumps(manifest, ensure_ascii=False))
            self.assertIs(manifest["subagent_strategy"]["enabled"], False)
            self.assertEqual(manifest["subagent_strategy"]["mode"], "not_triggered")
            self.assertEqual(
                manifest["critical_path"],
                [
                    "preflight",
                    "api_smoke",
                    "api_translate",
                    "incremental_cache_lint",
                    "apply_dry_run",
                    "write_outputs",
                    "readback_gate",
                    "retro_metrics",
                ],
            )
            self.assertTrue(Path(manifest["manifest_path"]).exists())

    def test_build_manifest_enables_subagent_only_for_explicit_deep_modes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            items = root / "items.jsonl"
            write_jsonl(items, [{"key": str(i), "cn": "长" * 301 if i == 0 else "短文本"} for i in range(10)])

            manifest = build_manifest(
                work_dir=root / "work",
                items_jsonl=items,
                source_rows_jsonl=None,
                target_langs=["DE", "FR", "ES", "PT", "RU", "IT", "TR", "TH"],
                workbook_count=1,
                relay_config=None,
                proofread_mode="sampled",
            )

            strategy = manifest["subagent_strategy"]
            self.assertIs(strategy["enabled"], True)
            self.assertEqual(strategy["mode"], "sampled")
            self.assertEqual(strategy["write_permission"], "forbidden")
            self.assertEqual(strategy["output_contract"], "jsonl_review_suggestions_only")
            self.assertGreaterEqual(strategy["parallel_agents"], 2)
            self.assertIn("long_text", strategy["risk_flags"])

    def test_record_api_smoke_updates_status_without_storing_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            items = root / "items.jsonl"
            write_jsonl(items, [{"key": "1", "cn": "短文本"}])
            manifest = build_manifest(
                work_dir=root / "work",
                items_jsonl=items,
                source_rows_jsonl=None,
                target_langs=["DE"],
                workbook_count=1,
                relay_config=None,
                proofread_mode="basic",
            )

            updated = record_api_smoke(
                Path(manifest["manifest_path"]),
                ok=True,
                latency_ms=1200,
                schema_ok=True,
                model_returned="gpt-5.5",
                endpoint_suffix="/v1/chat/completions",
                error="",
            )

            self.assertEqual(updated["status"], "api_smoke_passed")
            self.assertIs(updated["api_smoke"]["ok"], True)
            self.assertEqual(workflow_status(updated)["next_phase"], "api_translate")
            self.assertNotIn("api_key", json.dumps(updated, ensure_ascii=False))


if __name__ == "__main__":
    unittest.main()
