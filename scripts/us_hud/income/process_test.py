# Copyright 2023 Google LLC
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

import datetime
import filecmp
import io
import os
import re
import struct
import tempfile
import unittest
from unittest import mock
import zipfile
import zlib

import openpyxl
import python_calamine
import requests

script_dir = os.path.dirname(os.path.abspath(__file__))

TEST_DIR = os.path.join(script_dir, 'testdata')

# Ensure the module is loaded correctly
import sys

sys.path.append(
    os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__)))))

from us_hud.income import process


def _make_xlsx_bytes(rows,
                     *,
                     with_trash=False,
                     second_sheet_active=False,
                     stale_dimension=False,
                     core_timestamp=None,
                     corrupt_trash_crc=False):
    """Builds an in-memory .xlsx workbook for unit tests."""
    buf = io.BytesIO()
    wb = openpyxl.Workbook()
    ws = wb.active
    for row in rows:
        ws.append(row)
    if second_sheet_active:
        extra = wb.create_sheet('Notes')
        extra.append(['ignored'])
        wb.active = 1
    wb.save(buf)
    data = buf.getvalue()
    if not (with_trash or stale_dimension or core_timestamp):
        return data
    out = io.BytesIO()
    trash_payload = b'\xab' * 333
    with zipfile.ZipFile(io.BytesIO(data),
                         'r') as zin, zipfile.ZipFile(out, 'w') as zout:
        if with_trash:
            zout.writestr('[trash]/0000.dat',
                          trash_payload,
                          compress_type=zipfile.ZIP_STORED)
            zout.writestr('[trash]/0002.dat',
                          b'\x00' * 333,
                          compress_type=zipfile.ZIP_STORED)
        for item in zin.infolist():
            entry = zin.read(item.filename)
            if stale_dimension and item.filename == 'xl/worksheets/sheet1.xml':
                entry = re.sub(rb'<dimension ref="[^"]+"\s*/>',
                               b'<dimension ref="A1:A1"/>', entry)
            if core_timestamp and item.filename == 'docProps/core.xml':
                entry = re.sub(rb'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z',
                               core_timestamp.encode('ascii'), entry)
            zout.writestr(item, entry)
    result = out.getvalue()
    if with_trash and corrupt_trash_crc:
        good_crc = struct.pack('<I', zlib.crc32(trash_payload) & 0xffffffff)
        result = result.replace(good_crc, b'\xff\xff\xff\xff')
    return result


def _make_response(status_code=200,
                   content=b'',
                   content_type='application/octet-stream',
                   content_length=None):
    """Builds a requests.Response for unit tests."""
    resp = requests.Response()
    resp.status_code = status_code
    resp._content = content
    resp.headers['Content-Type'] = content_type
    resp.headers['Content-Length'] = str(
        len(content) if content_length is None else content_length)
    resp.url = 'https://example.test/file'
    return resp


