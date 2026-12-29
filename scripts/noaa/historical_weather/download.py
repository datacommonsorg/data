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
"""Downloads NOAA GHCN-Daily station metadata and annual observation archives."""

from datetime import datetime
from datetime import timezone
import gzip
import json
import os
import re
import sys
from typing import Sequence

from absl import app
from absl import flags
from absl import logging
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

_REPO_DIR = os.path.abspath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..'))
if _REPO_DIR not in sys.path:
    sys.path.insert(0, _REPO_DIR)

from util import log_util

PRIMARY_BASE_URL = 'https://noaa-ghcn-pds.s3.amazonaws.com'
FALLBACK_BASE_URL = 'https://www.ncei.noaa.gov/pub/data/ghcn/daily'

MIN_GHCN_YEAR = 1763
_DEFAULT_START_YEAR = 2024
_DEFAULT_TIMEOUT_SECS = 120
_CHUNK_SIZE_BYTES = 1024 * 1024
_YEAR_FILE_PATTERN = re.compile(r'^(\d{4})\.csv\.gz$')

_FLAGS = flags.FLAGS


class DownloadError(RuntimeError):
    """Raised when all upstream mirrors fail for a required file."""


def _define_flags() -> None:
    flags.DEFINE_string(
        'output_dir',
        os.path.join(os.path.dirname(os.path.abspath(__file__)), 'input_files'),
        'Directory where downloaded GHCN-Daily files will be stored.',
    )
    flags.DEFINE_integer(
        'start_year',
        _DEFAULT_START_YEAR,
        'First calendar year (inclusive) to download.',
    )
    flags.DEFINE_integer(
        'end_year',
        0,
        'Last calendar year (inclusive) to download. 0 uses the current UTC year.',
    )
    flags.DEFINE_integer(
        'timeout_secs',
        _DEFAULT_TIMEOUT_SECS,
        'Per-request HTTP timeout in seconds.',
    )
    flags.DEFINE_integer(
        'max_retries',
        5,
        'Maximum number of HTTP retries per mirror URL.',
    )
    flags.DEFINE_boolean(
        'reuse_if_unchanged',
        True,
        'Reuse an existing local file when HTTP HEAD ETag/Last-Modified/Content-Length match.',
    )
    flags.DEFINE_boolean(
        'cleanup_stale',
        True,
        'Remove stale YYYY.csv.gz files outside [start_year, end_year].',
    )


def build_session(max_retries: int = 5,
                  backoff_factor: float = 1.0) -> requests.Session:
    """Creates a requests.Session configured with bounded exponential retries."""
    retry = Retry(
        total=max_retries,
        connect=max_retries,
        read=max_retries,
        status=max_retries,
        backoff_factor=backoff_factor,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset({'HEAD', 'GET'}),
        respect_retry_after_header=True,
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry)
    session = requests.Session()
    session.mount('https://', adapter)
    session.mount('http://', adapter)
    return session


def resolve_year_range(start_year: int, end_year: int) -> tuple[int, int]:
    """Resolves and validates [start_year, end_year]."""
    current_year = datetime.now(timezone.utc).year
    resolved_end = current_year if end_year == 0 else end_year
    if start_year < MIN_GHCN_YEAR:
        raise ValueError(
            f'start_year ({start_year}) must be >= {MIN_GHCN_YEAR}.')
    if resolved_end < start_year:
        raise ValueError(
            f'end_year ({resolved_end}) must be >= start_year ({start_year}).')
    return start_year, resolved_end


def _metadata_path(dest_path: str) -> str:
    return f'{dest_path}.meta.json'


