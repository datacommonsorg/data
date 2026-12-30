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

from statvar_imports.oecd.regional_demography.deaths import download_data

_VALID_HEADER = (
    'STRUCTURE,STRUCTURE_ID,STRUCTURE_NAME,ACTION,FREQ,'
    'Frequency of observation,TERRITORIAL_LEVEL,Territorial level,REF_AREA,'
    'Reference area,TERRITORIAL_TYPE,Territorial typology,MEASURE,Measure,'
    'AGE,Age,SEX,Sex,UNIT_MEASURE,Unit of measure,TIME_PERIOD,Time period,'
    'OBS_VALUE,Observation value,COUNTRY,Country,OBS_STATUS,'
    'Observation status,UNIT_MULT,Unit multiplier,DECIMALS,Decimals\n')
_VALID_CSV_CONTENT = (
    _VALID_HEADER +
    'DATAFLOW,OECD.CFE.EDS:DSD_REG_DEMO@DF_DEATH_5Y(2.4),Deaths,I,A,Annual,'
    'TL3,TL3,CA2444,"Coaticook, QC",_Z,Not applicable,MORT,Deaths,Y5T9,'
    'From 5 to 9 years,F,Female,DT,Deaths,2003,,0,,CAN,Canada,A,Normal value,'
    '0,Units,0,Zero\n')


def _fake_download_writer(content: str):
    """Returns a side_effect for download_file_from_url that writes content."""

    def _writer(_url, **kwargs):
        output_file = kwargs['output_file']
        with open(output_file, 'w', encoding='utf-8') as fp:
            fp.write(content)
        return output_file

    return _writer


