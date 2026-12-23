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
"""Downloads legacy state Excel files and newer CRDC public-use SAT/ACT CSVs.

This script performs download and raw archive extraction only (no data
aggregation or transformation; see preprocess_statelevel.py).

Sources:
  1. Legacy pre-tabulated OCR state-level Excel workbooks for school years
     2011-12 through 2020-21 (observationDate 2012..2021). OCR stopped
     publishing standalone state-level Excel workbooks after 2017-18 (with
     2020-21 staged from OCR's published summary workbook). Keeping these
     historical files unchanged preserves exact parity with live historical KG
     observations.
  2. Biennial CRDC public-use ZIP archives on civilrightsdata.ed.gov for
     2021-22 (2022), 2023-24 (2024), and future cycles discovered dynamically
     through the current calendar year. Raw `SAT and ACT.csv` files are
     extracted unchanged into `<output_dir>/crdc_raw/`.

Note on HTTP client choice:
  Legacy Excel workbooks (~30 KB) use shared util/download_util.py. CRDC
  public-use ZIP archives (up to ~800 MB for 2021-22-crdc-data.zip) stream to
  a temporary file on disk using a reused requests.Session because
  util/download_util.download_file_from_url buffers the full response body in
  memory and does not expose response Content-Type headers needed to detect
  civilrightsdata.ed.gov's Angular SPA HTTP 200/206 text/html soft-404 pages.
"""

from datetime import date
import os
import re
import sys
import tempfile
import time
from typing import Dict, List, Optional, Sequence, Tuple
import zipfile

from absl import app
from absl import flags
from absl import logging
import requests

_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_MODULE_DIR, '..', '..', '..', '..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from util import download_util
from util import log_util

_FLAGS = flags.FLAGS

_IMPORT_NAME = 'US_SAT_ACT_Participation_state'
_DEFAULT_OUTPUT_DIR = 'input_files_state'
_CRDC_RAW_SUBDIR = 'crdc_raw'

_CRDC_ZIP_URL_TEMPLATE = (
    'https://civilrightsdata.ed.gov/assets/ocr/docs/{school_year}-crdc-data.zip'
)
_CRDC_FIRST_START_YEAR = 2021
# Published CRDC cycles known to contain SCH/SAT and ACT.csv; if any of these
# disappears or fails to download, the job must fail loudly rather than produce
# partial output.
_REQUIRED_CRDC_SCHOOL_YEARS = ('2021-22', '2023-24')

_SAT_ACT_CSV_PATTERN = re.compile(r'sat.*act.*\.csv$', re.IGNORECASE)
_ZIP_MAGIC_PREFIX = b'PK\x03\x04'
_HTML_ERROR_PREFIXES = (
    b'<!doctype',
    b'<html',
    b'<head',
    b'<body',
    b'<script',
    b'<?xml',
)
_HTML_CONTENT_TYPES = ('text/html', 'application/xhtml+xml')

_LEGACY_DOWNLOAD_TIMEOUT_SECS = 120
_LEGACY_DOWNLOAD_RETRIES = 3
_LEGACY_DOWNLOAD_RETRY_SECS = 5

_CRDC_PROBE_TIMEOUT_SECS = 30
_CRDC_STREAM_TIMEOUT = (30, 300)
_CRDC_DOWNLOAD_RETRIES = 3
_CRDC_RETRY_BASE_SECS = 5
_STREAM_CHUNK_BYTES = 1024 * 1024  # 1 MiB

# Frozen legacy state-level workbooks covering SY 2011-12 through SY 2020-21.
LEGACY_DATA_SOURCES: Tuple[Dict[str, str], ...] = (
    {
        'year': '2021',
        'url': 'https://docs.google.com/spreadsheets/d/'
               '1ovFJ2T0ZIpIcOZCUutE-aXiqGnXNgF1a/export?format=xlsx',
    },
    {
        'year': '2018',
        'url': 'https://civilrightsdata.ed.gov/assets/downloads/2017-2018/'
               'College-Prepatory-Exams/SAT-ACT/'
               'SAT-or-ACT-Participation-by-state.xlsx',
    },
    {
        'year': '2016',
        'url': 'https://civilrightsdata.ed.gov/assets/downloads/2015-2016/'
               'SAT-or-ACT-Participation-by-State.xlsx',
    },
    {
        'year': '2014',
        'url': 'https://civilrightsdata.ed.gov/assets/downloads/2013-2014/'
               'SAT-or-ACT-Participation-by-state.xlsx',
    },
    {
        'year': '2012',
        'url': 'https://civilrightsdata.ed.gov/assets/downloads/2011-2012/'
               'SAT%20or%20ACT/SAT-or-ACT-Participation-by-state.xlsx',
    },
)


