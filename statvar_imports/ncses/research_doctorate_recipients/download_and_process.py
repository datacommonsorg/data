#!/usr/bin/env python3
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
"""Download and merge NCSES Survey of Earned Doctorates (SED) tables.

NCSES SED data tables publish a rolling 11-year window per edition (for
example, SED 2021 covers 2011-2021 while SED 2025 covers 2015-2025 and drops
2011-2014). Because stat_var_processor.py processes one workbook per gender
without cross-edition merging, this script merges the frozen SED 2021
historical baseline with all dynamically discovered 2023+ SED editions before
stat_var_processor.py runs so historical 2011-2014 records are preserved while
newer editions supply new years and official NSF revisions.
"""

import html.parser
import os
import re
import sys
from urllib.parse import urljoin

from absl import app
from absl import logging
import openpyxl

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_PROJECT_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, '../../..'))
_UTIL_DIR = os.path.join(_PROJECT_ROOT, 'util')
if _UTIL_DIR not in sys.path:
    sys.path.insert(0, _UTIL_DIR)

from download_util import download_file_from_url
from download_util import request_url
from log_util import configure_logging

LANDING_PAGE_URL = 'https://ncses.nsf.gov/surveys/earned-doctorates'
MIN_DYNAMIC_EDITION_YEAR = 2023
HEADER_ROW = 4
DATA_START_ROW = 5
DATA_END_ROW = 41

YEAR_HEADER_PATTERN = re.compile(r'^\s*(\d{4})([a-zA-Z*#].*|\s+.*)?$',
                                 re.DOTALL)
EDITION_LINK_PATTERN = re.compile(r'/surveys/earned-doctorates/(\d{4})\b')
HTML_TITLE_PATTERN = re.compile(r'<title[^>]*>(.*?)</title>',
                                re.IGNORECASE | re.DOTALL)

TABLE_SPECS = (
    {
        'table_id':
            'tab001-009',
        'output_filename':
            'tab001-009.xlsx',
        'baseline_url':
            'https://ncses.nsf.gov/pubs/nsf23300/assets/data-tables/tables/nsf23300-tab001-009.xlsx',
        'title_prefix':
            'male research doctorate recipients, by ethnicity, race, and citizenship status',
        'slug_fallback_pattern':
            re.compile(
                r'/pubs/[^"\'\s]+/assets/data-tables/tables/[^"\'\s]*tab001-009\.xlsx'
            ),
    },
    {
        'table_id':
            'tab001-010',
        'output_filename':
            'tab001-010.xlsx',
        'baseline_url':
            'https://ncses.nsf.gov/pubs/nsf23300/assets/data-tables/tables/nsf23300-tab001-010.xlsx',
        'title_prefix':
            'female research doctorate recipients, by ethnicity, race, and citizenship status',
        'slug_fallback_pattern':
            re.compile(
                r'/pubs/[^"\'\s]+/assets/data-tables/tables/[^"\'\s]*tab001-010\.xlsx'
            ),
    },
)


class _TableLinkParser(html.parser.HTMLParser):
    """Collects table modal titles/slugs and .xlsx links from an edition page."""

    def __init__(self) -> None:
        super().__init__()
        self.modal_entries: list[tuple[str, str, str]] = []
        self.xlsx_links: list[str] = []
        self._current_slug: str | None = None
        self._current_base_url: str = ''
        self._text_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str,
                                                          str | None]]) -> None:
        if tag != 'a':
            return
        attr_map = {k.lower(): (v or '') for k, v in attrs}
        slug = attr_map.get('data-table-modal-slug', '').strip()
        if slug:
            self._current_slug = slug
            self._current_base_url = attr_map.get('data-table-modal-base-url',
                                                  '').strip()
            self._text_parts = []
        href = attr_map.get('href', '').strip()
        if href and href.lower().split('?', 1)[0].endswith('.xlsx'):
            self.xlsx_links.append(href)

    def handle_data(self, data: str) -> None:
        if self._current_slug is not None:
            self._text_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == 'a' and self._current_slug is not None:
            title_text = ' '.join(''.join(self._text_parts).split()).lower()
            self.modal_entries.append(
                (self._current_slug, self._current_base_url, title_text))
            self._current_slug = None
            self._current_base_url = ''
            self._text_parts = []


