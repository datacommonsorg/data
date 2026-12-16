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
"""Unit tests for the BLS CPI downloader."""

import os
import stat
import sys
import tempfile
import unittest
from unittest import mock

from curl_cffi import requests

_REPO_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), '..', '..', '..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from statvar_imports.us_bls.cpi import download

_VALID_BLS_PAYLOAD = (
    b'series_id        \tyear\tperiod\t       value\tfootnote_codes\r\n'
    b'CUUR0000SA0      \t1947\tM01\t        21.5\t\r\n')


def _make_response(status_code: int, content: bytes) -> mock.Mock:
    response = mock.Mock()
    response.status_code = status_code
    response.content = content
    return response


class DownloadTest(unittest.TestCase):

    def test_download_all_success_and_atomic_write(self):
        responses = {
            download.CSV_URLS['cpi_u']:
                _make_response(200, _VALID_BLS_PAYLOAD),
            download.CSV_URLS['cpi_w']:
                _make_response(200,
                               _VALID_BLS_PAYLOAD.replace(b'CUUR', b'CWUR')),
            download.CSV_URLS['c_cpi_u']:
                _make_response(200,
                               _VALID_BLS_PAYLOAD.replace(b'CUUR', b'SUUR')),
        }

        def fake_get(url, headers, impersonate, timeout):
            self.assertEqual(headers, dict(download.REQUEST_HEADERS))
            self.assertEqual(impersonate, 'chrome124')
            self.assertEqual(timeout, 15)
            return responses[url]

        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(download.requests,
                                   'get',
                                   side_effect=fake_get) as mock_get:
                written = download.download_all(
                    output_dir=tmp_dir,
                    timeout=15,
                    tries=3,
                    delay=0,
                    backoff=1,
                )

            self.assertEqual(mock_get.call_count, 3)
            self.assertEqual(len(written), 3)
            self.assertEqual(
                sorted(os.listdir(tmp_dir)),
                ['c_cpi_u.csv', 'cpi_u.csv', 'cpi_w.csv'],
            )
            with open(os.path.join(tmp_dir, 'cpi_u.csv'), 'rb') as f:
                self.assertEqual(f.read(), _VALID_BLS_PAYLOAD)

    def test_retries_transient_503_and_429_then_succeeds(self):
        side_effects = [
            _make_response(503, b'Service Unavailable'),
            _make_response(429, b'Too Many Requests'),
            _make_response(200, _VALID_BLS_PAYLOAD),
        ]
        with mock.patch.object(download.requests,
                               'get',
                               side_effect=side_effects) as mock_get:
            content = download.fetch_url(
                download.CSV_URLS['cpi_u'],
                timeout=10,
                tries=3,
                delay=0,
                backoff=1,
            )

        self.assertEqual(content, _VALID_BLS_PAYLOAD)
        self.assertEqual(mock_get.call_count, 3)

    def test_transient_500_exhausts_retries_and_raises(self):
        url = download.CSV_URLS['cpi_u']
        with mock.patch.object(
                download.requests,
                'get',
                return_value=_make_response(500, b'Internal Server Error'),
        ) as mock_get:
            with self.assertLogs('absl', level='ERROR') as cm:
                with self.assertRaises(download.DownloadError):
                    download.fetch_url(
                        url,
                        timeout=10,
                        tries=3,
                        delay=0,
                        backoff=1,
                    )

        self.assertEqual(mock_get.call_count, 3)
        self.assertTrue(
            any('HTTP GET' in msg and url in msg and '3 attempt(s)' in msg
                for msg in cm.output),
            f'Missing retry exhaustion ERROR log: {cm.output}',
        )

    def test_permanent_4xx_fails_fast_without_retry(self):
        for status_code in (403, 404):
            with self.subTest(status_code=status_code):
                with mock.patch.object(
                        download.requests,
                        'get',
                        return_value=_make_response(status_code, b'Not Found'),
                ) as mock_get:
                    with self.assertRaises(download.DownloadError):
                        download.fetch_url(
                            download.CSV_URLS['cpi_u'],
                            timeout=10,
                            tries=3,
                            delay=0,
                            backoff=1,
                        )
                self.assertEqual(mock_get.call_count, 1)

    def test_timeout_retries_and_propagates_when_exhausted(self):
        url = download.CSV_URLS['cpi_u']
        with mock.patch.object(
                download.requests,
                'get',
                side_effect=requests.exceptions.Timeout('timed out'),
        ) as mock_get:
            with self.assertLogs('absl', level='ERROR') as cm:
                with self.assertRaises(requests.RequestsError):
                    download.fetch_url(
                        url,
                        timeout=5,
                        tries=2,
                        delay=0,
                        backoff=1,
                    )

        self.assertEqual(mock_get.call_count, 2)
        self.assertTrue(
            any('HTTP GET' in msg and url in msg and '2 attempt(s)' in msg
                for msg in cm.output),
            f'Missing timeout exhaustion ERROR log: {cm.output}',
        )

    def test_rejects_empty_and_soft_404_payloads_without_writing_file(self):
        bad_payloads = [
            ('empty', b''),
            ('whitespace', b'   \r\n\t '),
            ('html_doctype', b'<!DOCTYPE html><html><body>404</body></html>'),
            ('html_tag', b'<html><title>Page Not Found</title></html>'),
            ('unexpected_text', b'404 Not Found'),
            (
                'header_only',
                b'series_id        \tyear\tperiod\t       value\t'
                b'footnote_codes\r\n',
            ),
            (
                'header_and_blank_lines',
                b'series_id\tyear\tperiod\tvalue\r\n   \r\n\t\r\n',
            ),
            (
                'header_and_malformed_row',
                b'series_id\tyear\tperiod\tvalue\r\nnot-a-tsv-row\r\n',
            ),
            (
                'header_and_empty_required_cells',
                b'series_id\tyear\tperiod\tvalue\r\nCUUR0000SA0\t\t\t\r\n',
            ),
        ]
        url = download.CSV_URLS['cpi_u']
        for label, payload in bad_payloads:
            with self.subTest(label=label):
                with tempfile.TemporaryDirectory() as tmp_dir:
                    with mock.patch.object(
                            download.requests,
                            'get',
                            return_value=_make_response(200, payload),
                    ) as mock_get:
                        with self.assertLogs('absl', level='ERROR') as cm:
                            with self.assertRaises(
                                    download.DownloadError) as err:
                                download.download_all(
                                    output_dir=tmp_dir,
                                    urls={'cpi_u': url},
                                    timeout=10,
                                    tries=3,
                                    delay=0,
                                    backoff=1,
                                )
                    self.assertEqual(mock_get.call_count, 1)
                    self.assertEqual(os.listdir(tmp_dir), [])
                    self.assertIn('200', str(err.exception))
                    self.assertIn(url, str(err.exception))
                    self.assertTrue(
                        any('HTTP GET' in msg and url in msg and '200' in msg
                            for msg in cm.output),
                        f'Missing HTTP 200 failure log for {label}: '
                        f'{cm.output}',
                    )

    def test_accepts_utf8_bom_and_writes_readable_file(self):
        bom_payload = b'\xef\xbb\xbf' + _VALID_BLS_PAYLOAD
        url = download.CSV_URLS['cpi_u']
        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(
                    download.requests,
                    'get',
                    return_value=_make_response(200, bom_payload),
            ):
                written = download.download_all(
                    output_dir=tmp_dir,
                    urls={'cpi_u': url},
                    timeout=10,
                    tries=1,
                    delay=0,
                    backoff=1,
                )
            self.assertEqual(len(written), 1)
            mode = stat.S_IMODE(os.stat(written[0]).st_mode)
            self.assertEqual(mode, 0o644)

    def test_atomic_write_supports_bare_filename(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            old_cwd = os.getcwd()
            try:
                os.chdir(tmp_dir)
                download._write_file_atomically('bare.csv', _VALID_BLS_PAYLOAD)
            finally:
                os.chdir(old_cwd)
            target = os.path.join(tmp_dir, 'bare.csv')
            with open(target, 'rb') as f:
                self.assertEqual(f.read(), _VALID_BLS_PAYLOAD)
            self.assertEqual(stat.S_IMODE(os.stat(target).st_mode), 0o644)

    def test_atomic_write_cleans_up_temp_file_on_replace_error(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            target = os.path.join(tmp_dir, 'cpi_u.csv')
            with open(target, 'wb') as f:
                f.write(b'existing-content')

            with mock.patch.object(download.os,
                                   'replace',
                                   side_effect=OSError('disk full')):
                with self.assertRaises(OSError):
                    download._write_file_atomically(target, _VALID_BLS_PAYLOAD)

            self.assertEqual(os.listdir(tmp_dir), ['cpi_u.csv'])
            with open(target, 'rb') as f:
                self.assertEqual(f.read(), b'existing-content')

    def test_download_all_writes_nothing_if_later_series_fails(self):
        responses = {
            download.CSV_URLS['cpi_u']:
                _make_response(200, _VALID_BLS_PAYLOAD),
            download.CSV_URLS['cpi_w']:
                _make_response(404, b'Not Found'),
            download.CSV_URLS['c_cpi_u']:
                _make_response(200, _VALID_BLS_PAYLOAD),
        }
        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(
                    download.requests,
                    'get',
                    side_effect=lambda url, **_: responses[url],
            ):
                with self.assertRaises(download.DownloadError):
                    download.download_all(
                        output_dir=tmp_dir,
                        timeout=10,
                        tries=1,
                        delay=0,
                        backoff=1,
                    )
            self.assertEqual(os.listdir(tmp_dir), [])

    def test_fetch_url_validates_bounds(self):
        url = download.CSV_URLS['cpi_u']
        with self.assertRaises(ValueError):
            download.fetch_url(url, timeout=0)
        with self.assertRaises(ValueError):
            download.fetch_url(url, tries=0)
        with self.assertRaises(ValueError):
            download.fetch_url(url, delay=-1)
        with self.assertRaises(ValueError):
            download.fetch_url(url, backoff=0.5)


if __name__ == '__main__':
    unittest.main()
