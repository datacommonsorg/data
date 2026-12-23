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


def _write_crdc_csv(path: str, headers: list, rows: list) -> None:
    with open(path, 'w', encoding='utf-8', newline='') as fp:
        writer = csv.writer(fp)
        writer.writerow(headers)
        writer.writerows(rows)


class PreprocessStateLevelTest(unittest.TestCase):

    def test_parse_non_negative_int_excludes_negative_sentinels(self):
        for sentinel in ('-3', '-5', '-6', '-9', '-10', '-11', '', 'NA', 'nan',
                         'inf', '²', '٣', '١٢', '15.5', None):
            self.assertEqual(
                preprocess_statelevel.parse_non_negative_int(sentinel), 0)
        self.assertEqual(preprocess_statelevel.parse_non_negative_int('0'), 0)
        self.assertEqual(preprocess_statelevel.parse_non_negative_int('42'), 42)
        self.assertEqual(preprocess_statelevel.parse_non_negative_int(42), 42)
        self.assertEqual(preprocess_statelevel.parse_non_negative_int('15.0'),
                         15)

    def test_format_percentage(self):
        self.assertEqual(preprocess_statelevel.format_percentage(50, 200), '25')
        self.assertEqual(preprocess_statelevel.format_percentage(1, 3),
                         '33.3333')
        self.assertEqual(preprocess_statelevel.format_percentage(0, 100), '0')
        self.assertEqual(preprocess_statelevel.format_percentage(10, 0), '')

    def test_aggregate_2023_24_schema_with_x_cols_sentinels_and_pr_rollup(self):
        headers = [
            'LEA_STATE',
            'SCH_JUST',
            'TOT_SATACT_M',
            'TOT_SATACT_F',
            'TOT_SATACT_X',
            'SCH_SATACT_AM_M',
            'SCH_SATACT_AM_F',
            'SCH_SATACT_AM_X',
            'SCH_SATACT_AS_M',
            'SCH_SATACT_AS_F',
            'SCH_SATACT_AS_X',
            'SCH_SATACT_HI_M',
            'SCH_SATACT_HI_F',
            'SCH_SATACT_HI_X',
            'SCH_SATACT_BL_M',
            'SCH_SATACT_BL_F',
            'SCH_SATACT_BL_X',
            'SCH_SATACT_WH_M',
            'SCH_SATACT_WH_F',
            'SCH_SATACT_WH_X',
            'SCH_SATACT_HP_M',
            'SCH_SATACT_HP_F',
            'SCH_SATACT_HP_X',
            'SCH_SATACT_TR_M',
            'SCH_SATACT_TR_F',
            'SCH_SATACT_TR_X',
            'SCH_SATACT_IDEA_M',
            'SCH_SATACT_IDEA_F',
            'SCH_SATACT_IDEA_X',
            'SCH_SATACT_EL_M',
            'SCH_SATACT_EL_F',
            'SCH_SATACT_EL_X',
        ]
        # School 1 in AL: 10 M + 20 F (X=-10 sentinel); WH: 6 M, 10 F
        # School 2 in AL: negative sentinels (-9, -5) that must be ignored
        # School 3 in PR: 5 M + 5 F -> rolls into national only, no PR state row
        # School 4 in DC: 4 M + 6 F + 2 X (tests non-negative X inclusion)
        rows = [
            [
                'AL', 'No', 10, 20, -10, 1, 2, -10, 0, 1, -10, 2, 3, -10, 1, 4,
                -10, 6, 10, -10, 0, 0, -10, 0, 0, -10, 2, 3, -10, 1, 1, -10
            ],
            ['AL', 'Yes'] + [-9] * 29 + [-5],
            [
                'PR', 'No', 5, 5, -10, 0, 0, -10, 0, 0, -10, 5, 5, -10, 0, 0,
                -10, 0, 0, -10, 0, 0, -10, 0, 0, -10, 1, 0, -10, 4, 4, -10
            ],
            [
                'DC', 'No', 4, 6, 2, 0, 0, 0, 1, 1, 0, 1, 1, 1, 1, 2, 0, 1, 2,
                1, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0
            ],
        ]

        with tempfile.TemporaryDirectory() as tmp_dir:
            raw_csv = os.path.join(tmp_dir, '2024_crdc_sat_act_school.csv')
            out_csv = os.path.join(tmp_dir, '2024_sat_act_participation.csv')
            _write_crdc_csv(raw_csv, headers, rows)

            with mock.patch.object(preprocess_statelevel.log_util,
                                   'log_struct'):
                summary = preprocess_statelevel.aggregate_crdc_school_csv(
                    raw_csv, '2024', out_csv)

            self.assertEqual(summary['school_rows'], 4)
            # AL (30) + PR (10) + DC (12) = 52
            self.assertEqual(summary['national_total'], 52)
            self.assertEqual(summary['places_written'], 52)

            with open(out_csv, 'r', encoding='utf-8') as fp:
                out_rows = list(csv.reader(fp))

            # 2 header rows + 3 sex groups * 52 places = 158 rows
            self.assertEqual(len(out_rows), 158)
            self.assertEqual(out_rows[0][:5], [
                'observation_year',
                'measurement_method',
                'State',
                'SexGroup',
                'Total Students',
            ])
            self.assertEqual(out_rows[1][:7],
                             ['', '', '', '', 'Number', 'Number', 'Percent'])

            # Index by (State, SexGroup)
            by_key = {(r[2], r[3]): r for r in out_rows[2:]}
            usa_total = by_key[(
                preprocess_statelevel.NATIONAL_PLACE_LABEL,
                'Number and percentage of public school students',
            )]
            self.assertEqual(usa_total[0], '2024')
            self.assertEqual(usa_total[1], 'DataCommonsAggregate')
            self.assertEqual(usa_total[4], '52')
            # White is 5th subgroup -> indices 5 + 4*2 = 13 (Number), 14 (Pct)
            # AL WH=16 + PR WH=0 + DC WH=4 = 20 -> 20/52 = 38.4615%
            self.assertEqual(usa_total[13], '20')
            self.assertEqual(usa_total[14], '38.4615')

            al_male = by_key[(
                'Alabama',
                'Number and percentage of public school male students',
            )]
            self.assertEqual(al_male[4], '10')
            # AL Male White = 6 -> 60%
            self.assertEqual(al_male[13], '6')
            self.assertEqual(al_male[14], '60')

            # Unpopulated state (Alaska) has 0 total and blank percentage
            ak_total = by_key[(
                'Alaska',
                'Number and percentage of public school students',
            )]
            self.assertEqual(ak_total[4], '0')
            self.assertEqual(ak_total[6], '')

    def test_aggregate_supports_legacy_lep_column_name(self):
        headers = [
            'LEA_STATE',
            'TOT_SATACT_M',
            'TOT_SATACT_F',
            'SCH_SATACT_AM_M',
            'SCH_SATACT_AM_F',
            'SCH_SATACT_AS_M',
            'SCH_SATACT_AS_F',
            'SCH_SATACT_HI_M',
            'SCH_SATACT_HI_F',
            'SCH_SATACT_BL_M',
            'SCH_SATACT_BL_F',
            'SCH_SATACT_WH_M',
            'SCH_SATACT_WH_F',
            'SCH_SATACT_HP_M',
            'SCH_SATACT_HP_F',
            'SCH_SATACT_TR_M',
            'SCH_SATACT_TR_F',
            'SCH_SATACT_IDEA_M',
            'SCH_SATACT_IDEA_F',
            'SCH_SATACT_LEP_M',
            'SCH_SATACT_LEP_F',
        ]
        rows = [['CA', 25, 25] + [0] * 16 + [5, 5]]
        with tempfile.TemporaryDirectory() as tmp_dir:
            raw_csv = os.path.join(tmp_dir, '2022_crdc_sat_act_school.csv')
            out_csv = os.path.join(tmp_dir, '2022_sat_act_participation.csv')
            _write_crdc_csv(raw_csv, headers, rows)
            with mock.patch.object(preprocess_statelevel.log_util,
                                   'log_struct'):
                summary = preprocess_statelevel.aggregate_crdc_school_csv(
                    raw_csv, '2022', out_csv)
            self.assertEqual(summary['national_total'], 50)
            with open(out_csv, 'r', encoding='utf-8') as fp:
                out_rows = list(csv.reader(fp))
            by_key = {(r[2], r[3]): r for r in out_rows[2:]}
            ca_total = by_key[(
                'California',
                'Number and percentage of public school students',
            )]
            # EL is 9th subgroup -> last two columns (-2=Number, -1=Percent)
            self.assertEqual(ca_total[-2], '10')
            self.assertEqual(ca_total[-1], '20')

    def test_aggregate_strips_header_whitespace_and_handles_latin1_bytes(self):
        headers = [
            ' LEA_STATE ',
            'SCH_NAME',
            '',
            ' TOT_SATACT_M ',
            ' TOT_SATACT_F ',
            'SCH_SATACT_AM_M',
            'SCH_SATACT_AM_F',
            'SCH_SATACT_AS_M',
            'SCH_SATACT_AS_F',
            'SCH_SATACT_HI_M',
            'SCH_SATACT_HI_F',
            'SCH_SATACT_BL_M',
            'SCH_SATACT_BL_F',
            ' SCH_SATACT_WH_M ',
            ' SCH_SATACT_WH_F ',
            'SCH_SATACT_HP_M',
            'SCH_SATACT_HP_F',
            'SCH_SATACT_TR_M',
            'SCH_SATACT_TR_F',
            'SCH_SATACT_IDEA_M',
            'SCH_SATACT_IDEA_F',
            'SCH_SATACT_EL_M',
            'SCH_SATACT_EL_F',
        ]
        # Write raw Latin-1 bytes in SCH_NAME plus an empty intermediate column
        # to confirm streaming UTF-8 replacement and header stripping do not
        # shift columns.
        header_line = ','.join(headers).encode('ascii') + b'\n'
        row_line = (b'PR,"Escuel\xe1 P\xfablica",unused,12,8,'
                    b'0,0,0,0,12,8,0,0,0,0,0,0,0,0,0,0,0,0\n')
        row_line_ny = (b'NY,Midtown High,unused,30,20,'
                       b'0,0,0,0,0,0,0,0,15,10,0,0,0,0,0,0,0,0\n')
        with tempfile.TemporaryDirectory() as tmp_dir:
            raw_csv = os.path.join(tmp_dir, '2024_crdc_sat_act_school.csv')
            out_csv = os.path.join(tmp_dir, '2024_sat_act_participation.csv')
            with open(raw_csv, 'wb') as fp:
                fp.write(header_line + row_line + row_line_ny)

            with mock.patch.object(preprocess_statelevel.log_util,
                                   'log_struct'):
                summary = preprocess_statelevel.aggregate_crdc_school_csv(
                    raw_csv, '2024', out_csv)

            self.assertEqual(summary['school_rows'], 2)
            # PR (20) + NY (50) = 70
            self.assertEqual(summary['national_total'], 70)
            with open(out_csv, 'r', encoding='utf-8') as fp:
                out_rows = list(csv.reader(fp))
            by_key = {(r[2], r[3]): r for r in out_rows[2:]}
            ny_total = by_key[(
                'New York',
                'Number and percentage of public school students',
            )]
            self.assertEqual(ny_total[4], '50')
            # White is 5th subgroup -> indices 13 (Number), 14 (Percent)
            self.assertEqual(ny_total[13], '25')
            self.assertEqual(ny_total[14], '50')

    def test_aggregate_raises_on_missing_required_columns(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            raw_csv = os.path.join(tmp_dir, '2024_crdc_sat_act_school.csv')
            _write_crdc_csv(raw_csv, ['LEA_STATE', 'TOT_SATACT_M'],
                            [['AL', 10]])
            with self.assertRaisesRegex(RuntimeError,
                                        'missing required columns'):
                preprocess_statelevel.aggregate_crdc_school_csv(
                    raw_csv, '2024', os.path.join(tmp_dir, 'out.csv'))

    def test_preprocess_all_raises_when_no_raw_csvs(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            with self.assertRaisesRegex(RuntimeError,
                                        'No raw CRDC SAT/ACT school CSVs'):
                preprocess_statelevel.preprocess_all(
                    input_dir=tmp_dir,
                    output_dir=os.path.join(tmp_dir, 'staged'),
                )


if __name__ == '__main__':
    unittest.main()
