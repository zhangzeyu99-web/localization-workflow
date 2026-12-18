from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from utils.large_text_multilingual_executor import (
    OpenAICompatibleClient,
    _partition_requests,
    translate_manifest,
)
from utils.large_text_multilingual_runner import build_manifest
from utils.structured_text_template import technical_tokens
from utils.relay_runtime import RelayRuntime, ResponseTooLarge


def write_jsonl(path: Path, rows: list[dict[str, object]]) -> None:
    path.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
        encoding="utf-8",
    )


class FakeClient:
    checkpoint_identity = "fake-translator"

    def __init__(self) -> None:
        self.calls: list[list[dict[str, object]]] = []

    def translate_batch(
        self,
        rows: list[dict[str, object]],
        target_langs: list[str],
    ) -> list[dict[str, object]]:
        self.calls.append(rows)
        return [
            {
                "request_key": row["request_key"],
                "translations": {
                    lang: f"{lang}:{row['cn']}" for lang in target_langs
                },
            }
            for row in rows
        ]


class FailingClient:
    checkpoint_identity = "fake-translator"

    def translate_batch(self, rows, target_langs):  # type: ignore[no-untyped-def]
        raise AssertionError("completed checkpoints must be reused")


class SplitClient(FakeClient):
    def translate_batch(self, rows, target_langs):  # type: ignore[no-untyped-def]
        self.calls.append(rows)
        if len(rows) > 1:
            raise ResponseTooLarge("provider output truncated")
        return [
            {
                "request_key": rows[0]["request_key"],
                "translations": {
                    lang: f"{lang}:{rows[0]['cn']}" for lang in target_langs
                },
            }
        ]


class IdentifiedClient(FakeClient):
    def __init__(self, identity: str) -> None:
        super().__init__()
        self.checkpoint_identity = identity


