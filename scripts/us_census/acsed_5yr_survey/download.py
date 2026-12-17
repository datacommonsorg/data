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
"""Downloads unaltered NCES EDGE ACS-ED 5-Year School District raw tables.

Fetches the 5 ACS-ED 5-Year profile tables (CDP02, CDP03, CDP04 for public
school children population 105; PDP02, PDP03 for parents population 205) across
all US school districts (USSchoolDistrictAll) directly from the NCES EDGE
TableViewer JSON export API and extracts raw files into raw_input_files/<year>/.
Also archives raw API metadata responses under raw_input_files/metadata/ and
failed HTTP or invalid ZIP payloads under raw_input_files/errors/ so they are
covered by manifest.json source_files for GCS retention and troubleshooting.

Transformation into output/acsed_5yr_output.csv lives in process.py so source
acquisition remains decoupled from custom processing.

Why this script uses requests.Session directly instead of util/download_util.py:
NCES EDGE exports require a multi-step JSON POST -> temporary ZIP GET workflow
with long server-side CSV generation read timeouts, strict separation between
transient (429/5xx/ReadTimeout) and permanent (4xx) errors, ZIP integrity
validation against soft-404 HTML pages, and no global sqlite requests_cache
side effects.

Date-range policy:
By default (--start_year=2012, --end_year=0), the script discovers all
available 5-year ACS-ED releases from 2012 through the latest published year
(automatically picking up future annual releases such as 2025, 2026, 2027+).
2012 (2008-2012 5-year release) is the earliest release containing all 31
whitelisted concepts across all 5 tables (2009 lacks parent tables PDP02/PDP03;
2010-2011 lack disability and health insurance coverage variables).
"""

from collections.abc import Sequence
from concurrent import futures
import io
import json
import os
import re
import shutil
import tempfile
import threading
import time
from typing import Any
import zipfile

from absl import app
from absl import flags
from absl import logging
import requests

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

NCES_BASE_URL = 'https://nces.ed.gov'
DATASET_DROPDOWN_URL = (
    f'{NCES_BASE_URL}/programs/edge/TableViewer/DatasetDropdown')
TABLE_EXPORT_URL = (
    f'{NCES_BASE_URL}/programs/edge/TableViewer/TableExportToCSV')

# 5-year ACS-ED profile tables covering public school children (pop 105)
# and parents of children enrolled in public school (pop 205).
TABLE_SPECS: tuple[tuple[str, str], ...] = (
    ('105', 'CDP02'),
    ('105', 'CDP03'),
    ('105', 'CDP04'),
    ('205', 'PDP02'),
    ('205', 'PDP03'),
)

# Earliest 5-year release with full coverage of all 31 concepts (114 StatVars).
DEFAULT_START_YEAR = 2012

# Flat subdirectories under raw_dir (kept at depth 1 so manifest.json's
# raw_input_files/*/* glob matches only regular files, never directories).
METADATA_SUBDIR = 'metadata'
ERRORS_SUBDIR = 'errors'

# HTTP client timeout and retry configuration.
CONNECT_TIMEOUT_SECS = 30
EXPORT_READ_TIMEOUT_SECS = 180
DOWNLOAD_READ_TIMEOUT_SECS = 180
MAX_RETRIES = 4
BASE_BACKOFF_SECS = 2.0
TRANSIENT_HTTP_STATUS_CODES = frozenset({429, 500, 502, 503, 504})

_OPTION_YEAR_RE = re.compile(r'value=["\']acsProfile/(\d{4})["\']')
_SOFT_404_PATTERNS = (
    'page not found',
    '404 - file or directory not found',
    'server error in',
    'an error occurred while processing your request',
)

FLAGS = flags.FLAGS


def _define_flags() -> None:
    """Defines CLI flags for script execution without import-time side effects."""
    flags.DEFINE_integer(
        'start_year',
        DEFAULT_START_YEAR,
        'Earliest ACS-ED 5-year end year to download (inclusive).',
        allow_override=True,
    )
    flags.DEFINE_integer(
        'end_year',
        0,
        'Latest ACS-ED 5-year end year to download (inclusive). 0 = '
        'auto-discover all available years >= start_year.',
        allow_override=True,
    )
    flags.DEFINE_list(
        'years',
        [],
        'Optional explicit comma-separated list of years to download '
        '(overrides --start_year and --end_year).',
        allow_override=True,
    )
    flags.DEFINE_string(
        'raw_dir',
        os.path.join(_SCRIPT_DIR, 'raw_input_files'),
        'Directory to store unaltered raw source files per year.',
        allow_override=True,
    )
    flags.DEFINE_integer(
        'max_workers',
        2,
        'Maximum number of concurrent table download workers.',
        allow_override=True,
    )


