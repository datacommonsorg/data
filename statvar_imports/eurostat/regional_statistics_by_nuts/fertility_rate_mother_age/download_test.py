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
"""Unit tests for Eurostat regional fertility data downloader."""

import gzip
import os
import sys
import tempfile
import unittest
from unittest import mock

_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_MODULE_DIR, '..', '..', '..', '..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from statvar_imports.eurostat.regional_statistics_by_nuts.fertility_rate_mother_age import download

_SAMPLE_TSV_V1 = ('freq,indic_de,unit,geo\\TIME_PERIOD\t2023 \t2024 \r\n'
                  'A,AGEMOTH,YR,AL\t29.6 \t29.6 \r\n')
_SAMPLE_TSV_V2 = ('freq,indic_de,unit,geo\\TIME_PERIOD\t2023 \t2024 \r\n'
                  'A,AGEMOTH,YR,AL\t29.6 \t29.7 \r\n')


class DownloadTest(unittest.TestCase):
    """Tests for download.download_data."""

    @mock.patch.object(download.download_util, 'request_url')
    def test_download_data_success_and_repeated_run_overwrites(
            self, mock_request_url):
        gz_payload_1 = gzip.compress(_SAMPLE_TSV_V1.encode('utf-8'))
        gz_payload_2 = gzip.compress(_SAMPLE_TSV_V2.encode('utf-8'))
        mock_request_url.side_effect = [gz_payload_1, gz_payload_2]

        with tempfile.TemporaryDirectory() as tmp_dir:
            gz_path, tsv_path = download.download_data(tmp_dir)
            self.assertEqual(gz_path,
                             os.path.join(tmp_dir, 'demo_r_find3.tsv.gz'))
            self.assertEqual(tsv_path, os.path.join(tmp_dir,
                                                    'demo_r_find3.tsv'))
            with open(gz_path, 'rb') as fp:
                self.assertEqual(fp.read(), gz_payload_1)
            with open(tsv_path, 'r', encoding='utf-8', newline='') as fp:
                self.assertEqual(fp.read(), _SAMPLE_TSV_V1)

            # Repeated execution should overwrite existing outputs with fresh data.
            gz_path2, tsv_path2 = download.download_data(tmp_dir)
            self.assertEqual(gz_path2, gz_path)
            self.assertEqual(tsv_path2, tsv_path)
            with open(gz_path2, 'rb') as fp:
                self.assertEqual(fp.read(), gz_payload_2)
            with open(tsv_path2, 'r', encoding='utf-8', newline='') as fp:
                self.assertEqual(fp.read(), _SAMPLE_TSV_V2)

        self.assertEqual(mock_request_url.call_count, 2)

    @mock.patch.object(download.download_util, 'request_url', return_value=None)
    def test_download_data_network_failure_raises(self, mock_request_url):
        with tempfile.TemporaryDirectory() as tmp_dir:
            with self.assertRaisesRegex(RuntimeError, 'Failed to download'):
                download.download_data(tmp_dir)
            self.assertEqual(os.listdir(tmp_dir), [])
        mock_request_url.assert_called_once()

    @mock.patch.object(download.download_util,
                       'request_url',
                       return_value=b'<html>404 Not Found</html>')
    def test_download_data_bad_gzip_raises_without_partial_output(
            self, mock_request_url):
        with tempfile.TemporaryDirectory() as tmp_dir:
            with self.assertRaisesRegex(RuntimeError, 'Failed to decompress'):
                download.download_data(tmp_dir)
            self.assertEqual(os.listdir(tmp_dir), [])
        mock_request_url.assert_called_once()

    @mock.patch.object(download.download_util, 'request_url')
    def test_download_data_truncated_gzip_raises_without_partial_output(
            self, mock_request_url):
        valid_gz = gzip.compress(_SAMPLE_TSV_V1.encode('utf-8'))
        mock_request_url.return_value = valid_gz[:-6]
        with tempfile.TemporaryDirectory() as tmp_dir:
            with self.assertRaisesRegex(RuntimeError, 'Failed to decompress'):
                download.download_data(tmp_dir)
            self.assertEqual(os.listdir(tmp_dir), [])
        mock_request_url.assert_called_once()

    @mock.patch.object(download.download_util, 'request_url')
    def test_download_data_corrupt_deflate_stream_raises_without_partial_output(
            self, mock_request_url):
        valid_gz = bytearray(gzip.compress(_SAMPLE_TSV_V1.encode('utf-8')))
        # Corrupt deflate payload bytes after the 10-byte gzip header.
        for idx in range(10, min(len(valid_gz) - 8, 16)):
            valid_gz[idx] ^= 0xFF
        mock_request_url.return_value = bytes(valid_gz)
        with tempfile.TemporaryDirectory() as tmp_dir:
            with self.assertRaisesRegex(RuntimeError, 'Failed to decompress'):
                download.download_data(tmp_dir)
            self.assertEqual(os.listdir(tmp_dir), [])
        mock_request_url.assert_called_once()

    @mock.patch.object(download.download_util, 'request_url')
    def test_download_data_soft_404_tsv_raises_without_partial_output(
            self, mock_request_url):
        mock_request_url.return_value = gzip.compress(b'<html>Not Found</html>')
        with tempfile.TemporaryDirectory() as tmp_dir:
            with self.assertRaisesRegex(RuntimeError,
                                        'Unexpected response content'):
                download.download_data(tmp_dir)
            self.assertEqual(os.listdir(tmp_dir), [])
        mock_request_url.assert_called_once()

    @mock.patch.object(download.download_util, 'request_url')
    def test_download_data_header_only_tsv_raises_without_partial_output(
            self, mock_request_url):
        mock_request_url.return_value = gzip.compress(
            b'freq,indic_de,unit,geo\\TIME_PERIOD\t2023 \t2024 \r\n')
        with tempfile.TemporaryDirectory() as tmp_dir:
            with self.assertRaisesRegex(RuntimeError, 'no data rows'):
                download.download_data(tmp_dir)
            self.assertEqual(os.listdir(tmp_dir), [])
        mock_request_url.assert_called_once()

    @mock.patch.object(download.download_util, 'request_url')
    def test_download_data_failed_refresh_preserves_existing_outputs(
            self, mock_request_url):
        gz_payload_1 = gzip.compress(_SAMPLE_TSV_V1.encode('utf-8'))
        mock_request_url.side_effect = [
            gz_payload_1,
            b'<html>503 Service Unavailable</html>',
            gzip.compress(b'<html>Soft 404</html>'),
        ]
        with tempfile.TemporaryDirectory() as tmp_dir:
            gz_path, tsv_path = download.download_data(tmp_dir)

            with self.assertRaisesRegex(RuntimeError, 'Failed to decompress'):
                download.download_data(tmp_dir)
            with self.assertRaisesRegex(RuntimeError,
                                        'Unexpected response content'):
                download.download_data(tmp_dir)

            self.assertEqual(sorted(os.listdir(tmp_dir)),
                             ['demo_r_find3.tsv', 'demo_r_find3.tsv.gz'])
            with open(gz_path, 'rb') as fp:
                self.assertEqual(fp.read(), gz_payload_1)
            with open(tsv_path, 'r', encoding='utf-8', newline='') as fp:
                self.assertEqual(fp.read(), _SAMPLE_TSV_V1)
        self.assertEqual(mock_request_url.call_count, 3)


if __name__ == '__main__':
    unittest.main()