def _define_flags() -> None:
    """Defines command-line flags for this script."""
    flags.DEFINE_string(
        'output_dir',
        _DEFAULT_OUTPUT_DIR,
        'Directory where raw legacy Excel files and crdc_raw/ CSVs are saved.',
    )
    flags.DEFINE_integer(
        'crdc_start_year',
        _CRDC_FIRST_START_YEAR,
        'First CRDC school-year start year to probe for public-use ZIPs.',
    )
    flags.DEFINE_integer(
        'max_start_year',
        0,
        'Optional inclusive upper bound on CRDC school-year start year '
        '(0 defaults to current calendar year).',
    )


def _resolve_dir(path: str) -> str:
    """Resolves relative paths against this script's directory."""
    return path if os.path.isabs(path) else os.path.join(_MODULE_DIR, path)


def _is_html_content_type(content_type: str) -> bool:
    """Returns True when an HTTP Content-Type indicates an HTML/soft-404 page."""
    lowered = (content_type or '').lower()
    return any(ct in lowered for ct in _HTML_CONTENT_TYPES)


def validate_zip_or_xlsx_file(file_path: str, expected_label: str) -> int:
    """Validates that file_path is a non-empty valid ZIP/XLSX archive.

    Args:
        file_path: Path to the downloaded file.
        expected_label: Human-readable label for error messages.

    Returns:
        File size in bytes.

    Raises:
        RuntimeError: If the file is missing, empty, HTML/XML soft-404, or
            not a valid ZIP archive.
    """
    if not os.path.isfile(file_path):
        raise RuntimeError(
            f'Downloaded {expected_label} does not exist: {file_path}')
    size_bytes = os.path.getsize(file_path)
    if size_bytes <= 0:
        raise RuntimeError(
            f'Downloaded {expected_label} is empty (0 bytes): {file_path}')
    with open(file_path, 'rb') as fp:
        head = fp.read(256)
    stripped = head.lstrip().lower()
    if stripped.startswith(_HTML_ERROR_PREFIXES):
        raise RuntimeError(
            f'Downloaded {expected_label} appears to be HTML/XML (soft-404): '
            f'{file_path}')
    if not head.startswith(_ZIP_MAGIC_PREFIX) or not zipfile.is_zipfile(
            file_path):
        raise RuntimeError(
            f'Downloaded {expected_label} is not a valid ZIP/XLSX archive: '
            f'{file_path}')
    return size_bytes


def validate_extracted_csv(file_path: str) -> int:
    """Validates that an extracted CRDC CSV is non-empty and has LEA_STATE.

    Args:
        file_path: Path to the extracted CSV file.

    Returns:
        File size in bytes.

    Raises:
        RuntimeError: If the file is empty, HTML/XML, or lacks LEA_STATE.
    """
    if not os.path.isfile(file_path):
        raise RuntimeError(f'Extracted CRDC CSV does not exist: {file_path}')
    size_bytes = os.path.getsize(file_path)
    if size_bytes <= 0:
        raise RuntimeError(f'Extracted CRDC CSV is empty: {file_path}')
    with open(file_path, 'rb') as fp:
        first_line = fp.readline()
    stripped = first_line.lstrip().lower()
    if not stripped or stripped.startswith(_HTML_ERROR_PREFIXES):
        raise RuntimeError(
            f'Extracted CRDC CSV has invalid/HTML header: {file_path}')
    header_text = first_line.decode('latin1', errors='replace')
    if 'LEA_STATE' not in header_text:
        raise RuntimeError(
            f'Extracted CRDC CSV missing LEA_STATE header column: {file_path}')
    return size_bytes