def build_session() -> requests.Session:
    """Creates a configured requests.Session with a descriptive User-Agent.

    Returns:
        A new requests.Session with standard Data Commons headers set.
    """
    session = requests.Session()
    session.headers.update({
        'User-Agent': 'DataCommons-ACSED5YrSurvey-Importer/1.0',
        'Accept': 'application/json, */*',
    })
    return session


def _check_not_soft_404(content: bytes, url: str) -> None:
    """Validates that an HTTP 200 payload is not a soft-404 HTML error page.

    Args:
        content: Raw response body bytes returned by the remote server.
        url: Request URL included in diagnostic error messages.

    Raises:
        ValueError: If the payload starts with HTML or matches a known
            soft-404 error pattern.
    """
    prefix = content[:2048].lstrip().lower()
    if prefix.startswith((b'<!doctype html', b'<html')):
        decoded = prefix.decode('utf-8', errors='replace')
        for pattern in _SOFT_404_PATTERNS:
            if pattern in decoded:
                raise ValueError(
                    f'Soft-404 HTML error page returned from {url}: '
                    f'matched {pattern!r}')
        raise ValueError(
            f'Unexpected HTML document returned instead of data from {url}')


def atomic_write_bytes(path: str, content: bytes) -> None:
    """Atomically writes bytes to path via a temp file in the same directory.

    Args:
        path: Destination file path.
        content: Raw bytes to write.
    """
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=parent, prefix='.tmp_')
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(content)
        os.replace(tmp_path, path)
    except Exception:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        raise


def _save_error_bytes(path: str, content: bytes, url: str) -> None:
    """Best-effort atomic write of a failed download payload for debugging."""
    try:
        atomic_write_bytes(path, content)
        logging.info(
            'Saved failed response content (%d bytes) from %s to %s',
            len(content),
            url,
            path,
        )
    except OSError as err:
        logging.warning(
            'Failed to save error response from %s to %s: %s',
            url,
            path,
            err,
        )


def _save_error_response(
    path: str,
    response: requests.Response,
    url: str,
) -> None:
    """Best-effort save of raw bytes from a failed HTTP response."""
    try:
        content = response.content
    except requests.exceptions.RequestException as err:
        logging.warning(
            'Could not read response body from %s to save to %s: %s',
            url,
            path,
            err,
        )
        return
    if isinstance(content, (bytes, bytearray)):
        _save_error_bytes(path, bytes(content), url)


