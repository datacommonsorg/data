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
"""Unit tests for UK MHCLG English Indices of Deprivation downloader."""

import json
import os
import tempfile
import unittest
from unittest import mock

import requests

from statvar_imports.uk_mhclg.imd import download

_TEST_DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                              'test_data')


def _make_response(status_code: int, content: bytes) -> mock.MagicMock:
    resp = mock.MagicMock()
    resp.status_code = status_code
    resp.ok = 200 <= status_code < 300
    resp.content = content
    return resp


class DownloadTest(unittest.TestCase):

    def setUp(self):
        super().setUp()
        with open(os.path.join(_TEST_DATA_DIR, 'api_response_2019.json'),
                  'rb') as f:
            self._api_bytes = f.read()
        with open(os.path.join(_TEST_DATA_DIR, 'iod2019_file7.csv'), 'rb') as f:
            self._csv_bytes = f.read()

    def test_find_file7_csv_url_2019_and_2025(self):
        payload_2019 = json.loads(self._api_bytes.decode('utf-8'))
        url_2019 = download.find_file7_csv_url(
            payload_2019, 'https://www.gov.uk/api/content/test')
        self.assertIn('File_7_-_All_IoD2019', url_2019)

        payload_2025 = {
            'details': {
                'attachments': [
                    {
                        'title':
                            'File 7: All ranks, scores, deciles and population denominators for the Indices of Deprivation',
                        'url':
                            'https://assets.publishing.service.gov.uk/media/abc/File_7_IoD2025_All_Ranks_Scores_Deciles_Population_Denominators.csv',
                        'content_type':
                            'text/csv',
                    },
                    {
                        'title':
                            'File 8: Underlying indicators',
                        'url':
                            'https://assets.publishing.service.gov.uk/media/def/File_8_IoD2025.xlsx',
                        'content_type':
                            'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                    },
                ]
            }
        }
        url_2025 = download.find_file7_csv_url(
            payload_2025, 'https://www.gov.uk/api/content/test2025')
        self.assertTrue(url_2025.endswith('.csv'))
        self.assertIn('File_7_IoD2025', url_2025)

    def test_find_file7_csv_url_missing_raises(self):
        with self.assertRaisesRegex(ValueError,
                                    'Expected exactly 1 File 7 CSV'):
            download.find_file7_csv_url({'details': {
                'attachments': []
            }}, 'https://www.gov.uk/api/content/empty')

    def test_find_file7_csv_url_malformed_payload_raises(self):
        with self.assertRaisesRegex(ValueError,
                                    'Expected a dictionary payload'):
            download.find_file7_csv_url([],
                                        'https://www.gov.uk/api/content/list')
        with self.assertRaisesRegex(ValueError,
                                    'Expected exactly 1 File 7 CSV'):
            download.find_file7_csv_url({'details': None},
                                        'https://www.gov.uk/api/content/null')
        with self.assertRaisesRegex(ValueError,
                                    'Unexpected details.attachments'):
            download.find_file7_csv_url({'details': {
                'attachments': 'bad'
            }}, 'https://www.gov.uk/api/content/bad-attachments')

    def test_blank_comma_only_csv_rows_rejected(self):
        header = 'LSOA code (2011),' + ','.join(f'col_{i}' for i in range(52))
        blank_row = ',' * 52
        payload = f'{header}\n{blank_row}\n'.encode('utf-8')
        with self.assertRaisesRegex(ValueError, 'contains 0 data rows'):
            download.validate_csv_payload(
                payload, 'https://assets.publishing.service.gov.uk/blank.csv')

    def test_download_success_writes_raw_files_atomically(self):
        session = mock.MagicMock(spec=requests.Session)
        session.get.side_effect = [
            _make_response(200, self._api_bytes),
            _make_response(200, self._csv_bytes),
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            api_path, csv_path = download.download_imd_file7(
                release_year='2019',
                output_dir=tmpdir,
                max_retries=2,
                retry_backoff_secs=0.0,
                session=session,
            )
            self.assertEqual(
                api_path, os.path.join(tmpdir, 'govuk_content_api_2019.json'))
            self.assertEqual(csv_path, os.path.join(tmpdir,
                                                    'iod2019_file7.csv'))
            with open(api_path, 'rb') as f:
                self.assertEqual(f.read(), self._api_bytes)
            with open(csv_path, 'rb') as f:
                self.assertEqual(f.read(), self._csv_bytes)
            # Confirm no stray temp files remain after atomic rename.
            self.assertCountEqual(
                os.listdir(tmpdir),
                ['govuk_content_api_2019.json', 'iod2019_file7.csv'],
            )
            self.assertEqual(session.get.call_count, 2)

    @mock.patch.object(download.time, 'sleep')
    def test_retry_on_transient_503_then_succeeds(self, mock_sleep):
        session = mock.MagicMock(spec=requests.Session)
        session.get.side_effect = [
            _make_response(503, b'Service Unavailable'),
            _make_response(200, self._api_bytes),
            requests.exceptions.Timeout('read timed out'),
            _make_response(200, self._csv_bytes),
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            _, csv_path = download.download_imd_file7(
                release_year='2019',
                output_dir=tmpdir,
                max_retries=3,
                retry_backoff_secs=1.0,
                session=session,
            )
            self.assertTrue(os.path.exists(csv_path))
            self.assertEqual(session.get.call_count, 4)
            self.assertEqual(mock_sleep.call_count, 2)

    @mock.patch.object(download.time, 'sleep')
    def test_permanent_404_fails_without_retry(self, mock_sleep):
        session = mock.MagicMock(spec=requests.Session)
        session.get.return_value = _make_response(404, b'Not Found')
        with tempfile.TemporaryDirectory() as tmpdir:
            with self.assertRaisesRegex(RuntimeError, 'Permanent HTTP 404'):
                download.download_imd_file7(
                    release_year='2099',
                    output_dir=tmpdir,
                    max_retries=3,
                    retry_backoff_secs=1.0,
                    session=session,
                )
            self.assertEqual(session.get.call_count, 1)
            mock_sleep.assert_not_called()
            self.assertEqual(os.listdir(tmpdir), [])

    def test_soft_404_html_on_200_rejected(self):
        session = mock.MagicMock(spec=requests.Session)
        session.get.side_effect = [
            _make_response(200, self._api_bytes),
            _make_response(
                200,
                b'<!DOCTYPE html><html><body>Page not found</body></html>'),
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            with self.assertRaisesRegex(ValueError, 'Soft-404 or HTML'):
                download.download_imd_file7(
                    release_year='2019',
                    output_dir=tmpdir,
                    max_retries=1,
                    retry_backoff_secs=0.0,
                    session=session,
                )
            self.assertEqual(os.listdir(tmpdir), [])

    def test_invalid_csv_header_rejected(self):
        with self.assertRaisesRegex(ValueError, 'Unexpected first column'):
            download.validate_csv_payload(
                b'wrong_col,col2\n1,2\n',
                'https://assets.publishing.service.gov.uk/test.csv',
            )

    @mock.patch.object(download.time, 'sleep')
    def test_retry_exhaustion_raises(self, mock_sleep):
        session = mock.MagicMock(spec=requests.Session)
        session.get.side_effect = requests.exceptions.ConnectionError('reset')
        with tempfile.TemporaryDirectory() as tmpdir:
            with self.assertRaisesRegex(RuntimeError, 'after 2 attempts'):
                download.download_imd_file7(
                    release_year='2019',
                    output_dir=tmpdir,
                    max_retries=2,
                    retry_backoff_secs=0.5,
                    session=session,
                )
            self.assertEqual(session.get.call_count, 2)
            mock_sleep.assert_called_once_with(0.5)


if __name__ == '__main__':
    unittest.main()
