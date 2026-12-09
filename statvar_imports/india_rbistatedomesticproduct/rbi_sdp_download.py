# Copyright 2025 Google LLC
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
"""Downloads RBI Handbook of Statistics on Indian States SDP tables.

Primary path: scrapes individual Excel (.xls/.xlsx) links under the
"STATE DOMESTIC PRODUCT" section on the RBI Annual Publications page.

Fallback path: when RBI publishes a combined Handbook PDF without individual
Excel links on that page (as introduced with the 2025-26 edition), downloads
the combined PDF unchanged and extracts all STATE DOMESTIC PRODUCT tables into
multi-sheet .xlsx workbooks matching RBI's native layout for
stat_var_processor.py.

How to run:
    python3 rbi_sdp_download.py
"""

from collections.abc import Callable, Sequence
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from typing import Any
from urllib.parse import urljoin
from urllib.parse import urlparse
import zipfile
import zlib

from absl import app
from absl import flags
from absl import logging
from bs4 import BeautifulSoup
import openpyxl
import requests
from requests.adapters import HTTPAdapter

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CONFIG_PATH = os.path.join(SCRIPT_DIR, 'config.json')

REQUEST_TIMEOUT_SECS = 45
MAX_RETRIES = 4
RETRY_BACKOFF_SECS = 2.0
TRANSIENT_STATUS_CODES = (429, 500, 502, 503, 504)
PERMANENT_STATUS_CODES = (404, 410)
BROWSER_DOWNLOAD_TIMEOUT_SECS = 60

XLSX_ZIP_SIGNATURE = b'PK\x03\x04'
XLS_OLE_SIGNATURE = b'\xd0\xcf\x11\xe0'
PDF_SIGNATURE = b'%PDF-'
PDF_EOF_MARKER = b'%%EOF'
IN_PROGRESS_DOWNLOAD_SUFFIXES = ('.crdownload', '.tmp', '.part')

SDP_SECTION_KEYWORD = 'STATE DOMESTIC PRODUCT'
HANDBOOK_TITLE_KEYWORD = 'HANDBOOK OF STATISTICS ON INDIAN STATES'

YEAR_RE = re.compile(r'^\d{4}-\d{2}$')
VAL_RE = re.compile(r'^(?:-|-?\d[\d,]*(?:\.\d+)?)$')
TABLE_HEADER_RE = re.compile(r'^TABLE\s+(\d+)\s*:\s*(.+)$', re.IGNORECASE)
TOC_ENTRY_RE = re.compile(r'^(\d+)\s+.+?\s+(\d{1,4})$')
TOC_START_ONLY_RE = re.compile(r'^(\d+)\s+\S')
TOC_END_PAGE_RE = re.compile(r'(?:^|\s)(\d{1,4})$')
CONTINUATION_SUFFIX_RE = re.compile(r'\s*\((?:Contd\.|Concld\.|Continued)\)',
                                    re.IGNORECASE)
SECTION_HEADING_RE = re.compile(r'^[A-Z][A-Z\s&/-]{4,}$')
TRAILING_CONJUNCTION_RE = re.compile(r'(?:[&,-]|\band)\s*$', re.IGNORECASE)
REQUIRED_XLSX_ZIP_MEMBERS = ('[Content_Types].xml', 'xl/workbook.xml')

FOOTER_PREFIXES = (
    'Note',
    'Source',
    '(Continued)',
    '(Concld.)',
    '-:',
    '- :',
    '*:',
    '#:',
    '@:',
)
TOC_NON_SECTION_WORDS = (
    'TABLE',
    'CONTENTS',
    'TIME PERIOD',
    'FROM',
    'PAGE',
    'TITLE',
)
ROMAN_NUMERALS = ('i', 'ii', 'iii', 'iv', 'v', 'vi', 'vii', 'viii', 'ix', 'x')
SPLIT_X_RATIOS = (0.35, 0.25, 0.45)

DEFAULT_HEADERS = {
    'User-Agent': ('Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 '
                   '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'),
    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
    'Accept-Language': 'en-US,en;q=0.9',
    'Referer': 'https://www.rbi.org.in/',
}


def _define_flags() -> None:
    """Defines command-line flags for the download script."""
    flags.DEFINE_string(
        'config_file',
        DEFAULT_CONFIG_PATH,
        'Path to JSON config file containing base_url and download_dir.',
    )
    flags.DEFINE_string(
        'output_dir',
        '',
        'Optional override for output directory (defaults to download_dir '
        'from config_file resolved relative to this script).',
    )


class PermanentHttpError(RuntimeError):
    """Non-retryable HTTP error (e.g. 404/410) that skips WAF fallbacks."""

    def __init__(self, url: str, status_code: int):
        self.url = url
        self.status_code = status_code
        super().__init__(
            f'HTTP GET {url} failed permanently with status {status_code}')


class UnsupportedExcelFormatError(ValueError):
    """Non-retryable unsupported Excel format (e.g. legacy .xls)."""


def create_retry_session() -> requests.Session:
    """Creates a pooled requests.Session; retries/backoff live in fetch_url."""
    session = requests.Session()
    adapter = HTTPAdapter(max_retries=0, pool_connections=10, pool_maxsize=10)
    session.mount('https://', adapter)
    session.mount('http://', adapter)
    session.headers.update(DEFAULT_HEADERS)
    return session


def fetch_url(
    session: requests.Session,
    url: str,
    retries: int = MAX_RETRIES,
    backoff_secs: float = RETRY_BACKOFF_SECS,
    timeout: int = REQUEST_TIMEOUT_SECS,
) -> requests.Response:
    """Fetches a URL with structured logging and bounded retries.

    Retries transient HTTP statuses (429/5xx) and network exceptions; fails
    immediately on permanent 4xx errors.

    Args:
        session: Reusable requests.Session.
        url: Target URL to GET.
        retries: Maximum number of attempts.
        backoff_secs: Base exponential backoff delay in seconds.
        timeout: Per-request timeout in seconds.

    Returns:
        Successful requests.Response.

    Raises:
        RuntimeError: If the request fails permanently or exhausts retries.
    """
    last_error: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            response = session.get(url, timeout=timeout)
            status_code = response.status_code
            content_len = len(response.content)
            logging.info(
                'HTTP GET %s -> status=%d bytes=%d (attempt %d/%d)',
                url,
                status_code,
                content_len,
                attempt,
                retries,
            )
            if status_code == 200:
                return response
            if status_code in TRANSIENT_STATUS_CODES and attempt < retries:
                delay = backoff_secs * (2**(attempt - 1))
                logging.warning(
                    'Transient HTTP %d for %s; retrying in %.1fs',
                    status_code,
                    url,
                    delay,
                )
                time.sleep(delay)
                continue
            if status_code in PERMANENT_STATUS_CODES:
                raise PermanentHttpError(url, status_code)
            raise RuntimeError(
                f'HTTP GET {url} failed with status {status_code}')
        except requests.exceptions.RequestException as exc:
            last_error = exc
            logging.warning(
                'HTTP GET %s failed on attempt %d/%d: %s',
                url,
                attempt,
                retries,
                exc,
            )
            if attempt < retries:
                time.sleep(backoff_secs * (2**(attempt - 1)))
    raise RuntimeError(
        f'HTTP GET {url} failed after {retries} attempts: {last_error}'
    ) from last_error


