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


def _build_zip_bytes(members: dict) -> bytes:
    """Builds an in-memory ZIP archive containing {member_path: bytes}."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


_SAMPLE_XLSX_BYTES = _build_zip_bytes({
    '[Content_Types].xml': b'<Types/>',
    'xl/workbook.xml': b'<workbook/>',
})
_SAMPLE_CRDC_CSV_BYTES = (
    b'LEA_STATE,LEA_STATE_NAME,TOT_SATACT_M,TOT_SATACT_F\n'
    b'AL,ALABAMA,10,12\n')
_SAMPLE_CRDC_ZIP_BYTES = _build_zip_bytes({
    'LEA/Distance Education.csv': b'LEA_STATE\nAL\n',
    'SCH/SAT and ACT.csv': _SAMPLE_CRDC_CSV_BYTES,
})


class _FakeResponse:
    """Minimal mock requests.Response supporting context manager & streaming."""

    def __init__(self,
                 status_code: int = 200,
                 headers: dict = None,
                 body: bytes = b''):
        self.status_code = status_code
        self.headers = headers or {}
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        return False

    def iter_content(self, chunk_size: int = 1024):
        for i in range(0, len(self._body), chunk_size):
            yield self._body[i:i + chunk_size]


class DownloadStateLevelTest(unittest.TestCase):

    def test_generate_candidate_crdc_cycles_includes_future_years(self):
        cycles = download_statelevel.generate_candidate_crdc_cycles(
            start_year=2021, max_start_year=2027)
        self.assertEqual(
            cycles,
            [
                ('2021-22', 2022),
                ('2022-23', 2023),
                ('2023-24', 2024),
                ('2024-25', 2025),
                ('2025-26', 2026),
                ('2026-27', 2027),
                ('2027-28', 2028),
            ],
        )

    def test_find_sat_act_csv_member_prefers_school_csv_and_ignores_temp(self):
        names = [
            '__MACOSX/SCH/._SAT and ACT.csv',
            'SCH/~$SAT and ACT.csv',
            'LEA/SAT and ACT.csv',
            'SCH/SAT and ACT.csv',
        ]
        self.assertEqual(
            download_statelevel.find_sat_act_csv_member(names),
            'SCH/SAT and ACT.csv',
        )
        legacy_names = ['CRDC/School/SAT and ACT.csv', 'CRDC/LEA/Other.csv']
        self.assertEqual(
            download_statelevel.find_sat_act_csv_member(legacy_names),
            'CRDC/School/SAT and ACT.csv',
        )
        self.assertIsNone(
            download_statelevel.find_sat_act_csv_member(['SCH/Enrollment.csv']))

    def test_download_legacy_workbooks_success_and_logs(self):
        with tempfile.TemporaryDirectory() as tmp_dir:

            def _fake_dl(_url, **kwargs):
                with open(kwargs['output_file'], 'wb') as fp:
                    fp.write(_SAMPLE_XLSX_BYTES)
                return kwargs['output_file']

            sources = [{'year': '2021', 'url': 'https://example.org/2021.xlsx'}]
            with mock.patch.object(download_statelevel.download_util,
                                   'download_file_from_url',
                                   side_effect=_fake_dl), mock.patch.object(
                                       download_statelevel.log_util,
                                       'log_struct') as mock_log:
                paths = download_statelevel.download_legacy_workbooks(
                    tmp_dir, sources=sources)

            expected = os.path.join(tmp_dir, '2021_sat_act_participation.xlsx')
            self.assertEqual(paths, [expected])
            self.assertTrue(os.path.isfile(expected))
            self.assertFalse(os.path.exists(f'{expected}.tmp'))
            statuses = [c.args[2]['status'] for c in mock_log.call_args_list]
            self.assertEqual(statuses, ['started', 'success'])

    def test_download_legacy_workbooks_rejects_html_soft_404(self):
        with tempfile.TemporaryDirectory() as tmp_dir:

            def _fake_html(_url, **kwargs):
                with open(kwargs['output_file'], 'wb') as fp:
                    fp.write(b'<!DOCTYPE html><html><body>Not found</body>')
                return kwargs['output_file']

            sources = [{'year': '2018', 'url': 'https://example.org/2018.xlsx'}]
            with mock.patch.object(download_statelevel.download_util,
                                   'download_file_from_url',
                                   side_effect=_fake_html), mock.patch.object(
                                       download_statelevel.log_util,
                                       'log_struct'):
                with self.assertRaisesRegex(RuntimeError, 'HTML/XML'):
                    download_statelevel.download_legacy_workbooks(
                        tmp_dir, sources=sources)
            self.assertFalse(
                os.path.exists(
                    os.path.join(tmp_dir, '2018_sat_act_participation.xlsx')))

    def test_probe_crdc_zip_treats_html_206_as_soft_404(self):
        session = mock.Mock(spec=requests.Session)
        session.head.return_value = _FakeResponse(
            status_code=206,
            headers={'Content-Type': 'text/html; charset=utf-8'},
        )
        with mock.patch.object(download_statelevel.log_util, 'log_struct'):
            available = download_statelevel.probe_crdc_zip_available(
                session, 'https://example.org/2025-26-crdc-data.zip', '2025-26')
        self.assertFalse(available)

    def test_probe_crdc_zip_retries_transient_503_then_succeeds(self):
        session = mock.Mock(spec=requests.Session)
        session.head.side_effect = [
            _FakeResponse(status_code=503, headers={}),
            _FakeResponse(
                status_code=200,
                headers={'Content-Type': 'application/x-zip-compressed'},
            ),
        ]
        with mock.patch.object(download_statelevel.time, 'sleep') as mock_sleep, \
             mock.patch.object(download_statelevel.log_util, 'log_struct'):
            available = download_statelevel.probe_crdc_zip_available(
                session,
                'https://example.org/2023-24-crdc-data.zip',
                '2023-24',
                retries=3,
                retry_base_secs=1,
            )
        self.assertTrue(available)
        mock_sleep.assert_called_once_with(1)

    def test_download_crdc_sat_act_csvs_discovers_and_extracts_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            session = mock.Mock(spec=requests.Session)

            def _fake_head(url, **_kwargs):
                if '2021-22' in url or '2023-24' in url:
                    return _FakeResponse(
                        status_code=200,
                        headers={
                            'Content-Type': 'application/x-zip-compressed'
                        },
                    )
                return _FakeResponse(
                    status_code=206,
                    headers={'Content-Type': 'text/html'},
                )

            def _fake_get(url, **_kwargs):
                return _FakeResponse(
                    status_code=200,
                    headers={'Content-Type': 'application/x-zip-compressed'},
                    body=_SAMPLE_CRDC_ZIP_BYTES,
                )

            session.head.side_effect = _fake_head
            session.get.side_effect = _fake_get

            with mock.patch.object(download_statelevel.log_util, 'log_struct'):
                paths = download_statelevel.download_crdc_sat_act_csvs(
                    tmp_dir,
                    start_year=2021,
                    max_start_year=2025,
                    required_school_years=('2021-22', '2023-24'),
                    session=session,
                )

            self.assertEqual(
                [os.path.basename(p) for p in paths],
                [
                    '2022_crdc_sat_act_school.csv',
                    '2024_crdc_sat_act_school.csv',
                ],
            )
            for path in paths:
                with open(path, 'rb') as fp:
                    self.assertEqual(fp.read(), _SAMPLE_CRDC_CSV_BYTES)
            # Temporary ZIP files must be removed after extraction.
            self.assertEqual(
                [f for f in os.listdir(tmp_dir) if f.endswith('.zip')], [])

    def test_download_crdc_sat_act_csvs_raises_when_required_cycle_missing(
            self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            session = mock.Mock(spec=requests.Session)
            session.head.return_value = _FakeResponse(
                status_code=206,
                headers={'Content-Type': 'text/html'},
            )
            with mock.patch.object(download_statelevel.log_util, 'log_struct'):
                with self.assertRaisesRegex(RuntimeError,
                                            'Required CRDC cycle 2021-22'):
                    download_statelevel.download_crdc_sat_act_csvs(
                        tmp_dir,
                        start_year=2021,
                        max_start_year=2024,
                        required_school_years=('2021-22', '2023-24'),
                        session=session,
                    )

    def test_extract_sat_act_csv_raises_when_member_missing(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            zip_path = os.path.join(tmp_dir, 'empty.zip')
            with open(zip_path, 'wb') as fp:
                fp.write(
                    _build_zip_bytes({'SCH/Enrollment.csv': b'LEA_STATE\n'}))
            with self.assertRaisesRegex(RuntimeError, 'No SAT/ACT CSV found'):
                download_statelevel.extract_sat_act_csv_from_zip(
                    zip_path,
                    os.path.join(tmp_dir, '2024_crdc_sat_act_school.csv'),
                    '2023-24',
                )


if __name__ == '__main__':
    unittest.main()
