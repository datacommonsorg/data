# Copyright 2025 Google LLC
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
"""Downloads NCSES SEH demographics tables across survey years by table title.

Uses requests.Session directly rather than util/download_util.py or
util/download_util_script.py because this import needs:
  1. HTTP status code inspection to distinguish permanent 404 responses on
     unpublished future survey years (clean loop termination) from transient
     5xx/network failures (must fail loudly), whereas request_url returns None
     for both.
  2. Persistent requests.Session connection reuse across survey-year HTML probes
     and file downloads, plus redirect URL inspection via response.url.
  3. Soft-404 HTML detection, workbook sheet-title verification (plus legacy
     .xls rejection) prior to atomic writes, and selective single-member ZIP
     extraction by sheet title when direct XLSX links are absent.
"""

import io
import os
import sys
import time
from urllib.parse import urljoin
from urllib.parse import urlparse
import zipfile

from absl import app
from absl import logging
from bs4 import BeautifulSoup
import openpyxl
import requests

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, '..', '..', '..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from util import log_util
from util import redaction

INPUT_DIR = os.path.join(_SCRIPT_DIR, 'input_files')
SOURCE_DIR = os.path.join(_SCRIPT_DIR, 'source_files')

BASE_SURVEY_URL = (
    'https://ncses.nsf.gov/surveys/graduate-students-postdoctorates-s-e/'
    '{year}#data')
START_YEAR = 2021
FAILURE_THRESHOLD = 3

TARGET_TABLE_TITLE_PREFIX = (
    'demographic characteristics of graduate students, postdoctoral appointees, '
    'and doctorate-holding nonfaculty researchers in science, engineering, and '
    'health')
DESIRED_ZIP_FILENAME = 'data-tables-tables-excels.zip'

REQUEST_TIMEOUT_SECS = 30
MAX_RETRIES = 3
RETRY_BACKOFF_SECS = 2
_TRANSIENT_STATUS_CODES = {408, 429, 500, 502, 503, 504}
_OLE2_MAGIC = b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1'


def _normalize_text(text: str) -> str:
    return ' '.join(str(text).split()).lower()


def _request_with_retry(
    session: requests.Session,
    url: str,
) -> requests.Response:
    """Fetches a URL with retry/backoff for transient HTTP and network errors."""
    safe_url = redaction.redact_url(url)
    last_exc = None
    for attempt in range(MAX_RETRIES):
        try:
            response = session.get(url, timeout=REQUEST_TIMEOUT_SECS)
            status = response.status_code
            if 200 <= status < 300:
                logging.info('HTTP GET %s -> %s', safe_url, status)
                return response
            logging.warning('HTTP GET %s -> %s (attempt %d/%d)', safe_url,
                            status, attempt + 1, MAX_RETRIES)
            if status not in _TRANSIENT_STATUS_CODES:
                return response
            if attempt + 1 == MAX_RETRIES:
                return response
            response.close()
        except (requests.exceptions.Timeout,
                requests.exceptions.ConnectionError) as exc:
            last_exc = exc
            safe_exc = redaction.redact_text(str(exc))
            logging.warning('HTTP GET %s failed (attempt %d/%d): %s', safe_url,
                            attempt + 1, MAX_RETRIES, safe_exc)
            if attempt + 1 == MAX_RETRIES:
                raise RuntimeError(
                    f'Failed to fetch {safe_url} after {MAX_RETRIES} attempts: '
                    f'{safe_exc}') from exc
        time.sleep(RETRY_BACKOFF_SECS * (2**attempt))

    raise RuntimeError(
        f'Failed to fetch {safe_url} after {MAX_RETRIES} attempts'
    ) from last_exc


def _is_soft_404(
    soup: BeautifulSoup,
    requested_url: str = '',
    final_url: str | None = None,
    current_year: int | None = None,
) -> bool:
    """Detects soft-404 and redirected unpublished year pages returned with HTTP 200."""
    for tag_name in ('title', 'h1'):
        tag = soup.find(tag_name)
        if tag is not None:
            text = _normalize_text(tag.get_text(' ', strip=True))
            if 'page not found' in text or '404' in text:
                return True
    if current_year is not None and isinstance(final_url, str) and final_url:
        year_token = str(current_year)
        req_path = urlparse(requested_url).path
        final_path = urlparse(final_url).path
        if year_token in req_path and year_token not in final_path:
            return True
    return False


