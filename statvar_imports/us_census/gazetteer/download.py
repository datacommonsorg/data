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
"""Downloads US Census Gazetteer national archives and historical surface area CSVs.

Discovers {YYYY}_Gazetteer/ directories on Census.gov for YYYY >= --start_year
(or explicit --years), fetches the 12 in-scope national ZIP files per year,
verifies archive integrity, extracts raw .txt files atomically without any
modification or reformatting, and downloads unchanged 2018/2025 baseline CSVs
from GCS.
"""

import argparse
from html.parser import HTMLParser
import os
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Dict, List, Optional, Sequence, Tuple
import urllib.parse
import zipfile

from google.api_core import exceptions as gcp_exceptions
from google.auth import exceptions as gauth_exceptions
import requests

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, '..', '..', '..'))
_UTIL_DIR = os.path.join(_REPO_ROOT, 'util')
for _path in (_REPO_ROOT, _UTIL_DIR):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from util import file_util
from util import log_util
from util import redaction

CENSUS_GAZETTEER_BASE_URL = (
    'https://www2.census.gov/geo/docs/maps-data/data/gazetteer/')
DEFAULT_START_YEAR = 2026
DEFAULT_OUTPUT_DIR = os.path.join(_SCRIPT_DIR, 'artifacts',
                                  'USCensusGeos_SurfaceArea', 'input_files')
DEFAULT_HISTORICAL_DIR = os.path.join(DEFAULT_OUTPUT_DIR, 'historical')

DEFAULT_TIMEOUT_SECS = (15, 60)
DEFAULT_MAX_RETRIES = 3
DEFAULT_BACKOFF_SECS = 2.0
_CHUNK_SIZE = 1024 * 1024

EXPECTED_NATIONAL_SUFFIXES: Tuple[str, ...] = (
    'state',
    'counties',
    'cousubs',
    'place',
    'tracts',
    'cbsa',
    'elsd',
    'scsd',
    'unsd',
    'sdadm',
    'zcta',
)
CD_CATEGORY = 'CDs'
CORE_HISTORIC_CATEGORIES = frozenset((
    'counties',
    'cousubs',
    'place',
    'tracts',
    'elsd',
    'scsd',
    'unsd',
    'zcta',
    CD_CATEGORY,
))
REQUIRED_CATEGORIES = frozenset((*EXPECTED_NATIONAL_SUFFIXES, CD_CATEGORY))

BLOCKLIST_SUFFIXES = frozenset({
    'aiannh',
    'aiannhrt',
    'aiannht',
    'aiannhr',
    'aiannh_hhl',
    'aiannh_ORTL',
    'sldl',
    'sldu',
    'ua',
})

HISTORICAL_SOURCES: Dict[str, str] = {
    '2018_surface_area.csv':
        'gs://unresolved_mcf/census/computed_area/historic/surface_area.csv',
    '2025_surface_area.csv':
        'gs://unresolved_mcf/census/computed_area/20260929/surface_area.csv',
}

YEAR_DIR_RE = re.compile(r'^(\d{4})_Gazetteer$')
NATIONAL_ZIP_RE = re.compile(r'^\d{4}_Gaz_([A-Za-z0-9_]+)_national\.zip$')
CD_ZIP_RE = re.compile(r'^\d{4}_Gaz_\d+CDs_national\.zip$')
_TITLE_RE = re.compile(r'<title[^>]*>(.*?)</title>', re.IGNORECASE | re.DOTALL)
_SOFT_404_PHRASES = (
    'page not found',
    'file not found',
    'the requested url was not found',
    'error 404',
    'http 404',
    '404 not found',
    'access denied',
)
_HTML_PREFIXES = (
    b'<!doctype html',
    b'<html',
    b'<head',
    b'<title',
    b'<body',
)


class _AnchorHrefParser(HTMLParser):
    """Collects href targets from HTML anchor tags."""

    def __init__(self):
        super().__init__()
        self.hrefs: List[str] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]):
        if tag.lower() != 'a':
            return
        for name, value in attrs:
            if name.lower() == 'href' and value:
                self.hrefs.append(value)


def extract_hrefs(html_text: str) -> List[str]:
    """Parses all <a href="..."> values from HTML text."""
    parser = _AnchorHrefParser()
    parser.feed(html_text)
    parser.close()
    return parser.hrefs