def generate_candidate_crdc_cycles(
    start_year: int = _CRDC_FIRST_START_YEAR,
    max_start_year: Optional[int] = None,
) -> List[Tuple[str, int]]:
    """Generates candidate CRDC school-year keys and ending observation years.

    Probes every calendar start year from start_year through max_start_year
    (inclusive) so future releases are picked up even if OCR shifts between odd
    and even collection cycles (as occurred in 2020-21).

    Args:
        start_year: First school-year start year (e.g., 2021 for '2021-22').
        max_start_year: Last school-year start year to probe; defaults to the
            current calendar year.

    Returns:
        Ordered list of (school_year_key, final_year) tuples, e.g.
        [('2021-22', 2022), ('2022-23', 2023), ('2023-24', 2024), ...].
    """
    upper = max_start_year if max_start_year else date.today().year
    cycles: List[Tuple[str, int]] = []
    for yr in range(start_year, upper + 1):
        end_year = yr + 1
        school_year = f'{yr}-{end_year % 100:02d}'
        cycles.append((school_year, end_year))
    return cycles


def find_sat_act_csv_member(namelist: Sequence[str]) -> Optional[str]:
    """Selects the school-level SAT/ACT CSV member inside a CRDC ZIP archive.

    Args:
        namelist: Member paths returned by ZipFile.namelist().

    Returns:
        Matching ZIP member path, or None if not found.
    """
    candidates = []
    for name in namelist:
        if '__MACOSX' in name or '$' in name or name.endswith('/'):
            continue
        if _SAT_ACT_CSV_PATTERN.search(name):
            candidates.append(name)
    if not candidates:
        return None
    # Prefer school-level paths (`SCH/` or `School/`) if multiple files match.
    for name in candidates:
        lowered = name.lower()
        if lowered.startswith('sch/') or '/school/' in lowered:
            return name
    return candidates[0]


def download_legacy_workbooks(
    output_dir: str,
    sources: Sequence[Dict[str, str]] = LEGACY_DATA_SOURCES,
) -> List[str]:
    """Downloads and validates the frozen legacy 2012-2021 state Excel files.

    Args:
        output_dir: Directory where `<year>_sat_act_participation.xlsx` files
            are written.
        sources: Sequence of {'year': ..., 'url': ...} dicts.

    Returns:
        List of downloaded file paths.

    Raises:
        RuntimeError: If any legacy workbook fails to download or validate.
    """
    os.makedirs(output_dir, exist_ok=True)
    downloaded_paths: List[str] = []

    for item in sources:
        year = item['year']
        url = item['url']
        dest_path = os.path.join(output_dir,
                                 f'{year}_sat_act_participation.xlsx')
        tmp_path = f'{dest_path}.tmp'

        log_util.log_struct(
            'INFO',
            'Downloading legacy state SAT/ACT workbook',
            {
                'import_name': _IMPORT_NAME,
                'http_method': 'GET',
                'url': url,
                'year': year,
                'output_path': dest_path,
                'status': 'started',
            },
        )
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            result = download_util.download_file_from_url(
                url,
                timeout=_LEGACY_DOWNLOAD_TIMEOUT_SECS,
                retries=_LEGACY_DOWNLOAD_RETRIES,
                retry_secs=_LEGACY_DOWNLOAD_RETRY_SECS,
                output_file=tmp_path,
                overwrite=True,
            )
            if not result:
                raise RuntimeError(
                    f'Failed to download legacy {year} workbook from {url}')
            size_bytes = validate_zip_or_xlsx_file(
                tmp_path, f'legacy {year} XLSX workbook')
            os.replace(tmp_path, dest_path)
        except Exception as exc:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            log_util.log_struct(
                'ERROR',
                'Failed to download legacy state SAT/ACT workbook',
                {
                    'import_name': _IMPORT_NAME,
                    'http_method': 'GET',
                    'url': url,
                    'year': year,
                    'output_path': dest_path,
                    'status': 'failed',
                    'error': str(exc),
                },
            )
            raise

        log_util.log_struct(
            'INFO',
            'Downloaded legacy state SAT/ACT workbook',
            {
                'import_name': _IMPORT_NAME,
                'http_method': 'GET',
                'url': url,
                'year': year,
                'output_path': dest_path,
                'size_bytes': size_bytes,
                'status': 'success',
            },
        )
        downloaded_paths.append(dest_path)

    return downloaded_paths