def _workbook_matches_target(xlsx_bytes: bytes) -> bool:
    """Checks whether the active sheet header contains the target table title."""
    if xlsx_bytes.startswith(_OLE2_MAGIC):
        raise ValueError('Legacy .xls formats are not supported by openpyxl.')
    wb = None
    try:
        wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes),
                                    read_only=True,
                                    data_only=True)
        ws = wb.active
        for idx, row in enumerate(ws.iter_rows(values_only=True)):
            if idx >= 4:
                break
            for cell in row[:2]:
                if cell and TARGET_TABLE_TITLE_PREFIX in _normalize_text(cell):
                    return True
        return False
    finally:
        if wb is not None:
            wb.close()


def _find_target_xlsx_url(soup: BeautifulSoup, page_url: str) -> str | None:
    """Finds the direct XLSX URL on the page by matching the table title."""
    matching_slugs = set()
    for tag in soup.find_all(attrs={'data-table-modal-slug': True}):
        title_text = _normalize_text(tag.get_text(' ', strip=True))
        if title_text.startswith(TARGET_TABLE_TITLE_PREFIX):
            slug = tag.get('data-table-modal-slug', '').strip()
            if slug:
                matching_slugs.add(slug)

    if len(matching_slugs) > 1:
        raise RuntimeError(f'Ambiguous table title match on {page_url}: '
                           f'{sorted(matching_slugs)}')

    if not matching_slugs:
        return None

    slug = next(iter(matching_slugs))
    suffix = f'{slug}.xlsx'.lower()
    for link in soup.find_all('a', href=True):
        href = link.get('href', '').strip()
        href_path = urlparse(href).path.lower()
        if href_path.endswith('/' +
                              suffix) or os.path.basename(href_path) == suffix:
            return urljoin(page_url, href)
    return None


