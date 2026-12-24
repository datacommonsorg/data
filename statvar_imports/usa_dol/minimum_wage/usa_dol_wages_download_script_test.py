# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#    https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Unit tests for usa_dol_wages_download_script."""

from pathlib import Path
import tempfile
import unittest
from unittest import mock

from statvar_imports.usa_dol.minimum_wage import usa_dol_wages_download_script as dl

_TEST_DATA_DIR = Path(__file__).resolve().parent / 'test_data'


class UsaDolWagesDownloadScriptTest(unittest.TestCase):

    def test_download_all_writes_both_raw_html_files(self):
        history_bytes = (_TEST_DATA_DIR / 'history_fixture.html').read_bytes()
        state_bytes = (_TEST_DATA_DIR /
                       'state_minimum_wage_fixture.html').read_bytes()

        def fake_request(url, **kwargs):
            self.assertEqual(kwargs.get('method'), 'GET')
            self.assertIn('Accept', kwargs.get('headers', {}))
            if url == dl.HISTORY_URL:
                return history_bytes
            if url == dl.STATE_CURRENT_URL:
                return state_bytes
            raise AssertionError(f'Unexpected URL: {url}')

        with tempfile.TemporaryDirectory() as tmpdir:
            source_dir = Path(tmpdir) / 'source_files'
            with mock.patch.object(dl.download_util,
                                   'request_url',
                                   side_effect=fake_request):
                hist_path, state_path = dl.download_all(source_dir=source_dir)

            self.assertEqual(hist_path, source_dir / dl.HISTORY_FILENAME)
            self.assertEqual(state_path, source_dir / dl.STATE_CURRENT_FILENAME)
            self.assertEqual(hist_path.read_bytes(), history_bytes)
            self.assertEqual(state_path.read_bytes(), state_bytes)
            self.assertFalse(
                (source_dir / f'{dl.HISTORY_FILENAME}.tmp').exists())

    def test_download_page_raises_on_failed_http_request(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            dest = Path(tmpdir) / 'history.html'
            with mock.patch.object(dl.download_util,
                                   'request_url',
                                   return_value=None):
                with self.assertRaisesRegex(RuntimeError, 'Failed to download'):
                    dl.download_page(dl.HISTORY_URL,
                                     dest,
                                     required_marker='<table')
            self.assertFalse(dest.exists())

    def test_download_page_rejects_soft_404(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            dest = Path(tmpdir) / 'history.html'
            soft_404 = b'<html><body><h1>404 Not Found</h1></body></html>'
            with mock.patch.object(dl.download_util,
                                   'request_url',
                                   return_value=soft_404):
                with self.assertRaisesRegex(RuntimeError, 'Soft-404'):
                    dl.download_page(dl.HISTORY_URL,
                                     dest,
                                     required_marker='<table')
            self.assertFalse(dest.exists())

    def test_download_page_rejects_missing_marker(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            dest = Path(tmpdir) / 'state.html'
            unexpected = b'<html><body><p>Maintenance page</p></body></html>'
            with mock.patch.object(dl.download_util,
                                   'request_url',
                                   return_value=unexpected):
                with self.assertRaisesRegex(RuntimeError,
                                            'Expected content marker'):
                    dl.download_page(dl.STATE_CURRENT_URL,
                                     dest,
                                     required_marker='Basic Minimum Rate')
            self.assertFalse(dest.exists())

    def test_download_page_rejects_empty_payload(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            dest = Path(tmpdir) / 'history.html'
            with mock.patch.object(dl.download_util,
                                   'request_url',
                                   return_value=b'   '):
                with self.assertRaisesRegex(RuntimeError,
                                            'Empty response body'):
                    dl.download_page(dl.HISTORY_URL,
                                     dest,
                                     required_marker='<table')


if __name__ == '__main__':
    unittest.main()
