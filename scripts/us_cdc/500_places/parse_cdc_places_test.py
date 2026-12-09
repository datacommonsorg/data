# Copyright 2021 Google LLC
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
'''
Author: Padma Gundapaneni @padma-g
Date: 8/30/2021
Description: This script contains unit tests for the parse_cdc_places.py script.
@input_file   filepath to the original csv that needs to be cleaned
@output_file  filepath to the csv to which the cleaned data is written
python3 parse_cdc_places_test.py input_file output_file
'''

import json
import os
import re
import sys
import tempfile
import unittest

_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
if _MODULE_DIR not in sys.path:
    sys.path.insert(0, _MODULE_DIR)

from parse_cdc_places import clean_cdc_places_data

_EXPECTED_FILE_TYPES = {'County', 'City', 'ZipCode', 'CensusTract'}
_V3_EXPORT_URL_RE = re.compile(
    r'^https://data\.cdc\.gov/api/v3/views/[a-z0-9]{4}-[a-z0-9]{4}/export\.csv$'
)

TEST_CASE_FILES = [
    # Pairs of input CSV and expected CSV files.
    ('sample_county.csv', 'sample_county_expected.csv', ',', 'County', 000),
    ('sample_city.csv', 'sample_city_expected.csv', ',', 'City', 000),
    ('sample_census_tract.csv', 'sample_census_tract_expected.csv', ',',
     'CensusTract', 000),
    ('sample_zip_code.csv', 'sample_zip_code_expected.csv', ',', 'ZipCode',
     000),
]


class TestParseCDCPlaces(unittest.TestCase):
    """
    Tests the functions in parse_cdc_places.py.
    """

    def test_clean_cdc_places_data(self):
        """
        Tests the clean_cdc_places_data function.
        """
        test_dir = os.path.join(_MODULE_DIR, 'test_data')
        with tempfile.TemporaryDirectory() as tmp_dir:
            for (input_file, expected_output, sep, file_type,
                 release_year) in TEST_CASE_FILES:
                with self.subTest(file_type=file_type, input_file=input_file):
                    test_csv = os.path.join(test_dir, input_file)
                    output_csv = os.path.join(tmp_dir,
                                              input_file[:-4] + '_output.csv')
                    df = clean_cdc_places_data(test_csv, file_type, sep,
                                               release_year)
                    df.to_csv(output_csv)
                    expected_csv = os.path.join(test_dir, expected_output)
                    with open(output_csv, 'r', encoding='utf-8') as test:
                        test_str: str = test.read()
                    with open(expected_csv, 'r', encoding='utf-8') as expected:
                        expected_str: str = expected.read()
                    self.assertEqual(test_str, expected_str)

    def test_download_config(self):
        """
        Tests that download_config.json has valid schema, geo coverage, and v3 URLs.
        """
        config_path = os.path.join(_MODULE_DIR, 'download_config.json')
        with open(config_path, 'r', encoding='utf-8') as f:
            config = json.load(f)

        self.assertIsInstance(config, list)
        self.assertGreater(len(config), 0)

        seen_years = set()
        seen_urls = set()
        seen_filenames = set()

        for entry in config:
            self.assertIn('release_year', entry)
            self.assertIn('parameter', entry)
            year = entry['release_year']
            self.assertIsInstance(year, int)
            self.assertNotIn(year, seen_years,
                             f'Duplicate release_year: {year}')
            seen_years.add(year)

            params = entry['parameter']
            self.assertIsInstance(params, list)
            year_file_types = set()
            for param in params:
                self.assertEqual(set(param.keys()),
                                 {'URL', 'FILE_TYPE', 'FILE_NAME'})
                file_type = param['FILE_TYPE']
                url = param['URL']
                file_name = param['FILE_NAME']

                self.assertIn(file_type, _EXPECTED_FILE_TYPES)
                self.assertNotIn(file_type, year_file_types,
                                 f'Duplicate {file_type} entry for {year}')
                year_file_types.add(file_type)

                self.assertRegex(url, _V3_EXPORT_URL_RE)
                self.assertNotIn(url, seen_urls, f'Duplicate URL: {url}')
                seen_urls.add(url)

                expected_name = f'{file_type.lower()}_raw_data_{year}.csv'
                self.assertEqual(file_name, expected_name)
                self.assertNotIn(file_name, seen_filenames,
                                 f'Duplicate FILE_NAME: {file_name}')
                seen_filenames.add(file_name)

            self.assertEqual(year_file_types, _EXPECTED_FILE_TYPES,
                             f'Missing geo levels for release_year {year}')


if __name__ == '__main__':
    unittest.main()
