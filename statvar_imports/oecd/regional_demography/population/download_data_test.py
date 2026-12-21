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

_REPO_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), '..', '..', '..', '..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from statvar_imports.oecd.regional_demography.population import download_data


class DownloadDataTest(unittest.TestCase):

    def test_download_population_writes_csv_to_absolute_dir(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            output_dir = os.path.join(tmp_dir, 'input_files')
            expected_path = os.path.join(output_dir,
                                         'REGION_DEMOGR_population.csv')
            with mock.patch.object(download_data.download_util,
                                   'download_file_from_url',
                                   return_value=expected_path) as mock_download:
                result = download_data.download_population(
                    output_dir, url='https://example.org/oecd.csv')

            self.assertTrue(os.path.isdir(output_dir))
            self.assertEqual(result, expected_path)
            mock_download.assert_called_once_with(
                'https://example.org/oecd.csv',
                timeout=300,
                retries=5,
                retry_secs=10,
                output_file=expected_path,
                overwrite=True,
            )

    def test_download_population_resolves_relative_dir_from_module_dir(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            rel_dir = os.path.join('artifacts',
                                   'OECDRegionalDemography_Population',
                                   'input_files')
            expected_dir = os.path.join(tmp_dir, rel_dir)
            expected_path = os.path.join(expected_dir,
                                         'REGION_DEMOGR_population.csv')
            with mock.patch.object(download_data, '_MODULE_DIR', tmp_dir):
                with mock.patch.object(
                        download_data.download_util,
                        'download_file_from_url',
                        return_value=expected_path) as mock_download:
                    result = download_data.download_population(
                        rel_dir, url='https://example.org/oecd.csv')

            self.assertTrue(os.path.isdir(expected_dir))
            self.assertEqual(result, expected_path)
            mock_download.assert_called_once_with(
                'https://example.org/oecd.csv',
                timeout=300,
                retries=5,
                retry_secs=10,
                output_file=expected_path,
                overwrite=True,
            )

    def test_download_population_raises_on_download_failure(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(download_data.download_util,
                                   'download_file_from_url',
                                   return_value=None):
                with self.assertRaisesRegex(RuntimeError, 'Failed to download'):
                    download_data.download_population(
                        tmp_dir, url='https://example.org/oecd.csv')


if __name__ == '__main__':
    unittest.main()