def fetch_html(url: str, tries: int = 3, delay: int = 5) -> str:
    """Fetches HTML text and rejects empty or soft-404 responses."""
    logging.info('Fetching HTML page (GET): %s', url)
    content = request_url(url, output='text', retries=tries, retry_secs=delay)
    if not content or not isinstance(content, str):
        raise RuntimeError(
            f"Failed to fetch HTML from '{url}': empty response.")
    title_match = HTML_TITLE_PATTERN.search(content)
    if title_match:
        title_text = ' '.join(title_match.group(1).split()).lower()
        if '404' in title_text or 'page not found' in title_text:
            raise RuntimeError(
                f"Soft-404 detected on '{url}' (title: {title_text!r}).")
    return content


def discover_edition_years(
        landing_html: str,
        min_year: int = MIN_DYNAMIC_EDITION_YEAR) -> list[int]:
    """Finds sorted edition years >= min_year from the SED landing page HTML."""
    years = sorted({
        int(match)
        for match in EDITION_LINK_PATTERN.findall(landing_html)
        if int(match) >= min_year
    })
    if not years:
        raise ValueError(
            f'No SED edition links with year >= {min_year} found on landing page.'
        )
    return years


def resolve_table_url(page_html: str, page_url: str, title_prefix: str,
                      fallback_pattern: re.Pattern[str]) -> str:
    """Resolves a table's .xlsx URL by modal title first, then slug regex."""
    parser = _TableLinkParser()
    parser.feed(page_html)
    parser.close()

    normalized_prefix = ' '.join(title_prefix.split()).lower()
    for slug, base_url, title_text in parser.modal_entries:
        if not title_text.startswith(normalized_prefix):
            continue
        expected_filename = f'{slug.lower()}.xlsx'
        for href in parser.xlsx_links:
            path_part = href.split('?', 1)[0].split('#', 1)[0].lower()
            if os.path.basename(path_part) == expected_filename:
                resolved = urljoin(page_url, href)
                logging.info("Matched table '%s' via title/slug %s -> %s",
                             title_prefix, slug, resolved)
                return resolved
        if base_url:
            constructed = (
                f"{base_url.rstrip('/')}/assets/data-tables/tables/{slug}.xlsx")
            resolved = urljoin(page_url, constructed)
            logging.info("Matched table '%s' via modal base URL %s -> %s",
                         title_prefix, slug, resolved)
            return resolved

    logging.warning(
        "Title-based lookup failed for '%s' on '%s'; trying regex fallback.",
        title_prefix, page_url)
    matches = fallback_pattern.findall(page_html)
    if matches:
        resolved = urljoin(page_url, matches[0])
        logging.info("Matched table '%s' via regex fallback -> %s",
                     title_prefix, resolved)
        return resolved

    raise ValueError(
        f"Could not resolve .xlsx URL for '{title_prefix}' on '{page_url}'.")


def download_raw_xlsx(url: str,
                      source_dir: str,
                      tries: int = 3,
                      delay: int = 5) -> str:
    """Downloads a raw .xlsx file atomically into source_dir."""
    os.makedirs(source_dir, exist_ok=True)
    filename = os.path.basename(url.split('?', 1)[0].split('#', 1)[0])
    if not filename.endswith('.xlsx'):
        raise ValueError(f"Expected .xlsx URL, got '{url}'.")

    dest_path = os.path.join(source_dir, filename)
    tmp_path = f'{dest_path}.tmp'
    try:
        logging.info('Downloading XLSX (GET) %s -> %s', url, dest_path)
        result = download_file_from_url(url=url,
                                        output_file=tmp_path,
                                        overwrite=True,
                                        retries=tries,
                                        retry_secs=delay)
        if not result or not os.path.exists(tmp_path):
            raise RuntimeError(f"Failed to download '{url}'.")
        with open(tmp_path, 'rb') as fp:
            magic = fp.read(4)
        if magic != b'PK\x03\x04':
            raise RuntimeError(
                f"Downloaded file from '{url}' is not a valid XLSX archive.")
        os.replace(tmp_path, dest_path)
        return dest_path
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise


