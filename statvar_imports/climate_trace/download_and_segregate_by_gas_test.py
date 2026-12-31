# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import csv
import io
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import MagicMock
from unittest.mock import patch
import zipfile

import pandas as pd
import requests

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.append(SCRIPT_DIR)
import download_and_segregate_by_gas

TEST_DATA_DIR = os.path.join(SCRIPT_DIR, 'test_data')


class DownloadAndSegregateByGasTest(unittest.TestCase):

    def test_format_emission(self):
        self.assertEqual(download_and_segregate_by_gas._format_emission(0.0),
                         '0')
        self.assertEqual(download_and_segregate_by_gas._format_emission(-0.0),
                         '0')
        self.assertEqual(download_and_segregate_by_gas._format_emission('0'),
                         '0')
        self.assertEqual(download_and_segregate_by_gas._format_emission(1e-7),
                         '0.0000001')
        self.assertEqual(
            download_and_segregate_by_gas._format_emission(123.4500), '123.45')
        self.assertEqual(download_and_segregate_by_gas._format_emission(None),
                         '')
        self.assertEqual(
            download_and_segregate_by_gas._format_emission(float('nan')), '')
        self.assertEqual(download_and_segregate_by_gas._format_emission(''), '')
        self.assertEqual(download_and_segregate_by_gas._format_emission('   '),
                         '')
        self.assertEqual(download_and_segregate_by_gas._format_emission('N/A'),
                         '')
        self.assertEqual(download_and_segregate_by_gas._format_emission('null'),
                         '')

    @patch('download_and_segregate_by_gas.get_retry_session')
    def test_country_list_api_failure_raises_exception(self,
                                                       mock_get_retry_session):
        mock_session = MagicMock()
        mock_session.__enter__.return_value = mock_session
        mock_session.get.side_effect = requests.exceptions.RequestException(
            "API failure")
        mock_get_retry_session.return_value = mock_session

        with tempfile.TemporaryDirectory() as tmp_dir:
            with patch.object(
                    download_and_segregate_by_gas, '__file__',
                    os.path.join(tmp_dir, 'download_and_segregate_by_gas.py')):
                with self.assertRaises(requests.exceptions.RequestException):
                    download_and_segregate_by_gas.download_and_segregate_by_gas(
                    )
        mock_session.__exit__.assert_called_once()

    @patch('download_and_segregate_by_gas.get_retry_session')
    def test_country_list_api_http_error_saves_raw_body(self,
                                                        mock_get_retry_session):
        mock_session = MagicMock()
        mock_session.__enter__.return_value = mock_session
        mock_response = MagicMock()
        mock_response.status_code = 500
        mock_response.content = b'{"error": "upstream unavailable"}'
        mock_response.text = '{"error": "upstream unavailable"}'
        mock_response.raise_for_status.side_effect = (
            requests.exceptions.HTTPError("500 Server Error",
                                          response=mock_response))
        mock_session.get.return_value = mock_response
        mock_get_retry_session.return_value = mock_session

        with tempfile.TemporaryDirectory() as tmp_dir:
            with patch.object(
                    download_and_segregate_by_gas, '__file__',
                    os.path.join(tmp_dir, 'download_and_segregate_by_gas.py')):
                with self.assertRaises(requests.exceptions.HTTPError):
                    download_and_segregate_by_gas.download_and_segregate_by_gas(
                    )
            saved_err = os.path.join(tmp_dir, 'raw_files',
                                     'admins_level0_http_500.body')
            self.assertTrue(os.path.exists(saved_err))
            with open(saved_err, 'rb') as f:
                self.assertEqual(f.read(), b'{"error": "upstream unavailable"}')

    @patch('download_and_segregate_by_gas.download_and_process_zip')
    @patch('download_and_segregate_by_gas.get_retry_session')
    def test_empty_gas_dataframes_raises_runtime_error(self,
                                                       mock_get_retry_session,
                                                       mock_download_zip):
        mock_session = MagicMock()
        mock_session.__enter__.return_value = mock_session
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = [{'id': 'USA'}, {'id': 'IND'}]
        mock_session.get.return_value = mock_response
        mock_get_retry_session.return_value = mock_session

        # Simulate all downloads returning None (e.g., HTTP 404 or no relevant CSVs)
        mock_download_zip.return_value = None

        with tempfile.TemporaryDirectory() as tmp_dir:
            with patch.object(
                    download_and_segregate_by_gas, '__file__',
                    os.path.join(tmp_dir, 'download_and_segregate_by_gas.py')):
                with self.assertRaisesRegex(
                        RuntimeError, "No data was downloaded for gas: co2"):
                    download_and_segregate_by_gas.download_and_segregate_by_gas(
                    )
        self.assertEqual(mock_download_zip.call_count, 2)
        mock_session.__exit__.assert_called_once()

    def test_download_and_process_zip_404_returns_none(self):
        mock_session = MagicMock()
        mock_response_404 = MagicMock()
        mock_response_404.status_code = 404
        mock_response_404.raise_for_status.side_effect = (
            requests.exceptions.HTTPError(response=mock_response_404))
        mock_session.get.return_value = mock_response_404

        result = download_and_segregate_by_gas.download_and_process_zip(
            "http://example.com/test.zip", "USA", "co2", session=mock_session)
        self.assertIsNone(result)

    def test_download_and_process_zip_non_404_raises(self):
        mock_session = MagicMock()
        mock_response_500 = MagicMock()
        mock_response_500.status_code = 500
        mock_response_500.raise_for_status.side_effect = (
            requests.exceptions.HTTPError("500 Server Error",
                                          response=mock_response_500))
        mock_session.get.return_value = mock_response_500

        with self.assertRaises(requests.exceptions.HTTPError):
            download_and_segregate_by_gas.download_and_process_zip(
                "http://example.com/test.zip",
                "USA",
                "co2",
                session=mock_session)

    def test_download_and_process_zip_bad_zip_raises(self):
        mock_session = MagicMock()
        mock_response_ok = MagicMock()
        mock_response_ok.status_code = 200
        mock_response_ok.content = b"not a valid zip payload"
        mock_session.get.return_value = mock_response_ok

        with self.assertRaises(zipfile.BadZipFile):
            download_and_segregate_by_gas.download_and_process_zip(
                "http://example.com/test.zip",
                "USA",
                "co2",
                session=mock_session)

    def test_download_and_process_zip_no_matching_csv_raises(self):
        zip_buffer = io.BytesIO()
        with zipfile.ZipFile(zip_buffer, 'w', zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("other_metadata.csv", "col1,col2\n1,2\n")
            zf.writestr("readme.txt", "no country csv here")

        mock_session = MagicMock()
        mock_response_ok = MagicMock()
        mock_response_ok.status_code = 200
        mock_response_ok.content = zip_buffer.getvalue()
        mock_session.get.return_value = mock_response_ok

        with self.assertRaisesRegex(ValueError,
                                    "No matching country CSV files found"):
            download_and_segregate_by_gas.download_and_process_zip(
                "http://example.com/USA.zip",
                "USA",
                "co2",
                session=mock_session)

    def test_download_and_process_zip_empty_csv_raises(self):
        zip_buffer = io.BytesIO()
        with zipfile.ZipFile(zip_buffer, 'w', zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("country_agriculture_emissions.csv",
                        "iso3_country,gas,emissions_quantity\n")

        mock_session = MagicMock()
        mock_response_ok = MagicMock()
        mock_response_ok.status_code = 200
        mock_response_ok.content = zip_buffer.getvalue()
        mock_session.get.return_value = mock_response_ok

        with self.assertRaisesRegex(ValueError, "contained no rows"):
            download_and_segregate_by_gas.download_and_process_zip(
                "http://example.com/USA.zip",
                "USA",
                "co2",
                session=mock_session)

    def test_download_and_process_zip_redacts_url_in_logs_and_errors(self):
        zip_buffer = io.BytesIO()
        with zipfile.ZipFile(zip_buffer, 'w', zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("readme.txt", "no country csv")

        mock_session = MagicMock()
        mock_response_ok = MagicMock()
        mock_response_ok.status_code = 200
        mock_response_ok.content = zip_buffer.getvalue()
        mock_session.get.return_value = mock_response_ok

        dummy_param_val = "example" + "_param_123456"
        url_with_params = (
            f"http://example.com/USA.zip?api_key={dummy_param_val}&page=1")

        with patch.object(download_and_segregate_by_gas.logging,
                          'info') as mock_info:
            with self.assertRaises(ValueError) as ctx:
                download_and_segregate_by_gas.download_and_process_zip(
                    url_with_params, "USA", "co2", session=mock_session)

        self.assertNotIn(dummy_param_val, str(ctx.exception))
        self.assertIn("[REDACTED]", str(ctx.exception))
        logged_messages = " ".join(
            str(call.args[0]) for call in mock_info.call_args_list)
        self.assertNotIn(dummy_param_val, logged_messages)
        self.assertIn("[REDACTED]", logged_messages)

    def test_download_and_process_zip_valid_zip(self):
        zip_buffer = io.BytesIO()
        with zipfile.ZipFile(zip_buffer, 'w', zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("country_agriculture_emissions.csv",
                        "iso3_country,gas,emissions_quantity\nUSA,co2,100.5\n")
            zf.writestr("other_metadata.csv", "col1,col2\n1,2\n")
            zf.writestr("readme.txt", "ignore me")

        mock_session = MagicMock()
        mock_response_ok = MagicMock()
        mock_response_ok.status_code = 200
        mock_response_ok.content = zip_buffer.getvalue()
        mock_session.get.return_value = mock_response_ok

        df = download_and_segregate_by_gas.download_and_process_zip(
            "http://example.com/USA.zip", "USA", "co2", session=mock_session)
        self.assertIsNotNone(df)
        self.assertEqual(len(df), 1)
        self.assertEqual(df.loc[0, 'iso3_country'], 'USA')
        self.assertAlmostEqual(df.loc[0, 'emissions_quantity'], 100.5)

    def test_download_and_process_zip_saves_raw_zip(self):
        zip_buffer = io.BytesIO()
        with zipfile.ZipFile(zip_buffer, 'w', zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("country_agriculture_emissions.csv",
                        "iso3_country,gas,emissions_quantity\nUSA,co2,100.5\n")
        raw_payload = zip_buffer.getvalue()

        mock_session = MagicMock()
        mock_response_ok = MagicMock()
        mock_response_ok.status_code = 200
        mock_response_ok.content = raw_payload
        mock_session.get.return_value = mock_response_ok

        with tempfile.TemporaryDirectory() as tmp_dir:
            raw_dir = os.path.join(tmp_dir, 'raw_files')
            df = download_and_segregate_by_gas.download_and_process_zip(
                "http://example.com/USA.zip",
                "USA",
                "co2",
                session=mock_session,
                raw_dir=raw_dir)
            self.assertEqual(len(df), 1)
            saved_zip = os.path.join(raw_dir, 'co2', 'USA.zip')
            self.assertTrue(os.path.exists(saved_zip))
            with open(saved_zip, 'rb') as f:
                self.assertEqual(f.read(), raw_payload)

    def test_download_and_process_zip_saves_raw_error_bodies(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            raw_dir = os.path.join(tmp_dir, 'raw_files')

            # 1. HTTP 404 body saved before returning None
            mock_session = MagicMock()
            resp_404 = MagicMock()
            resp_404.status_code = 404
            resp_404.content = b"<Error><Code>NoSuchKey</Code></Error>"
            resp_404.raise_for_status.side_effect = (
                requests.exceptions.HTTPError(response=resp_404))
            mock_session.get.return_value = resp_404
            result = download_and_segregate_by_gas.download_and_process_zip(
                "http://example.com/XAD.zip",
                "XAD",
                "co2",
                session=mock_session,
                raw_dir=raw_dir)
            self.assertIsNone(result)
            with open(os.path.join(raw_dir, 'co2', 'XAD_http_404.body'),
                      'rb') as f:
                self.assertEqual(f.read(), resp_404.content)

            # 2. HTTP 500 body saved before raising HTTPError
            resp_500 = MagicMock()
            resp_500.status_code = 500
            resp_500.content = b"Internal Server Error"
            resp_500.raise_for_status.side_effect = (
                requests.exceptions.HTTPError("500 Server Error",
                                              response=resp_500))
            mock_session.get.return_value = resp_500
            with self.assertRaises(requests.exceptions.HTTPError):
                download_and_segregate_by_gas.download_and_process_zip(
                    "http://example.com/USA.zip",
                    "USA",
                    "co2",
                    session=mock_session,
                    raw_dir=raw_dir)
            with open(os.path.join(raw_dir, 'co2', 'USA_http_500.body'),
                      'rb') as f:
                self.assertEqual(f.read(), resp_500.content)

            # 3. BadZipFile payload saved before raising BadZipFile
            resp_bad_zip = MagicMock()
            resp_bad_zip.status_code = 200
            resp_bad_zip.content = b"corrupt zip bytes"
            mock_session.get.return_value = resp_bad_zip
            with self.assertRaises(zipfile.BadZipFile):
                download_and_segregate_by_gas.download_and_process_zip(
                    "http://example.com/BAD.zip",
                    "BAD",
                    "co2",
                    session=mock_session,
                    raw_dir=raw_dir)
            with open(os.path.join(raw_dir, 'co2', 'BAD.zip'), 'rb') as f:
                self.assertEqual(f.read(), b"corrupt zip bytes")

            # 4. Empty ZIP (no matching country CSV) saved before raising ValueError
            empty_buf = io.BytesIO()
            with zipfile.ZipFile(empty_buf, 'w', zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("readme.txt", "no country csv")
            resp_empty_zip = MagicMock()
            resp_empty_zip.status_code = 200
            resp_empty_zip.content = empty_buf.getvalue()
            mock_session.get.return_value = resp_empty_zip
            with self.assertRaises(ValueError):
                download_and_segregate_by_gas.download_and_process_zip(
                    "http://example.com/EMPTY.zip",
                    "EMPTY",
                    "co2",
                    session=mock_session,
                    raw_dir=raw_dir)
            with open(os.path.join(raw_dir, 'co2', 'EMPTY.zip'), 'rb') as f:
                self.assertEqual(f.read(), empty_buf.getvalue())

    @patch('download_and_segregate_by_gas.download_and_process_zip')
    @patch('download_and_segregate_by_gas.get_retry_session')
    def test_download_and_segregate_by_gas_happy_path(self,
                                                      mock_get_retry_session,
                                                      mock_download_zip):
        with tempfile.TemporaryDirectory() as tmp_dir:
            check_country_path = os.path.join(tmp_dir, 'check_country.csv')
            with open(check_country_path, 'w') as f:
                f.write("IND\n")

            mock_session = MagicMock()
            mock_session.__enter__.return_value = mock_session
            mock_response = MagicMock()
            mock_response.status_code = 200
            mock_response.content = b'[{"id": "USA"}]'
            mock_response.json.return_value = [{'id': 'USA'}]
            mock_session.get.return_value = mock_response
            mock_get_retry_session.return_value = mock_session

            def side_effect(url, iso, gas, session, raw_dir=None):
                if iso == 'USA':
                    return pd.DataFrame({
                        'iso3_country': ['USA', 'USA'],
                        'sector': ['agriculture', 'transportation'],
                        'subsector': ['cropland-fires', 'domestic-shipping'],
                        'start_time': [
                            '2020-01-01 00:00:00',
                            '2020-01-01 00:00:00',
                        ],
                        'gas': [gas, gas],
                        'emissions_quantity': [1e-7, 0.0],
                    })
                return None

            mock_download_zip.side_effect = side_effect

            with patch.object(
                    download_and_segregate_by_gas, '__file__',
                    os.path.join(tmp_dir, 'download_and_segregate_by_gas.py')):
                download_and_segregate_by_gas.download_and_segregate_by_gas(
                    min_countries_per_gas=1, max_404_skips_per_gas=1)

            raw_admins_path = os.path.join(tmp_dir, 'raw_files',
                                           'admins_level0.json')
            self.assertTrue(os.path.exists(raw_admins_path))
            with open(raw_admins_path, 'rb') as f:
                self.assertEqual(f.read(), b'[{"id": "USA"}]')

            output_dir = os.path.join(tmp_dir, 'input_files')
            for gas in ["co2", "ch4", "n2o", "co2e_20yr", "co2e_100yr"]:
                csv_path = os.path.join(output_dir, f"all_countries_{gas}.csv")
                tmp_path = f"{csv_path}.tmp"
                self.assertTrue(os.path.exists(csv_path))
                self.assertFalse(os.path.exists(tmp_path))
                with open(csv_path, 'r') as f:
                    content = f.read()
                self.assertIn("0.0000001", content)
                self.assertNotIn("1e-07", content)

            ghg_csv_path = os.path.join(output_dir,
                                        "greenhousegas_co2e_100yr.csv")
            self.assertTrue(os.path.exists(ghg_csv_path))
            ghg_df = pd.read_csv(ghg_csv_path, dtype=str)
            self.assertIn("co2e_100yr", set(ghg_df["gas"]))
            self.assertIn("sector_agriculture", set(ghg_df["gas"]))
            self.assertIn("sector_maritime", set(ghg_df["gas"]))
            self.assertIn("subsector_cropland-fires", set(ghg_df["gas"]))
            self.assertIn("subsector_shipping", set(ghg_df["gas"]))

            mock_session.__exit__.assert_called_once()

    @patch('download_and_segregate_by_gas.download_and_process_zip')
    @patch('download_and_segregate_by_gas.get_retry_session')
    def test_empty_zip_propagates_as_critical_error(self,
                                                    mock_get_retry_session,
                                                    mock_download_zip):
        mock_session = MagicMock()
        mock_session.__enter__.return_value = mock_session
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = [{'id': 'USA'}, {'id': 'IND'}]
        mock_session.get.return_value = mock_response
        mock_get_retry_session.return_value = mock_session

        def side_effect(url, iso, gas, session, raw_dir=None):
            if iso == 'USA':
                return pd.DataFrame({
                    'iso3_country': ['USA'],
                    'sector': ['agriculture'],
                    'subsector': ['cropland-fires'],
                    'start_time': ['2020-01-01 00:00:00'],
                    'gas': [gas],
                    'emissions_quantity': [10.0],
                })
            raise ValueError(
                f"No matching country CSV files found in zip for {iso} ({gas})")

        mock_download_zip.side_effect = side_effect

        with tempfile.TemporaryDirectory() as tmp_dir:
            with patch.object(
                    download_and_segregate_by_gas, '__file__',
                    os.path.join(tmp_dir, 'download_and_segregate_by_gas.py')):
                with self.assertRaisesRegex(
                        RuntimeError,
                        r"(?s)Critical download failures for co2.*No matching country CSV",
                ):
                    download_and_segregate_by_gas.download_and_segregate_by_gas(
                        min_countries_per_gas=1, max_404_skips_per_gas=5)

    @patch('download_and_segregate_by_gas.download_and_process_zip')
    @patch('download_and_segregate_by_gas.get_retry_session')
    def test_excessive_404_skips_raises_runtime_error(self,
                                                      mock_get_retry_session,
                                                      mock_download_zip):
        mock_session = MagicMock()
        mock_session.__enter__.return_value = mock_session
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = [
            {
                'id': 'USA'
            },
            {
                'id': 'IND'
            },
            {
                'id': 'DEU'
            },
        ]
        mock_session.get.return_value = mock_response
        mock_get_retry_session.return_value = mock_session

        def side_effect(url, iso, gas, session, raw_dir=None):
            if iso == 'USA':
                return pd.DataFrame({
                    'iso3_country': ['USA'],
                    'sector': ['agriculture'],
                    'subsector': ['cropland-fires'],
                    'start_time': ['2020-01-01 00:00:00'],
                    'gas': [gas],
                    'emissions_quantity': [10.0],
                })
            return None

        mock_download_zip.side_effect = side_effect

        with tempfile.TemporaryDirectory() as tmp_dir:
            with patch.object(
                    download_and_segregate_by_gas, '__file__',
                    os.path.join(tmp_dir, 'download_and_segregate_by_gas.py')):
                with self.assertRaisesRegex(
                        RuntimeError,
                        r"Too many 404 skips for gas co2: 2 exceeded maximum allowed \(1\).*DEU, IND",
                ):
                    download_and_segregate_by_gas.download_and_segregate_by_gas(
                        min_countries_per_gas=1, max_404_skips_per_gas=1)

    @patch('download_and_segregate_by_gas.download_and_process_zip')
    @patch('download_and_segregate_by_gas.get_retry_session')
    def test_below_min_countries_raises_runtime_error(self,
                                                      mock_get_retry_session,
                                                      mock_download_zip):
        mock_session = MagicMock()
        mock_session.__enter__.return_value = mock_session
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = [{'id': 'USA'}]
        mock_session.get.return_value = mock_response
        mock_get_retry_session.return_value = mock_session
        mock_download_zip.return_value = pd.DataFrame({
            'iso3_country': ['USA'],
            'sector': ['agriculture'],
            'subsector': ['cropland-fires'],
            'start_time': ['2020-01-01 00:00:00'],
            'gas': ['co2'],
            'emissions_quantity': [10.0],
        })

        with tempfile.TemporaryDirectory() as tmp_dir:
            with patch.object(
                    download_and_segregate_by_gas, '__file__',
                    os.path.join(tmp_dir, 'download_and_segregate_by_gas.py')):
                with self.assertRaisesRegex(
                        RuntimeError,
                        r"Insufficient country data downloaded for gas co2: 1 countries succeeded, below minimum required \(2\)",
                ):
                    download_and_segregate_by_gas.download_and_segregate_by_gas(
                        min_countries_per_gas=2, max_404_skips_per_gas=5)

    def test_generate_greenhousegas_input(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            raw_df = pd.DataFrame({
                'iso3_country': ['USA'] * 6,
                'sector': [
                    'transportation',
                    'transportation',
                    'waste',
                    'waste',
                    'agriculture',
                    'fluorinated-gases',
                ],
                'subsector': [
                    'domestic-shipping',
                    'international-shipping',
                    'domestic-wastewater-treatment-and-discharge',
                    'industrial-wastewater-treatment-and-discharge',
                    'net-soil-organic-carbon',
                    'fluorinated-gases',
                ],
                'start_time': ['2020-01-01 00:00:00'] * 6,
                'end_time': ['2020-12-31 00:00:00'] * 6,
                'gas': ['co2e_100yr'] * 6,
                'emissions_quantity': [10.0, 25.5, 5.0, 15.0, 100.0, 50.0],
            })
            download_and_segregate_by_gas.generate_greenhousegas_input(
                raw_df, tmp_dir)
            ghg_path = os.path.join(tmp_dir, 'greenhousegas_co2e_100yr.csv')
            ghg_df = pd.read_csv(ghg_path, dtype=str)
            ghg_map = dict(zip(ghg_df['gas'], ghg_df['emissions_quantity']))

            self.assertEqual(ghg_map['co2e_100yr'], '205.5')
            self.assertEqual(ghg_map['sector_maritime'], '35.5')
            self.assertEqual(ghg_map['subsector_shipping'], '35.5')
            self.assertEqual(
                ghg_map['subsector_wastewater-treatment-and-discharge'], '20')
            self.assertEqual(ghg_map['subsector_fluorinated-gases'], '50')
            # Unmapped keys must be filtered out
            self.assertNotIn('subsector_net-soil-organic-carbon', ghg_map)
            self.assertNotIn('sector_fluorinated-gases', ghg_map)

    def test_generate_greenhousegas_input_missing_columns_raises(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            bad_df = pd.DataFrame({
                'iso3_country': ['USA'],
                'start_time': ['2020-01-01 00:00:00'],
            })
            with self.assertRaisesRegex(
                    ValueError,
                    r'Missing required columns.*emissions_quantity.*sector.*subsector',
            ):
                download_and_segregate_by_gas.generate_greenhousegas_input(
                    bad_df, tmp_dir)

    def test_append_legacy_subsector_rollups(self):
        raw_df = pd.DataFrame({
            'iso3_country': ['USA'] * 5,
            'sector': [
                'transportation',
                'transportation',
                'waste',
                'waste',
                'agriculture',
            ],
            'subsector': [
                'domestic-shipping',
                'international-shipping',
                'domestic-wastewater-treatment-and-discharge',
                'industrial-wastewater-treatment-and-discharge',
                'cropland-fires',
            ],
            'start_time': ['2020-01-01 00:00:00'] * 5,
            'end_time': ['2020-12-31 00:00:00'] * 5,
            'gas': ['co2'] * 5,
            'emissions_quantity': ['10', '25.5', '5', '15', '100'],
        })
        rolled_df = download_and_segregate_by_gas.append_legacy_subsector_rollups(
            raw_df)
        sub_map = dict(
            zip(rolled_df['subsector'], rolled_df['emissions_quantity']))
        sec_map = dict(zip(rolled_df['subsector'], rolled_df['sector']))
        self.assertEqual(sub_map['shipping'], '35.5')
        self.assertEqual(sub_map['wastewater-treatment-and-discharge'], '20')
        self.assertEqual(sec_map['shipping'], '')
        self.assertEqual(sec_map['wastewater-treatment-and-discharge'], '')

    @patch('download_and_segregate_by_gas.download_and_segregate_by_gas')
    @patch('download_and_segregate_by_gas.log_util.install_redacting_filter')
    @patch('download_and_segregate_by_gas.logging.set_verbosity')
    def test_main_enables_info_logging_and_redaction(self, mock_set_verbosity,
                                                     mock_install_filter,
                                                     mock_download):
        download_and_segregate_by_gas.main([])
        mock_set_verbosity.assert_called_once_with(
            download_and_segregate_by_gas.logging.INFO)
        mock_install_filter.assert_called_once_with()
        mock_download.assert_called_once_with()


class PvMapAndFixturesTest(unittest.TestCase):
    """Static checks on PV maps and paired test_data/ fixtures."""

    def test_paired_test_data_fixtures_exist(self):
        for prefix in ('sectors', 'subsectors', 'greenhousegas'):
            for suffix in ('_input.csv', '_output.csv', '_output.tmcf'):
                path = os.path.join(TEST_DATA_DIR, f'{prefix}{suffix}')
                self.assertTrue(os.path.exists(path),
                                msg=f'Missing test fixture: {path}')

    def test_fluorinated_gases_deduplicated_in_fixtures(self):
        sectors_df = pd.read_csv(os.path.join(TEST_DATA_DIR,
                                              'sectors_output.csv'),
                                 dtype=str)
        self.assertFalse(
            sectors_df['variableMeasured'].str.contains(
                'FluorinatedGases').any(),
            'fluorinated-gases must be ignored in climate_pvmap_sectors.csv '
            'to avoid duplicate observations with climate_pvmap_subsectors.csv',
        )

        subsectors_df = pd.read_csv(os.path.join(TEST_DATA_DIR,
                                                 'subsectors_output.csv'),
                                    dtype=str,
                                    keep_default_na=False)
        fg = subsectors_df[subsectors_df['variableMeasured'].str.contains(
            'FluorinatedGases')]
        self.assertGreater(len(fg), 0)
        self.assertTrue((fg['measurementMethod'] == '').all())

    def test_pvmap_uniform_column_widths(self):
        for pvmap in (
                'climate_pvmap_sectors.csv',
                'climate_pvmap_subsectors.csv',
                'climate_pvmap_greenhousegas.csv',
        ):
            with open(os.path.join(SCRIPT_DIR, pvmap),
                      'r',
                      encoding='utf-8',
                      newline='') as f:
                widths = {len(row) for row in csv.reader(f) if row}
            self.assertEqual(len(widths),
                             1,
                             msg=f'Inconsistent column widths in {pvmap}: '
                             f'{sorted(widths)}')

    def test_validation_config_has_num_places_count_rule(self):
        config_path = os.path.join(SCRIPT_DIR, 'validation_config.json')
        with open(config_path, 'r', encoding='utf-8') as f:
            config = json.load(f)
        rules_by_id = {r['rule_id']: r for r in config['rules']}
        self.assertIn('check_num_places_count', rules_by_id)
        rule = rules_by_id['check_num_places_count']
        self.assertEqual(rule['validator'], 'NUM_PLACES_COUNT')
        self.assertEqual(rule['params'].get('minimum'), 240)

    def test_manifest_includes_raw_files_in_source_files(self):
        manifest_path = os.path.join(SCRIPT_DIR, 'manifest.json')
        with open(manifest_path, 'r', encoding='utf-8') as f:
            manifest = json.load(f)
        source_files = manifest['import_specifications'][0]['source_files']
        self.assertIn('raw_files/*', source_files)
        self.assertIn('raw_files/*/*', source_files)


if __name__ == '__main__':
    unittest.main()
