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
"""Unit tests for the CDC NORS Non-Infectious Diseases downloader."""

import os
import sys
import tempfile
import unittest
from unittest import mock

import requests

_REPO_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from statvar_imports.us_cdc.non_infectious_diseases import download

_VALID_CSV = (
    'Year,Month,State,Primary Mode,Etiology,Serotype or Genotype,'
    'Etiology Status,Setting,Illnesses,Hospitalizations,'
    'Info On Hospitalizations,Deaths,Info On Deaths,Food Vehicle,'
    'Food Contaminated Ingredient,IFSAC Category,Water Exposure,'
    'Water Type,Animal Type\n'
    '2023,12,California,Food,Norovirus,,Confirmed,Restaurant,12,1,12,0,12,,,,,,\n'
)


def _make_mock_response(status_code: int, body: bytes) -> mock.MagicMock:
    resp = mock.MagicMock()
    resp.status_code = status_code
    resp.iter_content.return_value = [body]
    resp.__enter__.return_value = resp
    resp.__exit__.return_value = False
    return resp


class DownloadTest(unittest.TestCase):
    """Tests download retries, validation, and atomic writes."""

    def test_download_success_publishes_atomically(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            with mock.patch.object(download.requests,
                                   'Session') as mock_session_cls:
                session = mock_session_cls.return_value
                session.get.return_value = _make_mock_response(
                    200, _VALID_CSV.encode('utf-8'))

                saved = download.download_nors_csv(
                    url='https://example.test/export.csv',
                    output_dir=tmpdir,
                    output_filename='export.csv',
                    retry_delay=0,
                )

            self.assertEqual(saved, os.path.join(tmpdir, 'export.csv'))
            with open(saved, 'r', encoding='utf-8') as fh:
                self.assertEqual(fh.read(), _VALID_CSV)
            self.assertEqual(os.listdir(tmpdir), ['export.csv'])

    def test_download_retries_transient_503_then_succeeds(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            with (
                    mock.patch.object(download.requests, 'Session') as
                    mock_session_cls,
                    mock.patch.object(download.time, 'sleep') as mock_sleep,
            ):
                session = mock_session_cls.return_value
                session.get.side_effect = [
                    _make_mock_response(503, b'Service Unavailable'),
                    requests.exceptions.Timeout('timed out'),
                    _make_mock_response(200, _VALID_CSV.encode('utf-8')),
                ]

                saved = download.download_nors_csv(
                    url='https://example.test/export.csv',
                    output_dir=tmpdir,
                    max_attempts=3,
                    retry_delay=1,
                )

            self.assertTrue(os.path.exists(saved))
            self.assertEqual(session.get.call_count, 3)
            self.assertEqual(mock_sleep.call_count, 2)

    def test_download_fails_fast_on_permanent_404(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            with (
                    mock.patch.object(download.requests, 'Session') as
                    mock_session_cls,
                    mock.patch.object(download.time, 'sleep') as mock_sleep,
            ):
                session = mock_session_cls.return_value
                session.get.return_value = _make_mock_response(
                    404, b'Not Found')

                with self.assertRaises(IOError) as cm:
                    download.download_nors_csv(
                        url='https://example.test/export.csv',
                        output_dir=tmpdir,
                        max_attempts=3,
                        retry_delay=1,
                    )

            self.assertIn('404', str(cm.exception))
            self.assertEqual(session.get.call_count, 1)
            self.assertEqual(mock_sleep.call_count, 0)
            self.assertEqual(os.listdir(tmpdir), [])

    def test_download_rejects_soft_404_html_and_leaves_no_partial_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            with (
                    mock.patch.object(download.requests, 'Session') as
                    mock_session_cls,
                    mock.patch.object(download.time, 'sleep'),
            ):
                session = mock_session_cls.return_value
                session.get.return_value = _make_mock_response(
                    200,
                    b'<!DOCTYPE html><html><body>404 Not Found</body></html>')

                with self.assertRaises(RuntimeError) as cm:
                    download.download_nors_csv(
                        url='https://example.test/export.csv',
                        output_dir=tmpdir,
                        max_attempts=2,
                        retry_delay=0,
                    )

            self.assertIn('HTML/JSON', str(cm.exception))
            self.assertEqual(os.listdir(tmpdir), [])

    def test_validate_raw_csv_rejects_missing_columns_and_header_only(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            bad_cols = os.path.join(tmpdir, 'bad_cols.csv')
            with open(bad_cols, 'w', encoding='utf-8') as fh:
                fh.write('Year,Month,State\n2023,1,California\n')
            with self.assertRaises(ValueError) as cm:
                download.validate_raw_csv(bad_cols,
                                          'https://example.test/x.csv')
            self.assertIn('missing required columns', str(cm.exception))

            header_only = os.path.join(tmpdir, 'header_only.csv')
            with open(header_only, 'w', encoding='utf-8') as fh:
                fh.write(_VALID_CSV.splitlines()[0] + '\n')
            with self.assertRaises(ValueError) as cm:
                download.validate_raw_csv(header_only,
                                          'https://example.test/x.csv')
            self.assertIn('0 data rows', str(cm.exception))


if __name__ == '__main__':
    unittest.main()
