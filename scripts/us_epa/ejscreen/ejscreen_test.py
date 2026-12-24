# Copyright 2023 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Unit tests for ejscreen.py.

Usage: python3 -m unittest discover -v -s scripts/us_epa/ejscreen -p "*_test.py"
"""

import io
import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest import mock
import zipfile

import pandas as pd
import requests

_REPO_ROOT = Path(__file__).resolve().parents[3]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from scripts.us_epa.ejscreen import ejscreen

module_dir_ = os.path.dirname(__file__)


def _build_nested_zip(entries: dict[str, bytes]) -> bytes:
    """Builds an outer ZIP archive in memory from path -> raw bytes."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as outer:
        for name, data in entries.items():
            outer.writestr(name, data)
    return buf.getvalue()


def _build_csv_zip(csv_name: str, csv_bytes: bytes) -> bytes:
    """Builds an inner ZIP containing a single CSV entry."""
    return _build_nested_zip({csv_name: csv_bytes})


class _FakeResponse:
    """Minimal streaming requests.Response stub for unit tests."""

    def __init__(self,
                 status_code: int,
                 body: bytes,
                 headers: dict[str, str] | None = None):
        self.status_code = status_code
        self._body = body
        self.headers = headers or {'content-length': str(len(body))}

    @property
    def ok(self) -> bool:
        return 200 <= self.status_code < 400

    def iter_content(self, chunk_size: int = 1024):
        for start in range(0, len(self._body), chunk_size):
            yield self._body[start:start + chunk_size]

    def raise_for_status(self) -> None:
        if not self.ok:
            raise requests.exceptions.HTTPError(f'{self.status_code} Error',
                                                response=self)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        return False


