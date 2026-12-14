# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Unit tests for preprocess.py."""

import csv
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

from absl.testing import absltest

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, '..', '..', '..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from statvar_imports.us_usda.agriculture_survey import preprocess
from statvar_imports.us_usda.agriculture_survey.preprocess import extract_staged_rows
from statvar_imports.us_usda.agriculture_survey.preprocess import normalize_data_item
from statvar_imports.us_usda.agriculture_survey.preprocess import preprocess_years
from statvar_imports.us_usda.agriculture_survey.preprocess import stage_csv_from_raw_responses


class PreprocessTest(unittest.TestCase):

    def test_normalize_data_item_and_parse_numeric_value(self):
        """Tests key normalization and numeric/suppression parsing."""
        self.assertEqual(
            normalize_data_item(
                'FARM OPERATIONS - NUMBER OF OPERATIONS%%AREA OPERATED: (1,000 OR MORE ACRES)'
            ),
            'farm operations number of operations area operated 1 000 or more acres',
        )
        self.assertEqual(preprocess._parse_numeric_value(' 15,000 '), '15000')
        self.assertEqual(preprocess._parse_numeric_value('185.4'), '185.4')
        self.assertEqual(preprocess._parse_numeric_value(0), '0')
        self.assertEqual(preprocess._parse_numeric_value(0.0), '0.0')
        self.assertEqual(preprocess._parse_numeric_value('0'), '0')
        self.assertIsNone(preprocess._parse_numeric_value(None))
        self.assertIsNone(preprocess._parse_numeric_value(False))
        self.assertIsNone(preprocess._parse_numeric_value(True))
        self.assertIsNone(preprocess._parse_numeric_value('(D)'))
        self.assertIsNone(preprocess._parse_numeric_value('(NA)'))
        self.assertIsNone(preprocess._parse_numeric_value(''))
        self.assertIsNone(preprocess._parse_numeric_value('NaN'))

    def test_extract_staged_rows_filtering_and_places(self):
        """Tests extraction, domaincat handling, skipped counties, and USA fallback."""
        payload = {
            'data': [
                {
                    'short_desc': 'CORN, GRAIN - ACRES HARVESTED',
                    'domaincat_desc': 'NOT SPECIFIED',
                    'county_code': '001',
                    'state_fips_code': '45',
                    'year': 2024,
                    'Value': '15,000',
                },
                {
                    'short_desc': 'FARM OPERATIONS - NUMBER OF OPERATIONS',
                    'domaincat_desc': 'AREA OPERATED: (1,000 OR MORE ACRES)',
                    'county_code': '001',
                    'state_fips_code': '',
                    'year': '2024',
                    'Value': '12',
                },
                {
                    'short_desc': 'CATTLE, INCL CALVES - INVENTORY',
                    'domaincat_desc': 'NOT SPECIFIED',
                    'county_code': '998',
                    'state_fips_code': '45',
                    'year': '2024',
                    'Value': '4500',
                },
                {
                    'short_desc': 'CATTLE, INCL CALVES - INVENTORY',
                    'domaincat_desc': 'NOT SPECIFIED',
                    'county_code': '001',
                    'state_fips_code': '45',
                    'year': '2024',
                    'Value': '(D)',
                },
                {
                    'short_desc': 'CORN, GRAIN - YIELD, MEASURED IN BU / ACRE',
                    'domaincat_desc': 'NOT SPECIFIED',
                    'county_code': '001',
                    'state_fips_code': '45',
                    'year': '2024',
                    'Value': '185.4',
                },
            ]
        }
        rows = extract_staged_rows(payload)
        self.assertEqual(
            rows,
            [
                {
                    'observationAbout': 'geoId/45001',
                    'observationDate': '2024',
                    'data_item': 'corn grain acres harvested',
                    'obs_value': '15000',
                },
                {
                    'observationAbout':
                        'country/USA',
                    'observationDate':
                        '2024',
                    'data_item':
                        'farm operations number of operations area operated 1 000 or more acres',
                    'obs_value':
                        '12',
                },
                {
                    'observationAbout': 'geoId/45001',
                    'observationDate': '2024',
                    'data_item': 'corn grain yield measured in bu acre',
                    'obs_value': '185.4',
                },
            ],
        )

    def test_stage_csv_from_raw_responses_fixture(self):
        """Tests offline staging directly from the test_data/raw_json fixture."""
        test_data_dir = os.path.join(_SCRIPT_DIR, 'test_data')
        with tempfile.TemporaryDirectory() as tmpdir:
            raw_2025 = os.path.join(tmpdir, 'raw', '2025')
            os.makedirs(raw_2025, exist_ok=True)
            fixture_src = os.path.join(test_data_dir, 'raw_json', '2025',
                                       'ABBEVILLE.json')
            with open(fixture_src, 'r', encoding='utf-8') as f:
                fixture_payload = json.load(f)
            with open(os.path.join(raw_2025, 'SC.json'), 'w',
                      encoding='utf-8') as f:
                json.dump(fixture_payload, f)
            # Duplicate payload in another file to verify cross-partition dedup.
            with open(os.path.join(raw_2025, 'SC_dup.json'),
                      'w',
                      encoding='utf-8') as f:
                json.dump(fixture_payload, f)

            out_csv = os.path.join(tmpdir, 'staged.csv')
            row_count = preprocess_years(
                start_year=2025,
                end_year=2025,
                input_dir=tmpdir,
                output_csv=out_csv,
            )

            self.assertEqual(row_count, 4)
            self.assertTrue(os.path.exists(out_csv))
            with open(out_csv, newline='', encoding='utf-8') as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), 4)
            self.assertEqual(
                [r['data_item'] for r in rows],
                [
                    'corn grain acres harvested',
                    'corn grain yield measured in bu acre',
                    'farm operations number of operations area operated 1 000 or more acres',
                    'wheat winter production measured in bu',
                ],
            )
            self.assertEqual(rows[0]['obs_value'], '15000')
            self.assertEqual(rows[1]['obs_value'], '185.4')

    def test_stage_csv_raises_when_no_rows_extracted(self):
        """Tests that staging raises RuntimeError if zero valid rows exist."""
        with tempfile.TemporaryDirectory() as tmpdir:
            os.makedirs(os.path.join(tmpdir, 'raw', '2025'), exist_ok=True)
            with open(os.path.join(tmpdir, 'raw', '2025', 'EMPTY.json'),
                      'w',
                      encoding='utf-8') as f:
                json.dump({'data': []}, f)
            with self.assertRaises(RuntimeError):
                stage_csv_from_raw_responses(tmpdir, [2025],
                                             os.path.join(tmpdir, 'out.csv'))

    @mock.patch.object(preprocess.logging, 'warning')
    def test_missing_data_key_logs_warning_and_raises(self, mock_warning):
        """Tests that raw JSON missing 'data' logs a warning during preprocessing."""
        with tempfile.TemporaryDirectory() as tmpdir:
            raw_2024 = os.path.join(tmpdir, 'raw', '2024')
            os.makedirs(raw_2024, exist_ok=True)
            with open(os.path.join(raw_2024, 'SC.json'), 'w',
                      encoding='utf-8') as f:
                json.dump({'status': 'unexpected'}, f)
            with self.assertRaises(RuntimeError):
                stage_csv_from_raw_responses(tmpdir, [2024],
                                             os.path.join(tmpdir, 'out.csv'))
            self.assertTrue(
                any("missing 'data'" in str(call.args[0])
                    for call in mock_warning.call_args_list),
                f'Expected warning about missing data key, got: {mock_warning.call_args_list}',
            )

    def test_extract_staged_rows_preserves_numeric_zero(self):
        """Tests that numeric 0 and 0.0 values are preserved rather than dropped."""
        payload = {
            'data': [
                {
                    'short_desc': 'CORN, GRAIN - ACRES HARVESTED',
                    'domaincat_desc': 'NOT SPECIFIED',
                    'county_code': '001',
                    'state_fips_code': '45',
                    'year': 2024,
                    'Value': 0,
                },
                {
                    'short_desc': 'WHEAT, WINTER - ACRES HARVESTED',
                    'domaincat_desc': 'NOT SPECIFIED',
                    'county_code': '001',
                    'state_fips_code': '45',
                    'year': 2024,
                    'Value': 0.0,
                },
            ]
        }
        rows = extract_staged_rows(payload)
        self.assertEqual(
            rows,
            [
                {
                    'observationAbout': 'geoId/45001',
                    'observationDate': '2024',
                    'data_item': 'corn grain acres harvested',
                    'obs_value': '0',
                },
                {
                    'observationAbout': 'geoId/45001',
                    'observationDate': '2024',
                    'data_item': 'wheat winter acres harvested',
                    'obs_value': '0.0',
                },
            ],
        )

    def test_stage_csv_raises_when_raw_year_dir_missing(self):
        """Tests that missing raw/<year>/ raises FileNotFoundError instead of partial output."""
        with tempfile.TemporaryDirectory() as tmpdir:
            raw_2024 = os.path.join(tmpdir, 'raw', '2024')
            os.makedirs(raw_2024, exist_ok=True)
            with open(os.path.join(raw_2024, 'SC.json'), 'w',
                      encoding='utf-8') as f:
                json.dump(
                    {
                        'data': [{
                            'short_desc': 'CORN, GRAIN - ACRES HARVESTED',
                            'domaincat_desc': 'NOT SPECIFIED',
                            'county_code': '001',
                            'state_fips_code': '45',
                            'year': 2024,
                            'Value': '100',
                        }]
                    }, f)
            out_csv = os.path.join(tmpdir, 'out.csv')
            with self.assertRaises(FileNotFoundError):
                stage_csv_from_raw_responses(tmpdir, [2024, 2025], out_csv)
            self.assertFalse(os.path.exists(out_csv))


if __name__ == '__main__':
    absltest.main()