def normalize_year_header(raw_value: object) -> int:
    """Normalizes a row-4 year header (e.g. 2015.0 or '2023a') to int."""
    if isinstance(raw_value, bool):
        raise ValueError(f'Invalid boolean year header: {raw_value!r}')
    if isinstance(raw_value, int):
        if 1900 <= raw_value <= 2100:
            return raw_value
        raise ValueError(f'Year header out of range: {raw_value!r}')
    if isinstance(raw_value, float):
        if raw_value.is_integer() and 1900 <= int(raw_value) <= 2100:
            return int(raw_value)
        raise ValueError(f'Invalid float year header: {raw_value!r}')
    if isinstance(raw_value, str):
        match = YEAR_HEADER_PATTERN.match(raw_value)
        if match:
            return int(match.group(1))
    raise ValueError(f'Unrecognized year header value: {raw_value!r}')


def load_workbook_table(
    file_path: str
) -> tuple[str, list[object], object, list[str], list[object], dict[
        int, list[object]]]:
    """Loads header metadata, row 5-41 labels, and year columns from an XLSX."""
    if file_path.lower().endswith('.xls'):
        raise ValueError(
            f'Legacy .xls format is not supported by openpyxl: {file_path}')
    wb = openpyxl.load_workbook(file_path, data_only=True)
    try:
        ws = wb.active
        if ws.max_row < DATA_END_ROW:
            raise ValueError(
                f"Workbook '{file_path}' has {ws.max_row} rows; expected >= {DATA_END_ROW}."
            )
        sheet_title = ws.title
        top_rows = [ws.cell(r, 1).value for r in range(1, HEADER_ROW)]
        col_a_header = ws.cell(HEADER_ROW, 1).value
        raw_labels = [
            ws.cell(r, 1).value for r in range(DATA_START_ROW, DATA_END_ROW + 1)
        ]
        normalized_labels = [
            str(label).strip() if label is not None else ''
            for label in raw_labels
        ]

        year_columns: dict[int, list[object]] = {}
        for col_idx in range(2, ws.max_column + 1):
            raw_year = ws.cell(HEADER_ROW, col_idx).value
            col_values = [
                ws.cell(r, col_idx).value
                for r in range(DATA_START_ROW, DATA_END_ROW + 1)
            ]
            if raw_year is None:
                if any(v is not None for v in col_values):
                    raise ValueError(
                        f"Workbook '{file_path}' column {col_idx} has data without a row-{HEADER_ROW} year header."
                    )
                continue
            year = normalize_year_header(raw_year)
            if year in year_columns:
                raise ValueError(
                    f"Duplicate year column {year} found in '{file_path}'.")
            year_columns[year] = col_values

        if not year_columns:
            raise ValueError(
                f"Workbook '{file_path}' contains no year columns in row {HEADER_ROW}."
            )
        return (sheet_title, top_rows, col_a_header, normalized_labels,
                raw_labels, year_columns)
    finally:
        wb.close()


