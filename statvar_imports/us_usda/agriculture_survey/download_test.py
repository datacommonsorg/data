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
"""Unit tests for download.py."""

import csv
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

from statvar_imports.us_usda.agriculture_survey import download
from statvar_imports.us_usda.agriculture_survey.download import QueryLimitExceededError
from statvar_imports.us_usda.agriculture_survey.download import QuickStatsClientError
from statvar_imports.us_usda.agriculture_survey.download import download_multiple_years
from statvar_imports.us_usda.agriculture_survey.download import download_year_data
from statvar_imports.us_usda.agriculture_survey.download import extract_staged_rows
from statvar_imports.us_usda.agriculture_survey.download import fetch_state_responses
from statvar_imports.us_usda.agriculture_survey.download import get_data
from statvar_imports.us_usda.agriculture_survey.download import get_param_values
from statvar_imports.us_usda.agriculture_survey.download import normalize_data_item
from statvar_imports.us_usda.agriculture_survey.download import stage_csv_from_raw_responses


class DownloadTest(unittest.TestCase):

    def setUp(self):
        """Sets up mock data and resets cached client state."""
        download._CACHED_API_KEY = None
        download._HTTP_SESSION = None
        download._HTTP_SESSION_PID = None
        download.request_times.clear()
        self.mock_api_data = {
            'data': [
                {
                    'short_desc': 'CORN, GRAIN - ACRES HARVESTED',
                    'domaincat_desc': 'NOT SPECIFIED',
                    'county_code': '001',
                    'state_fips_code': '45',
                    'year': '2024',
                    'value': '15,000',
                },
                {
                    'short_desc': 'WHEAT, WINTER - PRODUCTION, MEASURED IN BU',
                    'domaincat_desc': '',
                    'county_code': '001',
                    'state_fips_code': '45',
                    'year': '2024',
                    'value': '5000',
                },
            ]
        }

    def test_normalize_data_item_and_parse_numeric_value(self):
        """Tests key normalization and numeric/suppression parsing."""
        self.assertEqual(
            normalize_data_item(
                'FARM OPERATIONS - NUMBER OF OPERATIONS%%AREA OPERATED: (1,000 OR MORE ACRES)'
            ),
            'farm operations number of operations area operated 1 000 or more acres',
        )
        self.assertEqual(download._parse_numeric_value(' 15,000 '), '15000')
        self.assertEqual(download._parse_numeric_value('185.4'), '185.4')
        self.assertIsNone(download._parse_numeric_value('(D)'))
        self.assertIsNone(download._parse_numeric_value('(NA)'))
        self.assertIsNone(download._parse_numeric_value(''))
        self.assertIsNone(download._parse_numeric_value('NaN'))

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

            download_multiple_years(
                start_year=2025,
                end_year=2025,
                output_dir=tmpdir,
                input_filename='staged.csv',
                mode='process',
            )

            out_csv = os.path.join(tmpdir, 'staged.csv')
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

    @mock.patch.object(download, '_get_http_session')
    @mock.patch.object(download, 'is_rate_limited', return_value=False)
    def test_get_data_400_no_data_found(self, mock_rate_limit, mock_session):
        """Tests that get_data returns {'data': []} cleanly when API returns 400 'no data found'."""
        mock_resp = mock.Mock()
        mock_resp.status_code = 400
        mock_resp.json.return_value = {
            'error': ['bad request - unsupported query / no data found']
        }
        mock_session.return_value.get.return_value = mock_resp

        result = get_data({
            'source_desc': 'SURVEY',
            'year': 2024,
            'county_name': 'FAKECOUNTY'
        })
        self.assertEqual(result, {'data': []})

    @mock.patch.object(download, '_get_http_session')
    @mock.patch.object(download, 'is_rate_limited', return_value=False)
    def test_get_data_400_invalid_query(self, mock_rate_limit, mock_session):
        """Tests that get_data returns {'data': []} cleanly on 400 'invalid query'."""
        mock_resp = mock.Mock()
        mock_resp.status_code = 400
        mock_resp.json.return_value = {'error': ['bad request - invalid query']}
        mock_session.return_value.get.return_value = mock_resp

        result = get_data({
            'source_desc': 'SURVEY',
            'year': 2024,
            'county_name': 'WASHABAUGH'
        })
        self.assertEqual(result, {'data': []})

    @mock.patch.object(download, '_get_http_session')
    @mock.patch.object(download, 'is_rate_limited', return_value=False)
    def test_get_data_400_exceeds_limit_raises_query_limit_error(
            self, mock_rate_limit, mock_session):
        """Tests that 400 'exceeds limit=50000' raises QueryLimitExceededError."""
        mock_resp = mock.Mock()
        mock_resp.status_code = 400
        mock_resp.text = '{"error": ["bad request - exceeds limit=50000"]}'
        mock_resp.json.return_value = {
            'error': ['bad request - exceeds limit=50000']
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
    @mock.patch.object(download, '_get_http_session')
    @mock.patch.object(download, 'is_rate_limited', return_value=False)
    def test_get_data_400_invalid_api_key_raises(self, mock_rate_limit,
                                                 mock_session,
                                                 mock_retry_sleep):
        """Tests that 400 'bad request - invalid api key' raises QuickStatsClientError without retrying."""
        secret_key = 'INVALID-SECRET-KEY-999'
        download._CACHED_API_KEY = secret_key
        mock_resp = mock.Mock()
        mock_resp.status_code = 400
        mock_resp.text = f'{{"error": ["bad request - invalid api key {secret_key}"]}}'
        mock_resp.json.return_value = {
            'error': [f'bad request - invalid api key {secret_key}']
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

    def test_redact_secrets_preserves_plain_words(self):
        """Tests that _redact_secrets masks key=value and cached keys without masking plain text."""
        download._CACHED_API_KEY = 'MY-SECRET-USDA-KEY'
        self.assertEqual(
            download._redact_secrets('API key quota limit exceeded'),
            'API key quota limit exceeded',
        )
        self.assertEqual(
            download._redact_secrets(
                'https://quickstats.nass.usda.gov/api?key=OTHER_SECRET&year=2024'
            ),
            'https://quickstats.nass.usda.gov/api?key=[REDACTED]&year=2024',
        )
        self.assertEqual(
            download._redact_secrets('invalid key MY-SECRET-USDA-KEY'),
            'invalid key [REDACTED]',
        )

    @mock.patch('retry.api.time.sleep')
    @mock.patch.object(download, '_get_http_session')
    @mock.patch.object(download, 'is_rate_limited', return_value=False)
    def test_get_data_permanent_4xx_raises_without_retry(
            self, mock_rate_limit, mock_session, mock_retry_sleep):
        """Tests that HTTP 401/403/404 responses raise QuickStatsClientError without retrying."""
        secret_key = 'SECRET-KEY-4XX-TEST'
        download._CACHED_API_KEY = secret_key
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
    @mock.patch.object(download, '_get_http_session')
    @mock.patch.object(download, 'is_rate_limited', return_value=False)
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
                         download.RETRY_TRIES)

    @mock.patch('retry.api.time.sleep')
    @mock.patch.object(download, '_get_http_session')
    @mock.patch.object(download, 'is_rate_limited', return_value=False)
    def test_get_data_500_raises_error_and_redacts_api_key(
            self, mock_rate_limit, mock_session, mock_retry_sleep):
        """Tests that get_data retries 504/500 errors, raises RequestException, and redacts API key."""
        secret_key = 'SECRET-USDA-KEY-987654321'
        download._CACHED_API_KEY = secret_key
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
                         download.RETRY_TRIES)

    @mock.patch.object(download, 'get_data', return_value=None)
    @mock.patch.object(download,
                       'get_usda_api_key',
                       return_value='mock-api-key')
    def test_fetch_state_responses_none_raises(self, mock_key, mock_get_data):
        """Tests that fetch_state_responses raises RuntimeError if get_data returns None."""
        with tempfile.TemporaryDirectory() as tmpdir:
            with self.assertRaises(RuntimeError):
                fetch_state_responses('SC', 2025, tmpdir)

    @mock.patch.object(download, 'get_data')
    @mock.patch.object(download,
                       'get_param_values',
                       return_value=['ABBEVILLE', 'AIKEN'])
    @mock.patch.object(download,
                       'get_usda_api_key',
                       return_value='mock-api-key')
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
            result = fetch_state_responses('SC', 2024, tmpdir)
            self.assertEqual(len(result['data']), 2)
            mock_param_values.assert_called_once_with(
                'county_name',
                source_desc='SURVEY',
                agg_level_desc='COUNTY',
                year=2024,
                state_alpha='SC',
            )

    @mock.patch.object(download.time, 'sleep')
    @mock.patch.object(download, '_execute_partition_batch')
    def test_two_pass_retry_recovers_transient_state_failure(
            self, mock_exec_batch, mock_sleep):
        """Tests that a state failing in pass 1 is retried in pass 2 and succeeds."""

        def side_effect(partitions, year, output_dir, reuse_existing):
            if not reuse_existing:
                raw_dir = download.get_raw_dir(output_dir, year)
                with open(os.path.join(raw_dir, 'SC.json'),
                          'w',
                          encoding='utf-8') as f:
                    json.dump(self.mock_api_data, f)
                return [
                    ('SC', True, '', False),
                    ('NH', False, '504 Gateway Timeout', True),
                ]
            self.assertEqual(partitions, ['NH'])
            return [('NH', True, '', False)]

        mock_exec_batch.side_effect = side_effect

        with tempfile.TemporaryDirectory() as tmpdir:
            download_year_data(2024, tmpdir, states=['SC', 'NH'], mode='')
            self.assertEqual(mock_exec_batch.call_count, 2)
            mock_sleep.assert_called_once_with(
                download.SECOND_PASS_COOLDOWN_SECONDS)
            stage_csv_from_raw_responses(tmpdir, [2024],
                                         os.path.join(tmpdir, 'out.csv'))
            with open(os.path.join(tmpdir, 'out.csv'), newline='') as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), 2)

    @mock.patch.object(download.time, 'sleep')
    @mock.patch.object(download, 'get_data')
    @mock.patch.object(download,
                       'get_usda_api_key',
                       return_value='mock-api-key')
    def test_stale_response_jsons_cleaned_before_download_run(
            self, mock_key, mock_get_data, mock_sleep):
        """Tests that prior-run response JSONs are cleared so Pass 2 retries API instead of reading stale cache."""
        mock_get_data.side_effect = requests.exceptions.RequestException(
            '504 Gateway Timeout')

        with tempfile.TemporaryDirectory() as tmpdir:
            raw_dir = download.get_raw_dir(tmpdir, 2024)
            os.makedirs(raw_dir, exist_ok=True)
            with open(os.path.join(raw_dir, 'NH.json'), 'w') as f:
                json.dump(self.mock_api_data, f)
            with open(os.path.join(raw_dir, 'ORPHAN.json'), 'w') as f:
                json.dump(self.mock_api_data, f)

            with self.assertRaises(RuntimeError):
                download_year_data(2024, tmpdir, states=['NH'], mode='')

            self.assertFalse(os.path.exists(os.path.join(raw_dir, 'NH.json')))
            self.assertFalse(
                os.path.exists(os.path.join(raw_dir, 'ORPHAN.json')))
            self.assertEqual(mock_get_data.call_count, 2)

    def test_http_session_reused_within_process_and_reset_on_fork(self):
        """Tests fork-safe per-PID requests.Session caching."""
        s1 = download._get_http_session()
        s2 = download._get_http_session()
        self.assertIs(s1, s2)
        download._HTTP_SESSION_PID = -1
        s3 = download._get_http_session()
        self.assertIsNot(s1, s3)

    @mock.patch.object(download.time, 'sleep')
    @mock.patch.object(download, '_execute_partition_batch')
    def test_two_pass_retry_raises_when_second_pass_also_fails(
            self, mock_exec_batch, mock_sleep):
        """Tests that persistent failure across both passes raises RuntimeError."""
        mock_exec_batch.side_effect = [
            [
                ('SC', True, '', False),
                ('NH', False, '504 Gateway Timeout', True),
            ],
            [('NH', False, '504 Gateway Timeout', True)],
        ]

        with tempfile.TemporaryDirectory() as tmpdir:
            with self.assertRaises(RuntimeError):
                download_year_data(2026, tmpdir, states=['SC', 'NH'], mode='')

    @mock.patch('retry.api.time.sleep')
    @mock.patch.object(download, '_get_http_session')
    @mock.patch.object(download, 'is_rate_limited', return_value=False)
    @mock.patch.object(download,
                       'get_usda_api_key',
                       return_value='mock-api-key')
    def test_get_param_values_raises_on_504_instead_of_empty_list(
            self, mock_key, mock_rate_limit, mock_session, mock_retry_sleep):
        """Tests that get_param_values raises RuntimeError on 504 instead of silently returning []."""
        mock_resp = mock.Mock()
        mock_resp.status_code = 504
        mock_resp.raise_for_status.side_effect = requests.exceptions.HTTPError(
            '504 Gateway Timeout')
        mock_session.return_value.get.return_value = mock_resp

        with self.assertRaises(RuntimeError):
            get_param_values('state_alpha')

    @mock.patch('retry.api.time.sleep')
    @mock.patch.object(download, '_get_http_session')
    @mock.patch.object(download, 'is_rate_limited', return_value=False)
    @mock.patch.object(download,
                       'get_usda_api_key',
                       return_value='SECRET-PARAM-KEY')
    def test_get_param_values_permanent_4xx_raises_without_retry(
            self, mock_key, mock_rate_limit, mock_session, mock_retry_sleep):
        """Tests that get_param_values raises QuickStatsClientError without retrying on 400/401/403/404."""
        secret_key = 'SECRET-PARAM-KEY'
        download._CACHED_API_KEY = secret_key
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
                    get_param_values('state_alpha')
                self.assertNotIn(secret_key, str(ctx.exception))
                self.assertEqual(mock_session.return_value.get.call_count, 1)
                mock_retry_sleep.assert_not_called()

    @mock.patch('retry.api.time.sleep')
    @mock.patch.object(download, '_get_http_session')
    @mock.patch.object(download, 'is_rate_limited', return_value=False)
    @mock.patch.object(download,
                       'get_usda_api_key',
                       return_value='mock-api-key')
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
            get_param_values('state_alpha')
        self.assertNotIsInstance(ctx.exception, QuickStatsClientError)
        self.assertEqual(mock_session.return_value.get.call_count,
                         download.RETRY_TRIES)

    @mock.patch('retry.api.time.sleep')
    @mock.patch.object(download.time, 'sleep')
    @mock.patch.object(download, '_get_http_session')
    @mock.patch.object(download, 'is_rate_limited', return_value=False)
    @mock.patch.object(download,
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

        with tempfile.TemporaryDirectory() as tmpdir:
            with self.assertRaises(RuntimeError):
                download_year_data(2024, tmpdir, states=['SC'], mode='')

        self.assertEqual(mock_session.return_value.get.call_count, 1)
        mock_retry_sleep.assert_not_called()
        mock_cooldown_sleep.assert_not_called()

    def test_spawn_workers_read_cached_json_on_reuse(self):
        """Tests that reuse_existing propagates cleanly to spawned pool workers."""
        spawn_ctx = download.multiprocessing.get_context('spawn')

        with tempfile.TemporaryDirectory() as tmpdir:
            raw_dir = download.get_raw_dir(tmpdir, 2024)
            os.makedirs(raw_dir, exist_ok=True)
            with open(os.path.join(raw_dir, 'SC.json'), 'w') as f:
                json.dump({'data': [self.mock_api_data['data'][0]]}, f)
            with open(os.path.join(raw_dir, 'NC.json'), 'w') as f:
                json.dump(
                    {
                        'data': [{
                            **self.mock_api_data['data'][1],
                            'state_fips_code':
                                '37',
                        }]
                    }, f)

            with mock.patch.object(download.multiprocessing,
                                   'Pool',
                                   side_effect=spawn_ctx.Pool):
                results = download._execute_partition_batch(['SC', 'NC'],
                                                            2024,
                                                            tmpdir,
                                                            reuse_existing=True)

            self.assertEqual(results, [
                ('SC', True, '', False),
                ('NC', True, '', False),
            ])
            stage_csv_from_raw_responses(tmpdir, [2024],
                                         os.path.join(tmpdir, 'out.csv'))
            with open(os.path.join(tmpdir, 'out.csv'), newline='') as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), 2)

    @mock.patch('retry.api.time.sleep')
    @mock.patch.object(download, 'get_param_values')
    @mock.patch.object(download, '_get_http_session')
    @mock.patch.object(download, 'is_rate_limited', return_value=False)
    @mock.patch.object(download,
                       'get_usda_api_key',
                       return_value='mock-api-key')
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
                        fetch_state_responses('TX', 2024, tmpdir)
                self.assertNotIsInstance(ctx.exception, QuickStatsClientError)
                self.assertEqual(mock_session.return_value.get.call_count,
                                 download.RETRY_TRIES)
                mock_param_values.assert_not_called()

    @mock.patch('retry.api.time.sleep')
    @mock.patch.object(download, 'get_param_values')
    @mock.patch.object(download, '_get_http_session')
    @mock.patch.object(download, 'is_rate_limited', return_value=False)
    @mock.patch.object(download,
                       'get_usda_api_key',
                       return_value='mock-api-key')
    def test_get_data_400_quota_or_non_row_limit_fails_fast_without_county_fanout(
            self, mock_key, mock_rate_limit, mock_session, mock_param_values,
            mock_retry_sleep):
        """Tests that non-row-limit 400s fail fast without county fan-out."""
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
                        fetch_state_responses('TX', 2024, tmpdir)
                self.assertEqual(mock_session.return_value.get.call_count, 1)
                mock_retry_sleep.assert_not_called()
                mock_param_values.assert_not_called()

    @mock.patch.object(download, '_get_http_session')
    @mock.patch.object(download, 'is_rate_limited', return_value=False)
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

    @mock.patch.object(download, 'get_data')
    @mock.patch.object(download, 'get_param_values')
    @mock.patch.object(download,
                       'get_usda_api_key',
                       return_value='mock-api-key')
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

        def param_values_side_effect(param, **kwargs):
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

        with tempfile.TemporaryDirectory() as tmpdir:
            result = fetch_state_responses('SC', 2024, tmpdir)
            self.assertEqual(len(result['data']), 3)

            raw_dir = download.get_raw_dir(tmpdir, 2024)
            self.assertTrue(
                os.path.exists(
                    os.path.join(raw_dir, 'SC_ABBEVILLE__commodity_CORN.json')))
            self.assertTrue(
                os.path.exists(
                    os.path.join(raw_dir,
                                 'SC_ABBEVILLE__commodity_WHEAT.json')))
            self.assertTrue(
                os.path.exists(os.path.join(raw_dir, 'SC_AIKEN.json')))
            self.assertFalse(
                os.path.exists(os.path.join(raw_dir, 'SC_ABBEVILLE.json')))

            stage_csv_from_raw_responses(tmpdir, [2024],
                                         os.path.join(tmpdir, 'out.csv'))
            with open(os.path.join(tmpdir, 'out.csv'), newline='') as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), 3)

    @mock.patch.object(download, 'QUICKSTATS_ROW_LIMIT', 2)
    @mock.patch.object(download, 'get_data')
    @mock.patch.object(download, 'get_param_values')
    @mock.patch.object(download,
                       'get_usda_api_key',
                       return_value='mock-api-key')
    def test_county_row_cap_response_triggers_commodity_fallback(
            self, mock_key, mock_param_values, mock_get_data):
        """Tests that a county returning >= QUICKSTATS_ROW_LIMIT rows triggers commodity fallback."""
        mock_param_values.side_effect = [
            ['ABBEVILLE'],
            ['CORN', 'WHEAT'],
        ]
        mock_get_data.side_effect = [
            QueryLimitExceededError('state exceeds limit'),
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
            result = fetch_state_responses('SC', 2024, tmpdir)
            self.assertEqual(len(result['data']), 2)
            self.assertEqual(mock_param_values.call_count, 2)

    @mock.patch.object(download.time, 'sleep')
    @mock.patch.object(download, 'get_data')
    @mock.patch.object(download, 'get_param_values')
    @mock.patch.object(download,
                       'get_usda_api_key',
                       return_value='mock-api-key')
    def test_unrecoverable_commodity_limit_exceeded_skips_second_pass(
            self, mock_key, mock_param_values, mock_get_data, mock_sleep):
        """Tests that QueryLimitExceededError at the commodity leaf fails fast without 300s cooldown."""
        mock_param_values.side_effect = [
            ['ABBEVILLE'],
            ['CORN'],
        ]
        mock_get_data.side_effect = QueryLimitExceededError(
            'exceeds limit=50000')

        with tempfile.TemporaryDirectory() as tmpdir:
            with self.assertRaises(RuntimeError):
                download_year_data(2024, tmpdir, states=['SC'], mode='')
        mock_sleep.assert_not_called()

    @mock.patch.object(download.logging, 'warning')
    @mock.patch.object(download, 'get_data')
    @mock.patch.object(download,
                       'get_usda_api_key',
                       return_value='mock-api-key')
    def test_missing_data_key_logs_warning_and_returns_empty(
            self, mock_key, mock_get_data, mock_warning):
        """Tests that a JSON payload missing 'data' logs a warning and returns {'data': []}."""
        mock_get_data.return_value = {'status': 'unexpected'}

        with tempfile.TemporaryDirectory() as tmpdir:
            result = fetch_state_responses('SC', 2024, tmpdir)
            self.assertEqual(result, {'data': []})
            self.assertTrue(
                any("missing 'data'" in str(call.args[0])
                    for call in mock_warning.call_args_list),
                f'Expected warning about missing data key, got: {mock_warning.call_args_list}',
            )

            mock_warning.reset_mock()
            with self.assertRaises(RuntimeError):
                stage_csv_from_raw_responses(tmpdir, [2024],
                                             os.path.join(tmpdir, 'out.csv'))
            self.assertTrue(
                any("missing 'data'" in str(call.args[0])
                    for call in mock_warning.call_args_list))

            mock_warning.reset_mock()
            mock_get_data.return_value = {'data': []}
            empty_result = fetch_state_responses('NC', 2024, tmpdir)
            self.assertEqual(empty_result, {'data': []})
            mock_warning.assert_not_called()

    @mock.patch.object(download, 'is_rate_limited', return_value=False)
    @mock.patch.object(download.logging, 'info')
    @mock.patch.object(download, '_get_http_session')
    def test_response_observability_logging(self, mock_session_fn, mock_info,
                                            mock_rate_limited):
        """Tests response status and count logging across 200 and empty-400 paths."""
        mock_session = mock.MagicMock()
        mock_session_fn.return_value = mock_session

        ok_data_resp = mock.MagicMock(status_code=200)
        ok_data_resp.json.return_value = self.mock_api_data

        null_data_resp = mock.MagicMock(status_code=200)
        null_data_resp.json.return_value = {'data': None}

        empty_data_resp = mock.MagicMock(status_code=400,
                                         text='{"error": ["no data found"]}')
        empty_data_resp.json.return_value = {'error': ['no data found']}

        ok_param_resp = mock.MagicMock(status_code=200)
        ok_param_resp.json.return_value = {'state_alpha': ['DE', 'SC']}

        empty_param_resp = mock.MagicMock(status_code=400,
                                          text='{"error": ["invalid query"]}')
        empty_param_resp.json.return_value = {'error': ['invalid query']}

        mock_session.get.side_effect = [
            ok_data_resp,
            null_data_resp,
            empty_data_resp,
            ok_param_resp,
            empty_param_resp,
        ]

        data_params = {'key': 'secret-key', 'year': 2024, 'state_alpha': 'SC'}
        self.assertEqual(get_data(data_params), self.mock_api_data)
        ok_data_resp.json.assert_called_once()
        msgs = [str(call.args[0]) for call in mock_info.call_args_list]
        self.assertTrue(
            any('Response: GET https://quickstats.nass.usda.gov/api/api_GET' in
                m and 'status=200 rows=2' in m and '[REDACTED]' in m and
                'secret-key' not in m for m in msgs))

        mock_info.reset_mock()
        self.assertEqual(get_data(data_params), {'data': None})
        msgs = [str(call.args[0]) for call in mock_info.call_args_list]
        self.assertTrue(
            any('status=200 rows=0' in m and '[REDACTED]' in m for m in msgs))

        mock_info.reset_mock()
        self.assertEqual(get_data(data_params), {'data': []})
        msgs = [str(call.args[0]) for call in mock_info.call_args_list]
        self.assertTrue(
            any('Response: GET https://quickstats.nass.usda.gov/api/api_GET' in
                m and 'status=400 rows=0 (empty query)' in m and
                '[REDACTED]' in m for m in msgs))

        param_params = {'key': 'secret-key', 'param': 'state_alpha'}
        mock_info.reset_mock()
        self.assertEqual(download._fetch_param_values_json(param_params),
                         {'state_alpha': ['DE', 'SC']})
        ok_param_resp.json.assert_called_once()
        msgs = [str(call.args[0]) for call in mock_info.call_args_list]
        self.assertTrue(
            any('Response: GET https://quickstats.nass.usda.gov/api/get_param_values'
                in m and 'status=200' in m and '[REDACTED]' in m and
                'secret-key' not in m for m in msgs))

        mock_info.reset_mock()
        self.assertEqual(download._fetch_param_values_json(param_params), {})
        msgs = [str(call.args[0]) for call in mock_info.call_args_list]
        self.assertTrue(
            any('Response: GET https://quickstats.nass.usda.gov/api/get_param_values'
                in m and 'status=400 values=0 (empty query)' in m and
                '[REDACTED]' in m for m in msgs))


if __name__ == '__main__':
    absltest.main()