def _check_not_soft_404(response: requests.Response, url: str) -> None:
    """Raises RuntimeError if an HTML response looks like a soft 404/error."""
    text_lower = response.text.lower()
    if not response.content.strip():
        raise RuntimeError(f'Empty HTML response received from {url}')
    soup = BeautifulSoup(response.content, 'html.parser')
    title_text = soup.title.get_text(' ',
                                     strip=True).lower() if soup.title else ''
    if any(marker in title_text
           for marker in ('404', 'page not found', 'error', 'unauthorised')):
        raise RuntimeError(
            f'Soft error page returned from {url}: title={title_text!r}')
    if 'page cannot be found' in text_lower and 'handbook' not in text_lower:
        raise RuntimeError(f'Soft 404 body returned from {url}')


def extract_table_number(table_name: str) -> int | None:
    """Extracts the integer table number from a table title."""
    match = re.search(r'Table\s+(\d+)', table_name, re.IGNORECASE)
    return int(match.group(1)) if match else None


def sanitize_filename(name: str) -> str:
    """Normalizes dashes/whitespace and strips filesystem-unsafe characters."""
    normalized = name.replace('\u2013', '-').replace('\u2014', '-')
    cleaned = re.sub(r'[\\/*?:"<>|]', '', normalized)
    return re.sub(r'\s+', ' ', cleaned).strip()


def _write_bytes_atomically(target_path: str, content: bytes) -> None:
    """Writes bytes to target_path atomically via a temp file in the same dir."""
    parent_dir = os.path.dirname(os.path.abspath(target_path))
    os.makedirs(parent_dir, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=parent_dir, suffix='.tmp')
    try:
        with os.fdopen(fd, 'wb') as tmp_file:
            tmp_file.write(content)
        os.replace(tmp_path, target_path)
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


def _publish_xlsx_directory(staged_dir: str, target_dir: str) -> list[str]:
    """Atomically replaces .xlsx files in target_dir with files from staged_dir."""
    staged_files = sorted(
        f for f in os.listdir(staged_dir) if f.lower().endswith('.xlsx'))
    if not staged_files:
        raise RuntimeError(
            f'Refusing to publish empty .xlsx staging directory: {staged_dir}')

    os.makedirs(target_dir, exist_ok=True)
    staged_set = set(staged_files)
    for existing in os.listdir(target_dir):
        if existing.lower().endswith('.xlsx') and existing not in staged_set:
            os.remove(os.path.join(target_dir, existing))

    published = []
    for filename in staged_files:
        src = os.path.join(staged_dir, filename)
        dst = os.path.join(target_dir, filename)
        os.replace(src, dst)
        published.append(dst)
    return published


def _remove_stale_pdfs(download_dir: str,
                       keep_filename: str | None = None) -> None:
    """Removes obsolete *.pdf files in download_dir from prior runs."""
    if not os.path.isdir(download_dir):
        return
    for existing in os.listdir(download_dir):
        if existing.lower().endswith('.pdf') and existing != keep_filename:
            existing_path = os.path.join(download_dir, existing)
            if os.path.isfile(existing_path):
                os.remove(existing_path)


def _is_excel_href(href: str | None) -> bool:
    """Returns True if href URL path ends with .xls or .xlsx."""
    if not href:
        return False
    return urlparse(href).path.lower().endswith(('.xls', '.xlsx'))


def find_sdp_excel_links(soup: BeautifulSoup,
                         base_url: str) -> list[tuple[int | None, str, str]]:
    """Extracts (table_number, table_name, file_url) for SDP Excel links.

    Scans rows immediately following the STATE DOMESTIC PRODUCT tableheader
    until the next section tableheader so future table-number shifts are
    handled automatically. Supports both legacy <a class="link2"> titles and
    plain-text first-<td> titles, and raises RuntimeError if only a partial
    subset of table rows have Excel links.
    """
    section_header = None
    for td in soup.find_all('td', class_='tableheader'):
        if SDP_SECTION_KEYWORD in td.get_text(' ', strip=True).upper():
            section_header = td
            break

    if not section_header:
        return []

    header_row = section_header.find_parent('tr')
    main_table = section_header.find_parent('table')
    if not header_row or not main_table:
        return []

    links: list[tuple[int | None, str, str]] = []
    missing_excel_rows = 0
    in_section = False
    for row in main_table.find_all('tr'):
        if row is header_row:
            in_section = True
            continue
        if not in_section:
            continue
        if row.find('td', class_='tableheader'):
            break

        title_link = row.find('a', class_='link2')
        table_name = ''
        if title_link:
            table_name = title_link.get_text(' ', strip=True)
        else:
            first_td = row.find('td')
            if first_td:
                candidate = first_td.get_text(' ', strip=True)
                if extract_table_number(candidate) is not None:
                    table_name = candidate

        if not table_name:
            continue

        table_number = extract_table_number(table_name)
        xls_link = row.find('a', href=_is_excel_href)
        if not xls_link:
            missing_excel_rows += 1
            continue

        file_url = urljoin(base_url, xls_link['href'])
        links.append((table_number, table_name, file_url))

    if links and missing_excel_rows > 0:
        raise RuntimeError(
            f'Partial Excel links under {SDP_SECTION_KEYWORD}: found '
            f'{len(links)} Excel link(s) with {missing_excel_rows} table '
            f'row(s) missing Excel links; refusing to publish a partial '
            f'table set.')

    return links


def _is_pdf_href(href: str | None) -> bool:
    """Returns True if href URL path ends with .pdf."""
    if not href:
        return False
    return urlparse(href).path.lower().endswith('.pdf')


def find_handbook_pdf_url(soup: BeautifulSoup, base_url: str) -> str | None:
    """Finds the combined Handbook of Statistics on Indian States PDF link."""
    tables = soup.find_all('table', class_='tablebg')
    search_roots = tables if tables else [soup]

    fallback_pdf: str | None = None
    for root in search_roots:
        for row in root.find_all('tr'):
            pdf_link = row.find('a', href=_is_pdf_href)
            if not pdf_link:
                continue
            href = urljoin(base_url, pdf_link['href'])
            row_text = row.get_text(' ', strip=True).upper()
            if 'FOREWORD' in row_text or 'CONTENTS' in row_text:
                continue
            if HANDBOOK_TITLE_KEYWORD in row_text:
                return href
            basename = os.path.basename(urlparse(href).path)
            is_single_table_pdf = (
                extract_table_number(row_text) is not None or
                bool(re.match(r'^\d+T_', basename, re.IGNORECASE)))
            if (fallback_pdf is None and not is_single_table_pdf and
                ('HANDBOOK' in row_text or 'HSIS' in basename.upper())):
                fallback_pdf = href
    return fallback_pdf


def _validate_excel_bytes(content: bytes, url: str) -> None:
    """Verifies downloaded bytes are a valid, complete XLSX (ZIP) workbook."""
    if not content:
        raise RuntimeError(f'Empty Excel file downloaded from {url}')
    if content.startswith(XLS_OLE_SIGNATURE):
        raise UnsupportedExcelFormatError(
            f'Legacy XLS format is not supported by openpyxl: {url}')
    if not content.startswith(XLSX_ZIP_SIGNATURE):
        snippet = content[:80].decode('utf-8', errors='replace')
        raise RuntimeError(
            f'Invalid Excel file signature from {url}: got {snippet!r}')
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            names = set(archive.namelist())
            missing_members = [
                member for member in REQUIRED_XLSX_ZIP_MEMBERS
                if member not in names
            ]
            if missing_members:
                raise RuntimeError(
                    f'ZIP downloaded from {url} is missing required XLSX '
                    f'entries: {missing_members}')
            bad_member = archive.testzip()
    except (zipfile.BadZipFile, zipfile.LargeZipFile, zlib.error, EOFError,
            NotImplementedError, ValueError) as exc:
        raise RuntimeError(
            f'Corrupt or truncated Excel ZIP downloaded from {url}: {exc}'
        ) from exc
    if bad_member is not None:
        raise RuntimeError(
            f'Corrupt Excel ZIP member {bad_member!r} downloaded from {url}')


