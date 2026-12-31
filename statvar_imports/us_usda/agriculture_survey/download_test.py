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

import io
import json
import logging
import os
import sys
import tempfile
import unittest
from unittest import mock

from absl import logging as absl_logging
from absl.testing import absltest
import requests

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, '..', '..', '..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from statvar_imports.us_usda.agriculture_survey import download
from statvar_imports.us_usda.agriculture_survey.download import QueryLimitExceededError
from statvar_imports.us_usda.agriculture_survey.download import QuickStatsClientError
from statvar_imports.us_usda.agriculture_survey.download import download_year_data
from statvar_imports.us_usda.agriculture_survey.download import fetch_state_responses
from statvar_imports.us_usda.agriculture_survey.download import get_data
from statvar_imports.us_usda.agriculture_survey.download import get_param_values
from util import redaction

_CSV_HEADER = (
    'source_desc,short_desc,domaincat_desc,state_fips_code,county_code,year,Value'
)
_ROW_CORN = (
    'SURVEY,"CORN, GRAIN - ACRES HARVESTED",NOT SPECIFIED,45,001,2024,"15,000"')
_ROW_WHEAT = (
    'SURVEY,"WHEAT, WINTER - PRODUCTION, MEASURED IN BU",,45,001,2024,5000')
_ROW_NC_WHEAT = (
    'SURVEY,"WHEAT, WINTER - PRODUCTION, MEASURED IN BU",,37,001,2024,5000')
_ROW_AIKEN_CORN = (
    'SURVEY,"CORN, GRAIN - ACRES HARVESTED",NOT SPECIFIED,45,003,2024,9000')