def _read_cached_meta(dest_path: str) -> dict | None:
    meta_path = _metadata_path(dest_path)
    if not os.path.exists(dest_path) or not os.path.exists(meta_path):
        return None
    try:
        with open(meta_path, 'r', encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def _write_cached_meta(dest_path: str, meta: dict) -> None:
    meta_path = _metadata_path(dest_path)
    tmp_meta = f'{meta_path}.tmp'
    with open(tmp_meta, 'w', encoding='utf-8') as f:
        json.dump(meta, f, sort_keys=True)
    os.replace(tmp_meta, meta_path)


def _headers_match(cached: dict, headers: dict) -> bool:
    """Checks whether HTTP HEAD headers confirm the local file is unchanged."""
    remote_len = headers.get('Content-Length')
    if not remote_len or str(cached.get('content_length')) != str(remote_len):
        return False
    remote_etag = headers.get('ETag')
    cached_etag = cached.get('etag')
    if remote_etag and cached_etag and remote_etag == cached_etag:
        return True
    remote_lm = headers.get('Last-Modified')
    cached_lm = cached.get('last_modified')
    if remote_lm and cached_lm and remote_lm == cached_lm:
        return True
    return False


_SOFT_404_PREFIXES = (
    '<!doctype html',
    '<html',
    '<head',
    '<?xml',
)
_SOFT_404_MARKERS = (
    '<title>404',
    '404 not found',
    'page not found',
)


def _verify_file_integrity(file_path: str, validate_gzip: bool) -> int:
    """Validates non-empty payload, gzip stream readability, and HTML soft-404s."""
    size = os.path.getsize(file_path)
    if size == 0:
        raise DownloadError(f'Downloaded file is empty: {file_path}')
    if validate_gzip:
        try:
            with gzip.open(file_path, 'rb') as gz:
                chunk = gz.read(1024)
                if not chunk:
                    raise DownloadError(
                        f'Downloaded gzip file has empty content: {file_path}')
        except (OSError, EOFError) as exc:
            raise DownloadError(
                f'Corrupt gzip archive at {file_path}: {exc}') from exc
    else:
        with open(file_path, 'rb') as f:
            head_text = f.read(1024).decode('utf-8',
                                            errors='replace').lstrip().lower()
        if head_text.startswith(_SOFT_404_PREFIXES) or any(
                marker in head_text for marker in _SOFT_404_MARKERS):
            raise DownloadError(
                f'HTML/XML soft-404 or error page returned for {file_path}')
    return size


def download_file_atomic(
    session: requests.Session,
    urls: Sequence[str],
    dest_path: str,
    timeout_secs: int = _DEFAULT_TIMEOUT_SECS,
    validate_gzip: bool = False,
    reuse_if_unchanged: bool = True,
) -> dict:
    """Downloads the first reachable mirror URL atomically into dest_path."""
    if not urls:
        raise ValueError('At least one mirror URL must be provided.')

    os.makedirs(os.path.dirname(os.path.abspath(dest_path)), exist_ok=True)
    cached_meta = _read_cached_meta(dest_path) if reuse_if_unchanged else None
    errors: list[str] = []

    for url in urls:
        if cached_meta is not None:
            try:
                logging.info('HEAD %s', url)
                head_resp = session.head(url,
                                         timeout=timeout_secs,
                                         verify=True,
                                         allow_redirects=True)
                logging.info('HEAD %s -> status=%s', url, head_resp.status_code)
                if head_resp.status_code == 200 and _headers_match(
                        cached_meta, head_resp.headers):
                    try:
                        size = _verify_file_integrity(dest_path, validate_gzip)
                        logging.info(
                            'Reusing unchanged local file %s (%d bytes) per %s',
                            dest_path,
                            size,
                            url,
                        )
                        return {
                            'url': url,
                            'status': 'reused',
                            'bytes': size,
                            'path': dest_path,
                        }
                    except DownloadError as exc:
                        logging.warning(
                            'Cached file failed integrity check, re-downloading: %s',
                            exc,
                        )
            except requests.RequestException as exc:
                logging.warning('HEAD %s failed (%s); falling back to GET', url,
                                exc)

        tmp_path = f'{dest_path}.tmp'
        try:
            logging.info('GET %s', url)
            with session.get(url,
                             stream=True,
                             timeout=timeout_secs,
                             verify=True,
                             allow_redirects=True) as resp:
                logging.info(
                    'GET %s -> status=%s content_length=%s',
                    url,
                    resp.status_code,
                    resp.headers.get('Content-Length'),
                )
                if resp.status_code != 200:
                    errors.append(f'{url} (HTTP {resp.status_code})')
                    continue

                with open(tmp_path, 'wb') as out_f:
                    for chunk in resp.iter_content(
                            chunk_size=_CHUNK_SIZE_BYTES):
                        if chunk:
                            out_f.write(chunk)

                size = _verify_file_integrity(tmp_path, validate_gzip)
                os.replace(tmp_path, dest_path)
                _write_cached_meta(
                    dest_path,
                    {
                        'url': url,
                        'etag': resp.headers.get('ETag'),
                        'last_modified': resp.headers.get('Last-Modified'),
                        'content_length': str(size),
                    },
                )
                logging.info('Saved %s (%d bytes) from %s', dest_path, size,
                             url)
                return {
                    'url': url,
                    'status': 'downloaded',
                    'bytes': size,
                    'path': dest_path,
                }
        except (requests.RequestException, OSError, DownloadError) as exc:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            errors.append(f'{url} ({exc})')

    raise DownloadError(
        f'Failed to download {os.path.basename(dest_path)} from all mirrors: ' +
        '; '.join(errors))


def cleanup_stale_year_files(output_dir: str,
                             valid_years: set[int]) -> list[str]:
    """Removes YYYY.csv.gz files (and metadata sidecars) outside valid_years."""
    if not os.path.isdir(output_dir):
        return []
    removed: list[str] = []
    for entry in sorted(os.listdir(output_dir)):
        match = _YEAR_FILE_PATTERN.match(entry)
        if not match:
            continue
        year = int(match.group(1))
        if year not in valid_years:
            target = os.path.join(output_dir, entry)
            os.remove(target)
            removed.append(target)
            meta = _metadata_path(target)
            if os.path.exists(meta):
                os.remove(meta)
    if removed:
        logging.info('Removed %d stale year archive(s): %s', len(removed),
                     removed)
    return removed


def download_ghcn_daily(
    output_dir: str,
    start_year: int,
    end_year: int = 0,
    timeout_secs: int = _DEFAULT_TIMEOUT_SECS,
    max_retries: int = 5,
    reuse_if_unchanged: bool = True,
    cleanup_stale: bool = True,
    session: requests.Session | None = None,
) -> dict:
    """Downloads GHCN-Daily metadata and annual .csv.gz files."""
    resolved_start, resolved_end = resolve_year_range(start_year, end_year)
    os.makedirs(output_dir, exist_ok=True)
    years = list(range(resolved_start, resolved_end + 1))

    if cleanup_stale:
        cleanup_stale_year_files(output_dir, set(years))

    own_session = session is None
    active_session = session or build_session(max_retries=max_retries)
    results: list[dict] = []

    try:
        metadata_files = [
            (
                'ghcnd-stations.txt',
                [
                    f'{PRIMARY_BASE_URL}/ghcnd-stations.txt',
                    f'{FALLBACK_BASE_URL}/ghcnd-stations.txt',
                ],
                False,
            ),
            (
                'ghcnd-version.txt',
                [
                    f'{PRIMARY_BASE_URL}/ghcnd-version.txt',
                    f'{FALLBACK_BASE_URL}/ghcnd-version.txt',
                ],
                False,
            ),
        ]
        for filename, urls, is_gz in metadata_files:
            results.append(
                download_file_atomic(
                    active_session,
                    urls,
                    os.path.join(output_dir, filename),
                    timeout_secs=timeout_secs,
                    validate_gzip=is_gz,
                    reuse_if_unchanged=reuse_if_unchanged,
                ))

        for year in years:
            filename = f'{year}.csv.gz'
            urls = [
                f'{PRIMARY_BASE_URL}/csv.gz/by_year/{filename}',
                f'{FALLBACK_BASE_URL}/by_year/{filename}',
            ]
            results.append(
                download_file_atomic(
                    active_session,
                    urls,
                    os.path.join(output_dir, filename),
                    timeout_secs=timeout_secs,
                    validate_gzip=True,
                    reuse_if_unchanged=reuse_if_unchanged,
                ))
    finally:
        if own_session:
            active_session.close()

    return {
        'start_year': resolved_start,
        'end_year': resolved_end,
        'files': results,
    }


def main(_) -> None:
    log_util.configure_logging(enable_cloud_logging=True)
    summary = download_ghcn_daily(
        output_dir=_FLAGS.output_dir,
        start_year=_FLAGS.start_year,
        end_year=_FLAGS.end_year,
        timeout_secs=_FLAGS.timeout_secs,
        max_retries=_FLAGS.max_retries,
        reuse_if_unchanged=_FLAGS.reuse_if_unchanged,
        cleanup_stale=_FLAGS.cleanup_stale,
    )
    logging.info(
        'Completed GHCN-Daily download for %d..%d (%d files).',
        summary['start_year'],
        summary['end_year'],
        len(summary['files']),
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