class ProcessTest(unittest.TestCase):

    def test_get_url(self):
        """Test the get_url function and check if it returns the correct URL for the given year."""
        year = 2022
        self.assertEqual(
            process.get_url(year),
            'https://www.huduser.gov/portal/datasets/il/il22/Section8-FY22.xlsx'
        )
        year = 1997
        self.assertEqual(process.get_url(year), '')

        # Test the current year URL generation, as process.py now supports processing up to the current year
        current_year = datetime.date.today().year
        suffix = str(current_year)[-2:]
        self.assertEqual(
            process.get_url(current_year),
            f'https://www.huduser.gov/portal/datasets/il/il{suffix}/Section8-FY{suffix}.xlsx'
        )

        # Test the next year (today.year + 1) URL generation, matching the upper limit of process.py's loop range
        next_year = current_year + 1
        next_suffix = str(next_year)[-2:]
        self.assertEqual(
            process.get_url(next_year),
            f'https://www.huduser.gov/portal/datasets/il/il{next_suffix}/Section8-FY{next_suffix}.xlsx'
        )

    def test_process_with_dynamic_csv(self):
        matches = {'dcs:geoId/02110': 'dcs:geoId/0236400'}
        with tempfile.TemporaryDirectory() as output_dir:
            df = process.process(2006, matches, TEST_DIR)
            output_csv = os.path.join(output_dir, 'output_test.csv')
            df.to_csv(output_csv, index=False)
            same = filecmp.cmp(output_csv,
                               os.path.join(TEST_DIR, 'expected_output.csv'),
                               shallow=False)
            # Assert that the files are identical
            self.assertTrue(same)

    def test_process_xlsx_with_trash_entries_uses_openpyxl(self):
        rows = [
            ['fips2010', 'State_Alpha'] + [f'l80_{i}' for i in range(1, 9)],
            ['0100199999', 'AL', 100, 200, 300, 400, 500, 600, 700, 800],
            ['02110', 'AK', 1000, 2000, 3000, 4000, 5000, 6000, 7000, 8000],
            [None] * 10,
        ]
        xlsx_bytes = _make_xlsx_bytes(rows,
                                      with_trash=True,
                                      second_sheet_active=True)
        matches = {'dcs:geoId/02110': 'dcs:geoId/0236400'}
        closed = []
        orig_load = openpyxl.load_workbook

        def tracking_load(*args, **kwargs):
            wb = orig_load(*args, **kwargs)
            orig_close = wb.close
            wb.close = lambda: (closed.append(True), orig_close())
            return wb

        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, 'Section8-FY2022.xlsx')
            with open(path, 'wb') as f:
                f.write(xlsx_bytes)
            with mock.patch.object(
                    python_calamine.CalamineWorkbook,
                    'from_filelike',
                    side_effect=python_calamine.CalamineError(
                        'Cannot detect file format'),
            ) as mock_calamine, mock.patch.object(openpyxl,
                                                  'load_workbook',
                                                  side_effect=tracking_load):
                df = process.process(2022, matches, tmpdir)

        mock_calamine.assert_not_called()
        self.assertEqual(closed, [True])
        self.assertEqual(
            list(df['fips']),
            ['dcs:geoId/01001', 'dcs:geoId/02110', 'dcs:geoId/0236400'])
        self.assertEqual(list(df['year']), [2022, 2022, 2022])
        for i in range(1, 9):
            self.assertEqual(df[f'l80_{i}'].dtype, 'float64')
            self.assertEqual(df[f'l80_{i}'].iloc[0], float(i * 100))
            self.assertAlmostEqual(df[f'l150_{i}'].iloc[0], i * 100 * 1.875)

    def test_process_xlsx_with_xls_extension_uses_openpyxl(self):
        rows = [
            ['fips'] + [f'l80_{i}' for i in range(1, 9)],
            ['0100199999', 100, 200, 300, 400, 500, 600, 700, 800],
        ]
        xlsx_bytes = _make_xlsx_bytes(rows)
        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, 'Section8-FY2015.xls')
            with open(path, 'wb') as f:
                f.write(xlsx_bytes)
            with mock.patch.object(
                    python_calamine.CalamineWorkbook,
                    'from_filelike',
                    side_effect=AssertionError('calamine should not be called'),
            ) as mock_calamine:
                df = process.process(2015, {}, tmpdir)

        mock_calamine.assert_not_called()
        self.assertEqual(list(df['fips']), ['dcs:geoId/01001'])
        self.assertEqual(list(df['year']), [2015])

    def test_process_xlsx_with_stale_dimension_tag(self):
        rows = [
            ['fips'] + [f'l80_{i}' for i in range(1, 9)],
            ['0100399999', 10, 20, 30, 40, 50, 60, 70, 80],
        ]
        xlsx_bytes = _make_xlsx_bytes(rows, stale_dimension=True)
        with tempfile.TemporaryDirectory() as tmpdir:
            with open(os.path.join(tmpdir, 'Section8-FY2023.xlsx'), 'wb') as f:
                f.write(xlsx_bytes)
            df = process.process(2023, {}, tmpdir)

        self.assertEqual(list(df['fips']), ['dcs:geoId/01003'])
        self.assertEqual(df['l80_8'].iloc[0], 80.0)

    def test_process_xlsx_with_malformed_core_properties(self):
        rows = [
            ['fips2010'] + [f'l80_{i}' for i in range(1, 9)],
            ['0100199999', 100, 200, 300, 400, 500, 600, 700, 800],
        ]
        xlsx_bytes = _make_xlsx_bytes(
            rows,
            with_trash=True,
            core_timestamp='2023- 3-16T20:13:42Z',
            corrupt_trash_crc=True,
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            with open(os.path.join(tmpdir, 'Section8-FY2023.xlsx'), 'wb') as f:
                f.write(xlsx_bytes)
            df = process.process(2023, {}, tmpdir)

        self.assertEqual(list(df['fips']), ['dcs:geoId/01001'])
        self.assertEqual(list(df['year']), [2023])
        self.assertEqual(df['l80_1'].dtype, 'float64')
        self.assertEqual(df['l80_1'].iloc[0], 100.0)

    def test_process_xlsx_non_property_value_error_not_retried(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            with open(os.path.join(tmpdir, 'Section8-FY2023.xlsx'), 'wb') as f:
                f.write(_make_xlsx_bytes([['fips'], ['01001']]))
            with mock.patch.object(
                    openpyxl,
                    'load_workbook',
                    side_effect=ValueError(
                        'Unable to read workbook: could not read workbook'),
            ) as mock_load:
                with self.assertRaises(RuntimeError):
                    process.process(2023, {}, tmpdir)
        self.assertEqual(mock_load.call_count, 1)

    def test_process_corrupt_file_raises_runtime_error(self):
        cases = [
            ('html', 'Section8-FY2022.xlsx', 2022, b'<html>blocked</html>'),
            ('truncated_zip', 'Section8-FY2022.xlsx', 2022,
             b'PK\x03\x04truncated'),
            ('corrupt_xls', 'Section8-FY2014.xls', 2014,
             b'\xd0\xcf\x11\xe0corrupt'),
        ]
        for label, filename, year, payload in cases:
            with self.subTest(
                    label=label), tempfile.TemporaryDirectory() as tmpdir:
                with open(os.path.join(tmpdir, filename), 'wb') as f:
                    f.write(payload)
                with mock.patch.object(process.logging, 'fatal') as mock_fatal:
                    with self.assertRaises(RuntimeError) as ctx:
                        process.process(year, {}, tmpdir)
                mock_fatal.assert_not_called()
                msg = str(ctx.exception)
                self.assertIn(f'size={len(payload)}', msg)
                self.assertIn(f'head={payload[:16].hex()}', msg)

    @mock.patch('retry.api.time.sleep')
    def test_download_with_retry_rejects_and_retries_invalid_xlsx(
            self, _mock_sleep):
        valid_xlsx = _make_xlsx_bytes([['fips'], ['01001']])
        bad_cd = bytearray(valid_xlsx)
        cd_pos = valid_xlsx.rfind(b'PK\x01\x02')
        bad_cd[cd_pos:cd_pos + 4] = b'XXXX'
        responses = [
            _make_response(status_code=202, content=b''),
            _make_response(status_code=200,
                           content=b'<html>challenge</html>',
                           content_type='text/html'),
            _make_response(status_code=200, content=valid_xlsx[:100]),
            _make_response(status_code=200, content=bytes(bad_cd)),
            _make_response(status_code=200, content=valid_xlsx),
        ]
        url = 'https://www.huduser.gov/portal/datasets/il/il22/Section8-FY22.xlsx'
        with mock.patch.object(process.requests, 'get',
                               side_effect=responses) as mock_get:
            resp = process.download_with_retry(url)

        self.assertEqual(mock_get.call_count, 5)
        self.assertEqual(resp.content, valid_xlsx)

    @mock.patch('retry.api.time.sleep')
    def test_download_with_retry_exhausted_includes_diagnostics(
            self, _mock_sleep):
        html = b'<html>error</html>'
        url = 'https://www.huduser.gov/portal/datasets/il/il22/Section8-FY22.xlsx'
        with mock.patch.object(
                process.requests,
                'get',
                return_value=_make_response(status_code=200,
                                            content=html,
                                            content_type='text/html',
                                            content_length=18),
        ) as mock_get:
            with self.assertRaises(ValueError) as ctx:
                process.download_with_retry(url)

        self.assertEqual(mock_get.call_count, 5)
        msg = str(ctx.exception)
        self.assertIn('status=200', msg)
        self.assertIn('content_type=text/html', msg)
        self.assertIn('content_length=18', msg)
        self.assertIn(f'actual_bytes={len(html)}', msg)
        self.assertIn(f'head={html[:16].hex()}', msg)

    @mock.patch('retry.api.time.sleep')
    def test_download_with_retry_validates_xls_magic(self, _mock_sleep):
        valid_xls = b'\xd0\xcf\x11\xe0' + b'\x00' * 32
        url = 'https://www.huduser.gov/portal/datasets/il/il14/Poverty.xls'
        responses = [
            _make_response(status_code=200,
                           content=b'<html>nope</html>',
                           content_type='text/html'),
            _make_response(status_code=200, content=valid_xls),
        ]
        with mock.patch.object(process.requests, 'get',
                               side_effect=responses) as mock_get:
            resp = process.download_with_retry(url)

        self.assertEqual(mock_get.call_count, 2)
        self.assertEqual(resp.content, valid_xls)

    @mock.patch('retry.api.time.sleep')
    def test_download_with_retry_does_not_retry_unexpected_error(
            self, mock_sleep):
        url = 'https://www.huduser.gov/portal/datasets/il/il22/Section8-FY22.xlsx'
        with mock.patch.object(process.requests,
                               'get',
                               side_effect=TypeError('bug')) as mock_get:
            with self.assertRaises(TypeError):
                process.download_with_retry(url)
        self.assertEqual(mock_get.call_count, 1)
        mock_sleep.assert_not_called()

    @mock.patch('retry.api.time.sleep')
    def test_download_file_atomic_and_raises_runtime_error(self, _mock_sleep):
        valid_xlsx = _make_xlsx_bytes([['fips'], ['01001']])
        url = 'https://www.huduser.gov/portal/datasets/il/il22/Section8-FY22.xlsx'
        with tempfile.TemporaryDirectory() as tmpdir:
            with mock.patch.object(process.requests,
                                   'get',
                                   return_value=_make_response(
                                       status_code=200, content=valid_xlsx)):
                process.download_file(url, 'Section8-FY2022.xlsx', tmpdir)
            self.assertEqual(os.listdir(tmpdir), ['Section8-FY2022.xlsx'])
            with open(os.path.join(tmpdir, 'Section8-FY2022.xlsx'), 'rb') as f:
                self.assertEqual(f.read(), valid_xlsx)

        with tempfile.TemporaryDirectory() as tmpdir:
            with mock.patch.object(
                    process.requests,
                    'get',
                    return_value=_make_response(
                        status_code=200,
                        content=b'not-excel')), mock.patch.object(
                            process.logging, 'fatal') as mock_fatal:
                with self.assertRaises(RuntimeError):
                    process.download_file(url, 'Section8-FY2022.xlsx', tmpdir)
            mock_fatal.assert_not_called()
            self.assertEqual(os.listdir(tmpdir), [])


if __name__ == '__main__':
    unittest.main()
