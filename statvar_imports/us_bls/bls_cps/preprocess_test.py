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
"""Unit tests for statvar_imports/us_bls/bls_cps/preprocess.py."""

import csv
import os
import tempfile
import unittest

from statvar_imports.us_bls.bls_cps import preprocess

_TEST_DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                              'test_data')
_SAMPLE_RAW_FILE = os.path.join(_TEST_DATA_DIR, 'sample_ln.data.1.AllData')
_EXPECTED_STAGED_FILE = os.path.join(_TEST_DATA_DIR, 'bls_cps_input.csv')


class PreprocessTest(unittest.TestCase):

    def setUp(self):
        super().setUp()
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)

    def test_preprocess_filters_target_series_and_matches_fixture(self):
        out_path = os.path.join(self.temp_dir.name, 'bls_cps_input.csv')
        counts = preprocess.preprocess_bls_cps(
            raw_file=_SAMPLE_RAW_FILE,
            output_file=out_path,
        )

        self.assertEqual(counts['total_rows'], 18)
        self.assertEqual(counts['matched_rows'], 16)
        self.assertEqual(counts['placeholder_rows'], 4)
        self.assertFalse(os.path.exists(f'{out_path}.tmp'))

        with open(out_path, 'r', encoding='utf-8') as fh:
            rows = list(csv.reader(fh))

        self.assertEqual(rows[0], ['series_id', 'year', 'period', 'value'])
        self.assertEqual(len(rows), 17)
        series_in_output = {row[0] for row in rows[1:]}
        self.assertEqual(series_in_output, set(preprocess.TARGET_SERIES_IDS))
        self.assertIn(['LNS11000000', '2025', 'M10', '-'], rows)
        self.assertIn(['LNS14000000Q', '2025', 'Q04', '-'], rows)

        self.assertTrue(os.path.exists(_EXPECTED_STAGED_FILE))
        with (open(out_path, 'r', encoding='utf-8') as
              actual_fh, open(_EXPECTED_STAGED_FILE, 'r',
                              encoding='utf-8') as expected_fh):
            self.assertEqual(actual_fh.read(), expected_fh.read())

    def test_case_insensitive_headers_series_bom_and_ignores_unrelated_bad_rows(
            self):
        raw_path = os.path.join(self.temp_dir.name, 'mixed_case.tsv')
        out_path = os.path.join(self.temp_dir.name, 'out.csv')
        lines = [
            '\ufeffSERIES_ID\tYear\tPeriod\tValue\tFootnote_Codes',
            'BAD_UNRELATED_SHORT_ROW',
            'lns11000000\t1948\tM01\t60095\t',
            'Lns11000000q\t1948\tQ01\t60231\t',
            'lns12000000\t1948\tM01\t58061\t',
            'lns12000000q\t1948\tQ01\t57977\t',
            'lns13000000\t1948\tM01\t2034\t',
            'lns13000000q\t1948\tQ01\t2254\t',
            'lns14000000\t1948\tM01\t3.4\t',
            'lns14000000q\t1948\tQ01\t3.7\t',
        ]
        with open(raw_path, 'w', encoding='utf-8') as fh:
            fh.write('\n'.join(lines) + '\n')

        counts = preprocess.preprocess_bls_cps(raw_file=raw_path,
                                               output_file=out_path)
        self.assertEqual(counts['matched_rows'], 8)
        with open(out_path, 'r', encoding='utf-8') as fh:
            rows = list(csv.reader(fh))
        self.assertEqual({row[0] for row in rows[1:]},
                         set(preprocess.TARGET_SERIES_IDS))

    def test_missing_raw_file_raises_file_not_found(self):
        missing = os.path.join(self.temp_dir.name, 'does_not_exist.tsv')
        out_path = os.path.join(self.temp_dir.name, 'out.csv')
        with self.assertRaises(FileNotFoundError):
            preprocess.preprocess_bls_cps(raw_file=missing,
                                          output_file=out_path)

    def test_empty_raw_file_raises_and_preserves_existing_output(self):
        empty_raw = os.path.join(self.temp_dir.name, 'empty.tsv')
        out_path = os.path.join(self.temp_dir.name, 'out.csv')
        with open(empty_raw, 'w', encoding='utf-8') as fh:
            fh.write('')
        with open(out_path, 'w', encoding='utf-8') as fh:
            fh.write('existing-staged-data\n')

        with self.assertRaises(ValueError) as ctx:
            preprocess.preprocess_bls_cps(raw_file=empty_raw,
                                          output_file=out_path)

        self.assertIn('is empty', str(ctx.exception))
        with open(out_path, 'r', encoding='utf-8') as fh:
            self.assertEqual(fh.read(), 'existing-staged-data\n')
        self.assertFalse(os.path.exists(f'{out_path}.tmp'))

    def test_missing_target_series_fails_fast_without_writing_output(self):
        partial_raw = os.path.join(self.temp_dir.name, 'partial.tsv')
        out_path = os.path.join(self.temp_dir.name, 'out.csv')
        with open(partial_raw, 'w', encoding='utf-8') as fh:
            fh.write('series_id\tyear\tperiod\tvalue\tfootnote_codes\n')
            fh.write('LNS11000000\t1948\tM01\t60095\t\n')

        with self.assertRaises(ValueError) as ctx:
            preprocess.preprocess_bls_cps(raw_file=partial_raw,
                                          output_file=out_path)

        self.assertIn('missing expected target series', str(ctx.exception))
        self.assertFalse(os.path.exists(out_path))
        self.assertFalse(os.path.exists(f'{out_path}.tmp'))

    def test_missing_required_column_raises_value_error(self):
        bad_raw = os.path.join(self.temp_dir.name, 'bad_header.tsv')
        out_path = os.path.join(self.temp_dir.name, 'out.csv')
        with open(bad_raw, 'w', encoding='utf-8') as fh:
            fh.write('series_id\tyear\tperiod\n')
            fh.write('LNS11000000\t1948\tM01\n')

        with self.assertRaises(ValueError) as ctx:
            preprocess.preprocess_bls_cps(raw_file=bad_raw,
                                          output_file=out_path)

        self.assertIn("missing required TSV columns ['value']",
                      str(ctx.exception))

    def test_malformed_target_row_raises_value_error(self):
        bad_raw = os.path.join(self.temp_dir.name, 'short_row.tsv')
        out_path = os.path.join(self.temp_dir.name, 'out.csv')
        with open(bad_raw, 'w', encoding='utf-8') as fh:
            fh.write('series_id\tyear\tperiod\tvalue\n')
            fh.write('LNS11000000\t1948\n')

        with self.assertRaises(ValueError) as ctx:
            preprocess.preprocess_bls_cps(raw_file=bad_raw,
                                          output_file=out_path)

        self.assertIn('Malformed TSV row', str(ctx.exception))


if __name__ == '__main__':
    unittest.main()
