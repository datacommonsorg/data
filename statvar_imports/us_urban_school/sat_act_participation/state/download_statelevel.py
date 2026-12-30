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
"""Downloads legacy state SAT/ACT workbooks and 2021-22+ CRDC school CSVs.

Performs download and raw archive extraction only (no data transformation; see
preprocess_statelevel.py). Legacy Excel workbooks (~30 KB) use
util/download_util.download_file_from_url; CRDC ZIPs (up to ~832 MB) stream via
a reused requests.Session because neither util/download_util.download_file_from_url
nor util/download_util_script.py exposes Content-Type headers needed to reject
civilrightsdata.ed.gov's HTTP 200/206 text/html soft-404 responses (and
download_file_from_url buffers the full body in memory).
"""

from datetime import date
import glob
import os
import re
import shutil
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
_CRDC_ZIP_URL = (
    'https://civilrightsdata.ed.gov/assets/ocr/docs/{school_year}-crdc-data.zip'
)
_CRDC_FIRST_START_YEAR = 2021
_REQUIRED_CRDC_CYCLES = ('2021-22', '2023-24')
_SAT_ACT_CSV_RE = re.compile(r'sat.*act.*\.csv$', re.IGNORECASE)
_HTML_PREFIXES = (b'<!doctype', b'<html', b'<head', b'<body', b'<script',
                  b'<?xml')
_CHUNK_BYTES = 1024 * 1024

# Frozen legacy state-level workbooks covering SY 2011-12 through SY 2020-21.
LEGACY_DATA_SOURCES: Tuple[Tuple[str, str], ...] = (
    ('2021', 'https://docs.google.com/spreadsheets/d/'
     '1ovFJ2T0ZIpIcOZCUutE-aXiqGnXNgF1a/export?format=xlsx'),
    ('2018', 'https://civilrightsdata.ed.gov/assets/downloads/2017-2018/'
     'College-Prepatory-Exams/SAT-ACT/SAT-or-ACT-Participation-by-state.xlsx'),
    ('2016', 'https://civilrightsdata.ed.gov/assets/downloads/2015-2016/'
     'SAT-or-ACT-Participation-by-State.xlsx'),
    ('2014', 'https://civilrightsdata.ed.gov/assets/downloads/2013-2014/'
     'SAT-or-ACT-Participation-by-state.xlsx'),
    ('2012', 'https://civilrightsdata.ed.gov/assets/downloads/2011-2012/'
     'SAT%20or%20ACT/SAT-or-ACT-Participation-by-state.xlsx'),
)


class _PermanentHttpError(RuntimeError):
    """Raised for non-retryable HTTP 4xx responses (excluding 404/408/429)."""


def _define_flags() -> None:
    flags.DEFINE_string('output_dir', _DEFAULT_OUTPUT_DIR,
                        'Directory for raw legacy workbooks and crdc_raw/.')
    flags.DEFINE_integer('crdc_start_year', _CRDC_FIRST_START_YEAR,
                         'First CRDC school-year start year to probe.')
    flags.DEFINE_integer('max_start_year', 0,
                         'Optional inclusive upper bound on CRDC start year.')


def _log(level: str, msg: str, **fields) -> None:
    log_util.log_struct(level, msg, {'import_name': _IMPORT_NAME, **fields})


def _is_soft_404(status_code: int, content_type: str) -> bool:
    ctype = (content_type or '').lower()
    return status_code == 404 or (200 <= status_code < 300 and
                                  ('text/html' in ctype or
                                   'application/xhtml+xml' in ctype))


def validate_zip_file(file_path: str, label: str) -> int:
    """Validates that file_path is a non-empty ZIP/XLSX archive."""
    if not os.path.isfile(file_path) or os.path.getsize(file_path) <= 0:
        raise RuntimeError(f'Downloaded {label} is missing/empty: {file_path}')
    with open(file_path, 'rb') as fp:
        head = fp.read(256)
    if head.lstrip().lower().startswith(_HTML_PREFIXES):
        raise RuntimeError(f'Downloaded {label} is HTML/XML: {file_path}')
    if not head.startswith(b'PK\x03\x04') or not zipfile.is_zipfile(file_path):
        raise RuntimeError(f'Downloaded {label} is invalid ZIP: {file_path}')
    return os.path.getsize(file_path)


def generate_candidate_crdc_cycles(
    start_year: int = _CRDC_FIRST_START_YEAR,
    max_start_year: Optional[int] = None,
) -> List[Tuple[str, int]]:
    if start_year < _CRDC_FIRST_START_YEAR:
        raise ValueError(
            f'crdc_start_year ({start_year}) must be >= '
            f'{_CRDC_FIRST_START_YEAR} to avoid overwriting legacy outputs.')
    upper = max_start_year or date.today().year
    return [(f'{yr}-{(yr + 1) % 100:02d}', yr + 1)
            for yr in range(start_year, upper + 1)]


