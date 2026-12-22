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
"""Unit tests for Eurostat regional population density download script."""

import gzip
import os
import stat
import sys
import tempfile
import unittest
from unittest import mock

_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_MODULE_DIR, '../../../..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from statvar_imports.eurostat.regional_statistics_by_nuts.population_density import download
from util import download_util

_SAMPLE_TSV = ('freq,unit,geo\\TIME_PERIOD\t1990 \t2024 \n'
               'A,PER_KM2,AT\t93.6\t110.9\n'
               'A,PER_KM2,EFTA\t22.6\t25.4 e\n')


class DownloadPopulationDensityTest(unittest.TestCase):

    def test_download_success_writes_gz_and_tsv_atomically(self):
        tsv_bytes = _SAMPLE_TSV.encode('utf-8')
        gz_bytes = gzip.compress(tsv_bytes)

        with tempfile.TemporaryDirectory() as tmp_dir:
            out_dir = os.path.join(tmp_dir, 'nested', 'input_files')
            with mock.patch.object(download_util,
                                   'request_url',
                                   return_value=gz_bytes) as mock_req:
                gz_path, tsv_path = download.download_population_density(
                    output_dir=out_dir,
                    url='https://example.org/demo_r_d3dens',
                    timeout=45,
                    retries=2,
                    retry_secs=3,
                )

            mock_req.assert_called_once_with(
                url='https://example.org/demo_r_d3dens',
                method='GET',
                output='bytes',
                timeout=45,
                retries=2,
                retry_secs=3,
                use_cache=False,
            )
            self.assertEqual(
                gz_path, os.path.join(out_dir, download.RAW_ARCHIVE_FILENAME))
            self.assertEqual(
                tsv_path, os.path.join(out_dir,
                                       download.EXTRACTED_TSV_FILENAME))
            with open(gz_path, 'rb') as fp:
                self.assertEqual(fp.read(), gz_bytes)
            with open(tsv_path, 'rb') as fp:
                self.assertEqual(fp.read(), tsv_bytes)
            self.assertEqual(stat.S_IMODE(os.stat(gz_path).st_mode), 0o644)
            self.assertEqual(stat.S_IMODE(os.stat(tsv_path).st_mode), 0o644)
            self.assertEqual(
                sorted(os.listdir(out_dir)),
                sorted([
                    download.RAW_ARCHIVE_FILENAME,
                    download.EXTRACTED_TSV_FILENAME,
                ]),
            )

    def test_download_idempotent_overwrite(self):
        tsv_v1 = _SAMPLE_TSV.encode('utf-8')
        tsv_v2 = (_SAMPLE_TSV + 'A,PER_KM2,EL\t77.4\t79.8\n').encode('utf-8')

        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(download_util,
                                   'request_url',
                                   return_value=gzip.compress(tsv_v1)):
                download.download_population_density(output_dir=tmp_dir)
            with mock.patch.object(download_util,
                                   'request_url',
                                   return_value=gzip.compress(tsv_v2)):
                _, tsv_path = download.download_population_density(
                    output_dir=tmp_dir)

            with open(tsv_path, 'rb') as fp:
                self.assertEqual(fp.read(), tsv_v2)

    def test_download_none_response_raises_and_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(download_util,
                                   'request_url',
                                   return_value=None):
                with self.assertRaisesRegex(RuntimeError, 'request failed'):
                    download.download_population_density(output_dir=tmp_dir)
            self.assertEqual(os.listdir(tmp_dir), [])

    def test_download_non_bytes_response_raises_type_error_message(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(download_util,
                                   'request_url',
                                   return_value='not-bytes'):
                with self.assertRaisesRegex(RuntimeError,
                                            'Expected bytes response.*str'):
                    download.download_population_density(output_dir=tmp_dir)
            self.assertEqual(os.listdir(tmp_dir), [])

    def test_download_empty_response_raises_and_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(download_util,
                                   'request_url',
                                   return_value=b''):
                with self.assertRaisesRegex(RuntimeError, 'Empty response'):
                    download.download_population_density(output_dir=tmp_dir)
            self.assertEqual(os.listdir(tmp_dir), [])

    def test_download_rejects_raw_html_soft_404(self):
        html_bytes = b'<!DOCTYPE html><html><body>404 Not Found</body></html>'
        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(download_util,
                                   'request_url',
                                   return_value=html_bytes):
                with self.assertRaisesRegex(RuntimeError, 'non-gzip'):
                    download.download_population_density(output_dir=tmp_dir)
            self.assertEqual(os.listdir(tmp_dir), [])

    def test_download_rejects_gzipped_html_soft_404(self):
        gz_html = gzip.compress(
            b'<html>\n<body><h1>404 Not Found</h1></body>\n</html>\n')
        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(download_util,
                                   'request_url',
                                   return_value=gz_html):
                with self.assertRaisesRegex(RuntimeError, 'HTML error page'):
                    download.download_population_density(output_dir=tmp_dir)
            self.assertEqual(os.listdir(tmp_dir), [])

    def test_download_rejects_corrupt_gzip(self):
        corrupt_bytes = b'\x1f\x8b\x08\x00corrupt-truncated-stream'
        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(download_util,
                                   'request_url',
                                   return_value=corrupt_bytes):
                with self.assertRaisesRegex(RuntimeError,
                                            'Failed to decompress'):
                    download.download_population_density(output_dir=tmp_dir)
            self.assertEqual(os.listdir(tmp_dir), [])

    def test_download_rejects_empty_decompressed_gzip(self):
        empty_gz = gzip.compress(b'')
        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(download_util,
                                   'request_url',
                                   return_value=empty_gz):
                with self.assertRaisesRegex(RuntimeError,
                                            'Decompressed TSV payload.*empty'):
                    download.download_population_density(output_dir=tmp_dir)
            self.assertEqual(os.listdir(tmp_dir), [])

    def test_download_rejects_invalid_utf8_decompressed_bytes(self):
        bad_utf8_gz = gzip.compress(b'\xff\xfe\x00\x80')
        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(download_util,
                                   'request_url',
                                   return_value=bad_utf8_gz):
                with self.assertRaisesRegex(RuntimeError, 'decode.*UTF-8'):
                    download.download_population_density(output_dir=tmp_dir)
            self.assertEqual(os.listdir(tmp_dir), [])

    def test_download_rejects_header_only_tsv(self):
        header_only = gzip.compress(b'freq,unit,geo\\TIME_PERIOD\t1990 \n')
        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(download_util,
                                   'request_url',
                                   return_value=header_only):
                with self.assertRaisesRegex(RuntimeError,
                                            'fewer than 2 non-empty lines'):
                    download.download_population_density(output_dir=tmp_dir)
            self.assertEqual(os.listdir(tmp_dir), [])

    def test_download_rejects_unexpected_tsv_header(self):
        bad_tsv = gzip.compress(b'col1\tcol2\nval1\tval2\n')
        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(download_util,
                                   'request_url',
                                   return_value=bad_tsv):
                with self.assertRaisesRegex(RuntimeError,
                                            'Unexpected TSV header'):
                    download.download_population_density(output_dir=tmp_dir)
            self.assertEqual(os.listdir(tmp_dir), [])

    def test_download_rejects_leading_blank_line_before_tsv_header(self):
        leading_blank_tsv = gzip.compress(('\n' + _SAMPLE_TSV).encode('utf-8'))
        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(download_util,
                                   'request_url',
                                   return_value=leading_blank_tsv):
                with self.assertRaisesRegex(RuntimeError,
                                            'Unexpected TSV header'):
                    download.download_population_density(output_dir=tmp_dir)
            self.assertEqual(os.listdir(tmp_dir), [])

    def test_download_rejects_gzipped_html_with_leading_blank_line(self):
        gz_html = gzip.compress(b'\n<html><body>404 Not Found</body></html>\n')
        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(download_util,
                                   'request_url',
                                   return_value=gz_html):
                with self.assertRaisesRegex(RuntimeError, 'HTML error page'):
                    download.download_population_density(output_dir=tmp_dir)
            self.assertEqual(os.listdir(tmp_dir), [])

    def test_atomic_write_cleans_up_temp_files_on_replace_failure(self):
        gz_bytes = gzip.compress(_SAMPLE_TSV.encode('utf-8'))
        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(download_util,
                                   'request_url',
                                   return_value=gz_bytes):
                with mock.patch.object(os,
                                       'replace',
                                       side_effect=OSError('simulated error')):
                    with self.assertRaises(OSError):
                        download.download_population_density(output_dir=tmp_dir)
            self.assertEqual(os.listdir(tmp_dir), [])

    def test_error_messages_redact_sensitive_url_params(self):
        secret_val = 'super' + 'secret123'
        secret_url = f'https://example.org/demo?api_key={secret_val}'
        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(download_util,
                                   'request_url',
                                   return_value=None):
                with self.assertRaises(RuntimeError) as ctx:
                    download.download_population_density(output_dir=tmp_dir,
                                                         url=secret_url)
            self.assertNotIn(secret_val, str(ctx.exception))

    def test_error_messages_redact_secrets_in_response_previews(self):
        bearer_val = 'tok_' + 'x' * 20
        query_val = 'secret_' + 'y' * 12

        raw_html = (
            f'<html>Error fetching '
            f'https://example.org/?api_key={query_val}</html>').encode('utf-8')
        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(download_util,
                                   'request_url',
                                   return_value=raw_html):
                with self.assertRaises(RuntimeError) as ctx:
                    download.download_population_density(output_dir=tmp_dir)
            self.assertNotIn(query_val, str(ctx.exception))

        gz_html = gzip.compress(
            f'<html><body>Authorization: Bearer {bearer_val}</body></html>'.
            encode('utf-8'))
        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(download_util,
                                   'request_url',
                                   return_value=gz_html):
                with self.assertRaises(RuntimeError) as ctx:
                    download.download_population_density(output_dir=tmp_dir)
            self.assertNotIn(bearer_val, str(ctx.exception))

        bad_header = gzip.compress(
            f'bad_col\tBearer {bearer_val}\n1\t2\n'.encode('utf-8'))
        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(download_util,
                                   'request_url',
                                   return_value=bad_header):
                with self.assertRaises(RuntimeError) as ctx:
                    download.download_population_density(output_dir=tmp_dir)
            self.assertNotIn(bearer_val, str(ctx.exception))

    def test_resolve_output_dir_relative_and_absolute(self):
        rel = download.resolve_output_dir('artifacts/test_dir')
        self.assertEqual(rel, os.path.join(_MODULE_DIR, 'artifacts/test_dir'))
        self.assertEqual(download.resolve_output_dir('/tmp/abs_dir'),
                         '/tmp/abs_dir')


if __name__ == '__main__':
    unittest.main()
