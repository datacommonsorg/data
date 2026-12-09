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

from statvar_imports.oecd.regional_demography.pop_density import download_data


class DownloadDataTest(unittest.TestCase):

    def test_download_pop_density_creates_dir_and_invokes_downloader(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            target_dir = os.path.join(tmp_dir, 'nested', 'input_files')
            with mock.patch.object(
                    download_data.download,
                    'download_data_to_file_and_df') as mock_download:
                result = download_data.download_pop_density(
                    target_dir, url='https://example.org/oecd.csv')

            self.assertTrue(os.path.isdir(target_dir))
            expected_path = os.path.join(target_dir,
                                         'REGION_DEMOGR_pop_density.csv')
            self.assertEqual(result, expected_path)
            mock_download.assert_called_once_with(
                'https://example.org/oecd.csv',
                filename=expected_path,
                is_download_required=True,
                csv_filepath=None,
            )


if __name__ == '__main__':
    unittest.main()