def post_json_with_retry(
    session: requests.Session,
    url: str,
    payload: dict[str, Any],
    timeout: tuple[int, int] = (CONNECT_TIMEOUT_SECS, EXPORT_READ_TIMEOUT_SECS),
    max_retries: int = MAX_RETRIES,
    backoff_secs: float = BASE_BACKOFF_SECS,
    response_path: str | None = None,
    error_path_prefix: str | None = None,
) -> dict[str, Any]:
    """Sends a JSON POST request with bounded retries on transient errors.

    Args:
        session: Reusable requests.Session for HTTP connection pooling.
        url: Destination endpoint URL.
        payload: JSON-serializable request body dictionary.
        timeout: (connect_timeout_secs, read_timeout_secs) tuple.
        max_retries: Maximum number of attempts (must be >= 1).
        backoff_secs: Base delay in seconds for exponential retry backoff.
        response_path: Optional file path where the unmodified raw response body
            is written atomically on a valid JSON response.
        error_path_prefix: Optional file path prefix for saving raw response
            bodies of failed attempts as '<prefix>.attempt_<n>.error'. Defaults
            to response_path when omitted.

    Returns:
        Parsed JSON object dictionary returned by the endpoint.

    Raises:
        ValueError: If max_retries < 1, response body is invalid JSON or not a
            JSON object, or the server returns a soft-404 HTML error page.
        RuntimeError: On permanent non-retryable HTTP errors or after all
            retry attempts are exhausted.
    """
    if max_retries < 1:
        raise ValueError(f'max_retries must be >= 1, got {max_retries}')
    err_prefix = error_path_prefix or response_path
    payload_json = json.dumps(payload, sort_keys=True)
    last_error: Exception | None = None
    for attempt in range(max_retries):
        logging.info(
            'HTTP POST %s payload=%s (attempt %d/%d)',
            url,
            payload_json,
            attempt + 1,
            max_retries,
        )
        response: requests.Response | None = None
        try:
            response = session.post(url, json=payload, timeout=timeout)
            status = response.status_code
            if status in TRANSIENT_HTTP_STATUS_CODES:
                raise requests.HTTPError(
                    f'Transient HTTP {status} from POST {url}',
                    response=response,
                )
            response.raise_for_status()
            _check_not_soft_404(response.content, url)
            try:
                data = response.json()
            except ValueError as err:
                raise ValueError(
                    f'Invalid JSON response from POST {url} '
                    f'(payload={payload}): {response.text[:300]!r}') from err
            if not isinstance(data, dict):
                raise ValueError(
                    f'Expected JSON object from POST {url}, got {type(data)}')
        except ValueError:
            if response is not None and err_prefix:
                _save_error_response(
                    f'{err_prefix}.attempt_{attempt + 1}.error', response, url)
            raise
        except (
                requests.exceptions.Timeout,
                requests.exceptions.ConnectionError,
                requests.exceptions.ChunkedEncodingError,
                requests.HTTPError,
        ) as err:
            resp = getattr(err, 'response', None)
            save_resp = resp if resp is not None else response
            if save_resp is not None and err_prefix:
                _save_error_response(
                    f'{err_prefix}.attempt_{attempt + 1}.error', save_resp, url)
            if (resp is not None and
                    resp.status_code not in TRANSIENT_HTTP_STATUS_CODES):
                logging.error(
                    'Permanent HTTP %d from POST %s payload=%s',
                    resp.status_code,
                    url,
                    payload_json,
                )
                raise RuntimeError(
                    f'Permanent HTTP {resp.status_code} from POST {url} '
                    f'(payload={payload})') from err
            last_error = err
            if attempt + 1 < max_retries:
                sleep_s = backoff_secs * (2**attempt)
                logging.warning(
                    'Transient failure on POST %s (attempt %d/%d): %s; '
                    'retrying in %.1fs',
                    url,
                    attempt + 1,
                    max_retries,
                    err,
                    sleep_s,
                )
                time.sleep(sleep_s)
            continue

        if response_path:
            atomic_write_bytes(response_path, response.content)
            logging.info(
                'Saved raw POST response (%d bytes) from %s to %s',
                len(response.content),
                url,
                response_path,
            )
        logging.info(
            'HTTP POST %s succeeded (status=%d, bytes=%d)',
            url,
            status,
            len(response.content),
        )
        return data
    logging.error(
        'POST %s failed after %d attempts (payload=%s): %s',
        url,
        max_retries,
        payload_json,
        last_error,
    )
    raise RuntimeError(
        f'POST {url} failed after {max_retries} attempts (payload={payload})'
    ) from last_error


