#!/usr/bin/env python3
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
"""Unit tests for FeedingAmerica_MapMealGap process.py."""

import csv
import http.client
import io
import json
import os
import tempfile
import unittest
from unittest import mock
import urllib.error

from scripts.feeding_america.map_meal_gap import process

_TEST_DATA_DIR = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    'test_data',
)


class ProcessTest(unittest.TestCase):

    def test_format_dcid(self):
        self.assertEqual(process.format_dcid('state', '1'), 'dcid:geoId/01')
        self.assertEqual(process.format_dcid('state', '56'), 'dcid:geoId/56')
        self.assertEqual(process.format_dcid('county', '1001'),
                         'dcid:geoId/01001')
        self.assertEqual(process.format_dcid('county', 56045),
                         'dcid:geoId/56045')
        self.assertIsNone(process.format_dcid('county', ''))
        self.assertIsNone(process.format_dcid('other', '1001'))

    def test_resolve_bands_restores_zero(self):
        self.assertEqual(process.resolve_bands(1.0, None, None),
                         (1.0, None, 0.0))
        self.assertEqual(process.resolve_bands(0.8, 0.2, None), (0.8, 0.2, 0.0))
        self.assertEqual(process.resolve_bands(None, None, 1.0),
                         (0.0, None, 1.0))
        self.assertEqual(process.resolve_bands(0.486, 0.109, 0.406),
                         (0.486, 0.109, 0.406))
        self.assertEqual(process.resolve_bands('', 'N/A', None),
                         (None, None, None))

    def test_compute_product(self):
        self.assertEqual(process.compute_product(8670, 0.486), 4213.62)
        self.assertEqual(process.compute_product(2590, 0.0), 0.0)
        self.assertEqual(process.compute_product(None, 0.5), '')
        self.assertEqual(process.compute_product(1000, None), '')
        self.assertEqual(process.compute_product('', '0.5'), '')
        self.assertEqual(process.compute_product('bad', 0.5), '')

    def test_format_numeric_validates_values(self):
        self.assertEqual(process._format_numeric(8670), 8670)
        self.assertEqual(process._format_numeric('8670.0'), 8670)
        self.assertEqual(process._format_numeric(3.45), 3.45)
        self.assertEqual(process._format_numeric(None), '')
        self.assertEqual(process._format_numeric(''), '')
        self.assertEqual(process._format_numeric('N/A'), '')
        self.assertEqual(process._format_numeric('nan'), '')
        self.assertEqual(process._format_numeric('inf'), '')

    def test_ensure_baseline_reuses_existing_local_file(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            baseline_path = os.path.join(tmp_dir, 'baseline.csv')
            with open(baseline_path, 'w', encoding='utf-8') as f:
                f.write('dcid,observationDate\n')
            with (
                    mock.patch.object(process, 'BASELINE_LOCAL', baseline_path),
                    mock.patch.object(process.file_util, 'file_get_matching') as
                    m_match,
                    mock.patch.object(process.file_util, 'file_copy') as m_copy,
            ):
                result = process.ensure_baseline()
            self.assertEqual(result, baseline_path)
            m_match.assert_not_called()
            m_copy.assert_not_called()

    def test_ensure_baseline_raises_when_missing_in_gcs(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            missing_path = os.path.join(tmp_dir, 'missing.csv')
            with (
                    mock.patch.object(process, 'BASELINE_LOCAL', missing_path),
                    mock.patch.object(process.file_util,
                                      'file_get_matching',
                                      return_value=[]),
            ):
                with self.assertRaises(FileNotFoundError):
                    process.ensure_baseline()

    def test_ensure_baseline_downloads_via_file_util_atomically(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            baseline_path = os.path.join(tmp_dir, 'baseline.csv')

            def fake_copy(src, dst):
                self.assertEqual(src, process.BASELINE_GCS)
                with open(dst, 'w', encoding='utf-8') as f:
                    f.write('dcid,observationDate\n')

            with (
                    mock.patch.object(process, 'BASELINE_LOCAL', baseline_path),
                    mock.patch.object(process.file_util,
                                      'file_get_matching',
                                      return_value=[process.BASELINE_GCS]),
                    mock.patch.object(process.file_util,
                                      'file_copy',
                                      side_effect=fake_copy) as m_copy,
            ):
                result = process.ensure_baseline()
            self.assertEqual(result, baseline_path)
            m_copy.assert_called_once()
            self.assertEqual(os.listdir(tmp_dir), ['baseline.csv'])

    def test_ensure_baseline_raises_and_cleans_up_on_empty_download(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            baseline_path = os.path.join(tmp_dir, 'baseline.csv')

            def fake_empty_copy(src, dst):
                self.assertEqual(src, process.BASELINE_GCS)
                with open(dst, 'w', encoding='utf-8') as f:
                    f.write('')

            with (
                    mock.patch.object(process, 'BASELINE_LOCAL', baseline_path),
                    mock.patch.object(process.file_util,
                                      'file_get_matching',
                                      return_value=[process.BASELINE_GCS]),
                    mock.patch.object(process.file_util,
                                      'file_copy',
                                      side_effect=fake_empty_copy),
            ):
                with self.assertRaises(FileNotFoundError):
                    process.ensure_baseline()
            self.assertEqual(os.listdir(tmp_dir), [])

    def test_fetch_json_retries_and_succeeds(self):
        err = urllib.error.HTTPError('https://example.com', 500, 'Server Error',
                                     {}, None)
        good_resp = mock.MagicMock()
        good_resp.__enter__.return_value.read.return_value = b'{"state": []}'
        with (
                mock.patch('urllib.request.urlopen',
                           side_effect=[err, good_resp]),
                mock.patch('time.sleep') as mock_sleep,
        ):
            data = process.fetch_json('https://example.com', max_retries=3)
        self.assertEqual(data, {'state': []})
        mock_sleep.assert_called_once_with(1)

    def test_fetch_json_retries_on_http_exception(self):
        err = http.client.IncompleteRead(b'partial')
        good_resp = mock.MagicMock()
        good_resp.__enter__.return_value.read.return_value = b'{"state": []}'
        with (
                mock.patch('urllib.request.urlopen',
                           side_effect=[err, good_resp]),
                mock.patch('time.sleep') as mock_sleep,
        ):
            data = process.fetch_json('https://example.com', max_retries=3)
        self.assertEqual(data, {'state': []})
        mock_sleep.assert_called_once_with(1)

    def test_fetch_json_retries_on_429(self):
        err = urllib.error.HTTPError('https://example.com', 429,
                                     'Too Many Requests', {}, None)
        good_resp = mock.MagicMock()
        good_resp.__enter__.return_value.read.return_value = b'{"state": []}'
        with (
                mock.patch('urllib.request.urlopen',
                           side_effect=[err, good_resp]),
                mock.patch('time.sleep') as mock_sleep,
        ):
            data = process.fetch_json('https://example.com', max_retries=3)
        self.assertEqual(data, {'state': []})
        mock_sleep.assert_called_once_with(1)

    def test_fetch_json_fails_fast_on_4xx(self):
        err = urllib.error.HTTPError('https://example.com', 404, 'Not Found',
                                     {}, None)
        with (
                mock.patch('urllib.request.urlopen', side_effect=err) as
                mock_open,
                mock.patch('time.sleep') as mock_sleep,
        ):
            with self.assertRaises(RuntimeError):
                process.fetch_json('https://example.com', max_retries=3)
        mock_open.assert_called_once()
        mock_sleep.assert_not_called()

    def test_fetch_json_retries_on_json_decode_error(self):
        bad_resp = mock.MagicMock()
        bad_resp.__enter__.return_value.read.return_value = b'<html>502</html>'
        good_resp = mock.MagicMock()
        good_resp.__enter__.return_value.read.return_value = b'{"county": []}'
        with (
                mock.patch('urllib.request.urlopen',
                           side_effect=[bad_resp, good_resp]),
                mock.patch('time.sleep') as mock_sleep,
        ):
            data = process.fetch_json('https://example.com', max_retries=3)
        self.assertEqual(data, {'county': []})
        mock_sleep.assert_called_once_with(1)

    def test_fetch_json_raises_after_max_retries(self):
        err = urllib.error.HTTPError('https://example.com', 500, 'Server Error',
                                     {}, None)
        with (
                mock.patch('urllib.request.urlopen', side_effect=err),
                mock.patch('time.sleep') as mock_sleep,
        ):
            with self.assertRaises(RuntimeError):
                process.fetch_json('https://example.com', max_retries=2)
        mock_sleep.assert_called_once_with(1)

    def test_fetch_json_writes_unmodified_raw_bytes_atomically_and_overwrites(
            self):
        raw_v1 = b'{\n  "state":  [  ],\n  "county": []\n}\n'
        raw_v2 = b'{"county": [], "state": [{"fips": "1"}]}\n'

        resp_v1 = mock.MagicMock()
        resp_v1.__enter__.return_value.read.return_value = raw_v1

        resp_v2 = mock.MagicMock()
        resp_v2.__enter__.return_value.read.return_value = raw_v2

        bad_resp = mock.MagicMock()
        bad_resp.__enter__.return_value.read.return_value = b'["not-an-object"]'

        with tempfile.TemporaryDirectory() as tmp_dir:
            raw_path = os.path.join(tmp_dir, 'raw_data',
                                    'mapdata_2024_county_overall.json')
            with mock.patch('urllib.request.urlopen',
                            side_effect=[resp_v1, resp_v2, bad_resp]):
                data_v1 = process.fetch_json('https://example.com',
                                             max_retries=1,
                                             raw_output_path=raw_path)
                self.assertEqual(data_v1, {'state': [], 'county': []})
                with open(raw_path, 'rb') as f:
                    self.assertEqual(f.read(), raw_v1)

                data_v2 = process.fetch_json('https://example.com',
                                             max_retries=1,
                                             raw_output_path=raw_path)
                self.assertEqual(data_v2, {
                    'county': [],
                    'state': [{
                        'fips': '1'
                    }]
                })
                with open(raw_path, 'rb') as f:
                    self.assertEqual(f.read(), raw_v2)

                with self.assertRaises(RuntimeError):
                    process.fetch_json('https://example.com',
                                       max_retries=1,
                                       raw_output_path=raw_path)
                with open(raw_path, 'rb') as f:
                    self.assertEqual(f.read(), raw_v2)

            self.assertEqual(
                os.listdir(os.path.dirname(raw_path)),
                ['mapdata_2024_county_overall.json'],
            )

    def test_discover_years_parses_inertia_payload(self):
        html_page = ('<html><script data-page="app" type="application/json">'
                     '{"props":{"filters":{"years":[{"year":"2025"}]}}}'
                     '</script></html>').encode('utf-8')
        resp = mock.MagicMock()
        resp.__enter__.return_value = io.BytesIO(html_page)
        with mock.patch('urllib.request.urlopen', return_value=resp):
            years = process.discover_years()
        self.assertIn('2025', years)
        self.assertIn('2020', years)

    def test_discover_years_retries_transient_error_and_succeeds(self):
        err = http.client.RemoteDisconnected('closed')
        html_page = ('<html><script data-page="app" type="application/json">'
                     '{"props":{"filters":{"years":[{"year":"2025"}]}}}'
                     '</script></html>').encode('utf-8')
        good_resp = mock.MagicMock()
        good_resp.__enter__.return_value = io.BytesIO(html_page)
        with (
                mock.patch('urllib.request.urlopen',
                           side_effect=[err, good_resp]),
                mock.patch('time.sleep') as mock_sleep,
        ):
            years = process.discover_years(max_retries=3)
        self.assertIn('2025', years)
        mock_sleep.assert_called_once_with(1)

    def test_discover_years_raises_on_missing_data_page(self):
        bad_resp = mock.MagicMock()
        bad_resp.__enter__.return_value = io.BytesIO(
            b'<html><body>No payload</body></html>')
        with (
                mock.patch('urllib.request.urlopen', return_value=bad_resp),
                mock.patch('time.sleep'),
        ):
            with self.assertRaises(RuntimeError):
                process.discover_years(max_retries=2)

    def test_discover_years_raises_on_empty_years(self):
        html_page = ('<html><script data-page="app" type="application/json">'
                     '{"props":{"filters":{"years":[]}}}'
                     '</script></html>').encode('utf-8')
        resp = mock.MagicMock()
        resp.__enter__.return_value = io.BytesIO(html_page)
        with (
                mock.patch('urllib.request.urlopen', return_value=resp),
                mock.patch('time.sleep'),
        ):
            with self.assertRaises(RuntimeError):
                process.discover_years(max_retries=2)

    def test_discover_years_fails_fast_on_4xx(self):
        err = urllib.error.HTTPError(process.MAP_HOME_URL, 403, 'Forbidden', {},
                                     None)
        with (
                mock.patch('urllib.request.urlopen', side_effect=err) as
                mock_open,
                mock.patch('time.sleep') as mock_sleep,
        ):
            with self.assertRaises(RuntimeError):
                process.discover_years(max_retries=3)
        mock_open.assert_called_once()
        mock_sleep.assert_not_called()

    def test_main_merges_baseline_and_live_api(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            baseline_csv = os.path.join(tmp_dir, 'baseline.csv')
            raw_data_dir = os.path.join(tmp_dir, 'raw_data')
            output_csv = os.path.join(tmp_dir, 'output.csv')
            with open(baseline_csv, 'w', newline='', encoding='utf-8') as f:
                writer = csv.DictWriter(f, fieldnames=process.FIELDNAMES)
                writer.writeheader()
                writer.writerow({
                    'dcid':
                        'geoId/01001',
                    'observationDate':
                        '2019',
                    'Count_Person_FoodInsecure':
                        '8670',
                    'Count_Person_FoodInsecure_EligibleForAllFederalBenefits':
                        '4213.62',
                    'Count_Person_FoodInsecure_EligibleForSomeFederalBenefits':
                        '945.03',
                    'Count_Person_FoodInsecure_IneligibleForFederalBenefits':
                        '3520.02',
                    'Count_Child_FoodInsecure':
                        '2590',
                    'Count_Child_FoodInsecure_EligibleForManyChildNutritionBenefits':
                        '1787.1',
                    'Count_Child_FoodInsecure_IneligibleForChildNutritionBenefits':
                        '802.9',
                    'Mean_MealCost_Person_FoodSecure':
                        '3',
                    'Annual_FoodBudgetShortfall':
                        '4439000',
                })

            def fake_urlopen(req, **_kwargs):
                url = req.full_url if hasattr(req, 'full_url') else str(req)
                if 'type=overall' in url:
                    payload = {
                        'state': [{
                            'fips': 'US',
                            'population': 100,
                        }],
                        'county': [
                            {
                                'fips': '1001',
                                'population': 8000,
                                'low_band': 1.0,
                                'mid_band': None,
                                'high_band': None,
                                'cost_per_meal': 3.456,
                                'money_needed': 5000000,
                            },
                            {
                                'fips': '1003',
                                'population': 'N/A',
                                'low_band': None,
                                'mid_band': None,
                                'high_band': None,
                                'cost_per_meal': 'bad',
                                'money_needed': 'N/A',
                            },
                        ],
                    }
                else:
                    payload = {
                        'state': [],
                        'county': [
                            {
                                'fips': '1001',
                                'population': 2000,
                                'low_band': 0.75,
                                'high_band': 0.25,
                            },
                            {
                                'fips': '1003',
                                'population': 'invalid',
                                'low_band': None,
                                'high_band': None,
                            },
                        ],
                    }
                resp = mock.MagicMock()
                resp.__enter__.return_value.read.return_value = json.dumps(
                    payload).encode('utf-8')
                return resp

            with (
                    mock.patch.object(process, 'BASELINE_LOCAL', baseline_csv),
                    mock.patch.object(process, 'RAW_DATA_DIR', raw_data_dir),
                    mock.patch.object(process, 'OUTPUT_CSV', output_csv),
                    mock.patch.object(process,
                                      'discover_years',
                                      return_value=['2024']),
                    mock.patch('urllib.request.urlopen',
                               side_effect=fake_urlopen),
            ):
                process.main()

            with open(output_csv, 'r', encoding='utf-8') as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), 3)
            self.assertEqual(rows[0]['dcid'], 'dcid:geoId/01001')
            self.assertEqual(rows[0]['observationDate'], '2019')
            self.assertEqual(rows[1]['dcid'], 'dcid:geoId/01001')
            self.assertEqual(rows[1]['observationDate'], '2024')
            self.assertEqual(rows[1]['Count_Person_FoodInsecure'], '8000')
            self.assertEqual(rows[1]['Count_Child_FoodInsecure'], '2000')
            self.assertEqual(rows[1]['Annual_FoodBudgetShortfall'], '5000000')
            self.assertEqual(
                rows[1]
                ['Count_Person_FoodInsecure_IneligibleForFederalBenefits'],
                '0.0',
            )
            self.assertEqual(rows[1]['Mean_MealCost_Person_FoodSecure'], '3.46')
            self.assertEqual(rows[2]['dcid'], 'dcid:geoId/01003')
            self.assertEqual(rows[2]['Count_Person_FoodInsecure'], '')
            self.assertEqual(rows[2]['Count_Child_FoodInsecure'], '')
            self.assertEqual(rows[2]['Mean_MealCost_Person_FoodSecure'], '')
            self.assertEqual(rows[2]['Annual_FoodBudgetShortfall'], '')
            # Ensure raw JSON files written and atomic temp files cleaned up.
            self.assertEqual(
                sorted(os.listdir(raw_data_dir)),
                [
                    'mapdata_2024_county_child.json',
                    'mapdata_2024_county_overall.json',
                ],
            )
            self.assertEqual(
                sorted(os.listdir(tmp_dir)),
                ['baseline.csv', 'output.csv', 'raw_data'],
            )

    def test_end_to_end_raw_json_fixtures_match_expected_output(self):
        raw_fixture_dir = os.path.join(_TEST_DATA_DIR, 'raw_json')
        baseline_fixture = os.path.join(_TEST_DATA_DIR,
                                        'sample_baseline_2018_2019.csv')
        expected_csv = os.path.join(_TEST_DATA_DIR, 'expected_output.csv')

        def fake_urlopen(req, **_kwargs):
            url = req.full_url if hasattr(req, 'full_url') else str(req)
            dtype = 'overall' if 'type=overall' in url else 'child'
            fixture_path = os.path.join(raw_fixture_dir,
                                        f'mapdata_2024_county_{dtype}.json')
            resp = mock.MagicMock()
            with open(fixture_path, 'rb') as f:
                resp.__enter__.return_value.read.return_value = f.read()
            return resp

        with tempfile.TemporaryDirectory() as tmp_dir:
            archived_raw_dir = os.path.join(tmp_dir, 'raw_data')
            actual_csv = os.path.join(tmp_dir, 'feedingamerica_mapmealgap.csv')
            with (
                    mock.patch.object(process,
                                      'discover_years',
                                      return_value=['2024']),
                    mock.patch('urllib.request.urlopen',
                               side_effect=fake_urlopen),
            ):
                process.main([
                    f'--baseline_local={baseline_fixture}',
                    f'--raw_data_dir={archived_raw_dir}',
                    f'--output_csv={actual_csv}',
                ])

            # Output CSV must match expected_output.csv byte-for-byte
            with (
                    open(expected_csv, 'rb') as exp_f,
                    open(actual_csv, 'rb') as act_f,
            ):
                self.assertEqual(act_f.read(), exp_f.read())

            # Verify state + county coverage, all 9 StatVars, and verbatim baseline '.0'
            with open(actual_csv, 'r', encoding='utf-8') as f:
                rows = list(csv.DictReader(f))
            rows_by_key = {(r['dcid'], r['observationDate']): r for r in rows}
            self.assertEqual(
                rows_by_key[('dcid:geoId/01009', '2019')]
                ['Count_Child_FoodInsecure_EligibleForManyChildNutritionBenefits'],
                '2060.0',
            )
            for statvar in process.FIELDNAMES[2:]:
                self.assertTrue(
                    any(r[statvar] != '' for r in rows),
                    f'Expected non-empty fixture coverage for {statvar}',
                )

            # Verify raw JSONs persisted unmodified byte-for-byte
            expected_raw_files = sorted(os.listdir(raw_fixture_dir))
            actual_raw_files = sorted(os.listdir(archived_raw_dir))
            self.assertEqual(actual_raw_files, expected_raw_files)
            for fn in expected_raw_files:
                with (
                        open(os.path.join(raw_fixture_dir, fn), 'rb') as src_f,
                        open(os.path.join(archived_raw_dir, fn), 'rb') as dst_f,
                ):
                    self.assertEqual(dst_f.read(), src_f.read())


if __name__ == '__main__':
    unittest.main()
