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

_VALID_CSV_CONTENT = (
    'STRUCTURE,STRUCTURE_ID,STRUCTURE_NAME,ACTION,FREQ,'
    'Frequency of observation,TERRITORIAL_LEVEL,Territorial level,REF_AREA,'
    'Reference area,TERRITORIAL_TYPE,Territorial typology,MEASURE,Measure,'
    'AGE,Age,SEX,Sex,UNIT_MEASURE,Unit of measure,TIME_PERIOD,Time period,'
    'OBS_VALUE,Observation value,COUNTRY,Country,OBS_STATUS,'
    'Observation status,UNIT_MULT,Unit multiplier,DECIMALS,Decimals\n'
    'DATAFLOW,OECD.CFE.EDS:DSD_REG_DEMO@DF_POP_5Y(2.4),Pop,I,A,Annual,TL3,'
    'TL3,DE944,Osnabrueck,_Z,N/A,POP,Population,_T,Total,_T,Total,PS,'
    'Persons,2020,,165251,,DEU,Germany,A,Normal value,0,Units,0,Zero\n')


def _fake_download_writer(content: str):
    """Returns a side_effect for download_file_from_url that writes content."""

    def _writer(_url, **kwargs):
        output_file = kwargs['output_file']
        with open(output_file, 'w', encoding='utf-8') as fp:
            fp.write(content)
        return output_file

    return _writer


class DownloadDataTest(unittest.TestCase):

    def test_download_population_writes_csv_to_absolute_dir(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            output_dir = os.path.join(tmp_dir, 'input_files')
            expected_path = os.path.join(output_dir,
                                         'REGION_DEMOGR_population.csv')
            with mock.patch.object(
                    download_data.download_util,
                    'download_file_from_url',
                    side_effect=_fake_download_writer(_VALID_CSV_CONTENT)
            ) as mock_download, mock.patch.object(
                    download_data.log_util, 'log_struct') as mock_log_struct:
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
            statuses = [
                call.args[2]['status']
                for call in mock_log_struct.call_args_list
            ]
            self.assertEqual(statuses, ['started', 'success'])

    def test_download_population_resolves_relative_dir_from_module_dir(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            rel_dir = os.path.join('artifacts',
                                   'OECDRegionalDemography_Population',
                                   'input_files')
            expected_dir = os.path.join(tmp_dir, rel_dir)
            expected_path = os.path.join(expected_dir,
                                         'REGION_DEMOGR_population.csv')
            with mock.patch.object(
                    download_data, '_MODULE_DIR', tmp_dir), mock.patch.object(
                        download_data.download_util,
                        'download_file_from_url',
                        side_effect=_fake_download_writer(_VALID_CSV_CONTENT)
                    ) as mock_download, mock.patch.object(
                        download_data.log_util, 'log_struct'):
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
                                   return_value=None), mock.patch.object(
                                       download_data.log_util, 'log_struct'):
                with self.assertRaisesRegex(RuntimeError, 'Failed to download'):
                    download_data.download_population(
                        tmp_dir, url='https://example.org/oecd.csv')

    def test_download_population_raises_on_empty_file(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            expected_path = os.path.join(tmp_dir,
                                         'REGION_DEMOGR_population.csv')
            with mock.patch.object(
                    download_data.download_util,
                    'download_file_from_url',
                    side_effect=_fake_download_writer('')), mock.patch.object(
                        download_data.log_util, 'log_struct'):
                with self.assertRaisesRegex(RuntimeError, 'empty'):
                    download_data.download_population(
                        tmp_dir, url='https://example.org/oecd.csv')
            self.assertFalse(os.path.exists(expected_path))

    def test_download_population_raises_on_html_soft_404(self):
        html_body = (
            '<!DOCTYPE html><html><head><title>404 Not Found</title></head>'
            '<body>Page not found</body></html>\n')
        with tempfile.TemporaryDirectory() as tmp_dir:
            expected_path = os.path.join(tmp_dir,
                                         'REGION_DEMOGR_population.csv')
            with mock.patch.object(download_data.download_util,
                                   'download_file_from_url',
                                   side_effect=_fake_download_writer(
                                       html_body)), mock.patch.object(
                                           download_data.log_util,
                                           'log_struct'):
                with self.assertRaisesRegex(RuntimeError, 'HTML/XML'):
                    download_data.download_population(
                        tmp_dir, url='https://example.org/oecd.csv')
            self.assertFalse(os.path.exists(expected_path))

    def test_download_population_raises_on_shifted_header_columns(self):
        shifted_csv = 'EXTRA_COL,' + _VALID_CSV_CONTENT
        with tempfile.TemporaryDirectory() as tmp_dir:
            expected_path = os.path.join(tmp_dir,
                                         'REGION_DEMOGR_population.csv')
            with mock.patch.object(download_data.download_util,
                                   'download_file_from_url',
                                   side_effect=_fake_download_writer(
                                       shifted_csv)), mock.patch.object(
                                           download_data.log_util,
                                           'log_struct'):
                with self.assertRaisesRegex(
                        RuntimeError,
                        'does not match expected OECD SDMX column positions'):
                    download_data.download_population(
                        tmp_dir, url='https://example.org/oecd.csv')
            self.assertFalse(os.path.exists(expected_path))

    def test_default_url_omits_hardcoded_version(self):
        self.assertIn(
            'OECD.CFE.EDS,DSD_REG_DEMO@DF_POP_5Y/all',
            download_data._DATA_URL,
        )
        self.assertNotIn(',2.0', download_data._DATA_URL)


if __name__ == '__main__':
    unittest.main()