def download_bytes_with_retry(
    session: requests.Session,
    url: str,
    timeout: tuple[int,
                   int] = (CONNECT_TIMEOUT_SECS, DOWNLOAD_READ_TIMEOUT_SECS),
    max_retries: int = MAX_RETRIES,
    backoff_secs: float = BASE_BACKOFF_SECS,
    response_path: str | None = None,
    error_path_prefix: str | None = None,
) -> bytes:
    """Downloads binary content with bounded retries and soft-404 checks.

    Args:
        session: Reusable requests.Session for HTTP connection pooling.
        url: Resource URL to fetch via HTTP GET.
        timeout: (connect_timeout_secs, read_timeout_secs) tuple.
        max_retries: Maximum number of attempts (must be >= 1).
        backoff_secs: Base delay in seconds for exponential retry backoff.
        response_path: Optional file path where the unmodified raw response body
            is written atomically on success.
        error_path_prefix: Optional file path prefix for saving raw response
            bodies of failed attempts as '<prefix>.attempt_<n>.error'. Defaults
            to response_path when omitted.

    Returns:
        Non-empty raw bytes returned by the remote server.

    Raises:
        ValueError: If max_retries < 1, response body is empty, or the server
            returns a soft-404 HTML error page.
        RuntimeError: On permanent non-retryable HTTP errors or after all
            retry attempts are exhausted.
    """
    if max_retries < 1:
        raise ValueError(f'max_retries must be >= 1, got {max_retries}')
    err_prefix = error_path_prefix or response_path
    last_error: Exception | None = None
    for attempt in range(max_retries):
        logging.info(
            'HTTP GET %s (attempt %d/%d)',
            url,
            attempt + 1,
            max_retries,
        )
        response: requests.Response | None = None
        try:
            response = session.get(url, timeout=timeout)
            status = response.status_code
            if status in TRANSIENT_HTTP_STATUS_CODES:
                raise requests.HTTPError(
                    f'Transient HTTP {status} from GET {url}',
                    response=response,
                )
            response.raise_for_status()
            content = response.content
            if not content:
                raise ValueError(f'Empty response body from GET {url}')
            _check_not_soft_404(content, url)
        except ValueError:
            if response is not None and err_prefix:
                _save_error_response(
                    f'{err_prefix}.attempt_{attempt + 1}.error', response, url)
            raise
        except (
                requests.exceptions.Timeout,
                requests.exceptions.ConnectionError,
                requests.exceptions.ChunkedEncodingError,
                requests.HTTPError,
        ) as err:
            resp = getattr(err, 'response', None)
            save_resp = resp if resp is not None else response
            if save_resp is not None and err_prefix:
                _save_error_response(
                    f'{err_prefix}.attempt_{attempt + 1}.error', save_resp, url)
            if (resp is not None and
                    resp.status_code not in TRANSIENT_HTTP_STATUS_CODES):
                logging.error(
                    'Permanent HTTP %d from GET %s',
                    resp.status_code,
                    url,
                )
                raise RuntimeError(
                    f'Permanent HTTP {resp.status_code} from GET {url}'
                ) from err
            last_error = err
            if attempt + 1 < max_retries:
                sleep_s = backoff_secs * (2**attempt)
                logging.warning(
                    'Transient failure on GET %s (attempt %d/%d): %s; '
                    'retrying in %.1fs',
                    url,
                    attempt + 1,
                    max_retries,
                    err,
                    sleep_s,
                )
                time.sleep(sleep_s)
            continue

        if response_path:
            atomic_write_bytes(response_path, content)
            logging.info(
                'Saved raw GET response (%d bytes) from %s to %s',
                len(content),
                url,
                response_path,
            )
        logging.info(
            'HTTP GET %s succeeded (status=%d, bytes=%d)',
            url,
            status,
            len(content),
        )
        return content
    logging.error(
        'GET %s failed after %d attempts: %s',
        url,
        max_retries,
        last_error,
    )
    raise RuntimeError(
        f'GET {url} failed after {max_retries} attempts') from last_error


def parse_available_years_html(dropdown_html: str) -> list[int]:
    """Extracts sorted available ACS-ED 5-year end years from dropdown HTML.

    Args:
        dropdown_html: HTML snippet returned by NCES DatasetDropdown.

    Returns:
        Sorted unique list of 4-digit release end years.

    Raises:
        ValueError: If no acsProfile/<year> options are found in the HTML.
    """
    years = sorted({int(m) for m in _OPTION_YEAR_RE.findall(dropdown_html)})
    if not years:
        raise ValueError('Failed to parse any acsProfile/<year> options from '
                         f'DatasetDropdown HTML: {dropdown_html[:300]!r}')
    return years


