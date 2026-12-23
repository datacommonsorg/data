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
"""Unit tests for preprocess.py."""

import csv
import datetime
import os
import tempfile
import unittest

import pandas as pd

from statvar_imports.us_bls.cpi_category import preprocess

_TEST_DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                              'test_data')


def _write_synthetic_xlsx(path: str, rows: list[list], sheet_name: str = 'US'):
    max_cols = max((len(r) for r in rows), default=0)
    padded = [list(r) + [None] * (max_cols - len(r)) for r in rows]
    df = pd.DataFrame(padded)
    with pd.ExcelWriter(path, engine='openpyxl') as writer:
        df.to_excel(writer, sheet_name=sheet_name, index=False, header=False)


class PreprocessTest(unittest.TestCase):

    def setUp(self):
        super().setUp()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)

    def test_format_numeric_value(self):
        self.assertEqual(preprocess.format_numeric_value(336.04000000000002),
                         '336.04')
        self.assertEqual(preprocess.format_numeric_value(3.0), '3')
        self.assertEqual(preprocess.format_numeric_value(-0.0), '0')
        self.assertEqual(preprocess.format_numeric_value('-0.4'), '-0.4')
        self.assertIsNone(preprocess.format_numeric_value('–'))
        self.assertIsNone(preprocess.format_numeric_value('-'))
        self.assertIsNone(preprocess.format_numeric_value(''))
        self.assertIsNone(preprocess.format_numeric_value(float('nan')))
        self.assertIsNone(preprocess.format_numeric_value(float('inf')))
        self.assertIsNone(preprocess.format_numeric_value(float('-inf')))
        for bad_str in ('Infinity', '-Infinity', 'inf', '-inf', 'NaN', '-NaN',
                        'sNaN'):
            self.assertIsNone(preprocess.format_numeric_value(bad_str),
                              f'Expected None for {bad_str!r}')

    def test_parse_real_cpi_u_fixture_fixes_yoy_date(self):
        src = os.path.join(_TEST_DATA_DIR, 'cpi_u_input.xlsx')
        rows = preprocess.parse_excel_file(src, 'cpi-u')
        lookup = {(cat, metric, dt): val for cat, metric, dt, val in rows}

        # Indexes span 2024-01 .. 2025-01.
        self.assertEqual(lookup[('All items', 'Unadjusted indexes', '2024-01')],
                         '308.417')
        self.assertEqual(lookup[('All items', 'Unadjusted indexes', '2025-01')],
                         '317.671')
        # YoY for Jan. 2024- Jan. 2025 MUST be dated 2025-01 (not 2024-12).
        self.assertEqual(
            lookup[('All items', 'Unadjusted percent change YoY', '2025-01')],
            '3')
        self.assertNotIn(
            ('All items', 'Unadjusted percent change YoY', '2024-12'), lookup)
        # MoM dates use range end month.
        self.assertEqual(
            lookup[('All items', 'Unadjusted percent change MoM', '2025-01')],
            '0.7')
        self.assertEqual(
            lookup[('All items', 'Seasonally adjusted percent change MoM',
                    '2025-01')], '0.5')

    def test_parse_real_c_cpi_u_fixture_uses_target_month_not_baseline(self):
        src = os.path.join(_TEST_DATA_DIR, 'c_cpi_u_input.xlsx')
        rows = preprocess.parse_excel_file(src, 'c-cpi-u')
        lookup = {(cat, metric, dt): val for cat, metric, dt, val in rows}

        # Fixture is Feb 2025: Indexes are 2025-01 and 2025-02.
        self.assertEqual(lookup[('All items', 'Unadjusted indexes', '2025-01')],
                         '176.398')
        self.assertEqual(lookup[('All items', 'Unadjusted indexes', '2025-02')],
                         '177.163')
        # YoY (from Feb. 2024 to Feb. 2025) MUST be 2025-02 (previously 2024-02).
        self.assertEqual(
            lookup[('All items', 'Unadjusted percent change YoY', '2025-02')],
            '2.6')
        self.assertNotIn(
            ('All items', 'Unadjusted percent change YoY', '2024-02'), lookup)
        # MoM (from Jan. 2025 to Feb. 2025) MUST be 2025-02 (previously 2025-01).
        self.assertEqual(
            lookup[('All items', 'Unadjusted percent change MoM', '2025-02')],
            '0.4')
        self.assertNotIn(
            ('All items', 'Unadjusted percent change MoM', '2025-01'), lookup)

    def test_dotless_may_and_merged_headers_and_placeholders(self):
        path = os.path.join(self.tmpdir.name, 'cpi-u-202505.xlsx')
        # Simulate legacy merged headers where only the first cell in a group is set,
        # plus dotless "May" and en-dash placeholders.
        rows = [
            ['', 'CPI-U May 2025'],
            ['', '[1982-84=100]'],
            [''],
            [
                'Indent Level', 'Expenditure category',
                'Relative importance Apr. 2025', 'Unadjusted indexes', None,
                'Unadjusted percent change', None,
                'Seasonally adjusted percent change', 'One Month'
            ],
            [
                None, None, None, 'Apr.\n2025', 'May\n2025',
                'May\n2024-\nMay\n2025', 'Apr.\n2025-\nMay\n2025',
                'Apr.\n2025-\nMay\n2025', 'Ignored col'
            ],
            [''],
            [0, 'All items', 100, 320.795, 321.465, 2.4, 0.2, 0.1, 999],
            [1, 'Appliances(5)', 0.5, 100.1, '–', '–', 0.3, '-', 999],
            [
                'Footnotes:', '(1) Note text', None, None, None, None, None,
                None, None
            ],
        ]
        _write_synthetic_xlsx(path, rows)

        parsed = preprocess.parse_excel_file(path, 'cpi-u')
        lookup = {(cat, metric, dt): val for cat, metric, dt, val in parsed}

        self.assertEqual(
            lookup[('All items', 'Unadjusted percent change YoY', '2025-05')],
            '2.4')
        self.assertEqual(
            lookup[('All items', 'Unadjusted percent change MoM', '2025-05')],
            '0.2')
        self.assertEqual(
            lookup[('All items', 'Seasonally adjusted percent change MoM',
                    '2025-05')], '0.1')
        # Footnote markers preserved for cpi-u (they select base-period unit).
        self.assertEqual(
            lookup[('Appliances(5)', 'Unadjusted indexes', '2025-04')], '100.1')
        # Placeholders ('–', '-') are dropped, not converted to 0.
        self.assertNotIn(('Appliances(5)', 'Unadjusted indexes', '2025-05'),
                         lookup)
        self.assertNotIn(
            ('Appliances(5)', 'Unadjusted percent change YoY', '2025-05'),
            lookup)
        # Trailing "One Month" column is ignored.
        self.assertNotIn('999', lookup.values())

    def test_ccpiu_strips_revision_footnotes_and_deduplicates_chronologically(
            self):
        cat_dir = os.path.join(self.tmpdir.name, 'c-cpi-u')
        os.makedirs(cat_dir)

        # Older release (2026-10) has initial estimate for 2026-10 and footnote (1).
        _write_synthetic_xlsx(
            os.path.join(cat_dir, 'c-cpi-u-202610.xlsx'),
            [
                ['', 'Table 1C'],
                ['', '[December 1999=100]'],
                [''],
                [
                    'Indent Level', 'Item and group',
                    'Relative importance 2024', 'Unadjusted indexes', None,
                    'Unadjusted\npercent change to\nOct. 2026 from--', None
                ],
                [
                    None, None, None, 'Sep.\n2026', 'Oct.\n2026', 'Oct.\n2025',
                    'Sep.\n2026'
                ],
                [''],
                [0, 'All items(1)', 100, 186.802, 187.000, '–', 0.2],
            ],
            sheet_name='Sheet0',
        )
        # Newer release (2026-11) revises 2026-10 and adds 2026-11.
        _write_synthetic_xlsx(
            os.path.join(cat_dir, 'c-cpi-u-202611.xlsx'),
            [
                ['', 'Table 1C'],
                ['', '[December 1999=100]'],
                [''],
                [
                    'Indent Level', 'Item and group',
                    'Relative importance 2024', 'Unadjusted indexes', None,
                    'Unadjusted\npercent change to\nNov. 2026 from--', None
                ],
                [
                    None, None, None, 'Oct.\n2026', 'Nov.\n2026', 'Nov.\n2025',
                    'Oct.\n2026'
                ],
                [''],
                [0, 'All items', 100, 187.099, 186.308, 3.5, -0.4],
            ],
            sheet_name='Sheet0',
        )

        out_csv = os.path.join(self.tmpdir.name, 'out', 'c_cpi_u.csv')
        count = preprocess.preprocess_category(cat_dir, out_csv, 'c-cpi-u')
        self.assertEqual(count, 6)

        with open(out_csv, encoding='utf-8') as f:
            rows = list(csv.DictReader(f))
        lookup = {
            (r['Category'], r['Metric'], r['observationDate']): r['Value']
            for r in rows
        }
        # Latest file's revised 2026-10 value wins; footnote (1) stripped cleanly.
        self.assertEqual(lookup[('All items', 'Unadjusted indexes', '2026-10')],
                         '187.099')
        self.assertEqual(lookup[('All items', 'Unadjusted indexes', '2026-11')],
                         '186.308')
        self.assertEqual(
            lookup[('All items', 'Unadjusted percent change YoY', '2026-11')],
            '3.5')
        self.assertEqual(
            lookup[('All items', 'Unadjusted percent change MoM', '2026-11')],
            '-0.4')
        self.assertEqual(
            lookup[('All items', 'Unadjusted percent change MoM', '2026-10')],
            '0.2')

    def test_missing_indent_level_column_2019_layout(self):
        path = os.path.join(self.tmpdir.name, 'cpi-u-201909.xlsx')
        rows = [
            ['CPI-U September 2019'],
            ['[1982-84=100]'],
            [''],
            [
                'Expenditure category', 'Relative importance Aug. 2019',
                'Unadjusted indexes', 'Unadjusted percent change'
            ],
            [None, None, 'Sep.\n2019', 'Sep.\n2018-\nSep.\n2019'],
            [''],
            ['All items', 100, 256.759, 1.7],
            ['Footnotes:', '(1) Note text', None, None],
        ]
        _write_synthetic_xlsx(path, rows)
        parsed = preprocess.parse_excel_file(path, 'cpi-u')
        lookup = {(cat, metric, dt): val for cat, metric, dt, val in parsed}
        self.assertEqual(lookup[('All items', 'Unadjusted indexes', '2019-09')],
                         '256.759')
        self.assertEqual(
            lookup[('All items', 'Unadjusted percent change YoY', '2019-09')],
            '1.7')
        self.assertEqual(len(lookup), 2)

    def test_ccpiu_january_prior_december_year_typo(self):
        path = os.path.join(self.tmpdir.name, 'c-cpi-u-202501.xlsx')
        rows = [
            ['', 'Table 1C'],
            ['', '[December 1999=100]'],
            [''],
            [
                'Indent Level', 'Item and group', 'Relative importance 2023',
                'Unadjusted indexes', None,
                'Unadjusted\npercent change to\nJan. 2025 from--', None
            ],
            # BLS typo: 'Dec. 2025' instead of 'Dec. 2024' in Jan 2025 workbook.
            [
                None, None, None, 'Dec.\n2025', 'Jan.\n2025', 'Jan.\n2024',
                'Dec.\n2025'
            ],
            [''],
            [0, 'All items', 100, 175.273, 176.398, 2.8, 0.6],
        ]
        _write_synthetic_xlsx(path, rows, sheet_name='Sheet0')
        parsed = preprocess.parse_excel_file(path, 'c-cpi-u')
        lookup = {(cat, metric, dt): val for cat, metric, dt, val in parsed}
        self.assertEqual(lookup[('All items', 'Unadjusted indexes', '2024-12')],
                         '175.273')
        self.assertNotIn(('All items', 'Unadjusted indexes', '2025-12'), lookup)
        self.assertEqual(lookup[('All items', 'Unadjusted indexes', '2025-01')],
                         '176.398')
        self.assertEqual(
            lookup[('All items', 'Unadjusted percent change YoY', '2025-01')],
            '2.8')
        self.assertEqual(
            lookup[('All items', 'Unadjusted percent change MoM', '2025-01')],
            '0.6')

    def test_preprocess_category_preserves_workbook_row_order(self):
        cat_dir = os.path.join(self.tmpdir.name, 'cpi-u')
        os.makedirs(cat_dir)
        _write_synthetic_xlsx(
            os.path.join(cat_dir, 'cpi-u-201801.xlsx'),
            [
                ['Title'],
                ['[1982-84=100]'],
                [''],
                [
                    'Indent Level', 'Expenditure category',
                    'Relative importance Dec. 2017', 'Unadjusted indexes'
                ],
                [None, None, None, 'Jan.\n2018'],
                [''],
                # Alphabetically 'furniture' > 'equipment', but workbook order
                # places 'furniture' first and 'equipment' second.
                [4, "Infants' furniture(4)(8)(6)", 0.01, 94.568],
                [4, "Infants' equipment(4)(8)(6)", 0.02, 79.714],
            ],
        )
        out_csv = os.path.join(self.tmpdir.name, 'out', 'cpi_u.csv')
        preprocess.preprocess_category(cat_dir, out_csv, 'cpi-u')
        with open(out_csv, encoding='utf-8') as f:
            categories = [r['Category'] for r in csv.DictReader(f)]
        self.assertEqual(
            categories,
            ["Infants' furniture(4)(8)(6)", "Infants' equipment(4)(8)(6)"],
        )

    def test_float_indent_level_and_datetime_headers(self):
        path = os.path.join(self.tmpdir.name, 'cpi-u-202505.xlsx')
        rows = [
            ['Title'],
            ['[1982-84=100]'],
            [''],
            [
                'Indent Level', 'Expenditure category',
                'Relative importance Apr. 2025', 'Unadjusted indexes', None
            ],
            [
                None, None, None,
                datetime.date(2025, 4, 1),
                pd.Timestamp('2025-05-01')
            ],
            [''],
            # Float indent levels (common when pandas reads numeric Excel cols).
            [0.0, 'All items', 100, 320.795, 321.465],
            [4.0, 'Televisions', 0.1, 1.027, 1.022],
            # Invalid indent values (bool, negative float, NaN, footnote text).
            [True, 'Ignored bool', 0.0, 1.0, 2.0],
            [-1.0, 'Ignored negative', 0.0, 1.0, 2.0],
            [None, 'Footnotes:', None, None, None],
        ]
        _write_synthetic_xlsx(path, rows)
        parsed = preprocess.parse_excel_file(path, 'cpi-u')
        lookup = {(cat, metric, d): val for cat, metric, d, val in parsed}
        self.assertEqual(lookup[('All items', 'Unadjusted indexes', '2025-04')],
                         '320.795')
        self.assertEqual(lookup[('All items', 'Unadjusted indexes', '2025-05')],
                         '321.465')
        self.assertEqual(
            lookup[('Televisions', 'Unadjusted indexes', '2025-05')], '1.022')
        self.assertEqual(len(lookup), 4)
        self.assertEqual(preprocess._normalize_whitespace(pd.NaT), '')

    def test_missing_header_raises_value_error(self):
        bad_path = os.path.join(self.tmpdir.name, 'bad.xlsx')
        _write_synthetic_xlsx(bad_path, [['foo', 'bar'], [1, 2]])
        with self.assertRaises(ValueError):
            preprocess.parse_excel_file(bad_path, 'cpi-u')

    def test_warns_on_unparseable_index_and_unexpected_pct_change_columns(self):
        path = os.path.join(self.tmpdir.name, 'cpi-u-202611.xlsx')
        rows = [
            ['Title'],
            ['[1982-84=100]'],
            [''],
            [
                'Indent Level',
                'Expenditure category',
                'Relative importance Oct. 2026',
                'Unadjusted indexes',
                None,
                'Seasonally adjusted indexes',
                'Unadjusted percent change',
                'Seasonally adjusted percent change',
            ],
            [
                None,
                None,
                None,
                'Nov.\n2026',
                'TBD',
                'Oct. 2026 - Nov. 2026',
                'Sep. 2026 - Nov. 2026',
                'Nov. 2025 - Nov. 2026',
            ],
            [''],
            [0, 'All items', 100, 325.0, 999, 999, 0.5, 2.7],
        ]
        _write_synthetic_xlsx(path, rows)

        with self.assertLogs(level='WARNING') as logs:
            parsed = preprocess.parse_excel_file(path, 'cpi-u')

        self.assertEqual(
            parsed, [('All items', 'Unadjusted indexes', '2026-11', '325')])
        joined = '\n'.join(logs.output)
        self.assertIn('expected 1 month-year, got 0', joined)
        self.assertIn('expected 1 month-year, got 2', joined)
        self.assertIn('month_diff=2', joined)
        self.assertIn('month_diff=12', joined)

    def test_preprocess_category_warns_on_unmapped_and_footnote_drift(self):
        cat_dir = os.path.join(self.tmpdir.name, 'cpi-u')
        os.makedirs(cat_dir)
        _write_synthetic_xlsx(
            os.path.join(cat_dir, 'cpi-u-202611.xlsx'),
            [
                ['Title'],
                ['[1982-84=100]'],
                [''],
                [
                    'Indent Level',
                    'Expenditure category',
                    'Relative importance Oct. 2026',
                    'Unadjusted indexes',
                ],
                [None, None, None, 'Nov.\n2026'],
                [''],
                [0, 'All items', 100, 325.0],
                [4, 'Smartphones(4)(6)(17)', 0.2, 50.0],
                [4, 'Brand new item(5)', 0.1, 100.0],
            ],
        )
        pv_path = os.path.join(self.tmpdir.name, 'cpi_u_pvmap.csv')
        with open(pv_path, 'w', newline='', encoding='utf-8') as f:
            writer = csv.writer(f)
            writer.writerow(['#Key', 'Property1', 'Value1'])
            writer.writerow(['All items', 'consumerGoodsCategory', 'AllItems'])
            writer.writerow([
                'Smartphones(4)(6)(16)', 'consumerGoodsCategory', 'Smartphones'
            ])

        out_csv = os.path.join(self.tmpdir.name, 'out', 'cpi_u.csv')
        with self.assertLogs(level='WARNING') as logs:
            count = preprocess.preprocess_category(cat_dir,
                                                   out_csv,
                                                   'cpi-u',
                                                   pv_map_path=pv_path)

        self.assertEqual(count, 3)
        joined = '\n'.join(logs.output)
        self.assertIn('possible BLS footnote renumbering', joined)
        self.assertIn('Smartphones(4)(6)(17)', joined)
        self.assertIn('not mapped in cpi_u_pvmap.csv', joined)
        self.assertIn('Brand new item(5)', joined)


if __name__ == '__main__':
    unittest.main()
