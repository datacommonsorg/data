# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Unit tests for diff_headers.py."""

import gzip
import importlib.util
from pathlib import Path
import tempfile
import unittest
import zipfile

_MODULE_PATH = Path(__file__).with_name('diff_headers.py')
_SPEC = importlib.util.spec_from_file_location('diff_headers', _MODULE_PATH)
diff_headers = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(diff_headers)


class DiffHeadersTest(unittest.TestCase):

    def test_csv_diff_detects_added_removed_and_renamed(self):
        with tempfile.TemporaryDirectory() as tmp:
            old_p = Path(tmp) / 'old.csv'
            new_p = Path(tmp) / 'new.csv'
            old_p.write_text('\ufeffState,Total_LEP,Year\nCA,10,2023\n',
                             encoding='utf-8')
            new_p.write_text('state,Total_EL,Year,Region\nCA,12,2024,W\n',
                             encoding='utf-8')

            old_cols, _ = diff_headers.read_headers(str(old_p))
            new_cols, _ = diff_headers.read_headers(str(new_p))
            res = diff_headers.diff_header_lists(old_cols, new_cols)
            self.assertFalse(res['header_match'])
            self.assertEqual(res['removed'], ['State', 'Total_LEP'])
            self.assertEqual(res['added'], ['state', 'Total_EL', 'Region'])
            self.assertEqual(res['renamed_candidates'], [{
                'old': 'State',
                'new': 'state'
            }])

    def test_zip_and_gz_and_header_row(self):
        with tempfile.TemporaryDirectory() as tmp:
            zip_p = Path(tmp) / 'bundle.zip'
            with zipfile.ZipFile(zip_p, 'w') as zf:
                zf.writestr('notes.txt', 'ignore')
                zf.writestr('data.csv', 'Title Row\nColA,ColB\n1,2\n')
            cols, member = diff_headers.read_headers(str(zip_p), header_row=2)
            self.assertEqual(member, 'data.csv')
            self.assertEqual(cols, ['ColA', 'ColB'])

            gz_p = Path(tmp) / 'data.tsv.gz'
            gz_p.write_bytes(gzip.compress(b'A\tB\tC\n1\t2\t3\n'))
            gcols, _ = diff_headers.read_headers(str(gz_p))
            self.assertEqual(gcols, ['A', 'B', 'C'])

    def test_minimal_xlsx_headers(self):
        with tempfile.TemporaryDirectory() as tmp:
            xlsx_p = Path(tmp) / 'book.xlsx'
            with zipfile.ZipFile(xlsx_p, 'w') as zf:
                zf.writestr(
                    'xl/sharedStrings.xml',
                    '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                    '<si><t>County</t></si><si><t>Rate</t></si></sst>',
                )
                zf.writestr(
                    'xl/worksheets/sheet1.xml',
                    '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                    '<sheetData><row r="1"><c r="A1" t="s"><v>0</v></c>'
                    '<c r="B1" t="s"><v>1</v></c></row></sheetData></worksheet>',
                )
            cols, _ = diff_headers.read_headers(str(xlsx_p))
            self.assertEqual(cols, ['County', 'Rate'])

    def test_xlsx_without_r_attributes(self):
        with tempfile.TemporaryDirectory() as tmp:
            xlsx_p = Path(tmp) / 'no_r.xlsx'
            with zipfile.ZipFile(xlsx_p, 'w') as zf:
                zf.writestr(
                    'xl/worksheets/sheet1.xml',
                    '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                    '<sheetData>'
                    '<row><c t="inlineStr"><is><t>Title</t></is></c></row>'
                    '<row><c t="inlineStr"><is><t>ColA</t></is></c>'
                    '<c t="inlineStr"><is><t>ColB</t></is></c>'
                    '<c r="D2" t="inlineStr"><is><t>ColD</t></is></c>'
                    '<c t="inlineStr"><is><t>ColE</t></is></c></row>'
                    '</sheetData></worksheet>',
                )
            cols, _ = diff_headers.read_headers(str(xlsx_p), header_row=2)
            self.assertEqual(cols, ['ColA', 'ColB', '', 'ColD', 'ColE'])

    def test_rejects_legacy_xls(self):
        with self.assertRaises(ValueError):
            diff_headers.read_headers('report.xls')
        with self.assertRaises(ValueError):
            diff_headers.read_headers('https://example.org/report.XLS?v=1')


if __name__ == '__main__':
    unittest.main()
