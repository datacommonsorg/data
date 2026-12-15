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
"""Unit tests for USDOL ETA 539 downloader."""

import os
import sys
import tempfile
import unittest
from unittest import mock

import requests

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(_SCRIPT_DIR)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from statvar_imports.usa_dol.eta539 import download

_VALID_HEADER = ','.join(download.EXPECTED_HEADER)
_VALID_ROW = (
    'AK,2026-11-28,47,2026-11-21,100,5,1,0,0,500,20,3,0,0,10,5,0,0,480,'
    '100000,0.48,0.50,96.0,E,2020-09-19')


class _FakeResponse:
    """Minimal mock of requests.Response for streaming tests."""

    def __init__(
        self,
        status_code: int = 200,
        chunks: list[bytes] | None = None,
        headers: dict[str, str] | None = None,
    ):
        self.status_code = status_code
        self._chunks = chunks if chunks is not None else []
        self.headers = headers or {'Content-Type': 'text/csv'}

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        return False

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f'HTTP {self.status_code}')

    def iter_content(self, chunk_size: int = 65536):
        del chunk_size
        yield from self._chunks


class DownloadTest(unittest.TestCase):

    def test_download_happy_path_and_atomic_replace(self):
        payload = f'{_VALID_HEADER}\n{_VALID_ROW}\n'.encode('utf-8')
        mock_session = mock.MagicMock(spec=requests.Session)
        mock_session.get.return_value = _FakeResponse(
            status_code=200,
            chunks=[payload[:40], payload[40:]],
        )

        with tempfile.TemporaryDirectory() as tmp_dir:
            existing = os.path.join(tmp_dir, 'ar539.csv')
            with open(existing, 'w', encoding='utf-8') as f_old:
                f_old.write('stale')

            with self.assertLogs(level='INFO') as log_ctx:
                result = download.download_eta539_csv(
                    download_url='https://oui.doleta.gov/unemploy/csv/ar539.csv',
                    output_dir=tmp_dir,
                    timeout_seconds=15.0,
                    session=mock_session,
                )

            self.assertEqual(result, existing)
            with open(result, 'r', encoding='utf-8') as f_out:
                self.assertEqual(f_out.read(), payload.decode('utf-8'))
            # No leftover temp files.
            self.assertEqual(os.listdir(tmp_dir), ['ar539.csv'])
            mock_session.get.assert_called_once_with(
                'https://oui.doleta.gov/unemploy/csv/ar539.csv',
                stream=True,
                timeout=15.0,
                verify=True,
            )
            combined_logs = '\n'.join(log_ctx.output)
            self.assertIn('https://oui.doleta.gov/unemploy/csv/ar539.csv',
                          combined_logs)
            self.assertIn('status=200', combined_logs)

    def test_http_error_propagates_and_preserves_existing_file(self):
        mock_session = mock.MagicMock(spec=requests.Session)
        mock_session.get.return_value = _FakeResponse(status_code=404,
                                                      chunks=[b''])

        with tempfile.TemporaryDirectory() as tmp_dir:
            existing = os.path.join(tmp_dir, 'ar539.csv')
            with open(existing, 'w', encoding='utf-8') as f_old:
                f_old.write('previous-good')

            with self.assertRaises(requests.HTTPError):
                download.download_eta539_csv(
                    output_dir=tmp_dir,
                    session=mock_session,
                )
            with open(existing, 'r', encoding='utf-8') as f_out:
                self.assertEqual(f_out.read(), 'previous-good')
            self.assertEqual(os.listdir(tmp_dir), ['ar539.csv'])

    def test_rejects_html_soft_404(self):
        mock_session = mock.MagicMock(spec=requests.Session)
        mock_session.get.return_value = _FakeResponse(
            status_code=200,
            chunks=[b'<!DOCTYPE html><html><body>Not Found</body></html>'],
            headers={'Content-Type': 'text/html; charset=utf-8'},
        )

        with tempfile.TemporaryDirectory() as tmp_dir:
            with self.assertRaisesRegex(ValueError, 'Soft-404 / HTML'):
                download.download_eta539_csv(
                    output_dir=tmp_dir,
                    session=mock_session,
                )
            self.assertEqual(os.listdir(tmp_dir), [])

    def test_rejects_invalid_csv_header(self):
        bad_payload = b'st,rptdate,c1,c2\nAK,2026-11-28,1,2\n'
        mock_session = mock.MagicMock(spec=requests.Session)
        mock_session.get.return_value = _FakeResponse(
            status_code=200,
            chunks=[bad_payload],
        )

        with tempfile.TemporaryDirectory() as tmp_dir:
            with self.assertRaisesRegex(ValueError, 'Unexpected CSV header'):
                download.download_eta539_csv(
                    output_dir=tmp_dir,
                    session=mock_session,
                )
            self.assertEqual(os.listdir(tmp_dir), [])

    def test_rejects_header_only_csv(self):
        header_only = f'{_VALID_HEADER}\n'.encode('utf-8')
        mock_session = mock.MagicMock(spec=requests.Session)
        mock_session.get.return_value = _FakeResponse(
            status_code=200,
            chunks=[header_only],
        )

        with tempfile.TemporaryDirectory() as tmp_dir:
            with self.assertRaisesRegex(ValueError, '0 data rows'):
                download.download_eta539_csv(
                    output_dir=tmp_dir,
                    session=mock_session,
                )
            self.assertEqual(os.listdir(tmp_dir), [])

    def test_create_retry_session_config(self):
        session = download.create_retry_session(retry_tries=4,
                                                retry_backoff=1.5)
        try:
            adapter = session.get_adapter('https://oui.doleta.gov')
            self.assertEqual(adapter.max_retries.total, 4)
            self.assertEqual(adapter.max_retries.backoff_factor, 1.5)
            self.assertEqual(
                adapter.max_retries.status_forcelist,
                (429, 500, 502, 503, 504),
            )
            self.assertIn('User-Agent', session.headers)
        finally:
            session.close()

    def test_resolve_relative_output_dir(self):
        resolved = download.resolve_output_dir(download.DEFAULT_OUTPUT_DIR)
        self.assertEqual(resolved, os.path.join(_SCRIPT_DIR, 'input_files'))


if __name__ == '__main__':
    unittest.main()
