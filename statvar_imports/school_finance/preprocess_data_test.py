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
"""Unit tests for preprocess_data.py."""

import os
import sys
import tempfile
import unittest

import pandas as pd

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, '../..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from statvar_imports.school_finance import preprocess_data

_PVMAP_PATH = os.path.join(_SCRIPT_DIR, 'school_finance_pvmap.csv')
_RAW_SAMPLE_PATH = os.path.join(_SCRIPT_DIR, 'test_data',
                                'raw_crdc_2017-18_sample.csv')
_SAMPLE_2018_PATH = os.path.join(_SCRIPT_DIR, 'test_data',
                                 'sample_2018_input.csv')


class PreprocessDataTest(unittest.TestCase):
    """Tests preprocessing helpers for CRDC School Finance import."""

    def test_extract_survey_end_year(self):
        self.assertEqual(
            preprocess_data.extract_survey_end_year(
                'crdc_2009-10_school_finance_1.xlsx'), 2010)
        self.assertEqual(
            preprocess_data.extract_survey_end_year(
                'crdc_2011-12_school_finance_2.xlsx'), 2012)
        self.assertEqual(
            preprocess_data.extract_survey_end_year(
                'crdc_2013-14_16_school_expenditures.xlsx'), 2014)
        self.assertEqual(
            preprocess_data.extract_survey_end_year(
                'crdc_2015-16_crdc_2015_16_school_data.csv'), 2016)
        self.assertEqual(
            preprocess_data.extract_survey_end_year(
                'crdc_2017-18_school_expenditures.csv'), 2018)
        self.assertEqual(
            preprocess_data.extract_survey_end_year(
                'crdc_2017-2018_school_expenditures.csv'), 2018)
        with self.assertRaises(ValueError):
            preprocess_data.extract_survey_end_year('unknown_file.csv')

    def test_leaid_schid_preferred_over_corrupted_combokey_and_preserves_charter(
            self):
        df = pd.DataFrame({
            'LEAID': ['100005', '1000005.0', '06CC001', 'bad_id', None],
            'SCHID': ['870', '13.0', '00001', '00001', '00870'],
            'COMBOKEY': [
                '10000500870',
                '1.00001E+11',
                '06CC00100001',
                '999999999999',
                '010000500870',
            ],
            'SCH_FTE_TEACH_WOFED': ['30.72', '13.33', '14.25', '10', '10'],
            'SCH_SAL_TEACH_WOFED': [
                '1556834', '690881.81', '949488.75', '500000', '500000'
            ],
            'UNMAPPED_COL': ['x', 'y', 'z', 'w', 'v'],
        })
        mapped_cols = preprocess_data.load_pv_mapped_columns(_PVMAP_PATH)
        result = preprocess_data.preprocess_dataframe(
            df, 'crdc_2015-16_crdc_2015_16_school_data.csv', mapped_cols)

        self.assertEqual(
            list(result.columns),
            ['ncesid', 'year', 'SCH_FTE_TEACH_WOFED', 'SCH_SAL_TEACH_WOFED'],
        )
        self.assertEqual(
            list(result['ncesid']),
            ['010000500870', '100000500013', '06CC00100001'],
        )
        self.assertEqual(list(result['year']), ['2016', '2016', '2016'])
        self.assertEqual(list(result['SCH_FTE_TEACH_WOFED']),
                         ['30.72', '13.33', '14.25'])

    def test_combokey_fallback_when_leaid_or_schid_missing(self):
        df = pd.DataFrame({
            'COMBOKEY': ['10000500870', '1.00001E+11', '<NA>', '100000500013'],
            'FTE_TEACHERS_FIN': ['29.54', '12.0', '5.0', '13'],
        })
        mapped_cols = preprocess_data.load_pv_mapped_columns(_PVMAP_PATH)
        result = preprocess_data.preprocess_dataframe(
            df, 'crdc_2011-12_school_finance_2.xlsx', mapped_cols)

        self.assertEqual(list(result['ncesid']),
                         ['010000500870', '100000500013'])
        self.assertEqual(list(result['year']), ['2012', '2012'])

    def test_preserves_raw_values_and_normalizes_headers(self):
        df = pd.DataFrame({
            'LEAID': ['0100005', '0100005'],
            'SCHID': ['00870', '00871'],
            'sch_fte_teach_wofed': [' 38.29 ', '-9.00'],
            'SCH_SAL_TEACH_WOFED': ['1782926.22', '‡'],
            'SCH_NPE_WOFED': ['-6.00', '0.00'],
            'DSO_SCH_NPE_WOFED': ['0', '1'],
        })
        mapped_cols = preprocess_data.load_pv_mapped_columns(_PVMAP_PATH)
        result = preprocess_data.preprocess_dataframe(
            df, 'crdc_2017-18_school_expenditures.csv', mapped_cols)

        # Case-insensitive header renamed to canonical PVMap header; unmapped
        # DSO column pruned.
        self.assertEqual(
            list(result.columns),
            [
                'ncesid',
                'year',
                'SCH_FTE_TEACH_WOFED',
                'SCH_SAL_TEACH_WOFED',
                'SCH_NPE_WOFED',
            ],
        )
        # Raw decimals, negative sentinels, and '‡' placeholders are retained
        # for stat_var_processor #Filter handling.
        self.assertEqual(result['SCH_FTE_TEACH_WOFED'].tolist(),
                         ['38.29', '-9.00'])
        self.assertEqual(result['SCH_SAL_TEACH_WOFED'].tolist(),
                         ['1782926.22', '‡'])
        self.assertEqual(result['SCH_NPE_WOFED'].tolist(), ['-6.00', '0.00'])

    def test_preprocess_raw_crdc_fixture(self):
        mapped_cols = preprocess_data.load_pv_mapped_columns(_PVMAP_PATH)
        with tempfile.TemporaryDirectory() as tmp_dir:
            out_path = preprocess_data.process_file(_RAW_SAMPLE_PATH,
                                                    mapped_cols,
                                                    processed_dir=tmp_dir)
            out_df = pd.read_csv(out_path, dtype=str).fillna('')
            with open(out_path, 'r', encoding='utf-8') as actual_f:
                actual_text = actual_f.read()
            with open(_SAMPLE_2018_PATH, 'r', encoding='utf-8') as expected_f:
                expected_text = expected_f.read()

        self.assertEqual(actual_text, expected_text)
        self.assertEqual(
            list(out_df.columns),
            [
                'ncesid',
                'year',
                'SCH_SAL_TOTPERS_WOFED',
                'SCH_FTE_TEACH_WOFED',
                'SCH_SAL_TEACH_WOFED',
                'SCH_NPE_WOFED',
            ],
        )
        self.assertEqual(
            list(out_df['ncesid']),
            [
                '010000500870',
                '100000500013',
                '06CC00100001',
                '010039001764',
                '010001901830',
                '362058000102',
            ],
        )
        self.assertEqual(list(out_df['year']), ['2018'] * 6)
        row_partial = out_df[out_df['ncesid'] == '010039001764'].iloc[0]
        self.assertEqual(row_partial['SCH_SAL_TEACH_WOFED'], '-9.00')
        self.assertEqual(row_partial['SCH_FTE_TEACH_WOFED'], '0.00')
        self.assertEqual(row_partial['SCH_NPE_WOFED'], '0.00')
        row_neg6 = out_df[out_df['ncesid'] == '362058000102'].iloc[0]
        self.assertEqual(row_neg6['SCH_NPE_WOFED'], '-6.00')

    def test_latin1_csv_and_xlsx_end_to_end_processing(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            input_dir = os.path.join(tmp_dir, 'input_files')
            processed_dir = os.path.join(tmp_dir, 'processed_files')
            os.makedirs(input_dir)
            os.makedirs(processed_dir)

            # Stale file that must be removed by preprocess_all_files.
            stale_csv = os.path.join(processed_dir, 'stale_old.csv')
            with open(stale_csv, 'w', encoding='utf-8') as f:
                f.write('old\n')

            # 2015-16 latin-1 CSV with 0xa0 byte and 0x96 byte + corrupted COMBOKEY.
            raw_csv = os.path.join(input_dir,
                                   'crdc_2015-16_crdc_2015_16_school_data.csv')
            csv_bytes = (
                b'LEAID,SCHID,COMBOKEY,SCH_NAME,SCH_FTE_TEACH_WOFED,'
                b'SCH_SAL_TEACH_WOFED,EXTRA_COL\n'
                b'1000005,00013,1.00001E+11,School\xa0Name\x96A,30.72,'
                b'1556834.50,ignored\n'
                b'bad_id,00870,010000500870,School B,10,500000,ignored\n')
            with open(raw_csv, 'wb') as f:
                f.write(csv_bytes)

            # Unrelated non-crdc CSV must be ignored by preprocess_all_files.
            unrelated_csv = os.path.join(input_dir, 'notes.csv')
            with open(unrelated_csv, 'w', encoding='utf-8') as f:
                f.write('unrelated\n')

            # 2013-14 XLSX with SCH_SAL_INSTR_WOFED.
            raw_xlsx = os.path.join(input_dir,
                                    'crdc_2013-14_16_school_expenditures.xlsx')
            pd.DataFrame({
                'LEAID': ['0100005'],
                'SCHID': ['00870'],
                'COMBOKEY': ['010000500870'],
                'SCH_SAL_INSTR_WOFED': ['1441033.2'],
                'SCH_FTE_TEACH_WOFED': ['28.64'],
                'DSO_SCH_FTE_TEACH_WOFED': ['0'],
            }).to_excel(raw_xlsx, index=False)

            written = preprocess_data.preprocess_all_files(
                input_dir=input_dir,
                processed_dir=processed_dir,
                pvmap_path=_PVMAP_PATH,
            )

            self.assertFalse(os.path.exists(stale_csv))
            self.assertFalse(
                os.path.exists(os.path.join(processed_dir, 'notes.csv')))
            self.assertEqual(len(written), 2)

            # Verify raw CSV was not mutated.
            with open(raw_csv, 'rb') as f:
                self.assertEqual(f.read(), csv_bytes)

            out_2015 = pd.read_csv(
                os.path.join(processed_dir,
                             'crdc_2015-16_crdc_2015_16_school_data.csv'),
                dtype=str,
            )
            self.assertEqual(len(out_2015), 1)
            self.assertEqual(out_2015['ncesid'].iloc[0], '100000500013')
            self.assertEqual(out_2015['year'].iloc[0], '2016')
            self.assertEqual(out_2015['SCH_FTE_TEACH_WOFED'].iloc[0], '30.72')
            self.assertEqual(out_2015['SCH_SAL_TEACH_WOFED'].iloc[0],
                             '1556834.50')

            out_2013 = pd.read_csv(
                os.path.join(processed_dir,
                             'crdc_2013-14_16_school_expenditures.csv'),
                dtype=str,
            )
            self.assertEqual(
                list(out_2013.columns),
                [
                    'ncesid',
                    'year',
                    'SCH_SAL_INSTR_WOFED',
                    'SCH_FTE_TEACH_WOFED',
                ],
            )
            self.assertEqual(out_2013['year'].iloc[0], '2014')
            self.assertEqual(out_2013['SCH_SAL_INSTR_WOFED'].iloc[0],
                             '1441033.2')

    def test_preprocess_all_files_fails_fast_on_empty_dir_or_empty_file(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            input_dir = os.path.join(tmp_dir, 'input_files')
            processed_dir = os.path.join(tmp_dir, 'processed')
            os.makedirs(input_dir)
            with self.assertRaises(FileNotFoundError):
                preprocess_data.preprocess_all_files(
                    input_dir=input_dir,
                    processed_dir=processed_dir,
                    pvmap_path=_PVMAP_PATH,
                )

            # One valid file + one file with no valid IDs must fail fast.
            valid_csv = os.path.join(input_dir, 'crdc_2015-16_school_data.csv')
            pd.DataFrame({
                'LEAID': ['0100005'],
                'SCHID': ['00870'],
                'SCH_FTE_TEACH_WOFED': ['30.72'],
            }).to_csv(valid_csv, index=False)

            all_invalid = os.path.join(input_dir,
                                       'crdc_2017-18_school_expenditures.csv')
            pd.DataFrame({
                'LEAID': ['bad_id'],
                'SCHID': ['00870'],
                'SCH_FTE_TEACH_WOFED': ['38.29'],
            }).to_csv(all_invalid, index=False)

            with self.assertRaisesRegex(RuntimeError, 'No valid rows produced'):
                preprocess_data.preprocess_all_files(
                    input_dir=input_dir,
                    processed_dir=processed_dir,
                    pvmap_path=_PVMAP_PATH,
                )


if __name__ == '__main__':
    unittest.main()
