# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#    https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Unit tests for usa_dol_wages_download_script."""

from pathlib import Path
import tempfile
import unittest
from unittest import mock

from google.api_core.exceptions import GoogleAPIError
from google.auth.exceptions import GoogleAuthError

from statvar_imports.usa_dol.minimum_wage import usa_dol_wages_download_script as dl

_TEST_DATA_DIR = Path(__file__).resolve().parent / 'test_data'


class UsaDolWagesDownloadScriptTest(unittest.TestCase):

    def test_download_all_writes_both_raw_html_files(self):
        history_bytes = (_TEST_DATA_DIR / 'history_fixture.html').read_bytes()
        state_bytes = (_TEST_DATA_DIR /
                       'state_minimum_wage_fixture.html').read_bytes()
        prior_version = '2026_12_26T00_00_00_000000_08_00'
        prior_csv = ('State or otherjurisdiction,Federal (FLSA),California\n'
                     '2026,7.25,16.90\n')

        def fake_request(url, **kwargs):
            self.assertEqual(kwargs.get('method'), 'GET')
            self.assertNotIn('headers', kwargs)
            if url == dl.HISTORY_URL:
                return history_bytes
            if url == dl.STATE_CURRENT_URL:
                return state_bytes
            if url == f'{dl.DEFAULT_PRIOR_GCS_PREFIX}/latest_version.txt':
                return f'{prior_version}\n'
            if url == (f'{dl.DEFAULT_PRIOR_GCS_PREFIX}/{prior_version}/'
                       'source_files/input_files/final_data.csv'):
                return prior_csv
            raise AssertionError(f'Unexpected URL: {url}')

        with tempfile.TemporaryDirectory() as tmpdir:
            source_dir = Path(tmpdir) / 'source_files'
            with mock.patch.object(dl.download_util,
                                   'request_url',
                                   side_effect=fake_request):
                hist_path, state_path = dl.download_all(source_dir=source_dir)

            self.assertEqual(hist_path, source_dir / dl.HISTORY_FILENAME)
            self.assertEqual(state_path, source_dir / dl.STATE_CURRENT_FILENAME)
            self.assertEqual(hist_path.read_bytes(), history_bytes)
            self.assertEqual(state_path.read_bytes(), state_bytes)
            prior_path = source_dir / dl.PREVIOUS_FINAL_CSV_FILENAME
            self.assertEqual(prior_path.read_text(encoding='utf-8'), prior_csv)
            self.assertFalse(
                (source_dir / f'{dl.HISTORY_FILENAME}.tmp').exists())

    def test_download_prior_final_csv_skips_when_prefix_empty(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            source_dir = Path(tmpdir) / 'source_files'
            with mock.patch.object(dl.download_util, 'request_url') as mock_req:
                result = dl.download_prior_final_csv(source_dir=source_dir,
                                                     prior_gcs_prefix='')
            self.assertIsNone(result)
            mock_req.assert_not_called()

    def test_download_prior_final_csv_ignores_invalid_version(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            source_dir = Path(tmpdir) / 'source_files'
            with mock.patch.object(dl.download_util,
                                   'request_url',
                                   return_value='../unexpected/path'):
                result = dl.download_prior_final_csv(source_dir=source_dir)
            self.assertIsNone(result)
            self.assertFalse(
                (source_dir / dl.PREVIOUS_FINAL_CSV_FILENAME).exists())

    def test_download_prior_final_csv_ignores_unexpected_csv_header(self):

        def fake_request(url, **kwargs):
            del kwargs
            if url.endswith('/latest_version.txt'):
                return '2026_12_26T00_00_00_000000_08_00'
            return 'not_a_valid_header,col2\n1,2\n'

        with tempfile.TemporaryDirectory() as tmpdir:
            source_dir = Path(tmpdir) / 'source_files'
            with mock.patch.object(dl.download_util,
                                   'request_url',
                                   side_effect=fake_request):
                result = dl.download_prior_final_csv(source_dir=source_dir)
            self.assertIsNone(result)
            self.assertFalse(
                (source_dir / dl.PREVIOUS_FINAL_CSV_FILENAME).exists())

    def test_download_prior_final_csv_falls_back_on_gcs_error(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            source_dir = Path(tmpdir) / 'source_files'
            source_dir.mkdir(parents=True)
            stale_file = source_dir / dl.PREVIOUS_FINAL_CSV_FILENAME
            stale_file.write_text('stale content', encoding='utf-8')
            with mock.patch.object(
                    dl.download_util,
                    'request_url',
                    side_effect=GoogleAuthError('GCS auth error')):
                result = dl.download_prior_final_csv(source_dir=source_dir)
            self.assertIsNone(result)
            self.assertFalse(stale_file.exists())

    def test_download_prior_final_csv_logs_csv_uri_on_second_fetch_error(self):
        prior_version = '2026_12_26T00_00_00_000000_08_00'
        expected_csv_uri = (f'{dl.DEFAULT_PRIOR_GCS_PREFIX}/{prior_version}/'
                            'source_files/input_files/final_data.csv')

        def fake_request(url, **kwargs):
            del kwargs
            if url.endswith('/latest_version.txt'):
                return prior_version
            raise GoogleAPIError('CSV object missing')

        with tempfile.TemporaryDirectory() as tmpdir:
            source_dir = Path(tmpdir) / 'source_files'
            source_dir.mkdir(parents=True)
            stale_file = source_dir / dl.PREVIOUS_FINAL_CSV_FILENAME
            stale_file.write_text('stale content', encoding='utf-8')
            with (
                    mock.patch.object(dl.download_util,
                                      'request_url',
                                      side_effect=fake_request),
                    mock.patch.object(dl.log_util, 'log_struct') as
                    mock_log_struct,
                    mock.patch.object(dl.logging, 'warning') as mock_warn,
            ):
                result = dl.download_prior_final_csv(source_dir=source_dir)
            self.assertIsNone(result)
            self.assertFalse(stale_file.exists())
            mock_warn.assert_called_once()
            self.assertEqual(mock_warn.call_args.args[1], expected_csv_uri)
            self.assertTrue(mock_warn.call_args.kwargs.get('exc_info'))
            mock_log_struct.assert_called_once()
            self.assertEqual(mock_log_struct.call_args.args[2]['url'],
                             expected_csv_uri)

    def test_download_prior_final_csv_propagates_local_write_oserror(self):
        prior_version = '2026_12_26T00_00_00_000000_08_00'
        prior_csv = ('State or otherjurisdiction,Federal (FLSA),California\n'
                     '2026,7.25,16.90\n')

        def fake_request(url, **kwargs):
            del kwargs
            if url.endswith('/latest_version.txt'):
                return prior_version
            return prior_csv

        with tempfile.TemporaryDirectory() as tmpdir:
            source_dir = Path(tmpdir) / 'source_files'
            with mock.patch.object(dl.download_util,
                                   'request_url',
                                   side_effect=fake_request), mock.patch.object(
                                       dl,
                                       '_atomic_write_bytes',
                                       side_effect=OSError('disk full')):
                with self.assertRaisesRegex(OSError, 'disk full'):
                    dl.download_prior_final_csv(source_dir=source_dir)

    def test_download_page_raises_on_failed_http_request(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            dest = Path(tmpdir) / 'history.html'
            with mock.patch.object(dl.download_util,
                                   'request_url',
                                   return_value=None):
                with self.assertRaisesRegex(RuntimeError, 'Failed to download'):
                    dl.download_page(dl.HISTORY_URL,
                                     dest,
                                     required_marker='<table')
            self.assertFalse(dest.exists())

    def test_download_page_rejects_soft_404(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            dest = Path(tmpdir) / 'history.html'
            soft_404 = b'<html><body><h1>404 Not Found</h1></body></html>'
            with mock.patch.object(dl.download_util,
                                   'request_url',
                                   return_value=soft_404):
                with self.assertRaisesRegex(RuntimeError, 'Soft-404'):
                    dl.download_page(dl.HISTORY_URL,
                                     dest,
                                     required_marker='<table')
            self.assertFalse(dest.exists())

    def test_download_page_rejects_missing_marker(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            dest = Path(tmpdir) / 'state.html'
            unexpected = b'<html><body><p>Maintenance page</p></body></html>'
            with mock.patch.object(dl.download_util,
                                   'request_url',
                                   return_value=unexpected):
                with self.assertRaisesRegex(RuntimeError,
                                            'Expected content marker'):
                    dl.download_page(dl.STATE_CURRENT_URL,
                                     dest,
                                     required_marker='Basic Minimum Rate')
            self.assertFalse(dest.exists())

    def test_download_page_rejects_empty_payload(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            dest = Path(tmpdir) / 'history.html'
            with mock.patch.object(dl.download_util,
                                   'request_url',
                                   return_value=b'   '):
                with self.assertRaisesRegex(RuntimeError,
                                            'Empty response body'):
                    dl.download_page(dl.HISTORY_URL,
                                     dest,
                                     required_marker='<table')


if __name__ == '__main__':
    unittest.main()
