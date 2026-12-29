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
"""Unit tests for Singapore Census SingStat API downloader."""

import json
import os
import tempfile
import unittest
from unittest import mock

from absl import app
from absl import flags

from statvar_imports.singapore_census import download_script

_TEST_DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                              'test_data')


def _read_fixture(filename: str) -> str:
    with open(os.path.join(_TEST_DATA_DIR, filename), 'r',
              encoding='utf-8') as f:
        return f.read()


class DownloadScriptTest(unittest.TestCase):

    def test_download_table_paginates_until_total_cells(self):
        meta_text = _read_fixture('M810011_sample_metadata.json')
        page0_text = _read_fixture('M810011_sample_page_000.json')
        page1_text = _read_fixture('M810011_sample_page_001.json')

        calls = []

        def fake_request_url(url, params=None, **kwargs):
            del kwargs
            calls.append((url, params))
            if url.endswith('/metadata/M810011'):
                return meta_text
            if params == {
                    'limit': download_script.PAGE_SIZE_CELLS,
                    'offset': 0
            }:
                return page0_text
            if params == {
                    'limit': download_script.PAGE_SIZE_CELLS,
                    'offset': 10,
            }:
                return page1_text
            raise AssertionError(f'Unexpected request: {url} {params}')

        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(download_script.download_util,
                                   'request_url',
                                   side_effect=fake_request_url):
                summary = download_script.download_table('M810011', tmp_dir)

            self.assertEqual(summary['table_id'], 'M810011')
            self.assertEqual(summary['pages'], 2)
            self.assertEqual(summary['series_count'], 6)
            self.assertEqual(summary['expected_rows'], 6)
            self.assertEqual(summary['fetched_cells'], 18)
            self.assertEqual(summary['total_cells'], 18)

            self.assertEqual(
                calls,
                [
                    (f'{download_script.SINGSTAT_API_BASE}/metadata/M810011',
                     None),
                    (
                        f'{download_script.SINGSTAT_API_BASE}/tabledata/M810011',
                        {
                            'limit': download_script.PAGE_SIZE_CELLS,
                            'offset': 0,
                        },
                    ),
                    (
                        f'{download_script.SINGSTAT_API_BASE}/tabledata/M810011',
                        {
                            'limit': download_script.PAGE_SIZE_CELLS,
                            'offset': 10,
                        },
                    ),
                ],
            )
            self.assertEqual(
                sorted(os.listdir(tmp_dir)),
                [
                    'M810011_metadata.json',
                    'M810011_page_000.json',
                    'M810011_page_001.json',
                ],
            )
            with open(os.path.join(tmp_dir, 'M810011_page_001.json'),
                      'r',
                      encoding='utf-8') as f:
                self.assertEqual(f.read(), page1_text)

    def test_download_table_cleans_stale_pages(self):
        meta_payload = {
            'Data': {
                'records': {
                    'total':
                        2,
                    'row': [{
                        'seriesNo': '1',
                        'rowText': 'Total',
                        'uoM': 'Number',
                    }],
                }
            },
            'StatusCode': 200,
            'Message': '',
        }
        page0_payload = {
            'Data': {
                'row': [{
                    'seriesNo':
                        '1',
                    'rowText':
                        'Total',
                    'uoM':
                        'Number',
                    'columns': [
                        {
                            'key': '2025',
                            'value': '10'
                        },
                        {
                            'key': '2026',
                            'value': '12'
                        },
                    ],
                }]
            },
            'StatusCode': 200,
            'Message': '',
        }

        with tempfile.TemporaryDirectory() as tmp_dir:
            stale_file = os.path.join(tmp_dir, 'M810001_page_005.json')
            with open(stale_file, 'w', encoding='utf-8') as f:
                f.write('{}')

            with mock.patch.object(
                    download_script.download_util,
                    'request_url',
                    side_effect=[
                        json.dumps(meta_payload),
                        json.dumps(page0_payload)
                    ],
            ):
                summary = download_script.download_table('M810001', tmp_dir)

            self.assertEqual(summary['pages'], 1)
            self.assertFalse(os.path.exists(stale_file))
            self.assertEqual(
                sorted(os.listdir(tmp_dir)),
                ['M810001_metadata.json', 'M810001_page_000.json'],
            )

    def test_fetch_raises_on_failed_request(self):
        with mock.patch.object(download_script.download_util,
                               'request_url',
                               return_value=None):
            with self.assertRaisesRegex(RuntimeError, 'Failed to download'):
                download_script._fetch_json_text(
                    'https://tablebuilder.singstat.gov.sg/api/table/metadata/X')

    def test_fetch_raises_on_soft_404_html(self):
        with mock.patch.object(
                download_script.download_util,
                'request_url',
                return_value='<html><body>404 Not Found</body></html>'):
            with self.assertRaisesRegex(RuntimeError, 'invalid JSON'):
                download_script._fetch_json_text(
                    'https://tablebuilder.singstat.gov.sg/api/table/metadata/X')

    def test_fetch_raises_on_api_error_status_code(self):
        error_body = json.dumps({
            'StatusCode': 404,
            'Message': 'Resource not found',
        })
        with mock.patch.object(download_script.download_util,
                               'request_url',
                               return_value=error_body):
            with self.assertRaisesRegex(RuntimeError, 'StatusCode=404'):
                download_script._fetch_json_text(
                    'https://tablebuilder.singstat.gov.sg/api/table/metadata/X')

    def test_fetch_raises_on_non_numeric_api_status_code(self):
        error_body = json.dumps({
            'StatusCode': 'ERROR',
            'Message': 'Unexpected failure',
        })
        with mock.patch.object(download_script.download_util,
                               'request_url',
                               return_value=error_body):
            with self.assertRaisesRegex(RuntimeError, 'StatusCode=ERROR'):
                download_script._fetch_json_text(
                    'https://tablebuilder.singstat.gov.sg/api/table/metadata/X')

    def test_download_table_raises_on_null_metadata_data(self):
        null_meta = json.dumps({'Data': None, 'StatusCode': 200})
        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(download_script.download_util,
                                   'request_url',
                                   return_value=null_meta):
                with self.assertRaisesRegex(RuntimeError,
                                            'missing Data.records.total'):
                    download_script.download_table('M810011', tmp_dir)

    def test_download_table_raises_on_null_page_data(self):
        meta_payload = {
            'Data': {
                'records': {
                    'total':
                        2,
                    'row': [{
                        'seriesNo': '1',
                        'rowText': 'A',
                        'uoM': 'Number',
                    }],
                }
            },
            'StatusCode': 200,
        }
        null_page = {'Data': None, 'StatusCode': 200}
        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(
                    download_script.download_util,
                    'request_url',
                    side_effect=[
                        json.dumps(meta_payload),
                        json.dumps(null_page),
                    ],
            ):
                with self.assertRaisesRegex(RuntimeError,
                                            'missing Data.row list'):
                    download_script.download_table('M810011', tmp_dir)

    def test_download_table_raises_on_early_eof(self):
        meta_payload = {
            'Data': {
                'records': {
                    'total':
                        10,
                    'row': [
                        {
                            'seriesNo': '1',
                            'rowText': 'A',
                            'uoM': 'Number'
                        },
                        {
                            'seriesNo': '2',
                            'rowText': 'B',
                            'uoM': 'Number'
                        },
                    ],
                }
            },
            'StatusCode': 200,
        }
        empty_page = {'Data': {'row': []}, 'StatusCode': 200}

        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(
                    download_script.download_util,
                    'request_url',
                    side_effect=[
                        json.dumps(meta_payload),
                        json.dumps(empty_page)
                    ],
            ):
                with self.assertRaisesRegex(RuntimeError, 'ended early'):
                    download_script.download_table('M810011', tmp_dir)

    def test_download_table_preserves_existing_files_on_mid_table_failure(self):
        meta_text = _read_fixture('M810011_sample_metadata.json')
        page0_text = _read_fixture('M810011_sample_page_000.json')

        with tempfile.TemporaryDirectory() as tmp_dir:
            existing_meta = os.path.join(tmp_dir, 'M810011_metadata.json')
            existing_page = os.path.join(tmp_dir, 'M810011_page_000.json')
            with open(existing_meta, 'w', encoding='utf-8') as f:
                f.write('{"old": "meta"}')
            with open(existing_page, 'w', encoding='utf-8') as f:
                f.write('{"old": "page0"}')

            # Metadata and page 0 succeed, then page 1 fails mid-table.
            with mock.patch.object(
                    download_script.download_util,
                    'request_url',
                    side_effect=[meta_text, page0_text, None],
            ):
                with self.assertRaisesRegex(RuntimeError, 'Failed to download'):
                    download_script.download_table('M810011', tmp_dir)

            # Pre-existing files must remain intact and staging dir cleaned up.
            self.assertEqual(
                sorted(os.listdir(tmp_dir)),
                ['M810011_metadata.json', 'M810011_page_000.json'],
            )
            with open(existing_meta, 'r', encoding='utf-8') as f:
                self.assertEqual(f.read(), '{"old": "meta"}')
            with open(existing_page, 'r', encoding='utf-8') as f:
                self.assertEqual(f.read(), '{"old": "page0"}')

    def test_download_table_raises_on_malformed_columns(self):
        meta_payload = {
            'Data': {
                'records': {
                    'total':
                        1,
                    'row': [{
                        'seriesNo': '1',
                        'rowText': 'A',
                        'uoM': 'Number',
                    }],
                }
            },
            'StatusCode': 200,
        }
        bad_pages = [
            {
                'Data': {
                    'row': [{
                        'seriesNo': '1',
                        'columns': None,
                    }]
                },
                'StatusCode': 200,
            },
            {
                'Data': {
                    'row': [{
                        'seriesNo': '1',
                        'columns': ['not-a-dict'],
                    }]
                },
                'StatusCode': 200,
            },
            {
                'Data': {
                    'row': [{
                        'seriesNo': '1',
                        'columns': [{
                            'value': '10'
                        }],
                    }]
                },
                'StatusCode': 200,
            },
        ]
        for bad_page in bad_pages:
            with tempfile.TemporaryDirectory() as tmp_dir:
                with mock.patch.object(
                        download_script.download_util,
                        'request_url',
                        side_effect=[
                            json.dumps(meta_payload),
                            json.dumps(bad_page),
                        ],
                ):
                    with self.assertRaisesRegex(
                            RuntimeError,
                            'Unexpected SingStat tabledata column'):
                        download_script.download_table('M810001', tmp_dir)
                self.assertEqual(os.listdir(tmp_dir), [])

    def test_main_uses_absl_flags(self):
        flag_values = flags.FlagValues()
        download_script._define_flags(flag_values)
        flag_values([
            'download_script.py',
            '--raw_dir=/tmp/custom_raw',
            '--tables=M810001,M810011',
        ])
        with mock.patch.object(download_script, 'FLAGS', flag_values), \
             mock.patch.object(download_script.log_util, 'configure_logging'), \
             mock.patch.object(download_script,
                               'download_all_tables') as mock_download:
            download_script.main(['download_script.py'])

        mock_download.assert_called_once_with(
            raw_dir='/tmp/custom_raw',
            table_ids=['M810001', 'M810011'],
        )

    def test_main_rejects_extra_positional_args(self):
        with self.assertRaises(app.UsageError):
            download_script.main(['download_script.py', 'unexpected'])


if __name__ == '__main__':
    unittest.main()
