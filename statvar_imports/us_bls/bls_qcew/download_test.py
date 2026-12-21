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
"""Unit tests for statvar_imports.us_bls.bls_qcew.download."""

import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import zipfile

from statvar_imports.us_bls.bls_qcew import download

_SAMPLE_HTML = """<!DOCTYPE html>
<html>
<head><title>QCEW Data Files</title></head>
<body>
<table class="regular" id="cew_naics_data">
  <caption><strong>QCEW NAICS-Based Data Files (1975 - most recent)</strong></caption>
  <thead>
    <tr>
      <th colspan="1">Excel Files</th>
      <th colspan="2">CSVs<br>By Area</th>
      <th colspan="2">CSVs<br>By Industry</th>
      <th colspan="2">CSVs<br>Single Files</th>
      <th colspan="1">CSVs<br>By Size</th>
      <th colspan="1">Legacy<br>Flat Files</th>
    </tr>
    <tr>
      <th>County<br>High-Level</th>
      <th>Quarterly</th><th>Annual<br>Averages</th>
      <th>Quarterly</th><th>Annual<br>Averages</th>
      <th>Quarterly</th><th>Annual<br>Averages</th>
      <th>First<br>Quarter</th>
      <th>All ENB/END</th>
    </tr>
    <tr>
      <th><a href="layout.htm">File Layout</a></th>
      <th><a href="layout.htm">File Layout</a></th>
      <th><a href="layout.htm">File Layout</a></th>
      <th><a href="layout.htm">File Layout</a></th>
      <th><a href="layout.htm">File Layout</a></th>
      <th><a href="layout.htm">File Layout</a></th>
      <th><a href="layout.htm">File Layout</a></th>
      <th><a href="layout.htm">File Layout</a></th>
      <th><a href="layout.htm">File Layout</a></th>
    </tr>
  </thead>
  <tbody>
    <tr>
      <td><a href="https://data.bls.gov/cew/data/files/2027/xls/2027_all_county_high_level.zip">2027</a></td>
      <td><a href="https://data.bls.gov/cew/data/files/2027/csv/2027_qtrly_by_area.zip">2027</a></td>
      <td><a>NA</a></td>
      <td><a href="https://data.bls.gov/cew/data/files/2027/csv/2027_qtrly_by_industry.zip">2027</a></td>
      <td><a>NA</a></td>
      <td><a href="https://data.bls.gov/cew/data/files/2027/csv/2027_qtrly_singlefile.zip">2027</a></td>
      <td><a>NA</a></td>
      <td><a>NA</a></td>
      <td><a>NA</a></td>
    </tr>
    <tr>
      <td><a href="https://data.bls.gov/cew/data/files/2026/xls/2026_all_county_high_level.zip">2026</a></td>
      <td><a href="https://data.bls.gov/cew/data/files/2026/csv/2026_qtrly_by_area.zip">2026</a></td>
      <td><a href="https://data.bls.gov/cew/data/files/2026/csv/2026_annual_by_area.zip">2026</a></td>
      <td><a href="https://data.bls.gov/cew/data/files/2026/csv/2026_qtrly_by_industry.zip">2026</a></td>
      <td><a href="https://data.bls.gov/cew/data/files/2026/csv/2026_annual_by_industry.zip">2026</a></td>
      <td><a href="https://data.bls.gov/cew/data/files/2026/csv/2026_qtrly_singlefile.zip">2026</a></td>
      <td><a href="/cew/data/files/2026/csv/2026_annual_singlefile.zip">2026</a></td>
      <td><a>NA</a></td>
      <td><a>NA</a></td>
    </tr>
    <tr>
      <td><a>2025</a></td><td><a>2025</a></td><td><a>2025</a></td>
      <td><a>2025</a></td><td><a>2025</a></td>
      <td><a href="https://data.bls.gov/cew/data/files/2025/csv/2025_qtrly_singlefile.zip">2025</a></td>
      <td><a href="https://data.bls.gov/cew/data/files/2025/csv/2025_annual_singlefile.zip">2025</a></td>
      <td><a>2025</a></td><td><a>2025</a></td>
    </tr>
  </tbody>
</table>
<table id="cew_sic_data">
  <caption>QCEW SIC-Based Data Files (1975-2000)</caption>
  <thead>
    <tr><th colspan="2">CSVs Single Files</th></tr>
    <tr><th>Quarterly</th><th>Annual Averages</th></tr>
  </thead>
  <tbody>
    <tr>
      <td><a href="https://data.bls.gov/cew/data/files/2000/sic/csv/sic_2000_qtrly_singlefile.zip">2000</a></td>
      <td><a href="https://data.bls.gov/cew/data/files/2000/sic/csv/sic_2000_annual_singlefile.zip">2000</a></td>
    </tr>
  </tbody>
</table>
</body>
</html>
"""