class TestEjscreen(unittest.TestCase):

    def test_write_csv(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            dfs = {
                '2020':
                    ejscreen.read_year_csv(
                        os.path.join(module_dir_, 'test_data/test_data.csv'),
                        ['ID', 'DSLPM', 'CANCER', 'RESP', 'OZONE', 'PM25'])
            }
            test_csv = os.path.join(tmp_dir, 'test_csv.csv')
            ejscreen.write_csv(dfs, test_csv)
            expected_csv = os.path.join(module_dir_,
                                        'test_data/test_data_expected.csv')
            actual_df = pd.read_csv(test_csv, dtype={'FIPS': str, 'year': str})
            expected_df = pd.read_csv(expected_csv,
                                      dtype={
                                          'FIPS': str,
                                          'year': str
                                      })
            pd.testing.assert_frame_equal(actual_df, expected_df)

    def test_write_csv_drops_empty_rows_and_rejects_11_digit_tracts(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            valid_df = pd.DataFrame({
                'ID': ['120530409082', '010010201001', '6699999'],
                'DSLPM': [0.3, 0.1, None],
                'OZONE': [33.7, 'None', None],
                'PM25': [8.3, 8.9, 'None'],
            })
            out_csv = os.path.join(tmp_dir, 'out.csv')
            ejscreen.write_csv({'2024': valid_df}, out_csv)
            result = pd.read_csv(out_csv, dtype=str, keep_default_na=False)
            self.assertEqual(
                result['FIPS'].tolist(),
                [
                    'dcid:geoId/010010201001',
                    'dcid:geoId/120530409082',
                ],
            )
            self.assertEqual(result['OZONE'].tolist(), ['', '33.7'])

            # Both 0x-state and 10-78-state 11-digit tracts must be rejected
            # without zero-padding into a wrong state.
            for bad_tract in ('01001020100', '12001000100'):
                with self.subTest(bad_tract=bad_tract):
                    tract_df = pd.DataFrame({
                        'ID': [bad_tract],
                        'DSLPM': [0.1],
                        'OZONE': [50.6],
                        'PM25': [8.9],
                    })
                    with self.assertRaisesRegex(ValueError, bad_tract):
                        ejscreen.write_csv({'2024': tract_df}, out_csv)

    def test_write_csv_custom_id_col(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            df = pd.DataFrame({
                'GEOID': ['010010201001'],
                'DSLPM': [0.1],
            })
            out_csv = os.path.join(tmp_dir, 'out.csv')
            ejscreen.write_csv({'2024': df}, out_csv, id_col='GEOID')
            result = pd.read_csv(out_csv, dtype=str, keep_default_na=False)
            self.assertEqual(result['FIPS'].tolist(),
                             ['dcid:geoId/010010201001'])

            with self.assertRaises(KeyError):
                ejscreen.write_csv({'2024': df}, out_csv, id_col='MISSING')

    def test_main_strict_column_mapping_and_custom_id_col(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            in_dir = os.path.join(tmp_dir, 'input_files')
            out_dir = os.path.join(tmp_dir, 'output_files')
            os.makedirs(in_dir)
            os.makedirs(out_dir)
            with open(os.path.join(in_dir, '2024.csv'), 'w',
                      encoding='utf-8') as f:
                f.write('SRC_ID,PM25\n010010201001,8.9\n')

            config_path = os.path.join(tmp_dir, 'config.json')
            base_config = {
                'BASE_ZENODO_URL': 'https://example.org/',
                'FILES_TO_PROCESS': {
                    '2024': {
                        'url_suffix': '2024.zip',
                        'internal_zip_name': '2024.csv',
                    }
                },
                'YEARS': ['2024'],
                'CSV_COLUMNS_BY_YEAR': {
                    '2024': ['SRC_ID', 'PM25']
                },
                'NORM_CSV_COLUMNS': ['GEOID', 'PM25'],
                'NORM_CSV_COLUMNS1': [],
                'RENAME_COLUMNS_YEARS': [],
                'TEMPLATE_MCF': [],
            }
            with open(config_path, 'w', encoding='utf-8') as f:
                json.dump(base_config, f)

            fake_flags = types.SimpleNamespace(config_path=config_path,
                                               mode='process')
            with (
                    mock.patch.object(ejscreen, '_FLAGS', fake_flags),
                    mock.patch.object(ejscreen, 'OUTPUT_DIR', in_dir),
                    mock.patch.object(ejscreen, 'OUTPUT_DIR_FINAL', out_dir),
            ):
                ejscreen.main([])

            result = pd.read_csv(os.path.join(out_dir,
                                              'ejscreen_airpollutants.csv'),
                                 dtype=str,
                                 keep_default_na=False)
            self.assertEqual(result['FIPS'].tolist(),
                             ['dcid:geoId/010010201001'])

            # Mismatched column lengths must fail instead of silently truncating.
            bad_config = dict(base_config, NORM_CSV_COLUMNS=['GEOID'])
            with open(config_path, 'w', encoding='utf-8') as f:
                json.dump(bad_config, f)
            with (
                    mock.patch.object(ejscreen, '_FLAGS', fake_flags),
                    mock.patch.object(ejscreen, 'OUTPUT_DIR', in_dir),
                    mock.patch.object(ejscreen, 'OUTPUT_DIR_FINAL', out_dir),
            ):
                with self.assertRaisesRegex(RuntimeError, 'shorter'):
                    ejscreen.main([])

    def test_read_year_csv_strips_utf8_bom_and_preserves_leading_zero(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            csv_path = os.path.join(tmp_dir, '2024.csv')
            content = (b'\xef\xbb\xbfID,STATE_NAME,PM25,OZONE,DSLPM\n'
                       b'010010201001,Alabama,8.9,50.6,0.08\n'
                       b'010010201002,Alabama,9.1,51.0,0.09\n')
            with open(csv_path, 'wb') as f:
                f.write(content)

            df = ejscreen.read_year_csv(csv_path,
                                        ['ID', 'DSLPM', 'OZONE', 'PM25'])
            self.assertEqual(df['ID'].tolist(),
                             ['010010201001', '010010201002'])
            self.assertCountEqual(df.columns.tolist(),
                                  ['ID', 'DSLPM', 'OZONE', 'PM25'])

    def test_read_year_csv_latin1_fallback_with_and_without_bom(self):
        # Includes a latin1-only byte (0xf1 = n-tilde), with and without BOM.
        for label, prefix in (('with_bom', b'\xef\xbb\xbf'), ('no_bom', b'')):
            with self.subTest(case=label):
                with tempfile.TemporaryDirectory() as tmp_dir:
                    csv_path = os.path.join(tmp_dir, f'{label}.csv')
                    content = (prefix + b'ID,CNTY_NAME,DSLPM,OZONE,PM25\n'
                               b'720019563001,A\xf1asco,0.05,,\n')
                    with open(csv_path, 'wb') as f:
                        f.write(content)

                    with mock.patch.object(
                            ejscreen.file_util,
                            'FileIO',
                            wraps=ejscreen.file_util.FileIO) as mock_file_io:
                        df = ejscreen.read_year_csv(
                            csv_path, ['ID', 'DSLPM', 'OZONE', 'PM25'])
                    mock_file_io.assert_called_once_with(csv_path, 'rb')
                    self.assertEqual(df['ID'].tolist(), ['720019563001'])

    def test_validate_block_group_fips_rejects_11_digit_tracts(self):
        # 11-digit tract FIPS (both with and without leading zero) must fail.
        for bad_fips in ('01001020100', '12001000100', '010010201001.0', ''):
            df = pd.DataFrame({
                'ID': [bad_fips],
                'DSLPM': [0.1],
                'OZONE': [None],
                'PM25': [None],
            })
            with self.subTest(bad_fips=bad_fips):
                with self.assertRaises(ValueError):
                    ejscreen.validate_block_group_fips(df, year='2024')

        # Shorter territory IDs with no pollutant values are allowed.
        empty_territory_df = pd.DataFrame({
            'ID': ['010010201001', '7803086200', '6699999'],
            'DSLPM': [0.1, None, 'None'],
            'OZONE': [50.6, '', None],
            'PM25': [8.9, None, ''],
        })
        ejscreen.validate_block_group_fips(empty_territory_df, year='2024')

    def test_download_uses_user_agent_and_exact_zip_path(self):
        good_csv = b'\xef\xbb\xbfID,PM25,OZONE,DSLPM\n010010201001,8.9,50.6,0.1\n'
        bad_csv = b'ID,PM25,OZONE,DSLPM\n999999999999,0,0,0\n'
        outer_bytes = _build_nested_zip({
            '2024/2.30_July_DoNotUse/EJSCREEN_2024_BG.csv.zip':
                _build_csv_zip('EJSCREEN_2024_BG.csv', bad_csv),
            '2024/2.32_August_UseMe/EJSCREEN_2024_BG.csv.zip':
                _build_csv_zip('EJSCREEN_2024_BG.csv', good_csv),
        })
        config = {
            'BASE_ZENODO_URL': 'https://example.org/files/',
            'FILES_TO_PROCESS': {
                '2024': {
                    'url_suffix':
                        '2024.zip?download=1',
                    'internal_zip_name':
                        '2024/2.32_August_UseMe/EJSCREEN_2024_BG.csv.zip',
                }
            },
        }
        with tempfile.TemporaryDirectory() as tmp_dir:
            out_dir = os.path.join(tmp_dir, 'input_files')
            with mock.patch.object(ejscreen.requests,
                                   'get',
                                   return_value=_FakeResponse(
                                       200, outer_bytes)) as mock_get:
                ejscreen.download_and_extract_ejdata('2024',
                                                     config,
                                                     output_dir=out_dir,
                                                     temp_dir=tmp_dir)

            mock_get.assert_called_once_with(
                'https://example.org/files/2024.zip?download=1',
                headers=ejscreen.REQUEST_HEADERS,
                stream=True,
                timeout=300,
            )
            self.assertIn('DataCommons-Import/',
                          ejscreen.REQUEST_HEADERS['User-Agent'])
            with open(os.path.join(out_dir, '2024.csv'), 'rb') as f:
                self.assertEqual(f.read(), good_csv)
            self.assertFalse(
                os.path.exists(os.path.join(tmp_dir, 'main_zip_2024.zip')))
            self.assertFalse(
                os.path.exists(os.path.join(tmp_dir, 'internal_zip_2024.zip')))

    def test_download_ignores_macosx_and_rejects_ambiguous_inner_csvs(self):
        good_csv = b'ID,PM25\n010010201001,8.9\n'
        macos_outer = _build_nested_zip({
            '2024/data.csv.zip':
                _build_nested_zip({
                    '__MACOSX/._data.csv': b'resource fork',
                    '._data.csv': b'appledouble',
                    'data.csv': good_csv,
                }),
        })
        config = {
            'BASE_ZENODO_URL': 'https://example.org/files/',
            'FILES_TO_PROCESS': {
                '2024': {
                    'url_suffix': '2024.zip?download=1',
                    'internal_zip_name': '2024/data.csv.zip',
                }
            },
        }
        with tempfile.TemporaryDirectory() as tmp_dir:
            out_dir = os.path.join(tmp_dir, 'ok')
            with mock.patch.object(ejscreen.requests,
                                   'get',
                                   return_value=_FakeResponse(200,
                                                              macos_outer)):
                ejscreen.download_and_extract_ejdata('2024',
                                                     config,
                                                     output_dir=out_dir,
                                                     temp_dir=tmp_dir)
            with open(os.path.join(out_dir, '2024.csv'), 'rb') as f:
                self.assertEqual(f.read(), good_csv)

            ambiguous_outer = _build_nested_zip({
                '2024/data.csv.zip':
                    _build_nested_zip({
                        'metadata.csv': b'col\nval\n',
                        'data.csv': good_csv,
                    }),
            })
            with mock.patch.object(ejscreen.requests,
                                   'get',
                                   return_value=_FakeResponse(
                                       200, ambiguous_outer)) as mock_get:
                with self.assertRaisesRegex(ValueError,
                                            'Expected exactly 1 CSV'):
                    ejscreen.download_and_extract_ejdata(
                        '2024',
                        config,
                        output_dir=os.path.join(tmp_dir, 'ambig'),
                        temp_dir=tmp_dir)
            self.assertEqual(mock_get.call_count, 1)

    def test_download_rejects_unpinned_zip_path_without_retry(self):
        outer_bytes = _build_nested_zip({
            '2024/2.30_July_DoNotUse/EJSCREEN_2024_BG.csv.zip':
                _build_csv_zip('EJSCREEN_2024_BG.csv', b'ID\n010010201001\n'),
        })
        config = {
            'BASE_ZENODO_URL': 'https://example.org/files/',
            'FILES_TO_PROCESS': {
                '2024': {
                    'url_suffix': '2024.zip?download=1',
                    'internal_zip_name': '2024/EJSCREEN_2024_BG.csv.zip',
                }
            },
        }
        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(ejscreen.requests,
                                   'get',
                                   return_value=_FakeResponse(
                                       200, outer_bytes)) as mock_get:
                with self.assertRaisesRegex(ValueError, '2.30_July_DoNotUse'):
                    ejscreen.download_and_extract_ejdata(
                        '2024',
                        config,
                        output_dir=os.path.join(tmp_dir, 'input_files'),
                        temp_dir=tmp_dir)
            self.assertEqual(mock_get.call_count, 1)
            self.assertFalse(
                os.path.exists(os.path.join(tmp_dir, 'main_zip_2024.zip')))

    def test_download_fails_fast_on_403_and_retries_on_503(self):
        config = {
            'BASE_ZENODO_URL': 'https://example.org/files/',
            'FILES_TO_PROCESS': {
                '2015': {
                    'url_suffix': '2015.zip?download=1',
                    'internal_zip_name': '2015/data.csv',
                }
            },
        }
        with tempfile.TemporaryDirectory() as tmp_dir:
            with (
                    mock.patch.object(ejscreen.requests,
                                      'get',
                                      return_value=_FakeResponse(
                                          403,
                                          b'Access restricted',
                                          headers={'server': 'nginx'})) as
                    mock_get,
                    mock.patch.object(ejscreen.time, 'sleep') as mock_sleep,
            ):
                with self.assertRaisesRegex(RuntimeError, 'status=403'):
                    ejscreen.download_and_extract_ejdata(
                        '2015',
                        config,
                        output_dir=os.path.join(tmp_dir, 'out_403'),
                        temp_dir=tmp_dir)
                self.assertEqual(mock_get.call_count, 1)
                mock_sleep.assert_not_called()

            good_zip = _build_nested_zip(
                {'2015/data.csv': b'FIPS\n010010201001\n'})
            with (
                    mock.patch.object(ejscreen.requests,
                                      'get',
                                      side_effect=[
                                          _FakeResponse(503, b'busy'),
                                          _FakeResponse(200, good_zip),
                                      ]) as mock_get,
                    mock.patch.object(ejscreen.time, 'sleep') as mock_sleep,
            ):
                out_dir = os.path.join(tmp_dir, 'out_503')
                ejscreen.download_and_extract_ejdata('2015',
                                                     config,
                                                     output_dir=out_dir,
                                                     temp_dir=tmp_dir)
                self.assertEqual(mock_get.call_count, 2)
                mock_sleep.assert_called_once_with(10)
                self.assertTrue(
                    os.path.exists(os.path.join(out_dir, '2015.csv')))


if __name__ == '__main__':
    unittest.main()
