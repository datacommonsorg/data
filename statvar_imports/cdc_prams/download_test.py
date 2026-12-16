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
"""Unit tests for the CDC PRAMS downloader."""

import os
import sys
import tempfile
import unittest
from unittest import mock

_REPO_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from statvar_imports.cdc_prams import download


class DownloadTest(unittest.TestCase):
    """Tests discovery and file validation in download.py."""

    def test_discover_excel_url_selects_latest_year_range(self):
        html = (
            '<html><body>'
            '<a href="/prams/media/files/2023/08/PRAMS-MCH-Indicators-2016-2021-508.xlsx">2021</a>'
            '<a href="/prams/media/files/2024/08/PRAMS-MCH-Indicators-2016-2022-508.xlsx">2022</a>'
            '</body></html>')
        with mock.patch.object(download, '_get_session') as mock_session:
            mock_resp = mock_session.return_value.get.return_value
            mock_resp.text = html
            mock_resp.raise_for_status.return_value = None

            url = download.discover_excel_url(allow_fallback=False)
            self.assertEqual(
                url, 'https://www.cdc.gov/prams/media/files/2024/08/'
                'PRAMS-MCH-Indicators-2016-2022-508.xlsx')

    def test_discover_excel_url_fails_fast_on_error(self):
        with mock.patch.object(download, '_get_session') as mock_session:
            mock_resp = mock_session.return_value.get.return_value
            mock_resp.text = '<html>No links here</html>'
            mock_resp.raise_for_status.return_value = None

            with self.assertRaises(RuntimeError):
                download.discover_excel_url(allow_fallback=False)

            fallback = download.discover_excel_url(allow_fallback=True)
            self.assertEqual(fallback, download._FALLBACK_URL)

    def test_download_file_saves_valid_xlsx_atomically(self):
        payload = b'PK\x03\x04' + (b'0' * 1500)
        url = ('https://www.cdc.gov/prams/media/files/2024/08/'
               'PRAMS-MCH-Indicators-2016-2022-508.xlsx')
        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(download, '_get_session') as mock_session:
                mock_resp = mock_session.return_value.get.return_value
                mock_resp.content = payload
                mock_resp.raise_for_status.return_value = None

                download.download_file([url], tmp_dir, overwrite=True)

            out_path = os.path.join(tmp_dir, 'input_files',
                                    'PRAMS-MCH-Indicators-2016-2022-508.xlsx')
            self.assertTrue(os.path.exists(out_path))
            with open(out_path, 'rb') as f:
                self.assertEqual(f.read(), payload)

    def test_download_file_rejects_non_xlsx_soft_404(self):
        payload = b'<html><body>404 Not Found</body></html>' + (b' ' * 1200)
        url = ('https://www.cdc.gov/prams/media/files/2024/08/'
               'PRAMS-MCH-Indicators-2016-2022-508.xlsx')
        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(download, '_get_session') as mock_session:
                mock_resp = mock_session.return_value.get.return_value
                mock_resp.content = payload
                mock_resp.raise_for_status.return_value = None

                with self.assertRaises(RuntimeError):
                    download.download_file([url], tmp_dir, overwrite=True)

            out_path = os.path.join(tmp_dir, 'input_files',
                                    'PRAMS-MCH-Indicators-2016-2022-508.xlsx')
            self.assertFalse(os.path.exists(out_path))


if __name__ == '__main__':
    unittest.main()
