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
"""Unit tests for NCSES SED download_and_process.py."""

import os
import re
import sys
import tempfile
import unittest

import openpyxl

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

try:
    from statvar_imports.ncses.research_doctorate_recipients import download_and_process
except ModuleNotFoundError:
    import download_and_process

_SAMPLE_ROW_LABELS = [
    'Male doctorate recipients',
    'U.S. citizen or permanent resident',
    'Temporary visa holder',
    'Unknown citizenship',
    'Hispanic or Latino',
    'U.S. citizen or permanent resident',
    'Temporary visa holder',
    'Unknown citizenship',
    'Not Hispanic or Latino',
    'American Indian or Alaska Native',
    'U.S. citizen or permanent resident',
    'Temporary visa holdera',
    'Unknown citizenship',
    'Asian',
    'U.S. citizen or permanent resident',
    'Temporary visa holder',
    'Unknown citizenship',
    'Black or African American',
    'U.S. citizen or permanent resident',
    'Temporary visa holder',
    'Unknown citizenship',
    'White',
    'U.S. citizen or permanent resident',
    'Temporary visa holder',
    'Unknown citizenship',
    'More than one race',
    'U.S. citizen or permanent resident',
    'Temporary visa holder',
    'Unknown citizenship',
    'Other race or race not reported',
    'U.S. citizen or permanent resident',
    'Temporary visa holder',
    'Unknown citizenship',
    'Ethnicity not reported',
    'U.S. citizen or permanent resident',
    'Temporary visa holder',
    'Unknown citizenship',
]


def _build_sed_workbook(path: str,
                        title: str,
                        year_headers: list[object],
                        year_values: dict[int, list[object]],
                        labels: list[str] | None = None) -> None:
    """Creates a synthetic 41-row SED workbook for testing."""
    row_labels = labels if labels is not None else list(_SAMPLE_ROW_LABELS)
    wb = openpyxl.Workbook()
    try:
        ws = wb.active
        ws.title = 'Table 1–9'
        ws.cell(1, 1, 'Table 1-9')
        ws.cell(2, 1, title)
        ws.cell(3, 1, '(Number)')
        ws.cell(4, 1, 'Ethnicity, race, and citizenship status')
        for idx, hdr in enumerate(year_headers, start=2):
            ws.cell(4, idx, hdr)
        for offset, label in enumerate(row_labels):
            row_idx = 5 + offset
            ws.cell(row_idx, 1, label)
            for col_offset, hdr in enumerate(year_headers, start=2):
                yr = download_and_process.normalize_year_header(hdr)
                ws.cell(row_idx, col_offset, year_values[yr][offset])
        wb.save(path)
    finally:
        wb.close()


