# Copyright 2020 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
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

MODULE_DIR = os.path.dirname(os.path.abspath(__file__))

if __package__:
    from . import import_data
else:
    sys.path.insert(0, MODULE_DIR)
    import import_data

TEST_DATASET_DIR = os.path.join(MODULE_DIR, "test_data", "sample_input")
EXPECTED_FILES_DIR = os.path.join(MODULE_DIR, "test_data", "sample_output")


class TestProcess(unittest.TestCase):
    """Unit tests for Eurostat GDP NUTS3 import script."""

    def test_create_csv(self):
        input_path = os.path.join(TEST_DATASET_DIR, 'sample_data.tsv')
        with tempfile.TemporaryDirectory() as tmp_dir:
            cleaned_csv_file_path = os.path.join(tmp_dir, "test_output.csv")
            ignore_geos_path = os.path.join(tmp_dir, "ignore_geos.csv")
            base = import_data.EurostatGDPImporter()
            base.preprocess_data(input_path)
            base.clean_data(ignore_geos_path=ignore_geos_path)
            base.save_csv(filename=cleaned_csv_file_path)
            with open(cleaned_csv_file_path, encoding="utf-8-sig") as csv_file:
                actual_csv_data = csv_file.read()

        expected_csv_file_path = os.path.join(EXPECTED_FILES_DIR,
                                              "eurostat_gdp.csv")
        with open(expected_csv_file_path,
                  encoding="utf-8") as expected_csv_file:
            expected_csv_data = expected_csv_file.read()

        self.assertEqual(expected_csv_data.strip(), actual_csv_data.strip())

    @mock.patch.object(import_data.pd, 'read_table')
    @mock.patch.object(import_data.urllib.request, 'urlretrieve')
    def test_download_data_success(self, mock_urlretrieve, mock_read_table):
        mock_read_table.return_value = pd.DataFrame({
            'col1': ['a', 'b'],
            'col2': [1, 2],
        })
        url = 'https://example.com/nama_10r_3gdp.tsv.gz'
        importer = import_data.EurostatGDPImporter()
        with tempfile.TemporaryDirectory() as tmp_dir:
            output_path = os.path.join(tmp_dir, 'downloaded.tsv')
            importer.download_data(url, output_path)
            with open(output_path, encoding='utf-8') as f:
                content = f.read()

        mock_urlretrieve.assert_called_once_with(url, 'nama_10r_3gdp.tsv.gz')
        mock_read_table.assert_called_once_with('nama_10r_3gdp.tsv.gz')
        self.assertEqual(content, 'col1\tcol2\na\t1\nb\t2\n')

    @mock.patch.object(import_data.logging, 'fatal')
    @mock.patch.object(import_data.urllib.request,
                       'urlretrieve',
                       side_effect=RuntimeError('network error'))
    def test_download_data_failure(self, mock_urlretrieve, mock_fatal):
        url = 'https://example.com/nama_10r_3gdp.tsv.gz'
        importer = import_data.EurostatGDPImporter()
        with tempfile.TemporaryDirectory() as tmp_dir:
            output_path = os.path.join(tmp_dir, 'downloaded.tsv')
            importer.download_data(url, output_path)

        mock_urlretrieve.assert_called_once_with(url, 'nama_10r_3gdp.tsv.gz')
        mock_fatal.assert_called_once()
        self.assertIn(url, mock_fatal.call_args[0][0])
        self.assertIn('network error', mock_fatal.call_args[0][0])


if __name__ == "__main__":
    unittest.main()