def discover_available_years(
    session: requests.Session,
    start_year: int = DEFAULT_START_YEAR,
    end_year: int = 0,
    metadata_dir: str | None = None,
    error_dir: str | None = None,
) -> list[int]:
    """Queries NCES EDGE DatasetDropdown for published ACS-ED 5-year releases.

    Args:
        session: Reusable requests.Session.
        start_year: Earliest release end year to include (inclusive).
        end_year: Latest release end year to include (inclusive), or <= 0 to
            include all published years through the latest available.
        metadata_dir: Optional directory to save the raw DatasetDropdown JSON
            response as dataset_dropdown.json.
        error_dir: Optional directory to save failed DatasetDropdown response
            bodies as dataset_dropdown.json.attempt_<n>.error.

    Returns:
        Sorted list of matching 4-digit release end years.

    Raises:
        ValueError: If the dropdown payload is malformed or no years fall
            within [start_year, end_year].
    """
    response_path = (os.path.join(metadata_dir, 'dataset_dropdown.json')
                     if metadata_dir else None)
    error_path_prefix = (os.path.join(error_dir, 'dataset_dropdown.json')
                         if error_dir else None)
    data = post_json_with_retry(
        session,
        DATASET_DROPDOWN_URL,
        payload={'sListType': 'tables'},
        response_path=response_path,
        error_path_prefix=error_path_prefix,
    )
    dropdown_html = data.get('dropdownHtml', '')
    if not dropdown_html:
        raise ValueError(
            f'DatasetDropdown response missing dropdownHtml: {data}')
    all_years = parse_available_years_html(dropdown_html)
    selected = [
        yr for yr in all_years
        if yr >= start_year and (end_year <= 0 or yr <= end_year)
    ]
    if not selected:
        raise ValueError(
            f'No available ACS-ED years found in range '
            f'[{start_year}, {end_year or "latest"}]; available={all_years}')
    logging.info('Discovered ACS-ED years: %s (all available: %s)', selected,
                 all_years)
    return selected


def request_and_download_table_zip(
    session: requests.Session,
    year: int,
    pop_code: str,
    table_code: str,
    metadata_dir: str | None = None,
    error_dir: str | None = None,
) -> bytes:
    """Requests a full-US school district table export ZIP and downloads it.

    Args:
        session: Reusable requests.Session.
        year: 4-digit ACS-ED 5-year release end year.
        pop_code: NCES iteration/population code ('105' or '205').
        table_code: ACS-ED table code (e.g., 'CDP02', 'PDP03').
        metadata_dir: Optional directory to save the raw TableExportToCSV JSON
            response as <year>_<table_code>_<pop_code>_export.json.
        error_dir: Optional directory to save failed export/download response
            bodies and invalid ZIP payloads for troubleshooting.

    Returns:
        Validated ZIP archive bytes containing the table .txt,
        RecordLayouts.xlsx, and any accompanying metadata/non-data files.

    Raises:
        ValueError: If NCES returns an empty path/filename or non-ZIP bytes.
        RuntimeError: On permanent HTTP failures or exhausted retries.
    """
    payload = {
        'iYear':
            year,
        'sDataset':
            'acsprofile',
        'sTableAttrSets': (
            f'{table_code}---{pop_code}-USSchoolDistrictAll-USSchoolDistrictAll'
        ),
    }
    stem = f'{year}_{table_code}_{pop_code}'
    export_response_path = (os.path.join(metadata_dir, f'{stem}_export.json')
                            if metadata_dir else None)
    export_error_prefix = (os.path.join(error_dir, f'{stem}_export.json')
                           if error_dir else None)
    meta = post_json_with_retry(
        session,
        TABLE_EXPORT_URL,
        payload=payload,
        response_path=export_response_path,
        error_path_prefix=export_error_prefix,
    )
    filename = (meta.get('filename') or '').strip()
    raw_path = (meta.get('path') or '').strip()
    if not filename or not raw_path:
        raise ValueError(
            f'NCES export returned empty path/filename for year={year}, '
            f'table={table_code}, pop={pop_code}: {meta}')
    web_path = raw_path.replace('\\', '/').strip('/')
    download_url = f'{NCES_BASE_URL}/{web_path}/{filename}'
    zip_error_prefix = (os.path.join(error_dir, f'{stem}.zip')
                        if error_dir else None)
    zip_bytes = download_bytes_with_retry(
        session,
        download_url,
        error_path_prefix=zip_error_prefix,
    )
    if not zipfile.is_zipfile(io.BytesIO(zip_bytes)):
        if zip_error_prefix:
            _save_error_bytes(f'{zip_error_prefix}.error', zip_bytes,
                              download_url)
        raise ValueError(
            f'Downloaded payload from {download_url} for year={year}, '
            f'table={table_code} is not a valid ZIP archive')
    return zip_bytes


