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
"""Downloads RBI Handbook of Statistics on Indian States SDP source files.

Primary path: scrapes and downloads individual Excel (.xlsx) links under the
"STATE DOMESTIC PRODUCT" section on the RBI Annual Publications page.

Fallback path: when RBI publishes a combined Handbook PDF without individual
Excel links on that page (as introduced with the 2025-26 edition), downloads
and saves the combined PDF unchanged into source_files/ for rbi_sdp_preprocess.py
to extract into multi-sheet .xlsx workbooks.

How to run:
    python3 rbi_sdp_download.py
"""

from collections.abc import Callable, Sequence
import io
import json
import os
import re
import tempfile
import time
from urllib.parse import urljoin
from urllib.parse import urlparse
import zipfile
import zlib

from absl import app
from absl import flags
from absl import logging
from bs4 import BeautifulSoup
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

REQUIRED_XLSX_ZIP_MEMBERS = ('[Content_Types].xml', 'xl/workbook.xml')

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


def _remove_stale_xlsx(download_dir: str) -> None:
    """Removes obsolete *.xlsx files when switching to combined PDF mode."""
    if not os.path.isdir(download_dir):
        return
    for existing in os.listdir(download_dir):
        if existing.lower().endswith('.xlsx'):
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
        Sorted list of published .xlsx file paths in direct Excel mode, or a
        single-element list containing the saved Handbook .pdf path in PDF
        fallback mode.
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
        _remove_stale_pdfs(download_dir, keep_filename=clean_pdf_name)
        _remove_stale_xlsx(download_dir)
        logging.info(
            'Saved raw Handbook PDF to %s (%d bytes); run '
            'rbi_sdp_preprocess.py to extract SDP Excel tables.',
            pdf_path,
            len(pdf_bytes),
        )
        return [pdf_path]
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
