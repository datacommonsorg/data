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
"""Unit tests for download.py."""

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_MODULE_DIR, '../../../..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from statvar_imports.us_census.pep.monthly_population_estimate import download


class TestDownload(unittest.TestCase):
    """Tests for US Census PEP monthly population downloader."""

    def test_build_download_list_picks_newest_available_year(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            url_file = os.path.join(tmp_dir, 'input_url.json')
            with open(url_file, 'w', encoding='utf-8') as f:
                json.dump([{
                    'download_path': 'https://example.com/na-est2019-01.xlsx'
                }], f)

            def fake_head(_session, url, timeout=10):
                del timeout
                resp = mock.MagicMock()
                resp.status_code = 200 if 'NA-EST2026-POP.xlsx' in url else 404
                return resp

            with mock.patch.object(download,
                                   'head_with_html_retry',
                                   side_effect=fake_head):
                result = download.build_download_list(mock.MagicMock(),
                                                      url_file,
                                                      max_future_year=2027)

            self.assertEqual(len(result), 2)
            self.assertIn('NA-EST2026-POP.xlsx', result[1]['download_path'])

    def test_build_download_list_falls_back_to_baseline(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            url_file = os.path.join(tmp_dir, 'input_url.json')
            with open(url_file, 'w', encoding='utf-8') as f:
                json.dump([], f)

            resp = mock.MagicMock()
            resp.status_code = 404
            with mock.patch.object(download,
                                   'head_with_html_retry',
                                   return_value=resp):
                result = download.build_download_list(mock.MagicMock(),
                                                      url_file,
                                                      max_future_year=2026)

            self.assertEqual(len(result), 1)
            self.assertIn('NA-EST2025-POP.xlsx', result[0]['download_path'])

    def test_download_files_skips_historic_and_saves_raw_files(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            url_file = os.path.join(tmp_dir, 'input_url.json')
            out_dir = os.path.join(tmp_dir, 'input_files')
            with open(url_file, 'w', encoding='utf-8') as f:
                json.dump([
                    {
                        'download_path':
                            'https://www2.census.gov/programs-surveys/popest/tables/2000-2009/state/totals/na-est2009-01.csv'
                    },
                    {
                        'download_path':
                            'https://www2.census.gov/programs-surveys/popest/tables/2010-2019/national/totals/na-est2019-01.xlsx'
                    },
                ], f)

            resp = mock.MagicMock()
            resp.status_code = 200
            fake_session = mock.MagicMock()
            with mock.patch.object(download,
                                   'create_retry_session',
                                   return_value=fake_session), \
                 mock.patch.object(download,
                                   'head_with_html_retry',
                                   return_value=resp), \
                 mock.patch.object(download,
                                   'download_with_retry') as mock_dl:
                paths = download.download_files(out_dir,
                                                url_file,
                                                historic_before=2010)

            self.assertEqual(len(paths), 2)
            self.assertEqual(mock_dl.call_count, 2)
            self.assertTrue(paths[0].endswith('na-est2019-01.xlsx'))
            self.assertTrue(os.path.basename(paths[1]).startswith('NA-EST'))
            fake_session.close.assert_called_once()


if __name__ == '__main__':
    unittest.main()