def find_sat_act_csv_member(namelist: Sequence[str]) -> Optional[str]:
    """Selects the school-level SAT/ACT CSV member inside a CRDC ZIP archive."""
    matches = sorted(
        n for n in namelist if '__MACOSX' not in n and '$' not in n and
        not n.endswith('/') and _SAT_ACT_CSV_RE.search(os.path.basename(n)))
    if not matches:
        return None
    for name in matches:
        lowered = f'/{name.lower()}'
        if '/sch/' in lowered or '/school/' in lowered:
            return name
    return matches[0]


def download_legacy_workbooks(
    output_dir: str,
    sources: Sequence[Tuple[str, str]] = LEGACY_DATA_SOURCES,
) -> List[str]:
    """Downloads and validates the frozen 2012-2021 legacy state Excel files."""
    os.makedirs(output_dir, exist_ok=True)
    paths: List[str] = []
    for year, url in sources:
        dest = os.path.join(output_dir, f'{year}_sat_act_participation.xlsx')
        tmp = f'{dest}.tmp'
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
            if not download_util.download_file_from_url(url,
                                                        timeout=120,
                                                        retries=3,
                                                        retry_secs=5,
                                                        output_file=tmp,
                                                        overwrite=True):
                raise RuntimeError(f'Failed downloading legacy {year}: {url}')
            size = validate_zip_file(tmp, f'legacy {year} XLSX')
            os.replace(tmp, dest)
        except Exception as exc:
            if os.path.exists(tmp):
                os.remove(tmp)
            _log('ERROR',
                 'Legacy download failed',
                 http_method='GET',
                 url=url,
                 year=year,
                 status='failed',
                 error=str(exc))
            raise
        _log('INFO',
             'Downloaded legacy workbook',
             http_method='GET',
             url=url,
             year=year,
             size_bytes=size,
             status='success')
        paths.append(dest)
    return paths


def _stream_crdc_zip(
    session: requests.Session,
    url: str,
    school_year: str,
    dest_zip: str,
    retries: int = 3,
    retry_base_secs: float = 5.0,
) -> Optional[int]:
    """Streams a CRDC ZIP to dest_zip; returns bytes, or None on 404/soft-404."""
    last_error: Optional[Exception] = None
    last_status: Optional[int] = None
    for attempt in range(retries):
        try:
            with session.get(url,
                             stream=True,
                             allow_redirects=True,
                             timeout=(30, 300)) as resp:
                ctype = resp.headers.get('Content-Type', '')
                if _is_soft_404(resp.status_code, ctype):
                    _log('INFO',
                         'CRDC ZIP unavailable',
                         http_method='GET',
                         url=url,
                         school_year=school_year,
                         http_status=resp.status_code,
                         content_type=ctype,
                         status='skipped_not_available')
                    return None
                if not (200 <= resp.status_code < 300):
                    if 400 <= resp.status_code < 500 and resp.status_code not in (
                            408, 429):
                        _log('ERROR',
                             'CRDC ZIP download failed',
                             http_method='GET',
                             url=url,
                             school_year=school_year,
                             http_status=resp.status_code,
                             status='failed')
                        raise _PermanentHttpError(
                            f'Permanent HTTP {resp.status_code} for {url}')
                    last_status = resp.status_code
                    raise requests.HTTPError(
                        f'Transient HTTP {resp.status_code} for {url}',
                        response=resp)
                with open(dest_zip, 'wb') as out_fp:
                    for chunk in resp.iter_content(_CHUNK_BYTES):
                        if chunk:
                            out_fp.write(chunk)
                size = validate_zip_file(dest_zip, f'CRDC {school_year} ZIP')
                _log('INFO',
                     'Downloaded CRDC ZIP',
                     http_method='GET',
                     url=url,
                     school_year=school_year,
                     http_status=resp.status_code,
                     size_bytes=size,
                     status='success')
                return size
        except _PermanentHttpError:
            if os.path.exists(dest_zip):
                os.remove(dest_zip)
            raise
        except (requests.RequestException, RuntimeError) as exc:
            if os.path.exists(dest_zip):
                os.remove(dest_zip)
            if not isinstance(exc, requests.HTTPError):
                last_status = None
            last_error = exc
        if attempt + 1 < retries:
            delay = retry_base_secs * (2**attempt)
            logging.warning('Retry %d/%d for %s in %.1fs: %s', attempt + 1,
                            retries, url, delay, last_error)
            time.sleep(delay)
    err_fields = {
        'http_method': 'GET',
        'url': url,
        'school_year': school_year,
        'status': 'failed',
        'error': str(last_error),
    }
    if last_status is not None:
        err_fields['http_status'] = last_status
    _log('ERROR', 'CRDC ZIP download failed', **err_fields)
    raise RuntimeError(
        f'Failed downloading CRDC {school_year} ({url}): {last_error}'
    ) from last_error


