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

from statvar_imports.oecd.regional_demography.life_expectancy import download_data

_VALID_HEADER = (
    'STRUCTURE,STRUCTURE_ID,STRUCTURE_NAME,ACTION,FREQ,'
    'Frequency of observation,TERRITORIAL_LEVEL,Territorial level,REF_AREA,'
    'Reference area,TERRITORIAL_TYPE,Territorial typology,MEASURE,Measure,'
    'AGE,Age,SEX,Sex,UNIT_MEASURE,Unit of measure,TIME_PERIOD,Time period,'
    'OBS_VALUE,Observation value,COUNTRY,Country,OBS_STATUS,'
    'Observation status,UNIT_MULT,Unit multiplier,DECIMALS,Decimals\n')
_VALID_CSV_CONTENT = (
    _VALID_HEADER +
    'DATAFLOW,OECD.CFE.EDS:DSD_REG_DEMO@DF_LIFE_EXP(2.4),Life expectancy,'
    'I,A,Annual,TL3,TL3,AT111,Mittelburgenland,_Z,Not applicable,LFEXP,'
    'Life expectancy,Y0,0 years,M,Male,Y,Years,2022,,79.9565801243035,,AUT,'
    'Austria,A,Normal value,0,Units,1,One\n')


def _fake_download_writer(content: str | bytes):
    """Returns a side_effect for download_file_from_url that writes content."""

    def _writer(_url, **kwargs):
        output_file = kwargs['output_file']
        if isinstance(content, bytes):
            with open(output_file, 'wb') as fp:
                fp.write(content)
        else:
            with open(output_file, 'w', encoding='utf-8') as fp:
                fp.write(content)
        return output_file

    return _writer