def is_soft_404_html(html_text: str) -> bool:
    """Returns True when an HTML page looks empty or is an error/404 page."""
    if not html_text or not html_text.strip():
        return True
    title_match = _TITLE_RE.search(html_text)
    if title_match:
        title_lower = title_match.group(1).strip().lower()
        if title_lower.startswith('index of /'):
            return False
        if any(token in title_lower
               for token in ('404', 'not found', 'error', 'access denied')):
            return True
    lower_body = html_text.lower()
    if 'index of /' in lower_body:
        return False
    return any(phrase in lower_body for phrase in _SOFT_404_PHRASES)


def is_html_payload(content: bytes, content_type: str = '') -> bool:
    """Returns True if downloaded bytes or Content-Type indicate HTML."""
    if 'text/html' in content_type.lower():
        return True
    prefix = content.lstrip()[:256].lower()
    return any(prefix.startswith(marker) for marker in _HTML_PREFIXES)


def create_session() -> requests.Session:
    """Creates a requests.Session configured for Census.gov downloads."""
    session = requests.Session()
    session.headers.update({
        'User-Agent': 'DataCommons-Gazetteer-Downloader/1.0',
    })
    return session


def fetch_url(
    session: requests.Session,
    url: str,
    timeout: float | Tuple[float, float] = DEFAULT_TIMEOUT_SECS,
    max_retries: int = DEFAULT_MAX_RETRIES,
    backoff_secs: float = DEFAULT_BACKOFF_SECS,
) -> requests.Response:
    """Fetches a URL with bounded retries, backoff, and structured logging."""
    safe_url = redaction.redact_url(url)
    last_exc: Optional[Exception] = None
    for attempt in range(1, max_retries + 1):
        try:
            response = session.get(url, timeout=timeout)
            byte_count = len(response.content or b'')
            status_code = response.status_code
            try:
                response.raise_for_status()
            except requests.exceptions.HTTPError as exc:
                last_exc = exc
                retryable = status_code in (408, 429) or status_code >= 500
                log_util.log_struct(
                    'WARNING' if
                    (retryable and attempt < max_retries) else 'ERROR',
                    f'HTTP GET failed with status {status_code} for {safe_url}',
                    {
                        'url': safe_url,
                        'method': 'GET',
                        'status_code': status_code,
                        'bytes': byte_count,
                        'attempt': attempt,
                        'max_retries': max_retries,
                    },
                )
                if not retryable or attempt >= max_retries:
                    raise
            else:
                log_util.log_struct(
                    'INFO',
                    f'HTTP GET succeeded for {safe_url}',
                    {
                        'url': safe_url,
                        'method': 'GET',
                        'status_code': status_code,
                        'bytes': byte_count,
                        'attempt': attempt,
                    },
                )
                return response
        except requests.exceptions.HTTPError:
            raise
        except requests.exceptions.RequestException as exc:
            last_exc = exc
            retryable = isinstance(
                exc,
                (
                    requests.exceptions.Timeout,
                    requests.exceptions.ConnectionError,
                ),
            )
            log_util.log_struct(
                'WARNING' if (retryable and attempt < max_retries) else 'ERROR',
                f'HTTP GET request exception ({type(exc).__name__}) for {safe_url}',
                {
                    'url': safe_url,
                    'method': 'GET',
                    'status_code': None,
                    'bytes': 0,
                    'attempt': attempt,
                    'max_retries': max_retries,
                    'error': redaction.redact_text(str(exc)),
                },
            )
            if not retryable or attempt >= max_retries:
                raise

        sleep_secs = backoff_secs * (2**(attempt - 1))
        if sleep_secs > 0:
            time.sleep(sleep_secs)

    raise RuntimeError(
        f'Failed to fetch {safe_url} after {max_retries} attempts'
    ) from last_exc


