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
"""Unit tests for ACS 5-Year Subject Table S0804 processing."""

import csv
import os
import sys
import tempfile
import unittest
import zipfile

_S0804_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(
    os.path.join(_S0804_DIR, '..', '..', '..', '..', '..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from scripts.us_census.acs5yr.subject_tables.common.data_loader import process_subject_tables
from scripts.us_census.acs5yr.subject_tables.process import set_column_map

_SPEC_PATH = os.path.join(_S0804_DIR, 'S0804_spec.json')


class S0804Test(unittest.TestCase):

    def test_clean_numeric_values_normalizes_top_and_bottom_coded_earnings(
            self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            csv_name = 'ACSST5Y2024.S0804_data_with_overlays_1111-11-11T111111.csv'
            csv_path = os.path.join(tmp_dir, csv_name)
            zip_path = os.path.join(tmp_dir, 'test_input.zip')

            rows = [
                ['GEO_ID', 'NAME', 'S0804_C01_037E', 'S0804_C04_037E'],
                [
                    'id',
                    'Geographic Area Name',
                    ('Estimate!!Total!!EARNINGS IN THE PAST 12 MONTHS '
                     '(IN 2024 INFLATION-ADJUSTED DOLLARS) FOR WORKERS!!'
                     'Workers 16 years and over with earnings!!'
                     'Median earnings (dollars)'),
                    ('Estimate!!Public transportation!!EARNINGS IN THE PAST '
                     '12 MONTHS (IN 2024 INFLATION-ADJUSTED DOLLARS) FOR '
                     'WORKERS!!Workers 16 years and over with earnings!!'
                     'Median earnings (dollars)'),
                ],
                [
                    '0500000US19191', 'Winneshiek County, Iowa', '41,486',
                    '250,000+'
                ],
                ['0500000US12107', 'Putnam County, Florida', '-', '2,500-'],
            ]
            with open(csv_path, 'w', newline='', encoding='utf-8') as f:
                csv.writer(f).writerows(rows)

            with zipfile.ZipFile(zip_path, 'w') as zf:
                zf.write(csv_path, arcname=csv_name)

            set_column_map(zip_path, _SPEC_PATH, tmp_dir)
            process_subject_tables(table_prefix='S0804',
                                   input_path=zip_path,
                                   output_dir=tmp_dir,
                                   column_map_path=os.path.join(
                                       tmp_dir, 'column_map.json'),
                                   spec_path=_SPEC_PATH,
                                   debug=False,
                                   delimiter='!!',
                                   has_percent=True,
                                   clean_numeric_values=True)

            out_csv = os.path.join(tmp_dir, 'S0804_cleaned.csv')
            with open(out_csv, 'r', encoding='utf-8') as f:
                actual_rows = list(csv.DictReader(f))

            expected_rows = [
                {
                    'Year': '2024',
                    'Place': 'geoId/19191',
                    'StatVar':
                        ('dcid:Annual_Median_Income_Person_Years16Onwards_'
                         'Employed_WithEarnings'),
                    'Quantity': '41486',
                    'Unit': 'USDollar',
                },
                {
                    'Year': '2024',
                    'Place': 'geoId/19191',
                    'StatVar':
                        ('dcid:Annual_Median_Income_Person_Years16Onwards_'
                         'PublicTransportationExcludingTaxicab_Employed_'
                         'WithEarnings'),
                    'Quantity': '250000',
                    'Unit': 'USDollar',
                },
                {
                    'Year': '2024',
                    'Place': 'geoId/12107',
                    'StatVar':
                        ('dcid:Annual_Median_Income_Person_Years16Onwards_'
                         'PublicTransportationExcludingTaxicab_Employed_'
                         'WithEarnings'),
                    'Quantity': '2500',
                    'Unit': 'USDollar',
                },
            ]
            self.assertEqual(actual_rows, expected_rows)


if __name__ == '__main__':
    unittest.main()
