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
"""Discover and download raw NCSES Survey of Earned Doctorates (SED) tables.

Fetches the frozen SED 2021 historical baseline workbooks and dynamically
discovers all 2023+ SED edition pages from ncses.nsf.gov, saving raw Excel
files and their chronological download manifest into source_files/ for offline
merging by process.py.
"""

import html.parser
import json
import os
import re
import sys
from urllib.parse import urljoin

from absl import app
from absl import logging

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
MANIFEST_FILENAME = 'download_manifest.json'

EDITION_LINK_PATTERN = re.compile(r'/surveys/earned-doctorates/(\d{4})\b')
HTML_TITLE_PATTERN = re.compile(r'<title[^>]*>(.*?)</title>',
                                re.IGNORECASE | re.DOTALL)

TABLE_SPECS = (
    {
        'table_id':
            'tab001-009',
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


def write_download_manifest(manifest_by_table: dict[str, list[str]],
                            source_dir: str) -> str:
    """Atomically writes ordered edition filenames per table to manifest JSON."""
    os.makedirs(source_dir, exist_ok=True)
    dest_path = os.path.join(source_dir, MANIFEST_FILENAME)
    tmp_path = f'{dest_path}.tmp'
    try:
        with open(tmp_path, 'w', encoding='utf-8') as fp:
            json.dump(manifest_by_table, fp, indent=2, sort_keys=True)
            fp.write('\n')
        os.replace(tmp_path, dest_path)
        logging.info('Wrote download manifest to %s', dest_path)
        return dest_path
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise


def run(source_dir: str) -> dict[str, list[str]]:
    """Discovers and downloads raw SED workbooks and writes manifest."""
    os.makedirs(source_dir, exist_ok=True)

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

    manifest_by_table: dict[str, list[str]] = {}
    for spec in TABLE_SPECS:
        table_id = spec['table_id']
        downloaded_names: list[str] = []
        for url in urls_by_table[table_id]:
            downloaded_path = download_raw_xlsx(url, source_dir)
            downloaded_names.append(os.path.basename(downloaded_path))
        manifest_by_table[table_id] = downloaded_names

    write_download_manifest(manifest_by_table, source_dir)
    return manifest_by_table


def main(_argv) -> None:
    configure_logging(enable_cloud_logging=True)
    source_dir = os.path.join(_SCRIPT_DIR, 'source_files')
    manifest_by_table = run(source_dir=source_dir)
    logging.info('Completed SED download: %s', manifest_by_table)


if __name__ == '__main__':
    app.run(main)
