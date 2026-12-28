# Copyright 2021 Google LLC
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
"""Tests for Hate Crime Table 3."""

import csv
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

import pandas as pd

from . import preprocess

_SCRIPT_PATH = os.path.dirname(os.path.abspath(__file__))
sys.path.append(os.path.join(_SCRIPT_PATH, '..'))  # for utils

import utils

_YEAR_INDEX = 0

_OUTPUT_COLUMNS = ('Year', 'StatVar', 'Quantity')


class HateCrimeTable3Test(unittest.TestCase):

    def test_csv(self):
        csv_files = []
        test_config = {
            'type': 'xls',
            'path': 'testdata/2018.xls',
            'args': {
                'header': 5,
                'skipfooter': 3,
                'usecols': list(range(0, 14))
            }
        }
        with tempfile.TemporaryDirectory() as tmp_dir:
            xls_file_path = os.path.join(_SCRIPT_PATH, test_config['path'])
            csv_file_path = os.path.join(tmp_dir, '2018.csv')

            read_file = pd.read_excel(xls_file_path, **test_config['args'])
            with open(os.path.join(_SCRIPT_PATH, '..', 'table_config.json'),
                      'r',
                      encoding='utf-8') as f:
                table_config = json.load(f)
            with mock.patch.object(preprocess, '_YEARWISE_CONFIG',
                                   table_config):
                read_file = preprocess._clean_dataframe(read_file, '2018', '3')
            read_file.insert(_YEAR_INDEX, 'Year', '2018')
            read_file.to_csv(csv_file_path, header=True)
            csv_files.append(csv_file_path)

            config_path = os.path.join(_SCRIPT_PATH, 'config.json')
            with open(config_path, 'r', encoding='utf-8') as f:
                config = json.load(f)

            cleaned_csv_path = os.path.join(tmp_dir, 'cleaned.csv')
            utils.create_csv_mcf(csv_files, cleaned_csv_path, config,
                                 _OUTPUT_COLUMNS, preprocess._write_output_csv)

            with open(cleaned_csv_path, 'r', encoding='utf-8') as f_result:
                test_result = f_result.read()
                expected_csv_path = os.path.join(_SCRIPT_PATH, 'testdata',
                                                 'expected.csv')
                with open(expected_csv_path, 'r',
                          encoding='utf-8') as f_expected:
                    expected_result = f_expected.read()
                self.assertEqual(test_result, expected_result)

    def test_blank_cell_skipped_and_integers_preserved(self):
        """Blank/NaN cells are omitted and sibling integer counts stay integral."""
        df = pd.DataFrame({
            'offense type': [
                'Total',
                'Murder and nonnegligent manslaughter',
                'Rape',
            ],
            'total offenses': [13683, 7, 21],
            'white': [5534, 5, 10],
            'unknown offender': [3820.0, float('nan'), 2.0],
        })
        cleaned = preprocess._clean_dataframe(df, '2024', '3')
        self.assertEqual(str(cleaned['unknown offender'].dtype), 'Int64')

        with tempfile.TemporaryDirectory() as tmp_dir:
            csv_path = os.path.join(tmp_dir, '2024.csv')
            cleaned.insert(_YEAR_INDEX, 'Year', '2024')
            cleaned.to_csv(csv_path, header=True)

            with open(os.path.join(_SCRIPT_PATH, 'config.json'),
                      'r',
                      encoding='utf-8') as f:
                config = json.load(f)

            out_path = os.path.join(tmp_dir, 'cleaned.csv')
            utils.create_csv_mcf([csv_path], out_path, config, _OUTPUT_COLUMNS,
                                 preprocess._write_output_csv)

            with open(out_path, 'r', encoding='utf-8') as f:
                rows = list(csv.DictReader(f))

            by_sv = {r['StatVar']: r['Quantity'] for r in rows}
            # Blank/NaN cell must not emit an empty-Quantity row.
            self.assertNotIn(
                'Offense_Count_CriminalIncidents_MurderAndNonNegligentManslaughter_IsHateCrime_UnknownOffender',
                by_sv,
            )
            # Sibling cells in the same column must be formatted as integers.
            self.assertEqual(
                by_sv[
                    'Offense_Count_CriminalIncidents_IsHateCrime_UnknownOffender'],
                '3820',
            )
            self.assertEqual(
                by_sv[
                    'Offense_Count_CriminalIncidents_ForcibleRape_IsHateCrime_UnknownOffender'],
                '2',
            )
            self.assertTrue(all(r['Quantity'].strip() != '' for r in rows))