_ONLY_2026_QTRLY_HTML = """
<table id="cew_naics_data">
  <thead>
    <tr><th colspan="2">CSVs<br>Single Files</th></tr>
    <tr><th>Quarterly</th><th>Annual<br>Averages</th></tr>
  </thead>
  <tbody>
    <tr>
      <td><a href="https://data.bls.gov/cew/data/files/2026/csv/2026_qtrly_singlefile.zip">2026</a></td>
      <td><a>NA</a></td>
    </tr>
  </tbody>
</table>
"""


def _write_zip(zip_path: Path, members: dict[str, bytes]) -> None:
    with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zf.writestr(name, data)


class DownloadTest(unittest.TestCase):

    def test_parse_singlefile_links_filters_start_year_and_discovers_future(
            self):
        entries = download.parse_singlefile_links(
            _SAMPLE_HTML,
            page_url='https://www.bls.gov/cew/downloadable-data-files.htm',
            start_year=2026,
        )
        self.assertEqual(
            [(e.year, e.frequency, e.filename, e.url) for e in entries],
            [
                (
                    2026,
                    'annual',
                    '2026_annual_singlefile.zip',
                    'https://www.bls.gov/cew/data/files/2026/csv/'
                    '2026_annual_singlefile.zip',
                ),
                (
                    2026,
                    'quarter',
                    '2026_qtrly_singlefile.zip',
                    'https://data.bls.gov/cew/data/files/2026/csv/'
                    '2026_qtrly_singlefile.zip',
                ),
                (
                    2027,
                    'quarter',
                    '2027_qtrly_singlefile.zip',
                    'https://data.bls.gov/cew/data/files/2027/csv/'
                    '2027_qtrly_singlefile.zip',
                ),
            ],
        )

    def test_parse_singlefile_links_respects_end_year(self):
        entries = download.parse_singlefile_links(_SAMPLE_HTML,
                                                  start_year=2026,
                                                  end_year=2026)
        self.assertEqual({(e.year, e.frequency) for e in entries},
                         {(2026, 'quarter'), (2026, 'annual')})

    def test_parse_singlefile_links_skips_na_annual(self):
        entries = download.parse_singlefile_links(_ONLY_2026_QTRLY_HTML,
                                                  start_year=2026)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].frequency, 'quarter')
        self.assertEqual(entries[0].year, 2026)

    def test_parse_singlefile_links_fallback_caption_and_ignores_sic(self):
        html = _SAMPLE_HTML.replace('id="cew_naics_data"', '')
        entries = download.parse_singlefile_links(html, start_year=1990)
        self.assertTrue(all(e.year >= 2025 for e in entries))

    def test_parse_singlefile_links_rejects_access_denied_page(self):
        denied_html = '<html><head><title>Access Denied</title></head><body>Blocked</body></html>'
        with self.assertRaisesRegex(ValueError, 'access denied'):
            download.parse_singlefile_links(denied_html)

    def test_parse_singlefile_links_rejects_missing_single_files_header(self):
        html = ('<table id="cew_naics_data"><thead>'
                '<tr><th>CSVs By Area</th></tr><tr><th>Quarterly</th></tr>'
                '</thead><tbody></tbody></table>')
        with self.assertRaisesRegex(ValueError, 'CSVs Single Files'):
            download.parse_singlefile_links(html)

    def test_parse_singlefile_links_rejects_invalid_year_range(self):
        with self.assertRaisesRegex(ValueError, 'end_year'):
            download.parse_singlefile_links(_SAMPLE_HTML,
                                            start_year=2027,
                                            end_year=2026)

    def test_parse_singlefile_links_rejects_empty_matches(self):
        with self.assertRaisesRegex(ValueError, 'No published QCEW'):
            download.parse_singlefile_links(_SAMPLE_HTML, start_year=2030)

    def test_parse_singlefile_links_rejects_mismatched_column_frequency(self):
        html = _ONLY_2026_QTRLY_HTML.replace('2026_qtrly_singlefile.zip',
                                             '2026_annual_singlefile.zip')
        with self.assertRaisesRegex(ValueError, 'does not match column'):
            download.parse_singlefile_links(html, start_year=2026)

    def test_extract_singlefile_csv_rejects_zip_slip(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            zip_path = tmp_path / 'bad.zip'
            _write_zip(zip_path, {'../escape.csv': b'area_fips\n01000\n'})
            with self.assertRaisesRegex(ValueError, 'Unsafe archive member'):
                download.extract_singlefile_csv(zip_path, tmp_path / 'out')

    def test_extract_singlefile_csv_rejects_no_csv_and_empty_csv(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            no_csv = tmp_path / 'nocsv.zip'
            _write_zip(no_csv, {'readme.txt': b'hello'})
            with self.assertRaisesRegex(ValueError, 'No CSV member'):
                download.extract_singlefile_csv(no_csv, tmp_path / 'out1')

            empty_csv = tmp_path / 'empty.zip'
            _write_zip(empty_csv, {'2026.q1.singlefile.csv': b''})
            with self.assertRaisesRegex(ValueError, 'is empty'):
                download.extract_singlefile_csv(empty_csv, tmp_path / 'out2')

    def test_extract_singlefile_csv_prefers_singlefile_member(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            zip_path = tmp_path / 'multi.zip'
            _write_zip(
                zip_path, {
                    'notes.csv':
                        b'a,b\n',
                    '2026.q1-q2.singlefile.csv':
                        b'area_fips,year\n01000,2026\n',
                })
            extracted = download.extract_singlefile_csv(zip_path,
                                                        tmp_path / 'out')
            self.assertEqual(extracted.name, '2026.q1-q2.singlefile.csv')
            self.assertIn('01000,2026', extracted.read_text(encoding='utf-8'))

    def test_download_qcew_files_success_and_replaces_stale_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            raw_dir = tmp_path / 'raw_files'
            extract_dir = tmp_path / 'input_files' / 'extracted'
            raw_dir.mkdir(parents=True)
            (raw_dir / 'stale.zip').write_bytes(b'old')
            (extract_dir / 'quarter' / '2026').mkdir(parents=True)
            (extract_dir / 'quarter' / '2026' / 'stale.csv').write_text('old')

            def fake_download(url, output_folder, **kwargs):
                self.assertEqual(kwargs['headers'],
                                 {'User-Agent': 'support@datacommons.org'})
                self.assertFalse(kwargs['unzip'])
                self.assertIsNotNone(kwargs['session'])
                name = os.path.basename(url)
                _write_zip(
                    Path(output_folder) / name,
                    {
                        '2026.q1-q2.singlefile.csv':
                            b'area_fips,year\nUS000,2026\n'
                    },
                )
                return True

            with (
                    mock.patch.object(download.download_util,
                                      'request_url',
                                      return_value=_ONLY_2026_QTRLY_HTML),
                    mock.patch.object(download.download_util_script,
                                      'download_file',
                                      side_effect=fake_download),
            ):
                outputs = download.download_qcew_files(
                    start_year=2026,
                    raw_dir=raw_dir,
                    extract_dir=extract_dir,
                )

            expected_csv = (extract_dir / 'quarter' / '2026' /
                            '2026.q1-q2.singlefile.csv')
            self.assertEqual(outputs, [expected_csv])
            self.assertTrue(expected_csv.is_file())
            self.assertTrue((raw_dir / '2026_qtrly_singlefile.zip').is_file())
            self.assertTrue((raw_dir / 'downloadable-data-files.htm').is_file())
            self.assertFalse((raw_dir / 'stale.zip').exists())
            self.assertFalse(
                (extract_dir / 'quarter' / '2026' / 'stale.csv').exists())

    def test_download_qcew_files_rejects_soft_200_html_and_preserves_prior(
            self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            raw_dir = tmp_path / 'raw_files'
            extract_dir = tmp_path / 'extracted'
            raw_dir.mkdir()
            (raw_dir / 'keep.zip').write_bytes(b'good')

            def fake_html_download(url, output_folder, **kwargs):
                del kwargs
                (Path(output_folder) / os.path.basename(url)
                ).write_bytes(b'<html><body>404 Not Found</body></html>')
                return True

            with (
                    mock.patch.object(download.download_util,
                                      'request_url',
                                      return_value=_ONLY_2026_QTRLY_HTML),
                    mock.patch.object(download.download_util_script,
                                      'download_file',
                                      side_effect=fake_html_download),
            ):
                with self.assertRaisesRegex(RuntimeError, 'not a ZIP archive'):
                    download.download_qcew_files(raw_dir=raw_dir,
                                                 extract_dir=extract_dir)

            self.assertEqual((raw_dir / 'keep.zip').read_bytes(), b'good')
            self.assertFalse(extract_dir.exists())

    def test_download_qcew_files_propagates_download_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            raw_dir = tmp_path / 'raw_files'
            extract_dir = tmp_path / 'extracted'
            with (
                    mock.patch.object(download.download_util,
                                      'request_url',
                                      return_value=_ONLY_2026_QTRLY_HTML),
                    mock.patch.object(download.download_util_script,
                                      'download_file',
                                      return_value=False),
            ):
                with self.assertRaisesRegex(RuntimeError, 'Failed to download'):
                    download.download_qcew_files(raw_dir=raw_dir,
                                                 extract_dir=extract_dir)
            self.assertFalse(raw_dir.exists())
            self.assertFalse(extract_dir.exists())

    def test_download_qcew_files_propagates_landing_page_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            with mock.patch.object(download.download_util,
                                   'request_url',
                                   return_value=None):
                with self.assertRaisesRegex(RuntimeError, 'landing page'):
                    download.download_qcew_files(
                        raw_dir=tmp_path / 'raw',
                        extract_dir=tmp_path / 'extracted',
                    )


if __name__ == '__main__':
    unittest.main()
