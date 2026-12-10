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

import os
import tempfile
import unittest
from unittest import mock

from curl_cffi import requests as curl_requests

from statvar_imports.us_bls.bls_cps import download

_TEST_DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                              'test_data')
_SAMPLE_RAW_FILE = os.path.join(_TEST_DATA_DIR, 'sample_ln.data.1.AllData')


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

    def test_invalid_max_attempts_raises_value_error(self):
        with self.assertRaises(ValueError):
            download.download_bls_cps_file(
                raw_dir=self.temp_dir.name,
                source_url='https://example.test/ln.data.1.AllData',
                max_attempts=0,
            )

    @mock.patch.object(download.time, 'sleep')
    def test_retries_transient_http_503_then_succeeds(self, mock_sleep):
        session = mock.MagicMock()
        session.get.side_effect = [
            _FakeResponse(503, b'Service Unavailable'),
            _FakeResponse(403, b'Blocked transiently'),
            _FakeResponse(200, self.sample_bytes),
        ]

        dest = download.download_bls_cps_file(
            raw_dir=self.temp_dir.name,
            source_url='https://example.test/ln.data.1.AllData',
            session=session,
            max_attempts=3,
            retry_delay_secs=1.0,
        )

        self.assertTrue(os.path.exists(dest))
        self.assertEqual(session.get.call_count, 3)
        self.assertEqual(mock_sleep.call_args_list,
                         [mock.call(1.0), mock.call(2.0)])

    @mock.patch.object(download.time, 'sleep')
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

    @mock.patch.object(download.time, 'sleep')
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

    @mock.patch.object(download.time, 'sleep')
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

    @mock.patch.object(download.time, 'sleep')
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

    @mock.patch.object(download.time, 'sleep')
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

    def test_redact_url_for_log_strips_query_values(self):
        self.assertEqual(
            download._redact_url_for_log(
                'https://example.test/file?api_key=secret&foo=bar'),
            'https://example.test/file?api_key=%3Credacted%3E&foo=%3Credacted%3E',
        )
        self.assertEqual(
            download._redact_url_for_log('https://example.test/file'),
            'https://example.test/file',
        )


if __name__ == '__main__':
    unittest.main()