class DownloadDataTest(unittest.TestCase):

    def _assert_no_temp_files(self, directory: str) -> None:
        leftover = [
            name for name in os.listdir(directory) if name.endswith('.tmp')
        ]
        self.assertEqual(leftover, [])

    def test_download_life_expectancy_writes_csv_to_absolute_dir(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            output_dir = os.path.join(tmp_dir, 'input_files')
            expected_path = os.path.join(output_dir,
                                         'REGION_DEMOGR_life_expectancy.csv')
            with mock.patch.object(
                    download_data.download_util,
                    'download_file_from_url',
                    side_effect=_fake_download_writer(_VALID_CSV_CONTENT)
            ) as mock_download, mock.patch.object(
                    download_data.log_util, 'log_struct') as mock_log_struct:
                result = download_data.download_life_expectancy(
                    output_dir, url='https://example.org/oecd.csv')

            self.assertTrue(os.path.isdir(output_dir))
            self.assertEqual(result, expected_path)
            with open(expected_path, 'r', encoding='utf-8') as fp:
                self.assertEqual(fp.read(), _VALID_CSV_CONTENT)
            mock_download.assert_called_once()
            call_args, call_kwargs = mock_download.call_args
            self.assertEqual(call_args, ('https://example.org/oecd.csv',))
            self.assertEqual(call_kwargs['timeout'], 300)
            self.assertEqual(call_kwargs['retries'], 5)
            self.assertEqual(call_kwargs['retry_secs'], 10)
            self.assertTrue(call_kwargs['overwrite'])
            self.assertEqual(os.path.dirname(call_kwargs['output_file']),
                             output_dir)
            self.assertNotEqual(call_kwargs['output_file'], expected_path)
            self._assert_no_temp_files(output_dir)
            statuses = [
                call.args[2]['status']
                for call in mock_log_struct.call_args_list
            ]
            self.assertEqual(statuses, ['started', 'success'])

    def test_download_life_expectancy_resolves_relative_dir_from_module_dir(
            self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            rel_dir = os.path.join('artifacts',
                                   'OECDRegionalDemography_LifeExpectancy',
                                   'input_files')
            expected_dir = os.path.join(tmp_dir, rel_dir)
            expected_path = os.path.join(expected_dir,
                                         'REGION_DEMOGR_life_expectancy.csv')
            with mock.patch.object(
                    download_data, '_MODULE_DIR', tmp_dir), mock.patch.object(
                        download_data.download_util,
                        'download_file_from_url',
                        side_effect=_fake_download_writer(_VALID_CSV_CONTENT)
                    ) as mock_download, mock.patch.object(
                        download_data.log_util, 'log_struct'):
                result = download_data.download_life_expectancy(
                    rel_dir, url='https://example.org/oecd.csv')

            self.assertTrue(os.path.isdir(expected_dir))
            self.assertEqual(result, expected_path)
            mock_download.assert_called_once()
            self.assertEqual(
                os.path.dirname(mock_download.call_args.kwargs['output_file']),
                expected_dir)
            self._assert_no_temp_files(expected_dir)

    def test_download_life_expectancy_raises_on_download_failure(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(download_data.download_util,
                                   'download_file_from_url',
                                   return_value=None), mock.patch.object(
                                       download_data.log_util, 'log_struct'):
                with self.assertRaisesRegex(RuntimeError, 'Failed to download'):
                    download_data.download_life_expectancy(
                        tmp_dir, url='https://example.org/oecd.csv')
            self._assert_no_temp_files(tmp_dir)

    def test_download_life_expectancy_raises_on_empty_file(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            expected_path = os.path.join(tmp_dir,
                                         'REGION_DEMOGR_life_expectancy.csv')
            with mock.patch.object(
                    download_data.download_util,
                    'download_file_from_url',
                    side_effect=_fake_download_writer('')), mock.patch.object(
                        download_data.log_util, 'log_struct'):
                with self.assertRaisesRegex(RuntimeError, 'empty'):
                    download_data.download_life_expectancy(
                        tmp_dir, url='https://example.org/oecd.csv')
            self.assertFalse(os.path.exists(expected_path))
            self._assert_no_temp_files(tmp_dir)

    def test_download_life_expectancy_raises_on_html_soft_404(self):
        html_body = (
            '<!DOCTYPE html><html><head><title>404 Not Found</title></head>'
            '<body>Page not found</body></html>\n')
        with tempfile.TemporaryDirectory() as tmp_dir:
            expected_path = os.path.join(tmp_dir,
                                         'REGION_DEMOGR_life_expectancy.csv')
            with mock.patch.object(download_data.download_util,
                                   'download_file_from_url',
                                   side_effect=_fake_download_writer(
                                       html_body)), mock.patch.object(
                                           download_data.log_util,
                                           'log_struct'):
                with self.assertRaisesRegex(RuntimeError, 'HTML/XML'):
                    download_data.download_life_expectancy(
                        tmp_dir, url='https://example.org/oecd.csv')
            self.assertFalse(os.path.exists(expected_path))
            self._assert_no_temp_files(tmp_dir)

    def test_download_life_expectancy_raises_on_shifted_header_columns(self):
        shifted_csv = 'EXTRA_COL,' + _VALID_CSV_CONTENT
        with tempfile.TemporaryDirectory() as tmp_dir:
            expected_path = os.path.join(tmp_dir,
                                         'REGION_DEMOGR_life_expectancy.csv')
            with mock.patch.object(download_data.download_util,
                                   'download_file_from_url',
                                   side_effect=_fake_download_writer(
                                       shifted_csv)), mock.patch.object(
                                           download_data.log_util,
                                           'log_struct'):
                with self.assertRaisesRegex(
                        RuntimeError,
                        'does not match expected OECD SDMX column positions'):
                    download_data.download_life_expectancy(
                        tmp_dir, url='https://example.org/oecd.csv')
            self.assertFalse(os.path.exists(expected_path))
            self._assert_no_temp_files(tmp_dir)

    def test_download_life_expectancy_raises_on_header_only_csv(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            expected_path = os.path.join(tmp_dir,
                                         'REGION_DEMOGR_life_expectancy.csv')
            with mock.patch.object(download_data.download_util,
                                   'download_file_from_url',
                                   side_effect=_fake_download_writer(
                                       _VALID_HEADER)), mock.patch.object(
                                           download_data.log_util,
                                           'log_struct'):
                with self.assertRaisesRegex(RuntimeError, 'no data rows'):
                    download_data.download_life_expectancy(
                        tmp_dir, url='https://example.org/oecd.csv')
            self.assertFalse(os.path.exists(expected_path))
            self._assert_no_temp_files(tmp_dir)

    def test_download_life_expectancy_preserves_existing_file_on_csv_error(
            self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            expected_path = os.path.join(tmp_dir,
                                         'REGION_DEMOGR_life_expectancy.csv')
            with open(expected_path, 'w', encoding='utf-8') as fp:
                fp.write(_VALID_CSV_CONTENT)
            with mock.patch.object(
                    download_data.download_util,
                    'download_file_from_url',
                    side_effect=_fake_download_writer(
                        _VALID_CSV_CONTENT)), mock.patch.object(
                            download_data.csv,
                            'reader',
                            side_effect=download_data.csv.Error(
                                'line contains NUL')), mock.patch.object(
                                    download_data.log_util, 'log_struct'):
                with self.assertRaisesRegex(RuntimeError, 'invalid CSV header'):
                    download_data.download_life_expectancy(
                        tmp_dir, url='https://example.org/oecd.csv')
            with open(expected_path, 'r', encoding='utf-8') as fp:
                self.assertEqual(fp.read(), _VALID_CSV_CONTENT)
            self._assert_no_temp_files(tmp_dir)

    def test_download_life_expectancy_preserves_existing_file_on_bad_payload(
            self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            expected_path = os.path.join(tmp_dir,
                                         'REGION_DEMOGR_life_expectancy.csv')
            with open(expected_path, 'w', encoding='utf-8') as fp:
                fp.write(_VALID_CSV_CONTENT)
            with mock.patch.object(
                    download_data.download_util,
                    'download_file_from_url',
                    side_effect=_fake_download_writer(
                        b'STRUCTURE\x00BAD\n')), mock.patch.object(
                            download_data.log_util, 'log_struct'):
                with self.assertRaisesRegex(
                        RuntimeError,
                        'does not match expected OECD SDMX column positions'):
                    download_data.download_life_expectancy(
                        tmp_dir, url='https://example.org/oecd.csv')
            with open(expected_path, 'r', encoding='utf-8') as fp:
                self.assertEqual(fp.read(), _VALID_CSV_CONTENT)
            self._assert_no_temp_files(tmp_dir)

    def test_default_url_omits_hardcoded_version(self):
        self.assertIn(
            'OECD.CFE.EDS,DSD_REG_DEMO@DF_LIFE_EXP/all',
            download_data._DATA_URL,
        )
        self.assertNotIn('DSD_REG_DEMO@DF_LIFE_EXP,', download_data._DATA_URL)


if __name__ == '__main__':
    unittest.main()
