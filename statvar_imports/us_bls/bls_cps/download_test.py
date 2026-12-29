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
"""Unit tests for statvar_imports/us_bls/bls_cps/download.py."""

import csv
import os
import tempfile
import unittest
from unittest import mock

from curl_cffi import requests as curl_requests

from statvar_imports.us_bls.bls_cps import download

_TEST_DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                              'test_data')
_SAMPLE_RAW_FILE = os.path.join(_TEST_DATA_DIR, 'sample_ln.data.1.AllData')
_EXPECTED_STAGED_FILE = os.path.join(_TEST_DATA_DIR, 'bls_cps_input.csv')


class _FakeResponse:
    """Minimal mock HTTP response supporting headers and chunked streaming."""

    def __init__(
        self,
        status_code: int,
        body: bytes,
        headers: dict | None = None,
        has_close: bool = True,
    ):
        self.status_code = status_code
        self._body = body
        self.headers = headers or {}
        self.closed = False
        if not has_close:
            self.close = None

    def iter_content(self, chunk_size: int = 1024):
        for start in range(0, len(self._body), chunk_size):
            yield self._body[start:start + chunk_size]

    def close(self):
        self.closed = True


class DownloadTest(unittest.TestCase):

    def setUp(self):
        super().setUp()
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        with open(_SAMPLE_RAW_FILE, 'rb') as fh:
            self.sample_bytes = fh.read()

    def test_download_success_atomic_write_with_content_length(self):
        session = mock.MagicMock()
        resp = _FakeResponse(
            200,
            self.sample_bytes,
            headers={
                'Content-Type': 'text/plain',
                'Content-Length': str(len(self.sample_bytes)),
            },
        )
        session.get.return_value = resp

        dest = download.download_bls_cps_file(
            raw_dir=self.temp_dir.name,
            source_url='https://example.test/ln.data.1.AllData',
            session=session,
            retry_delay_secs=0,
        )

        self.assertEqual(dest,
                         os.path.join(self.temp_dir.name, 'ln.data.1.AllData'))
        self.assertTrue(os.path.exists(dest))
        self.assertFalse(os.path.exists(f'{dest}.tmp'))
        with open(dest, 'rb') as fh:
            self.assertEqual(fh.read(), self.sample_bytes)
        self.assertTrue(resp.closed)
        session.get.assert_called_once_with(
            'https://example.test/ln.data.1.AllData',
            timeout=download.DOWNLOAD_TIMEOUT_SECS,
            stream=True,
        )

    def test_download_accepts_utf8_bom_and_response_without_close(self):
        session = mock.MagicMock()
        bom_bytes = b'\xef\xbb\xbf' + self.sample_bytes
        resp = _FakeResponse(200, bom_bytes, has_close=False)
        session.get.return_value = resp

        dest = download.download_bls_cps_file(
            raw_dir=self.temp_dir.name,
            source_url='https://example.test/ln.data.1.AllData',
            session=session,
            retry_delay_secs=0,
        )
        self.assertTrue(os.path.exists(dest))

    def test_owned_session_created_and_closed_when_none(self):
        fake_session = mock.MagicMock()
        fake_session.get.return_value = _FakeResponse(200, self.sample_bytes)
        with mock.patch.object(download.curl_requests,
                               'Session',
                               return_value=fake_session) as mock_session_cls:
            dest = download.download_bls_cps_file(
                raw_dir=self.temp_dir.name,
                source_url='https://example.test/ln.data.1.AllData',
                retry_delay_secs=0,
            )

        self.assertTrue(os.path.exists(dest))
        mock_session_cls.assert_called_once_with(
            impersonate=download.DOWNLOAD_IMPERSONATE)
        fake_session.close.assert_called_once()

    def test_invalid_retry_args_raise_value_error(self):
        invalid_cases = [
            {
                'max_attempts': 0
            },
            {
                'retry_delay_secs': -1.0
            },
            {
                'retry_backoff': 0.5
            },
            {
                'retry_max_delay_secs': -1.0
            },
        ]
        for kwargs in invalid_cases:
            with self.subTest(**kwargs), self.assertRaises(ValueError):
                download.download_bls_cps_file(
                    raw_dir=self.temp_dir.name,
                    source_url='https://example.test/ln.data.1.AllData',
                    **kwargs,
                )

    @mock.patch('retry.api.time.sleep')
    def test_retries_transient_http_503_with_exponential_backoff(
            self, mock_sleep):
        session = mock.MagicMock()
        session.get.side_effect = [
            _FakeResponse(503, b'Service Unavailable'),
            _FakeResponse(403, b'Blocked transiently'),
            _FakeResponse(429, b'Too Many Requests'),
            _FakeResponse(500, b'Server Error'),
            _FakeResponse(200, self.sample_bytes),
        ]

        dest = download.download_bls_cps_file(
            raw_dir=self.temp_dir.name,
            source_url='https://example.test/ln.data.1.AllData',
            session=session,
            max_attempts=5,
            retry_delay_secs=1.0,
            retry_backoff=2.0,
            retry_max_delay_secs=3.0,
        )

        self.assertTrue(os.path.exists(dest))
        self.assertEqual(session.get.call_count, 5)
        self.assertEqual(
            mock_sleep.call_args_list,
            [mock.call(1.0),
             mock.call(2.0),
             mock.call(3.0),
             mock.call(3.0)],
        )

    @mock.patch('retry.api.time.sleep')
    def test_exhausts_retries_on_http_503_and_preserves_existing_file(
            self, mock_sleep):
        dest_path = os.path.join(self.temp_dir.name, 'ln.data.1.AllData')
        with open(dest_path, 'wb') as fh:
            fh.write(b'existing-good-content')

        session = mock.MagicMock()
        session.get.side_effect = [
            _FakeResponse(503, b'Unavailable'),
            _FakeResponse(503, b'Unavailable'),
        ]

        with self.assertRaises(RuntimeError) as ctx:
            download.download_bls_cps_file(
                raw_dir=self.temp_dir.name,
                source_url='https://example.test/ln.data.1.AllData',
                session=session,
                max_attempts=2,
                retry_delay_secs=1.0,
            )

        self.assertIn('HTTP 503', str(ctx.exception))
        self.assertEqual(session.get.call_count, 2)
        self.assertEqual(mock_sleep.call_count, 1)
        with open(dest_path, 'rb') as fh:
            self.assertEqual(fh.read(), b'existing-good-content')
        self.assertFalse(os.path.exists(f'{dest_path}.tmp'))

    @mock.patch('retry.api.time.sleep')
    def test_permanent_http_404_fails_immediately_without_retry(
            self, mock_sleep):
        session = mock.MagicMock()
        session.get.return_value = _FakeResponse(404, b'Not Found')

        with self.assertRaises(download.PermanentDownloadError):
            download.download_bls_cps_file(
                raw_dir=self.temp_dir.name,
                source_url='https://example.test/ln.data.1.AllData',
                session=session,
                max_attempts=3,
                retry_delay_secs=1.0,
            )

        self.assertEqual(session.get.call_count, 1)
        mock_sleep.assert_not_called()
        self.assertEqual(os.listdir(self.temp_dir.name), [])

    @mock.patch('retry.api.time.sleep')
    def test_rejects_truncated_content_length_and_retries(self, mock_sleep):
        session = mock.MagicMock()
        session.get.side_effect = [
            _FakeResponse(
                200,
                self.sample_bytes[:100],
                headers={'Content-Length': str(len(self.sample_bytes))},
            ),
            _FakeResponse(
                200,
                self.sample_bytes,
                headers={'Content-Length': str(len(self.sample_bytes))},
            ),
        ]

        dest = download.download_bls_cps_file(
            raw_dir=self.temp_dir.name,
            source_url='https://example.test/ln.data.1.AllData',
            session=session,
            max_attempts=2,
            retry_delay_secs=1.0,
        )

        self.assertTrue(os.path.exists(dest))
        self.assertEqual(session.get.call_count, 2)
        self.assertEqual(mock_sleep.call_count, 1)

    @mock.patch('retry.api.time.sleep')
    def test_rejects_html_content_type_and_multiline_soft_404(self, mock_sleep):
        session = mock.MagicMock()
        session.get.side_effect = [
            _FakeResponse(
                200,
                self.sample_bytes,
                headers={'Content-Type': 'text/html; charset=utf-8'},
            ),
            _FakeResponse(
                200,
                b'\n\n<html><body>Access Denied</body></html>',
                headers={'Content-Type': 'text/plain'},
            ),
        ]

        with self.assertRaises(RuntimeError) as ctx:
            download.download_bls_cps_file(
                raw_dir=self.temp_dir.name,
                source_url='https://example.test/ln.data.1.AllData',
                session=session,
                max_attempts=2,
                retry_delay_secs=0.5,
            )

        self.assertIn('HTML/XML or soft-404', str(ctx.exception))
        self.assertEqual(session.get.call_count, 2)
        self.assertEqual(mock_sleep.call_count, 1)
        self.assertEqual(os.listdir(self.temp_dir.name), [])

    def test_rejects_empty_response(self):
        session = mock.MagicMock()
        session.get.return_value = _FakeResponse(200, b'')

        with self.assertRaises(RuntimeError) as ctx:
            download.download_bls_cps_file(
                raw_dir=self.temp_dir.name,
                source_url='https://example.test/ln.data.1.AllData',
                session=session,
                max_attempts=1,
                retry_delay_secs=0,
            )

        self.assertIn('is empty', str(ctx.exception))

    def test_rejects_header_only_response(self):
        session = mock.MagicMock()
        session.get.return_value = _FakeResponse(
            200, b'series_id\tyear\tperiod\tvalue\n')

        with self.assertRaises(RuntimeError) as ctx:
            download.download_bls_cps_file(
                raw_dir=self.temp_dir.name,
                source_url='https://example.test/ln.data.1.AllData',
                session=session,
                max_attempts=1,
                retry_delay_secs=0,
            )

        self.assertIn('no data rows', str(ctx.exception))

    def test_rejects_missing_required_columns(self):
        session = mock.MagicMock()
        session.get.return_value = _FakeResponse(
            200, b'series_id\tyear\tperiod\nLNS11000000\t1948\tM01\n')

        with self.assertRaises(RuntimeError) as ctx:
            download.download_bls_cps_file(
                raw_dir=self.temp_dir.name,
                source_url='https://example.test/ln.data.1.AllData',
                session=session,
                max_attempts=1,
                retry_delay_secs=0,
            )

        self.assertIn("missing columns ['value']", str(ctx.exception))

    @mock.patch('retry.api.time.sleep')
    def test_retries_network_exception_then_fails(self, mock_sleep):
        session = mock.MagicMock()
        session.get.side_effect = curl_requests.RequestsError('timeout')

        with self.assertRaises(RuntimeError) as ctx:
            download.download_bls_cps_file(
                raw_dir=self.temp_dir.name,
                source_url='https://example.test/ln.data.1.AllData',
                session=session,
                max_attempts=2,
                retry_delay_secs=1.0,
            )

        self.assertIn('timeout', str(ctx.exception))
        self.assertEqual(session.get.call_count, 2)
        self.assertEqual(mock_sleep.call_count, 1)

    def test_download_redacts_userinfo_and_sensitive_query_params_in_logs(self):
        session = mock.MagicMock()
        session.get.return_value = _FakeResponse(404, b'Not Found')
        secret_url = ('https://user:supersecret@example.test/ln.data.1.AllData'
                      '?api_key=mysecret&foo=bar')

        with mock.patch.object(download.log_util,
                               'log_struct') as mock_log_struct:
            with self.assertRaises(download.PermanentDownloadError) as ctx:
                download.download_bls_cps_file(
                    raw_dir=self.temp_dir.name,
                    source_url=secret_url,
                    session=session,
                    max_attempts=1,
                    retry_delay_secs=0,
                )

        expected_redacted = ('https://[REDACTED]@example.test/ln.data.1.AllData'
                             '?api_key=[REDACTED]&foo=bar')
        self.assertIn(expected_redacted, str(ctx.exception))
        self.assertNotIn('supersecret', str(ctx.exception))
        self.assertNotIn('mysecret', str(ctx.exception))
        self.assertGreaterEqual(mock_log_struct.call_count, 2)
        for call in mock_log_struct.call_args_list:
            level, message, labels = call.args
            self.assertIn(level, ('INFO', 'ERROR'))
            self.assertNotIn('supersecret', message)
            self.assertNotIn('mysecret', message)
            self.assertEqual(labels['url'], expected_redacted)

    def test_download_emits_structured_logs_on_success_and_invalid_length(self):
        session = mock.MagicMock()
        session.get.return_value = _FakeResponse(
            200,
            self.sample_bytes,
            headers={
                'Content-Type': 'text/plain',
                'Content-Length': 'not-a-number',
            },
        )

        with mock.patch.object(download.log_util,
                               'log_struct') as mock_log_struct:
            dest = download.download_bls_cps_file(
                raw_dir=self.temp_dir.name,
                source_url='https://example.test/ln.data.1.AllData',
                session=session,
                retry_delay_secs=0,
            )

        self.assertTrue(os.path.exists(dest))
        events = [
            call.args[2]['event'] for call in mock_log_struct.call_args_list
        ]
        self.assertEqual(
            events,
            ['download_attempt', 'invalid_content_length', 'download_complete'],
        )