def _validate_pdf_bytes(content: bytes, url: str) -> None:
    """Verifies downloaded bytes have both PDF header and trailing %%EOF."""
    if not content or not content.startswith(PDF_SIGNATURE):
        snippet = content[:80].decode('utf-8', errors='replace')
        raise RuntimeError(
            f'Invalid PDF file signature from {url}: got {snippet!r}')
    if PDF_EOF_MARKER not in content[-1024:]:
        raise RuntimeError(
            f'Truncated PDF downloaded from {url}: missing trailing %%EOF')


def _fetch_via_curl_cffi(
    url: str,
    referer: str,
    cookies: dict[str, str] | None = None,
    user_agent: str | None = None,
) -> bytes:
    """Fetches binary content using curl_cffi Chrome TLS impersonation."""
    from curl_cffi import requests as cffi_requests

    headers = {'Referer': referer}
    if user_agent:
        headers['User-Agent'] = user_agent
    response = cffi_requests.get(
        url,
        impersonate='chrome',
        headers=headers,
        cookies=cookies,
        timeout=REQUEST_TIMEOUT_SECS,
    )
    logging.info(
        'curl_cffi GET %s -> status=%d bytes=%d',
        url,
        response.status_code,
        len(response.content),
    )
    if response.status_code in PERMANENT_STATUS_CODES:
        raise PermanentHttpError(url, response.status_code)
    if response.status_code != 200:
        raise RuntimeError(
            f'curl_cffi GET {url} failed with status {response.status_code}')
    return response.content


def _is_in_progress_download(filename: str) -> bool:
    """Returns True for hidden Chromium staging files and partial downloads."""
    return filename.startswith('.') or filename.lower().endswith(
        IN_PROGRESS_DOWNLOAD_SUFFIXES)


def _has_in_progress_download(download_dir: str) -> bool:
    """Returns True if any Chromium download is still staging in download_dir."""
    return any(
        _is_in_progress_download(name) for name in os.listdir(download_dir))


def _read_completed_download(download_dir: str) -> tuple[str, bytes] | None:
    """Returns (path, bytes) of a completed file if no download is active."""
    entries = sorted(os.listdir(download_dir))
    if any(_is_in_progress_download(name) for name in entries):
        return None
    for name in entries:
        path = os.path.join(download_dir, name)
        if os.path.isfile(path) and os.path.getsize(path) > 0:
            with open(path, 'rb') as downloaded:
                return path, downloaded.read()
    return None


def _fetch_via_selenium(
    url: str,
    referer: str,
    validator: Callable[[bytes, str], None],
    timeout_secs: int = BROWSER_DOWNLOAD_TIMEOUT_SECS,
) -> bytes:
    """Downloads a binary file using headless Chromium to pass JS WAF checks."""
    from selenium import webdriver

    with tempfile.TemporaryDirectory() as tmp_dl_dir:
        options = webdriver.ChromeOptions()
        options.add_argument('--headless=new')
        options.add_argument('--no-sandbox')
        options.add_argument('--disable-gpu')
        options.add_argument('--disable-dev-shm-usage')
        options.add_argument('--window-size=1920,1080')
        options.add_argument('--disable-blink-features=AutomationControlled')
        prefs = {
            'download.default_directory': tmp_dl_dir,
            'download.prompt_for_download': False,
            'download.directory_upgrade': True,
            'plugins.always_open_pdf_externally': True,
            'safebrowsing.enabled': True,
        }
        options.add_experimental_option('prefs', prefs)
        if os.path.exists('/usr/bin/chromium'):
            options.binary_location = '/usr/bin/chromium'

        service = (webdriver.ChromeService(
            executable_path='/usr/bin/chromedriver')
                   if os.path.exists('/usr/bin/chromedriver') else None)
        driver = (webdriver.Chrome(service=service, options=options)
                  if service else webdriver.Chrome(options=options))
        try:
            driver.set_page_load_timeout(REQUEST_TIMEOUT_SECS)
            try:
                driver.execute_cdp_cmd(
                    'Page.setDownloadBehavior',
                    {
                        'behavior': 'allow',
                        'downloadPath': tmp_dl_dir,
                    },
                )
            except Exception as cdp_exc:  # pylint: disable=broad-except
                logging.warning('CDP setDownloadBehavior skipped: %s', cdp_exc)

            if referer:
                try:
                    driver.execute_cdp_cmd('Network.enable', {})
                    driver.execute_cdp_cmd(
                        'Network.setExtraHTTPHeaders',
                        {'headers': {
                            'Referer': referer
                        }},
                    )
                except Exception as cdp_exc:  # pylint: disable=broad-except
                    logging.warning('CDP setExtraHTTPHeaders skipped: %s',
                                    cdp_exc)

            logging.info('Headless Chromium GET %s (referer=%s)', url, referer)
            driver.get(url)

            start_time = time.monotonic()
            deadline = start_time + timeout_secs
            retried_nav = False
            tried_cookie_fetch = False

            while time.monotonic() < deadline:
                download_result = _read_completed_download(tmp_dl_dir)
                if download_result is not None:
                    downloaded_path, content = download_result
                    try:
                        validator(content, url)
                    except (UnsupportedExcelFormatError, PermanentHttpError):
                        raise
                    except RuntimeError as exc:
                        logging.warning(
                            'Headless Chromium downloaded invalid/incomplete '
                            'payload for %s: %s; removing rejected file and '
                            'continuing wait.',
                            url,
                            exc,
                        )
                        try:
                            os.remove(downloaded_path)
                        except FileNotFoundError:
                            pass
                    else:
                        logging.info(
                            'Headless Chromium downloaded %s (%d bytes)',
                            url,
                            len(content),
                        )
                        return content

                elapsed = time.monotonic() - start_time
                download_in_progress = _has_in_progress_download(tmp_dl_dir)
                if (elapsed >= 10 and not tried_cookie_fetch and
                        not download_in_progress):
                    cookies = {
                        c['name']: c['value']
                        for c in driver.get_cookies()
                        if 'name' in c and 'value' in c
                    }
                    if cookies:
                        tried_cookie_fetch = True
                        try:
                            ua = driver.execute_script(
                                'return navigator.userAgent;')
                            cookie_bytes = _fetch_via_curl_cffi(
                                url,
                                referer=referer,
                                cookies=cookies,
                                user_agent=ua,
                            )
                            validator(cookie_bytes, url)
                            logging.info(
                                'Downloaded %s via curl_cffi with browser '
                                'cookies (%d bytes)',
                                url,
                                len(cookie_bytes),
                            )
                            return cookie_bytes
                        except (UnsupportedExcelFormatError,
                                PermanentHttpError):
                            raise
                        except Exception as exc:  # pylint: disable=broad-except
                            logging.warning(
                                'Browser-cookie fetch failed for %s: %s',
                                url,
                                exc,
                            )
                        continue

                if (elapsed >= 15 and not retried_nav and
                        not download_in_progress):
                    retried_nav = True
                    logging.info(
                        'Re-navigating headless Chromium to %s after '
                        'challenge wait',
                        url,
                    )
                    driver.get(url)

                time.sleep(1.0)

            page_title = driver.title if driver else ''
            raise RuntimeError(
                f'Headless Chromium timed out after {timeout_secs}s '
                f'downloading {url} (last title={page_title!r})')
        finally:
            driver.quit()


