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
"""Shared HTTP, S3 discovery, caching, and integrity helpers for NOAA weather imports."""

from datetime import datetime
from datetime import timezone
import gzip
import json
import os
import re
import tarfile
from typing import Sequence
import xml.etree.ElementTree as ET

from absl import logging
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

DEFAULT_TIMEOUT_SECS = 120
CHUNK_SIZE_BYTES = 1024 * 1024
_S3_NS = {'s3': 'http://s3.amazonaws.com/doc/2006-03-01/'}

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


class DownloadError(RuntimeError):
    """Raised when upstream download or archive discovery fails."""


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


def resolve_year_range(start_year: int,
                       end_year: int,
                       min_year: int = 1750) -> tuple[int, int]:
    """Resolves and validates [start_year, end_year]."""
    current_year = datetime.now(timezone.utc).year
    resolved_end = current_year if end_year == 0 else end_year
    if start_year < min_year:
        raise ValueError(f'start_year ({start_year}) must be >= {min_year}.')
    if resolved_end < start_year:
        raise ValueError(
            f'end_year ({resolved_end}) must be >= start_year ({start_year}).')
    return start_year, resolved_end


def metadata_path(dest_path: str) -> str:
    return f'{dest_path}.meta.json'


def _read_cached_meta(dest_path: str) -> dict | None:
    meta_path = metadata_path(dest_path)
    if not os.path.exists(dest_path) or not os.path.exists(meta_path):
        return None
    try:
        with open(meta_path, 'r', encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def _write_cached_meta(dest_path: str, meta: dict) -> None:
    meta_path = metadata_path(dest_path)
    tmp_meta = f'{meta_path}.tmp'
    with open(tmp_meta, 'w', encoding='utf-8') as f:
        json.dump(meta, f, sort_keys=True)
    os.replace(tmp_meta, meta_path)


def _headers_match(cached: dict, headers: dict, url: str | None = None) -> bool:
    """Checks whether HTTP HEAD headers confirm the local file is unchanged."""
    if url is not None and cached.get('url') != url:
        return False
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


def _verify_file_integrity(
    file_path: str,
    validate_gzip: bool = False,
    validate_tar_gz: bool = False,
) -> int:
    """Validates non-empty payload, gzip/tar.gz stream readability, and HTML soft-404s."""
    size = os.path.getsize(file_path)
    if size == 0:
        raise DownloadError(f'Downloaded file is empty: {file_path}')
    if validate_tar_gz:
        try:
            with gzip.open(file_path, 'rb') as gz:
                chunk = gz.read(1024)
                if not chunk:
                    raise DownloadError(
                        f'Downloaded tar.gz file has empty content: {file_path}'
                    )
            with tarfile.open(file_path, 'r|gz') as tf:
                first_member = tf.next()
                if first_member is None:
                    raise DownloadError(
                        f'Downloaded tar.gz archive has no members: {file_path}'
                    )
        except (OSError, EOFError, tarfile.TarError) as exc:
            raise DownloadError(
                f'Corrupt tar.gz archive at {file_path}: {exc}') from exc
    elif validate_gzip:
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
    timeout_secs: int = DEFAULT_TIMEOUT_SECS,
    validate_gzip: bool = False,
    validate_tar_gz: bool = False,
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
                        cached_meta, head_resp.headers, url=url):
                    try:
                        size = _verify_file_integrity(
                            dest_path,
                            validate_gzip=validate_gzip,
                            validate_tar_gz=validate_tar_gz,
                        )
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
                    for chunk in resp.iter_content(chunk_size=CHUNK_SIZE_BYTES):
                        if chunk:
                            out_f.write(chunk)

                size = _verify_file_integrity(
                    tmp_path,
                    validate_gzip=validate_gzip,
                    validate_tar_gz=validate_tar_gz,
                )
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


def cleanup_stale_files(output_dir: str, pattern: re.Pattern,
                        valid_years: set[int]) -> list[str]:
    """Removes year-keyed files (and metadata sidecars) outside valid_years."""
    if not os.path.isdir(output_dir):
        return []
    removed: list[str] = []
    for entry in sorted(os.listdir(output_dir)):
        match = pattern.match(entry)
        if not match:
            continue
        year = int(match.group(1))
        if year not in valid_years:
            target = os.path.join(output_dir, entry)
            os.remove(target)
            removed.append(target)
            meta = metadata_path(target)
            if os.path.exists(meta):
                os.remove(meta)
    if removed:
        logging.info('Removed %d stale year archive(s): %s', len(removed),
                     removed)
    return removed


def discover_ncei_year_archives(
    session: requests.Session,
    base_url: str,
    prefix: str,
    key_pattern: re.Pattern,
    timeout_secs: int = 60,
) -> dict[int, str]:
    """Lists an NCEI S3-compatible bucket via ListObjectsV2 and picks the latest key per year.

    key_pattern must match archive keys with group 1 = 4-digit year and
    group 2 = 8-digit build date (YYYYMMDD).
    """
    list_url = base_url.rstrip('/') + '/'
    best_by_year: dict[int, tuple[str, str]] = {}
    continuation_token: str | None = None

    while True:
        params = {'list-type': '2', 'prefix': prefix}
        if continuation_token:
            params['continuation-token'] = continuation_token
        try:
            resp = session.get(list_url,
                               params=params,
                               timeout=timeout_secs,
                               verify=True)
        except requests.RequestException as exc:
            raise DownloadError(
                f'Failed S3 ListObjectsV2 request to {list_url} (prefix={prefix}): {exc}'
            ) from exc
        if resp.status_code != 200:
            raise DownloadError(
                f'S3 ListObjectsV2 returned HTTP {resp.status_code} for '
                f'{list_url} (prefix={prefix})')

        try:
            root = ET.fromstring(resp.content)
        except ET.ParseError as exc:
            raise DownloadError(
                f'Invalid XML from S3 ListObjectsV2 at {list_url}: {exc}'
            ) from exc

        for item in root.findall('s3:Contents', _S3_NS):
            key_el = item.find('s3:Key', _S3_NS)
            if key_el is None or not key_el.text:
                continue
            key = key_el.text
            match = key_pattern.search(key)
            if not match:
                continue
            year = int(match.group(1))
            build_date = match.group(2)
            candidate = (build_date, key)
            if year not in best_by_year or candidate > best_by_year[year]:
                best_by_year[year] = candidate

        truncated_el = root.find('s3:IsTruncated', _S3_NS)
        if truncated_el is not None and truncated_el.text == 'true':
            token_el = root.find('s3:NextContinuationToken', _S3_NS)
            if token_el is None or not token_el.text:
                raise DownloadError(
                    f'Truncated S3 listing missing NextContinuationToken for {list_url}'
                )
            continuation_token = token_el.text
        else:
            break

    if not best_by_year:
        raise DownloadError(
            f'No matching archives found at {list_url} (prefix={prefix}).')

    resolved = {year: key for year, (_, key) in sorted(best_by_year.items())}
    logging.info('Discovered %d yearly archive(s) at %s (prefix=%s).',
                 len(resolved), list_url, prefix)
    return resolved
