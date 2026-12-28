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
"""Hermetic unit tests for download_statelevel.py."""

import io
import os
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

import requests

_REPO_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), '..', '..', '..', '..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from statvar_imports.us_urban_school.sat_act_participation.state import download_statelevel


def _build_zip(members: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


_XLSX_BYTES = _build_zip({'[Content_Types].xml': b'<Types/>'})
_CSV_BYTES = b'LEA_STATE,LEA_STATE_NAME,TOT_SATACT_M,TOT_SATACT_F\nAL,ALABAMA,10,12\n'
_CRDC_ZIP_BYTES = _build_zip({
    'LEA/Distance Education.csv': b'LEA_STATE\nAL\n',
    'SCH/SAT and ACT.csv': _CSV_BYTES,
})


class _FakeResponse:

    def __init__(self, status_code=200, headers=None, body=b''):
        self.status_code = status_code
        self.headers = headers or {}
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def iter_content(self, chunk_size=1024):
        for i in range(0, len(self._body), chunk_size):
            yield self._body[i:i + chunk_size]


class DownloadStateLevelTest(unittest.TestCase):

    def test_generate_candidate_crdc_cycles(self):
        self.assertEqual(
            download_statelevel.generate_candidate_crdc_cycles(2021, 2024),
            [('2021-22', 2022), ('2022-23', 2023), ('2023-24', 2024),
             ('2024-25', 2025)],
        )
        with self.assertRaisesRegex(ValueError, 'must be >= 2021'):
            download_statelevel.generate_candidate_crdc_cycles(2020, 2024)

    def test_find_sat_act_csv_member(self):
        names = [
            '__MACOSX/SCH/._SAT and ACT.csv', 'SCH/~$SAT and ACT.csv',
            'LEA/SAT and ACT.csv', 'SCH/SAT and ACT.csv'
        ]
        self.assertEqual(download_statelevel.find_sat_act_csv_member(names),
                         'SCH/SAT and ACT.csv')
        self.assertEqual(
            download_statelevel.find_sat_act_csv_member([
                '2025-26/LEA/SAT and ACT.csv',
                '2025-26/SCH/SAT and ACT.csv',
            ]),
            '2025-26/SCH/SAT and ACT.csv',
        )
        self.assertEqual(
            download_statelevel.find_sat_act_csv_member(
                ['CRDC/School/SAT and ACT.csv', 'CRDC/LEA/Other.csv']),
            'CRDC/School/SAT and ACT.csv',
        )
        self.assertEqual(
            download_statelevel.find_sat_act_csv_member(
                ['z/SAT and ACT.csv', 'a/SAT and ACT.csv']),
            'a/SAT and ACT.csv',
        )
        self.assertIsNone(
            download_statelevel.find_sat_act_csv_member(
                ['SCH/Enrollment.csv', 'sat_act/Enrollment.csv']))

    def test_download_legacy_workbooks_success_and_html_rejection(self):
        with tempfile.TemporaryDirectory() as tmp_dir:

            def _write(payload):

                def _fake_dl(_url, **kwargs):
                    with open(kwargs['output_file'], 'wb') as fp:
                        fp.write(payload)
                    return kwargs['output_file']

                return _fake_dl

            src = [('2021', 'https://example.org/2021.xlsx')]
            with mock.patch.object(download_statelevel.download_util,
                                   'download_file_from_url',
                                   side_effect=_write(_XLSX_BYTES)), \
                 mock.patch.object(download_statelevel.log_util, 'log_struct'):
                paths = download_statelevel.download_legacy_workbooks(
                    tmp_dir, sources=src)
            expected = os.path.join(tmp_dir, '2021_sat_act_participation.xlsx')
            self.assertEqual(paths, [expected])
            self.assertTrue(os.path.isfile(expected))
            self.assertFalse(os.path.exists(f'{expected}.tmp'))

            src_bad = [('2018', 'https://example.org/2018.xlsx')]
            with mock.patch.object(
                    download_statelevel.download_util, 'download_file_from_url',
                    side_effect=_write(b'<!DOCTYPE html><html>404</html>')), \
                 mock.patch.object(download_statelevel.log_util, 'log_struct'):
                with self.assertRaisesRegex(RuntimeError, 'HTML/XML'):
                    download_statelevel.download_legacy_workbooks(
                        tmp_dir, sources=src_bad)
            self.assertFalse(
                os.path.exists(
                    os.path.join(tmp_dir, '2018_sat_act_participation.xlsx')))

    def test_stream_crdc_zip_soft_404_and_retry(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            zip_path = os.path.join(tmp_dir, 'test.zip')
            session = mock.Mock(spec=requests.Session)
            session.get.return_value = _FakeResponse(
                206, {'Content-Type': 'text/html; charset=utf-8'})
            with mock.patch.object(download_statelevel.log_util, 'log_struct'):
                self.assertIsNone(
                    download_statelevel._stream_crdc_zip(
                        session, 'https://example.org/2025-26.zip', '2025-26',
                        zip_path))

            session.get.side_effect = [
                _FakeResponse(503, {}),
                _FakeResponse(200, {'Content-Type': 'application/zip'},
                              _CRDC_ZIP_BYTES),
            ]
            with mock.patch.object(download_statelevel.time, 'sleep') as sleep, \
                 mock.patch.object(download_statelevel.log_util, 'log_struct'):
                size = download_statelevel._stream_crdc_zip(
                    session,
                    'https://example.org/2023-24.zip',
                    '2023-24',
                    zip_path,
                    retries=3,
                    retry_base_secs=1)
            self.assertEqual(size, len(_CRDC_ZIP_BYTES))
            sleep.assert_called_once_with(1)

            session.get.side_effect = [_FakeResponse(403, {})]
            with mock.patch.object(download_statelevel.time, 'sleep') as sleep, \
                 mock.patch.object(download_statelevel.log_util,
                                   'log_struct') as mock_log:
                with self.assertRaisesRegex(
                        download_statelevel._PermanentHttpError,
                        'Permanent HTTP 403'):
                    download_statelevel._stream_crdc_zip(
                        session,
                        'https://example.org/2023-24.zip',
                        '2023-24',
                        zip_path,
                        retries=3,
                        retry_base_secs=1)
            sleep.assert_not_called()
            mock_log.assert_called_once()
            self.assertEqual(mock_log.call_args.args[0], 'ERROR')
            self.assertEqual(mock_log.call_args.args[2]['http_status'], 403)
            self.assertEqual(mock_log.call_args.args[2]['status'], 'failed')

            session.get.side_effect = [
                _FakeResponse(503, {}),
                _FakeResponse(503, {}),
            ]
            with mock.patch.object(download_statelevel.time, 'sleep'), \
                 mock.patch.object(download_statelevel.log_util,
                                   'log_struct') as mock_log:
                with self.assertRaisesRegex(RuntimeError, 'Failed downloading'):
                    download_statelevel._stream_crdc_zip(
                        session,
                        'https://example.org/2023-24.zip',
                        '2023-24',
                        zip_path,
                        retries=2,
                        retry_base_secs=1)
            mock_log.assert_called_once()
            self.assertEqual(mock_log.call_args.args[2]['http_status'], 503)
            self.assertEqual(mock_log.call_args.args[2]['status'], 'failed')

    def test_download_crdc_sat_act_csvs_discovers_and_enforces_required(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            stale_csv = os.path.join(tmp_dir, '2099_crdc_sat_act_school.csv')
            with open(stale_csv, 'w', encoding='utf-8') as fp:
                fp.write('stale\n')
            session = mock.Mock(spec=requests.Session)
            session.get.side_effect = lambda url, **_kw: (_FakeResponse(
                200, {'Content-Type': 'application/zip'}, _CRDC_ZIP_BYTES) if (
                    '2021-22' in url or '2023-24' in url) else _FakeResponse(
                        206, {'Content-Type': 'text/html'}))
            with mock.patch.object(download_statelevel.log_util, 'log_struct'):
                paths = download_statelevel.download_crdc_sat_act_csvs(
                    tmp_dir,
                    start_year=2021,
                    max_start_year=2025,
                    required_school_years=('2021-22', '2023-24'),
                    session=session)
            self.assertFalse(os.path.exists(stale_csv))
            self.assertEqual([os.path.basename(p) for p in paths], [
                '2022_crdc_sat_act_school.csv',
                '2024_crdc_sat_act_school.csv',
            ])
            for path in paths:
                with open(path, 'rb') as fp:
                    self.assertEqual(fp.read(), _CSV_BYTES)
            self.assertEqual(
                [f for f in os.listdir(tmp_dir) if f.endswith('.zip')], [])

            session.get.side_effect = None
            session.get.return_value = _FakeResponse(
                206, {'Content-Type': 'text/html'})
            with mock.patch.object(download_statelevel.log_util, 'log_struct'):
                with self.assertRaisesRegex(RuntimeError,
                                            'Required CRDC cycle 2021-22'):
                    download_statelevel.download_crdc_sat_act_csvs(
                        tmp_dir,
                        start_year=2021,
                        max_start_year=2024,
                        required_school_years=('2021-22', '2023-24'),
                        session=session)

    def test_extract_sat_act_csv_raises_when_member_missing(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            zip_path = os.path.join(tmp_dir, 'empty.zip')
            with open(zip_path, 'wb') as fp:
                fp.write(_build_zip({'SCH/Enrollment.csv': b'LEA_STATE\n'}))
            with self.assertRaisesRegex(RuntimeError, 'No SAT/ACT CSV'):
                download_statelevel.extract_sat_act_csv(
                    zip_path, os.path.join(tmp_dir, 'out.csv'), '2023-24')


if __name__ == '__main__':
    unittest.main()