class LargeTextMultilingualExecutorTests(unittest.TestCase):
    def test_short_copy_policy_reaches_translate_review_and_audit_transport(self) -> None:
        client = OpenAICompatibleClient.__new__(OpenAICompatibleClient)
        inputs = [
            {"request_key": "badge", "cn": "额外奖励", "context": {"text_type": "badge"}},
            {"request_key": "mail", "cn": "赛季结束后发放奖励。", "context": {"text_type": "standalone mail"}},
        ]
        targets = [
            {"request_key": "badge", "translations": {"ES": "Bono"}},
            {"request_key": "mail", "translations": {"ES": "Recibirás las recompensas al final de la temporada."}},
        ]
        with patch.object(client, "_chat_json", return_value={"rows": targets}) as chat:
            self.assertEqual(client.translate_batch(inputs, ["ES"]), targets)
            system, payload = chat.call_args.args
            self.assertIn("buttons, badges, tabs", system)
            self.assertIn("do not apply UI budgets to dialogue or mail", system)
            self.assertIn("do not infer one from source length", system)
            self.assertIn("as per period, not as a one-off duration", system)
            self.assertIn("a bare total does not mean a permanent cap", system)
            self.assertEqual(payload, {"target_languages": ["ES"], "rows": inputs})

        rows = [{"review_key": "ui-1", "cn": "当前暂无奖励可领取",
                 "translations": {"EN": "No rewards"}, "context": "Concise reward-panel label"}]
        review = {"review_key": "ui-1", "lang": "EN", "status": "KEEP",
                  "suggested": "No rewards", "reason": "Clear contextual omission"}
        with patch.object(client, "_chat_json", return_value={"rows": [review]}) as chat:
            self.assertEqual(client.review_batch(rows, ["EN"]), [review])
            system, payload = chat.call_args.args
            self.assertIn("buttons, badges, tabs", system)
            self.assertIn("existing suggested short translation", system)
            self.assertIn("without a separate suggestion or length metadata", system)
            self.assertIn("reasonable contextual omissions", system)
            self.assertIn("a confirmed purchase panel can make the purchase implied", system)
            self.assertIn("attempting versus winning", system)
            self.assertIn("against the supplied short version", system)
            self.assertEqual(payload["rows"], rows)

        suggestion = {"review_key": "ui-1", "lang": "EN", "cn": "当前暂无奖励可领取",
                      "current": "No rewards", "suggested": "No rewards available for you at the moment",
                      "review_status": "FIX", "reason": "Restore more source wording"}
        decision = {"review_key": "ui-1", "lang": "EN", "decision": "REVERT",
                    "final": "No rewards", "reason": "No player-facing defect in current short copy"}
        with patch.object(client, "_chat_json", return_value={"rows": [decision]}) as chat:
            actual = client.audit_batch([suggestion])
            system, payload = chat.call_args.args
            self.assertIn("accurate, natural short copy unchanged", system)
            self.assertIn("existing suggested short translation", system)
            self.assertIn("otherwise use the current translation", system)
            self.assertIn("rule or standalone notice", system)
            self.assertIn("effect direction", system)
            self.assertIn("REVERT expansions", system)
            self.assertEqual(payload["suggestions"][0]["current"], "No rewards")
            self.assertEqual(actual[0]["final"], "No rewards")

    def test_shared_scene_payload_preserves_evidence_and_avoids_fragmentation(self) -> None:
        from utils.large_text_multilingual_executor import _compact_shared_context

        turns = [{'id': str(i), 'cn': 'Scene evidence ' * 8, 'translations': {'EN': 'Target evidence ' * 8}}
                 for i in range(12)]
        rows = [{'request_key': str(i), 'cn': f'Line {i}',
                 'context': {'scene': 'one', 'speaker': f'person-{i}', 'scene_cn': turns},
                 'dialogue_evidence': {'turns': turns, 'speaker': f'person-{i}'}}
                for i in range(6)]
        payload = {'target_languages': ['EN'], 'rows': rows}
        before = json.dumps(payload, ensure_ascii=False)
        compact = _compact_shared_context(payload)
        shared = compact['shared_contexts']

        def expand(value):
            if isinstance(value, dict):
                if set(value) == {'$context_ref'}:
                    return expand(shared[value['$context_ref']])
                return {key: expand(item) for key, item in value.items() if key != 'shared_contexts'}
            if isinstance(value, list):
                return [expand(item) for item in value]
            return value

        self.assertEqual(expand(compact), payload)
        self.assertEqual(json.dumps(payload, ensure_ascii=False), before)
        self.assertLess(len(json.dumps(compact, ensure_ascii=False)), len(before) // 2)
        budget = len(json.dumps(rows[0], ensure_ascii=False)) * 2
        batches = _partition_requests(rows, max_rows=60, max_chars=budget)
        self.assertEqual(len(batches), 1)
        self.assertGreater(len(_partition_requests(rows, max_rows=60, max_chars=budget, compact_contexts=False)), 1)

    def test_context_reference_collisions_and_small_payloads_remain_unchanged(self) -> None:
        from utils.large_text_multilingual_executor import _compact_shared_context

        for payload in [
            {'rows': [{'context': 'ui', 'cn': 'Hello'}]},
            {'shared_contexts': {'private': 'existing'}, 'rows': [{'context': 'long ' * 100}] * 2},
            {'rows': [{'context': {'$context_ref': 'source-owned', 'text': 'long ' * 100}}] * 2},
        ]:
            self.assertEqual(_compact_shared_context(payload), payload)

    def test_http_transport_resolves_complete_shared_context_without_changing_response_schema(self) -> None:
        import io

        evidence = [{'id': str(i), 'cn': '完整源文语境 ' * 20} for i in range(8)]
        rows = [{'request_key': str(i), 'cn': f'Line {i}',
                 'context': json.dumps({'speaker': f'person-{i}', 'scene_cn': evidence}, ensure_ascii=False)}
                for i in range(4)]
        client = OpenAICompatibleClient.__new__(OpenAICompatibleClient)
        client.model, client.base_url, client.api_key, client.timeout = 'test', 'https://example.invalid', '', 1
        client.runtime = RelayRuntime()
        client.checkpoint_identity = 'shared-context-test'

        def response(request, **kwargs):
            body = json.loads(request.data)
            self.assertIn('recursively resolve', body['messages'][0]['content'])
            wire = json.loads(body['messages'][1]['content'])
            self.assertIn('shared_contexts', wire)

            def expand(value):
                if isinstance(value, dict):
                    if set(value) == {'$context_ref'}:
                        return expand(wire['shared_contexts'][value['$context_ref']])
                    return {key: expand(item) for key, item in value.items()}
                if isinstance(value, list):
                    return [expand(item) for item in value]
                return value

            for actual, original in zip(wire['rows'], rows, strict=True):
                self.assertEqual(actual['request_key'], original['request_key'])
                self.assertEqual(actual['cn'], original['cn'])
                self.assertEqual(expand(actual['context']), json.loads(original['context']))
            result = {'rows': [{'request_key': row['request_key'], 'translations': {'EN': row['cn']}} for row in wire['rows']]}
            return io.BytesIO(json.dumps({'choices': [{'message': {'content': json.dumps(result)}}]}).encode('utf-8'))

        with patch('urllib.request.urlopen', side_effect=response):
            actual = client.translate_batch(rows, ['EN'])
        self.assertEqual(actual, [{'request_key': row['request_key'], 'translations': {'EN': row['cn']}} for row in rows])

    def test_rebatch_and_one_row_edit_reuse_unchanged_requests(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            items = root / 'items.jsonl'
            rows = [{'key': str(i), 'cn': f'Entry {i}', 'context': 'ui', 'term_hits': []}
                    for i in range(8)]
            write_jsonl(items, rows)
            manifest = build_manifest(
                work_dir=root/'work', items_jsonl=items, source_rows_jsonl=None,
                target_langs=['EN'], workbook_count=1, relay_config=None,
                proofread_mode='basic',
            )
            path = Path(manifest['manifest_path'])
            translate_manifest(path, relay_config=None, client=FakeClient(), batch_size=2)
            rebatch_client = FakeClient()
            translate_manifest(path, relay_config=None, client=rebatch_client, batch_size=60)
            self.assertEqual(rebatch_client.calls, [])
            rows[3]['cn'] = 'Changed entry'
            write_jsonl(items, rows)
            client = FakeClient()
            translate_manifest(path, relay_config=None, client=client, batch_size=60)
            self.assertEqual([r['cn'] for batch in client.calls for r in batch], ['Changed entry'])
            rows[5]['context'] = 'dialogue'
            write_jsonl(items, rows)
            client = FakeClient()
            translate_manifest(path, relay_config=None, client=client, batch_size=60)
            self.assertEqual([r['cn'] for batch in client.calls for r in batch], ['Entry 5'])

    def test_conflicting_request_checkpoints_are_not_silently_reused(self) -> None:
        from utils.large_text_multilingual_executor import _cached_requests

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for index, translation in enumerate(('First', 'Different')):
                (root/f'{index}.json').write_text(json.dumps({'rows': [
                    {'request_key': 'same', 'translations': {'EN': translation}}
                ]}), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'conflicting translation checkpoints'):
                _cached_requests(root, [{'request_key': 'same'}], ['EN'])

    def test_structured_rows_send_only_plain_text_and_rebuild_programmatically(self) -> None:
        class PlainTextOnlyClient(FakeClient):
            def translate_batch(self, rows, target_langs):  # type: ignore[no-untyped-def]
                for row in rows:
                    for field in ("cn", "translation_source", "context"):
                        value = str(row.get(field) or "")
                        self.assertNotIn("<", value)
                        self.assertNotIn("{", value)
                        self.assertNotIn("[", value)
                return super().translate_batch(rows, target_langs)

            def assertNotIn(self, member: str, container: str) -> None:
                if member in container:
                    raise AssertionError(f"model received structural syntax: {container}")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            items = root / "items.jsonl"
            source = json.dumps(
                ["<color=#<@1>><@2>今日打包</color>", "章节一"],
                ensure_ascii=False,
            )
            write_jsonl(
                items,
                [{"key": "1", "cn": source, "context": "ui", "term_hits": []}],
            )
            manifest = build_manifest(
                work_dir=root / "work",
                items_jsonl=items,
                source_rows_jsonl=None,
                target_langs=["EN"],
                workbook_count=1,
                relay_config=None,
                proofread_mode="basic",
            )

            summary = translate_manifest(
                Path(manifest["manifest_path"]),
                relay_config=None,
                client=PlainTextOnlyClient(),
            )

            output = json.loads(summary.cache_jsonl.read_text(encoding="utf-8"))
            translated = output["translations"]["EN"]
            self.assertEqual(technical_tokens(translated), technical_tokens(source))
            self.assertEqual(len(json.loads(translated)), 2)
            self.assertIn("EN:今日打包", translated)
            self.assertEqual(
                translated,
                source.replace("今日打包", "EN:今日打包").replace("章节一", "EN:章节一"),
            )

    def test_openai_client_retries_response_without_choices(self) -> None:
        class FakeResponse:
            def __init__(self, body: dict[str, object]) -> None:
                self.body = body

            def __enter__(self):  # type: ignore[no-untyped-def]
                return self

            def __exit__(self, *args):  # type: ignore[no-untyped-def]
                return None

            def read(self) -> bytes:
                return json.dumps(self.body).encode("utf-8")

        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "relay.json"
            config.write_text(
                json.dumps({"base_url": "https://relay.example", "model": "test"}),
                encoding="utf-8",
            )
            client = OpenAICompatibleClient(config)
            responses = [
                FakeResponse({"error": {"message": "temporary empty response"}}),
                FakeResponse(
                    {
                        "choices": [
                            {"message": {"content": json.dumps({"rows": []})}}
                        ]
                    }
                ),
            ]
            with patch(
                "utils.large_text_multilingual_executor.urllib.request.urlopen",
                side_effect=responses,
            ) as urlopen, patch(
                "utils.large_text_multilingual_executor.time.sleep"
            ):
                result = client._chat_json("system", {"rows": []})

            self.assertEqual(result, {"rows": []})
            self.assertEqual(urlopen.call_count, 2)

    def test_partition_respects_row_and_character_limits(self) -> None:
        rows = [
            {"request_key": str(index), "cn": "x" * 60}
            for index in range(5)
        ]
        batches = _partition_requests(rows, max_rows=4, max_chars=180)

        self.assertEqual([len(batch) for batch in batches], [2, 2, 1])

    def test_translate_deduplicates_and_resumes_without_persisting_secret(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            items = root / "items.jsonl"
            rows = [
                {"key": "1", "cn": "Attack", "context": "ui", "term_hits": []},
                {"key": "2", "cn": "Attack", "context": "ui", "term_hits": []},
                {"key": "3", "cn": "Defend", "context": "language", "term_hits": []},
            ]
            write_jsonl(items, rows)
            relay = root / "relay.json"
            relay.write_text(
                json.dumps(
                    {
                        "base_url": "https://relay.example/v1",
                        "model": "test-model",
                        "api_key": "top-secret",
                    }
                ),
                encoding="utf-8",
            )
            manifest = build_manifest(
                work_dir=root / "work",
                items_jsonl=items,
                source_rows_jsonl=None,
                target_langs=["EN", "IDN"],
                workbook_count=1,
                relay_config=relay,
                proofread_mode="basic",
            )

            client = FakeClient()
            first = translate_manifest(
                Path(manifest["manifest_path"]),
                relay_config=relay,
                client=client,
                batch_size=20,
            )

            self.assertEqual(first.source_rows, 3)
            self.assertEqual(first.unique_api_rows, 2)
            self.assertEqual(sum(len(call) for call in client.calls), 2)
            cache_rows = [
                json.loads(line)
                for line in first.cache_jsonl.read_text(encoding="utf-8").splitlines()
            ]
            self.assertEqual(len(cache_rows), 3)
            self.assertEqual(cache_rows[0]["translations"], cache_rows[1]["translations"])

            second = translate_manifest(
                Path(manifest["manifest_path"]),
                relay_config=relay,
                client=FailingClient(),
                batch_size=20,
            )
            self.assertEqual(second.reused_batches, 1)
            manifest_text = Path(manifest["manifest_path"]).read_text(encoding="utf-8")
            metrics_text = second.metrics_json.read_text(encoding="utf-8")
            self.assertNotIn("top-secret", manifest_text)
            self.assertNotIn("top-secret", metrics_text)
            self.assertEqual(json.loads(manifest_text)["phase_status"]["api_translate"], "done")

    def test_translate_rejects_missing_language_or_unknown_request_key(self) -> None:
        class InvalidClient:
            def translate_batch(self, rows, target_langs):  # type: ignore[no-untyped-def]
                return [
                    {
                        "request_key": "unknown",
                        "translations": {"EN": "Only one language"},
                    }
                ]

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            items = root / "items.jsonl"
            write_jsonl(items, [{"key": "1", "cn": "Attack", "context": "ui"}])
            manifest = build_manifest(
                work_dir=root / "work",
                items_jsonl=items,
                source_rows_jsonl=None,
                target_langs=["EN", "DE"],
                workbook_count=1,
                relay_config=None,
                proofread_mode="basic",
            )

            with self.assertRaisesRegex(ValueError, "response keys"):
                translate_manifest(
                    Path(manifest["manifest_path"]),
                    relay_config=None,
                    client=InvalidClient(),
                )

    def test_translate_request_uses_english_source_and_reference_in_signature(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            items = root / "items.jsonl"
            rows = [
                {
                    "key": "1",
                    "cn": "技能",
                    "translation_source": "Flame Strike",
                    "source_mode": "en",
                    "reference_en": "Flame Strike",
                    "reference_en_status": "usable",
                    "context": "ui",
                    "term_hits": [],
                },
                {
                    "key": "2",
                    "cn": "技能",
                    "translation_source": "Blaze Slash",
                    "source_mode": "en",
                    "reference_en": "Blaze Slash",
                    "reference_en_status": "usable",
                    "context": "ui",
                    "term_hits": [],
                },
            ]
            write_jsonl(items, rows)
            manifest = build_manifest(
                work_dir=root / "work",
                items_jsonl=items,
                source_rows_jsonl=None,
                target_langs=["FR"],
                workbook_count=1,
                relay_config=None,
                proofread_mode="basic",
                source_mode="en",
            )
            client = FakeClient()

            result = translate_manifest(
                Path(manifest["manifest_path"]),
                relay_config=None,
                client=client,
                batch_size=20,
            )

            self.assertEqual(result.unique_api_rows, 2)
            request_rows = [row for call in client.calls for row in call]
            self.assertEqual(
                {row["translation_source"] for row in request_rows},
                {"Flame Strike", "Blaze Slash"},
            )
            self.assertTrue(all(row["source_mode"] == "en" for row in request_rows))

    def test_checkpoint_scope_changes_with_target_languages(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            items = root / "items.jsonl"
            write_jsonl(items, [{"key": "1", "cn": "Attack", "context": "ui"}])
            first_manifest = build_manifest(
                work_dir=root / "work",
                items_jsonl=items,
                source_rows_jsonl=None,
                target_langs=["EN"],
                workbook_count=1,
                relay_config=None,
                proofread_mode="basic",
            )
            translate_manifest(
                Path(first_manifest["manifest_path"]),
                relay_config=None,
                client=FakeClient(),
            )
            second_manifest = build_manifest(
                work_dir=root / "work",
                items_jsonl=items,
                source_rows_jsonl=None,
                target_langs=["EN", "DE"],
                workbook_count=1,
                relay_config=None,
                proofread_mode="basic",
            )
            client = FakeClient()

            result = translate_manifest(
                Path(second_manifest["manifest_path"]),
                relay_config=None,
                client=client,
            )

            self.assertEqual(result.reused_batches, 0)
            self.assertEqual(sum(len(call) for call in client.calls), 1)

    def test_failed_large_batch_is_split_and_child_checkpoints_resume(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            items = root / "items.jsonl"
            write_jsonl(
                items,
                [
                    {"key": str(index), "cn": f"Text {index}", "context": "ui"}
                    for index in range(3)
                ],
            )
            manifest = build_manifest(
                work_dir=root / "work",
                items_jsonl=items,
                source_rows_jsonl=None,
                target_langs=["EN"],
                workbook_count=1,
                relay_config=None,
                proofread_mode="basic",
            )
            manifest_path = Path(manifest["manifest_path"])
            client = SplitClient()

            first = translate_manifest(
                manifest_path,
                relay_config=None,
                client=client,
                batch_size=20,
                max_attempts=3,
            )
            second = translate_manifest(
                manifest_path,
                relay_config=None,
                client=FailingClient(),
                batch_size=20,
                max_attempts=1,
            )

            self.assertEqual(first.source_rows, 3)
            self.assertEqual(second.reused_batches, 1)

    def test_checkpoint_scope_changes_with_provider_identity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            items = root / "items.jsonl"
            write_jsonl(items, [{"key": "1", "cn": "Attack", "context": "ui"}])
            manifest = build_manifest(
                work_dir=root / "work",
                items_jsonl=items,
                source_rows_jsonl=None,
                target_langs=["EN"],
                workbook_count=1,
                relay_config=None,
                proofread_mode="basic",
            )
            manifest_path = Path(manifest["manifest_path"])
            translate_manifest(
                manifest_path,
                relay_config=None,
                client=IdentifiedClient("provider-a"),
            )
            second_client = IdentifiedClient("provider-b")

            result = translate_manifest(
                manifest_path,
                relay_config=None,
                client=second_client,
            )

            self.assertEqual(result.reused_batches, 0)
            self.assertEqual(sum(len(call) for call in second_client.calls), 1)


if __name__ == "__main__":
    unittest.main()