def fetch_binary_with_fallbacks(
    session: requests.Session,
    url: str,
    validator: Callable[[bytes, str], None],
    referer: str = 'https://www.rbi.org.in/',
) -> bytes:
    """Fetches and validates a binary file with WAF-resilient fallbacks.

    Tries:
      1. Standard requests.Session
      2. curl_cffi Chrome TLS impersonation
      3. Headless Chromium via Selenium (handles JS WAF challenges from GCP VMs)
    """
    errors: list[str] = []

    try:
        response = fetch_url(session, url)
        validator(response.content, url)
        return response.content
    except (UnsupportedExcelFormatError, PermanentHttpError):
        raise
    except Exception as exc:  # pylint: disable=broad-except
        logging.warning(
            'requests download failed/challenged for %s: %s; trying curl_cffi.',
            url,
            exc,
        )
        errors.append(f'requests: {exc}')

    try:
        content = _fetch_via_curl_cffi(url, referer=referer)
        validator(content, url)
        return content
    except (UnsupportedExcelFormatError, PermanentHttpError):
        raise
    except Exception as exc:  # pylint: disable=broad-except
        logging.warning(
            'curl_cffi download failed/challenged for %s: %s; trying '
            'headless Chromium.',
            url,
            exc,
        )
        errors.append(f'curl_cffi: {exc}')

    try:
        return _fetch_via_selenium(url, referer=referer, validator=validator)
    except (UnsupportedExcelFormatError, PermanentHttpError):
        raise
    except Exception as exc:  # pylint: disable=broad-except
        errors.append(f'selenium: {exc}')
        raise RuntimeError(f'All download strategies failed for {url}: ' +
                           ' | '.join(errors)) from exc


def download_excel_tables(
    session: requests.Session,
    links: Sequence[tuple[int | None, str, str]],
    download_dir: str,
    referer: str = 'https://www.rbi.org.in/',
) -> list[str]:
    """Downloads all SDP Excel tables into a staging dir and publishes them."""
    os.makedirs(download_dir, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=download_dir) as staged_dir:
        for table_number, table_name, file_url in links:
            content = fetch_binary_with_fallbacks(
                session,
                file_url,
                validator=_validate_excel_bytes,
                referer=referer,
            )
            clean_name = sanitize_filename(table_name)
            filename = f'{clean_name}.xlsx'
            _write_bytes_atomically(os.path.join(staged_dir, filename), content)
            logging.info('Downloaded Table %s: %s (%d bytes)', table_number,
                         filename, len(content))
        return _publish_xlsx_directory(staged_dir, download_dir)


def _flatten_page_rows(page_data: list[list[dict[str, Any]]]) -> list[str]:
    """Joins non-empty cell texts on each row of a tabula JSON page."""
    lines = []
    for row in page_data:
        line = ' '.join(
            cell.get('text', '').strip()
            for cell in row
            if cell.get('text', '').strip())
        if line:
            lines.append(line)
    return lines


def _is_valid_toc_table_num(table_num: int, prev_table_num: int | None) -> bool:
    """Validates a TOC table number against year bounds and monotonic order."""
    if not 1 <= table_num < 1900:
        return False
    if prev_table_num is not None:
        return prev_table_num < table_num <= prev_table_num + 5
    return True


def _extract_toc_page_number(line: str, min_page: int = 1) -> int | None:
    """Extracts a trailing TOC printed page number, rejecting 4-digit years."""
    end_match = TOC_END_PAGE_RE.search(line)
    if not end_match:
        return None
    page_num = int(end_match.group(1))
    if page_num < min_page or page_num >= 1900:
        return None
    return page_num


def parse_toc_sdp_tables(
    toc_pages: Sequence[dict[str, Any]],
) -> tuple[list[tuple[int, int]], int | None]:
    """Parses TOC pages to discover SDP (table_number, printed_page) pairs.

    Args:
        toc_pages: List of tabula JSON page dicts covering the PDF front matter.

    Returns:
        Tuple of:
          - List of (table_number, printed_start_page) under STATE DOMESTIC
            PRODUCT.
          - Starting printed page of the first table in the following section,
            or None if SDP is the last section.
    """
    in_contents = False
    state = 'BEFORE'
    sdp_tables: list[tuple[int, int]] = []
    pending_table_num: int | None = None
    next_section_page: int | None = None

    for page in toc_pages:
        for line in _flatten_page_rows(page.get('data', [])):
            upper = line.upper()
            if re.search(r'\bCONTENTS\b', upper):
                in_contents = True
                continue
            if not in_contents:
                continue

            if state == 'BEFORE':
                if upper.strip() == SDP_SECTION_KEYWORD:
                    state = 'IN_SDP'
                continue

            if state == 'IN_SDP':
                if (SECTION_HEADING_RE.fullmatch(line.strip()) and
                        not any(w in upper for w in TOC_NON_SECTION_WORDS)):
                    if SDP_SECTION_KEYWORD in upper:
                        continue
                    if pending_table_num is not None:
                        raise RuntimeError(
                            f'Unresolved TOC entry for SDP Table '
                            f'{pending_table_num} before section heading '
                            f'{line!r}.')
                    state = 'AFTER'
                    continue
                prev_tnum = sdp_tables[-1][0] if sdp_tables else None
                min_page = (sdp_tables[-1][1] + 1) if sdp_tables else 1
                if pending_table_num is not None:
                    start_match = TOC_START_ONLY_RE.match(line)
                    if (start_match and _is_valid_toc_table_num(
                            int(start_match.group(1)), pending_table_num)):
                        raise RuntimeError(
                            f'Unresolved TOC entry for SDP Table '
                            f'{pending_table_num} before Table '
                            f'{start_match.group(1)} ({line!r}).')
                    page_num = _extract_toc_page_number(line, min_page=min_page)
                    if page_num is not None:
                        sdp_tables.append((pending_table_num, page_num))
                        pending_table_num = None
                        continue
                    continue
                match = TOC_ENTRY_RE.match(line)
                if (match and _is_valid_toc_table_num(int(match.group(1)),
                                                      prev_tnum) and
                        min_page <= int(match.group(2)) < 1900):
                    sdp_tables.append(
                        (int(match.group(1)), int(match.group(2))))
                    pending_table_num = None
                    continue
                start_match = TOC_START_ONLY_RE.match(line)
                if start_match and _is_valid_toc_table_num(
                        int(start_match.group(1)), prev_tnum):
                    pending_table_num = int(start_match.group(1))
            elif state == 'AFTER':
                if (SECTION_HEADING_RE.fullmatch(line.strip()) and
                        not any(w in upper for w in TOC_NON_SECTION_WORDS)):
                    if pending_table_num is not None:
                        return sdp_tables, None
                    continue
                prev_tnum = sdp_tables[-1][0] if sdp_tables else None
                min_after_page = (sdp_tables[-1][1] + 1) if sdp_tables else 1
                if pending_table_num is not None:
                    start_match = TOC_START_ONLY_RE.match(line)
                    if (start_match and _is_valid_toc_table_num(
                            int(start_match.group(1)), pending_table_num)):
                        return sdp_tables, None
                    page_num = _extract_toc_page_number(line,
                                                        min_page=min_after_page)
                    if page_num is not None:
                        next_section_page = page_num
                        return sdp_tables, next_section_page
                    continue
                match = TOC_ENTRY_RE.match(line)
                if (match and _is_valid_toc_table_num(int(match.group(1)),
                                                      prev_tnum) and
                        min_after_page <= int(match.group(2)) < 1900):
                    next_section_page = int(match.group(2))
                    return sdp_tables, next_section_page
                start_match = TOC_START_ONLY_RE.match(line)
                if start_match and _is_valid_toc_table_num(
                        int(start_match.group(1)), prev_tnum):
                    pending_table_num = int(start_match.group(1))

    if state == 'IN_SDP' and pending_table_num is not None:
        raise RuntimeError(
            f'Unresolved TOC entry for SDP Table {pending_table_num}: '
            f'missing printed start page before end of TOC.')

    return sdp_tables, next_section_page