def extract_zip_to_year_dir(
    zip_bytes: bytes,
    year_raw_dir: str,
    table_code: str,
) -> dict[str, str]:
    """Extracts all unaltered source files from an NCES export ZIP atomically.

    Preserves every non-directory member (including .txt, .xlsx, .pdf, and any
    other metadata or non-data files) unchanged as flat files in year_raw_dir.

    Args:
        zip_bytes: Raw ZIP archive bytes downloaded from NCES EDGE.
        year_raw_dir: Destination directory for the extracted files.
        table_code: ACS-ED table code included in validation error messages.

    Returns:
        Mapping from primary file extension ('txt', 'xlsx', and optionally
        'pdf') to extracted file paths.

    Raises:
        ValueError: If the archive does not contain exactly one .txt file or
            lacks RecordLayouts.xlsx.
    """
    os.makedirs(year_raw_dir, exist_ok=True)
    extracted: dict[str, str] = {}
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        file_members = [
            info.filename
            for info in zf.infolist()
            if not info.is_dir() and os.path.basename(
                info.filename.replace('\\', '/')) not in ('', '.', '..')
        ]
        txt_members = [m for m in file_members if m.lower().endswith('.txt')]
        xlsx_members = [m for m in file_members if m.lower().endswith('.xlsx')]
        pdf_members = [m for m in file_members if m.lower().endswith('.pdf')]
        if len(txt_members) != 1:
            raise ValueError(
                f'Expected 1 .txt table in {table_code} ZIP, found: '
                f'{file_members}')
        if not xlsx_members:
            raise ValueError(f'Missing RecordLayouts.xlsx in {table_code} ZIP: '
                             f'{file_members}')

        written_paths: dict[str, str] = {}
        for member in file_members:
            base_name = os.path.basename(member.replace('\\', '/'))
            out_path = os.path.join(year_raw_dir, base_name)
            atomic_write_bytes(out_path, zf.read(member))
            written_paths[member] = out_path

        layout_members = [
            m for m in xlsx_members
            if 'recordlayout' in os.path.basename(m.replace('\\', '/')).lower()
        ]
        primary_xlsx = layout_members[0] if layout_members else xlsx_members[0]
        extracted['txt'] = written_paths[txt_members[0]]
        extracted['xlsx'] = written_paths[primary_xlsx]
        if pdf_members:
            extracted['pdf'] = written_paths[pdf_members[0]]
    return extracted


def download_year_raw_files(
    year: int,
    raw_dir: str,
    max_workers: int = 2,
) -> tuple[str, dict[str, str]]:
    """Downloads all 5 ACS-ED tables for one year and publishes atomically.

    Downloads into a temporary staging directory under raw_dir before replacing
    <raw_dir>/<year>/ so failed or interrupted downloads never leave partial
    outputs or stale timestamped .txt files behind. Raw export metadata JSON
    and failed HTTP/ZIP payloads are written directly under <raw_dir>/metadata/
    and <raw_dir>/errors/ so they survive staging cleanup on failure.

    Args:
        year: 4-digit ACS-ED 5-year release end year.
        raw_dir: Root directory where per-year raw files are stored.
        max_workers: Maximum number of concurrent table download workers.

    Returns:
        Tuple of (xlsx_path, {table_code: txt_path}).

    Raises:
        ValueError: If RecordLayouts.xlsx is missing or an archive is invalid.
        RuntimeError: If any table download fails permanently.
    """
    start_time = time.monotonic()
    year_dir = os.path.join(raw_dir, str(year))
    metadata_dir = os.path.join(raw_dir, METADATA_SUBDIR)
    error_dir = os.path.join(raw_dir, ERRORS_SUBDIR)
    os.makedirs(raw_dir, exist_ok=True)
    staging_dir = tempfile.mkdtemp(dir=raw_dir, prefix=f'.tmp_{year}_')
    workers = max(1, min(max_workers, len(TABLE_SPECS)))
    logging.info(
        'Year %d: downloading %d tables into %s (max_workers=%d)',
        year,
        len(TABLE_SPECS),
        year_dir,
        workers,
    )

    thread_local = threading.local()
    sessions_lock = threading.Lock()
    created_sessions: list[requests.Session] = []

    def _get_thread_session() -> requests.Session:
        if not hasattr(thread_local, 'session'):
            session = build_session()
            thread_local.session = session
            with sessions_lock:
                created_sessions.append(session)
        return thread_local.session

    def _fetch_one(pop_table: tuple[str, str]) -> tuple[str, dict[str, str]]:
        pop_code, table_code = pop_table
        session = _get_thread_session()
        zip_bytes = request_and_download_table_zip(
            session,
            year,
            pop_code,
            table_code,
            metadata_dir=metadata_dir,
            error_dir=error_dir,
        )
        try:
            extracted = extract_zip_to_year_dir(zip_bytes, staging_dir,
                                                table_code)
        except (ValueError, zipfile.BadZipFile):
            _save_error_bytes(
                os.path.join(error_dir,
                             f'{year}_{table_code}_{pop_code}.zip.error'),
                zip_bytes,
                f'{TABLE_EXPORT_URL} (year={year}, table={table_code})',
            )
            raise
        return table_code, extracted

    try:
        table_txt_rel: dict[str, str] = {}
        xlsx_rel: str | None = None
        with futures.ThreadPoolExecutor(max_workers=workers) as executor:
            future_map = {
                executor.submit(_fetch_one, spec): spec for spec in TABLE_SPECS
            }
            for fut in futures.as_completed(future_map):
                table_code, extracted = fut.result()
                table_txt_rel[table_code] = os.path.basename(extracted['txt'])
                if xlsx_rel is None and 'xlsx' in extracted:
                    xlsx_rel = os.path.basename(extracted['xlsx'])

        if not xlsx_rel:
            raise ValueError(f'No RecordLayouts.xlsx found for year {year}')

        # Atomically replace the year directory contents so repeated runs are
        # clean and never leave stale timestamped .txt files behind.
        if os.path.exists(year_dir):
            backup_dir = f'{year_dir}.old_{os.getpid()}'
            if os.path.exists(backup_dir):
                shutil.rmtree(backup_dir)
            os.replace(year_dir, backup_dir)
            try:
                os.replace(staging_dir, year_dir)
            except Exception:
                os.replace(backup_dir, year_dir)
                raise
            shutil.rmtree(backup_dir)
        else:
            os.replace(staging_dir, year_dir)

        xlsx_path = os.path.join(year_dir, xlsx_rel)
        table_txt_paths = {
            tbl: os.path.join(year_dir, fname)
            for tbl, fname in table_txt_rel.items()
        }
        logging.info(
            'Year %d: downloaded and published %d tables to %s in %.1fs',
            year,
            len(table_txt_paths),
            year_dir,
            time.monotonic() - start_time,
        )
        return xlsx_path, table_txt_paths
    except Exception:
        if os.path.exists(staging_dir):
            shutil.rmtree(staging_dir)
        raise
    finally:
        for session in created_sessions:
            session.close()


