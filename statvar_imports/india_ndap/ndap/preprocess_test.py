# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Hermetic unit tests for preprocess.py."""

import csv
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

import openpyxl

from statvar_imports.india_ndap.ndap import preprocess

SAMPLE_PAGE_1 = """
                       TABLE 7: STATE-WISE LIFE EXPECTANCY
                                                                     (Years)
                           1993-97                1996-2000
State/Union Territory   Male Female Total     Male Female Total
                         2     3      4        11    12    13
Andhra Pradesh         61.2  63.5   62.4      61.1  64.4  62.7
Chhattisgarh             -     -      -         -     -     -
ALL INDIA              60.4  61.8   61.1      61.2  62.7  61.9
                                                                 (Continued)
                                       17
"""

SAMPLE_PAGE_2 = """
                  TABLE 7: STATE-WISE LIFE EXPECTANCY (Concld.)
                                                                     (Years)
                           2019-23                2020-24
State/Union Territory   Male Female Total     Male Female Total
                         80    81    82        84    85    83
Andhra Pradesh         68.5  73.3   70.7      68.8  73.8  71.1
Jammu &
Kashmir                73.4  75.5   74.4      73.8  75.4  74.6
ALL INDIA              68.5  72.5   70.3      68.7  72.8  70.6
-: Not Available.
Notes: 1. Data relating to Bihar...
Source: Sample Registration System (SRS) Abridged Life Tables.
                                       23
"""

SAMPLE_TOC_PAGE = """
                  HANDBOOK OF STATISTICS ON INDIAN STATES 2025-26
                                  CONTENTS
7   State-wise Life Expectancy                                       17
"""


class PeriodParsingTest(unittest.TestCase):
    """Tests 5-year rolling SRS period end-year resolution."""

    def test_parses_two_and_four_digit_end_years_and_rollovers(self):
        self.assertEqual(preprocess.parse_period_end_year('1993-97'), 1997)
        self.assertEqual(preprocess.parse_period_end_year('1996-00'), 2000)
        self.assertEqual(preprocess.parse_period_end_year('1996-2000'), 2000)
        self.assertEqual(preprocess.parse_period_end_year('1999-03'), 2003)
        self.assertEqual(preprocess.parse_period_end_year('2020-24'), 2024)
        self.assertEqual(preprocess.parse_period_end_year('2020-2024'), 2024)
        self.assertEqual(preprocess.parse_period_end_year('2020\u201324'), 2024)

    def test_rejects_invalid_formats_and_non_four_year_spans(self):
        for bad in ('2025-26', '2020-22', '1993-99', '2024', 'abc-de'):
            with self.assertRaises(ValueError, msg=f'Expected error for {bad}'):
                preprocess.parse_period_end_year(bad)