def probe_crdc_zip_available(
    session: requests.Session,
    url: str,
    school_year: str,
    retries: int = _CRDC_DOWNLOAD_RETRIES,
    retry_base_secs: float = _CRDC_RETRY_BASE_SECS,
) -> bool:
    """Probes whether a CRDC public-use ZIP URL exists and is not a soft-404.

    civilrightsdata.ed.gov is an Angular SPA that serves HTTP 200/206 text/html
    for missing archive URLs. Both HTTP status and Content-Type are checked.

    Args:
        session: Reused requests.Session for connection pooling.
        url: Candidate CRDC ZIP URL.
        school_year: School year string (e.g., '2023-24') for logging.
        retries: Max attempts for transient errors.
        retry_base_secs: Initial backoff delay in seconds.

    Returns:
        True if the URL responds with a non-HTML 2xx status; False if 404 or
        HTML soft-404.

    Raises:
        RuntimeError: On persistent HTTP 5xx, 403/4xx (other than 404), or
            network errors after retries.
    """
    last_error: Optional[Exception] = None
    for attempt in range(retries):
        try:
            resp = session.head(
                url,
                allow_redirects=True,
                timeout=_CRDC_PROBE_TIMEOUT_SECS,
            )
            status_code = resp.status_code
            content_type = resp.headers.get('Content-Type', '')

            if status_code == 404 or (200 <= status_code < 300 and
                                      _is_html_content_type(content_type)):
                log_util.log_struct(
                    'INFO',
                    'CRDC public-use ZIP not available for school year',
                    {
                        'import_name': _IMPORT_NAME,
                        'http_method': 'HEAD',
                        'url': url,
                        'school_year': school_year,
                        'http_status': status_code,
                        'content_type': content_type,
                        'status': 'skipped_not_available',
                    },
                )
                return False

            if 200 <= status_code < 300:
                log_util.log_struct(
                    'INFO',
                    'CRDC public-use ZIP available',
                    {
                        'import_name': _IMPORT_NAME,
                        'http_method': 'HEAD',
                        'url': url,
                        'school_year': school_year,
                        'http_status': status_code,
                        'content_type': content_type,
                        'content_length': resp.headers.get('Content-Length'),
                        'last_modified': resp.headers.get('Last-Modified'),
                        'status': 'available',
                    },
                )
                return True

            if 400 <= status_code < 500 and status_code not in (408, 429):
                raise RuntimeError(
                    f'Permanent HTTP {status_code} probing CRDC ZIP '
                    f'{school_year} ({url})')

            last_error = RuntimeError(
                f'Transient HTTP {status_code} probing CRDC ZIP '
                f'{school_year} ({url})')
        except requests.RequestException as exc:
            last_error = exc

        if attempt + 1 < retries:
            delay = retry_base_secs * (2**attempt)
            logging.warning(
                'Retry %d/%d probing %s after %.1fs due to: %s',
                attempt + 1,
                retries,
                url,
                delay,
                last_error,
            )
            time.sleep(delay)

    log_util.log_struct(
        'ERROR',
        'Failed probing CRDC public-use ZIP after retries',
        {
            'import_name': _IMPORT_NAME,
            'http_method': 'HEAD',
            'url': url,
            'school_year': school_year,
            'status': 'failed',
            'error': str(last_error),
        },
    )
    raise RuntimeError(
        f'Failed probing CRDC ZIP for {school_year} ({url}) after '
        f'{retries} attempts: {last_error}') from last_error


