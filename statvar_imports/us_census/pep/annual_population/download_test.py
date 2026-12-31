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
"""Unit tests for US Census PEP annual population download script."""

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

from statvar_imports.us_census.pep.annual_population import download
from statvar_imports.us_census.pep.download_util import TransientDownloadError


class TestAnnualPopulationDownload(unittest.TestCase):
    """Tests for future URL probing, historic filtering, and error handling."""

    def test_build_download_list_stops_at_first_available_future_year(self):
        session = mock.MagicMock()
        head_calls = []

        def mock_head(url, *args, **kwargs):
            head_calls.append(url)
            resp = mock.MagicMock()
            if '2026' in url:
                resp.status_code = 200
                resp.headers = {'Content-Type': 'application/vnd.ms-excel'}
            else:
                resp.status_code = 404
                resp.headers = {'Content-Type': 'text/html'}
            return resp

        session.head = mock_head
        with tempfile.NamedTemporaryFile('w', suffix='.json',
                                         delete=False) as tmp:
            json.dump([{
                'download_path': 'https://example.com/static.csv'
            }], tmp)
            url_file = tmp.name

        try:
            with mock.patch('time.sleep'):
                entries = download.build_download_list(session,
                                                       url_file,
                                                       max_future_year=2027)
        finally:
            os.remove(url_file)

        urls = [e['download_path'] for e in entries]
        self.assertIn('https://example.com/static.csv', urls)
        self.assertTrue(any('2020-2026' in u for u in urls))
        self.assertFalse(any('2020-2025' in u for u in head_calls))

    def test_build_download_list_falls_back_to_baseline(self):
        session = mock.MagicMock()
        head_calls = []

        def mock_head(url, *args, **kwargs):
            head_calls.append(url)
            resp = mock.MagicMock()
            resp.status_code = 404
            resp.headers = {'Content-Type': 'text/html'}
            return resp

        session.head = mock_head
        with tempfile.NamedTemporaryFile('w', suffix='.json',
                                         delete=False) as tmp:
            json.dump([], tmp)
            url_file = tmp.name

        try:
            with mock.patch('time.sleep'):
                entries = download.build_download_list(session,
                                                       url_file,
                                                       max_future_year=2027)
        finally:
            os.remove(url_file)

        urls = [e['download_path'] for e in entries]
        self.assertFalse(any('NST-EST2024-POP.xlsx' in u for u in head_calls))
        self.assertTrue(any('NST-EST2025-POP.xlsx' in u for u in urls))
        self.assertTrue(
            any('NST-EST2023-POPCHG2020_2023.csv' in u for u in urls))

    @mock.patch(
        'statvar_imports.us_census.pep.annual_population.download.download_with_retry'
    )
    @mock.patch(
        'statvar_imports.us_census.pep.annual_population.download.build_download_list'
    )
    @mock.patch(
        'statvar_imports.us_census.pep.annual_population.download.create_retry_session'
    )
    def test_download_files_skips_historic_and_propagates_failure(
            self, mock_session_fn, mock_build, mock_dl):
        mock_session_fn.return_value = mock.MagicMock()
        mock_build.return_value = [
            {
                'download_path':
                    'https://www2.census.gov/programs-surveys/popest/tables/1990-2000/state/totals/st-99-03.txt'
            },
            {
                'download_path':
                    'https://www2.census.gov/programs-surveys/popest/datasets/2010-2020/state/totals/nst-est2020.csv'
            },
        ]
        with tempfile.TemporaryDirectory() as tmp_dir:
            paths = download.download_files(tmp_dir,
                                            'unused.json',
                                            historic_before=2010)
            self.assertEqual(len(paths), 1)
            self.assertTrue(paths[0].endswith('nst-est2020.csv'))
            self.assertEqual(mock_dl.call_count, 1)

            mock_dl.side_effect = TransientDownloadError('WAF block')
            with self.assertRaises(RuntimeError):
                download.download_files(tmp_dir,
                                        'unused.json',
                                        historic_before=2010)


if __name__ == '__main__':
    unittest.main()