def _is_trailing_page_number_line(lines: Sequence[str], idx: int) -> bool:
    """Returns True if lines[idx] is a pure-digit footer with no data after."""
    if not re.fullmatch(r'\d+', lines[idx]):
        return False
    return all(
        later.startswith(FOOTER_PREFIXES) or bool(re.fullmatch(r'\d+', later))
        for later in lines[idx + 1:])


def parse_pdf_table_page(
    page_data: list[list[dict[str, Any]]],) -> dict[str, Any] | None:
    """Parses one PDF table page's headers and data rows (un-split pass)."""
    non_empty = _flatten_page_rows(page_data)
    if not non_empty:
        return None

    header_match = TABLE_HEADER_RE.match(non_empty[0])
    if not header_match:
        return None

    table_num = int(header_match.group(1))
    title_parts = [non_empty[0]]
    subtitle = ''
    unit = ''
    base = ''
    year_idx: int | None = None
    years: list[str] = []

    for idx, line in enumerate(non_empty[:12]):
        if idx > 0 and not subtitle:
            if '(' in line and ('PRICES' in line.upper() or 'CONCLD'
                                in line.upper() or 'CONTD' in line.upper()):
                subtitle = line
            elif not line.startswith('(') and 'Base' not in line and not all(
                    YEAR_RE.match(t) for t in line.split()):
                # Handle wrapped multi-line table titles.
                if 'State/Union' not in line:
                    title_parts.append(line)
        if 'Base:' in line or 'Base :' in line:
            base = line.strip()
        if line.startswith('(') and any(
                k in line for k in ('₹', 'Lakh', 'Crore', 'Rupee')):
            unit = line.strip()
        tokens = line.split()
        if tokens and all(YEAR_RE.match(t) for t in tokens):
            year_idx = idx
            years = tokens
            break

    if year_idx is None:
        return None

    title = ' '.join(title_parts).replace('\u2013', '-').replace('\u2014', '-')
    rows: list[tuple[str, list[str]]] = []
    unparsed: list[str] = []

    body_lines = non_empty[year_idx + 1:]
    for idx, line in enumerate(body_lines):
        if line.startswith(FOOTER_PREFIXES):
            break
        if re.fullmatch(r'\d+', line):
            if len(years) > 1 or _is_trailing_page_number_line(body_lines, idx):
                break
            unparsed.append(line)
            continue
        tokens = line.split()
        val_tokens = tokens[-len(years):]
        state_tokens = tokens[:-len(years)]
        if len(tokens) > len(years) and all(
                VAL_RE.match(v) for v in val_tokens):
            rows.append((' '.join(state_tokens), val_tokens))
        else:
            unparsed.append(line)

    return {
        'table_num': table_num,
        'title': title,
        'subtitle': subtitle,
        'unit': unit,
        'base': base,
        'years': years,
        'rows': rows,
        'unparsed': unparsed,
    }


def compute_split_x(
    raw_page_data: list[list[dict[str, Any]]],
    ratio: float = 0.35,
) -> float:
    """Computes an X boundary separating the state column from numeric values."""
    state_right: float | None = None
    year_left: float | None = None
    for row in raw_page_data[:12]:
        for cell in row:
            text = cell.get('text', '').strip()
            if not text:
                continue
            if 'State/Union' in text:
                state_right = float(cell['left']) + float(cell['width'])
            first_tok = text.split()[0]
            if YEAR_RE.match(first_tok):
                cand_left = float(cell['left'])
                if year_left is None or cand_left < year_left:
                    year_left = cand_left
    if state_right is not None and year_left is not None and year_left > state_right:
        return round(state_right + (year_left - state_right) * ratio, 1)
    return 160.0


def _is_data_values_str(text: str, expected_count: int) -> bool:
    """Returns True if text contains exactly expected_count valid data values."""
    tokens = text.split()
    return len(tokens) == expected_count and all(
        VAL_RE.match(v) for v in tokens)


def _is_continuation_text(prev_text: str, next_text: str) -> bool:
    """Returns True if next_text clearly continues prev_text."""
    return (next_text[0].islower() or next_text.startswith(('&', '(', '-')) or
            bool(TRAILING_CONJUNCTION_RE.search(prev_text)))


def _next_row_starts_wrapped_state(
    body: Sequence[tuple[str, str, str]],
    body_fulls: Sequence[str],
    cand_idx: int,
    expected_count: int,
) -> bool:
    """Returns True if body[cand_idx] begins the next wrapped state row."""
    # Advance past any left-only lines that clearly continue body[cand_idx]
    # (e.g. a 2-above wrapped state like 'Dadra &' / 'Nagar Haveli' / values).
    last_name_idx = cand_idx
    while last_name_idx + 1 < len(body):
        nxt_left, nxt_right, nxt_full = body[last_name_idx + 1]
        if (nxt_left and not nxt_right and
                not nxt_full.startswith(FOOTER_PREFIXES) and
                not re.fullmatch(r'\d+', nxt_full) and
                _is_continuation_text(body[last_name_idx][0], nxt_left)):
            last_name_idx += 1
        else:
            break
    val_idx = last_name_idx + 1
    if val_idx >= len(body):
        return False
    after_left, after_right, after_full = body[val_idx]
    if (after_full.startswith(FOOTER_PREFIXES) or
            _is_trailing_page_number_line(body_fulls, val_idx)):
        return False
    if not _is_data_values_str(after_right, expected_count):
        return False
    if not after_left:
        if expected_count > 1:
            return True
        if TRAILING_CONJUNCTION_RE.search(body[last_name_idx][0]):
            return True
        if val_idx + 1 < len(body):
            third_left, third_right, third_full = body[val_idx + 1]
            if (third_left and not third_right and
                    not third_full.startswith(FOOTER_PREFIXES) and
                    not re.fullmatch(r'\d+', third_full) and
                    (third_left[0].islower() or
                     third_left.startswith(('&', '(', '-')))):
                return True
        return False
    return _is_continuation_text(body[last_name_idx][0], after_left)


