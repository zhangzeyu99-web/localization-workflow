"""Measure actual Microsoft Excel row-height risk without modifying the workbook."""
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from utils.xlsx_translation_writeback import _sheet_xml_paths


def _height_profiles(path: Path) -> dict:
    with ZipFile(path) as archive:
        sheets = _sheet_xml_paths({
            name: archive.read(name)
            for name in ('xl/workbook.xml', 'xl/_rels/workbook.xml.rels')
        })
        profiles = {}
        for sheet, part in sheets.items():
            root = ET.fromstring(archive.read(part))
            fmt = root.find('{*}sheetFormatPr')
            default = float(fmt.get('defaultRowHeight', 15)) if fmt is not None else 15
            rows = {
                int(row.attrib['r']): float(row.get('ht', default))
                for row in root.findall('{*}sheetData/{*}row')
                if row.get('hidden') not in {'1', 'true'}
            }
            profiles[sheet] = (default, rows, root.find('{*}mergeCells') is not None)
        return profiles


@contextmanager
def _normal_excel():
    import pythoncom
    from win32com.client import DispatchEx

    pythoncom.CoInitialize()
    app = None
    try:
        app = DispatchEx('Excel.Application')
        app.Visible = False
        app.DisplayAlerts = False
        app.EnableEvents = False
        app.AutomationSecurity = 3
        yield app
    finally:
        try:
            if app is not None:
                app.Quit()
        finally:
            pythoncom.CoUninitialize()


@contextmanager
def _open_readonly(app, path):
    if path.suffix.lower() != '.xlsx' or not path.is_file():
        raise ValueError('Excel probe requires a local .xlsx workbook')
    book = app.Workbooks.Open(str(path.resolve()), UpdateLinks=0, ReadOnly=True, AddToMru=False, CorruptLoad=0)
    try:
        yield book
    finally:
        book.Close(False)


def verify_excel_values(paths: list[Path]) -> list[dict]:
    """Compare Excel's actual values and formulas to the accepted OOXML in bounded ranges."""
    from openpyxl import load_workbook
    from openpyxl.utils.datetime import to_excel

    results = []
    with _normal_excel() as app:
        for path in paths:
            with _open_readonly(app, path) as book:
                expected = load_workbook(path, data_only=False)
                try:
                    if [sheet.Name for sheet in book.Worksheets] != expected.sheetnames:
                        raise ValueError(f'{path.name}: Excel sheet order mismatch')
                    cells = formulas = 0
                    for sheet in expected.worksheets:
                        live = book.Worksheets(sheet.title)
                        width = sheet.max_column
                        step = max(1, 32000 // width)
                        for start in range(1, sheet.max_row + 1, step):
                            end = min(start + step - 1, sheet.max_row)
                            area = live.Range(live.Cells(start, 1), live.Cells(end, width))
                            values, expressions = area.Value2, area.Formula
                            if start == end and width == 1:
                                values, expressions = ((values,),), ((expressions,),)
                            for i, row in enumerate(sheet.iter_rows(min_row=start, max_row=end, max_col=width)):
                                for j, cell in enumerate(row):
                                    cells += 1
                                    value = cell.value
                                    actual = values[i][j]
                                    if cell.data_type == 'f':
                                        formulas += 1
                                        actual = expressions[i][j]
                                    elif getattr(cell, "is_date", False) and value is not None:
                                        value = to_excel(value, expected.epoch)
                                    if actual != value or (cell.data_type == 's' and expressions[i][j] != value):
                                        raise ValueError(f'{path.name}:{sheet.title}!R{start+i}C{j+1}: Excel readback mismatch')
                    results.append({'path': str(path.resolve()), 'cells': cells, 'formulas': formulas,
                                    'sheets': expected.sheetnames, 'normal_open': True})
                finally:
                    expected.close()
    return results


def check_excel_layout(path: Path) -> dict:
    path = path.resolve(strict=True)
    if path.suffix.lower() != '.xlsx' or not path.is_file():
        raise ValueError('layout probe requires a local .xlsx workbook')
    import pythoncom
    from win32com.client import DispatchEx

    original = _height_profiles(path)
    with TemporaryDirectory() as directory:
        fitted = Path(directory) / 'fitted.xlsx'
        pythoncom.CoInitialize()
        app = book = None
        try:
            app = DispatchEx('Excel.Application')
            app.Visible = False
            app.DisplayAlerts = False
            app.AutomationSecurity = 3
            book = app.Workbooks.Open(str(path), UpdateLinks=0, ReadOnly=True, AddToMru=False, CorruptLoad=0)
            for sheet in book.Worksheets:
                sheet.UsedRange.Rows.AutoFit()
            book.SaveCopyAs(str(fitted))
        finally:
            try:
                if book is not None:
                    book.Close(False)
            finally:
                try:
                    if app is not None:
                        app.Quit()
                finally:
                    pythoncom.CoUninitialize()
        measured = _height_profiles(fitted)
    if original.keys() != measured.keys():
        raise ValueError('Excel layout probe changed the sheet set')
    sheets = {}
    for sheet, (default, before, has_merges) in original.items():
        fitted_default, after, _ = measured[sheet]
        saturated = [row for row in before if after.get(row, fitted_default) >= 409]
        too_short = [row for row, height in before.items()
                     if height + 1 < after.get(row, fitted_default)]
        sheets[sheet] = {
            'visible_rows_measured': len(before), 'saturated_rows': saturated,
            'underfit_rows': too_short, 'merged_cells_need_manual_check': has_merges,
        }
    return {
        'workbook': str(path), 'engine': 'Microsoft Excel', 'sheets': sheets,
        'no_height_risk': not any(s['saturated_rows'] or s['underfit_rows'] for s in sheets.values()),
        'formal_visual_acceptance': False,
    }