def _stream_download_zip(
    session: requests.Session,
    url: str,
    school_year: str,
    dest_zip_path: str,
    retries: int = _CRDC_DOWNLOAD_RETRIES,
    retry_base_secs: float = _CRDC_RETRY_BASE_SECS,
) -> Optional[int]:
    """Streams a CRDC ZIP archive to dest_zip_path with retries & validation.

    Returns:
        Size in bytes on success, or None if the GET response is a 404 or
        HTML soft-404.

    Raises:
        RuntimeError: On persistent HTTP/network failures or corrupt archives.
    """
    last_error: Optional[Exception] = None
    for attempt in range(retries):
        try:
            with session.get(
                    url,
                    stream=True,
                    allow_redirects=True,
                    timeout=_CRDC_STREAM_TIMEOUT,
            ) as resp:
                status_code = resp.status_code
                content_type = resp.headers.get('Content-Type', '')

                if status_code == 404 or (200 <= status_code < 300 and
                                          _is_html_content_type(content_type)):
                    log_util.log_struct(
                        'INFO',
                        'CRDC ZIP GET returned 404/HTML soft-404; skipping',
                        {
                            'import_name': _IMPORT_NAME,
                            'http_method': 'GET',
                            'url': url,
                            'school_year': school_year,
                            'http_status': status_code,
                            'content_type': content_type,
                            'status': 'skipped_not_available',
                        },
                    )
                    return None

                if not (200 <= status_code < 300):
                    if 400 <= status_code < 500 and status_code not in (408,
                                                                        429):
                        raise RuntimeError(
                            f'Permanent HTTP {status_code} downloading CRDC '
                            f'ZIP {school_year} ({url})')
                    raise requests.HTTPError(
                        f'Transient HTTP {status_code} downloading {url}',
                        response=resp,
                    )

                with open(dest_zip_path, 'wb') as out_fp:
                    for chunk in resp.iter_content(
                            chunk_size=_STREAM_CHUNK_BYTES):
                        if chunk:
                            out_fp.write(chunk)

                size_bytes = validate_zip_or_xlsx_file(
                    dest_zip_path, f'CRDC {school_year} ZIP')
                log_util.log_struct(
                    'INFO',
                    'Downloaded CRDC public-use ZIP archive',
                    {
                        'import_name': _IMPORT_NAME,
                        'http_method': 'GET',
                        'url': url,
                        'school_year': school_year,
                        'http_status': status_code,
                        'content_type': content_type,
                        'size_bytes': size_bytes,
                        'status': 'success',
                    },
                )
                return size_bytes
        except (requests.RequestException, RuntimeError) as exc:
            if os.path.exists(dest_zip_path):
                os.remove(dest_zip_path)
            if isinstance(exc, RuntimeError) and 'Permanent HTTP' in str(exc):
                raise
            last_error = exc

        if attempt + 1 < retries:
            delay = retry_base_secs * (2**attempt)
            logging.warning(
                'Retry %d/%d downloading %s after %.1fs due to: %s',
                attempt + 1,
                retries,
                url,
                delay,
                last_error,
            )
            time.sleep(delay)

    log_util.log_struct(
        'ERROR',
        'Failed downloading CRDC public-use ZIP after retries',
        {
            'import_name': _IMPORT_NAME,
            'http_method': 'GET',
            'url': url,
            'school_year': school_year,
            'status': 'failed',
            'error': str(last_error),
        },
    )
    raise RuntimeError(
        f'Failed downloading CRDC ZIP for {school_year} ({url}) after '
        f'{retries} attempts: {last_error}') from last_error


def extract_sat_act_csv_from_zip(
    zip_path: str,
    dest_csv_path: str,
    school_year: str,
) -> Tuple[str, int]:
    """Extracts the raw SAT/ACT CSV member from zip_path atomically.

    Args:
        zip_path: Path to the downloaded CRDC ZIP archive.
        dest_csv_path: Final destination path for the unmodified raw CSV.
        school_year: School year string for logging/errors.

    Returns:
        Tuple of (matched_member_name, extracted_size_bytes).

    Raises:
        RuntimeError: If no matching SAT/ACT CSV member exists or the extracted
            CSV fails validation.
    """
    tmp_csv_path = f'{dest_csv_path}.tmp'
    try:
        with zipfile.ZipFile(zip_path, 'r') as zf:
            member = find_sat_act_csv_member(zf.namelist())
            if not member:
                raise RuntimeError(
                    f'No SAT/ACT CSV found in CRDC {school_year} ZIP '
                    f'(sample members: {zf.namelist()[:10]})')
            with zf.open(member, 'r') as src_fp, open(tmp_csv_path,
                                                      'wb') as dst_fp:
                while True:
                    chunk = src_fp.read(_STREAM_CHUNK_BYTES)
                    if not chunk:
                        break
                    dst_fp.write(chunk)
        size_bytes = validate_extracted_csv(tmp_csv_path)
        os.replace(tmp_csv_path, dest_csv_path)
        return member, size_bytes
    except Exception:
        if os.path.exists(tmp_csv_path):
            os.remove(tmp_csv_path)
        raise