def run_download(
    raw_dir: str,
    start_year: int = DEFAULT_START_YEAR,
    end_year: int = 0,
    explicit_years: Sequence[int] | None = None,
    max_workers: int = 2,
) -> list[int]:
    """Downloads unaltered raw ACS-ED tables for all target years.

    Args:
        raw_dir: Directory storing unaltered raw per-year source files.
        start_year: Earliest release end year to include when explicit_years is
            not provided.
        end_year: Latest release end year to include (<= 0 means latest
            published year) when explicit_years is not provided.
        explicit_years: Optional explicit sequence of years overriding
            start_year and end_year.
        max_workers: Maximum number of concurrent table download workers.

    Returns:
        Sorted list of downloaded release end years.
    """
    start_time = time.monotonic()
    if explicit_years:
        target_years = sorted({int(y) for y in explicit_years})
    else:
        with build_session() as session:
            target_years = discover_available_years(
                session,
                start_year=start_year,
                end_year=end_year,
                metadata_dir=os.path.join(raw_dir, METADATA_SUBDIR),
                error_dir=os.path.join(raw_dir, ERRORS_SUBDIR),
            )

    logging.info(
        'Starting ACSED5YrSurvey download: years=%s, raw_dir=%s',
        target_years,
        raw_dir,
    )
    for year in target_years:
        download_year_raw_files(year, raw_dir, max_workers=max_workers)

    logging.info(
        'Completed ACSED5YrSurvey download for %d years in %.1fs',
        len(target_years),
        time.monotonic() - start_time,
    )
    return target_years


def main(argv: Sequence[str]) -> None:
    """Entry point for CLI execution via absl.app."""
    if len(argv) > 1:
        raise app.UsageError(f'Unexpected positional arguments: {argv[1:]}')
    explicit_years = [int(y.strip()) for y in FLAGS.years if y.strip()]
    run_download(
        raw_dir=FLAGS.raw_dir,
        start_year=FLAGS.start_year,
        end_year=FLAGS.end_year,
        explicit_years=explicit_years or None,
        max_workers=FLAGS.max_workers,
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