def discover_years(
    session: requests.Session,
    base_url: str = CENSUS_GAZETTEER_BASE_URL,
    start_year: int = DEFAULT_START_YEAR,
    timeout: float | Tuple[float, float] = DEFAULT_TIMEOUT_SECS,
    max_retries: int = DEFAULT_MAX_RETRIES,
    backoff_secs: float = DEFAULT_BACKOFF_SECS,
) -> List[int]:
    """Discovers {YYYY}_Gazetteer/ directories with YYYY >= start_year."""
    response = fetch_url(
        session,
        base_url,
        timeout=timeout,
        max_retries=max_retries,
        backoff_secs=backoff_secs,
    )
    if response.status_code != 200 or is_soft_404_html(response.text):
        raise RuntimeError(
            f'Invalid or soft-404 Gazetteer root index at {base_url} '
            f'(status={response.status_code})')

    years = set()
    for href in extract_hrefs(response.text):
        path = urllib.parse.urlparse(href).path.rstrip('/')
        folder_name = posixpath.basename(path)
        match = YEAR_DIR_RE.match(folder_name)
        if not match:
            continue
        year = int(match.group(1))
        if year >= start_year:
            years.add(year)

    sorted_years = sorted(years)
    if not sorted_years:
        raise RuntimeError(
            f'No Gazetteer year directories >= {start_year} found at {base_url}'
        )
    log_util.log_struct(
        'INFO',
        f'Discovered Gazetteer years: {sorted_years}',
        {
            'url': base_url,
            'start_year': start_year,
            'years': sorted_years,
        },
    )
    return sorted_years


def expected_categories_for_year(year: int) -> frozenset[str]:
    """Returns the expected Gazetteer national categories for a given year."""
    if year >= 2024:
        return REQUIRED_CATEGORIES
    categories = set(CORE_HISTORIC_CATEGORIES)
    if year >= 2015 and year != 2022:
        categories.add('cbsa')
    if year >= 2022:
        categories.add('sdadm')
    return frozenset(categories)


def discover_year_zips(
    session: requests.Session,
    year: int,
    base_url: str = CENSUS_GAZETTEER_BASE_URL,
    timeout: float | Tuple[float, float] = DEFAULT_TIMEOUT_SECS,
    max_retries: int = DEFAULT_MAX_RETRIES,
    backoff_secs: float = DEFAULT_BACKOFF_SECS,
) -> List[Tuple[str, str]]:
    """Discovers the 12 in-scope national ZIPs for a Gazetteer year directory."""
    normalized_base = base_url if base_url.endswith('/') else f'{base_url}/'
    year_url = urllib.parse.urljoin(normalized_base, f'{year}_Gazetteer/')
    response = fetch_url(
        session,
        year_url,
        timeout=timeout,
        max_retries=max_retries,
        backoff_secs=backoff_secs,
    )
    if response.status_code != 200 or is_soft_404_html(response.text):
        raise RuntimeError(
            f'Invalid or soft-404 Gazetteer year index at {year_url} '
            f'(status={response.status_code})')

    selected: Dict[str, str] = {}
    found_categories = set()
    skipped_blocklisted: List[str] = []

    for href in extract_hrefs(response.text):
        filename = posixpath.basename(urllib.parse.urlparse(href).path)
        match = NATIONAL_ZIP_RE.match(filename)
        if not match:
            continue
        suffix = match.group(1)
        if suffix in BLOCKLIST_SUFFIXES:
            skipped_blocklisted.append(filename)
            continue
        if suffix in EXPECTED_NATIONAL_SUFFIXES:
            category = suffix
        elif CD_ZIP_RE.match(filename):
            category = CD_CATEGORY
        else:
            continue

        found_categories.add(category)
        if filename not in selected:
            selected[filename] = urllib.parse.urljoin(year_url, href)

    expected_categories = expected_categories_for_year(year)
    missing_categories = sorted(expected_categories - found_categories)
    if missing_categories:
        raise RuntimeError(
            f'Missing expected Gazetteer categories for year {year} at '
            f'{year_url}: {missing_categories}')

    ordered_zips = sorted(selected.items())
    log_util.log_struct(
        'INFO',
        f'Discovered {len(ordered_zips)} national ZIPs for year {year}',
        {
            'url': year_url,
            'year': year,
            'selected_count': len(ordered_zips),
            'skipped_blocklisted': sorted(set(skipped_blocklisted)),
        },
    )
    return ordered_zips


def _safe_txt_basename(member_name: str, zip_url: str) -> str:
    """Validates a ZIP member path and returns its basename."""
    normalized = member_name.replace('\\', '/')
    parts = [p for p in normalized.split('/') if p]
    if normalized.startswith('/') or '..' in parts or not parts:
        raise RuntimeError(
            f'Unsafe ZIP member path {member_name!r} in {zip_url}')
    basename = posixpath.basename(normalized)
    if not basename:
        raise RuntimeError(
            f'Invalid empty ZIP member name {member_name!r} in {zip_url}')
    return basename