def parse_split_body_rows(
    split_page_data: list[list[dict[str, Any]]],
    expected_years: Sequence[str],
) -> tuple[list[tuple[str, list[str]]], list[tuple[str, str]]]:
    """Parses body rows from a 2-column split tabula pass (state | values)."""
    lines: list[tuple[str, str, str]] = []
    for row in split_page_data:
        left = row[0].get('text', '').strip() if row else ''
        right = ' '.join(
            cell.get('text', '').strip()
            for cell in row[1:]
            if cell.get('text', '').strip())
        full = ' '.join(part for part in (left, right) if part)
        if full:
            lines.append((left, right, full))

    year_idx: int | None = None
    expected_list = list(expected_years)
    for idx, (_, right, full) in enumerate(lines[:12]):
        if right.split() == expected_list or full.split() == expected_list:
            year_idx = idx
            break
    if year_idx is None:
        raise RuntimeError(
            f'Could not locate year header {expected_list} in split page.')

    rows: list[tuple[str, list[str]]] = []
    unparsed: list[tuple[str, str]] = []
    body = lines[year_idx + 1:]
    body_fulls = [entry[2] for entry in body]
    idx = 0
    while idx < len(body):
        left, right, full = body[idx]
        if full.startswith(FOOTER_PREFIXES):
            break
        if re.fullmatch(r'\d+', full):
            if (len(expected_list) > 1 or
                    _is_trailing_page_number_line(body_fulls, idx)):
                break
            if left or not right:
                unparsed.append((left, right))
                idx += 1
                continue
        if (len(expected_list) == 1 and not left and right and
                _is_data_values_str(right, 1)):
            if (idx + 1 < len(body) and body[idx + 1][0] and
                    not body[idx + 1][1] and
                    not body[idx + 1][2].startswith(FOOTER_PREFIXES) and
                    not re.fullmatch(r'\d+', body[idx + 1][2])):
                vals_str = right
                name_parts: list[str] = []
                idx += 1
                while idx < len(body):
                    cand_left, cand_right, cand_full = body[idx]
                    if (cand_full.startswith(FOOTER_PREFIXES) or
                            re.fullmatch(r'\d+', cand_full)):
                        break
                    if cand_left and not cand_right:
                        if (name_parts and _next_row_starts_wrapped_state(
                                body, body_fulls, idx, len(expected_list))):
                            break
                        name_parts.append(cand_left)
                        idx += 1
                    else:
                        break
                state = ' '.join(name_parts)
                val_tokens = vals_str.split()
                if state and _is_data_values_str(vals_str, len(expected_list)):
                    rows.append((state, val_tokens))
                else:
                    unparsed.append((state, vals_str))
                continue
            unparsed.append((left, right))
            idx += 1
            continue
        if left and not right:
            # Wrapped state name spanning 2+ lines around its numeric row.
            name_parts = [left]
            vals_str = ''
            idx += 1
            while idx < len(body):
                next_left, next_right, next_full = body[idx]
                if (next_full.startswith(FOOTER_PREFIXES) or
                    (re.fullmatch(r'\d+', next_full) and
                     (len(expected_list) > 1 or bool(vals_str) or
                      _is_trailing_page_number_line(body_fulls, idx)))):
                    break
                if next_right and not vals_str:
                    vals_str = next_right
                    if next_left:
                        name_parts.append(next_left)
                    idx += 1
                    # Attach trailing state-name continuation lines when values
                    # appeared on a middle line (empty left), stopping before
                    # any line that begins the next wrapped state. After the
                    # first trailing line, only attach further lines that
                    # clearly continue the current state name.
                    if not next_left:
                        attached_trailing = False
                        while (idx < len(body) and body[idx][0] and
                               not body[idx][1] and
                               not body[idx][2].startswith(FOOTER_PREFIXES) and
                               not re.fullmatch(r'\d+', body[idx][2])):
                            if (attached_trailing and not _is_continuation_text(
                                    name_parts[-1], body[idx][0])):
                                break
                            if _next_row_starts_wrapped_state(
                                    body, body_fulls, idx, len(expected_list)):
                                break
                            name_parts.append(body[idx][0])
                            attached_trailing = True
                            idx += 1
                    break
                if next_left and not next_right:
                    name_parts.append(next_left)
                    idx += 1
                else:
                    break
            state = ' '.join(name_parts)
            val_tokens = vals_str.split()
            if _is_data_values_str(vals_str, len(expected_list)):
                rows.append((state, val_tokens))
            else:
                unparsed.append((state, vals_str))
        else:
            val_tokens = right.split()
            if left and _is_data_values_str(right, len(expected_list)):
                rows.append((left, val_tokens))
            else:
                unparsed.append((left, right))
            idx += 1

    return rows, unparsed


def _parse_numeric_cell(value_str: str) -> str | int | float:
    """Converts Indian comma-formatted numbers while keeping '-' placeholders."""
    if value_str == '-':
        return '-'
    cleaned = value_str.replace(',', '')
    number = float(cleaned)
    if abs(number - round(number)) < 1e-6:
        return int(round(number))
    return number


def write_table_xlsx(
    table_num: int,
    page_entries: Sequence[tuple[int, dict[str, Any]]],
    out_dir: str,
) -> str:
    """Writes one multi-page SDP table to an .xlsx file matching RBI layout."""
    workbook = openpyxl.Workbook()
    workbook.remove(workbook.active)

    first_parsed = page_entries[0][1]
    clean_subtitle = CONTINUATION_SUFFIX_RE.sub(
        '', first_parsed['subtitle']).strip()
    raw_name = f"{first_parsed['title']} {clean_subtitle}".replace(':', '')
    filename = f'{sanitize_filename(raw_name)}.xlsx'

    for idx, (_, parsed) in enumerate(page_entries):
        sheet_suffix = (ROMAN_NUMERALS[idx]
                        if idx < len(ROMAN_NUMERALS) else str(idx + 1))
        sheet = workbook.create_sheet(title=f'T_{table_num}({sheet_suffix})')
        sheet.append([])
        sheet.append([None, parsed['title']])
        sheet.append([None, parsed['subtitle']])
        sheet.append([None, parsed['unit']])
        sheet.append([None, 'State/Union Territory', parsed['base']])
        sheet.append([None, None] + list(parsed['years']))
        for state, val_tokens in parsed['rows']:
            converted = [_parse_numeric_cell(v) for v in val_tokens]
            sheet.append([None, state] + converted)

    out_path = os.path.join(out_dir, filename)
    fd, tmp_path = tempfile.mkstemp(dir=out_dir, suffix='.xlsx.tmp')
    os.close(fd)
    try:
        workbook.save(tmp_path)
        os.replace(tmp_path, out_path)
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise
    return out_path


def _get_pdf_page_count(pdf_path: str) -> int | None:
    """Returns total page count of pdf_path via pypdf or pdfinfo, or None."""
    if not os.path.isfile(pdf_path):
        return None
    try:
        import pypdf

        reader = pypdf.PdfReader(pdf_path)
        return len(reader.pages)
    except ImportError:
        pass
    except Exception as exc:  # pylint: disable=broad-except
        logging.warning('pypdf failed to read page count for %s: %s', pdf_path,
                        exc)
    pdfinfo_bin = shutil.which('pdfinfo')
    if pdfinfo_bin:
        try:
            proc = subprocess.run(
                [pdfinfo_bin, pdf_path],
                capture_output=True,
                text=True,
                check=True,
                timeout=30,
            )
            match = re.search(r'^Pages:\s+(\d+)\s*$', proc.stdout, re.MULTILINE)
            if match:
                return int(match.group(1))
        except (OSError, subprocess.SubprocessError) as exc:
            logging.warning('pdfinfo failed for %s: %s', pdf_path, exc)
    return None