class DownloadTest(unittest.TestCase):

    def setUp(self):
        """Sets up mock CSV payloads and resets cached client state."""
        download._CACHED_API_KEY = None
        download._HTTP_SESSION = None
        download._HTTP_SESSION_PID = None
        download.request_times.clear()
        redaction.clear_registered_secrets()
        self.addCleanup(redaction.clear_registered_secrets)
        self.mock_csv_two_rows = f'{_CSV_HEADER}\n{_ROW_CORN}\n{_ROW_WHEAT}\n'
        self.mock_csv_corn = f'{_CSV_HEADER}\n{_ROW_CORN}\n'
        self.mock_csv_wheat = f'{_CSV_HEADER}\n{_ROW_WHEAT}\n'
        self.mock_csv_header_only = f'{_CSV_HEADER}\n'

    @mock.patch.object(download, '_get_http_session')
    @mock.patch.object(download, 'is_rate_limited', return_value=False)
    def test_get_data_requests_csv_format(self, mock_rate_limit, mock_session):
        """Tests that get_data passes format=CSV and returns raw CSV text."""
        mock_resp = mock.Mock(status_code=200, text=self.mock_csv_two_rows)
        mock_session.return_value.get.return_value = mock_resp

        result = get_data({
            'source_desc': 'SURVEY',
            'year': 2024,
            'state_alpha': 'SC'
        })
        self.assertEqual(result, self.mock_csv_two_rows)
        _, kwargs = mock_session.return_value.get.call_args
        self.assertEqual(kwargs['params']['format'], 'CSV')

    @mock.patch.object(download, '_get_http_session')
    @mock.patch.object(download, 'is_rate_limited', return_value=False)
    def test_get_data_400_no_data_found(self, mock_rate_limit, mock_session):
        """Tests that get_data returns '' when API returns 400 'no data found'."""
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
        self.assertEqual(result, '')

    @mock.patch.object(download, '_get_http_session')
    @mock.patch.object(download, 'is_rate_limited', return_value=False)
    def test_get_data_400_invalid_query(self, mock_rate_limit, mock_session):
        """Tests that get_data returns '' cleanly on 400 'invalid query'."""
        mock_resp = mock.Mock()
        mock_resp.status_code = 400
        mock_resp.json.return_value = {'error': ['bad request - invalid query']}
        mock_session.return_value.get.return_value = mock_resp

        result = get_data({
            'source_desc': 'SURVEY',
            'year': 2024,
            'county_name': 'WASHABAUGH'
        })
        self.assertEqual(result, '')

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

    def test_redaction_registered_api_key_preserves_plain_words(self):
        """Tests that get_usda_api_key registers secrets and redaction masks keys without masking prose."""
        with mock.patch.dict(os.environ,
                             {'USDA_API_KEY': 'MY-SECRET-USDA-KEY'}):
            self.assertEqual(download.get_usda_api_key(), 'MY-SECRET-USDA-KEY')
        self.assertEqual(
            redaction.redact_text('API key quota limit exceeded'),
            'API key quota limit exceeded',
        )
        self.assertEqual(
            redaction.redact_text(
                'https://quickstats.nass.usda.gov/api?key=OTHER_SECRET&year=2024'
            ),
            'https://quickstats.nass.usda.gov/api?key=[REDACTED]&year=2024',
        )
        self.assertEqual(
            redaction.redact_text('invalid key MY-SECRET-USDA-KEY'),
            'invalid key [REDACTED]',
        )
        raw_params = {'key': 'MY-SECRET-USDA-KEY', 'year': 2024}
        self.assertEqual(
            redaction.redact_http_params(raw_params),
            {
                'key': '[REDACTED]',
                'year': 2024
            },
        )
        self.assertEqual(raw_params['key'], 'MY-SECRET-USDA-KEY')

        download._CACHED_API_KEY = None
        redaction.clear_registered_secrets()
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop('USDA_API_KEY', None)
            with mock.patch.object(
                    download.file_util,
                    'file_load_py_dict',
                    return_value={'api_key': 'MY-FILE-USDA-KEY'},
            ):
                self.assertEqual(download.get_usda_api_key(),
                                 'MY-FILE-USDA-KEY')
        self.assertEqual(
            redaction.redact_text('leaked MY-FILE-USDA-KEY in body'),
            'leaked [REDACTED] in body',
        )

    def test_init_worker_installs_redacting_filter_and_registers_secret(self):
        """Tests that _init_worker redacts child-logger output in a clean worker."""
        root_logger = logging.getLogger()
        absl_logger = logging.getLogger('absl')
        orig_handlers = list(root_logger.handlers)
        orig_filters = list(root_logger.filters)
        orig_level = root_logger.level
        orig_absl_filters = list(absl_logger.filters)
        orig_last_resort_filters = (list(logging.lastResort.filters)
                                    if logging.lastResort is not None else None)
        self.addCleanup(setattr, root_logger, 'handlers', orig_handlers)
        self.addCleanup(setattr, root_logger, 'filters', orig_filters)
        self.addCleanup(root_logger.setLevel, orig_level)
        self.addCleanup(setattr, absl_logger, 'filters', orig_absl_filters)
        if orig_last_resort_filters is not None:
            self.addCleanup(setattr, logging.lastResort, 'filters',
                            orig_last_resort_filters)

        root_logger.handlers = []
        root_logger.filters = []

        buf = io.StringIO()
        with mock.patch('sys.stderr', buf):
            download._init_worker('MY-WORKER-SECRET-KEY')
            absl_logging.info('Fetching state with key=%s',
                              'MY-WORKER-SECRET-KEY')
            logging.getLogger('urllib3.connectionpool').warning(
                'Retrying url https://quickstats.nass.usda.gov/api?key=%s body=%s',
                'MY-WORKER-SECRET-KEY',
                'MY-WORKER-SECRET-KEY',
            )

        output = buf.getvalue()
        self.assertTrue(root_logger.handlers)
        self.assertIn(
            'Retrying url https://quickstats.nass.usda.gov/api?key=[REDACTED] body=[REDACTED]',
            output,
        )
        self.assertNotIn('MY-WORKER-SECRET-KEY', output)

    @mock.patch.object(download, 'download_multiple_years')
    @mock.patch.object(download, 'load_usda_api_key', return_value='k')
    @mock.patch.object(download.log_util, 'configure_logging')
    def test_main_configures_logging_and_registers_secrets(
            self, mock_configure_logging, mock_load_key, mock_download_years):
        """Tests that main() configures log_util redaction and registers env secrets."""
        env_secret = 'ENV-MAIN-SECRET-12345'
        with mock.patch.dict(os.environ, {'USDA_API_KEY': env_secret}):
            download.main([])

        mock_configure_logging.assert_called_once_with(
            enable_cloud_logging=False)
        mock_load_key.assert_called_once_with()
        mock_download_years.assert_called_once_with()
        self.assertEqual(
            redaction.redact_text(f'leak {env_secret}'),
            'leak [REDACTED]',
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

    @mock.patch('retry.api.time.sleep')
    @mock.patch.object(download, '_get_http_session')
    @mock.patch.object(download, 'is_rate_limited', return_value=False)
    def test_get_data_malformed_csv_header_raises(self, mock_rate_limit,
                                                  mock_session,
                                                  mock_retry_sleep):
        """Tests that an HTTP 200 payload missing required QuickStats columns retries and raises."""
        mock_resp = mock.Mock(status_code=200,
                              text='<html><body>Unexpected</body></html>')
        mock_session.return_value.get.return_value = mock_resp

        with self.assertRaises(requests.exceptions.RequestException):
            get_data({
                'source_desc': 'SURVEY',
                'year': 2024,
                'state_alpha': 'SC'
            })
        self.assertEqual(mock_session.return_value.get.call_count,
                         download.RETRY_TRIES)

    @mock.patch('retry.api.time.sleep')
    @mock.patch.object(download, '_get_http_session')
    @mock.patch.object(download, 'is_rate_limited', return_value=False)
    def test_get_data_empty_200_body_retries_and_raises(self, mock_rate_limit,
                                                        mock_session,
                                                        mock_retry_sleep):
        """Tests that empty or whitespace HTTP 200 bodies retry and raise RequestException."""
        for empty_body in ('', '   \n  \r\n ', '\ufeff  \n'):
            mock_session.return_value.get.reset_mock()
            mock_session.return_value.get.return_value = mock.Mock(
                status_code=200,
                text=empty_body,
            )
            with self.assertRaises(requests.exceptions.RequestException):
                get_data({
                    'source_desc': 'SURVEY',
                    'year': 2024,
                    'state_alpha': 'SC',
                })
            self.assertEqual(mock_session.return_value.get.call_count,
                             download.RETRY_TRIES)

    def test_validate_and_count_csv_rows_header_casing(self):
        """Tests exact-case header validation and both Value and value aliases."""
        valid_upper = ('source_desc,short_desc,domaincat_desc,state_fips_code,'
                       'county_code,year,Value\n'
                       'SURVEY,CORN,NOT SPECIFIED,19,001,2024,100\n')
        valid_lower = ('source_desc,short_desc,domaincat_desc,state_fips_code,'
                       'county_code,year,value\n'
                       'SURVEY,CORN,NOT SPECIFIED,19,001,2024,100\n')
        self.assertEqual(
            download._validate_and_count_csv_rows(valid_upper, 'upper'), 1)
        self.assertEqual(
            download._validate_and_count_csv_rows(valid_lower, 'lower'), 1)

        wrong_case_col = (
            'source_desc,Short_Desc,domaincat_desc,state_fips_code,'
            'county_code,year,Value\n'
            'SURVEY,CORN,NOT SPECIFIED,19,001,2024,100\n')
        wrong_case_val = (
            'source_desc,short_desc,domaincat_desc,state_fips_code,'
            'county_code,year,VALUE\n'
            'SURVEY,CORN,NOT SPECIFIED,19,001,2024,100\n')
        with self.assertRaises(RuntimeError):
            download._validate_and_count_csv_rows(wrong_case_col, 'bad_col')
        with self.assertRaises(RuntimeError):
            download._validate_and_count_csv_rows(wrong_case_val, 'bad_val')

    def test_validate_and_count_csv_rows_logs_redacted_preview(self):
        """Tests that malformed CSV payloads log a redacted single-line preview."""
        secret_key = 'SECRET-CSV-PREVIEW-KEY'
        redaction.register_secrets(secret_key)
        self.addCleanup(redaction.clear_registered_secrets)
        malformed_html = f'<html><body>Error for key={secret_key}\n</body></html>'

        with mock.patch.object(download.logging, 'error') as mock_log_error:
            with self.assertRaises(RuntimeError):
                download._validate_and_count_csv_rows(malformed_html,
                                                      'bad_html')

        mock_log_error.assert_called_once()
        logged_msg = mock_log_error.call_args[0][0]
        self.assertIn('payload_preview=', logged_msg)
        self.assertIn('[REDACTED]', logged_msg)
        self.assertNotIn(secret_key, logged_msg)

    @mock.patch.object(download, 'get_data', return_value=None)
    @mock.patch.object(download,
                       'get_usda_api_key',
                       return_value='mock-api-key')
    def test_fetch_state_responses_none_raises(self, mock_key, mock_get_data):
        """Tests that fetch_state_responses raises RuntimeError if get_data returns None."""
        with tempfile.TemporaryDirectory() as tmpdir:
            with self.assertRaises(RuntimeError):
                fetch_state_responses('SC', 2025, tmpdir)

    @mock.patch.object(download, 'get_data', return_value='')
    @mock.patch.object(download,
                       'get_usda_api_key',
                       return_value='mock-api-key')
    def test_fetch_state_responses_empty_400_skips_file_write(
            self, mock_key, mock_get_data):
        """Tests that an empty-query 400 returns 0 rows without writing an empty CSV file."""
        with tempfile.TemporaryDirectory() as tmpdir:
            row_count = fetch_state_responses('HI', 2024, tmpdir)
            self.assertEqual(row_count, 0)
            self.assertFalse(
                os.path.exists(
                    download.get_response_file_path(tmpdir, 2024, 'HI')))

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
            self.mock_csv_corn,
            self.mock_csv_wheat,
        ]

        with tempfile.TemporaryDirectory() as tmpdir:
            row_count = fetch_state_responses('SC', 2024, tmpdir)
            self.assertEqual(row_count, 2)
            mock_param_values.assert_called_once_with(
                'county_name',
                source_desc='SURVEY',
                agg_level_desc='COUNTY',
                year=2024,
                state_alpha='SC',
            )
            raw_dir = download.get_raw_dir(tmpdir, 2024)
            self.assertTrue(
                os.path.exists(os.path.join(raw_dir, 'SC_ABBEVILLE.csv')))
            self.assertTrue(
                os.path.exists(os.path.join(raw_dir, 'SC_AIKEN.csv')))

    @mock.patch.object(download.time, 'sleep')
    @mock.patch.object(download, '_execute_partition_batch')
    def test_two_pass_retry_recovers_transient_state_failure(
            self, mock_exec_batch, mock_sleep):
        """Tests that a state failing in pass 1 is retried in pass 2 and succeeds."""

        def side_effect(partitions, year, output_dir, reuse_existing):
            if not reuse_existing:
                raw_dir = download.get_raw_dir(output_dir, year)
                with open(os.path.join(raw_dir, 'SC.csv'),
                          'w',
                          encoding='utf-8') as f:
                    f.write(self.mock_csv_two_rows)
                return [
                    ('SC', True, '', False),
                    ('NH', False, '504 Gateway Timeout', True),
                ]
            self.assertEqual(partitions, ['NH'])
            return [('NH', True, '', False)]

        mock_exec_batch.side_effect = side_effect

        with tempfile.TemporaryDirectory() as tmpdir:
            download_year_data(2024, tmpdir, states=['SC', 'NH'])
            self.assertEqual(mock_exec_batch.call_count, 2)
            mock_sleep.assert_called_once_with(
                download.SECOND_PASS_COOLDOWN_SECONDS)

    @mock.patch.object(download.time, 'sleep')
    @mock.patch.object(download, 'get_data')
    @mock.patch.object(download,
                       'get_usda_api_key',
                       return_value='mock-api-key')
    def test_stale_response_files_cleaned_before_download_run(
            self, mock_key, mock_get_data, mock_sleep):
        """Tests that prior-run response files are cleared so Pass 2 retries API instead of reading stale cache."""
        mock_get_data.side_effect = requests.exceptions.RequestException(
            '504 Gateway Timeout')

        with tempfile.TemporaryDirectory() as tmpdir:
            raw_dir = download.get_raw_dir(tmpdir, 2024)
            os.makedirs(raw_dir, exist_ok=True)
            with open(os.path.join(raw_dir, 'NH.csv'), 'w',
                      encoding='utf-8') as f:
                f.write(self.mock_csv_two_rows)
            with open(os.path.join(raw_dir, 'ORPHAN.json'),
                      'w',
                      encoding='utf-8') as f:
                f.write('{}')

            with self.assertRaises(RuntimeError):
                download_year_data(2024, tmpdir, states=['NH'])

            self.assertFalse(os.path.exists(os.path.join(raw_dir, 'NH.csv')))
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
                download_year_data(2026, tmpdir, states=['SC', 'NH'])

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
                download_year_data(2024, tmpdir, states=['SC'])

        self.assertEqual(mock_session.return_value.get.call_count, 1)
        mock_retry_sleep.assert_not_called()
        mock_cooldown_sleep.assert_not_called()

    def test_spawn_workers_read_cached_csv_on_reuse(self):
        """Tests that reuse_existing propagates cleanly to spawned pool workers."""
        spawn_ctx = download.multiprocessing.get_context('spawn')

        with tempfile.TemporaryDirectory() as tmpdir:
            raw_dir = download.get_raw_dir(tmpdir, 2024)
            os.makedirs(raw_dir, exist_ok=True)
            with open(os.path.join(raw_dir, 'SC.csv'), 'w',
                      encoding='utf-8') as f:
                f.write(self.mock_csv_corn)
            with open(os.path.join(raw_dir, 'NC.csv'), 'w',
                      encoding='utf-8') as f:
                f.write(f'{_CSV_HEADER}\n{_ROW_NC_WHEAT}\n')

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
            self.assertTrue(os.path.exists(os.path.join(raw_dir, 'SC.csv')))
            self.assertTrue(os.path.exists(os.path.join(raw_dir, 'NC.csv')))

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
            self.mock_csv_corn,
            self.mock_csv_wheat,
            f'{_CSV_HEADER}\n{_ROW_AIKEN_CORN}\n',
        ]

        with tempfile.TemporaryDirectory() as tmpdir:
            row_count = fetch_state_responses('SC', 2024, tmpdir)
            self.assertEqual(row_count, 3)

            raw_dir = download.get_raw_dir(tmpdir, 2024)
            self.assertTrue(
                os.path.exists(
                    os.path.join(raw_dir, 'SC_ABBEVILLE__commodity_CORN.csv')))
            self.assertTrue(
                os.path.exists(
                    os.path.join(raw_dir, 'SC_ABBEVILLE__commodity_WHEAT.csv')))
            self.assertTrue(
                os.path.exists(os.path.join(raw_dir, 'SC_AIKEN.csv')))
            self.assertFalse(
                os.path.exists(os.path.join(raw_dir, 'SC_ABBEVILLE.csv')))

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
            self.mock_csv_two_rows,
            self.mock_csv_corn,
            self.mock_csv_wheat,
        ]

        with tempfile.TemporaryDirectory() as tmpdir:
            row_count = fetch_state_responses('SC', 2024, tmpdir)
            self.assertEqual(row_count, 2)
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
                download_year_data(2024, tmpdir, states=['SC'])
        mock_sleep.assert_not_called()

    @mock.patch.object(download, 'is_rate_limited', return_value=False)
    @mock.patch.object(download.logging, 'info')
    @mock.patch.object(download, '_get_http_session')
    def test_response_observability_logging(self, mock_session_fn, mock_info,
                                            mock_rate_limited):
        """Tests response status and count logging across 200 and empty-400 paths."""
        mock_session = mock.MagicMock()
        mock_session_fn.return_value = mock_session

        ok_data_resp = mock.MagicMock(status_code=200,
                                      text=self.mock_csv_two_rows)
        header_only_resp = mock.MagicMock(status_code=200,
                                          text=self.mock_csv_header_only)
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
            header_only_resp,
            empty_data_resp,
            ok_param_resp,
            empty_param_resp,
        ]

        data_params = {'key': 'secret-key', 'year': 2024, 'state_alpha': 'SC'}
        self.assertEqual(get_data(data_params), self.mock_csv_two_rows)
        msgs = [str(call.args[0]) for call in mock_info.call_args_list]
        self.assertTrue(
            any('Response: GET https://quickstats.nass.usda.gov/api/api_GET' in
                m and 'status=200 rows=2' in m and '[REDACTED]' in m and
                'secret-key' not in m for m in msgs))

        mock_info.reset_mock()
        self.assertEqual(get_data(data_params), self.mock_csv_header_only)
        msgs = [str(call.args[0]) for call in mock_info.call_args_list]
        self.assertTrue(
            any('status=200 rows=0' in m and '[REDACTED]' in m for m in msgs))

        mock_info.reset_mock()
        self.assertEqual(get_data(data_params), '')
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