class DownloadAndProcessTest(unittest.TestCase):
    """Tests discovery, HTML resolution, year normalization, and merging."""

    def test_discover_edition_years_filters_and_sorts(self) -> None:
        html = """
        <a href="/surveys/earned-doctorates/2021">2021</a>
        <a href="/surveys/earned-doctorates/2022">2022</a>
        <a href="/surveys/earned-doctorates/2025">2025</a>
        <a href="/surveys/earned-doctorates/2023">2023</a>
        <a href="/surveys/earned-doctorates/2024">2024</a>
        <a href="/surveys/earned-doctorates/2025">2025</a>
        """
        self.assertEqual(download_and_process.discover_edition_years(html),
                         [2023, 2024, 2025])

    def test_discover_edition_years_raises_when_empty(self) -> None:
        html = '<a href="/surveys/earned-doctorates/2021">2021</a>'
        with self.assertRaises(ValueError):
            download_and_process.discover_edition_years(html)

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
        url = download_and_process.resolve_table_url(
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
        url = download_and_process.resolve_table_url(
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
            download_and_process.resolve_table_url(
                '<html><body>No tables</body></html>',
                'https://ncses.nsf.gov/surveys/earned-doctorates/2025',
                'female research doctorate recipients',
                fallback_re,
            )

    def test_normalize_year_header(self) -> None:
        self.assertEqual(download_and_process.normalize_year_header(2015.0),
                         2015)
        self.assertEqual(download_and_process.normalize_year_header(2025), 2025)
        self.assertEqual(download_and_process.normalize_year_header('2023a'),
                         2023)
        self.assertEqual(download_and_process.normalize_year_header(' 2024* '),
                         2024)
        for bad in (True, False, None, 'Total', 2025.5):
            with self.assertRaises(ValueError):
                download_and_process.normalize_year_header(bad)

    def test_merge_workbooks_overwrites_revisions_and_keeps_baseline(
            self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            p_2021 = os.path.join(tmpdir, 'nsf23300-tab001-009.xlsx')
            p_2025 = os.path.join(tmpdir, 'nsf26326-tab001-009.xlsx')
            out_path = os.path.join(tmpdir, 'input_files', 'tab001-009.xlsx')

            years_2021 = list(range(2011, 2022))
            vals_2021 = {
                y: [
                    y * 10 + i if i != 11 else 'D'
                    for i in range(len(_SAMPLE_ROW_LABELS))
                ] for y in years_2021
            }
            # Put a stale 2021 value in row 5 that 2025 should overwrite.
            vals_2021[2021][0] = 28082
            _build_sed_workbook(p_2021, 'Title 2011-21', years_2021, vals_2021)

            years_2025 = list(range(2015, 2026))
            headers_2025: list[object] = [
                '2025a' if y == 2025 else float(y) for y in years_2025
            ]
            vals_2025 = {
                y: [
                    y * 100 + i if i != 11 else 'D'
                    for i in range(len(_SAMPLE_ROW_LABELS))
                ] for y in years_2025
            }
            vals_2025[2021][0] = 28043
            vals_2025[2025][0] = 30214
            _build_sed_workbook(p_2025, 'Title 2015-25', headers_2025,
                                vals_2025)

            merged_years = download_and_process.merge_workbooks(
                [p_2021, p_2025], out_path)
            self.assertEqual(merged_years, list(range(2011, 2026)))
            self.assertFalse(
                os.path.exists(
                    os.path.join(tmpdir, 'input_files', 'tab001-009.tmp.xlsx')))

            wb = openpyxl.load_workbook(out_path, data_only=True)
            try:
                ws = wb.active
                self.assertEqual(ws.max_row, 41)
                self.assertEqual(ws.cell(2, 1).value, 'Title 2015-25')
                row4_years = [
                    ws.cell(4, c).value for c in range(2, ws.max_column + 1)
                ]
                self.assertEqual(row4_years, list(range(2011, 2026)))
                # 2011 preserved from baseline, 2021 updated by 2025, 2025 added.
                self.assertEqual(ws.cell(5, 2).value, 20110)
                self.assertEqual(ws.cell(5, 12).value, 28043)
                self.assertEqual(ws.cell(5, 16).value, 30214)
                # Suppressed 'D' cell preserved verbatim.
                self.assertEqual(ws.cell(16, 16).value, 'D')
            finally:
                wb.close()

    def test_merge_workbooks_rejects_schema_mismatch_and_year_gaps(
            self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            p_base = os.path.join(tmpdir, 'base.xlsx')
            p_bad_label = os.path.join(tmpdir, 'bad_label.xlsx')
            p_gap = os.path.join(tmpdir, 'gap.xlsx')
            out_path = os.path.join(tmpdir, 'out.xlsx')

            years_base = list(range(2011, 2022))
            vals_base = {y: [1 for _ in _SAMPLE_ROW_LABELS] for y in years_base}
            _build_sed_workbook(p_base, 'Base', years_base, vals_base)

            bad_labels = list(_SAMPLE_ROW_LABELS)
            bad_labels[3] = 'Renamed citizenship'
            _build_sed_workbook(p_bad_label,
                                'Bad',
                                years_base,
                                vals_base,
                                labels=bad_labels)

            with self.assertRaisesRegex(ValueError, 'row 8'):
                download_and_process.merge_workbooks([p_base, p_bad_label],
                                                     out_path)

            years_gap = list(range(2023, 2026))
            vals_gap = {y: [2 for _ in _SAMPLE_ROW_LABELS] for y in years_gap}
            _build_sed_workbook(p_gap, 'Gap', years_gap, vals_gap)

            with self.assertRaisesRegex(ValueError, '2022'):
                download_and_process.merge_workbooks([p_base, p_gap], out_path)

    def test_load_workbook_table_rejects_legacy_xls(self) -> None:
        for path in ('legacy.xls', 'LEGACY.XLS'):
            with self.assertRaisesRegex(
                    ValueError,
                    'Legacy .xls format is not supported by openpyxl'):
                download_and_process.load_workbook_table(path)


if __name__ == '__main__':
    unittest.main()