class MainTest(unittest.TestCase):

    def setUp(self):
        super().setUp()
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)

    def test_main_configures_logging_and_downloads_then_filters(self):
        raw_path = os.path.join(self.temp_dir.name, download.RAW_FILENAME)
        staged_path = os.path.join(self.temp_dir.name, 'staged.csv')
        fake_flags = mock.MagicMock(
            raw_dir=self.temp_dir.name,
            source_url='https://example.test/ln.data.1.AllData',
            staged_file=staged_path,
            skip_download=False,
        )

        with (
                mock.patch.object(download, '_FLAGS', fake_flags),
                mock.patch.object(download.log_util,
                                  'configure_logging') as mock_cfg,
                mock.patch.object(download.log_util,
                                  'install_redacting_filter') as mock_redact,
                mock.patch.object(download,
                                  'download_bls_cps_file',
                                  return_value=raw_path) as mock_dl,
                mock.patch.object(download, 'filter_bls_cps_file') as
                mock_filter,
        ):
            download.main(['download.py'])

        mock_cfg.assert_called_once_with(enable_cloud_logging=True)
        mock_redact.assert_called_once_with()
        mock_dl.assert_called_once_with(
            raw_dir=self.temp_dir.name,
            source_url='https://example.test/ln.data.1.AllData',
        )
        mock_filter.assert_called_once_with(raw_file=raw_path,
                                            output_file=staged_path)

    def test_main_skip_download_reuses_existing_raw_file(self):
        raw_path = os.path.join(self.temp_dir.name, download.RAW_FILENAME)
        staged_path = os.path.join(self.temp_dir.name, 'staged.csv')
        fake_flags = mock.MagicMock(
            raw_dir=self.temp_dir.name,
            source_url='https://example.test/ln.data.1.AllData',
            staged_file=staged_path,
            skip_download=True,
        )

        with (
                mock.patch.object(download, '_FLAGS', fake_flags),
                mock.patch.object(download.log_util,
                                  'configure_logging') as mock_cfg,
                mock.patch.object(download.log_util,
                                  'install_redacting_filter') as mock_redact,
                mock.patch.object(download.log_util,
                                  'log_struct') as mock_log_struct,
                mock.patch.object(download, 'download_bls_cps_file') as mock_dl,
                mock.patch.object(download, 'filter_bls_cps_file') as
                mock_filter,
        ):
            download.main(['download.py'])

        mock_cfg.assert_called_once_with(enable_cloud_logging=True)
        mock_redact.assert_called_once_with()
        mock_dl.assert_not_called()
        mock_log_struct.assert_called_once()
        self.assertEqual(mock_log_struct.call_args.args[2]['event'],
                         'download_skipped')
        mock_filter.assert_called_once_with(raw_file=raw_path,
                                            output_file=staged_path)


