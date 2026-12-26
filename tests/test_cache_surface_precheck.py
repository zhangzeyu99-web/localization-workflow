import tempfile
import unittest
from pathlib import Path

from openpyxl import Workbook

from utils.quality_harness import scan_cache_surface, scan_workbook


class CacheSurfaceTests(unittest.TestCase):
    def test_nested_tag_arguments_do_not_hide_the_first_visible_word(self):
        from utils.quality_harness import check_row
        for prefix, sentence in (
            ('<outline color=#<@1> width=<@2>><color=#ffffff>', 'Select a reward.'),
            ('<outline color="#<@1>" width=<@2>><color=#A<@3>FCA<@4>>', 'To claim a reward, select it.'),
            ('<color=#A<@1>FCA<@2>>', 'Choose a reward.'),
        ):
            with self.subTest(prefix=prefix):
                suffix = '</color></outline>' if prefix.startswith('<outline') else '</color>'
                source = prefix + '请选择要领取的奖励。' + suffix
                target = prefix + sentence + suffix

                def checks(text):
                    return {i.check_type for i in check_row('any', source, text)}

                self.assertNotIn('leading_lowercase', checks(target))
                lower = prefix + sentence.lower() + suffix
                self.assertIn('leading_lowercase', checks(lower))
                self.assertIn('markup_binding_mismatch', checks(target.replace('<@2>', '<@9>')))
                self.assertIn('markup_binding_mismatch', checks(target.replace('</color>', '')))
                row = {'cn': source, 'translations': {'EN': lower}}
                self.assertEqual(scan_cache_surface([row], ['EN'])['issue_counts']['leading_lowercase'], 1)

    def test_signed_runtime_value_is_not_the_first_word(self):
        from utils.quality_harness import check_row
        for target in ('+{num1} points', '+{num1} Points', '<b>+{num1}</b> Points', '-{num1} points'):
            with self.subTest(target=target):
                source = target.rsplit(' ', 1)[0] + ' 积分'
                self.assertNotIn('leading_lowercase', {i.check_type for i in check_row('1', source, target)})
        for target in ('+{num1} points have been added.', 'claim +{num1} points now.'):
            self.assertIn('leading_lowercase', {i.check_type for i in check_row('1', '请领取本次完成任务获得的+{num1}积分。', target)})
        self.assertTrue(any(i.check_type.startswith('variable') for i in
                            check_row('1', '+{num1} 积分', '+{num2} Points')))

    def test_bound_name_only_preserves_its_own_case_and_not_length(self):
        source = '破土计划开启条件'
        target = 'Project Groundbreak Unlock Requirements'
        hit = {'source': '破土计划', 'translations': {'EN': 'Project Groundbreak'}, 'required': True}

        def issues(text, evidence):
            row = {'id': 'same', 'cn': source, 'translations': {'EN': text}, 'term_hits': [evidence]}
            return {i['check_type']: i['auto_fix'] for i in scan_cache_surface([row], ['EN'])['issues']}

        expected = 'Project Groundbreak unlock requirements'
        self.assertEqual(issues(target, hit)['title_case_overuse'], expected)
        self.assertIn('ui_length_overflow', issues(target, hit))
        self.assertEqual(set(issues(expected, hit)), {'ui_length_overflow'})
        self.assertNotIn('title_case_overuse', issues('Unlock Project Groundbreak', hit))
        self.assertNotIn('title_case_overuse', issues('How to unlock Project Groundbreak', hit))
        self.assertEqual(issues('Cannot Unlock Project Groundbreak', hit)['title_case_overuse'],
                         'Cannot unlock Project Groundbreak')
        for mismatch in (dict(hit, source='另一计划'), dict(hit, category='soft'),
                         dict(hit, ambiguous_languages=['EN']), dict(hit, required=False)):
            self.assertIn('title_case_overuse', issues('Unlock Project Groundbreak', mismatch))
        self.assertIn('title_case_overuse', issues('Unlock Project Groundbreaking', hit))
        self.assertEqual(issues('Project Groundbreak Unlock {num1} Rewards', hit)['title_case_overuse'],
                         'Project Groundbreak unlock {num1} rewards')
        self.assertEqual(issues('Project Groundbreak Project Failed', hit)['title_case_overuse'],
                         'Project Groundbreak project failed')
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'text.xlsx'
            wb = Workbook()
            wb.active.append(['ID', 'CN', 'EN'])
            wb.active.append(['same', source, target])
            terms = wb.create_sheet('Glossary')
            terms.append(['ID', 'CN', 'EN'])
            terms.append(['name', hit['source'], hit['translations']['EN']])
            wb.save(path)
            wb.close()
            result = scan_workbook(path, auto_discover_terms=False)
            self.assertEqual([r['auto_fix'] for r in result.issues if r['check_type'] == 'title_case_overuse'],
                             [expected])

    def test_same_rules_before_export_and_no_cross_sheet_id_merge(self):
        rows = [
            {'id': '1', 'cn': '领取奖励', 'translations': {'EN': 'Claim all rewards now immediately'}},
            {'id': '2', 'cn': '登录超时', 'translations': {'EN': 'Logi time'}},
            {'id': '3', 'cn': '宝石-1', 'translations': {'EN': 'Gem-1'}},
            {'id': '4', 'cn': '宝石-2', 'translations': {'EN': 'Gem-2'}},
            {'id': '5', 'cn': '宝石-3', 'translations': {'EN': 'Jewel-3'}},
        ]
        for index, row in enumerate(rows, 2):
            row.update(source_file='source.xlsx', sheet='Text', row=index)
        early = scan_cache_surface(rows, ['EN'])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'source.xlsx'
            wb = Workbook()
            ws = wb.active
            ws.title = 'Text'
            ws.append(['ID', 'CN', 'EN'])
            for row in rows:
                ws.append([row['id'], row['cn'], row['translations']['EN']])
            wb.save(path)
            wb.close()
            final = scan_workbook(path, auto_discover_terms=False)
        self.assertEqual(early['issue_counts'], dict(final.issue_counts))
        self.assertGreater(early['hard_blockers'], 0)
        self.assertFalse(early['replaces_final_harness'])
        split = [dict(row, sheet=str(index), id='same') for index, row in enumerate(rows[2:])]
        self.assertNotIn('numbered_term_inconsistency', scan_cache_surface(split, ['EN'])['issue_counts'])

    def test_series_findings_keep_language_and_physical_identity(self):
        rows = [{'id': 'same', 'source_file': 'a.xlsx', 'sheet': 'Body', 'row': n,
                 'cn': '奖励' + numeral, 'translations': {'EN': target}}
                for n, numeral, target in [(2, 'I', 'Reward I'), (3, 'II', 'Prize II')]]
        result = scan_cache_surface(rows, ['EN'])
        series = [item for item in result['issues'] if item['check_type'] == 'ui_series_inconsistency']
        self.assertEqual({(item['row'], item['lang']) for item in series}, {(2, 'EN'), (3, 'EN')})

    def test_json_keys_and_markup_are_not_visible_sentence_initials(self):
        from utils.quality_harness import check_row
        source = '{"text":"请领取今天的所有奖励。"}'
        valid = '{"text":"<b>Collect all rewards today.</b>"}'
        invalid = '{"text":"<b>collect all rewards today.</b>"}'
        self.assertNotIn('leading_lowercase', {i.check_type for i in check_row('1', source, valid)})
        self.assertIn('leading_lowercase', {i.check_type for i in check_row('1', source, invalid)})

    def test_unresolved_ui_overflow_blocks_before_any_workbook_write(self):
        from unittest.mock import patch
        from utils.large_text_multilingual_pipeline import run_pipeline

        class Keep:
            def review_batch(self, rows, languages):
                return [dict(review_key=row['review_key'], lang=lang, status='KEEP',
                             suggested=row['translations'][lang], reason='keep')
                        for row in rows for lang in languages]

            def audit_batch(self, rows):
                return [dict(review_key=row['review_key'], lang=row['lang'], decision='ACCEPT',
                             final=row['suggested'], reason='accept') for row in rows]

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / 'input.xlsx'
            wb = Workbook()
            wb.active.append(['ID', 'CN', 'EN'])
            wb.active.append(['1', '领取奖励', 'Claim all rewards now immediately'])
            wb.save(source)
            wb.close()
            client = Keep()
            with patch('utils.large_text_multilingual_pipeline.write_translation_workbooks') as write:
                with self.assertRaisesRegex(ValueError, 'surface precheck'):
                    run_pipeline(inputs=[source], target_langs=['EN'], task_dir=root,
                                 term_base=None, history_dirs=[], relay_config=None,
                                 task_mode='review', proofread_mode='full',
                                 translation_client=client, reviewer=client, auditor=client)
                write.assert_not_called()
            self.assertTrue((root / '_work/large_text_multilingual/final_surface_precheck.json').exists())


if __name__ == '__main__':
    unittest.main()