class PdfParsingTest(unittest.TestCase):
    """Tests RBI Table 7 PDF text parsing and error guards."""

    def test_parses_multipage_pdf_and_skips_toc_and_wrapped_state(self):
        records = preprocess.parse_pdf_page_texts(
            [SAMPLE_TOC_PAGE, SAMPLE_PAGE_1, SAMPLE_PAGE_2])
        by_key = {
            (r['State/UT'], r['OBS_Year'], r['Gender']):
                r['Life expectancy in years'] for r in records
        }
        self.assertEqual(by_key[('Andhra Pradesh', 1997, 'Male')], '61.2')
        self.assertEqual(by_key[('Andhra Pradesh', 2000, 'Total')], '62.7')
        self.assertEqual(by_key[('Chhattisgarh', 1997, 'Female')], '')
        self.assertEqual(by_key[('Jammu & Kashmir', 2024, 'Total')], '74.6')
        self.assertEqual(by_key[('ALL INDIA', 2024, 'Female')], '72.8')

    def test_respects_dynamic_gender_column_order(self):
        reordered_page = """
                        TABLE 7: STATE-WISE LIFE EXPECTANCY
                                    2020-24
        State/Union Territory   Total  Female  Male
        Kerala                  75.6    78.7   72.5
        """
        records = preprocess.parse_pdf_page_texts([reordered_page])
        by_gender = {r['Gender']: r['Life expectancy in years'] for r in records}
        self.assertEqual(by_gender, {
            'Total': '75.6',
            'Female': '78.7',
            'Male': '72.5',
        })

    def test_raises_on_duplicate_keys(self):
        with self.assertRaisesRegex(RuntimeError, 'Duplicate entry'):
            preprocess.parse_pdf_page_texts([SAMPLE_PAGE_1, SAMPLE_PAGE_1])

    def test_raises_on_unparseable_data_row(self):
        broken_page = """
                        TABLE 7: STATE-WISE LIFE EXPECTANCY
                                    2020-24
        State/Union Territory   Male  Female  Total
        Kerala                  72.5  78.7
        """
        with self.assertRaisesRegex(RuntimeError, 'Unparseable data row'):
            preprocess.parse_pdf_page_texts([broken_page])

    def test_raises_when_no_life_expectancy_pages_present(self):
        with self.assertRaisesRegex(RuntimeError, 'No State-wise Life'):
            preprocess.parse_pdf_page_texts([SAMPLE_TOC_PAGE])

    def test_extract_pdf_page_texts_with_mocked_pypdf(self):
        fake_page = mock.MagicMock()
        fake_page.extract_text.return_value = SAMPLE_PAGE_1
        fake_reader = mock.MagicMock()
        fake_reader.pages = [fake_page]
        fake_pypdf = mock.MagicMock()
        fake_pypdf.PdfReader.return_value = fake_reader

        with mock.patch.dict(sys.modules, {'pypdf': fake_pypdf}):
            pages = preprocess.extract_pdf_page_texts('/tmp/fake.pdf')

        self.assertEqual(pages, [SAMPLE_PAGE_1])
        fake_page.extract_text.assert_called_once_with(extraction_mode='layout')

    def test_extract_pdf_page_texts_raises_helpful_import_error(self):
        with mock.patch.dict(sys.modules, {'pypdf': None}):
            with self.assertRaisesRegex(ImportError, 'requirements.txt'):
                preprocess.extract_pdf_page_texts('/tmp/fake.pdf')


class ExcelAndPipelineTest(unittest.TestCase):
    """Tests Excel workbook parsing and end-to-end preprocessing."""

    def _create_sample_xlsx(self, path: str) -> None:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = 'T_7(i)'
        ws.append(['TABLE 7: STATE-WISE LIFE EXPECTANCY'])
        ws.append([None, '1996-2000', None, None, '2020-24', None, None])
        ws.append([
            'State/Union Territory', 'Male', 'Female', 'Total', 'Male',
            'Female', 'Total'
        ])
        ws.append([None, 11, 12, 13, 84, 85, 83])
        ws.append(['Andhra Pradesh', 61.1, 64.4, 62.7, 68.8, 73.8, 71.1])
        ws.append(['Telangana', '-', '-', '-', 68.6, 73.7, 71.0])
        ws.append(['ALL INDIA', 61.2, 62.7, 61.9, 68.7, 72.8, 70.6])
        ws.append(['Source: ORGI SRS'])
        wb.save(path)

    def test_parse_excel_file_and_end_to_end_csv_output(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            source_dir = os.path.join(tmpdir, 'source_files')
            input_dir = os.path.join(tmpdir, 'input_files')
            os.makedirs(source_dir)
            xlsx_path = os.path.join(source_dir, 'table7.xlsx')
            self._create_sample_xlsx(xlsx_path)

            config_path = os.path.join(tmpdir, 'config.json')
            with open(config_path, 'w', encoding='utf-8') as f:
                json.dump(
                    {
                        'source_dir': source_dir,
                        'input_dir': input_dir,
                        'output_filename': 'India_LifeExpectancy_input.csv',
                    }, f)

            out_csv = preprocess.preprocess_life_expectancy(
                config_path=config_path)
            self.assertTrue(os.path.isfile(out_csv))

            with open(out_csv, newline='', encoding='utf-8') as f:
                rows = list(csv.DictReader(f))

            self.assertEqual(len(rows), 18)
            by_key = {
                (r['State/UT'], r['OBS_Year'], r['Gender']):
                    r['Life expectancy in years'] for r in rows
            }
            self.assertEqual(by_key[('Andhra Pradesh', '2000', 'Total')],
                             '62.7')
            self.assertEqual(by_key[('Telangana', '2000', 'Male')], '')
            self.assertEqual(by_key[('Telangana', '2024', 'Female')], '73.7')
            self.assertEqual(by_key[('ALL INDIA', '2024', 'Total')], '70.6')

    def test_missing_source_file_raises_file_not_found(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            with self.assertRaises(FileNotFoundError):
                preprocess._discover_source_file(tmpdir)


if __name__ == '__main__':
    unittest.main()
