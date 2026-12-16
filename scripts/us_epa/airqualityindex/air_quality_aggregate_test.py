# Copyright 2025 Google LLC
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
'''
Unit tests for air_quality_aggregate.py

Usage: python3 -m unittest discover -v -s ../ -p "air_quality_aggregate_test.py"
'''
import csv
import io
import os
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

import frozendict
import requests

module_dir_ = os.path.dirname(__file__)

sys.path.append(module_dir_)

import air_quality_aggregate
from air_quality_aggregate import create_csv
from air_quality_aggregate import download_url
from air_quality_aggregate import process
from air_quality_aggregate import write_csv

MODULE_DIR = os.path.dirname(os.path.abspath(__file__))


class TestCriteriaGasesTest(unittest.TestCase):

    def test_write_csv_county(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            with open(
                    os.path.join(
                        module_dir_,
                        'test_data/test_aggregate_import_data_county.csv'),
                    'r') as f:
                test_csv = os.path.join(tmp_dir, 'test_csv.csv')
                create_csv('test_csv.csv', tmp_dir)

                reader = csv.DictReader(f)
                write_csv(test_csv, reader)

                expected_csv = os.path.join(
                    module_dir_, 'test_data/test_aggregate_import_county.csv')
                with open(test_csv, 'r') as test:
                    test_str: str = test.read()
                    with open(expected_csv, 'r') as expected:
                        expected_str: str = expected.read()
                        self.assertEqual(test_str, expected_str)
                os.remove(test_csv)

    def test_write_csv_csba(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            with open(
                    os.path.join(
                        module_dir_,
                        'test_data/test_aggregate_import_data_cbsa.csv'),
                    'r') as f:
                test_csv = os.path.join(tmp_dir, 'test_csv.csv')
                create_csv('test_csv.csv', tmp_dir)

                reader = csv.DictReader(f)
                write_csv(test_csv, reader)
                expected_csv = os.path.join(
                    module_dir_, 'test_data/test_aggregate_import_cbsa.csv')
                with open(test_csv, 'r') as test:
                    test_str: str = test.read()
                    with open(expected_csv, 'r') as expected:
                        expected_str: str = expected.read()
                        self.assertEqual(test_str, expected_str)
                os.remove(test_csv)

    def test_process_generates_correct_output(self):
        with tempfile.TemporaryDirectory(
        ) as tmp_input_dir, tempfile.TemporaryDirectory() as tmp_output_dir:
            # Sample CSV row
            row = {
                'Date': '2020-01-01',
                'State Code': '06',
                'County Code': '075',
                'AQI': '45',
                'Defining Parameter': 'Ozone',
                'Defining Site': '06-075-0001'
            }

            # Generate CSV content
            csv_content = io.StringIO()
            writer = csv.DictWriter(csv_content, fieldnames=row.keys())
            writer.writeheader()
            writer.writerow(row)
            csv_bytes = csv_content.getvalue().encode('utf-8')

            # Create ZIP files for county and cbsa
            for prefix in [
                    'daily_aqi_by_county_2020', 'daily_aqi_by_cbsa_2020'
            ]:
                zip_path = os.path.join(tmp_input_dir, f"{prefix}.zip")
                with zipfile.ZipFile(zip_path, 'w') as zipf:
                    zipf.writestr(f"{prefix}.csv", csv_bytes)

            # Run the process method
            process(tmp_input_dir, 2020, 2020, tmp_output_dir)

            # Check if the output files were created
            expected_csv_path = os.path.join(MODULE_DIR, tmp_output_dir,
                                             'EPA_AQI.csv')

            self.assertTrue(os.path.isfile(expected_csv_path),
                            "CSV output file not created")

            # Validate CSV content
            with open(expected_csv_path, 'r') as f:
                lines = f.readlines()
                self.assertGreaterEqual(len(lines),
                                        2)  # At least header + 1 data row
                self.assertIn("dcid:geoId/06075", lines[1])
                self.assertIn("dcs:Ozone", lines[1])
                self.assertIn("dcid:epa/060750001", lines[1])

    def _create_year_zips(self, input_dir, year):
        row = {
            'Date': f'{year}-01-01',
            'State Code': '06',
            'County Code': '075',
            'AQI': '45',
            'Defining Parameter': 'Ozone',
            'Defining Site': '06-075-0001'
        }
        csv_content = io.StringIO()
        writer = csv.DictWriter(csv_content, fieldnames=row.keys())
        writer.writeheader()
        writer.writerow(row)
        csv_bytes = csv_content.getvalue().encode('utf-8')

        for prefix in [
                f'daily_aqi_by_county_{year}', f'daily_aqi_by_cbsa_{year}'
        ]:
            zip_path = os.path.join(input_dir, f'{prefix}.zip')
            with zipfile.ZipFile(zip_path, 'w') as zipf:
                zipf.writestr(f'{prefix}.csv', csv_bytes)

    def test_process_inclusive_multiple_years(self):
        with tempfile.TemporaryDirectory(
        ) as tmp_input_dir, tempfile.TemporaryDirectory() as tmp_output_dir:
            self._create_year_zips(tmp_input_dir, 2020)
            self._create_year_zips(tmp_input_dir, 2021)

            process(tmp_input_dir, 2020, 2021, tmp_output_dir)

            expected_csv_path = os.path.join(tmp_output_dir, 'EPA_AQI.csv')
            with open(expected_csv_path, 'r') as f:
                content = f.read()
            self.assertIn('2020-01-01', content)
            self.assertIn('2021-01-01', content)

    def test_process_skips_missing_end_year(self):
        with tempfile.TemporaryDirectory(
        ) as tmp_input_dir, tempfile.TemporaryDirectory() as tmp_output_dir:
            self._create_year_zips(tmp_input_dir, 2020)

            process(tmp_input_dir, 2020, 2021, tmp_output_dir)

            expected_csv_path = os.path.join(tmp_output_dir, 'EPA_AQI.csv')
            with open(expected_csv_path, 'r') as f:
                content = f.read()
            self.assertIn('2020-01-01', content)
            self.assertNotIn('2021-01-01', content)

    @mock.patch.object(air_quality_aggregate.logging,
                       'fatal',
                       side_effect=SystemExit(1))
    def test_process_fails_on_missing_historical_year(self, mock_fatal):
        with tempfile.TemporaryDirectory(
        ) as tmp_input_dir, tempfile.TemporaryDirectory() as tmp_output_dir:
            self._create_year_zips(tmp_input_dir, 2021)

            with self.assertRaises(SystemExit):
                process(tmp_input_dir, 2020, 2021, tmp_output_dir)
            mock_fatal.assert_called_once()

    @mock.patch.object(air_quality_aggregate, 'retry_method')
    def test_download_url_inclusive_downloads_end_year(self, mock_retry):
        ok_resp = mock.MagicMock()
        ok_resp.status_code = 200
        ok_resp.content = b'zipbytes'
        mock_retry.return_value = ok_resp

        csv_urls = frozendict.frozendict({'daily_aqi': 'https://example.com/'})
        with tempfile.TemporaryDirectory() as tmp_input_dir:
            download_url(tmp_input_dir, 2025, 2026, csv_urls)

            for year in (2025, 2026):
                for prefix in ('daily_aqi_by_county', 'daily_aqi_by_cbsa'):
                    self.assertTrue(
                        os.path.isfile(
                            os.path.join(tmp_input_dir,
                                         f'{prefix}_{year}.zip')))

    @mock.patch.object(air_quality_aggregate, 'retry_method')
    def test_download_url_skips_404_for_end_year(self, mock_retry):

        def fake_get(url):
            resp = mock.MagicMock()
            if '2026' in url:
                resp.status_code = 404
                resp.raise_for_status.side_effect = requests.exceptions.HTTPError(
                    '404 Not Found')
            else:
                resp.status_code = 200
                resp.content = b'zipbytes'
            return resp

        mock_retry.side_effect = fake_get
        csv_urls = frozendict.frozendict({'daily_aqi': 'https://example.com/'})
        with tempfile.TemporaryDirectory() as tmp_input_dir:
            download_url(tmp_input_dir, 2025, 2026, csv_urls)

            self.assertTrue(
                os.path.isfile(
                    os.path.join(tmp_input_dir,
                                 'daily_aqi_by_county_2025.zip')))
            self.assertTrue(
                os.path.isfile(
                    os.path.join(tmp_input_dir, 'daily_aqi_by_cbsa_2025.zip')))
            self.assertFalse(
                os.path.exists(
                    os.path.join(tmp_input_dir,
                                 'daily_aqi_by_county_2026.zip')))
            self.assertFalse(
                os.path.exists(
                    os.path.join(tmp_input_dir, 'daily_aqi_by_cbsa_2026.zip')))

    @mock.patch.object(air_quality_aggregate, 'retry_method')
    def test_download_url_fails_on_404_for_historical_year(self, mock_retry):
        not_found_resp = mock.MagicMock()
        not_found_resp.status_code = 404
        not_found_resp.raise_for_status.side_effect = (
            requests.exceptions.HTTPError('404 Not Found'))
        mock_retry.return_value = not_found_resp

        csv_urls = frozendict.frozendict({'daily_aqi': 'https://example.com/'})
        with tempfile.TemporaryDirectory() as tmp_input_dir:
            with self.assertRaises(requests.exceptions.HTTPError):
                download_url(tmp_input_dir, 2025, 2026, csv_urls)


if __name__ == '__main__':
    unittest.main()
