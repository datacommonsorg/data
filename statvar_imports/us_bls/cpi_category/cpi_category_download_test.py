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
"""Unit tests for cpi_category_download.py."""

import datetime
import io
import os
import tempfile
import unittest
from unittest import mock
import zipfile

from statvar_imports.us_bls.cpi_category import cpi_category_download as dl


def _make_xlsx_bytes() -> bytes:
    """Returns minimal valid ZIP/XLSX magic-header payload."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as zf:
        zf.writestr('[Content_Types].xml', '<Types/>')
    return buf.getvalue()


def _make_archive_zip_bytes(member_names: list[str]) -> bytes:
    """Builds an in-memory BLS yearly archive ZIP with dummy Excel members."""
    xlsx_bytes = _make_xlsx_bytes()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as zf:
        for name in member_names:
            zf.writestr(name, xlsx_bytes)
    return buf.getvalue()


class _FakeResponse:
    """Minimal fake curl_cffi HTTP response."""

    def __init__(self,
                 status_code: int,
                 content: bytes = b'',
                 content_type: str = 'application/octet-stream'):
        self.status_code = status_code
        self._content = content
        self.headers = {'Content-Type': content_type}
        self.closed = False

    def iter_content(self, chunk_size: int = 8192):
        for i in range(0, len(self._content), chunk_size):
            yield self._content[i:i + chunk_size]

    def close(self):
        self.closed = True


class CpiCategoryDownloadTest(unittest.TestCase):

    def setUp(self):
        super().setUp()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)

    def test_category_and_year_month_helpers(self):
        self.assertEqual(
            dl.get_cpi_category_from_filename('c-cpi-u-202611.xlsx'), 'c-cpi-u')
        self.assertEqual(dl.get_cpi_category_from_filename('CPI-U_201201.xls'),
                         'cpi-u')
        self.assertEqual(dl.get_cpi_category_from_filename('cpi-w-202611.xlsx'),
                         'cpi-w')
        self.assertEqual(
            dl.get_cpi_category_from_filename('historical-cpi-u-202611.xlsx'),
            'other')
        self.assertEqual(dl.get_year_month_from_filename('cpi-u-202611.xlsx'),
                         (2026, 11))
        self.assertEqual(dl.get_year_month_from_filename('CPI-U_201201.xls'),
                         (2012, 1))
        self.assertIsNone(dl.get_year_month_from_filename('readme.txt'))

    def test_download_file_success_and_404_skip(self):
        session = mock.MagicMock()
        xlsx_bytes = _make_xlsx_bytes()
        resp_ok = _FakeResponse(200, xlsx_bytes, 'application/vnd.ms-excel')
        resp_404 = _FakeResponse(404, b'Not Found', 'text/html')
        session.get.side_effect = [resp_ok, resp_404]

        dest_ok = os.path.join(self.tmpdir.name, 'cpi-u-202611.xlsx')
        dest_404 = os.path.join(self.tmpdir.name, 'cpi-u-202612.xlsx')

        self.assertTrue(
            dl.download_file(
                'https://www.bls.gov/cpi/tables/supplemental-files/cpi-u-202611.xlsx',
                dest_ok,
                session=session,
                retry_delay=0,
            ))
        self.assertTrue(resp_ok.closed)
        self.assertTrue(os.path.exists(dest_ok))
        with open(dest_ok, 'rb') as f:
            self.assertEqual(f.read(), xlsx_bytes)

        self.assertFalse(
            dl.download_file(
                'https://www.bls.gov/cpi/tables/supplemental-files/cpi-u-202612.xlsx',
                dest_404,
                session=session,
                retry_delay=0,
            ))
        self.assertTrue(resp_404.closed)
        self.assertFalse(os.path.exists(dest_404))

    def test_download_file_rejects_soft_404_html_and_raises(self):
        session = mock.MagicMock()
        session.get.return_value = _FakeResponse(
            200, b'<html><body>404 Page Not Found</body></html>', 'text/html')
        dest = os.path.join(self.tmpdir.name, 'bad.xlsx')

        with self.assertRaises(dl.DownloadError):
            dl.download_file(
                'https://www.bls.gov/cpi/tables/supplemental-files/c-cpi-u-202611.xlsx',
                dest,
                session=session,
                max_retries=2,
                retry_delay=0,
            )
        self.assertFalse(os.path.exists(dest))
        self.assertEqual(session.get.call_count, 2)

    def test_download_file_retries_transient_500_then_succeeds(self):
        session = mock.MagicMock()
        session.get.side_effect = [
            _FakeResponse(503, b'Service Unavailable', 'text/plain'),
            _FakeResponse(200, _make_xlsx_bytes(), 'application/octet-stream'),
        ]
        dest = os.path.join(self.tmpdir.name, 'cpi-u-202611.xlsx')

        self.assertTrue(
            dl.download_file(
                'https://www.bls.gov/cpi/tables/supplemental-files/cpi-u-202611.xlsx',
                dest,
                session=session,
                max_retries=3,
                retry_delay=0,
            ))
        self.assertEqual(session.get.call_count, 2)

    def test_unzip_all_months_vs_legacy_mode(self):
        members = [
            'cpi-u-202401.xlsx',
            'cpi-u-202402.xlsx',
            'cpi-u-202411.xlsx',
            'cpi-w-202401.xlsx',
            'cpi-w-202407.xlsx',
            'c-cpi-u-202401.xlsx',
            'c-cpi-u-202402.xlsx',
            'historical-cpi-u-202401.xlsx',
        ]
        zip_bytes = _make_archive_zip_bytes(members)

        # All-months mode keeps every cpi-u, cpi-w, and c-cpi-u month (not historical).
        all_dir = os.path.join(self.tmpdir.name, 'all')
        os.makedirs(all_dir)
        zip_all = os.path.join(all_dir, 'archive-2024.zip')
        with open(zip_all, 'wb') as f:
            f.write(zip_bytes)

        extracted_all = dl.unzip_all_excel_files(
            zip_all,
            all_dir,
            all_dir,
            cpi_u_w_rules={
                'months': [1],
                'latest_year': 2026,
                'latest_month': 11
            },
            c_cpi_u_rules={'start_year': 2021},
            all_months=True,
        )
        self.assertEqual(len(extracted_all), 7)
        self.assertCountEqual(
            os.listdir(os.path.join(all_dir, 'c-cpi-u')),
            ['c-cpi-u-202401.xlsx', 'c-cpi-u-202402.xlsx'],
        )
        self.assertCountEqual(
            os.listdir(os.path.join(all_dir, 'cpi-u')),
            ['cpi-u-202401.xlsx', 'cpi-u-202402.xlsx', 'cpi-u-202411.xlsx'],
        )

        # Legacy mode (used by US_CPI) keeps only Jan for cpi-u/w and even for c-cpi-u.
        leg_dir = os.path.join(self.tmpdir.name, 'legacy')
        os.makedirs(leg_dir)
        zip_leg = os.path.join(leg_dir, 'archive-2024.zip')
        with open(zip_leg, 'wb') as f:
            f.write(zip_bytes)

        extracted_leg = dl.unzip_all_excel_files(
            zip_leg,
            leg_dir,
            leg_dir,
            cpi_u_w_rules={
                'months': [1],
                'latest_year': 2026,
                'latest_month': 11
            },
            c_cpi_u_rules={'start_year': 2021},
            all_months=False,
        )
        self.assertEqual(len(extracted_leg), 3)
        self.assertEqual(os.listdir(os.path.join(leg_dir, 'cpi-u')),
                         ['cpi-u-202401.xlsx'])
        self.assertEqual(os.listdir(os.path.join(leg_dir, 'c-cpi-u')),
                         ['c-cpi-u-202402.xlsx'])

    def test_download_all_months_captures_odd_ccpiu_and_future_year(self):
        xlsx_bytes = _make_xlsx_bytes()
        zip_2026 = _make_archive_zip_bytes([
            'cpi-u-202601.xlsx',
            'cpi-u-202611.xlsx',
            'cpi-w-202601.xlsx',
            'cpi-w-202611.xlsx',
            'c-cpi-u-202611.xlsx',
        ])

        def fake_get(url, **kwargs):
            del kwargs
            if url.endswith('archive-2026.zip'):
                return _FakeResponse(200, zip_2026, 'application/zip')
            if url.endswith('archive-2025.zip'):
                return _FakeResponse(404, b'Not Found', 'text/html')
            # Simulate 2025-10 missing (lapse in appropriations) and 2027-02 not out yet.
            if '202510' in url or '202702' in url:
                return _FakeResponse(404, b'Not Found', 'text/html')
            if any(tag in url for tag in ('202509', '202511', '202701')):
                return _FakeResponse(200, xlsx_bytes,
                                     'application/octet-stream')
            return _FakeResponse(404, b'Not Found', 'text/html')

        session = mock.MagicMock()
        session.get.side_effect = fake_get

        with mock.patch.object(dl, '_START_YEAR_CPI_UW', 2025), \
             mock.patch.object(dl, '_START_YEAR_CCPIU', 2025), \
             mock.patch.object(dl, '_START_MONTH_CCPIU_FIRST_YEAR', 9):
            results = dl.download_all_months(
                self.tmpdir.name,
                today=datetime.date(2027, 2, 5),
                timeout=10,
                session=session,
            )

        # Odd months (2025-09, 2026-11, 2027-01) are all downloaded for c-cpi-u.
        self.assertIn('c-cpi-u-202509.xlsx', results['c-cpi-u'])
        self.assertIn('c-cpi-u-202611.xlsx', results['c-cpi-u'])
        self.assertIn('c-cpi-u-202701.xlsx', results['c-cpi-u'])
        self.assertIn('cpi-u-202701.xlsx', results['cpi-u'])
        self.assertIn('cpi-w-202701.xlsx', results['cpi-w'])

    def test_download_all_months_fails_loudly_when_no_recent_files(self):
        session = mock.MagicMock()
        session.get.return_value = _FakeResponse(404, b'Not Found', 'text/html')

        with mock.patch.object(dl, '_START_YEAR_CPI_UW', 2026), \
             mock.patch.object(dl, '_START_YEAR_CCPIU', 2026), \
             mock.patch.object(dl, '_START_MONTH_CCPIU_FIRST_YEAR', 1):
            with self.assertRaises(dl.DownloadError):
                dl.download_all_months(
                    self.tmpdir.name,
                    today=datetime.date(2026, 12, 18),
                    timeout=10,
                    session=session,
                )

    def test_download_all_months_raises_when_no_valid_year_month_files(self):
        # Pre-populate each category directory with an unparseable filename so
        # directory listing is non-empty while _existing_year_months() is empty.
        for cat in ('cpi-u', 'cpi-w', 'c-cpi-u'):
            cat_dir = os.path.join(self.tmpdir.name, cat)
            os.makedirs(cat_dir, exist_ok=True)
            with open(os.path.join(cat_dir, 'readme.xlsx'), 'wb') as f:
                f.write(_make_xlsx_bytes())

        session = mock.MagicMock()
        session.get.return_value = _FakeResponse(404, b'Not Found', 'text/html')

        with mock.patch.object(dl, '_START_YEAR_CPI_UW', 2026), \
             mock.patch.object(dl, '_START_YEAR_CCPIU', 2026), \
             mock.patch.object(dl, '_START_MONTH_CCPIU_FIRST_YEAR', 1):
            with self.assertRaisesRegex(dl.DownloadError,
                                        'No valid monthly files'):
                dl.download_all_months(
                    self.tmpdir.name,
                    today=datetime.date(2026, 12, 18),
                    timeout=10,
                    session=session,
                )

    def test_download_all_months_fails_when_historical_zip_404_and_no_fallback(
            self):
        zip_2025 = _make_archive_zip_bytes([
            'cpi-u-202501.xlsx',
            'cpi-w-202501.xlsx',
            'c-cpi-u-202501.xlsx',
        ])

        def fake_get(url, **kwargs):
            del kwargs
            if url.endswith('archive-2025.zip'):
                return _FakeResponse(200, zip_2025, 'application/zip')
            return _FakeResponse(404, b'Not Found', 'text/html')

        session = mock.MagicMock()
        session.get.side_effect = fake_get

        with mock.patch.object(dl, '_START_YEAR_CPI_UW', 2024), \
             mock.patch.object(dl, '_START_YEAR_CCPIU', 2024), \
             mock.patch.object(dl, '_START_MONTH_CCPIU_FIRST_YEAR', 1):
            with self.assertRaisesRegex(dl.DownloadError,
                                        'historical year 2024'):
                dl.download_all_months(
                    self.tmpdir.name,
                    today=datetime.date(2026, 2, 5),
                    timeout=10,
                    session=session,
                )

    def test_download_all_months_fails_when_historical_year_missing_category(
            self):
        xlsx_bytes = _make_xlsx_bytes()
        # Archive 2025 contains cpi-u and c-cpi-u, but is missing cpi-w entirely.
        zip_2025 = _make_archive_zip_bytes([
            'cpi-u-202501.xlsx',
            'c-cpi-u-202501.xlsx',
        ])

        def fake_get(url, **kwargs):
            del kwargs
            if url.endswith('archive-2025.zip'):
                return _FakeResponse(200, zip_2025, 'application/zip')
            if '202601' in url:
                return _FakeResponse(200, xlsx_bytes,
                                     'application/octet-stream')
            return _FakeResponse(404, b'Not Found', 'text/html')

        session = mock.MagicMock()
        session.get.side_effect = fake_get

        with mock.patch.object(dl, '_START_YEAR_CPI_UW', 2025), \
             mock.patch.object(dl, '_START_YEAR_CCPIU', 2025), \
             mock.patch.object(dl, '_START_MONTH_CCPIU_FIRST_YEAR', 1):
            with self.assertRaisesRegex(dl.DownloadError,
                                        'cpi-w.*historical year 2025'):
                dl.download_all_months(
                    self.tmpdir.name,
                    today=datetime.date(2026, 2, 5),
                    timeout=10,
                    session=session,
                )

    def test_download_all_months_warns_on_partial_historical_year(self):
        xlsx_bytes = _make_xlsx_bytes()
        members = [
            f'{cat}-2025{m:02d}.xlsx' for cat in ('cpi-u', 'cpi-w', 'c-cpi-u')
            for m in range(1, 13) if m != 10
        ]
        zip_2025 = _make_archive_zip_bytes(members)

        def fake_get(url, **kwargs):
            del kwargs
            if url.endswith('archive-2025.zip'):
                return _FakeResponse(200, zip_2025, 'application/zip')
            if '202601' in url:
                return _FakeResponse(200, xlsx_bytes,
                                     'application/octet-stream')
            return _FakeResponse(404, b'Not Found', 'text/html')

        session = mock.MagicMock()
        session.get.side_effect = fake_get

        with mock.patch.object(dl, '_START_YEAR_CPI_UW', 2025), \
             mock.patch.object(dl, '_START_YEAR_CCPIU', 2025), \
             mock.patch.object(dl, '_START_MONTH_CCPIU_FIRST_YEAR', 1), \
             self.assertLogs(level='WARNING') as logs:
            results = dl.download_all_months(
                self.tmpdir.name,
                today=datetime.date(2026, 2, 5),
                timeout=10,
                session=session,
            )

        self.assertEqual(len(results['cpi-u']), 12)
        self.assertTrue(
            any('11/12 monthly files for 2025' in msg and '[10]' in msg
                for msg in logs.output), logs.output)


if __name__ == '__main__':
    unittest.main()
