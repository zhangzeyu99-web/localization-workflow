import json
import tempfile
import unittest
from pathlib import Path

from utils.large_text_multilingual_gate import cache_lint, pair_integrity_issues
from utils.quality_harness_rules import DEFAULT_HARD_ISSUES, check_row
from utils.quantity_guard import quantity_issues


class QuantityGuardTests(unittest.TestCase):
    def test_german_calendar_range_requires_exact_month_days_and_other_numbers(self):
        source={'cn':'8.17-8.19活动期间，180级以上玩家获得奖励'}
        good='Während des Events vom 17. bis 19. August erhalten Spieler ab Stufe 180 Belohnungen.'
        self.assertNotIn('number_missing',{kind for kind,_ in pair_integrity_issues(source,'DE',good)})
        for bad in [good.replace('19. August','18. August'),good.replace('August','September'),good.replace('180','179')]:
            self.assertIn('number_missing',{kind for kind,_ in pair_integrity_issues(source,'DE',bad)})
        repeated={'cn':'8.17-8.19活动期间，伤害提高8.17%'}
        self.assertIn('number_missing',{kind for kind,_ in pair_integrity_issues(repeated,'DE','Vom 17. bis 19. August steigt der Schaden.')})
        self.assertIn('number_missing',{kind for kind,_ in pair_integrity_issues({'cn':'伤害8.17-8.19'},'DE','Vom 17. bis 19. August')})
        interval='每隔1天开放1次争夺'
        self.assertNotIn('quantity_duration_mismatch',{kind for kind,_ in pair_integrity_issues({'cn':interval},'ES','1 batalla de conquista al día')})
        self.assertIn('quantity_duration_mismatch',{kind for kind,_ in pair_integrity_issues({'cn':interval},'ES','1 batalla de conquista cada 2 días')})

    def test_reference_clock_range_does_not_invent_zero(self):
        source={'cn':'23点-次日18点开放','reference_en':'Open 23:00-18:00'}
        self.assertNotIn('number_missing',{kind for kind,_ in pair_integrity_issues(source,'DE','Von 23 Uhr bis 18 Uhr am Folgetag geöffnet')})
        self.assertIn('number_missing',{kind for kind,_ in pair_integrity_issues(source,'DE','Von 23 Uhr bis 17 Uhr am Folgetag geöffnet')})

    def test_runtime_function_control_number_does_not_join_visible_amount(self):
        for source,target in [('攻击增加$(1,100)','Erhöht den $(1,Angriff um 100).'),
                              ('活动$(4,晚上23:00)开始','Beginn um $(4,23:00).')]:
            self.assertNotIn('number_missing',{kind for kind,_ in pair_integrity_issues({'cn':source},'DE',target)})
        self.assertIn('number_missing',{kind for kind,_ in pair_integrity_issues(
            {'cn':'攻击增加$(1,100)'},'DE','Erhöht den $(1,Angriff um 99).')})

    def test_item_quantity_does_not_join_next_line_name(self):
        for language, text in [('EN','Material*1\nCelestial Stone*1'),
                               ('ES','Material*1\nPiedra celestial*1'),
                               ('PT','Material*1\nPedra celestial*1')]:
            self.assertEqual(quantity_issues('材料*1\n天界石*1',text,language),[])
        self.assertEqual(quantity_issues('效果持续1\n天','Effect lasts 1 day','EN'),[])
        self.assertIn('quantity_duration_mismatch',{kind for kind,_ in quantity_issues('效果持续1\n天','Effect lasts','EN')})

    def test_per_hit_equivalents_keep_explicit_scope(self):
        for language,text in [('PT','Causa dano a cada acerto'),('PT','Causa dano a cada ativação'),('PT','Causa dano por vez'),('EN','Deals damage on each tick')]:
            self.assertEqual(quantity_issues('每次造成伤害',text,language),[])
        self.assertIn('quantity_per_hit_missing',{x for x,_ in quantity_issues('每次造成伤害','Deals damage','EN')})

    def test_fixture_gate_and_harness_parity(self):
        fixture = json.loads((Path(__file__).resolve().parents[1] / 'fixtures/quality_regression.json').read_text(encoding='utf-8'))
        for case in fixture['quantity_guard_cases']:
            with self.subTest(case['name']):
                expected = set(case['expected'])
                actual = {kind for kind, _ in quantity_issues(case['source'], case['target'], case['lang'])}
                self.assertEqual(actual, expected)
                row_issues = {x.check_type for x in check_row(1, case['source'], case['target'], case['lang']) if x.check_type.startswith('quantity_')}
                self.assertEqual(row_issues, expected)
                self.assertLessEqual(expected, DEFAULT_HARD_ISSUES)
                with tempfile.TemporaryDirectory() as tmp:
                    cache = Path(tmp) / 'cache.jsonl'
                    cache.write_text(json.dumps({'key': case['name'], 'cn': case['source'], 'translations': {case['lang']: case['target']}}, ensure_ascii=False) + '\n', encoding='utf-8')
                    result = cache_lint(cache, target_langs=[case['lang']])
                    self.assertEqual({x['type'] for x in result['issues'] if x['type'].startswith('quantity_')}, expected)


if __name__ == '__main__':
    unittest.main()