class FilterTest(unittest.TestCase):

    def setUp(self):
        super().setUp()
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)

    def test_filter_target_series_across_chunks_matches_fixture(self):
        out_path = os.path.join(self.temp_dir.name, 'bls_cps_input.csv')
        counts = download.filter_bls_cps_file(
            raw_file=_SAMPLE_RAW_FILE,
            output_file=out_path,
            chunk_size=5,
        )

        self.assertEqual(counts['total_rows'], 18)
        self.assertEqual(counts['matched_rows'], 16)
        self.assertEqual(counts['placeholder_rows'], 4)
        self.assertFalse(os.path.exists(f'{out_path}.tmp'))

        with open(out_path, 'r', encoding='utf-8') as fh:
            rows = list(csv.reader(fh))

        self.assertEqual(rows[0], ['series_id', 'year', 'period', 'value'])
        self.assertEqual(len(rows), 17)
        self.assertEqual({row[0] for row in rows[1:]},
                         set(download.TARGET_SERIES_IDS))
        self.assertIn(['LNS11000000', '2025', 'M10', '-'], rows)
        self.assertIn(['LNS14000000Q', '2025', 'Q04', '-'], rows)

        with (open(out_path, 'r', encoding='utf-8') as
              actual_fh, open(_EXPECTED_STAGED_FILE, 'r',
                              encoding='utf-8') as expected_fh):
            self.assertEqual(actual_fh.read(), expected_fh.read())

    def test_case_insensitive_headers_series_bom_and_ignores_unrelated_bad_rows(
            self):
        raw_path = os.path.join(self.temp_dir.name, 'mixed_case.tsv')
        out_path = os.path.join(self.temp_dir.name, 'out.csv')
        lines = [
            '\ufeffSERIES_ID\tYear\tPeriod\tValue\tFootnote_Codes',
            'BAD_UNRELATED_SHORT_ROW',
            'lns11000000\t1948\tM01\t60095\t',
            'Lns11000000q\t1948\tQ01\t60231\t',
            'lns12000000\t1948\tM01\t58061\t',
            'lns12000000q\t1948\tQ01\t57977\t',
            'lns13000000\t1948\tM01\t2034\t',
            'lns13000000q\t1948\tQ01\t2254\t',
            'lns14000000\t1948\tM01\t3.4\t',
            'lns14000000q\t1948\tQ01\t3.7\t',
        ]
        with open(raw_path, 'w', encoding='utf-8') as fh:
            fh.write('\n'.join(lines) + '\n')

        counts = download.filter_bls_cps_file(raw_file=raw_path,
                                              output_file=out_path)
        self.assertEqual(counts['matched_rows'], 8)
        with open(out_path, 'r', encoding='utf-8') as fh:
            rows = list(csv.reader(fh))
        self.assertEqual({row[0] for row in rows[1:]},
                         set(download.TARGET_SERIES_IDS))

    def test_invalid_chunk_size_raises_value_error(self):
        out_path = os.path.join(self.temp_dir.name, 'out.csv')
        with self.assertRaises(ValueError):
            download.filter_bls_cps_file(raw_file=_SAMPLE_RAW_FILE,
                                         output_file=out_path,
                                         chunk_size=0)

    def test_missing_raw_file_raises_file_not_found(self):
        missing = os.path.join(self.temp_dir.name, 'does_not_exist.tsv')
        out_path = os.path.join(self.temp_dir.name, 'out.csv')
        with self.assertRaises(FileNotFoundError):
            download.filter_bls_cps_file(raw_file=missing, output_file=out_path)

    def test_empty_raw_file_raises_and_preserves_existing_output(self):
        empty_raw = os.path.join(self.temp_dir.name, 'empty.tsv')
        out_path = os.path.join(self.temp_dir.name, 'out.csv')
        with open(empty_raw, 'w', encoding='utf-8') as fh:
            fh.write('')
        with open(out_path, 'w', encoding='utf-8') as fh:
            fh.write('existing-staged-data\n')

        with self.assertRaises(ValueError) as ctx:
            download.filter_bls_cps_file(raw_file=empty_raw,
                                         output_file=out_path)

        self.assertIn('is empty', str(ctx.exception))
        with open(out_path, 'r', encoding='utf-8') as fh:
            self.assertEqual(fh.read(), 'existing-staged-data\n')
        self.assertFalse(os.path.exists(f'{out_path}.tmp'))

    def test_missing_target_series_fails_fast_without_writing_output(self):
        partial_raw = os.path.join(self.temp_dir.name, 'partial.tsv')
        out_path = os.path.join(self.temp_dir.name, 'out.csv')
        with open(partial_raw, 'w', encoding='utf-8') as fh:
            fh.write('series_id\tyear\tperiod\tvalue\tfootnote_codes\n')
            fh.write('LNS11000000\t1948\tM01\t60095\t\n')

        with self.assertRaises(ValueError) as ctx:
            download.filter_bls_cps_file(raw_file=partial_raw,
                                         output_file=out_path)

        self.assertIn('missing expected target series', str(ctx.exception))
        self.assertFalse(os.path.exists(out_path))
        self.assertFalse(os.path.exists(f'{out_path}.tmp'))

    def test_missing_required_column_raises_value_error(self):
        bad_raw = os.path.join(self.temp_dir.name, 'bad_header.tsv')
        out_path = os.path.join(self.temp_dir.name, 'out.csv')
        with open(bad_raw, 'w', encoding='utf-8') as fh:
            fh.write('series_id\tyear\tperiod\n')
            fh.write('LNS11000000\t1948\tM01\n')

        with self.assertRaises(ValueError) as ctx:
            download.filter_bls_cps_file(raw_file=bad_raw, output_file=out_path)

        self.assertIn("missing required TSV columns ['value']",
                      str(ctx.exception))

    def test_malformed_target_row_raises_value_error(self):
        bad_raw = os.path.join(self.temp_dir.name, 'short_row.tsv')
        out_path = os.path.join(self.temp_dir.name, 'out.csv')
        with open(bad_raw, 'w', encoding='utf-8') as fh:
            fh.write('series_id\tyear\tperiod\tvalue\n')
            fh.write('LNS11000000\t1948\n')

        with self.assertRaises(ValueError) as ctx:
            download.filter_bls_cps_file(raw_file=bad_raw, output_file=out_path)

        self.assertIn('Malformed TSV row', str(ctx.exception))


if __name__ == '__main__':
    unittest.main()
