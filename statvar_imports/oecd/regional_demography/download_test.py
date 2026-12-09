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

import os
import sys
import tempfile
import unittest
from unittest import mock

import pandas as pd
import requests

_REPO_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), '..', '..', '..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from statvar_imports.oecd.regional_demography import download


class DownloadTest(unittest.TestCase):

    def test_download_data_writes_file_and_returns_df(self):
        csv_bytes = b'REF_AREA,TIME_PERIOD,OBS_VALUE\nAT11,2020,76.3\n'
        mock_response = mock.Mock()
        mock_response.iter_content.return_value = [csv_bytes]

        with tempfile.TemporaryDirectory() as tmp_dir:
            out_path = os.path.join(tmp_dir, 'out.csv')
            with mock.patch.object(download.requests,
                                   'get',
                                   return_value=mock_response) as mock_get:
                df = download.download_data_to_file_and_df(
                    'https://example.org/data.csv',
                    filename=out_path,
                    is_download_required=True)

            mock_get.assert_called_once_with('https://example.org/data.csv',
                                             stream=True)
            with open(out_path, 'rb') as f:
                self.assertEqual(f.read(), csv_bytes)
            expected = pd.DataFrame({
                'REF_AREA': ['AT11'],
                'TIME_PERIOD': [2020],
                'OBS_VALUE': [76.3],
            })
            pd.testing.assert_frame_equal(df, expected)

    def test_download_retry_retries_on_request_exception(self):
        mock_response = mock.Mock()
        with mock.patch.object(download.requests,
                               'get',
                               side_effect=[
                                   requests.RequestException('transient'),
                                   mock_response,
                               ]) as mock_get, mock.patch('time.sleep'):
            result = download.download_retry('https://example.org/data.csv')

        self.assertIs(result, mock_response)
        self.assertEqual(mock_get.call_count, 2)

    def test_read_from_local_csv_filepath(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            csv_path = os.path.join(tmp_dir, 'local.csv')
            with open(csv_path, 'w', encoding='utf-8') as f:
                f.write('REF_AREA,TIME_PERIOD,OBS_VALUE\nUSA,2021,36.2\n')

            df = download.download_data_to_file_and_df(
                '',
                filename=False,
                is_download_required=False,
                csv_filepath=csv_path)

            expected = pd.DataFrame({
                'REF_AREA': ['USA'],
                'TIME_PERIOD': [2021],
                'OBS_VALUE': [36.2],
            })
            pd.testing.assert_frame_equal(df, expected)


if __name__ == '__main__':
    unittest.main()