def download_and_extract_zip(
    session: requests.Session,
    zip_url: str,
    dest_dir: str,
    tmp_zip_dir: str,
    timeout: float | Tuple[float, float] = DEFAULT_TIMEOUT_SECS,
    max_retries: int = DEFAULT_MAX_RETRIES,
    backoff_secs: float = DEFAULT_BACKOFF_SECS,
) -> List[str]:
    """Downloads, validates, and extracts raw .txt files from one Census ZIP."""
    response = fetch_url(
        session,
        zip_url,
        timeout=timeout,
        max_retries=max_retries,
        backoff_secs=backoff_secs,
    )
    if response.status_code != 200:
        raise RuntimeError(
            f'Unexpected status {response.status_code} for {zip_url}')
    content_type = response.headers.get('Content-Type', '')
    if is_html_payload(response.content, content_type):
        raise RuntimeError(
            f'Soft-404 HTML payload received instead of ZIP from {zip_url}')

    zip_filename = posixpath.basename(
        urllib.parse.urlparse(zip_url).path) or 'archive.zip'
    tmp_zip_path = os.path.join(tmp_zip_dir, zip_filename)
    with open(tmp_zip_path, 'wb') as zip_fp:
        zip_fp.write(response.content)

    extracted_paths: List[str] = []
    try:
        if not zipfile.is_zipfile(tmp_zip_path):
            raise RuntimeError(f'Downloaded payload is not a valid ZIP: '
                               f'{zip_url}')
        with zipfile.ZipFile(tmp_zip_path, 'r') as zf:
            bad_member = zf.testzip()
            if bad_member is not None:
                raise RuntimeError(
                    f'Corrupt ZIP entry {bad_member!r} in {zip_url}')
            txt_infos = [
                info for info in zf.infolist()
                if not info.is_dir() and info.filename.lower().endswith('.txt')
            ]
            if not txt_infos:
                raise RuntimeError(f'No .txt files found in ZIP {zip_url}')
            for info in txt_infos:
                txt_name = _safe_txt_basename(info.filename, zip_url)
                dest_path = os.path.join(dest_dir, txt_name)
                with zf.open(info, 'r') as src_fp, open(dest_path,
                                                        'wb') as dst_fp:
                    shutil.copyfileobj(src_fp, dst_fp, length=_CHUNK_SIZE)
                extracted_paths.append(dest_path)
    finally:
        if os.path.exists(tmp_zip_path):
            os.remove(tmp_zip_path)

    return extracted_paths


def _publish_dir_atomically(staging_dir: str, target_dir: str) -> None:
    """Atomically swaps staging_dir into target_dir without partial states."""
    if not os.path.exists(target_dir):
        os.replace(staging_dir, target_dir)
        return

    parent_dir = os.path.dirname(os.path.abspath(target_dir))
    base_name = os.path.basename(os.path.abspath(target_dir))
    backup_dir = tempfile.mkdtemp(prefix=f'.{base_name}_backup_',
                                  dir=parent_dir)
    os.rmdir(backup_dir)
    os.replace(target_dir, backup_dir)
    try:
        os.replace(staging_dir, target_dir)
    except Exception:
        if not os.path.exists(target_dir) and os.path.exists(backup_dir):
            os.replace(backup_dir, target_dir)
        raise
    shutil.rmtree(backup_dir, ignore_errors=True)