def extract_sat_act_csv(zip_path: str, dest_csv: str,
                        school_year: str) -> Tuple[str, int]:
    """Atomically extracts and validates the raw SAT/ACT CSV from zip_path."""
    tmp_csv = f'{dest_csv}.tmp'
    try:
        with zipfile.ZipFile(zip_path, 'r') as zf:
            member = find_sat_act_csv_member(zf.namelist())
            if not member:
                raise RuntimeError(f'No SAT/ACT CSV in CRDC {school_year} ZIP '
                                   f'(sample: {zf.namelist()[:10]})')
            with zf.open(member) as src, open(tmp_csv, 'wb') as dst:
                shutil.copyfileobj(src, dst, _CHUNK_BYTES)
        with open(tmp_csv, 'rb') as fp:
            header = fp.readline()
        if (not header.strip() or
                header.lstrip().lower().startswith(_HTML_PREFIXES) or
                'LEA_STATE' not in header.decode('latin1', errors='replace')):
            raise RuntimeError(f'Invalid CRDC CSV header in {tmp_csv}')
        size = os.path.getsize(tmp_csv)
        os.replace(tmp_csv, dest_csv)
        return member, size
    except Exception:
        if os.path.exists(tmp_csv):
            os.remove(tmp_csv)
        raise


def download_crdc_sat_act_csvs(
    raw_crdc_dir: str,
    start_year: int = _CRDC_FIRST_START_YEAR,
    max_start_year: Optional[int] = None,
    required_school_years: Sequence[str] = _REQUIRED_CRDC_CYCLES,
    session: Optional[requests.Session] = None,
) -> List[str]:
    """Discovers and extracts raw SAT/ACT CSVs from 2021-22+ CRDC ZIPs."""
    cycles = generate_candidate_crdc_cycles(start_year, max_start_year)
    os.makedirs(raw_crdc_dir, exist_ok=True)
    for old_csv in glob.glob(
            os.path.join(raw_crdc_dir, '*_crdc_sat_act_school.csv')):
        os.remove(old_csv)
    required, found, extracted = set(required_school_years), set(), []
    owns_session = session is None
    active_session = session or requests.Session()
    try:
        for school_year, final_year in cycles:
            url = _CRDC_ZIP_URL.format(school_year=school_year)
            fd, tmp_zip = tempfile.mkstemp(prefix=f'crdc_{school_year}_',
                                           suffix='.zip',
                                           dir=raw_crdc_dir)
            os.close(fd)
            try:
                if _stream_crdc_zip(active_session, url, school_year,
                                    tmp_zip) is None:
                    if school_year in required:
                        raise RuntimeError(
                            f'Required CRDC cycle {school_year} unavailable: '
                            f'{url}')
                    continue
                dest_csv = os.path.join(
                    raw_crdc_dir, f'{final_year}_crdc_sat_act_school.csv')
                member, size = extract_sat_act_csv(tmp_zip, dest_csv,
                                                   school_year)
                _log('INFO',
                     'Extracted CRDC CSV',
                     school_year=school_year,
                     zip_member=member,
                     output_path=dest_csv,
                     size_bytes=size,
                     status='extracted')
                extracted.append(dest_csv)
                found.add(school_year)
            finally:
                if os.path.exists(tmp_zip):
                    os.remove(tmp_zip)
    finally:
        if owns_session:
            active_session.close()
    missing = sorted(required - found)
    if missing or not extracted:
        raise RuntimeError(f'Missing required CRDC cycles {missing}')
    return extracted


def download_all(
    output_dir: str = _DEFAULT_OUTPUT_DIR,
    crdc_start_year: int = _CRDC_FIRST_START_YEAR,
    max_start_year: Optional[int] = None,
) -> Dict[str, List[str]]:
    resolved = (output_dir if os.path.isabs(output_dir) else os.path.join(
        _MODULE_DIR, output_dir))
    legacy = download_legacy_workbooks(resolved)
    crdc = download_crdc_sat_act_csvs(os.path.join(resolved, 'crdc_raw'),
                                      crdc_start_year, max_start_year or None)
    logging.info('Downloaded %d legacy workbooks and %d CRDC CSVs into %s',
                 len(legacy), len(crdc), resolved)
    return {'legacy_xlsx': legacy, 'crdc_csv': crdc}


def main(_) -> None:
    log_util.configure_logging(enable_cloud_logging=True)
    download_all(_FLAGS.output_dir, _FLAGS.crdc_start_year,
                 _FLAGS.max_start_year or None)


if __name__ == '__main__':
    _define_flags()
    app.run(main)
