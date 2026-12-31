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
"""Unit tests for CDC NORS Non-Infectious Diseases preprocessing."""

import csv
import os
import sys
import tempfile
import unittest

_REPO_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from statvar_imports.us_cdc.non_infectious_diseases import preprocess

_HEADER = [
    'Year', 'Month', 'State', 'Primary Mode', 'Etiology',
    'Serotype or Genotype', 'Etiology Status', 'Setting', 'Illnesses',
    'Hospitalizations', 'Info On Hospitalizations', 'Deaths', 'Info On Deaths',
    'Food Vehicle', 'Food Contaminated Ingredient', 'IFSAC Category',
    'Water Exposure', 'Water Type', 'Animal Type'
]


def _write_csv(path: str, rows: list[list[str]]) -> None:
    with open(path, 'w', encoding='utf-8', newline='') as fh:
        writer = csv.writer(fh)
        writer.writerow(_HEADER)
        writer.writerows(rows)


def _read_csv(path: str) -> list[dict[str, str]]:
    with open(path, 'r', encoding='utf-8', newline='') as fh:
        return list(csv.DictReader(fh))


class PreprocessTest(unittest.TestCase):
    """Tests zero-filling, comma stripping, and 3-level partitioning."""

    def test_preprocess_partitions_levels_and_preserves_raw_file(self):
        sample_rows = [
            # Single etiology with thousands comma and blank Hospitalizations/Deaths
            [
                '1971', '7', 'California', 'Water', 'Copper', '', 'Confirmed',
                'Restaurant', '3,500', '', '', '', '', '', '', '', '', '', ''
            ],
            # Multi-etiology row: kept in transmission_mode only
            [
                '2016', '2', 'Texas', 'Food', 'Norovirus;Salmonella enterica',
                '', 'Confirmed;Suspected', 'Restaurant', '25', '2', '25', '0',
                '25', '', '', '', '', '', ''
            ],
            # Blank etiology row: kept in transmission_mode only
            [
                '2020', '5', 'Republic of Palau', 'Person-to-person', '', '',
                '', 'School', '10', '0', '10', '', '', '', '', '', '', '', ''
            ],
            # Single etiology with blank Etiology Status: kept in transmission_mode & etiology
            [
                '2023', '12', 'Florida', 'Animal contact',
                'Salmonella enterica', '', '', 'Farm', '8', '1', '8', '0', '8',
                '', '', '', '', '', ''
            ],
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            raw_csv = os.path.join(tmpdir, 'export.csv')
            staged_dir = os.path.join(tmpdir, 'staged')
            _write_csv(raw_csv, sample_rows)
            with open(raw_csv, 'rb') as fh:
                raw_bytes_before = fh.read()

            stats = preprocess.preprocess_nors_csv(raw_csv, staged_dir)

            with open(raw_csv, 'rb') as fh:
                self.assertEqual(fh.read(), raw_bytes_before)

            self.assertEqual(stats['transmission_mode_rows'], 4)
            self.assertEqual(stats['etiology_rows'], 2)
            self.assertEqual(stats['etiology_status_rows'], 1)
            self.assertEqual(stats['blank_etiology_rows'], 1)
            self.assertEqual(stats['multi_etiology_rows'], 1)

            tm_rows = _read_csv(
                os.path.join(staged_dir, 'nors_transmission_mode.csv'))
            et_rows = _read_csv(os.path.join(staged_dir, 'nors_etiology.csv'))
            es_rows = _read_csv(
                os.path.join(staged_dir, 'nors_etiology_status.csv'))

            self.assertEqual(len(tm_rows), 4)
            self.assertEqual(tm_rows[0]['Illnesses'], '3500')
            self.assertEqual(tm_rows[0]['Hospitalizations'], '0')
            self.assertEqual(tm_rows[0]['Deaths'], '0')

            self.assertEqual([r['Etiology'] for r in et_rows],
                             ['Copper', 'Salmonella enterica'])
            self.assertEqual([r['Etiology'] for r in es_rows], ['Copper'])
            self.assertEqual(es_rows[0]['Etiology Status'], 'Confirmed')

    def test_preprocess_preserves_blank_illnesses_and_non_numeric_placeholders(
            self):
        sample_rows = [
            # Blank Illnesses must stay blank; blank Hospitalizations/Deaths fill to 0
            [
                '2024', '1', 'California', 'Food', 'Norovirus', '', 'Confirmed',
                'Restaurant', '', '', '', '', '', '', '', '', '', '', ''
            ],
            # Non-numeric and non-finite placeholders must not be coerced to 0
            [
                '2024', '2', 'Texas', 'Water', 'Copper', '', 'Confirmed',
                'School', '-', 'Suppressed', '', 'NaN', '', '', '', '', '', '',
                ''
            ],
            [
                '2024', '3', 'Florida', 'Food', 'Copper', '', 'Confirmed',
                'Home', 'inf', '-inf', '', '1,250.0', '', '', '', '', '', '', ''
            ],
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            raw_csv = os.path.join(tmpdir, 'export.csv')
            staged_dir = os.path.join(tmpdir, 'staged')
            _write_csv(raw_csv, sample_rows)

            preprocess.preprocess_nors_csv(raw_csv, staged_dir)
            tm_rows = _read_csv(
                os.path.join(staged_dir, 'nors_transmission_mode.csv'))

            self.assertEqual(tm_rows[0]['Illnesses'], '')
            self.assertEqual(tm_rows[0]['Hospitalizations'], '0')
            self.assertEqual(tm_rows[0]['Deaths'], '0')

            self.assertEqual(tm_rows[1]['Illnesses'], '-')
            self.assertEqual(tm_rows[1]['Hospitalizations'], 'Suppressed')
            self.assertEqual(tm_rows[1]['Deaths'], 'NaN')

            self.assertEqual(tm_rows[2]['Illnesses'], 'inf')
            self.assertEqual(tm_rows[2]['Hospitalizations'], '-inf')
            self.assertEqual(tm_rows[2]['Deaths'], '1250')

    def test_preprocess_missing_file_raises(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            with self.assertRaises(FileNotFoundError):
                preprocess.preprocess_nors_csv(
                    os.path.join(tmpdir, 'does_not_exist.csv'),
                    os.path.join(tmpdir, 'staged'),
                )

    def test_preprocess_missing_required_columns_raises(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            bad_csv = os.path.join(tmpdir, 'bad.csv')
            with open(bad_csv, 'w', encoding='utf-8') as fh:
                fh.write('Year,Month,State\n2023,12,California\n')
            with self.assertRaises(ValueError) as cm:
                preprocess.preprocess_nors_csv(bad_csv,
                                               os.path.join(tmpdir, 'staged'))
            self.assertIn('missing required columns', str(cm.exception))


if __name__ == '__main__':
    unittest.main()
