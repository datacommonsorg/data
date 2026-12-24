# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the 'License');
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#           https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an 'AS IS' BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Unit tests for NCSES demographics SEH download.py."""

import io
import os
import tempfile
import unittest
from unittest import mock
import zipfile

import openpyxl
import requests

from statvar_imports.ncses.ncses_demographics_seh_import import download


def _make_xlsx_bytes(title: str) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws['A1'] = 'Table'
    ws['A2'] = title
    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


def _make_zip_bytes(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _make_response(status_code: int,
                   text: str = '',
                   content: bytes = b'',
                   url: str = ''):
    resp = mock.MagicMock()
    resp.status_code = status_code
    resp.text = text
    resp.content = content if content else text.encode('utf-8')
    resp.url = url
    return resp


def _survey_html(tables: list[tuple[str, str, str]]) -> str:
    """Builds NCSES-like HTML rows with (slug, title, href)."""
    parts = ['<html><head><title>GSS</title></head><body>']
    for slug, title, href in tables:
        parts.append(f'<div><a data-table-modal-slug="{slug}" href="#">'
                     f'<span>{title}</span></a>'
                     f'<a href="{href}">Download Excel</a></div>')
    parts.append('</body></html>')
    return ''.join(parts)


class DownloadTest(unittest.TestCase):

    def setUp(self):
        super().setUp()
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp_dir.cleanup)
        self.input_dir = os.path.join(self.tmp_dir.name, 'input_files')
        self.source_dir = os.path.join(self.tmp_dir.name, 'source_files')
        self.target_title = (
            'Demographic characteristics of graduate students, postdoctoral '
            'appointees, and doctorate-holding nonfaculty researchers in '
            'science, engineering, and health: 2025')
        self.other_title = (
            'Distribution of graduate students, postdoctoral appointees, and '
            'doctorate-holding nonfaculty researchers across science, '
            'engineering, and health fields: 2025')

    def test_direct_xlsx_discovery_tab002_001(self):
        html = _survey_html([
            ('nsf25317-tab002-001', self.target_title.replace('2025', '2023'),
             '/pubs/nsf25317/assets/data-tables/tables/nsf25317-tab002-001.xlsx'
            ),
        ])
        xlsx_bytes = _make_xlsx_bytes(self.target_title.replace('2025', '2023'))
        session = mock.MagicMock()
        session.get.side_effect = [
            _make_response(200, text=html),
            _make_response(200, content=xlsx_bytes),
        ]

        out = download.download_xlsx_from_ncses_table(
            'https://ncses.nsf.gov/surveys/graduate-students-postdoctorates-s-e/2023#data',
            2023,
            session=session,
            input_dir=self.input_dir,
            source_dir=self.source_dir,
        )
        self.assertEqual(
            out, os.path.join(self.input_dir, 'nsf25317-tab002-001.xlsx'))
        self.assertTrue(os.path.isfile(out))

    def test_direct_xlsx_discovery_renumbered_tab002_005_and_future(self):
        for year, slug in [(2025, 'nsf27303-tab002-005'),
                           (2027, 'nsf29999-tab002-009')]:
            html = _survey_html([
                ('nsf27303-tab002-001', self.other_title,
                 '/pubs/nsf27303/assets/data-tables/tables/nsf27303-tab002-001.xlsx'
                ),
                (slug, self.target_title.replace('2025', str(year)),
                 f'/pubs/nsf/assets/data-tables/tables/{slug}.xlsx'),
            ])
            xlsx_bytes = _make_xlsx_bytes(
                self.target_title.replace('2025', str(year)))
            session = mock.MagicMock()
            session.get.side_effect = [
                _make_response(200, text=html),
                _make_response(200, content=xlsx_bytes),
            ]
            out = download.download_xlsx_from_ncses_table(
                f'https://ncses.nsf.gov/surveys/graduate-students-postdoctorates-s-e/{year}#data',
                year,
                session=session,
                input_dir=self.input_dir,
                source_dir=self.source_dir,
            )
            self.assertEqual(out, os.path.join(self.input_dir, f'{slug}.xlsx'))

    def test_zip_fallback_matches_sheet_title(self):
        html = ('<html><body>'
                '<a data-table-modal-slug="nsf27303-tab002-005" href="#">'
                '<span>Table 2-5</span></a>'
                '<a href="/pubs/nsf27303/assets/data-tables/'
                'nsf27303-data-tables-tables-excels.zip">All Excel</a>'
                '</body></html>')
        zip_bytes = _make_zip_bytes({
            '__MACOSX/._nsf27303-tab002-005.xlsx':
                b'not-an-xlsx',
            'tables/._nsf27303-tab002-005.xlsx':
                b'not-an-xlsx',
            'tables/nsf27303-tab002-001.xlsx':
                _make_xlsx_bytes(self.other_title),
            'tables/nsf27303-tab002-005.xlsx':
                _make_xlsx_bytes(self.target_title),
        })
        session = mock.MagicMock()
        session.get.side_effect = [
            _make_response(200, text=html),
            _make_response(200, content=zip_bytes),
        ]

        out = download.download_xlsx_from_ncses_table(
            'https://ncses.nsf.gov/surveys/graduate-students-postdoctorates-s-e/2025#data',
            2025,
            session=session,
            input_dir=self.input_dir,
            source_dir=self.source_dir,
        )
        self.assertEqual(
            out, os.path.join(self.input_dir, 'nsf27303-tab002-005.xlsx'))
        self.assertTrue(os.path.isfile(out))
        self.assertFalse(
            os.path.exists(
                os.path.join(self.input_dir, 'nsf27303-tab002-001.xlsx')))

    def test_404_and_soft_404_return_none(self):
        session = mock.MagicMock()
        session.get.side_effect = [
            _make_response(404),
            _make_response(200,
                           text='<html><title>Page not found</title></html>'),
            _make_response(200,
                           text='<html><title>GSS 2025</title></html>',
                           url='https://example.org/surveys/gss/2025'),
        ]
        self.assertIsNone(
            download.download_xlsx_from_ncses_table(
                'https://example.org/2026',
                2026,
                session=session,
                input_dir=self.input_dir,
                source_dir=self.source_dir,
            ))
        self.assertIsNone(
            download.download_xlsx_from_ncses_table(
                'https://example.org/2027',
                2027,
                session=session,
                input_dir=self.input_dir,
                source_dir=self.source_dir,
            ))
        self.assertIsNone(
            download.download_xlsx_from_ncses_table(
                'https://example.org/surveys/gss/2028#data',
                2028,
                session=session,
                input_dir=self.input_dir,
                source_dir=self.source_dir,
            ))

    def test_live_page_with_unrecognized_markup_raises(self):
        html = ('<html><head><title>GSS 2026</title></head>'
                '<body><h1>GSS 2026</h1><p>Redesigned page</p></body></html>')
        session = mock.MagicMock()
        session.get.return_value = _make_response(
            200, text=html, url='https://example.org/surveys/gss/2026')
        with self.assertRaisesRegex(RuntimeError,
                                    'were not found on live page'):
            download.download_xlsx_from_ncses_table(
                'https://example.org/surveys/gss/2026#data',
                2026,
                session=session,
                input_dir=self.input_dir,
                source_dir=self.source_dir,
            )

    def test_ambiguous_title_raises(self):
        html = _survey_html([
            ('tab1', self.target_title, '/pubs/a/tab1.xlsx'),
            ('tab2', self.target_title, '/pubs/a/tab2.xlsx'),
        ])
        session = mock.MagicMock()
        session.get.return_value = _make_response(200, text=html)
        with self.assertRaises(RuntimeError):
            download.download_xlsx_from_ncses_table(
                'https://example.org/2025',
                2025,
                session=session,
                input_dir=self.input_dir,
                source_dir=self.source_dir,
            )

    def test_live_page_missing_target_table_raises(self):
        html = _survey_html([
            ('nsf27303-tab002-001', self.other_title,
             '/pubs/nsf27303/assets/data-tables/tables/nsf27303-tab002-001.xlsx'
            ),
        ])
        session = mock.MagicMock()
        session.get.return_value = _make_response(200, text=html)
        with self.assertRaises(RuntimeError):
            download.download_xlsx_from_ncses_table(
                'https://example.org/2025',
                2025,
                session=session,
                input_dir=self.input_dir,
                source_dir=self.source_dir,
            )

    def test_invalid_workbook_title_raises(self):
        html = _survey_html([
            ('nsf27303-tab002-005', self.target_title,
             '/pubs/nsf27303/assets/data-tables/tables/nsf27303-tab002-005.xlsx'
            ),
        ])
        wrong_xlsx = _make_xlsx_bytes(self.other_title)
        session = mock.MagicMock()
        session.get.side_effect = [
            _make_response(200, text=html),
            _make_response(200, content=wrong_xlsx),
        ]
        with self.assertRaises(RuntimeError):
            download.download_xlsx_from_ncses_table(
                'https://example.org/2025',
                2025,
                session=session,
                input_dir=self.input_dir,
                source_dir=self.source_dir,
            )

    def test_download_all_years_cleans_stale_files_and_fails_on_zero_downloads(
            self):
        os.makedirs(self.input_dir, exist_ok=True)
        stale_file = os.path.join(self.input_dir, 'nsf26307-tab002-001.xlsx')
        with open(stale_file, 'wb') as f:
            f.write(b'stale')

        html_2025 = _survey_html([
            ('nsf27303-tab002-005', self.target_title,
             '/pubs/nsf27303/assets/data-tables/tables/nsf27303-tab002-005.xlsx'
            ),
        ])
        xlsx_2025 = _make_xlsx_bytes(self.target_title)
        session = mock.MagicMock()
        session.get.side_effect = [
            _make_response(200, text=html_2025),
            _make_response(200, content=xlsx_2025),
            _make_response(404),
            _make_response(404),
            _make_response(404),
        ]

        files = download.download_all_years(
            start_year=2025,
            failure_threshold=3,
            input_dir=self.input_dir,
            source_dir=self.source_dir,
            session=session,
        )
        self.assertEqual(
            files, [os.path.join(self.input_dir, 'nsf27303-tab002-005.xlsx')])
        self.assertFalse(os.path.exists(stale_file))

        empty_session = mock.MagicMock()
        empty_session.get.return_value = _make_response(404)
        with self.assertRaises(RuntimeError):
            download.download_all_years(
                start_year=2026,
                failure_threshold=2,
                input_dir=self.input_dir,
                source_dir=self.source_dir,
                session=empty_session,
            )

    def test_legacy_xls_magic_bytes_raises_value_error(self):
        ole2_bytes = b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1fake-xls'
        with self.assertRaisesRegex(ValueError,
                                    'Legacy .xls formats are not supported'):
            download._workbook_matches_target(ole2_bytes)

        html = _survey_html([
            ('nsf27303-tab002-005', self.target_title,
             '/pubs/nsf27303/assets/data-tables/tables/nsf27303-tab002-005.xlsx'
            ),
        ])
        session = mock.MagicMock()
        session.get.side_effect = [
            _make_response(200, text=html),
            _make_response(200, content=ole2_bytes),
        ]
        with self.assertRaises(ValueError):
            download.download_xlsx_from_ncses_table(
                'https://example.org/2025',
                2025,
                session=session,
                input_dir=self.input_dir,
                source_dir=self.source_dir,
            )
        self.assertFalse(
            os.path.exists(
                os.path.join(self.input_dir, 'nsf27303-tab002-005.xlsx')))

    @mock.patch.object(download.time, 'sleep')
    def test_request_with_retry_succeeds_after_transient_errors(
            self, mock_sleep):
        resp_503 = _make_response(503)
        resp_200 = _make_response(200, text='ok')
        session = mock.MagicMock()
        session.get.side_effect = [
            resp_503,
            requests.exceptions.Timeout('timed out'),
            resp_200,
        ]

        result = download._request_with_retry(session, 'https://example.org/x')
        self.assertIs(result, resp_200)
        self.assertEqual(session.get.call_count, 3)
        resp_503.close.assert_called_once()
        self.assertEqual(mock_sleep.call_args_list, [
            mock.call(download.RETRY_BACKOFF_SECS),
            mock.call(download.RETRY_BACKOFF_SECS * 2),
        ])

    @mock.patch.object(download.time, 'sleep')
    def test_request_with_retry_exhausts_retries_on_connection_error_and_5xx(
            self, mock_sleep):
        conn_session = mock.MagicMock()
        conn_session.get.side_effect = requests.exceptions.ConnectionError(
            'conn reset')
        with self.assertRaises(RuntimeError):
            download._request_with_retry(conn_session, 'https://example.org/c')
        self.assertEqual(conn_session.get.call_count, download.MAX_RETRIES)
        self.assertEqual(mock_sleep.call_count, download.MAX_RETRIES - 1)

        mock_sleep.reset_mock()
        responses = [_make_response(503) for _ in range(download.MAX_RETRIES)]
        status_session = mock.MagicMock()
        status_session.get.side_effect = responses
        result = download._request_with_retry(status_session,
                                              'https://example.org/s')
        self.assertIs(result, responses[-1])
        self.assertEqual(status_session.get.call_count, download.MAX_RETRIES)
        self.assertEqual(mock_sleep.call_count, download.MAX_RETRIES - 1)
        for resp in responses[:-1]:
            resp.close.assert_called_once()
        responses[-1].close.assert_not_called()


if __name__ == '__main__':
    unittest.main()
