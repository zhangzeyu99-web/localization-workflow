import contextlib
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from openpyxl import Workbook
from openpyxl.styles import Alignment

from utils.large_text_multilingual_runner import main


@unittest.skipUnless(os.environ.get('LOCALIZATION_TEST_NATIVE_EXCEL') == '1',
                     'Microsoft Excel integration is opt-in')
class ExcelLayoutProbeTests(unittest.TestCase):
    def test_native_pipeline_excel_receipt_includes_qa_formula_and_literal_controls(self):
        from utils.large_text_multilingual_pipeline import run_pipeline

        class Offline:
            def translate_batch(self, rows, langs):
                return [{'request_key': r['request_key'], 'translations': {'EN': 'Ult'}} for r in rows]

            def review_batch(self, rows, langs):
                return [{'review_key': r['review_key'], 'lang': 'EN', 'status': 'KEEP'} for r in rows]

            def audit_batch(self, rows):
                return [{'review_key': r['review_key'], 'lang': 'EN', 'decision': 'ACCEPT',
                         'reason': 'Ult fits the badge.'} for r in rows]

        with TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / 'source.xlsx'
            workbook = Workbook()
            workbook.active.append(['ID', 'CN', 'EN', 'Note', 'Formula', '用途'])
            workbook.active.append(['001', '奥', None, ' A\\nB\nC ', '=1+1', '角标'])
            workbook.create_sheet('附页').append(['保留'])
            workbook.save(path)
            offline = Offline()
            result = run_pipeline(inputs=[path], term_base=None, history_dirs=[], target_langs=['EN'],
                                  task_dir=root, relay_config=None, proofread_mode='full',
                                  translation_client=offline, reviewer=offline, auditor=offline)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(['verify-excel', '--manifest', str(result.manifest)]), 0)
                self.assertEqual(main(['verify-standard', '--manifest', str(result.manifest)]), 0)
            receipt = json.loads((result.manifest.parent / 'native_excel_acceptance.json').read_text(encoding='utf8'))
            summary_path = result.manifest.parent / 'deep_proofread' / 'proofread_apply_summary.json'
            summary = json.loads(summary_path.read_text(encoding='utf8'))
            self.assertEqual(summary['copy_decisions_by_role']['badge'], {'unchanged': 1})
            self.assertEqual(receipt['cache_readback']['checked_target_cells'], 1)
            self.assertEqual(receipt['files'][0]['formulas'], 1)
            self.assertEqual(len(receipt['files']), 2)
            self.assertTrue(receipt['readback_verified'])
            self.assertFalse(receipt['publication_authorized'])
            from utils.large_text_multilingual_runner import excel_receipt_status
            self.assertTrue(excel_receipt_status(result.manifest)['readback_verified'])
            receipt_path = result.manifest.parent / 'native_excel_acceptance.json'
            for mismatch in (dict(inputs=receipt["inputs"][:1]), dict(files=receipt["files"][:1]),
                             dict(cache_readback=dict(receipt["cache_readback"], checked_target_cells=0))):
                receipt_path.write_text(json.dumps({**receipt, **mismatch}), encoding="utf8")
                self.assertEqual(excel_receipt_status(result.manifest)["state"], "stale")
            receipt_path.write_text(json.dumps(receipt), encoding="utf8")
            self.assertTrue(excel_receipt_status(result.manifest)["readback_verified"])
            path.rename(root / 'changed.xlsx')
            self.assertEqual(excel_receipt_status(result.manifest)['state'], 'stale')

    def test_long_line_is_blocked_at_narrow_width_without_changing_workbook(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'candidate.xlsx'
            workbook = Workbook()
            sheet = workbook.active
            sheet['A1'] = 'ID'
            sheet['B1'] = 'target'
            sheet['A2'] = 'scene_description'
            sheet['B2'] = '\n'.join(['Scene introduction'] * 7 + [
                'The trainer stays outside the script and watches over the team. ' * 32])
            sheet['B2'].alignment = Alignment(wrap_text=True)
            sheet.row_dimensions[2].height = 390
            sheet['B3'] = 'reserved row'
            sheet.row_dimensions[3].hidden = True
            for width, code in ((40, 1), (105, 0)):
                sheet.column_dimensions['B'].width = width
                workbook.save(path)
                before = path.read_bytes()
                with contextlib.redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(main(['check-excel-layout', '--workbook', str(path)]), code)
                report = json.loads(output.getvalue())
                self.assertEqual(report['sheets']['Sheet']['saturated_rows'], [2] if code else [])
                self.assertEqual(report['sheets']['Sheet']['visible_rows_measured'], 2)
                self.assertFalse(report['formal_visual_acceptance'])
                self.assertEqual(path.read_bytes(), before)