def download_year(
    session: requests.Session,
    year: int,
    output_dir: str,
    base_url: str = CENSUS_GAZETTEER_BASE_URL,
    timeout: float | Tuple[float, float] = DEFAULT_TIMEOUT_SECS,
    max_retries: int = DEFAULT_MAX_RETRIES,
    backoff_secs: float = DEFAULT_BACKOFF_SECS,
) -> List[str]:
    """Downloads and atomically extracts all 12 Gazetteer files for one year."""
    year_zips = discover_year_zips(
        session,
        year,
        base_url=base_url,
        timeout=timeout,
        max_retries=max_retries,
        backoff_secs=backoff_secs,
    )
    os.makedirs(output_dir, exist_ok=True)
    target_year_dir = os.path.join(output_dir, str(year))
    staging_dir = tempfile.mkdtemp(prefix=f'.{year}_staging_', dir=output_dir)
    tmp_zip_dir = tempfile.mkdtemp(prefix=f'.{year}_zips_', dir=output_dir)
    extracted_names: List[str] = []

    try:
        for _, zip_url in year_zips:
            paths = download_and_extract_zip(
                session,
                zip_url,
                dest_dir=staging_dir,
                tmp_zip_dir=tmp_zip_dir,
                timeout=timeout,
                max_retries=max_retries,
                backoff_secs=backoff_secs,
            )
            extracted_names.extend(os.path.basename(p) for p in paths)
        _publish_dir_atomically(staging_dir, target_year_dir)
    finally:
        shutil.rmtree(tmp_zip_dir, ignore_errors=True)
        if os.path.exists(staging_dir):
            shutil.rmtree(staging_dir, ignore_errors=True)

    final_paths = sorted(
        os.path.join(target_year_dir, name) for name in extracted_names)
    log_util.log_struct(
        'INFO',
        f'Published {len(final_paths)} raw .txt files for year {year}',
        {
            'year': year,
            'output_dir': target_year_dir,
            'file_count': len(final_paths),
        },
    )
    return final_paths


def _is_gcs_auth_or_perm_error(exc: Exception) -> bool:
    """Returns True if an exception indicates GCS ADC/auth/CAA issues."""
    if isinstance(
            exc,
        (
            gauth_exceptions.GoogleAuthError,
            gcp_exceptions.Forbidden,
            gcp_exceptions.Unauthorized,
        ),
    ):
        return True
    msg = str(exc).lower()
    return any(token in msg for token in (
        'reauth',
        'context-aware',
        'credentials',
        'permission',
        'forbidden',
        'unauthorized',
        'access denied',
    ))


def _download_gcs_via_gcloud(gcs_uri: str, tmp_path: str) -> int:
    """Downloads a GCS object via gcloud storage cat into tmp_path."""
    commands = (
        [
            'gcloud', '--configuration=datcom-readonly', 'storage', 'cat',
            gcs_uri
        ],
        ['gcloud', 'storage', 'cat', gcs_uri],
    )
    errors: List[str] = []
    for cmd in commands:
        with open(tmp_path, 'wb') as out_fp:
            result = subprocess.run(
                cmd,
                stdout=out_fp,
                stderr=subprocess.PIPE,
                timeout=120,
                check=False,
            )
        if result.returncode == 0 and os.path.getsize(tmp_path) > 0:
            byte_count = os.path.getsize(tmp_path)
            log_util.log_struct(
                'INFO',
                f'Downloaded GCS object via gcloud fallback: {gcs_uri}',
                {
                    'url': gcs_uri,
                    'method': 'gcloud_storage_cat',
                    'status_code': result.returncode,
                    'bytes': byte_count,
                },
            )
            return byte_count
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        safe_stderr = redaction.redact_text(
            (result.stderr or b'').decode('utf-8', errors='replace').strip())
        errors.append(
            f'{" ".join(cmd)} -> rc={result.returncode}: {safe_stderr}')

    raise RuntimeError(
        f'gcloud storage cat failed for {gcs_uri}: {"; ".join(errors)}')


def download_gcs_file_to_local(gcs_uri: str, dest_path: str) -> int:
    """Downloads a GCS file unchanged into dest_path atomically."""
    dest_dir = os.path.dirname(os.path.abspath(dest_path))
    os.makedirs(dest_dir, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix='.tmp_gcs_', dir=dest_dir)
    os.close(fd)

    try:
        byte_count = 0
        try:
            with file_util.FileIO(gcs_uri, mode='rb',
                                  use_tempfile=False) as src_fp:
                with open(tmp_path, 'wb') as dst_fp:
                    while True:
                        chunk = src_fp.read(_CHUNK_SIZE)
                        if not chunk:
                            break
                        dst_fp.write(chunk)
                        byte_count += len(chunk)
            log_util.log_struct(
                'INFO',
                f'Downloaded GCS object via FileIO: {gcs_uri}',
                {
                    'url': gcs_uri,
                    'method': 'FileIO',
                    'status_code': 200,
                    'bytes': byte_count,
                },
            )
        except Exception as exc:
            if not _is_gcs_auth_or_perm_error(exc):
                raise
            log_util.log_struct(
                'WARNING',
                f'FileIO failed with auth/permission error for {gcs_uri}; '
                'falling back to gcloud storage cat',
                {
                    'url': gcs_uri,
                    'method': 'FileIO',
                    'error': redaction.redact_text(str(exc)),
                },
            )
            byte_count = _download_gcs_via_gcloud(gcs_uri, tmp_path)

        if byte_count <= 0:
            raise RuntimeError(f'Downloaded empty GCS file from {gcs_uri}')
        os.replace(tmp_path, dest_path)
        return byte_count
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


