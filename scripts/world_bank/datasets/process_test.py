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
"""Unit tests for scripts/world_bank/datasets/process.py."""

import csv
import io
import os
import tempfile
import unittest
from unittest import mock

import pandas as pd

from scripts.world_bank.datasets import process


class ProcessTest(unittest.TestCase):

    def setUp(self):
        super().setUp()
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp_dir.cleanup)

    def test_transform_worldbank_excel_matches_csv_output(self):
        excel_path = os.path.join(
            self.tmp_dir.name,
            'API_SP.POP.65UP.FE.IN_DS2_en_excel_v2_11289.xlsx')
        rows = [
            [
                'Data Source', 'World Development Indicators', None, None, None,
                None, None
            ],
            ['Last Updated Date', '2026-12-16', None, None, None, None, None],
            [None, None, None, None, None, None, None],
            [
                'Country Name', 'Country Code', 'Indicator Name',
                'Indicator Code', 1960.0, 1983.0, 2025.0
            ],
            [
                'United States', 'USA', 'Population ages 65 and above, female',
                'SP.POP.65UP.FE.IN', 8809058.0, 16042844.5, None
            ],
            [
                'World', 'WLD', 'Population ages 65 and above, female',
                'SP.POP.65UP.FE.IN', 100.0, None, 200.0
            ],
            [
                'Skipped Aggregate', 'AFE',
                'Population ages 65 and above, female', 'SP.POP.65UP.FE.IN',
                500.0, 600.0, 700.0
            ],
        ]
        with pd.ExcelWriter(excel_path, engine='openpyxl') as writer:
            pd.DataFrame(rows).to_excel(writer,
                                        sheet_name='Data',
                                        index=False,
                                        header=False)

        out_buf = io.StringIO()
        writer = csv.writer(out_buf)
        with (
                mock.patch.object(process, 'DCID_MAP', {'WLD': 'Earth'}),
                mock.patch.object(process, 'IGNORE_DCIDS', {'AFE'}),
                mock.patch.object(process,
                                  'get_unit_by_indicator',
                                  return_value=''),
        ):
            wrote_header = process.transform_worldbank_excel(excel_path,
                                                             writer,
                                                             write_header=True)

        self.assertTrue(wrote_header)
        parsed = list(csv.reader(io.StringIO(out_buf.getvalue())))
        self.assertEqual(
            parsed,
            [
                [
                    'indicatorcode', 'statvar', 'measurementmethod',
                    'observationabout', 'observationdate', 'observationvalue',
                    'unit'
                ],
                [
                    'SP.POP.65UP.FE.IN', 'worldBank/SP_POP_65UP_FE_IN',
                    'WorldBank_WDI_CSV', 'country/USA', '1960', '8809058', ''
                ],
                [
                    'SP.POP.65UP.FE.IN', 'worldBank/SP_POP_65UP_FE_IN',
                    'WorldBank_WDI_CSV', 'country/USA', '1983', '16042844.5', ''
                ],
                [
                    'SP.POP.65UP.FE.IN', 'worldBank/SP_POP_65UP_FE_IN',
                    'WorldBank_WDI_CSV', 'Earth', '1960', '100', ''
                ],
                [
                    'SP.POP.65UP.FE.IN', 'worldBank/SP_POP_65UP_FE_IN',
                    'WorldBank_WDI_CSV', 'Earth', '2025', '200', ''
                ],
            ],
        )

    def test_transform_worldbank_excel_returns_false_when_missing_indicator_col(
            self):
        excel_path = os.path.join(
            self.tmp_dir.name, 'API_SH.DTH.OCVD.ZS_DS2_en_excel_v2_28764.xlsx')
        rows = [
            ['Data Source', 'World Development Indicators', None],
            ['Last Updated Date', '2026-12-16', None],
            [None, None, None],
            ['Country Name', 'Country Code', 1960.0],
        ]
        with pd.ExcelWriter(excel_path, engine='openpyxl') as writer:
            pd.DataFrame(rows).to_excel(writer,
                                        sheet_name='Data',
                                        index=False,
                                        header=False)

        out_buf = io.StringIO()
        writer = csv.writer(out_buf)
        wrote_header = process.transform_worldbank_excel(excel_path,
                                                         writer,
                                                         write_header=True)

        self.assertFalse(wrote_header)
        self.assertEqual(out_buf.getvalue(), '')

    def test_transform_worldbank_csv_writes_expected_rows(self):
        csv_path = os.path.join(self.tmp_dir.name,
                                'API_SP.POP.65UP.MA.IN_DS2_en_csv_v2_1.csv')
        with open(csv_path, 'w', encoding='utf-8') as f:
            f.write('"Data Source","World Development Indicators",\n'
                    '\n'
                    '"Last Updated Date","2026-12-16",\n'
                    '\n'
                    '"Country Name","Country Code","Indicator Name",'
                    '"Indicator Code","1960","2025",\n'
                    '"United States","USA","Population","SP.POP.65UP.MA.IN",'
                    '"7500000","29000000",\n')

        out_buf = io.StringIO()
        writer = csv.writer(out_buf)
        with (
                mock.patch.object(process, 'DCID_MAP', {}),
                mock.patch.object(process, 'IGNORE_DCIDS', set()),
                mock.patch.object(process,
                                  'get_unit_by_indicator',
                                  return_value=''),
        ):
            wrote_header = process.transform_worldbank_csv(csv_path,
                                                           writer,
                                                           write_header=True)

        self.assertTrue(wrote_header)
        parsed = list(csv.reader(io.StringIO(out_buf.getvalue())))
        self.assertEqual(len(parsed), 3)
        self.assertEqual(parsed[1][4], '1960')
        self.assertEqual(parsed[1][5], '7500000')
        self.assertEqual(parsed[2][4], '2025')
        self.assertEqual(parsed[2][5], '29000000')


if __name__ == '__main__':
    unittest.main()
