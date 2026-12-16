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
"""Unit tests for Eurostat Health Determinants Stage 1 download CLI."""

import gzip
import os
import sys
import tempfile
import unittest
from unittest import mock

_COMMON_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_COMMON_DIR, '..', '..', '..', '..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

# pylint: disable=wrong-import-position
from statvar_imports.eurostat.health_determinants.common import download

# pylint: enable=wrong-import-position


class _FakeHttpResponse:
    """Minimal requests.Response stand-in for download_util retry tests."""

    def __init__(self,
                 content: bytes,
                 status_code: int = 200,
                 reason: str = ''):
        self.content = content
        self.status_code = status_code
        self.reason = reason
        self.ok = 200 <= status_code < 300


class DownloadTest(unittest.TestCase):

    def test_build_urls_for_all_six_imports(self):
        expected_counts = {
            'alcohol_consumption': 13,
            'bmi': 8,
            'fruits_vegetables': 20,
            'physical_activity': 18,
            'social_environment': 7,
            'tobacco_consumption': 17,
        }
        for key, count in expected_counts.items():
            urls = download.build_urls_for_import(key)
            self.assertEqual(len(urls), count)
            for url in urls:
                self.assertTrue(
                    url.endswith('?format=SDMX-CSV&compressed=true'))

    def test_build_urls_rejects_unknown_import(self):
        with self.assertRaises(ValueError):
            download.build_urls_for_import('unknown_import')

    def test_download_gz_file_writes_decompressed_csv_atomically(self):
        sample_csv = b'DATAFLOW,age,geo,TIME_PERIOD,OBS_VALUE\nESTAT,TOTAL,DE,2019,12.3\n'
        url = ('https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/'
               'data/hlth_ehis_al1e?format=SDMX-CSV&compressed=true')
        with tempfile.TemporaryDirectory() as tmpdir:
            target_dir = os.path.join(tmpdir, 'nested', 'input_files')
            with mock.patch.object(
                    download.download_util,
                    'request_url',
                    return_value=gzip.compress(sample_csv),
            ) as mock_req:
                out_path = download.download_gz_file(url, target_dir)

            mock_req.assert_called_once_with(
                url=url,
                method='GET',
                output='bytes',
                timeout=download._DEFAULT_TIMEOUT_SECS,
                retries=download._DEFAULT_RETRIES,
                retry_secs=download._DEFAULT_RETRY_SECS,
                use_cache=False,
            )
            self.assertEqual(out_path,
                             os.path.join(target_dir, 'hlth_ehis_al1e.csv'))
            self.assertEqual(os.listdir(target_dir), ['hlth_ehis_al1e.csv'])
            with open(out_path, 'rb') as f:
                self.assertEqual(f.read(), sample_csv)

    def test_download_gz_file_retries_transient_http_error(self):
        sample_csv = b'DATAFLOW,age,geo,TIME_PERIOD,OBS_VALUE\nESTAT,TOTAL,DE,2019,12.3\n'
        url = ('https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/'
               'data/hlth_ehis_al1e?format=SDMX-CSV&compressed=true')
        responses = [
            _FakeHttpResponse(b'Service Unavailable',
                              status_code=503,
                              reason='Service Unavailable'),
            _FakeHttpResponse(gzip.compress(sample_csv),
                              status_code=200,
                              reason='OK'),
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            with mock.patch.object(
                    download.download_util.requests,
                    'get',
                    side_effect=responses,
            ) as mock_get, mock.patch.object(download.download_util.time,
                                             'sleep') as mock_sleep:
                out_path = download.download_gz_file(url,
                                                     tmpdir,
                                                     retries=3,
                                                     retry_secs=1)

            self.assertEqual(mock_get.call_count, 2)
            mock_sleep.assert_called_once_with(1)
            with open(out_path, 'rb') as f:
                self.assertEqual(f.read(), sample_csv)

    def test_download_gz_file_does_not_retry_permanent_404(self):
        url = ('https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/'
               'data/hlth_ehis_missing?format=SDMX-CSV&compressed=true')
        with tempfile.TemporaryDirectory() as tmpdir:
            with mock.patch.object(
                    download.download_util.requests,
                    'get',
                    return_value=_FakeHttpResponse(b'Not Found',
                                                   status_code=404,
                                                   reason='Not Found'),
            ) as mock_get, mock.patch.object(download.download_util.time,
                                             'sleep') as mock_sleep:
                with self.assertRaises(RuntimeError) as ctx:
                    download.download_gz_file(url,
                                              tmpdir,
                                              retries=3,
                                              retry_secs=1)

            self.assertEqual(mock_get.call_count, 1)
            mock_sleep.assert_not_called()
            self.assertIn('hlth_ehis_missing', str(ctx.exception))
            self.assertEqual(os.listdir(tmpdir), [])

    def test_download_gz_file_rejects_soft_404_html_payload(self):
        url = ('https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/'
               'data/hlth_ehis_al1e?format=SDMX-CSV&compressed=true')
        html_error = b'<!DOCTYPE html><html><title>404 Not Found</title></html>'
        with tempfile.TemporaryDirectory() as tmpdir:
            with mock.patch.object(
                    download.download_util,
                    'request_url',
                    return_value=gzip.compress(html_error),
            ):
                with self.assertRaises(RuntimeError) as ctx:
                    download.download_gz_file(url, tmpdir)

            self.assertIn('non-SDMX-CSV', str(ctx.exception))
            self.assertEqual(os.listdir(tmpdir), [])

    def test_download_gz_file_rejects_invalid_gzip_payload(self):
        url = ('https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/'
               'data/hlth_ehis_al1e?format=SDMX-CSV&compressed=true')
        with tempfile.TemporaryDirectory() as tmpdir:
            with mock.patch.object(
                    download.download_util,
                    'request_url',
                    return_value=b'<html>502 Bad Gateway</html>',
            ):
                with self.assertRaises(RuntimeError) as ctx:
                    download.download_gz_file(url, tmpdir)

            self.assertIn('Invalid gzip payload', str(ctx.exception))
            self.assertEqual(os.listdir(tmpdir), [])

    def test_download_files_propagates_failure_with_url_context(self):
        url = ('https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/'
               'data/hlth_ehis_bm1e?format=SDMX-CSV&compressed=true')
        with tempfile.TemporaryDirectory() as tmpdir:
            with mock.patch.object(
                    download.download_util,
                    'request_url',
                    return_value=None,
            ):
                with self.assertRaises(RuntimeError) as ctx:
                    download.download_files([url], tmpdir)
            self.assertIn('hlth_ehis_bm1e', str(ctx.exception))

    def test_resolve_output_folder(self):
        rel = download.resolve_output_folder(
            'artifacts/EuroStatHealth_BodyMassIndex/input_files')
        self.assertTrue(
            rel.endswith('statvar_imports/eurostat/health_determinants/'
                         'artifacts/EuroStatHealth_BodyMassIndex/input_files'))
        self.assertEqual(download.resolve_output_folder('/tmp/out'), '/tmp/out')
        with self.assertRaises(ValueError):
            download.resolve_output_folder('')


if __name__ == '__main__':
    unittest.main()