def download_historical_files(
    historical_dir: str,
    sources: Optional[Dict[str, str]] = None,
) -> List[str]:
    """Downloads unchanged historical baseline CSVs into historical_dir."""
    source_map = sources if sources is not None else HISTORICAL_SOURCES
    os.makedirs(historical_dir, exist_ok=True)
    downloaded_paths: List[str] = []
    for filename, gcs_uri in sorted(source_map.items()):
        dest_path = os.path.join(historical_dir, filename)
        download_gcs_file_to_local(gcs_uri, dest_path)
        downloaded_paths.append(dest_path)
    return downloaded_paths


def _parse_bool(value: str) -> bool:
    normalized = value.strip().lower()
    if normalized in ('1', 'true', 'yes', 'y'):
        return True
    if normalized in ('0', 'false', 'no', 'n'):
        return False
    raise argparse.ArgumentTypeError(f'Invalid boolean value: {value!r}')


def _parse_years(years_arg: Optional[str]) -> Optional[List[int]]:
    if not years_arg:
        return None
    years: List[int] = []
    for token in years_arg.split(','):
        stripped = token.strip()
        if not stripped:
            continue
        if not re.fullmatch(r'\d{4}', stripped):
            raise argparse.ArgumentTypeError(
                f'Invalid 4-digit year: {stripped!r}')
        year = int(stripped)
        if year not in years:
            years.append(year)
    if not years:
        raise argparse.ArgumentTypeError('No valid years provided in --years')
    return sorted(years)


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    """Parses command-line flags for the Gazetteer downloader."""
    parser = argparse.ArgumentParser(
        description='Download US Census Gazetteer national files and '
        'historical surface area CSVs.')
    parser.add_argument(
        '--start_year',
        type=int,
        default=DEFAULT_START_YEAR,
        help='First Gazetteer year to discover automatically (default: 2026).',
    )
    parser.add_argument(
        '--years',
        type=str,
        default=None,
        help='Comma-separated explicit years to download (e.g., 2026,2027).',
    )
    parser.add_argument(
        '--output_dir',
        type=str,
        default=DEFAULT_OUTPUT_DIR,
        help='Directory where {year}/*.txt files are extracted.',
    )
    parser.add_argument(
        '--download_historical',
        nargs='?',
        const=True,
        default=True,
        type=_parse_bool,
        help='Whether to download historical 2018 & 2025 CSV baselines.',
    )
    parser.add_argument(
        '--nodownload_historical',
        dest='download_historical',
        action='store_false',
        help='Disable downloading historical 2018 & 2025 CSV baselines.',
    )
    parser.add_argument(
        '--historical_dir',
        type=str,
        default=DEFAULT_HISTORICAL_DIR,
        help='Directory for historical baseline CSVs.',
    )
    return parser.parse_args(argv)


def run(args: argparse.Namespace) -> Tuple[List[str], List[str]]:
    """Executes the Gazetteer and historical baseline download pipeline."""
    explicit_years = _parse_years(args.years)
    session = create_session()
    try:
        target_years = (explicit_years if explicit_years is not None else
                        discover_years(session, start_year=args.start_year))
        extracted_files: List[str] = []
        for year in target_years:
            extracted_files.extend(download_year(session, year,
                                                 args.output_dir))
    finally:
        session.close()

    historical_files: List[str] = []
    if args.download_historical:
        historical_files = download_historical_files(args.historical_dir)

    return extracted_files, historical_files


def main(argv: Optional[Sequence[str]] = None) -> int:
    log_util.configure_logging(True)
    args = parse_args(argv)
    run(args)
    return 0


if __name__ == '__main__':
    sys.exit(main())