def download_crdc_sat_act_csvs(
    raw_crdc_dir: str,
    start_year: int = _CRDC_FIRST_START_YEAR,
    max_start_year: Optional[int] = None,
    required_school_years: Sequence[str] = _REQUIRED_CRDC_SCHOOL_YEARS,
    session: Optional[requests.Session] = None,
) -> List[str]:
    """Discovers and extracts raw SAT/ACT CSVs from biennial CRDC ZIPs.

    Args:
        raw_crdc_dir: Output directory for `<final_year>_crdc_sat_act_school.csv`.
        start_year: First CRDC start year to check (default 2021 for 2021-22).
        max_start_year: Inclusive upper bound on start year (defaults to current
            calendar year).
        required_school_years: School-year keys that must succeed.
        session: Optional pre-configured requests.Session (created if None).

    Returns:
        List of extracted raw CSV paths.

    Raises:
        RuntimeError: If any required cycle is missing or fails, or if zero
            CRDC CSVs are extracted overall.
    """
    os.makedirs(raw_crdc_dir, exist_ok=True)
    cycles = generate_candidate_crdc_cycles(start_year, max_start_year)
    required_set = set(required_school_years)
    extracted_paths: List[str] = []
    downloaded_school_years = set()

    owns_session = session is None
    active_session = session or requests.Session()
    try:
        for school_year, final_year in cycles:
            url = _CRDC_ZIP_URL_TEMPLATE.format(school_year=school_year)
            if not probe_crdc_zip_available(active_session, url, school_year):
                if school_year in required_set:
                    raise RuntimeError(
                        f'Required CRDC cycle {school_year} is unavailable '
                        f'at {url}')
                continue

            dest_csv_path = os.path.join(
                raw_crdc_dir, f'{final_year}_crdc_sat_act_school.csv')
            tmp_zip_fd, tmp_zip_path = tempfile.mkstemp(
                prefix=f'crdc_{school_year}_', suffix='.zip', dir=raw_crdc_dir)
            os.close(tmp_zip_fd)
            try:
                zip_size = _stream_download_zip(active_session, url,
                                                school_year, tmp_zip_path)
                if zip_size is None:
                    if school_year in required_set:
                        raise RuntimeError(
                            f'Required CRDC cycle {school_year} returned '
                            f'404/soft-404 on GET ({url})')
                    continue
                member, csv_size = extract_sat_act_csv_from_zip(
                    tmp_zip_path, dest_csv_path, school_year)
                log_util.log_struct(
                    'INFO',
                    'Extracted raw CRDC SAT/ACT school CSV',
                    {
                        'import_name': _IMPORT_NAME,
                        'url': url,
                        'school_year': school_year,
                        'final_year': final_year,
                        'zip_member': member,
                        'output_path': dest_csv_path,
                        'size_bytes': csv_size,
                        'status': 'extracted',
                    },
                )
                extracted_paths.append(dest_csv_path)
                downloaded_school_years.add(school_year)
            finally:
                if os.path.exists(tmp_zip_path):
                    os.remove(tmp_zip_path)
    finally:
        if owns_session:
            active_session.close()

    missing_required = sorted(required_set - downloaded_school_years)
    if missing_required:
        raise RuntimeError(
            f'Missing required CRDC cycles after download: {missing_required}')
    if not extracted_paths:
        raise RuntimeError(
            'No CRDC public-use SAT/ACT CSVs were downloaded for cycles '
            f'{cycles}')
    return extracted_paths


def download_all(
    output_dir: str = _DEFAULT_OUTPUT_DIR,
    crdc_start_year: int = _CRDC_FIRST_START_YEAR,
    max_start_year: Optional[int] = None,
) -> Dict[str, List[str]]:
    """Downloads legacy state workbooks and dynamic CRDC school CSVs."""
    resolved_dir = _resolve_dir(output_dir)
    raw_crdc_dir = os.path.join(resolved_dir, _CRDC_RAW_SUBDIR)

    legacy_paths = download_legacy_workbooks(resolved_dir)
    crdc_paths = download_crdc_sat_act_csvs(
        raw_crdc_dir,
        start_year=crdc_start_year,
        max_start_year=max_start_year or None,
    )
    logging.info(
        'Downloaded %d legacy Excel workbooks and %d CRDC raw CSVs into %s',
        len(legacy_paths),
        len(crdc_paths),
        resolved_dir,
    )
    return {'legacy_xlsx': legacy_paths, 'crdc_csv': crdc_paths}


def main(_) -> None:
    log_util.configure_logging(enable_cloud_logging=True)
    download_all(
        output_dir=_FLAGS.output_dir,
        crdc_start_year=_FLAGS.crdc_start_year,
        max_start_year=_FLAGS.max_start_year or None,
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