def merge_workbooks(workbook_paths: list[str], output_path: str) -> list[int]:
    """Merges rolling-window workbooks (oldest to newest) into one XLSX."""
    if not workbook_paths:
        raise ValueError('workbook_paths cannot be empty.')

    baseline_labels: list[str] | None = None
    latest_meta: tuple[str, list[object], object, list[object]] | None = None
    merged_by_year: dict[int, list[object]] = {}

    for path in workbook_paths:
        (sheet_title, top_rows, col_a_header, norm_labels, raw_labels,
         year_columns) = load_workbook_table(path)
        if baseline_labels is None:
            baseline_labels = norm_labels
        elif norm_labels != baseline_labels:
            for offset, (expected,
                         actual) in enumerate(zip(baseline_labels,
                                                  norm_labels)):
                if expected != actual:
                    raise ValueError(
                        f"Schema mismatch in '{path}' at row {DATA_START_ROW + offset}: "
                        f"expected {expected!r}, got {actual!r}.")
            raise ValueError(f"Schema mismatch in '{path}'.")

        latest_meta = (sheet_title, top_rows, col_a_header, raw_labels)
        for year, col_values in year_columns.items():
            merged_by_year[year] = col_values

    sorted_years = sorted(merged_by_year.keys())
    expected_years = list(range(sorted_years[0], sorted_years[-1] + 1))
    if sorted_years != expected_years:
        missing = sorted(set(expected_years) - set(sorted_years))
        raise ValueError(
            f'Merged year columns have gaps: missing {missing} (got {sorted_years}).'
        )

    assert latest_meta is not None
    sheet_title, top_rows, col_a_header, latest_raw_labels = latest_meta

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    stem, ext = os.path.splitext(output_path)
    tmp_path = f'{stem}.tmp{ext}'

    out_wb = openpyxl.Workbook()
    try:
        out_ws = out_wb.active
        out_ws.title = sheet_title
        for row_idx, val in enumerate(top_rows, start=1):
            out_ws.cell(row_idx, 1, val)

        out_ws.cell(HEADER_ROW, 1, col_a_header)
        for col_offset, year in enumerate(sorted_years, start=2):
            out_ws.cell(HEADER_ROW, col_offset, year)

        for row_offset, label in enumerate(latest_raw_labels):
            row_idx = DATA_START_ROW + row_offset
            out_ws.cell(row_idx, 1, label)
            for col_offset, year in enumerate(sorted_years, start=2):
                out_ws.cell(row_idx, col_offset,
                            merged_by_year[year][row_offset])

        out_wb.save(tmp_path)
        os.replace(tmp_path, output_path)
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise
    finally:
        out_wb.close()

    logging.info(
        "Wrote merged workbook '%s' covering years %d-%d (%d columns).",
        output_path, sorted_years[0], sorted_years[-1], len(sorted_years))
    return sorted_years


def run(source_dir: str, input_dir: str) -> dict[str, list[int]]:
    """Discovers, downloads, validates, and merges all SED editions."""
    os.makedirs(source_dir, exist_ok=True)
    os.makedirs(input_dir, exist_ok=True)

    landing_html = fetch_html(LANDING_PAGE_URL)
    edition_years = discover_edition_years(landing_html,
                                           min_year=MIN_DYNAMIC_EDITION_YEAR)
    logging.info('Discovered SED dynamic edition years: %s', edition_years)

    urls_by_table: dict[str, list[str]] = {
        spec['table_id']: [spec['baseline_url']] for spec in TABLE_SPECS
    }

    for year in edition_years:
        edition_url = f"{LANDING_PAGE_URL.rstrip('/')}/{year}"
        edition_html = fetch_html(edition_url)
        for spec in TABLE_SPECS:
            resolved_url = resolve_table_url(edition_html, edition_url,
                                             spec['title_prefix'],
                                             spec['slug_fallback_pattern'])
            table_id = spec['table_id']
            if resolved_url not in urls_by_table[table_id]:
                urls_by_table[table_id].append(resolved_url)

    merged_years_by_table: dict[str, list[int]] = {}
    for spec in TABLE_SPECS:
        table_id = spec['table_id']
        downloaded_paths = [
            download_raw_xlsx(url, source_dir)
            for url in urls_by_table[table_id]
        ]
        output_path = os.path.join(input_dir, spec['output_filename'])
        merged_years_by_table[table_id] = merge_workbooks(
            downloaded_paths, output_path)

    return merged_years_by_table


def main(_argv) -> None:
    configure_logging(enable_cloud_logging=True)
    source_dir = os.path.join(_SCRIPT_DIR, 'source_files')
    input_dir = os.path.join(_SCRIPT_DIR, 'input_files')
    merged_years = run(source_dir=source_dir, input_dir=input_dir)
    logging.info('Completed SED download and merge: %s', merged_years)


if __name__ == '__main__':
    app.run(main)