def _write_bytes_atomically(dest_path: str, content: bytes) -> None:
    """Writes bytes to dest_path atomically using a temporary file."""
    parent = os.path.dirname(dest_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp_path = f'{dest_path}.tmp'
    try:
        with open(tmp_path, 'wb') as f:
            f.write(content)
        os.replace(tmp_path, dest_path)
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


def _find_zip_url(soup: BeautifulSoup, page_url: str) -> str | None:
    """Finds the Excel tables ZIP link on a survey page."""
    matching_links = []
    for link in soup.find_all('a', href=True):
        href = link.get('href', '').strip()
        href_path = urlparse(href).path.lower()
        if (DESIRED_ZIP_FILENAME.lower() in href_path and
                href_path.endswith('.zip')):
            matching_links.append(href)
            if os.path.basename(href_path) == DESIRED_ZIP_FILENAME.lower():
                return urljoin(page_url, href)
    if len(matching_links) == 1:
        return urljoin(page_url, matching_links[0])
    return None


def _download_and_extract_from_zip(
    session: requests.Session,
    soup: BeautifulSoup,
    page_url: str,
    current_year: int,
    source_dir: str,
    input_dir: str,
) -> str:
    """Downloads the survey ZIP archive and extracts the target XLSX by title."""
    zip_url = _find_zip_url(soup, page_url)
    if not zip_url:
        raise RuntimeError(
            f'Target table {TARGET_TABLE_TITLE_PREFIX!r} and ZIP '
            f'{DESIRED_ZIP_FILENAME!r} were not found on live page {page_url}.')

    zip_response = _request_with_retry(session, zip_url)
    if not (200 <= zip_response.status_code < 300):
        raise RuntimeError(
            f'Failed to download ZIP {zip_url}: HTTP {zip_response.status_code}'
        )

    zip_filepath = os.path.join(source_dir,
                                f'{current_year}_{DESIRED_ZIP_FILENAME}')
    _write_bytes_atomically(zip_filepath, zip_response.content)
    logging.info('Saved ZIP archive to %s', zip_filepath)

    if not zipfile.is_zipfile(zip_filepath):
        raise RuntimeError(
            f'Downloaded file is not a valid ZIP: {zip_filepath}')

    matches = []
    with zipfile.ZipFile(zip_filepath, 'r') as zip_ref:
        xlsx_members = sorted(
            (m for m in zip_ref.infolist()
             if not m.is_dir() and m.filename.lower().endswith('.xlsx') and
             not os.path.basename(m.filename).startswith('._') and
             '__MACOSX' not in m.filename),
            key=lambda m: os.path.basename(m.filename).lower(),
        )
        for member in xlsx_members:
            member_bytes = zip_ref.read(member)
            try:
                if _workbook_matches_target(member_bytes):
                    matches.append((member, member_bytes))
            except Exception as exc:
                logging.warning('Failed to inspect %r in %s: %s',
                                member.filename, zip_filepath, exc)

    if len(matches) != 1:
        matched_names = [m.filename for m, _ in matches]
        raise RuntimeError(
            f'Expected 1 matching workbook for {TARGET_TABLE_TITLE_PREFIX!r} '
            f'in {zip_filepath}, found {len(matches)}: {matched_names}')

    member, member_bytes = matches[0]
    out_filename = os.path.basename(member.filename)
    out_path = os.path.join(input_dir, out_filename)
    _write_bytes_atomically(out_path, member_bytes)
    logging.info('Extracted %s to %s', out_filename, out_path)
    return out_path


def download_xlsx_from_ncses_table(
    url: str,
    current_year: int,
    session: requests.Session | None = None,
    input_dir: str = INPUT_DIR,
    source_dir: str = SOURCE_DIR,
) -> str | None:
    """Downloads the SEH demographics XLSX for a survey year.

    Returns:
        Path to the saved XLSX file, or None when the year page is unpublished
        (HTTP 404 or soft-404).

    Raises:
        RuntimeError: When a live page fails discovery, download, or title
            verification.
    """
    owns_session = session is None
    active_session = session or requests.Session()
    try:
        page_response = _request_with_retry(active_session, url)
        if page_response.status_code == 404:
            logging.info('Survey year %s returned HTTP 404 (%s).', current_year,
                         url)
            return None
        if not (200 <= page_response.status_code < 300):
            raise RuntimeError(
                f'Unexpected HTTP {page_response.status_code} fetching {url}')

        soup = BeautifulSoup(page_response.text, 'html.parser')
        if _is_soft_404(
                soup,
                requested_url=url,
                final_url=getattr(page_response, 'url', None),
                current_year=current_year,
        ):
            logging.info('Survey year %s returned a soft-404 page (%s).',
                         current_year, url)
            return None

        target_xlsx_url = _find_target_xlsx_url(soup, url)
        if target_xlsx_url:
            xlsx_response = _request_with_retry(active_session, target_xlsx_url)
            if not (200 <= xlsx_response.status_code < 300):
                raise RuntimeError(f'Failed to download {target_xlsx_url}: '
                                   f'HTTP {xlsx_response.status_code}')
            if not _workbook_matches_target(xlsx_response.content):
                raise RuntimeError(
                    f'Downloaded workbook {target_xlsx_url} does not match '
                    f'expected title {TARGET_TABLE_TITLE_PREFIX!r}.')
            out_filename = os.path.basename(urlparse(target_xlsx_url).path)
            out_path = os.path.join(input_dir, out_filename)
            _write_bytes_atomically(out_path, xlsx_response.content)
            logging.info('Saved %s to %s', out_filename, out_path)
            return out_path

        return _download_and_extract_from_zip(
            active_session,
            soup,
            url,
            current_year,
            source_dir,
            input_dir,
        )
    finally:
        if owns_session:
            active_session.close()


def download_all_years(
    start_year: int = START_YEAR,
    failure_threshold: int = FAILURE_THRESHOLD,
    input_dir: str = INPUT_DIR,
    source_dir: str = SOURCE_DIR,
    session: requests.Session | None = None,
) -> list[str]:
    """Downloads all available survey years starting from start_year."""
    owns_session = session is None
    active_session = session or requests.Session()
    downloaded_files: list[str] = []
    consecutive_missing = 0
    year = start_year

    try:
        while consecutive_missing < failure_threshold:
            target_url = BASE_SURVEY_URL.format(year=year)
            logging.info('Checking NCSES GSS survey year %s: %s', year,
                         target_url)
            out_path = download_xlsx_from_ncses_table(
                target_url,
                year,
                session=active_session,
                input_dir=input_dir,
                source_dir=source_dir,
            )
            if out_path is not None:
                downloaded_files.append(out_path)
                consecutive_missing = 0
            else:
                consecutive_missing += 1
            year += 1
    finally:
        if owns_session:
            active_session.close()

    if not downloaded_files:
        raise RuntimeError('No NCSES SEH demographics files were downloaded.')

    expected_basenames = {os.path.basename(p) for p in downloaded_files}
    if os.path.isdir(input_dir):
        for existing_name in os.listdir(input_dir):
            if (existing_name.lower().endswith('.xlsx') and
                    existing_name not in expected_basenames):
                stale_path = os.path.join(input_dir, existing_name)
                os.remove(stale_path)
                logging.info('Removed stale input file: %s', stale_path)

    return downloaded_files


def main(_argv) -> None:
    log_util.configure_logging(enable_cloud_logging=True)
    downloaded = download_all_years()
    log_util.log_struct(
        'INFO',
        'Completed NCSES SEH demographics download.',
        {
            'file_count': len(downloaded),
            'files': [os.path.basename(p) for p in downloaded],
        },
    )


if __name__ == '__main__':
    app.run(main)
