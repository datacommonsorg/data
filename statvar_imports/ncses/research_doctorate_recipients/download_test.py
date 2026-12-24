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
"""Unit tests for NCSES SED download.py."""

import json
import os
import re
import sys
import tempfile
import unittest
from unittest import mock

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, '../../..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from statvar_imports.ncses.research_doctorate_recipients import download


class DownloadTest(unittest.TestCase):
    """Tests SED edition discovery, HTML table URL resolution, and manifest."""

    def test_discover_edition_years_filters_and_sorts(self) -> None:
        html = """
        <a href="/surveys/earned-doctorates/2021">2021</a>
        <a href="/surveys/earned-doctorates/2022">2022</a>
        <a href="/surveys/earned-doctorates/2025">2025</a>
        <a href="/surveys/earned-doctorates/2023">2023</a>
        <a href="/surveys/earned-doctorates/2024">2024</a>
        <a href="/surveys/earned-doctorates/2025">2025</a>
        """
        self.assertEqual(download.discover_edition_years(html),
                         [2023, 2024, 2025])

    def test_discover_edition_years_raises_when_empty(self) -> None:
        html = '<a href="/surveys/earned-doctorates/2021">2021</a>'
        with self.assertRaises(ValueError):
            download.discover_edition_years(html)

    def test_resolve_table_url_title_first_survives_renumbering(self) -> None:
        html = """
        <div>
          <a class="table-title" data-table-modal-base-url="/pubs/nsf28999/"
             data-table-modal-slug="nsf28999-tab002-015" href="#">
            <span>Male research doctorate recipients, by ethnicity, race, and citizenship status: 2018–28</span>
          </a>
          <a href="/pubs/nsf28999/assets/data-tables/tables/nsf28999-tab002-015.xlsx">Excel</a>
        </div>
        """
        url = download.resolve_table_url(
            html,
            'https://ncses.nsf.gov/surveys/earned-doctorates/2028',
            'male research doctorate recipients, by ethnicity, race, and citizenship status',
            re.compile(r'/pubs/[^"\'\s]+tab001-009\.xlsx'),
        )
        self.assertEqual(
            url,
            'https://ncses.nsf.gov/pubs/nsf28999/assets/data-tables/tables/nsf28999-tab002-015.xlsx',
        )

    def test_resolve_table_url_regex_fallback_and_missing_raises(self) -> None:
        html = (
            '<a href="/pubs/nsf26326/assets/data-tables/tables/nsf26326-tab001-010.xlsx">'
            'Excel</a>')
        fallback_re = re.compile(
            r'/pubs/[^"\'\s]+/assets/data-tables/tables/[^"\'\s]*tab001-010\.xlsx'
        )
        url = download.resolve_table_url(
            html,
            'https://ncses.nsf.gov/surveys/earned-doctorates/2025',
            'female research doctorate recipients, by ethnicity, race, and citizenship status',
            fallback_re,
        )
        self.assertEqual(
            url,
            'https://ncses.nsf.gov/pubs/nsf26326/assets/data-tables/tables/nsf26326-tab001-010.xlsx',
        )
        with self.assertRaises(ValueError):
            download.resolve_table_url(
                '<html><body>No tables</body></html>',
                'https://ncses.nsf.gov/surveys/earned-doctorates/2025',
                'female research doctorate recipients',
                fallback_re,
            )

    def test_run_writes_ordered_manifest_atomically(self) -> None:
        landing_html = """
        <a href="/surveys/earned-doctorates/2025">2025</a>
        <a href="/surveys/earned-doctorates/2023">2023</a>
        """
        edition_2023_html = """
        <a href="/pubs/nsf24336/assets/data-tables/tables/nsf24336-tab001-009.xlsx">M</a>
        <a href="/pubs/nsf24336/assets/data-tables/tables/nsf24336-tab001-010.xlsx">F</a>
        """
        edition_2025_html = """
        <a href="/pubs/nsf26326/assets/data-tables/tables/nsf26326-tab001-009.xlsx">M</a>
        <a href="/pubs/nsf26326/assets/data-tables/tables/nsf26326-tab001-010.xlsx">F</a>
        """

        def fake_fetch(url: str) -> str:
            if url == download.LANDING_PAGE_URL:
                return landing_html
            if url.endswith('/2023'):
                return edition_2023_html
            if url.endswith('/2025'):
                return edition_2025_html
            raise AssertionError(f'Unexpected URL: {url}')

        def fake_download(url: str, source_dir: str) -> str:
            path = os.path.join(source_dir, os.path.basename(url))
            with open(path, 'wb') as fp:
                fp.write(b'PK\x03\x04stub')
            return path

        with tempfile.TemporaryDirectory() as tmpdir:
            with mock.patch.object(download,
                                   'fetch_html',
                                   side_effect=fake_fetch), mock.patch.object(
                                       download,
                                       'download_raw_xlsx',
                                       side_effect=fake_download):
                result = download.run(tmpdir)

            expected = {
                'tab001-009': [
                    'nsf23300-tab001-009.xlsx',
                    'nsf24336-tab001-009.xlsx',
                    'nsf26326-tab001-009.xlsx',
                ],
                'tab001-010': [
                    'nsf23300-tab001-010.xlsx',
                    'nsf24336-tab001-010.xlsx',
                    'nsf26326-tab001-010.xlsx',
                ],
            }
            self.assertEqual(result, expected)
            manifest_path = os.path.join(tmpdir, download.MANIFEST_FILENAME)
            self.assertTrue(os.path.isfile(manifest_path))
            self.assertFalse(os.path.exists(f'{manifest_path}.tmp'))
            with open(manifest_path, encoding='utf-8') as fp:
                self.assertEqual(json.load(fp), expected)


if __name__ == '__main__':
    unittest.main()
