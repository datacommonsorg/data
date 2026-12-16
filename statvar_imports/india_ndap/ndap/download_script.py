# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Downloads RBI Handbook of Statistics on Indian States Life Expectancy data.

Dynamically discovers the "State-wise Life Expectancy" table link from the
Reserve Bank of India (RBI) Handbook of Statistics on Indian States Annual
Publications page (which compiles official ORGI SRS Abridged Life Tables):

1. Prefers a direct .xlsx link in the matching table row when available.
2. Falls back to the direct .pdf link in the matching table row (current
   edition layout).
3. Falls back to the combined Handbook PDF if no per-table link is published.

Saves the unmodified raw HTML index and raw .xlsx/.pdf source file into
source_files/ for preprocess.py.

How to run:
    python3 download_script.py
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

REQUIRED_XLSX_ZIP_MEMBERS = ('[Content_Types].xml', 'xl/workbook.xml')

LIFE_EXPECTANCY_KEYWORDS = ('STATE-WISE LIFE EXPECTANCY', 'LIFE EXPECTANCY')
HANDBOOK_TITLE_KEYWORD = 'HANDBOOK OF STATISTICS ON INDIAN STATES'

DEFAULT_HEADERS = {
    'User-Agent': ('Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 '
                   '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'),
    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
    'Accept-Language': 'en-US,en;q=0.9',
    'Referer': 'https://www.rbi.org.in/',
}