def _find_pdf_page_offset(
    tabula_module: Any,
    pdf_path: str,
    first_table_num: int,
    first_printed_page: int,
    total_pdf_pages: int | None = None,
) -> int:
    """Finds (pdf_page - printed_page) by locating the first SDP table header."""
    start_probe = max(1, first_printed_page)
    end_probe = first_printed_page + 40
    if total_pdf_pages is not None:
        end_probe = min(end_probe, total_pdf_pages)
    if end_probe < start_probe:
        raise RuntimeError(
            f'PDF {pdf_path} has only {total_pdf_pages} pages; cannot probe '
            f'from page {start_probe} for TABLE {first_table_num}')
    probe_pages = tabula_module.read_pdf(
        pdf_path,
        pages=f'{start_probe}-{end_probe}',
        stream=True,
        guess=False,
        output_format='json',
    )
    pattern = re.compile(rf'^TABLE\s+{first_table_num}\s*:', re.IGNORECASE)
    for pdf_page, page in enumerate(probe_pages, start=start_probe):
        for line in _flatten_page_rows(page.get('data', []))[:4]:
            if pattern.match(line):
                return pdf_page - first_printed_page
    raise RuntimeError(f'Could not locate TABLE {first_table_num} in PDF pages '
                       f'{start_probe}-{end_probe} of {pdf_path}')


def _is_trailing_section_divider_or_blank(
    page_data: list[list[dict[str, Any]]],) -> bool:
    """Returns True if a page is blank or a standalone section title divider."""
    lines = _flatten_page_rows(page_data)
    if not lines:
        return True
    if len(lines) == 1:
        heading = lines[0].strip()
        upper = heading.upper()
        if (SECTION_HEADING_RE.fullmatch(heading) and
                not any(w in upper for w in TOC_NON_SECTION_WORDS)):
            return True
    return False


def _build_expected_table_page_map(
    toc_tables: Sequence[tuple[int, int]],
    next_section_printed: int | None,
    offset: int,
    end_pdf: int,
) -> tuple[dict[int, int], dict[int, int]]:
    """Maps each PDF page in the SDP span to its expected table number."""
    expected_table_by_pdf_page: dict[int, int] = {}
    expected_pages_per_table: dict[int, int] = {}
    for idx, (tnum, printed_start) in enumerate(toc_tables):
        table_start_pdf = printed_start + offset
        if idx + 1 < len(toc_tables):
            next_printed = toc_tables[idx + 1][1]
            if next_printed <= printed_start:
                raise RuntimeError(
                    f'Non-increasing TOC printed pages: Table {tnum} '
                    f'({printed_start}) followed by Table '
                    f'{toc_tables[idx + 1][0]} ({next_printed})')
            table_end_pdf = next_printed - 1 + offset
        else:
            if (next_section_printed is not None and
                    next_section_printed <= printed_start):
                raise RuntimeError(
                    f'Next section printed page ({next_section_printed}) '
                    f'does not follow last SDP Table {tnum} ({printed_start})')
            table_end_pdf = end_pdf
        expected_pages_per_table[tnum] = table_end_pdf - table_start_pdf + 1
        for pno in range(table_start_pdf, table_end_pdf + 1):
            expected_table_by_pdf_page[pno] = tnum
    return expected_table_by_pdf_page, expected_pages_per_table


def extract_sdp_tables_from_pdf(pdf_path: str, download_dir: str) -> list[str]:
    """Extracts all STATE DOMESTIC PRODUCT tables from the RBI Handbook PDF."""
    import tabula  # Imported lazily so primary Excel mode does not require it.

    total_pdf_pages = _get_pdf_page_count(pdf_path)
    toc_end = min(20, total_pdf_pages) if total_pdf_pages is not None else 20
    logging.info('Reading Table of Contents from %s (pages 1-%d)', pdf_path,
                 toc_end)
    toc_pages = tabula.read_pdf(
        pdf_path,
        pages=f'1-{toc_end}',
        stream=True,
        guess=False,
        output_format='json',
    )
    toc_tables, next_section_printed = parse_toc_sdp_tables(toc_pages)
    if not toc_tables:
        raise RuntimeError(
            f'No {SDP_SECTION_KEYWORD} tables found in TOC of {pdf_path}')

    expected_tnums = {tnum for tnum, _ in toc_tables}
    first_tnum, first_printed = toc_tables[0]
    last_tnum, last_printed = toc_tables[-1]
    offset = _find_pdf_page_offset(
        tabula,
        pdf_path,
        first_tnum,
        first_printed,
        total_pdf_pages=total_pdf_pages,
    )
    start_pdf = first_printed + offset
    if next_section_printed is not None:
        end_pdf = (next_section_printed - 1) + offset
    else:
        end_pdf = last_printed + offset + 4
        if total_pdf_pages is not None:
            end_pdf = min(end_pdf, total_pdf_pages)
    if end_pdf < start_pdf:
        raise RuntimeError(
            f'Invalid PDF page range {start_pdf}-{end_pdf} for {pdf_path}')
    expected_table_by_pdf_page, expected_pages_per_table = (
        _build_expected_table_page_map(toc_tables, next_section_printed, offset,
                                       end_pdf))
    logging.info(
        'Discovered %d SDP tables (%d..%d) in TOC; extracting PDF pages %d-%d '
        '(offset=%d)',
        len(toc_tables),
        min(expected_tnums),
        max(expected_tnums),
        start_pdf,
        end_pdf,
        offset,
    )

    pages = tabula.read_pdf(
        pdf_path,
        pages=f'{start_pdf}-{end_pdf}',
        stream=True,
        guess=False,
        output_format='json',
    )
    expected_total_pages = end_pdf - start_pdf + 1
    if next_section_printed is not None:
        if len(pages) != expected_total_pages:
            raise RuntimeError(
                f'PDF page extraction count mismatch for {pdf_path}: '
                f'requested {expected_total_pages} pages '
                f'({start_pdf}-{end_pdf}), got {len(pages)}')
    else:
        min_expected_pages = (last_printed + offset) - start_pdf + 1
        if len(pages) < min_expected_pages or len(pages) > expected_total_pages:
            raise RuntimeError(
                f'PDF page extraction count mismatch for {pdf_path}: '
                f'expected between {min_expected_pages} and '
                f'{expected_total_pages} pages ({start_pdf}-{end_pdf}), '
                f'got {len(pages)}')
        expected_pages_per_table[last_tnum] = ((start_pdf + len(pages) - 1) -
                                               (last_printed + offset) + 1)

    last_table_start_pdf = last_printed + offset
    saw_trailing_divider = False
    extracted: dict[int, list[tuple[int, dict[str, Any]]]] = {}
    retry_pages: list[tuple[int, list[list[dict[str, Any]]], dict[str,
                                                                  Any]]] = []
    for pno, page in zip(range(start_pdf, start_pdf + len(pages)), pages):
        raw_data = page.get('data', [])
        expected_tnum = expected_table_by_pdf_page[pno]
        parsed = parse_pdf_table_page(raw_data)
        if not parsed:
            if (expected_tnum == last_tnum and pno > last_table_start_pdf and
                    _is_trailing_section_divider_or_blank(raw_data)):
                saw_trailing_divider = True
                expected_pages_per_table[last_tnum] -= 1
                continue
            raise RuntimeError(
                f'Failed to parse PDF page {pno} (expected Table '
                f'{expected_tnum}) in {pdf_path}')
        if saw_trailing_divider:
            raise RuntimeError(
                f'Unexpected Table {parsed["table_num"]} on PDF page {pno} '
                f'after trailing section divider in {pdf_path}')
        if parsed['table_num'] != expected_tnum:
            raise RuntimeError(
                f'PDF page {pno} parsed as Table {parsed["table_num"]}, '
                f'expected Table {expected_tnum} in {pdf_path}')
        if parsed['unparsed']:
            retry_pages.append((pno, raw_data, parsed))
        else:
            extracted.setdefault(parsed['table_num'], []).append((pno, parsed))

    for pno, raw_data, parsed in retry_pages:
        solved = False
        tried_split_x: set[float] = set()
        attempt_errors: list[str] = []
        for ratio in SPLIT_X_RATIOS:
            split_x = compute_split_x(raw_data, ratio=ratio)
            if split_x in tried_split_x:
                continue
            tried_split_x.add(split_x)
            retry_result = tabula.read_pdf(
                pdf_path,
                pages=str(pno),
                stream=True,
                guess=False,
                columns=[split_x],
                output_format='json',
            )
            if not retry_result:
                attempt_errors.append(f'split_x={split_x:.1f}: empty result')
                continue
            try:
                rows, unparsed = parse_split_body_rows(
                    retry_result[0].get('data', []), parsed['years'])
            except RuntimeError as exc:
                logging.warning(
                    'Split pass failed on PDF page %d (Table %d) at '
                    'split_x=%.1f: %s',
                    pno,
                    parsed['table_num'],
                    split_x,
                    exc,
                )
                attempt_errors.append(f'split_x={split_x:.1f}: {exc}')
                continue
            if rows and not unparsed:
                logging.info(
                    'Resolved wrapped rows on PDF page %d (Table %d) using '
                    'split_x=%.1f (%d rows)',
                    pno,
                    parsed['table_num'],
                    split_x,
                    len(rows),
                )
                parsed['rows'] = rows
                parsed['unparsed'] = []
                extracted.setdefault(parsed['table_num'], []).append(
                    (pno, parsed))
                solved = True
                break
            attempt_errors.append(f'split_x={split_x:.1f}: unparsed={unparsed}')
        if not solved:
            raise RuntimeError(
                f'Failed to parse wrapped rows on PDF page {pno} '
                f'(Table {parsed["table_num"]}): ' + '; '.join(attempt_errors))

    missing_tables = sorted(expected_tnums - set(extracted))
    if missing_tables:
        raise RuntimeError(
            f'Incomplete PDF extraction from {pdf_path}: missing SDP table(s) '
            f'{missing_tables} (expected {len(expected_tnums)}, '
            f'extracted {len(extracted)})')

    for tnum, expected_count in sorted(expected_pages_per_table.items()):
        actual_count = len(extracted.get(tnum, []))
        if actual_count != expected_count:
            raise RuntimeError(
                f'Incomplete PDF extraction for Table {tnum} in {pdf_path}: '
                f'expected {expected_count} page(s), extracted {actual_count}')

    os.makedirs(download_dir, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=download_dir) as staged_dir:
        for tnum in sorted(extracted):
            page_entries = sorted(extracted[tnum], key=lambda item: item[0])
            seen_years: set[str] = set()
            for pno, parsed in page_entries:
                if not parsed['rows']:
                    raise RuntimeError(
                        f'Table {tnum} page {pno} produced 0 data rows.')
                overlap = seen_years.intersection(parsed['years'])
                if overlap:
                    raise RuntimeError(
                        f'Table {tnum} page {pno} has duplicate year columns: '
                        f'{sorted(overlap)}')
                seen_years.update(parsed['years'])
            write_table_xlsx(tnum, page_entries, staged_dir)
        return _publish_xlsx_directory(staged_dir, download_dir)


