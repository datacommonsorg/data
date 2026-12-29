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
"""Hermetic unit tests for statvar_imports/us_census/gazetteer/download.py."""

import io
import os
import subprocess
import tempfile
import unittest
from unittest import mock
import zipfile

from google.auth import exceptions as gauth_exceptions
import requests

from statvar_imports.us_census.gazetteer import download

_ALL_12_SUFFIXES = (
    'state',
    'counties',
    'cousubs',
    'place',
    'tracts',
    'cbsa',
    'elsd',
    'scsd',
    'unsd',
    'sdadm',
    'zcta',
)


def _build_zip_bytes(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _build_corrupt_zip_bytes(name: str, data: bytes) -> bytes:
    raw = bytearray(_build_zip_bytes({name: data}))
    # Corrupt the last 10 bytes of compressed payload inside the archive
    # before the central directory so ZipFile opens it but testzip() fails.
    cd_offset = raw.find(b'PK\x01\x02')
    if cd_offset > 10:
        raw[cd_offset - 5] ^= 0xFF
    return bytes(raw)


def _make_response(
    status_code: int = 200,
    content: bytes = b'',
    content_type: str = 'text/html; charset=utf-8',
    url: str = 'https://example.test/',
) -> requests.Response:
    resp = requests.Response()
    resp.status_code = status_code
    resp._content = content
    resp.headers['Content-Type'] = content_type
    resp.url = url
    return resp


def _build_year_index_html(year: int, cd_label: str = '120CDs') -> str:
    links = [f'<a href="{year}_Gaz_{cd_label}_national.zip">cd</a>']
    for suffix in _ALL_12_SUFFIXES:
        links.append(f'<a href="{year}_Gaz_{suffix}_national.zip">{suffix}</a>')
    for blocked in (
            'aiannh',
            'aiannhrt',
            'aiannhr',
            'aiannh_hhl',
            'aiannh_ORTL',
            'sldl',
            'sldu',
            'ua',
    ):
        links.append(
            f'<a href="{year}_Gaz_{blocked}_national.zip">{blocked}</a>')
    links.append(f'<a href="{year}_gaz_place_06.txt">state_txt</a>')
    body = '\n'.join(links)
    return (f'<html><head><title>Index of /geo/{year}_Gazetteer</title></head>'
            f'<body>{body}</body></html>')


class DiscoverYearsTest(unittest.TestCase):
    """Tests automatic year folder discovery and soft-404 rejection."""

    def test_discovers_2026_and_future_years_ignoring_older(self):
        root_html = (
            '<html><head><title>Index of /geo/docs/maps-data/data/gazetteer'
            '</title></head><body>'
            '<a href="2024_Gazetteer/">2024_Gazetteer/</a>'
            '<a href="2025_Gazetteer/">2025_Gazetteer/</a>'
            '<a href="2026_Gazetteer/">2026_Gazetteer/</a>'
            '<a href="2027_Gazetteer/">2027_Gazetteer/</a>'
            '<a href="Gaz_counties_national.zip">old</a>'
            '</body></html>').encode('utf-8')
        session = mock.MagicMock(spec=requests.Session)
        session.get.return_value = _make_response(200, root_html)

        years = download.discover_years(session, start_year=2026, max_retries=1)
        self.assertEqual(years, [2026, 2027])

    def test_rejects_soft_404_root_index(self):
        soft_404 = (
            '<html><head><title>U.S. Census Bureau: Page not found</title>'
            '</head><body>Page not found</body></html>').encode('utf-8')
        session = mock.MagicMock(spec=requests.Session)
        session.get.return_value = _make_response(200, soft_404)

        with self.assertRaisesRegex(RuntimeError, 'soft-404'):
            download.discover_years(session, start_year=2026, max_retries=1)


class DiscoverYearZipsTest(unittest.TestCase):
    """Tests dynamic CD pattern, blocklist filtering, and missing categories."""

    def test_selects_12_in_scope_and_skips_blocklist_with_dynamic_cds(self):
        for cd_label in ('120CDs', '121CDs'):
            html = _build_year_index_html(2027,
                                          cd_label=cd_label).encode('utf-8')
            session = mock.MagicMock(spec=requests.Session)
            session.get.return_value = _make_response(200, html)

            selected = download.discover_year_zips(session, 2027, max_retries=1)
            filenames = [name for name, _ in selected]
            self.assertEqual(len(filenames), 12)
            self.assertIn(f'2027_Gaz_{cd_label}_national.zip', filenames)
            for blocked in (
                    'aiannh',
                    'aiannhrt',
                    'aiannhr',
                    'aiannh_hhl',
                    'aiannh_ORTL',
                    'sldl',
                    'sldu',
                    'ua',
            ):
                self.assertNotIn(f'2027_Gaz_{blocked}_national.zip', filenames)

    def test_raises_when_expected_category_missing(self):
        links = [
            f'<a href="2026_Gaz_{s}_national.zip">{s}</a>'
            for s in _ALL_12_SUFFIXES
            if s != 'zcta'
        ]
        links.append('<a href="2026_Gaz_120CDs_national.zip">cd</a>')
        html = ('<html><head><title>Index of /2026_Gazetteer</title></head>'
                f'<body>{"".join(links)}</body></html>').encode('utf-8')
        session = mock.MagicMock(spec=requests.Session)
        session.get.return_value = _make_response(200, html)

        with self.assertRaisesRegex(RuntimeError, 'zcta'):
            download.discover_year_zips(session, 2026, max_retries=1)

    def test_historic_years_expected_categories_and_aiannht_skipped(self):
        cases = [
            (2012, '112CDs', [
                'counties', 'cousubs', 'place', 'tracts', 'elsd', 'scsd',
                'unsd', 'zcta'
            ], 9),
            (2015, '114CDs', [
                'counties', 'cousubs', 'place', 'tracts', 'cbsa', 'elsd',
                'scsd', 'unsd', 'zcta'
            ], 10),
            (2022, '116CDs', [
                'counties', 'cousubs', 'place', 'tracts', 'elsd', 'scsd',
                'unsd', 'sdadm', 'zcta'
            ], 10),
            (2023, '118CDs', [
                'counties', 'cousubs', 'place', 'tracts', 'cbsa', 'elsd',
                'scsd', 'unsd', 'sdadm', 'zcta'
            ], 11),
        ]
        for year, cd_label, suffixes, expected_count in cases:
            links = [f'<a href="{year}_Gaz_{cd_label}_national.zip">cd</a>']
            links.extend(f'<a href="{year}_Gaz_{s}_national.zip">{s}</a>'
                         for s in suffixes)
            links.append(
                f'<a href="{year}_Gaz_aiannht_national.zip">aiannht</a>')
            html = (
                f'<html><head><title>Index of /{year}_Gazetteer</title>'
                f'</head><body>{"".join(links)}</body></html>').encode('utf-8')
            session = mock.MagicMock(spec=requests.Session)
            session.get.return_value = _make_response(200, html)

            selected = download.discover_year_zips(session, year, max_retries=1)
            filenames = [name for name, _ in selected]
            self.assertEqual(len(filenames), expected_count)
            self.assertNotIn(f'{year}_Gaz_aiannht_national.zip', filenames)


class FetchAndZipExtractionTest(unittest.TestCase):
    """Tests HTTP retries/errors, soft-404 ZIPs, corrupt ZIPs, and atomicity."""

    def test_http_404_error_rejected_without_retry(self):
        session = mock.MagicMock(spec=requests.Session)
        session.get.return_value = _make_response(404, b'Not found')

        with self.assertRaises(requests.exceptions.HTTPError):
            download.fetch_url(
                session,
                'https://www2.census.gov/missing',
                max_retries=3,
                backoff_secs=0,
            )
        self.assertEqual(session.get.call_count, 1)

    def test_transient_503_retries_and_succeeds(self):
        session = mock.MagicMock(spec=requests.Session)
        session.get.side_effect = [
            _make_response(503, b'busy'),
            _make_response(200, b'ok'),
        ]
        resp = download.fetch_url(
            session,
            'https://www2.census.gov/retry',
            max_retries=3,
            backoff_secs=0,
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(session.get.call_count, 2)

    def test_soft_404_html_payload_rejected_for_zip(self):
        session = mock.MagicMock(spec=requests.Session)
        session.get.return_value = _make_response(
            200,
            b'<!DOCTYPE html><html><title>Page not found</title></html>',
            content_type='text/html',
        )
        with tempfile.TemporaryDirectory() as tmp_dir:
            with self.assertRaisesRegex(RuntimeError, 'Soft-404 HTML'):
                download.download_and_extract_zip(
                    session,
                    'https://www2.census.gov/2026_Gaz_state_national.zip',
                    dest_dir=tmp_dir,
                    tmp_zip_dir=tmp_dir,
                    max_retries=1,
                )

    def test_corrupt_zip_rejected_and_leaves_no_partial_output(self):
        year_html = _build_year_index_html(2026).encode('utf-8')
        valid_txt = b'USPS\tGEOID\r\nCA\t06\r\n'
        valid_zip = _build_zip_bytes({'2026_Gaz_state_national.txt': valid_txt})
        corrupt_zip = _build_corrupt_zip_bytes('2026_Gaz_zcta_national.txt',
                                               b'GEOID\tALAND\n90210\t12345\n')

        def fake_get(url, timeout=None):
            del timeout
            if url.endswith('2026_Gazetteer/'):
                return _make_response(200, year_html)
            if url.endswith('2026_Gaz_zcta_national.zip'):
                return _make_response(200,
                                      corrupt_zip,
                                      content_type='application/zip')
            return _make_response(200,
                                  valid_zip,
                                  content_type='application/zip')

        session = mock.MagicMock(spec=requests.Session)
        session.get.side_effect = fake_get

        with tempfile.TemporaryDirectory() as out_dir:
            with self.assertRaisesRegex(RuntimeError, 'Corrupt ZIP'):
                download.download_year(
                    session,
                    2026,
                    output_dir=out_dir,
                    max_retries=1,
                    backoff_secs=0,
                )
            self.assertFalse(os.path.exists(os.path.join(out_dir, '2026')))
            self.assertEqual(os.listdir(out_dir), [])

    def test_atomic_year_download_preserves_raw_txt_bytes(self):
        year_html = _build_year_index_html(2026,
                                           cd_label='120CDs').encode('utf-8')
        raw_payloads = {}
        zip_map = {}
        for suffix in (*_ALL_12_SUFFIXES, '120CDs'):
            txt_name = f'2026_Gaz_{suffix}_national.txt'
            txt_bytes = f'GEOID\tALAND\r\n{suffix}_01\t100\r\n'.encode('utf-8')
            raw_payloads[txt_name] = txt_bytes
            zip_map[f'2026_Gaz_{suffix}_national.zip'] = _build_zip_bytes(
                {txt_name: txt_bytes})

        def fake_get(url, timeout=None):
            del timeout
            if url.endswith('2026_Gazetteer/'):
                return _make_response(200, year_html)
            fname = url.rsplit('/', 1)[-1]
            return _make_response(200,
                                  zip_map[fname],
                                  content_type='application/zip')

        session = mock.MagicMock(spec=requests.Session)
        session.get.side_effect = fake_get

        with tempfile.TemporaryDirectory() as out_dir:
            paths = download.download_year(
                session,
                2026,
                output_dir=out_dir,
                max_retries=1,
                backoff_secs=0,
            )
            self.assertEqual(len(paths), 12)
            year_dir = os.path.join(out_dir, '2026')
            self.assertEqual(sorted(os.listdir(year_dir)),
                             sorted(raw_payloads.keys()))
            for txt_name, expected_bytes in raw_payloads.items():
                with open(os.path.join(year_dir, txt_name), 'rb') as fp:
                    self.assertEqual(fp.read(), expected_bytes)


class HistoricalDownloadAndCLITest(unittest.TestCase):
    """Tests GCS historical CSV downloads, fallback, and CLI flags."""

    def test_downloads_historical_csvs_via_fileio(self):
        fake_blobs = {
            'gs://unresolved_mcf/census/computed_area/historic/surface_area.csv':
                b'place,area\ngeoId/06,423970\n',
            'gs://unresolved_mcf/census/computed_area/20260929/surface_area.csv':
                b'place,area\ngeoId/06,423971\n',
        }

        def fake_fileio(path, mode='rb', use_tempfile=False):
            del mode, use_tempfile
            return io.BytesIO(fake_blobs[path])

        with tempfile.TemporaryDirectory() as hist_dir:
            with mock.patch.object(download.file_util,
                                   'FileIO',
                                   side_effect=fake_fileio):
                paths = download.download_historical_files(hist_dir)

            self.assertEqual(
                sorted(os.path.basename(p) for p in paths),
                ['2018_surface_area.csv', '2025_surface_area.csv'],
            )
            with open(os.path.join(hist_dir, '2018_surface_area.csv'),
                      'rb') as fp:
                self.assertEqual(
                    fp.read(),
                    b'place,area\ngeoId/06,423970\n',
                )
            with open(os.path.join(hist_dir, '2025_surface_area.csv'),
                      'rb') as fp:
                self.assertEqual(
                    fp.read(),
                    b'place,area\ngeoId/06,423971\n',
                )

    def test_falls_back_to_gcloud_on_fileio_auth_error(self):

        def _fake_run(cmd, **kwargs):
            kwargs['stdout'].write(b'place,area\ngeoId/01,135767\n')
            return subprocess.CompletedProcess(
                args=cmd,
                returncode=0,
                stdout=None,
                stderr=b'',
            )

        with tempfile.TemporaryDirectory() as hist_dir:
            dest_path = os.path.join(hist_dir, '2018_surface_area.csv')
            with mock.patch.object(
                    download.file_util,
                    'FileIO',
                    side_effect=gauth_exceptions.RefreshError('CAA blocked'),
            ), mock.patch.object(
                    download.subprocess,
                    'run',
                    side_effect=_fake_run,
            ) as mock_run:
                byte_count = download.download_gcs_file_to_local(
                    'gs://unresolved_mcf/census/computed_area/historic/surface_area.csv',
                    dest_path,
                )

            self.assertGreater(byte_count, 0)
            mock_run.assert_called_once()
            with open(dest_path, 'rb') as fp:
                self.assertEqual(fp.read(), b'place,area\ngeoId/01,135767\n')

    def test_cli_years_override_and_nodownload_historical(self):
        args = download.parse_args(
            ['--years=2026,2027', '--download_historical=false'])
        self.assertFalse(args.download_historical)
        with mock.patch.object(download,
                               'download_year',
                               return_value=['/tmp/a.txt']) as mock_year, \
             mock.patch.object(download,
                               'download_historical_files') as mock_hist:
            extracted, historical = download.run(args)

        self.assertEqual(mock_year.call_count, 2)
        self.assertEqual(mock_year.call_args_list[0].args[1], 2026)
        self.assertEqual(mock_year.call_args_list[1].args[1], 2027)
        mock_hist.assert_not_called()
        self.assertEqual(len(extracted), 2)
        self.assertEqual(historical, [])


if __name__ == '__main__':
    unittest.main()
