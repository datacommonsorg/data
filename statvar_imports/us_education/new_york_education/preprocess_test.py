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
"""Unit tests for NewYork_Education preprocess.py."""

import csv
import os
import tempfile
import unittest

import openpyxl

from statvar_imports.us_education.new_york_education import preprocess


def _write_xlsx(path, sheets):
    wb = openpyxl.Workbook()
    first = True
    for name, rows in sheets.items():
        ws = wb.active if first else wb.create_sheet(title=name)
        ws.title = name
        first = False
        for row in rows:
            ws.append(row)
    wb.save(path)


class PreprocessTest(unittest.TestCase):

    def test_extract_and_merge_keeps_source_xlsx_and_merges_infohub(self):
        header = ['DBN', 'School Name', 'Grade', 'Year', 'Category', 'Number']
        with tempfile.TemporaryDirectory() as tmp:
            src_dir = os.path.join(tmp, 'source')
            work_dir = os.path.join(tmp, 'work')
            os.makedirs(src_dir)
            os.makedirs(work_dir)
            frozen_xlsx = os.path.join(
                src_dir, 'school-ela-results-2013-2023-(public).xlsx')
            infohub_xlsx = os.path.join(src_dir,
                                        'school-ela-results-public.xlsx')
            _write_xlsx(
                frozen_xlsx,
                {
                    'NOTES': [['ignore me']],
                    'Gender': [
                        header,
                        ['01M015', 'PS 15', 3, 2023, 'Female', 10],
                        ['03M250', 'Closed Sch', 3, 2023, 'Female', 8],
                    ],
                },
            )
            _write_xlsx(
                infohub_xlsx,
                {
                    'NOTES': [['ignore me']],
                    'ELA - Gender': [
                        header,
                        ['01M015', 'PS 15', 3, 2023, 'Female', 99],
                        ['03M610', 'Backfill Sch', 3, 2022, 'Female', 5],
                        ['01M015', 'PS 15', 3, 2026, 'Female', 12],
                    ],
                },
            )

            preprocess.extract_sheets_from_xlsx(src_dir, work_dir)

            # Original XLSX files in source_dir must remain untouched.
            self.assertTrue(os.path.isfile(frozen_xlsx))
            self.assertTrue(os.path.isfile(infohub_xlsx))

            merged_path = os.path.join(
                work_dir, 'school-ela-results-2013-2023-(public)_Gender.csv')
            self.assertTrue(os.path.isfile(merged_path))
            self.assertFalse(
                os.path.isfile(
                    os.path.join(work_dir,
                                 'school-ela-results-public_Gender.csv')))
            with open(merged_path, 'r', encoding='utf-8') as f:
                rows = list(csv.reader(f))
            self.assertEqual(len(rows), 5)
            by_key = {(r[0], r[3], r[4]): r[5] for r in rows[1:]}
            self.assertEqual(by_key[('01M015', '2023', 'Female')], '10')
            self.assertEqual(by_key[('03M250', '2023', 'Female')], '8')
            self.assertEqual(by_key[('03M610', '2022', 'Female')], '5')
            self.assertEqual(by_key[('01M015', '2026', 'Female')], '12')

    def test_process_and_save_data_dedup_includes_category_and_clears_s(self):
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = os.path.join(tmp, 'school.csv')
            with open(csv_path, 'w', newline='', encoding='utf-8') as f:
                w = csv.writer(f)
                w.writerow([
                    'DBN', 'School Name', 'Grade', 'Year', 'Category',
                    'Number Tested', 'Mean Scale Score'
                ])
                w.writerow(
                    ['01M015', 'PS 15', '3', '2026', 'Female', '12', 's'])
                w.writerow(
                    ['01M015', 'PS 15', '3', '2026', 'Male', '14', '452'])
                w.writerow(
                    ['01M015', 'PS 15', '3', '2026', 'Female', '99', '999'])

            preprocess.process_and_save_data([csv_path])

            with open(csv_path, 'r', encoding='utf-8') as f:
                rows = list(csv.reader(f))
            self.assertEqual(len(rows), 3)
            self.assertEqual(rows[1][4], 'Female')
            self.assertEqual(rows[1][6], '')
            self.assertEqual(rows[2][4], 'Male')

    def test_merge_raises_on_incomplete_pair(self):
        with tempfile.TemporaryDirectory() as tmp:
            frozen_only = os.path.join(
                tmp, 'school-ela-results-2013-2023-(public)_Gender.csv')
            with open(frozen_only, 'w', encoding='utf-8') as f:
                f.write('DBN,Grade,Year,Category\n01M015,3,2023,Female\n')
            with self.assertRaisesRegex(RuntimeError,
                                        'Incomplete frozen/InfoHub pair'):
                preprocess.merge_frozen_and_infohub(tmp)

        with tempfile.TemporaryDirectory() as tmp:
            infohub_only = os.path.join(tmp,
                                        'school-math-results-public_SWD.csv')
            with open(infohub_only, 'w', encoding='utf-8') as f:
                f.write('DBN,Grade,Year,Category\n01M015,3,2026,SWD\n')
            with self.assertRaisesRegex(RuntimeError,
                                        'Incomplete frozen/InfoHub pair'):
                preprocess.merge_frozen_and_infohub(tmp)

    def test_verify_expected_xlsx_outputs(self):
        expected = (preprocess._EXPECTED_MERGED_CSVS +
                    preprocess._EXPECTED_STANDALONE_INFOHUB_CSVS)
        self.assertEqual(len(expected), 12)

        with tempfile.TemporaryDirectory() as tmp:
            for name in expected:
                with open(os.path.join(tmp, name), 'w', encoding='utf-8') as f:
                    f.write('DBN,Year\n')
            preprocess.verify_expected_xlsx_outputs(tmp)

            os.remove(os.path.join(tmp,
                                   'borough-ela-results-public_Gender.csv'))
            with self.assertRaisesRegex(
                    RuntimeError, 'borough-ela-results-public_Gender.csv'):
                preprocess.verify_expected_xlsx_outputs(tmp)


if __name__ == '__main__':
    unittest.main()
