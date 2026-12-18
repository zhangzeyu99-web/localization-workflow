import unittest
import json
import tempfile
from pathlib import Path
from openpyxl import Workbook

from utils.ai_checker import _make_prompt_header, format_recheck_prompt
from utils.large_text_multilingual_executor import OpenAICompatibleClient
from utils.large_text_multilingual_gate import cache_lint, pair_integrity_issues, readback_gate
from utils.quality_harness_rules import check_row
from utils.semantic_regression import known_semantic_regressions
from utils.xlsx_translation_writeback import _patch_sheet


class NativeBaselineQualityTests(unittest.TestCase):
    def test_nonindexed_equipment_slots_keep_tier_quality_count(self):
        cn = '收集%s阶级、%s品质的装备%s件'
        for language, valid, swapped in (
            ('VI', 'Thu thập trang bị bậc %s, phẩm chất %s: %s món',
             'Thu thập %s trang bị bậc %s, phẩm chất %s'),
            ('EN', 'Tier %s, quality %s: collect %s items',
             'Collect %s items of tier %s and quality %s'),
        ):
            with self.subTest(language=language):
                self.assertFalse(pair_integrity_issues({'cn': cn}, language, valid))
                self.assertIn('semantic_printf_role_swapped', {
                    kind for kind, _ in pair_integrity_issues({'cn': cn}, language, swapped)
                })
                self.assertFalse(pair_integrity_issues(
                    {'cn': '收集%s件阶级为%s、品质为%s的装备'}, language, swapped))

    def test_color_wrapped_rate_is_not_repeated_by_the_translated_label(self):
        for rate in ('+25%', '-15%', '×50%'):
            value = f'<color=#008877>{rate}</color>'
            src = f'速度{value}'
            for bad in (f'Speed {rate} {value}', f'Speed {value} {rate}'):
                with self.subTest(bad=bad):
                    self.assertIn('duplicated_tagged_rate', {
                        kind for kind, _ in pair_integrity_issues({'cn': src}, 'EN', bad)
                    })
            self.assertFalse(pair_integrity_issues({'cn': src}, 'EN', f'Speed {value}'))
            self.assertFalse(pair_integrity_issues(
                {'cn': f'速度{value}，力量{value}'}, 'EN', f'Speed {value}, Power {value}'))
            self.assertFalse(pair_integrity_issues(
                {'cn': f'速度{rate} {value}'}, 'EN', f'Speed {rate} {value}'))
        refund = '<color=#008877>100%</color>'
        cn = {'cn': f'返还{refund}材料'}
        self.assertIn('duplicated_tagged_rate', {
            kind for kind, _ in pair_integrity_issues(cn, 'EN', f'Return 100% of {refund} of materials')
        })
        self.assertFalse(pair_integrity_issues(cn, 'EN', f'Return {refund} of materials'))
        self.assertFalse(pair_integrity_issues(
            {'cn': f'达到100%时返还{refund}材料'}, 'EN', f'At 100%, return {refund} of materials'))

    def test_precise_writeback_keeps_prefixed_spreadsheet_namespace(self):
        import xml.etree.ElementTree as ET
        xml=b'<x:worksheet xmlns:x="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><x:sheetData><x:row r="2"><x:c r="A2" s="1"><x:v>7</x:v></x:c><x:c r="C2" s="3" t="inlineStr"><x:is><x:t>Old</x:t></x:is></x:c></x:row></x:sheetData></x:worksheet>'
        output=_patch_sheet(xml,[(2,3,'Nhận thưởng'),(2,2,'中文')])
        root=ET.fromstring(output)
        ns='{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
        cells=list(root.iter(ns+'c'))
        self.assertEqual([c.attrib['r'] for c in cells],['A2','B2','C2'])
        self.assertEqual(cells[2].attrib['s'],'3')
        self.assertEqual(cells[2].find(ns+'is/'+ns+'t').text,'Nhận thưởng')
        self.assertIn(b'<x:c r="A2" s="1"><x:v>7</x:v></x:c>',output)

    def test_cache_lint_keeps_required_edge_linebreaks(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'accepted.jsonl'
            row={'key':'1','cn':'\n领取奖励\n','translations':{'VI':'\nNhận thưởng\n'}}
            path.write_text(json.dumps(row,ensure_ascii=False),encoding='utf-8')
            self.assertEqual(cache_lint(path,target_langs=['VI'])['hard_blockers'],0)
            row['translations']['VI']='Nhận thưởng'
            path.write_text(json.dumps(row,ensure_ascii=False),encoding='utf-8')
            self.assertIn('newline_mismatch',cache_lint(path,target_langs=['VI'])['hard_by_type'])
            row['translations']['VI']='   '
            path.write_text(json.dumps(row,ensure_ascii=False),encoding='utf-8')
            self.assertIn('empty_translation',cache_lint(path,target_langs=['VI'])['hard_by_type'])

    def test_partial_update_scope_reads_accepted_cells_and_rejects_missing_ones(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            book = Workbook()
            sheet = book.active
            sheet.title = 'Language'
            sheet.append(['ID', 'CN', 'VI'])
            sheet.append([1, '领取奖励', 'Nhận thưởng'])
            sheet.append([2, '开发占位', None])
            book.save(root / 'game.xlsx')
            book.close()
            scope = root / 'scope.jsonl'
            scope.write_text(json.dumps({'source_file': 'game.xlsx', 'sheet': 'Language', 'row': 2, 'translations': {'VI': 'Nhận thưởng'}}, ensure_ascii=False), encoding='utf-8')
            # The cache belongs outside delivery; a .jsonl in delivery must block.
            with tempfile.TemporaryDirectory() as cache_directory:
                external_scope = Path(cache_directory) / 'scope.jsonl'
                external_scope.write_bytes(scope.read_bytes())
                scope.unlink()
                self.assertGreater(readback_gate(root, target_langs=['VI'])['hard_blockers'], 0)
                self.assertEqual(readback_gate(root, target_langs=['VI'], scope_cache=external_scope)['hard_blockers'], 0)
                external_scope.write_text(json.dumps({'source_file': 'game.xlsx', 'sheet': 'Language', 'row': 99, 'translations': {'VI': 'Nhận thưởng'}}), encoding='utf-8')
                self.assertIn('readback_scope_cell_missing', {i['type'] for i in readback_gate(root, target_langs=['VI'], scope_cache=external_scope)['issues']})

    def test_source_owned_code_and_literal_names_are_not_prose_residue(self):
        self.assertFalse(pair_integrity_issues({'cn': '伤害{count=31.15亿}'}, 'VI', 'ST {count=31.15亿}'))
        self.assertFalse(pair_integrity_issues({'cn': '领取<神秘商店>奖励'}, 'VI', 'Nhận thưởng <Shop Bí Ẩn>'))
        self.assertIn('protected_token_extra', {k for k, _ in pair_integrity_issues({'cn': '领取<神秘商店>奖励'}, 'VI', '<script>Nhận thưởng')})
        self.assertFalse(pair_integrity_issues({'cn':'历史伤害{count=31.15亿}'},'ZH-TW','歷史傷害{count=31.15亿}'))
        self.assertIn('protected_token_missing',{k for k,_ in pair_integrity_issues({'cn':'历史伤害{count=31.15亿}'},'ZH-TW','歷史傷害{count=31.15億}')})

    def test_readable_angle_names_do_not_exempt_technical_markup(self):
        for source, clean, changed in (
            ('领取<神秘商店>奖励', 'Nhận thưởng <Shop Bí Ẩn>', 'Nhận thưởng <Shop Bí Ẩn> <quad>'),
            ('领取<神秘商店>奖励', 'Nhận thưởng <Shop Bí Ẩn>', 'Nhận thưởng <Shop Bí Ẩn> <Extra Shop>'),
            ('<color=red>领取<神秘商店></color>奖励', '<color=red>Nhận <Shop Bí Ẩn></color> thưởng',
             '<color=red>Nhận <Shop Bí Ẩn><quad></color> thưởng'),
        ):
            with self.subTest(source=source, changed=changed):
                self.assertEqual(pair_integrity_issues({'cn': source}, 'VI', clean), [])
                self.assertIn('markup_binding_mismatch', {kind for kind, _ in pair_integrity_issues({'cn': source}, 'VI', changed)})
                self.assertIn('markup_binding_mismatch', {issue.check_type for issue in check_row(1, source, changed, lang='vi')})

    def test_intentional_question_marks_keep_their_emotional_meaning(self):
        self.assertNotIn('mojibake', {k for k, _ in pair_integrity_issues({'cn': '哈？？？'}, 'VI', 'Hả???')})
        self.assertNotIn('mojibake', {k for k, _ in pair_integrity_issues({'cn': '哈，真的？？？'}, 'VI', '???')})
        self.assertIn('mojibake', {k for k, _ in pair_integrity_issues({'cn': '你好'}, 'VI', '???')})

    def test_spreadsheet_errors_fail_cache_and_workbook_gates(self):
        for error in ('#N/A', '#REF!', '#VALUE!'):
            with self.subTest(error=error):
                self.assertIn('translation_error_value', {k for k, _ in pair_integrity_issues({'cn': '护盾'}, 'VI', error)})
                self.assertIn('translation_error_value', {r.check_type for r in check_row(1, '护盾', error, lang='vi')})

    def test_discover_compound_guard_is_source_conditioned(self):
        row = {'cn': '你发现了一个隐藏洞穴'}
        self.assertEqual(known_semantic_regressions(row, 'VI', 'Bạn gửi hiện một hang động.'), ['vi_discover_compound_corrupted'])
        self.assertEqual(known_semantic_regressions(row, 'VI', 'Bạn phát hiện một hang động.'), [])
        self.assertEqual(known_semantic_regressions({'cn': '发送当前奖励'}, 'VI', 'Gửi hiện vật'), [])
        self.assertEqual(known_semantic_regressions(row, 'FR', 'Bạn gửi hiện một hang động.'), [])

    def test_warrior_spelling_guard_has_a_correct_control(self):
        self.assertEqual(known_semantic_regressions({'cn': '修罗武者'}, 'VI', 'Chiến Bunh Asura'), ['vi_warrior_spelling_corrupted'])
        self.assertEqual(known_semantic_regressions({'cn': '修罗武者'}, 'VI', 'Chiến Binh Asura'), [])
        self.assertEqual(known_semantic_regressions({'cn': '加特林机枪'}, 'VI', 'Galting'), ['vi_gatling_spelling_corrupted'])
        self.assertEqual(known_semantic_regressions({'cn': '加特林机枪'}, 'VI', 'Gatling'), [])
        self.assertEqual(known_semantic_regressions({'cn':'钻石工厂'},'VI','Xường Kim Cương'),['vi_factory_spelling_corrupted'])
        self.assertEqual(known_semantic_regressions({'cn':'钻石工厂'},'VI','Xưởng Kim Cương'),[])
        self.assertEqual(known_semantic_regressions({'cn': '对高血量单位伤害提升'}, 'VI', 'ST lên đơn vị HP cao nhất tăng'), ['vi_high_health_scope_narrowed'])
        self.assertEqual(known_semantic_regressions({'cn': '对最高血量单位伤害提升'}, 'VI', 'ST lên đơn vị HP cao nhất tăng'), [])

    def test_language_policy_reaches_review_recheck_translation_and_audit(self):
        self.assertIn('Vietnamese:', _make_prompt_header('vi'))
        self.assertNotIn('Vietnamese:', _make_prompt_header('fr'))
        self.assertIn('ranking criteria', format_recheck_prompt([], 1, 1, lang='vi'))
        client = OpenAICompatibleClient.__new__(OpenAICompatibleClient)
        prompts = []
        client._chat_json = lambda system, payload, **kwargs: (prompts.append(system) or {'rows': []})
        client.translate_batch([], ['VI'])
        client.review_batch([], ['VI'])
        client.audit_batch([{'review_key': '1', 'lang': 'VI', 'suggested': 'Đúng'}])
        self.assertEqual(len(prompts), 3)
        self.assertTrue(all('Vietnamese:' in prompt and 'fallback win conditions' in prompt for prompt in prompts))


if __name__ == '__main__':
    unittest.main()