def _define_flags() -> None:
    """Defines command-line flags for this script."""
    flags.DEFINE_string(
        'config_file',
        DEFAULT_CONFIG_PATH,
        'Path to JSON config file containing base_url and source_dir.',
    )
    flags.DEFINE_string(
        'output_dir',
        '',
        'Optional override for raw source download directory (defaults to '
        'source_dir from config_file resolved relative to this script).',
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
    """Creates a pooled requests.Session with browser headers."""
    session = requests.Session()
    adapter = HTTPAdapter(max_retries=0, pool_connections=10, pool_maxsize=10)
    session.mount('https://', adapter)
    session.mount('http://', adapter)
    session.headers.update(DEFAULT_HEADERS)
    session.verify = True
    return session


def fetch_url(
    session: requests.Session,
    url: str,
    referer: str | None = None,
    retries: int = MAX_RETRIES,
    backoff_secs: float = RETRY_BACKOFF_SECS,
    timeout: int = REQUEST_TIMEOUT_SECS,
) -> requests.Response:
    """Fetches a URL with structured logging and bounded exponential backoff.

    Retries transient HTTP statuses (429/5xx) and network exceptions; fails
    immediately on permanent 4xx errors.
    """
    headers = {'Referer': referer} if referer else None
    last_error: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            response = session.get(url, headers=headers, timeout=timeout)
            logging.info(
                'HTTP GET %s -> status=%d bytes=%d (attempt %d/%d)',
                url,
                response.status_code,
                len(response.content),
                attempt,
                retries,
            )
            if response.status_code == 200:
                return response
            if response.status_code in PERMANENT_STATUS_CODES:
                raise PermanentHttpError(url, response.status_code)
            if response.status_code in TRANSIENT_STATUS_CODES:
                last_error = RuntimeError(
                    f'HTTP GET {url} returned transient status '
                    f'{response.status_code}')
            else:
                raise RuntimeError(
                    f'HTTP GET {url} failed with status {response.status_code}')
        except (PermanentHttpError, UnsupportedExcelFormatError):
            raise
        except requests.RequestException as exc:
            last_error = exc
            logging.warning(
                'HTTP GET %s failed on attempt %d/%d: %s',
                url,
                attempt,
                retries,
                exc,
            )

        if attempt < retries:
            delay = backoff_secs * (2**(attempt - 1))
            time.sleep(delay)

    raise RuntimeError(
        f'HTTP GET {url} failed after {retries} attempts') from last_error


def _normalize_text(text: str) -> str:
    """Normalizes non-breaking spaces and collapses runs of whitespace."""
    return re.sub(r'\s+', ' ', text.replace('\xa0', ' ')).strip()


def sanitize_filename(name: str) -> str:
    """Normalizes dashes/whitespace and strips filesystem-unsafe characters."""
    normalized = name.replace('\u2013', '-').replace('\u2014', '-')
    cleaned = re.sub(r'[\\/*?:"<>|]', '', normalized)
    return re.sub(r'\s+', ' ', cleaned).strip()


def _check_not_soft_404(response: requests.Response, url: str) -> None:
    """Rejects soft-404 or WAF challenge HTML pages returned with HTTP 200."""
    body = response.text
    if not body or len(body) < 200:
        raise RuntimeError(
            f'Unexpectedly short HTML response ({len(body)} chars) from {url}')
    upper = body.upper()
    if (HANDBOOK_TITLE_KEYWORD not in upper and 'LIFE EXPECTANCY' not in upper):
        snippet = _normalize_text(body[:300])
        raise RuntimeError(
            f'Soft-404 or unexpected page returned by {url}: {snippet!r}')


def _is_excel_href(href: str | None) -> bool:
    """Returns True if href URL path ends with .xls or .xlsx."""
    if not href:
        return False
    return urlparse(href).path.lower().endswith(('.xls', '.xlsx'))


def _is_pdf_href(href: str | None) -> bool:
    """Returns True if href URL path ends with .pdf."""
    if not href:
        return False
    return urlparse(href).path.lower().endswith('.pdf')


def _extract_table_number(text: str) -> int | None:
    """Extracts leading table number from strings like 'Table 7: ...'."""
    match = re.match(r'^TABLE\s+(\d+)\b', _normalize_text(text), re.IGNORECASE)
    return int(match.group(1)) if match else None


def find_life_expectancy_link(
    soup: BeautifulSoup,
    base_url: str,
) -> tuple[str, str, str]:
    """Finds the best source link for State-wise Life Expectancy on RBI index.

    Scans leaf table rows for the State-wise Life Expectancy entry (matching by
    title so future table-number shifts are handled automatically). Prefers an
    Excel (.xlsx) link in that row if available, then the per-table PDF link,
    and finally falls back to the combined Handbook PDF.

    Returns:
        Tuple of (mode, table_title, resolved_url), where mode is one of
        'xlsx', 'pdf', or 'handbook_pdf'.

    Raises:
        RuntimeError: If neither a Life Expectancy table link nor a combined
            Handbook PDF link can be found.
    """
    matched_row = None
    matched_title = ''
    for keyword in LIFE_EXPECTANCY_KEYWORDS:
        for row in soup.find_all('tr'):
            if row.find('tr'):
                continue
            row_text = _normalize_text(row.get_text(' ', strip=True))
            if keyword in row_text.upper():
                first_td = row.find('td')
                title = (_normalize_text(first_td.get_text(' ', strip=True))
                         if first_td else row_text)
                if keyword in title.upper() or row.find('a', href=True):
                    matched_row = row
                    matched_title = title
                    break
        if matched_row is not None:
            break

    if matched_row is not None:
        xls_link = matched_row.find('a', href=_is_excel_href)
        if xls_link and xls_link.get('href'):
            return ('xlsx', matched_title, urljoin(base_url, xls_link['href']))
        pdf_link = matched_row.find('a', href=_is_pdf_href)
        if pdf_link and pdf_link.get('href'):
            return ('pdf', matched_title, urljoin(base_url, pdf_link['href']))

    handbook_pdf = find_handbook_pdf_url(soup, base_url)
    if handbook_pdf:
        return ('handbook_pdf', HANDBOOK_TITLE_KEYWORD, handbook_pdf)

    raise RuntimeError(
        'Could not locate a State-wise Life Expectancy Excel/PDF link or a '
        f'combined Handbook PDF link on {base_url}')


def find_handbook_pdf_url(soup: BeautifulSoup, base_url: str) -> str | None:
    """Finds the combined Handbook of Statistics on Indian States PDF link."""
    tables = soup.find_all('table', class_='tablebg')
    search_roots = tables if tables else [soup]

    fallback_pdf: str | None = None
    for root in search_roots:
        for row in root.find_all('tr'):
            if row.find('tr'):
                continue
            pdf_link = row.find('a', href=_is_pdf_href)
            if not pdf_link or not pdf_link.get('href'):
                continue
            href = urljoin(base_url, pdf_link['href'])
            row_text = _normalize_text(row.get_text(' ', strip=True)).upper()
            if 'FOREWORD' in row_text or 'CONTENTS' in row_text:
                continue
            if HANDBOOK_TITLE_KEYWORD in row_text:
                return href
            basename = os.path.basename(urlparse(href).path)
            is_single_table_pdf = (
                _extract_table_number(row_text) is not None or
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
                            'Headless Chromium downloaded invalid payload for '
                            '%s: %s; removing rejected file and continuing.',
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
                if (elapsed >= 10 and not tried_cookie_fetch and
                        not _has_in_progress_download(tmp_dl_dir)):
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
                time.sleep(1.0)

            raise RuntimeError(
                f'Timed out after {timeout_secs}s waiting for Chromium '
                f'download of {url}')
        finally:
            driver.quit()


def fetch_binary_with_fallbacks(
    session: requests.Session,
    url: str,
    validator: Callable[[bytes, str], None],
    referer: str,
) -> bytes:
    """Downloads and validates binary bytes, falling back past WAF challenges.

    Tries standard requests.Session first, then curl_cffi Chrome impersonation,
    and finally headless Chromium via Selenium. Permanent 404/410 errors and
    unsupported .xls formats propagate immediately without fallback.
    """
    errors: list[str] = []

    try:
        response = fetch_url(session, url, referer=referer)
        validator(response.content, url)
        return response.content
    except (PermanentHttpError, UnsupportedExcelFormatError):
        raise
    except Exception as exc:  # pylint: disable=broad-except
        errors.append(f'requests: {exc}')
        logging.warning(
            'Primary requests download failed validation for %s (%s); trying '
            'curl_cffi fallback.',
            url,
            exc,
        )

    try:
        content = _fetch_via_curl_cffi(url, referer=referer)
        validator(content, url)
        return content
    except (PermanentHttpError, UnsupportedExcelFormatError):
        raise
    except Exception as exc:  # pylint: disable=broad-except
        errors.append(f'curl_cffi: {exc}')
        logging.warning(
            'curl_cffi download failed for %s (%s); trying Selenium fallback.',
            url,
            exc,
        )

    try:
        return _fetch_via_selenium(url, referer=referer, validator=validator)
    except (PermanentHttpError, UnsupportedExcelFormatError):
        raise
    except Exception as exc:  # pylint: disable=broad-except
        errors.append(f'selenium: {exc}')
        raise RuntimeError(
            f'All download methods failed for {url}: {"; ".join(errors)}'
        ) from exc


def _write_bytes_atomically(target_path: str, content: bytes) -> None:
    """Writes bytes to a temp file in the target directory and replaces."""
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


def _remove_stale_data_files(
    source_dir: str,
    keep_filename: str,
) -> None:
    """Removes obsolete .pdf and .xlsx files from prior runs in source_dir."""
    if not os.path.isdir(source_dir):
        return
    for existing in os.listdir(source_dir):
        if existing == keep_filename:
            continue
        if existing.lower().endswith(('.pdf', '.xlsx')):
            existing_path = os.path.join(source_dir, existing)
            if os.path.isfile(existing_path):
                os.remove(existing_path)


def _resolve_dir(raw_dir: str) -> str:
    """Resolves a config directory path relative to SCRIPT_DIR."""
    return raw_dir if os.path.isabs(raw_dir) else os.path.join(
        SCRIPT_DIR, raw_dir)


def download_life_expectancy_source(
    config_path: str = DEFAULT_CONFIG_PATH,
    output_dir_override: str = '',
    session: requests.Session | None = None,
) -> str:
    """Downloads the latest RBI State-wise Life Expectancy raw source file.

    Args:
        config_path: Path to JSON config with base_url and source_dir.
        output_dir_override: Optional override for the raw source directory.
        session: Optional requests.Session (useful for unit tests).

    Returns:
        Absolute path to the downloaded .xlsx or .pdf file inside source_dir.
    """
    with open(config_path, 'r', encoding='utf-8') as config_file:
        config = json.load(config_file)

    base_url = config['base_url']
    source_dir = (output_dir_override if output_dir_override else _resolve_dir(
        config['source_dir']))
    os.makedirs(source_dir, exist_ok=True)

    owns_session = session is None
    http_session = session or create_retry_session()
    try:
        index_resp = fetch_url(http_session, base_url)
        _check_not_soft_404(index_resp, base_url)

        html_path = os.path.join(source_dir, 'raw_html.html')
        _write_bytes_atomically(html_path, index_resp.content)
        logging.info('Saved raw RBI index HTML to %s (%d bytes)', html_path,
                     len(index_resp.content))

        soup = BeautifulSoup(index_resp.content, 'html.parser')
        mode, title, file_url = find_life_expectancy_link(soup, base_url)
        logging.info(
            'Discovered RBI source (mode=%s, title=%r): %s',
            mode,
            title,
            file_url,
        )

        if mode == 'xlsx':
            validator = _validate_excel_bytes
            default_ext = '.xlsx'
            default_stem = 'state_wise_life_expectancy'
        else:
            validator = _validate_pdf_bytes
            default_ext = '.pdf'
            default_stem = ('handbook_of_statistics' if mode == 'handbook_pdf'
                            else 'state_wise_life_expectancy')

        raw_bytes = fetch_binary_with_fallbacks(
            http_session,
            file_url,
            validator=validator,
            referer=base_url,
        )

        url_basename = os.path.basename(urlparse(file_url).path)
        stem, _ = os.path.splitext(url_basename)
        clean_stem = sanitize_filename(stem) or default_stem
        filename = f'{clean_stem}{default_ext}'
        target_path = os.path.join(source_dir, filename)

        _write_bytes_atomically(target_path, raw_bytes)
        _remove_stale_data_files(source_dir, keep_filename=filename)
        logging.info('Saved raw RBI source file to %s (%d bytes)', target_path,
                     len(raw_bytes))
        return target_path
    finally:
        if owns_session:
            http_session.close()


def main(argv: Sequence[str]) -> None:
    if len(argv) > 1:
        raise app.UsageError('Unexpected positional arguments.')
    download_life_expectancy_source(
        config_path=flags.FLAGS.config_file,
        output_dir_override=flags.FLAGS.output_dir,
    )
    logging.info('Download completed successfully.')


if __name__ == '__main__':
    _define_flags()
    app.run(main)