def download_state_tables(
    config_path: str = DEFAULT_CONFIG_PATH,
    output_dir_override: str = '',
    session: requests.Session | None = None,
) -> list[str]:
    """Downloads SDP tables via direct Excel links or combined Handbook PDF.

    Args:
        config_path: Path to JSON config with base_url and download_dir.
        output_dir_override: Optional override for the output directory.
        session: Optional requests.Session (useful for testing).

    Returns:
        Sorted list of published .xlsx file paths.
    """
    with open(config_path, 'r', encoding='utf-8') as config_file:
        config = json.load(config_file)

    base_url = config['base_url']
    if output_dir_override:
        download_dir = output_dir_override
    else:
        raw_dir = config['download_dir']
        download_dir = (raw_dir if os.path.isabs(raw_dir) else os.path.join(
            SCRIPT_DIR, raw_dir))
    os.makedirs(download_dir, exist_ok=True)

    owns_session = session is None
    http_session = session or create_retry_session()
    try:
        response = fetch_url(http_session, base_url)
        _check_not_soft_404(response, base_url)

        html_path = os.path.join(download_dir, 'raw_html.html')
        _write_bytes_atomically(html_path, response.content)
        logging.info('Saved raw HTML to %s (%d bytes)', html_path,
                     len(response.content))

        soup = BeautifulSoup(response.content, 'html.parser')
        excel_links = find_sdp_excel_links(soup, base_url)
        if excel_links:
            logging.info(
                'Found %d direct Excel link(s) under %s; using direct XLSX '
                'mode.',
                len(excel_links),
                SDP_SECTION_KEYWORD,
            )
            published = download_excel_tables(
                http_session,
                excel_links,
                download_dir,
                referer=base_url,
            )
            _remove_stale_pdfs(download_dir)
            logging.info('Published %d Excel table(s) to %s', len(published),
                         download_dir)
            return published

        logging.warning(
            'No direct Excel links found under %s on %s; falling back to '
            'combined Handbook PDF extraction.',
            SDP_SECTION_KEYWORD,
            base_url,
        )
        pdf_url = find_handbook_pdf_url(soup, base_url)
        if not pdf_url:
            raise RuntimeError(
                f'Neither {SDP_SECTION_KEYWORD} Excel links nor a combined '
                f'Handbook PDF link were found on {base_url}')

        pdf_bytes = fetch_binary_with_fallbacks(
            http_session,
            pdf_url,
            validator=_validate_pdf_bytes,
            referer=base_url,
        )
        pdf_basename = os.path.basename(
            urlparse(pdf_url).path) or 'handbook.pdf'
        if pdf_basename.lower().endswith('.pdf'):
            pdf_basename = pdf_basename[:-4] + '.pdf'
        else:
            pdf_basename = pdf_basename + '.pdf'
        clean_pdf_name = sanitize_filename(pdf_basename)
        pdf_path = os.path.join(download_dir, clean_pdf_name)
        _write_bytes_atomically(pdf_path, pdf_bytes)
        logging.info('Saved raw Handbook PDF to %s (%d bytes)', pdf_path,
                     len(pdf_bytes))

        published = extract_sdp_tables_from_pdf(pdf_path, download_dir)
        _remove_stale_pdfs(download_dir, keep_filename=clean_pdf_name)
        logging.info(
            'Extracted and published %d SDP Excel table(s) from %s to %s',
            len(published), pdf_path, download_dir)
        return published
    finally:
        if owns_session:
            http_session.close()


def main(argv: Sequence[str]) -> None:
    if len(argv) > 1:
        raise app.UsageError('Unexpected positional arguments.')
    download_state_tables(
        config_path=flags.FLAGS.config_file,
        output_dir_override=flags.FLAGS.output_dir,
    )
    logging.info('Process completed successfully.')


if __name__ == '__main__':
    _define_flags()
    app.run(main)
