# Copyright 2021 Google LLC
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
"""Tests for process.py"""

import csv
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

from absl.testing import absltest
import requests

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, '..', '..', '..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from scripts.us_usda.quickstats import process
from scripts.us_usda.quickstats.process import QueryLimitExceededError
from scripts.us_usda.quickstats.process import QuickStatsClientError
from scripts.us_usda.quickstats.process import get_data
from scripts.us_usda.quickstats.process import get_param_values
from scripts.us_usda.quickstats.process import get_survey_county_data
from scripts.us_usda.quickstats.process import get_survey_state_data
from scripts.us_usda.quickstats.process import load_svs
from scripts.us_usda.quickstats.process import process_survey_data
from scripts.us_usda.quickstats.process import to_csv_rows
from scripts.us_usda.quickstats.process import write_csv


class ProcessTest(unittest.TestCase):

    def setUp(self):
        """Setup mock data and objects for the test."""
        process._CACHED_API_KEY = None
        process._HTTP_SESSION = None
        process._HTTP_SESSION_PID = None
        process.request_times.clear()
        self.mock_api_data = {
            'data': [{
                "short_desc": "CORN, GRAIN - ACRES HARVESTED",
                "domaincat_desc": "NOT SPECIFIED",
                "county_code": "001",
                "state_fips_code": "45",
                "year": "2024",
                "value": "15000",
            }, {
                "short_desc": "WHEAT - ACRES HARVESTED",
                "domaincat_desc": "",
                "county_code": "001",
                "state_fips_code": "45",
                "year": "2024",
                "value": "5000",
            }]
        }

    @mock.patch.object(process, 'get_data')
    @mock.patch.object(process, '_write_json_atomic')
    @mock.patch.object(process, 'get_usda_api_key', return_value='mock-api-key')
    def test_write_csv(self, mock_get_api_key, mock_write_json, mock_get_data):
        """Tests the write_csv function without making a real API call."""
        mock_get_data.return_value = self.mock_api_data

        expected_csv_rows = [{
            'variableMeasured': 'dcs:Area_Farm_CornForGrain',
            'observationDate': '2024',
            'observationAbout': 'dcid:geoId/45001',
            'value': 15000,
            'unit': 'dcs:Acre'
        }, {
            'variableMeasured': 'dcs:Area_Farm_WheatForGrain',
            'observationDate': '2024',
            'observationAbout': 'dcid:geoId/45001',
            'value': 5000,
            'unit': 'dcs:Acre'
        }]
        api_data = get_survey_county_data(2025,
                                          'ABBEVILLE',
                                          'testdata',
                                          mode='',
                                          api_key_path='mock-api-key-path')

        self.assertEqual(len(api_data['data']), 2)

        svs = load_svs()
        csv_rows = to_csv_rows(api_data, svs)
        self.assertEqual(csv_rows, expected_csv_rows)

        out = io.StringIO()
        write_csv(out, csv_rows)

        expected_csv_output = """variableMeasured,observationDate,observationAbout,value,unit
dcs:Area_Farm_CornForGrain,2024,dcid:geoId/45001,15000,dcs:Acre
dcs:Area_Farm_WheatForGrain,2024,dcid:geoId/45001,5000,dcs:Acre
"""
        self.assertEqual(expected_csv_output, out.getvalue())

    @mock.patch.object(process, '_get_http_session')
    @mock.patch.object(process, 'is_rate_limited', return_value=False)
    def test_get_data_400_no_data_found(self, mock_rate_limit, mock_session):
        """Tests that get_data returns {'data': []} cleanly when API returns 400 'no data found'."""
        mock_resp = mock.Mock()
        mock_resp.status_code = 400
        mock_resp.json.return_value = {
            "error": ["bad request - unsupported query / no data found"]
        }
        mock_session.return_value.get.return_value = mock_resp

        result = get_data({
            'source_desc': 'SURVEY',
            'year': 2024,
            'county_name': 'FAKECOUNTY'
        })
        self.assertEqual(result, {'data': []})

    @mock.patch.object(process, '_get_http_session')
    @mock.patch.object(process, 'is_rate_limited', return_value=False)
    def test_get_data_400_invalid_query(self, mock_rate_limit, mock_session):
        """Tests that get_data returns {'data': []} cleanly when API returns 400 'invalid query' (e.g. WASHABAUGH)."""
        mock_resp = mock.Mock()
        mock_resp.status_code = 400
        mock_resp.json.return_value = {"error": ["bad request - invalid query"]}
        mock_session.return_value.get.return_value = mock_resp

        result = get_data({
            'source_desc': 'SURVEY',
            'year': 2024,
            'county_name': 'WASHABAUGH'
        })
        self.assertEqual(result, {'data': []})

    @mock.patch.object(process, '_get_http_session')
    @mock.patch.object(process, 'is_rate_limited', return_value=False)
    def test_get_data_400_exceeds_limit_raises_query_limit_error(
            self, mock_rate_limit, mock_session):
        """Tests that 400 'exceeds limit=50000' raises QueryLimitExceededError instead of returning empty data."""
        mock_resp = mock.Mock()
        mock_resp.status_code = 400
        mock_resp.text = '{"error": ["bad request - exceeds limit=50000"]}'
        mock_resp.json.return_value = {
            "error": ["bad request - exceeds limit=50000"]
        }
        mock_session.return_value.get.return_value = mock_resp

        with self.assertRaises(QueryLimitExceededError):
            get_data({
                'key': 'super-secret-token-12345',
                'source_desc': 'SURVEY',
                'agg_level_desc': 'COUNTY',
                'year': 2024,
                'state_alpha': 'TX',
            })

    @mock.patch('retry.api.time.sleep')
    @mock.patch.object(process, '_get_http_session')
    @mock.patch.object(process, 'is_rate_limited', return_value=False)
    def test_get_data_400_invalid_api_key_raises(self, mock_rate_limit,
                                                 mock_session,
                                                 mock_retry_sleep):
        """Tests that 400 'bad request - invalid api key' raises QuickStatsClientError without retrying."""
        secret_key = 'INVALID-SECRET-KEY-999'
        process._CACHED_API_KEY = secret_key
        mock_resp = mock.Mock()
        mock_resp.status_code = 400
        mock_resp.text = f'{{"error": ["bad request - invalid api key {secret_key}"]}}'
        mock_resp.json.return_value = {
            "error": [f"bad request - invalid api key {secret_key}"]
        }
        mock_session.return_value.get.return_value = mock_resp

        with self.assertRaises(QuickStatsClientError) as ctx:
            get_data({
                'key': secret_key,
                'source_desc': 'SURVEY',
                'year': 2024,
                'state_alpha': 'SC',
            })
        self.assertNotIn(secret_key, str(ctx.exception))
        self.assertEqual(mock_session.return_value.get.call_count, 1)
        mock_retry_sleep.assert_not_called()

    @mock.patch('retry.api.time.sleep')
    @mock.patch.object(process, '_get_http_session')
    @mock.patch.object(process, 'is_rate_limited', return_value=False)
    def test_get_data_permanent_4xx_raises_without_retry(
            self, mock_rate_limit, mock_session, mock_retry_sleep):
        """Tests that HTTP 401/403/404 responses raise QuickStatsClientError without retrying."""
        secret_key = 'SECRET-KEY-4XX-TEST'
        process._CACHED_API_KEY = secret_key
        for status_code in (401, 403, 404):
            with self.subTest(status_code=status_code):
                mock_session.return_value.get.reset_mock()
                mock_retry_sleep.reset_mock()
                mock_resp = mock.Mock()
                mock_resp.status_code = status_code
                mock_resp.text = f'{{"error": ["status {status_code} {secret_key}"]}}'
                mock_session.return_value.get.return_value = mock_resp

                with self.assertRaises(QuickStatsClientError) as ctx:
                    get_data({
                        'key': secret_key,
                        'source_desc': 'SURVEY',
                        'year': 2024,
                        'state_alpha': 'SC',
                    })
                self.assertNotIn(secret_key, str(ctx.exception))
                self.assertEqual(mock_session.return_value.get.call_count, 1)
                mock_retry_sleep.assert_not_called()

    @mock.patch('retry.api.time.sleep')
    @mock.patch.object(process, '_get_http_session')
    @mock.patch.object(process, 'is_rate_limited', return_value=False)
    def test_get_data_429_retries_as_transient(self, mock_rate_limit,
                                               mock_session, mock_retry_sleep):
        """Tests that HTTP 429 Too Many Requests is retried as a transient RequestException."""
        mock_resp = mock.Mock()
        mock_resp.status_code = 429
        mock_resp.raise_for_status.side_effect = requests.exceptions.HTTPError(
            '429 Client Error: Too Many Requests')
        mock_session.return_value.get.return_value = mock_resp

        with self.assertRaises(requests.exceptions.RequestException):
            get_data({
                'key': 'mock-api-key',
                'source_desc': 'SURVEY',
                'year': 2024,
                'state_alpha': 'SC',
            })
        self.assertEqual(mock_session.return_value.get.call_count,
                         process.RETRY_TRIES)

    @mock.patch('retry.api.time.sleep')
    @mock.patch.object(process, '_get_http_session')
    @mock.patch.object(process, 'is_rate_limited', return_value=False)
    def test_get_data_500_raises_error_and_redacts_api_key(
            self, mock_rate_limit, mock_session, mock_retry_sleep):
        """Tests that get_data retries 504/500 errors, raises RequestException, and redacts the API key."""
        secret_key = 'SECRET-USDA-KEY-987654321'
        process._CACHED_API_KEY = secret_key
        mock_resp = mock.Mock()
        mock_resp.status_code = 504
        mock_resp.raise_for_status.side_effect = requests.exceptions.HTTPError(
            f'504 Server Error: Gateway Timeout for url: '
            f'https://quickstats.nass.usda.gov/api/api_GET?key={secret_key}&year=2026'
        )
        mock_session.return_value.get.return_value = mock_resp

        with self.assertRaises(requests.exceptions.RequestException) as ctx:
            get_data({
                'key': secret_key,
                'source_desc': 'SURVEY',
                'year': 2026,
                'state_alpha': 'NH',
            })

        self.assertNotIn(secret_key, str(ctx.exception))
        self.assertIn('[REDACTED]', str(ctx.exception))
        self.assertEqual(mock_session.return_value.get.call_count,
                         process.RETRY_TRIES)

    @mock.patch.object(process, 'get_data', return_value=None)
    @mock.patch.object(process, 'get_usda_api_key', return_value='mock-api-key')
    def test_get_survey_county_data_none_raises(self, mock_key, mock_get_data):
        """Tests that get_survey_county_data raises RuntimeError if get_data returns None."""
        with self.assertRaises(RuntimeError):
            get_survey_county_data(2025,
                                   'FAKECOUNTY',
                                   'testdata',
                                   mode='',
                                   api_key_path='mock-api-key-path')

    @mock.patch.object(process, 'get_data')
    @mock.patch.object(process,
                       'get_param_values',
                       return_value=['ABBEVILLE', 'AIKEN'])
    @mock.patch.object(process, 'get_usda_api_key', return_value='mock-api-key')
    def test_state_query_falls_back_to_counties_on_limit_exceeded(
            self, mock_key, mock_param_values, mock_get_data):
        """Tests automatic fallback to per-county queries when a state exceeds QuickStats' 50k limit."""
        mock_get_data.side_effect = [
            QueryLimitExceededError('exceeds limit=50000'),
            {
                'data': [self.mock_api_data['data'][0]]
            },
            {
                'data': [self.mock_api_data['data'][1]]
            },
        ]

        with tempfile.TemporaryDirectory() as tmpdir:
            result = get_survey_state_data(2024,
                                           'SC',
                                           tmpdir,
                                           mode='',
                                           api_key_path='mock-api-key-path')
            self.assertEqual(len(result['data']), 2)
            mock_param_values.assert_called_once_with('county_name',
                                                      'mock-api-key-path',
                                                      source_desc='SURVEY',
                                                      agg_level_desc='COUNTY',
                                                      year=2024,
                                                      state_alpha='SC')

    @mock.patch.object(process.time, 'sleep')
    @mock.patch.object(process, '_execute_partition_batch')
    def test_two_pass_retry_recovers_transient_state_failure(
            self, mock_exec_batch, mock_sleep):
        """Tests that a state failing in pass 1 is retried in pass 2 and succeeds."""

        def side_effect(partitions, year, svs, input_dir, reuse_existing, *args,
                        **kwargs):
            if not reuse_existing:
                parts_dir = process.get_parts_dir(input_dir, year)
                with open(f'{parts_dir}/SC.csv', 'w', newline='') as f:
                    write_csv(f, to_csv_rows(self.mock_api_data, svs))
                return [('SC', True, ''), ('NH', False, '504 Gateway Timeout')]
            self.assertEqual(partitions, ['NH'])
            return [('NH', True, '')]

        mock_exec_batch.side_effect = side_effect
        svs = load_svs()

        with tempfile.TemporaryDirectory() as tmpdir:
            in_dir = os.path.join(tmpdir, 'input')
            out_dir = os.path.join(tmpdir, 'output')
            process_survey_data(2024,
                                svs,
                                in_dir,
                                out_dir,
                                mode='',
                                api_key_path='mock-api-key-path',
                                states=['SC', 'NH'])

            self.assertEqual(mock_exec_batch.call_count, 2)
            mock_sleep.assert_called_once_with(
                process.SECOND_PASS_COOLDOWN_SECONDS)
            agg_csv = os.path.join(out_dir, 'ag-2024.csv')
            self.assertTrue(os.path.exists(agg_csv))
            with open(agg_csv, newline='') as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), 2)

    @mock.patch.object(process, '_execute_partition_batch')
    def test_stale_part_csvs_cleaned_before_run(self, mock_exec_batch):
        """Tests that leftover .csv files in parts/{year} are cleared before a new run."""

        def side_effect(partitions, year, svs, input_dir, reuse_existing, *args,
                        **kwargs):
            parts_dir = process.get_parts_dir(input_dir, year)
            with open(f'{parts_dir}/SC.csv', 'w', newline='') as f:
                write_csv(f, [to_csv_rows(self.mock_api_data, svs)[0]])
            return [('SC', True, '')]

        mock_exec_batch.side_effect = side_effect
        svs = load_svs()

        with tempfile.TemporaryDirectory() as tmpdir:
            in_dir = os.path.join(tmpdir, 'input')
            out_dir = os.path.join(tmpdir, 'output')
            stale_dir = process.get_parts_dir(in_dir, 2024)
            os.makedirs(stale_dir, exist_ok=True)
            with open(f'{stale_dir}/STALE.csv', 'w', newline='') as f:
                write_csv(f, [{
                    'variableMeasured': 'dcs:Count_Farm',
                    'observationDate': '2024',
                    'observationAbout': 'dcid:geoId/99999',
                    'value': 999,
                    'unit': '',
                }])

            process_survey_data(2024,
                                svs,
                                in_dir,
                                out_dir,
                                mode='',
                                api_key_path='mock-api-key-path',
                                states=['SC'])

            with open(os.path.join(out_dir, 'ag-2024.csv'), newline='') as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]['observationAbout'], 'dcid:geoId/45001')

    @mock.patch.object(process.time, 'sleep')
    @mock.patch.object(process, 'get_data')
    @mock.patch.object(process, 'get_usda_api_key', return_value='mock-api-key')
    def test_stale_response_jsons_cleaned_before_download_run(
            self, mock_key, mock_get_data, mock_sleep):
        """Tests that prior-run response JSONs are cleared so Pass 2 retries API instead of reading stale cache."""
        mock_get_data.side_effect = requests.exceptions.RequestException(
            '504 Gateway Timeout')
        svs = load_svs()

        with tempfile.TemporaryDirectory() as tmpdir:
            in_dir = os.path.join(tmpdir, 'input')
            out_dir = os.path.join(tmpdir, 'output')
            resp_dir = process.get_response_dir(in_dir, 2024)
            os.makedirs(resp_dir, exist_ok=True)
            with open(os.path.join(resp_dir, 'NH.json'), 'w') as f:
                json.dump(self.mock_api_data, f)
            with open(os.path.join(resp_dir, 'ORPHAN.json'), 'w') as f:
                json.dump(self.mock_api_data, f)

            with self.assertRaises(RuntimeError):
                process_survey_data(2024,
                                    svs,
                                    in_dir,
                                    out_dir,
                                    mode='',
                                    api_key_path='mock-api-key-path',
                                    states=['NH'])

            self.assertFalse(os.path.exists(os.path.join(resp_dir, 'NH.json')))
            self.assertFalse(
                os.path.exists(os.path.join(resp_dir, 'ORPHAN.json')))
            self.assertEqual(mock_get_data.call_count, 2)

    def test_http_session_reused_within_process_and_reset_on_fork(self):
        """Tests fork-safe per-PID requests.Session caching."""
        s1 = process._get_http_session()
        s2 = process._get_http_session()
        self.assertIs(s1, s2)
        process._HTTP_SESSION_PID = -1
        s3 = process._get_http_session()
        self.assertIsNot(s1, s3)

    @mock.patch.object(process.time, 'sleep')
    @mock.patch.object(process, '_execute_partition_batch')
    def test_two_pass_retry_raises_when_second_pass_also_fails(
            self, mock_exec_batch, mock_sleep):
        """Tests that persistent failure across both passes raises RuntimeError (no silent data loss)."""
        mock_exec_batch.side_effect = [
            [('SC', True, ''), ('NH', False, '504 Gateway Timeout')],
            [('NH', False, '504 Gateway Timeout')],
        ]
        svs = load_svs()

        with tempfile.TemporaryDirectory() as tmpdir:
            with self.assertRaises(RuntimeError):
                process_survey_data(2026,
                                    svs,
                                    os.path.join(tmpdir, 'input'),
                                    os.path.join(tmpdir, 'output'),
                                    mode='',
                                    api_key_path='mock-api-key-path',
                                    states=['SC', 'NH'])

    @mock.patch('retry.api.time.sleep')
    @mock.patch.object(process, '_get_http_session')
    @mock.patch.object(process, 'is_rate_limited', return_value=False)
    @mock.patch.object(process, 'get_usda_api_key', return_value='mock-api-key')
    def test_get_param_values_raises_on_504_instead_of_empty_list(
            self, mock_key, mock_rate_limit, mock_session, mock_retry_sleep):
        """Tests that get_param_values raises RuntimeError on 504 instead of silently returning []."""
        mock_resp = mock.Mock()
        mock_resp.status_code = 504
        mock_resp.raise_for_status.side_effect = requests.exceptions.HTTPError(
            '504 Gateway Timeout')
        mock_session.return_value.get.return_value = mock_resp

        with self.assertRaises(RuntimeError):
            get_param_values('state_alpha', 'mock-api-key-path')

    @mock.patch('retry.api.time.sleep')
    @mock.patch.object(process, '_get_http_session')
    @mock.patch.object(process, 'is_rate_limited', return_value=False)
    @mock.patch.object(process,
                       'get_usda_api_key',
                       return_value='SECRET-PARAM-KEY')
    def test_get_param_values_permanent_4xx_raises_without_retry(
            self, mock_key, mock_rate_limit, mock_session, mock_retry_sleep):
        """Tests that get_param_values raises QuickStatsClientError without retrying on 400/401/403/404."""
        secret_key = 'SECRET-PARAM-KEY'
        process._CACHED_API_KEY = secret_key
        cases = [
            (400, f'{{"bad_param": ["no value {secret_key}"]}}', {
                'bad_param': [f'no value {secret_key}']
            }),
            (401, f'{{"error": ["unauthorized {secret_key}"]}}', {
                'error': [f'unauthorized {secret_key}']
            }),
            (403, f'{{"error": ["forbidden {secret_key}"]}}', {
                'error': [f'forbidden {secret_key}']
            }),
            (404, f'{{"error": ["Page Not Found {secret_key}"]}}', {
                'error': [f'Page Not Found {secret_key}']
            }),
        ]
        for status_code, body_text, body_json in cases:
            with self.subTest(status_code=status_code):
                mock_session.return_value.get.reset_mock()
                mock_retry_sleep.reset_mock()
                mock_resp = mock.Mock()
                mock_resp.status_code = status_code
                mock_resp.text = body_text
                mock_resp.json.return_value = body_json
                mock_session.return_value.get.return_value = mock_resp

                with self.assertRaises(QuickStatsClientError) as ctx:
                    get_param_values('state_alpha', 'mock-api-key-path')
                self.assertNotIn(secret_key, str(ctx.exception))
                self.assertEqual(mock_session.return_value.get.call_count, 1)
                mock_retry_sleep.assert_not_called()

    @mock.patch('retry.api.time.sleep')
    @mock.patch.object(process, '_get_http_session')
    @mock.patch.object(process, 'is_rate_limited', return_value=False)
    @mock.patch.object(process, 'get_usda_api_key', return_value='mock-api-key')
    def test_get_param_values_429_retries_as_transient(self, mock_key,
                                                       mock_rate_limit,
                                                       mock_session,
                                                       mock_retry_sleep):
        """Tests that get_param_values retries HTTP 429 as a transient failure."""
        mock_resp = mock.Mock()
        mock_resp.status_code = 429
        mock_resp.raise_for_status.side_effect = requests.exceptions.HTTPError(
            '429 Client Error: Too Many Requests')
        mock_session.return_value.get.return_value = mock_resp

        with self.assertRaises(RuntimeError) as ctx:
            get_param_values('state_alpha', 'mock-api-key-path')
        self.assertNotIsInstance(ctx.exception, QuickStatsClientError)
        self.assertEqual(mock_session.return_value.get.call_count,
                         process.RETRY_TRIES)

    @mock.patch('retry.api.time.sleep')
    @mock.patch.object(process.time, 'sleep')
    @mock.patch.object(process, '_get_http_session')
    @mock.patch.object(process, 'is_rate_limited', return_value=False)
    @mock.patch.object(process,
                       'get_usda_api_key',
                       return_value='INVALID-KEY-401')
    def test_permanent_client_error_skips_second_pass_retry(
            self, mock_key, mock_rate_limit, mock_session, mock_cooldown_sleep,
            mock_retry_sleep):
        """Tests that permanent 4xx client errors fail fast without Pass 1 retries or Pass 2 cooldown."""
        mock_resp = mock.Mock()
        mock_resp.status_code = 401
        mock_resp.text = '{"error": ["unauthorized"]}'
        mock_session.return_value.get.return_value = mock_resp
        svs = load_svs()

        with tempfile.TemporaryDirectory() as tmpdir:
            with self.assertRaises(RuntimeError):
                process_survey_data(2024,
                                    svs,
                                    os.path.join(tmpdir, 'input'),
                                    os.path.join(tmpdir, 'output'),
                                    mode='',
                                    api_key_path='mock-api-key-path',
                                    states=['SC'])

        self.assertEqual(mock_session.return_value.get.call_count, 1)
        mock_retry_sleep.assert_not_called()
        mock_cooldown_sleep.assert_not_called()

    def test_process_mode_spawn_workers_read_cached_json_without_api(self):
        """Tests that mode='process' propagates to spawned pool workers without relying on flags."""
        svs = load_svs()
        spawn_ctx = process.multiprocessing.get_context('spawn')

        with tempfile.TemporaryDirectory() as tmpdir:
            in_dir = os.path.join(tmpdir, 'input')
            out_dir = os.path.join(tmpdir, 'output')
            resp_dir = process.get_response_dir(in_dir, 2024)
            os.makedirs(resp_dir, exist_ok=True)
            with open(os.path.join(resp_dir, 'SC.json'), 'w') as f:
                json.dump({'data': [self.mock_api_data['data'][0]]}, f)
            with open(os.path.join(resp_dir, 'NC.json'), 'w') as f:
                json.dump(
                    {
                        'data': [{
                            **self.mock_api_data['data'][1],
                            'state_fips_code':
                                '37',
                        }]
                    }, f)

            with mock.patch.object(process.multiprocessing,
                                   'Pool',
                                   side_effect=spawn_ctx.Pool):
                process_survey_data(2024,
                                    svs,
                                    in_dir,
                                    out_dir,
                                    mode='process',
                                    api_key_path='mock-api-key-path')

            agg_csv = os.path.join(out_dir, 'ag-2024.csv')
            self.assertTrue(os.path.exists(agg_csv))
            with open(agg_csv, newline='') as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), 2)

    @mock.patch('retry.api.time.sleep')
    @mock.patch.object(process, 'get_param_values')
    @mock.patch.object(process, '_get_http_session')
    @mock.patch.object(process, 'is_rate_limited', return_value=False)
    @mock.patch.object(process, 'get_usda_api_key', return_value='mock-api-key')
    def test_get_data_400_rate_limit_retries_without_county_fanout(
            self, mock_key, mock_rate_limit, mock_session, mock_param_values,
            mock_retry_sleep):
        """Tests that 400 rate-limit errors back off/retry and never fan out to counties."""
        messages = [
            'API key rate limit exceeded',
            'bad request - too many requests',
            'request throttled due to rate-limit',
        ]
        for msg in messages:
            with self.subTest(msg=msg):
                mock_session.return_value.get.reset_mock()
                mock_param_values.reset_mock()
                mock_retry_sleep.reset_mock()
                mock_resp = mock.Mock()
                mock_resp.status_code = 400
                mock_resp.text = json.dumps({'error': [msg]})
                mock_resp.json.return_value = {'error': [msg]}
                mock_session.return_value.get.return_value = mock_resp

                with tempfile.TemporaryDirectory() as tmpdir:
                    with self.assertRaises(RuntimeError) as ctx:
                        get_survey_state_data(2024,
                                              'TX',
                                              tmpdir,
                                              mode='',
                                              api_key_path='mock-api-key-path')
                self.assertNotIsInstance(ctx.exception, QuickStatsClientError)
                self.assertEqual(mock_session.return_value.get.call_count,
                                 process.RETRY_TRIES)
                mock_param_values.assert_not_called()

    @mock.patch('retry.api.time.sleep')
    @mock.patch.object(process, 'get_param_values')
    @mock.patch.object(process, '_get_http_session')
    @mock.patch.object(process, 'is_rate_limited', return_value=False)
    @mock.patch.object(process, 'get_usda_api_key', return_value='mock-api-key')
    def test_get_data_400_quota_or_non_row_limit_fails_fast_without_county_fanout(
            self, mock_key, mock_rate_limit, mock_session, mock_param_values,
            mock_retry_sleep):
        """Tests that non-row-limit 400s containing limit/exceed/too many fail fast without county fan-out."""
        messages = [
            'API key quota limit exceeded',
            'daily quota exceeded',
            'API key rate/quota limit error',
            'exceeds maximum query parameter limit',
            'too many parameters in query',
        ]
        for msg in messages:
            with self.subTest(msg=msg):
                mock_session.return_value.get.reset_mock()
                mock_param_values.reset_mock()
                mock_retry_sleep.reset_mock()
                mock_resp = mock.Mock()
                mock_resp.status_code = 400
                mock_resp.text = json.dumps({'error': [msg]})
                mock_resp.json.return_value = {'error': [msg]}
                mock_session.return_value.get.return_value = mock_resp

                with tempfile.TemporaryDirectory() as tmpdir:
                    with self.assertRaises(QuickStatsClientError):
                        get_survey_state_data(2024,
                                              'TX',
                                              tmpdir,
                                              mode='',
                                              api_key_path='mock-api-key-path')
                self.assertEqual(mock_session.return_value.get.call_count, 1)
                mock_retry_sleep.assert_not_called()
                mock_param_values.assert_not_called()

    @mock.patch.object(process, '_get_http_session')
    @mock.patch.object(process, 'is_rate_limited', return_value=False)
    def test_get_data_400_row_limit_variants_raise_query_limit_error(
            self, mock_rate_limit, mock_session):
        """Tests that QuickStats 50,000-row limit message variants raise QueryLimitExceededError."""
        messages = [
            'exceeds limit = 50000',
            'bad request - exceeds limit: 50,000',
            'query returns too many records',
        ]
        for msg in messages:
            with self.subTest(msg=msg):
                mock_resp = mock.Mock()
                mock_resp.status_code = 400
                mock_resp.text = json.dumps({'error': [msg]})
                mock_resp.json.return_value = {'error': [msg]}
                mock_session.return_value.get.return_value = mock_resp

                with self.assertRaises(QueryLimitExceededError):
                    get_data({
                        'key': 'mock-key',
                        'source_desc': 'SURVEY',
                        'year': 2024,
                        'state_alpha': 'TX',
                    })

    @mock.patch.object(process, 'get_data')
    @mock.patch.object(process, 'get_param_values')
    @mock.patch.object(process, 'get_usda_api_key', return_value='mock-api-key')
    def test_county_limit_exceeded_falls_back_to_commodities(
            self, mock_key, mock_param_values, mock_get_data):
        """Tests that a single county hitting the 50k cap falls back to per-commodity queries."""
        corn_row = self.mock_api_data['data'][0]
        wheat_row = self.mock_api_data['data'][1]
        aiken_row = {
            **corn_row,
            'county_code': '003',
            'value': '9000',
        }

        def param_values_side_effect(param, api_key_path, **kwargs):
            self.assertEqual(api_key_path, 'mock-api-key-path')
            if param == 'county_name':
                return ['ABBEVILLE', 'AIKEN']
            if param == 'commodity_desc':
                self.assertEqual(
                    kwargs, {
                        'source_desc': 'SURVEY',
                        'agg_level_desc': 'COUNTY',
                        'year': 2024,
                        'state_alpha': 'SC',
                        'county_name': 'ABBEVILLE',
                    })
                return ['CORN', 'WHEAT']
            raise AssertionError(f'Unexpected param: {param}')

        mock_param_values.side_effect = param_values_side_effect
        mock_get_data.side_effect = [
            QueryLimitExceededError('state exceeds limit=50000'),
            QueryLimitExceededError('county exceeds limit=50000'),
            {
                'data': [corn_row]
            },
            {
                'data': [wheat_row]
            },
            {
                'data': [aiken_row]
            },
        ]

        svs = load_svs()
        with tempfile.TemporaryDirectory() as tmpdir:
            in_dir = os.path.join(tmpdir, 'input')
            out_dir = os.path.join(tmpdir, 'output')
            result = get_survey_state_data(2024,
                                           'SC',
                                           in_dir,
                                           mode='',
                                           api_key_path='mock-api-key-path')
            self.assertEqual(len(result['data']), 3)

            resp_dir = process.get_response_dir(in_dir, 2024)
            self.assertTrue(
                os.path.exists(
                    os.path.join(resp_dir,
                                 'SC_ABBEVILLE__commodity_CORN.json')))
            self.assertTrue(
                os.path.exists(
                    os.path.join(resp_dir,
                                 'SC_ABBEVILLE__commodity_WHEAT.json')))
            self.assertTrue(
                os.path.exists(os.path.join(resp_dir, 'SC_AIKEN.json')))
            self.assertFalse(
                os.path.exists(os.path.join(resp_dir, 'SC_ABBEVILLE.json')))

            # Verify mode='process' aggregates all county + commodity response files.
            process_survey_data(2024,
                                svs,
                                in_dir,
                                out_dir,
                                mode='process',
                                api_key_path='mock-api-key-path')
            with open(os.path.join(out_dir, 'ag-2024.csv'), newline='') as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), 3)

    @mock.patch.object(process, 'QUICKSTATS_ROW_LIMIT', 2)
    @mock.patch.object(process, 'get_data')
    @mock.patch.object(process, 'get_param_values')
    @mock.patch.object(process, 'get_usda_api_key', return_value='mock-api-key')
    def test_county_row_cap_response_triggers_commodity_fallback(
            self, mock_key, mock_param_values, mock_get_data):
        """Tests that a county returning >= QUICKSTATS_ROW_LIMIT rows triggers commodity fallback."""
        mock_param_values.side_effect = [
            ['ABBEVILLE'],
            ['CORN', 'WHEAT'],
        ]
        mock_get_data.side_effect = [
            QueryLimitExceededError('state exceeds limit'),
            # County returns 2 rows (== mocked QUICKSTATS_ROW_LIMIT) -> must split
            {
                'data': self.mock_api_data['data']
            },
            {
                'data': [self.mock_api_data['data'][0]]
            },
            {
                'data': [self.mock_api_data['data'][1]]
            },
        ]

        with tempfile.TemporaryDirectory() as tmpdir:
            result = get_survey_state_data(2024,
                                           'SC',
                                           tmpdir,
                                           mode='',
                                           api_key_path='mock-api-key-path')
            self.assertEqual(len(result['data']), 2)
            self.assertEqual(mock_param_values.call_count, 2)

    @mock.patch.object(process.time, 'sleep')
    @mock.patch.object(process, 'get_data')
    @mock.patch.object(process, 'get_param_values')
    @mock.patch.object(process, 'get_usda_api_key', return_value='mock-api-key')
    def test_unrecoverable_commodity_limit_exceeded_skips_second_pass(
            self, mock_key, mock_param_values, mock_get_data, mock_sleep):
        """Tests that QueryLimitExceededError at the commodity leaf fails fast without 300s cooldown."""
        mock_param_values.side_effect = [
            ['ABBEVILLE'],
            ['CORN'],
        ]
        mock_get_data.side_effect = QueryLimitExceededError(
            'exceeds limit=50000')
        svs = load_svs()

        with tempfile.TemporaryDirectory() as tmpdir:
            with self.assertRaises(RuntimeError):
                process_survey_data(2024,
                                    svs,
                                    os.path.join(tmpdir, 'input'),
                                    os.path.join(tmpdir, 'output'),
                                    mode='',
                                    api_key_path='mock-api-key-path',
                                    states=['SC'])
        mock_sleep.assert_not_called()

    @mock.patch.object(process.logging, 'warning')
    @mock.patch.object(process, 'get_data')
    @mock.patch.object(process, 'get_usda_api_key', return_value='mock-api-key')
    def test_missing_data_key_logs_warning_and_returns_empty(
            self, mock_key, mock_get_data, mock_warning):
        """Tests that a JSON payload missing 'data' logs a warning and returns {'data': []}."""
        mock_get_data.return_value = {'status': 'unexpected'}

        with tempfile.TemporaryDirectory() as tmpdir:
            result = get_survey_state_data(2024,
                                           'SC',
                                           tmpdir,
                                           mode='',
                                           api_key_path='mock-api-key-path')
            self.assertEqual(result, {'data': []})
            self.assertTrue(
                any("missing 'data'" in str(call.args[0])
                    for call in mock_warning.call_args_list),
                f'Expected warning about missing data key, got: {mock_warning.call_args_list}',
            )

            # Re-reading the same file in process mode also logs a warning.
            mock_warning.reset_mock()
            proc_result = get_survey_state_data(
                2024,
                'SC',
                tmpdir,
                mode='process',
                api_key_path='mock-api-key-path')
            self.assertEqual(proc_result, {'data': []})
            self.assertTrue(
                any("missing 'data'" in str(call.args[0])
                    for call in mock_warning.call_args_list))

            # Normal empty payload {'data': []} should NOT log a warning.
            mock_warning.reset_mock()
            mock_get_data.return_value = {'data': []}
            empty_result = get_survey_state_data(
                2024, 'NC', tmpdir, mode='', api_key_path='mock-api-key-path')
            self.assertEqual(empty_result, {'data': []})
            mock_warning.assert_not_called()


if __name__ == '__main__':
    absltest.main()
