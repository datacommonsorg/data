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
"""Hermetic unit tests for preprocess_statelevel.py."""

import csv
import os
import sys
import tempfile
import unittest
from unittest import mock

_REPO_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), '..', '..', '..', '..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from statvar_imports.us_urban_school.sat_act_participation.state import preprocess_statelevel

_PREFIXES = ('SCH_SATACT_AM', 'SCH_SATACT_AS', 'SCH_SATACT_HI', 'SCH_SATACT_BL',
             'SCH_SATACT_WH', 'SCH_SATACT_HP', 'SCH_SATACT_TR',
             'SCH_SATACT_IDEA')


def _crdc_headers(el_prefix='SCH_SATACT_EL', with_x=False):
    suffixes = ('M', 'F', 'X') if with_x else ('M', 'F')
    cols = ['LEA_STATE'] + [f'TOT_SATACT_{s}' for s in suffixes]
    for pref in (*_PREFIXES, el_prefix):
        cols.extend(f'{pref}_{s}' for s in suffixes)
    return cols


def _write_csv(path: str, headers: list, rows: list) -> None:
    with open(path, 'w', encoding='utf-8', newline='') as fp:
        writer = csv.writer(fp)
        writer.writerow(headers)
        writer.writerows(rows)


class PreprocessStateLevelTest(unittest.TestCase):

    def test_state_map_has_50_states_and_dc(self):
        self.assertEqual(len(preprocess_statelevel.STATE_ABBR_TO_NAME), 51)
        self.assertEqual(preprocess_statelevel.STATE_ABBR_TO_NAME['DC'],
                         'District of Columbia')
        for excluded in ('PR', 'GU', 'US'):
            self.assertNotIn(excluded, preprocess_statelevel.STATE_ABBR_TO_NAME)

    def test_parse_non_negative_int_and_format_percentage(self):
        for bad in ('-3', '-5', '-6', '-9', '-10', '-11', '', 'NA', 'nan',
                    'inf', '²', '٣', '١٢', '15.5', None):
            self.assertEqual(preprocess_statelevel.parse_non_negative_int(bad),
                             0)
        self.assertEqual(preprocess_statelevel.parse_non_negative_int('0'), 0)
        self.assertEqual(preprocess_statelevel.parse_non_negative_int('42'), 42)
        self.assertEqual(preprocess_statelevel.parse_non_negative_int(42), 42)
        self.assertEqual(preprocess_statelevel.parse_non_negative_int('15.0'),
                         15)

        self.assertEqual(preprocess_statelevel.format_percentage(50, 200), '25')
        self.assertEqual(preprocess_statelevel.format_percentage(1, 3),
                         '33.3333')
        self.assertEqual(preprocess_statelevel.format_percentage(0, 100), '0')
        self.assertEqual(preprocess_statelevel.format_percentage(10, 0), '')

    def test_aggregate_2023_24_schema_with_x_sentinels_and_pr_rollup(self):
        headers = _crdc_headers(el_prefix='SCH_SATACT_EL', with_x=True)
        # AL school 1: 10M+20F (X=-10); WH=6M,10F. AL school 2: sentinels only.
        # PR school: 5M+5F (national rollup only). DC school: 4M+6F+2X.
        rows = [
            [
                'AL', 10, 20, -10, 1, 2, -10, 0, 1, -10, 2, 3, -10, 1, 4, -10,
                6, 10, -10, 0, 0, -10, 0, 0, -10, 2, 3, -10, 1, 1, -10
            ],
            ['AL'] + [-9] * 29 + [-5],
            [
                'PR', 5, 5, -10, 0, 0, -10, 0, 0, -10, 5, 5, -10, 0, 0, -10, 0,
                0, -10, 0, 0, -10, 0, 0, -10, 1, 0, -10, 4, 4, -10
            ],
            [
                'DC', 4, 6, 2, 0, 0, 0, 1, 1, 0, 1, 1, 1, 1, 2, 0, 1, 2, 1, 0,
                0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0
            ],
        ]
        with tempfile.TemporaryDirectory() as tmp_dir:
            raw = os.path.join(tmp_dir, '2024_crdc_sat_act_school.csv')
            out = os.path.join(tmp_dir, '2024_sat_act_participation.csv')
            _write_csv(raw, headers, rows)
            with mock.patch.object(preprocess_statelevel.log_util,
                                   'log_struct'):
                summary = preprocess_statelevel.aggregate_crdc_school_csv(
                    raw, '2024', out)

            self.assertEqual(summary, {
                'school_rows': 4,
                'national_total': 52,
                'places_written': 52,
            })
            with open(out, 'r', encoding='utf-8') as fp:
                out_rows = list(csv.reader(fp))
            self.assertEqual(len(out_rows), 158)
            by_key = {(r[2], r[3]): r for r in out_rows[2:]}

            usa = by_key[(preprocess_statelevel.NATIONAL_PLACE_LABEL,
                          'Number and percentage of public school students')]
            self.assertEqual(usa[:5], [
                '2024',
                'DataCommonsAggregate',
                preprocess_statelevel.NATIONAL_PLACE_LABEL,
                'Number and percentage of public school students',
                '52',
            ])
            self.assertEqual((usa[13], usa[14]), ('20', '38.4615'))

            al_male = by_key[(
                'Alabama',
                'Number and percentage of public school male students')]
            self.assertEqual((al_male[4], al_male[13], al_male[14]),
                             ('10', '6', '60'))

            ak = by_key[('Alaska',
                         'Number and percentage of public school students')]
            self.assertEqual((ak[4], ak[6]), ('0', ''))

    def test_aggregate_legacy_lep_whitespace_headers_and_latin1(self):
        headers = [' LEA_STATE ', 'SCH_NAME', ''] + [
            f' {h} ' if i in (0, 1, 10, 11) else h for i, h in enumerate(
                _crdc_headers(el_prefix='SCH_SATACT_LEP')[1:])
        ]
        header_line = ','.join(headers).encode('ascii') + b'\n'
        row_pr = (b'PR,"Escuel\xe1 P\xfablica",unused,12,8,'
                  b'0,0,0,0,12,8,0,0,0,0,0,0,0,0,0,0,4,6\n')
        row_ny = (b'NY,Midtown High,unused,30,20,'
                  b'0,0,0,0,0,0,0,0,15,10,0,0,0,0,0,0,5,5\n')
        with tempfile.TemporaryDirectory() as tmp_dir:
            raw = os.path.join(tmp_dir, '2022_crdc_sat_act_school.csv')
            out = os.path.join(tmp_dir, '2022_sat_act_participation.csv')
            with open(raw, 'wb') as fp:
                fp.write(header_line + row_pr + row_ny)
            with mock.patch.object(preprocess_statelevel.log_util,
                                   'log_struct'):
                summary = preprocess_statelevel.aggregate_crdc_school_csv(
                    raw, '2022', out)
            self.assertEqual(summary['national_total'], 70)
            with open(out, 'r', encoding='utf-8') as fp:
                by_key = {(r[2], r[3]): r for r in list(csv.reader(fp))[2:]}
            ny = by_key[('New York',
                         'Number and percentage of public school students')]
            self.assertEqual((ny[4], ny[13], ny[14], ny[-2], ny[-1]),
                             ('50', '25', '50', '10', '20'))

            # Bare relative output filename (no parent directory) must succeed.
            orig_cwd = os.getcwd()
            try:
                os.chdir(tmp_dir)
                with mock.patch.object(preprocess_statelevel.log_util,
                                       'log_struct'):
                    preprocess_statelevel.aggregate_crdc_school_csv(
                        raw, '2022', 'bare_output.csv')
                self.assertTrue(
                    os.path.isfile(os.path.join(tmp_dir, 'bare_output.csv')))
            finally:
                os.chdir(orig_cwd)

    def test_error_cases(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            raw = os.path.join(tmp_dir, '2024_crdc_sat_act_school.csv')
            _write_csv(raw, ['LEA_STATE', 'TOT_SATACT_M'], [['AL', 10]])
            with self.assertRaisesRegex(RuntimeError,
                                        'missing required columns'):
                preprocess_statelevel.aggregate_crdc_school_csv(
                    raw, '2024', os.path.join(tmp_dir, 'out.csv'))
            with self.assertRaisesRegex(RuntimeError,
                                        'No raw CRDC SAT/ACT CSVs'):
                preprocess_statelevel.preprocess_all(
                    input_dir=os.path.join(tmp_dir, 'empty'),
                    output_dir=os.path.join(tmp_dir, 'staged'))


if __name__ == '__main__':
    unittest.main()