class DownloadDataTest(unittest.TestCase):

    def test_download_deaths_writes_csv_to_absolute_dir(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            output_dir = os.path.join(tmp_dir, 'input_files')
            expected_path = os.path.join(output_dir,
                                         'REGION_DEMOGR_death_5Y.csv')
            staging_path = f'{expected_path}.tmp.{os.getpid()}'
            with mock.patch.object(
                    download_data.download_util,
                    'download_file_from_url',
                    side_effect=_fake_download_writer(_VALID_CSV_CONTENT)
            ) as mock_download, mock.patch.object(
                    download_data.log_util, 'log_struct') as mock_log_struct:
                result = download_data.download_deaths(
                    output_dir, url='https://example.org/oecd_deaths.csv')

            self.assertTrue(os.path.isdir(output_dir))
            self.assertEqual(result, expected_path)
            self.assertTrue(os.path.isfile(expected_path))
            self.assertFalse(os.path.exists(staging_path))
            mock_download.assert_called_once_with(
                'https://example.org/oecd_deaths.csv',
                timeout=300,
                retries=5,
                retry_secs=10,
                output_file=staging_path,
                overwrite=True,
            )
            statuses = [
                call.args[2]['status']
                for call in mock_log_struct.call_args_list
            ]
            self.assertEqual(statuses, ['started', 'success'])

    def test_download_deaths_resolves_relative_dir_from_module_dir(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            rel_dir = os.path.join('artifacts', 'OECDRegionalDemography_Deaths',
                                   'input_files')
            expected_dir = os.path.join(tmp_dir, rel_dir)
            expected_path = os.path.join(expected_dir,
                                         'REGION_DEMOGR_death_5Y.csv')
            staging_path = f'{expected_path}.tmp.{os.getpid()}'
            with mock.patch.object(
                    download_data, '_MODULE_DIR', tmp_dir), mock.patch.object(
                        download_data.download_util,
                        'download_file_from_url',
                        side_effect=_fake_download_writer(_VALID_CSV_CONTENT)
                    ) as mock_download, mock.patch.object(
                        download_data.log_util, 'log_struct'):
                result = download_data.download_deaths(
                    rel_dir, url='https://example.org/oecd_deaths.csv')

            self.assertTrue(os.path.isdir(expected_dir))
            self.assertEqual(result, expected_path)
            self.assertTrue(os.path.isfile(expected_path))
            self.assertFalse(os.path.exists(staging_path))
            mock_download.assert_called_once_with(
                'https://example.org/oecd_deaths.csv',
                timeout=300,
                retries=5,
                retry_secs=10,
                output_file=staging_path,
                overwrite=True,
            )

    def test_download_deaths_raises_on_download_failure(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(download_data.download_util,
                                   'download_file_from_url',
                                   return_value=None), mock.patch.object(
                                       download_data.log_util, 'log_struct'):
                with self.assertRaisesRegex(RuntimeError, 'Failed to download'):
                    download_data.download_deaths(
                        tmp_dir, url='https://example.org/oecd_deaths.csv')

    def test_download_deaths_raises_on_empty_file(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            expected_path = os.path.join(tmp_dir, 'REGION_DEMOGR_death_5Y.csv')
            staging_path = f'{expected_path}.tmp.{os.getpid()}'
            with mock.patch.object(
                    download_data.download_util,
                    'download_file_from_url',
                    side_effect=_fake_download_writer('')), mock.patch.object(
                        download_data.log_util, 'log_struct'):
                with self.assertRaisesRegex(RuntimeError, 'empty'):
                    download_data.download_deaths(
                        tmp_dir, url='https://example.org/oecd_deaths.csv')
            self.assertFalse(os.path.exists(expected_path))
            self.assertFalse(os.path.exists(staging_path))

    def test_download_deaths_raises_on_header_only_csv(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            expected_path = os.path.join(tmp_dir, 'REGION_DEMOGR_death_5Y.csv')
            staging_path = f'{expected_path}.tmp.{os.getpid()}'
            with mock.patch.object(
                    download_data.download_util,
                    'download_file_from_url',
                    side_effect=_fake_download_writer(
                        _VALID_HEADER + '\n  \n')), mock.patch.object(
                            download_data.log_util, 'log_struct'):
                with self.assertRaisesRegex(RuntimeError, 'no data rows'):
                    download_data.download_deaths(
                        tmp_dir, url='https://example.org/oecd_deaths.csv')
            self.assertFalse(os.path.exists(expected_path))
            self.assertFalse(os.path.exists(staging_path))

    def test_download_deaths_raises_on_html_soft_404(self):
        html_body = (
            '<!DOCTYPE html><html><head><title>404 Not Found</title></head>'
            '<body>Page not found</body></html>\n')
        with tempfile.TemporaryDirectory() as tmp_dir:
            expected_path = os.path.join(tmp_dir, 'REGION_DEMOGR_death_5Y.csv')
            staging_path = f'{expected_path}.tmp.{os.getpid()}'
            with mock.patch.object(download_data.download_util,
                                   'download_file_from_url',
                                   side_effect=_fake_download_writer(
                                       html_body)), mock.patch.object(
                                           download_data.log_util,
                                           'log_struct'):
                with self.assertRaisesRegex(RuntimeError, 'HTML/XML'):
                    download_data.download_deaths(
                        tmp_dir, url='https://example.org/oecd_deaths.csv')
            self.assertFalse(os.path.exists(expected_path))
            self.assertFalse(os.path.exists(staging_path))

    def test_download_deaths_raises_on_shifted_header_columns(self):
        shifted_csv = 'EXTRA_COL,' + _VALID_CSV_CONTENT
        with tempfile.TemporaryDirectory() as tmp_dir:
            expected_path = os.path.join(tmp_dir, 'REGION_DEMOGR_death_5Y.csv')
            staging_path = f'{expected_path}.tmp.{os.getpid()}'
            with mock.patch.object(download_data.download_util,
                                   'download_file_from_url',
                                   side_effect=_fake_download_writer(
                                       shifted_csv)), mock.patch.object(
                                           download_data.log_util,
                                           'log_struct'):
                with self.assertRaisesRegex(
                        RuntimeError,
                        'does not match expected OECD SDMX column positions'):
                    download_data.download_deaths(
                        tmp_dir, url='https://example.org/oecd_deaths.csv')
            self.assertFalse(os.path.exists(expected_path))
            self.assertFalse(os.path.exists(staging_path))

    def test_download_deaths_preserves_existing_file_on_validation_error(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            expected_path = os.path.join(tmp_dir, 'REGION_DEMOGR_death_5Y.csv')
            staging_path = f'{expected_path}.tmp.{os.getpid()}'
            with open(expected_path, 'w', encoding='utf-8') as fp:
                fp.write(_VALID_CSV_CONTENT)
            with mock.patch.object(download_data.download_util,
                                   'download_file_from_url',
                                   side_effect=_fake_download_writer(
                                       _VALID_HEADER)), mock.patch.object(
                                           download_data.log_util,
                                           'log_struct'):
                with self.assertRaisesRegex(RuntimeError, 'no data rows'):
                    download_data.download_deaths(
                        tmp_dir, url='https://example.org/oecd_deaths.csv')
            with open(expected_path, 'r', encoding='utf-8') as fp:
                self.assertEqual(fp.read(), _VALID_CSV_CONTENT)
            self.assertFalse(os.path.exists(staging_path))

    def test_download_deaths_cleans_staging_on_unexpected_exception(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            expected_path = os.path.join(tmp_dir, 'REGION_DEMOGR_death_5Y.csv')
            staging_path = f'{expected_path}.tmp.{os.getpid()}'
            with open(expected_path, 'w', encoding='utf-8') as fp:
                fp.write(_VALID_CSV_CONTENT)
            with mock.patch.object(
                    download_data.download_util,
                    'download_file_from_url',
                    side_effect=_fake_download_writer(_VALID_CSV_CONTENT)
            ), mock.patch.object(
                    download_data,
                    'validate_downloaded_csv',
                    side_effect=OSError('disk read error')), mock.patch.object(
                        download_data.log_util, 'log_struct'):
                with self.assertRaisesRegex(OSError, 'disk read error'):
                    download_data.download_deaths(
                        tmp_dir, url='https://example.org/oecd_deaths.csv')
            with open(expected_path, 'r', encoding='utf-8') as fp:
                self.assertEqual(fp.read(), _VALID_CSV_CONTENT)
            self.assertFalse(os.path.exists(staging_path))

    def test_default_url_omits_hardcoded_version(self):
        self.assertIn(
            'OECD.CFE.EDS,DSD_REG_DEMO@DF_DEATH_5Y/all',
            download_data._DATA_URL,
        )
        self.assertNotIn('DSD_REG_DEMO@DF_DEATH_5Y,', download_data._DATA_URL)


if __name__ == '__main__':
    unittest.main()
