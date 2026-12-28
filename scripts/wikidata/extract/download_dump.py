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
"""Stage 0: Stream immutable Wikidata JSON .bz2 dump into versioned GCS (single or parallel parts)."""

from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import as_completed
from datetime import datetime
from datetime import timezone
import hashlib
import os
import re
import sys
import tempfile
import time
from typing import Any, Dict, List, Optional, Set, Tuple
import urllib.parse

from absl import app
from absl import flags
from absl import logging
import requests
import tenacity

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, '..', '..', '..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

_UTIL_DIR = os.path.join(_REPO_ROOT, 'util')
if _UTIL_DIR not in sys.path:
    sys.path.insert(0, _UTIL_DIR)

from counters import Counters

from scripts.wikidata.common import gcs_cache

DEFAULT_ENTITIES_DIR_URL = 'https://dumps.wikimedia.org/wikidatawiki/entities/'
DEFAULT_DUMP_URL = DEFAULT_ENTITIES_DIR_URL
DEFAULT_MIRROR_BASES = (
    'https://dumps.wikimedia.your.org/wikidatawiki/entities/',
    'https://ftpmirror.your.org/pub/wikimedia/dumps/wikidatawiki/entities/',
)
DEFAULT_MIRROR_URLS = DEFAULT_MIRROR_BASES
USER_AGENT = ('DataCommonsWikidataDumpDownloader/1.0 '
              '(https://datacommons.org; support@datacommons.org)')
_DATED_DUMP_RE = re.compile(r'wikidata-(\d{8})-all\.json\.bz2')
_DATED_DIR_HREF_RE = re.compile(r'href="(\d{8})/"')
_SHA1_HEX_RE = re.compile(r'^[0-9a-fA-F]{40}$')
_MAX_DATED_DIRS_TO_PROBE = 10
_CHUNK_BYTES = 16 * 1024 * 1024  # 16 MiB streaming buffer
_DEFAULT_PART_BYTES = 256 * 1024 * 1024  # 256 MiB per range part
_MAX_RETRIES = 8
_PREFERRED_DISK_TMP_DIR = '/usr/local/google/dc/tmp'


class _TransientPartError(Exception):
    """Internal retryable transfer error (e.g. short/oversized HTTP stream)."""


def _parse_retry_after(header_val: Optional[str]) -> int:
    """Parses HTTP Retry-After header (delta-seconds or RFC 7231 HTTP-date)."""
    return gcs_cache.parse_retry_after(header_val)


def _resolve_default_parts_parent(gcs_base_path: str) -> str:
    """Selects a disk-backed staging parent dir (never /tmp tmpfs) for parallel parts."""
    if not gcs_cache.is_gcs_path(gcs_base_path):
        parent = os.path.join(os.path.abspath(gcs_base_path), '.parts_staging')
        os.makedirs(parent, exist_ok=True)
        return parent
    env_dir = os.environ.get('WIKIDATA_PARTS_STAGING_DIR', '').strip()
    if env_dir:
        os.makedirs(env_dir, exist_ok=True)
        return env_dir
    if os.path.isdir(_PREFERRED_DISK_TMP_DIR) and os.access(
            _PREFERRED_DISK_TMP_DIR, os.W_OK):
        return _PREFERRED_DISK_TMP_DIR
    fallback = os.path.join(os.getcwd(), '.wd_parts_staging')
    os.makedirs(fallback, exist_ok=True)
    return fallback


def _entities_base_dir(dump_url: str) -> str:
    """Normalizes an entities directory or latest-all URL to a trailing-slash dir URL."""
    parsed = urllib.parse.urlparse(dump_url)
    path = parsed.path
    if path.endswith('.bz2'):
        path = os.path.dirname(path)
    if not path.endswith('/'):
        path += '/'
    return urllib.parse.urlunparse(parsed._replace(path=path))


def list_dated_dump_versions(
    session: requests.Session,
    entities_dir_url: str = DEFAULT_ENTITIES_DIR_URL,
) -> List[str]:
    """Lists YYYYMMDD dump directories from Wikimedia entities index, newest first."""
    base_url = _entities_base_dir(entities_dir_url)
    resp = session.get(base_url, timeout=60, headers={'User-Agent': USER_AGENT})
    resp.raise_for_status()
    versions = sorted(set(_DATED_DIR_HREF_RE.findall(resp.text)), reverse=True)
    return versions


def parse_sha1sums_text(text: str, target_filename: str) -> Optional[str]:
    """Parses a Wikimedia sha1sums.txt file and returns the 40-char SHA1 for target_filename."""
    for line in text.splitlines():
        parts = line.strip().split()
        if len(parts) < 2:
            continue
        digest, fname = parts[0], os.path.basename(parts[-1].lstrip('*'))
        if fname == target_filename and _SHA1_HEX_RE.match(digest):
            return digest.lower()
    return None


def fetch_expected_sha1(
    session: requests.Session,
    dated_dump_url: str,
    dump_version: Optional[str] = None,
) -> Optional[str]:
    """Fetches SHA1 for dated_dump_url from Wikimedia's wikidata-<date>-sha1sums.txt."""
    filename = os.path.basename(urllib.parse.urlparse(dated_dump_url).path)
    if not dump_version:
        match = _DATED_DUMP_RE.search(filename)
        if not match:
            return None
        dump_version = match.group(1)
    dated_dir = _entities_base_dir(dated_dump_url)
    sha1sums_url = f'{dated_dir}wikidata-{dump_version}-sha1sums.txt'
    try:
        resp = session.get(sha1sums_url,
                           timeout=30,
                           headers={'User-Agent': USER_AGENT})
        if resp.status_code == 200:
            return parse_sha1sums_text(resp.text, filename)
    except requests.RequestException as exc:
        logging.warning('Could not fetch SHA1 manifest %s: %s', sha1sums_url,
                        exc)
    return None


def resolve_immutable_dump_info(
    session: requests.Session,
    dump_url: str = DEFAULT_DUMP_URL,
) -> Dict[str, Any]:
    """Resolves the newest dated Wikidata dump URL, ETag, byte size, and required SHA1."""
    direct_match = _DATED_DUMP_RE.search(dump_url)
    if direct_match:
        dump_version = direct_match.group(1)
        resp = session.head(dump_url,
                            allow_redirects=True,
                            timeout=60,
                            headers={'User-Agent': USER_AGENT})
        resp.raise_for_status()
        final_url = resp.url
        expected_sha1 = fetch_expected_sha1(session, final_url, dump_version)
        if not expected_sha1:
            raise RuntimeError(
                f'Missing published SHA1 checksum for {final_url} in '
                f'wikidata-{dump_version}-sha1sums.txt.')
        filename = os.path.basename(urllib.parse.urlparse(final_url).path)
        return {
            'url': final_url,
            'filename': filename,
            'dump_version': dump_version,
            'etag': resp.headers.get('ETag', ''),
            'last_modified': resp.headers.get('Last-Modified', ''),
            'byte_size': int(resp.headers.get('Content-Length', '0')),
            'expected_sha1': expected_sha1,
        }

    entities_dir = _entities_base_dir(dump_url)
    versions = list_dated_dump_versions(session, entities_dir)
    if not versions:
        raise RuntimeError(
            f'No dated dump directories found at {entities_dir}.')

    for version in versions[:_MAX_DATED_DIRS_TO_PROBE]:
        filename = f'wikidata-{version}-all.json.bz2'
        dated_url = f'{entities_dir}{version}/{filename}'
        expected_sha1 = fetch_expected_sha1(session, dated_url, version)
        if not expected_sha1:
            logging.info(
                'Skipping dated dir %s (no %s entry in wikidata-%s-sha1sums.txt).',
                version, filename, version)
            continue
        resp = session.head(dated_url,
                            allow_redirects=True,
                            timeout=60,
                            headers={'User-Agent': USER_AGENT})
        if resp.status_code != 200:
            logging.warning('Skipping dated dir %s: HEAD %s returned %d.',
                            version, dated_url, resp.status_code)
            continue
        content_length = int(resp.headers.get('Content-Length', '0'))
        if content_length <= 0:
            logging.warning('Skipping dated dir %s: empty Content-Length.',
                            version)
            continue
        return {
            'url': resp.url,
            'filename': filename,
            'dump_version': version,
            'etag': resp.headers.get('ETag', ''),
            'last_modified': resp.headers.get('Last-Modified', ''),
            'byte_size': content_length,
            'expected_sha1': expected_sha1,
        }

    raise RuntimeError(
        f'Could not locate a dated wikidata-YYYYMMDD-all.json.bz2 with a valid '
        f'SHA1 checksum in the latest {_MAX_DATED_DIRS_TO_PROBE} directories at {entities_dir}.'
    )


def verify_matching_mirrors_with_etags(
    primary_url: str,
    mirror_urls: List[str],
    expected_bytes: int,
    expected_etag: str = '',
    session: Optional[requests.Session] = None,
) -> Tuple[List[str], Dict[str, str]]:
    """Returns ([primary_url] + matching mirrors, {url: verified_etag})."""
    valid = [primary_url]
    url_etags: Dict[str, str] = {primary_url: expected_etag}
    if not mirror_urls or not expected_bytes:
        return valid, url_etags
    owns_session = session is None
    sess = session or requests.Session()
    try:
        for url in mirror_urls:
            if not url or url in valid:
                continue
            try:
                resp = sess.head(url,
                                 allow_redirects=True,
                                 timeout=15,
                                 headers={'User-Agent': USER_AGENT})
                if resp.status_code != 200:
                    continue
                length = int(resp.headers.get('Content-Length', '0'))
                etag = resp.headers.get('ETag', '')
                if length == expected_bytes and (not expected_etag or not etag
                                                 or etag == expected_etag):
                    valid.append(resp.url)
                    url_etags[resp.url] = etag
            except requests.RequestException as exc:
                logging.warning('Skipping mirror %s: %s', url, exc)
    finally:
        if owns_session:
            sess.close()
    return valid, url_etags


def verify_matching_mirrors(
    primary_url: str,
    mirror_urls: List[str],
    expected_bytes: int,
    expected_etag: str = '',
    session: Optional[requests.Session] = None,
) -> List[str]:
    """Returns [primary_url] + any mirror URLs whose HEAD size (and ETag if set) match."""
    valid, _ = verify_matching_mirrors_with_etags(
        primary_url=primary_url,
        mirror_urls=mirror_urls,
        expected_bytes=expected_bytes,
        expected_etag=expected_etag,
        session=session,
    )
    return valid


def _download_single_part(
    part_idx: int,
    start_byte: int,
    end_byte: int,
    candidate_urls: List[str],
    part_path: str,
    etag: str = '',
    chunk_bytes: int = 1024 * 1024,
    max_retries: int = _MAX_RETRIES,
    session_factory=None,
    url_etags: Optional[Dict[str, str]] = None,
) -> Tuple[int, str, int]:
    """Downloads inclusive byte range [start_byte, end_byte] to part_path with 429 backoff."""
    expected_len = end_byte - start_byte + 1
    if os.path.exists(part_path) and os.path.getsize(part_path) == expected_len:
        return part_idx, part_path, expected_len

    tmp_path = f'{part_path}.tmp'
    owns_session = session_factory is None
    session = session_factory() if session_factory else requests.Session()
    attempt = 0
    primary_url = candidate_urls[0]
    no_if_match_urls: Set[str] = set()

    def _part_wait(retry_state: tenacity.RetryCallState) -> float:
        exc = retry_state.outcome.exception() if retry_state.outcome else None
        if isinstance(exc, requests.HTTPError) and exc.response is not None:
            if exc.response.status_code == 412:
                return 0.0
            retry_after = _parse_retry_after(
                exc.response.headers.get('Retry-After'))
            return float(
                max(retry_after, min(60, 2**retry_state.attempt_number)))
        return float(min(60, 2**retry_state.attempt_number))

    def _log_part_retry(retry_state: tenacity.RetryCallState) -> None:
        exc = retry_state.outcome.exception() if retry_state.outcome else None
        idx_attempt = retry_state.attempt_number
        failed_url = candidate_urls[(part_idx + idx_attempt - 1) %
                                    len(candidate_urls)]
        if (isinstance(exc, requests.HTTPError) and exc.response is not None and
                exc.response.status_code == 412):
            logging.warning(
                'Part %d mirror 412 on %s (attempt %d/%d); failing over.',
                part_idx, failed_url, idx_attempt, max_retries)
            return
        sleep_s = retry_state.next_action.sleep if retry_state.next_action else 0
        logging.warning(
            'Part %d transient error on %s (attempt %d/%d): %s. Sleeping %.0fs.',
            part_idx, failed_url, idx_attempt, max_retries, exc, sleep_s)

    try:
        retrying = tenacity.Retrying(
            stop=tenacity.stop_after_attempt(max_retries + 1),
            retry=tenacity.retry_if_exception_type(
                (requests.RequestException, _TransientPartError)),
            wait=_part_wait,
            before_sleep=_log_part_retry,
            reraise=True,
        )
        for attempt_state in retrying:
            with attempt_state:
                attempt = attempt_state.retry_state.attempt_number - 1
                url = candidate_urls[(part_idx + attempt) % len(candidate_urls)]
                written = 0
                if os.path.exists(tmp_path):
                    written = os.path.getsize(tmp_path)
                    if written == expected_len:
                        os.replace(tmp_path, part_path)
                        return part_idx, part_path, expected_len
                    if written > expected_len:
                        logging.warning(
                            'Discarding corrupt oversized temp file %s (%d > %d bytes).',
                            tmp_path, written, expected_len)
                        os.remove(tmp_path)
                        written = 0

                req_start = start_byte + written
                headers = {
                    'User-Agent': USER_AGENT,
                    'Range': f'bytes={req_start}-{end_byte}',
                }
                if url_etags is not None:
                    req_etag = url_etags.get(url, '')
                else:
                    req_etag = '' if url in no_if_match_urls else etag
                if req_etag:
                    headers['If-Match'] = req_etag

                with session.get(url,
                                 headers=headers,
                                 stream=True,
                                 timeout=(30, 120)) as resp:
                    if resp.status_code == 412:
                        if url != primary_url:
                            no_if_match_urls.add(url)
                            raise requests.HTTPError(
                                f'Mirror {url} rejected If-Match (HTTP 412); failing over.',
                                response=resp)
                        raise RuntimeError(
                            f'ETag mismatch (HTTP 412) on part {part_idx} ({url}).'
                        )
                    if resp.status_code in (429, 500, 502, 503, 504):
                        retry_after = _parse_retry_after(
                            resp.headers.get('Retry-After'))
                        raise requests.HTTPError(
                            f'HTTP {resp.status_code} (Retry-After={retry_after})',
                            response=resp)
                    if resp.status_code != 206:
                        raise RuntimeError(
                            f'Expected HTTP 206 for part {part_idx}, got {resp.status_code}'
                        )
                    mode = 'ab' if written > 0 else 'wb'
                    with open(tmp_path, mode) as out_f:
                        for chunk in resp.iter_content(chunk_size=chunk_bytes):
                            if chunk:
                                out_f.write(chunk)
                                written += len(chunk)
                                if written > expected_len:
                                    break
                    if written > expected_len:
                        try:
                            os.remove(tmp_path)
                        except OSError:
                            pass
                        raise _TransientPartError(
                            f'Oversized read on part {part_idx}: expected {expected_len}, got {written}'
                        )
                    if written != expected_len:
                        raise _TransientPartError(
                            f'Short read on part {part_idx}: expected {expected_len}, got {written}'
                        )
                    os.replace(tmp_path, part_path)
                    return part_idx, part_path, written
    except (requests.RequestException, _TransientPartError) as exc:
        raise RuntimeError(
            f'Failed part {part_idx} [{start_byte}-{end_byte}] after '
            f'{max_retries} retries: {exc}') from exc
    finally:
        if owns_session:
            session.close()


def download_dump_parallel(
    urls: List[str],
    out_stream,
    total_bytes: int,
    parts_dir: str,
    etag: str = '',
    part_size_bytes: int = _DEFAULT_PART_BYTES,
    num_workers: int = 4,
    max_retries: int = _MAX_RETRIES,
    keep_parts: bool = False,
    session_factory=None,
    url_etags: Optional[Dict[str, str]] = None,
    counters: Optional[Counters] = None,
) -> Dict[str, Any]:
    """Downloads byte-range parts in parallel across urls/mirrors and assembles with SHA1."""
    if total_bytes <= 0:
        raise ValueError('total_bytes must be > 0 for parallel download.')
    os.makedirs(parts_dir, exist_ok=True)

    ranges: List[Tuple[int, int, int, str]] = []
    offset = 0
    idx = 0
    while offset < total_bytes:
        end = min(total_bytes - 1, offset + part_size_bytes - 1)
        part_path = os.path.join(parts_dir, f'part_{idx:05d}.bz2part')
        ranges.append((idx, offset, end, part_path))
        offset = end + 1
        idx += 1

    logging.info(
        'Parallel download: %d parts (%d bytes) across %d worker(s), %d URL(s).',
        len(ranges), total_bytes, num_workers, len(urls))

    t_dl = time.time()
    parts_done = 0
    bytes_done = 0
    last_log_t = t_dl
    total_parts = len(ranges)
    progress_path = os.path.join(parts_dir, 'download_progress.json')

    with ThreadPoolExecutor(max_workers=max(1, num_workers)) as pool:
        futures = [
            pool.submit(
                _download_single_part,
                part_idx=p_idx,
                start_byte=st,
                end_byte=en,
                candidate_urls=urls,
                part_path=p_path,
                etag=etag,
                max_retries=max_retries,
                session_factory=session_factory,
                url_etags=url_etags,
            ) for p_idx, st, en, p_path in ranges
        ]
        for fut in as_completed(futures):
            _, _, part_bytes = fut.result()
            parts_done += 1
            bytes_done += part_bytes
            if counters is not None:
                counters.add_counter('processed', part_bytes)
                counters.add_counter('parts_downloaded', 1)
            now = time.time()
            if (parts_done == total_parts or parts_done % 10 == 0 or
                    now - last_log_t >= 30.0):
                elapsed = max(0.001, now - t_dl)
                rate_mib_s = (bytes_done / (1024 * 1024)) / elapsed
                pct = 100.0 * bytes_done / total_bytes
                rem_bytes = max(0, total_bytes - bytes_done)
                eta_min = (rem_bytes /
                           (bytes_done / elapsed)) / 60.0 if bytes_done else 0.0
                logging.info(
                    'Stage 0 progress: %d/%d parts (%.1f%%), %.2f/%.2f GiB, '
                    '%.2f MiB/s, ETA %.1f min',
                    parts_done,
                    total_parts,
                    pct,
                    bytes_done / (1024**3),
                    total_bytes / (1024**3),
                    rate_mib_s,
                    eta_min,
                )
                gcs_cache.write_json_atomic(
                    progress_path, {
                        'parts_done': parts_done,
                        'total_parts': total_parts,
                        'bytes_done': bytes_done,
                        'total_bytes': total_bytes,
                        'pct': round(pct, 2),
                        'rate_mib_s': round(rate_mib_s, 2),
                        'eta_min': round(eta_min, 1),
                        'elapsed_sec': round(elapsed, 1),
                    })
                last_log_t = now

    sha1 = hashlib.sha1()
    bytes_written = 0
    for _, _, _, part_path in ranges:
        with open(part_path, 'rb') as pf:
            while True:
                buf = pf.read(_CHUNK_BYTES)
                if not buf:
                    break
                out_stream.write(buf)
                sha1.update(buf)
                bytes_written += len(buf)
        if not keep_parts:
            os.remove(part_path)

    if bytes_written != total_bytes:
        raise RuntimeError(
            f'Assembled byte count mismatch: expected {total_bytes}, got {bytes_written}'
        )
    return {
        'bytes_written': bytes_written,
        'sha1': sha1.hexdigest(),
        'num_parts': len(ranges),
        'num_workers': num_workers,
    }


def stream_dump_with_resume(
    session: requests.Session,
    url: str,
    out_stream,
    etag: str = '',
    expected_bytes: int = 0,
    chunk_bytes: int = _CHUNK_BYTES,
    max_retries: int = _MAX_RETRIES,
    range_end: Optional[int] = None,
    counters: Optional[Counters] = None,
) -> Dict[str, Any]:
    """Streams URL to out_stream using HTTP Range + If-Match resume, computing SHA1."""
    sha1 = hashlib.sha1()
    bytes_written = 0
    attempt = 0

    while True:
        headers = {'User-Agent': USER_AGENT}
        if range_end is not None:
            headers['Range'] = f'bytes={bytes_written}-{range_end}'
            if etag:
                headers['If-Match'] = etag
        elif bytes_written > 0:
            headers['Range'] = f'bytes={bytes_written}-'
            if etag:
                headers['If-Match'] = etag
        try:
            with session.get(url,
                             headers=headers,
                             stream=True,
                             timeout=(30, 120)) as resp:
                if resp.status_code == 412:
                    raise RuntimeError(
                        f'ETag mismatch (HTTP 412) while resuming {url}; '
                        'upstream file changed mid-download.')
                if bytes_written > 0 and resp.status_code != 206:
                    raise RuntimeError(
                        f'Expected HTTP 206 Partial Content on resume, got {resp.status_code}'
                    )
                resp.raise_for_status()
                for chunk in resp.iter_content(chunk_size=chunk_bytes):
                    if not chunk:
                        continue
                    if range_end is not None:
                        remaining = (range_end + 1) - bytes_written
                        if remaining <= 0:
                            break
                        if len(chunk) > remaining:
                            chunk = chunk[:remaining]
                    out_stream.write(chunk)
                    sha1.update(chunk)
                    bytes_written += len(chunk)
                    if counters is not None:
                        counters.add_counter('processed', len(chunk))
                    if range_end is not None and bytes_written >= range_end + 1:
                        break
                break
        except requests.RequestException as exc:
            attempt += 1
            if attempt > max_retries:
                raise RuntimeError(
                    f'Failed streaming {url} after {max_retries} retries '
                    f'at offset {bytes_written}: {exc}') from exc
            sleep_s = min(60, 2**attempt)
            logging.warning(
                'Transient error at offset %d (attempt %d/%d): %s. Sleeping %ds.',
                bytes_written, attempt, max_retries, exc, sleep_s)
            time.sleep(sleep_s)

    if expected_bytes and bytes_written != expected_bytes:
        raise RuntimeError(
            f'Byte count mismatch for {url}: expected {expected_bytes}, got {bytes_written}'
        )
    return {'bytes_written': bytes_written, 'sha1': sha1.hexdigest()}


def run_download(
    gcs_base_path: str,
    dump_url: str = DEFAULT_DUMP_URL,
    max_age_days: int = 6,
    force_download: bool = False,
    num_workers: int = 1,
    part_size_bytes: int = _DEFAULT_PART_BYTES,
    mirror_urls: Optional[List[str]] = None,
    parts_staging_dir: Optional[str] = None,
    max_bytes: int = 0,
    session: Optional[requests.Session] = None,
    gcs_client=None,
    counters_csv: Optional[str] = None,
) -> Dict[str, Any]:
    """Downloads immutable Wikidata dump to versioned GCS unless a fresh cache exists."""
    counters = Counters()
    owns_session = session is None
    sess = session or requests.Session()
    try:
        info = resolve_immutable_dump_info(sess, dump_url)

        if not force_download:
            cached = gcs_cache.find_latest_valid_dump(
                gcs_base_path=gcs_base_path,
                max_age_days=max_age_days,
                expected_etag=info['etag'] or None,
                client=gcs_client,
            )
            if cached:
                cached_bytes = int(cached.get('byte_size', 0))
                counters.set_counter('cache_hit', 1)
                counters.set_counter('total', cached_bytes)
                counters.set_counter('processed', cached_bytes)
                if counters_csv:
                    gcs_cache.export_counters_csv(counters, counters_csv)
                logging.info('Stage 0 cache hit: reusing dump %s (%s).',
                             cached.get('dump_version'), cached.get('gcs_uri'))
                return cached

        version = info['dump_version']
        target_uri = gcs_cache.join_path(gcs_base_path, 'raw_dumps', version,
                                         info['filename'])
        meta_uri = gcs_cache.join_path(gcs_base_path, 'raw_dumps', version,
                                       'metadata.json')
        target_bytes = min(info['byte_size'],
                           max_bytes) if max_bytes > 0 else info['byte_size']
        counters.set_counter('cache_hit', 0)
        counters.set_counter('total', target_bytes)
        use_parallel = num_workers > 1 and target_bytes > 0

        candidate_urls = [info['url']]
        url_etags: Dict[str, str] = {info['url']: info['etag']}
        if use_parallel and mirror_urls:
            resolved_mirrors = [
                m if _DATED_DUMP_RE.search(m) else
                f"{_entities_base_dir(m)}{version}/{info['filename']}"
                for m in mirror_urls
            ]
            candidate_urls, url_etags = verify_matching_mirrors_with_etags(
                info['url'],
                resolved_mirrors,
                expected_bytes=info['byte_size'],
                expected_etag=info['etag'],
                session=sess,
            )

        logging.info('Downloading %s (%d bytes, workers=%d, urls=%d) -> %s',
                     info['url'], target_bytes, num_workers,
                     len(candidate_urls), target_uri)

        t0 = time.time()

        def _run_into_stream(out_f):
            if use_parallel:
                if parts_staging_dir:
                    return download_dump_parallel(
                        urls=candidate_urls,
                        out_stream=out_f,
                        total_bytes=target_bytes,
                        parts_dir=parts_staging_dir,
                        etag=info['etag'],
                        part_size_bytes=part_size_bytes,
                        num_workers=num_workers,
                        url_etags=url_etags,
                        counters=counters,
                    )
                parts_parent = _resolve_default_parts_parent(gcs_base_path)
                with tempfile.TemporaryDirectory(prefix='wd_parts_',
                                                 dir=parts_parent) as tmp_parts:
                    return download_dump_parallel(
                        urls=candidate_urls,
                        out_stream=out_f,
                        total_bytes=target_bytes,
                        parts_dir=tmp_parts,
                        etag=info['etag'],
                        part_size_bytes=part_size_bytes,
                        num_workers=num_workers,
                        url_etags=url_etags,
                        counters=counters,
                    )
            return stream_dump_with_resume(
                session=sess,
                url=info['url'],
                out_stream=out_f,
                etag=info['etag'],
                expected_bytes=target_bytes,
                range_end=(target_bytes - 1) if
                (max_bytes > 0 and target_bytes > 0) else None,
                counters=counters,
            )

        blob = None
        if gcs_cache.is_gcs_path(target_uri):
            from google.cloud import storage  # pylint: disable=import-outside-toplevel
            client = gcs_client or storage.Client()
            bucket_name, blob_name = gcs_cache.parse_gcs_uri(target_uri)
            blob = client.bucket(bucket_name).blob(blob_name)
            blob.chunk_size = _CHUNK_BYTES
            with blob.open('wb') as out_f:
                stats = _run_into_stream(out_f)
            if max_bytes == 0 and not info.get('expected_sha1'):
                raise RuntimeError(
                    f"Refusing to commit {target_uri} without a published SHA1 checksum."
                )
            if max_bytes == 0 and stats['sha1'] != info['expected_sha1']:
                try:
                    blob.delete()
                except Exception as del_exc:  # pylint: disable=broad-except
                    logging.warning(
                        'Failed to delete mismatched GCS blob %s: %s',
                        target_uri, del_exc)
                raise RuntimeError(
                    f"SHA1 mismatch for {target_uri}: expected {info['expected_sha1']}, "
                    f"got {stats['sha1']}")
        else:
            os.makedirs(os.path.dirname(os.path.abspath(target_uri)),
                        exist_ok=True)
            tmp_path = f'{target_uri}.part'
            try:
                with open(tmp_path, 'wb') as out_f:
                    stats = _run_into_stream(out_f)
                if max_bytes == 0 and info['expected_sha1'] and stats[
                        'sha1'] != info['expected_sha1']:
                    raise RuntimeError(
                        f"SHA1 mismatch for {target_uri}: expected {info['expected_sha1']}, "
                        f"got {stats['sha1']}")
                os.replace(tmp_path, target_uri)
            except Exception:
                if os.path.exists(tmp_path):
                    try:
                        os.remove(tmp_path)
                    except OSError:
                        pass
                raise

        elapsed = round(time.time() - t0, 2)
        metadata = {
            'status': 'COMMITTED',
            'dump_version': version,
            'gcs_uri': target_uri,
            'source_url': info['url'],
            'etag': info['etag'],
            'last_modified': info['last_modified'],
            'byte_size': stats['bytes_written'],
            'sha1': stats['sha1'],
            'num_workers': num_workers,
            'elapsed_sec': elapsed,
            'created_utc': datetime.now(timezone.utc).isoformat(),
        }
        gcs_cache.write_json_atomic(meta_uri, metadata, client=gcs_client)
        counters.set_counter('bytes_written', stats['bytes_written'])
        if counters_csv:
            gcs_cache.export_counters_csv(counters, counters_csv)
            if gcs_cache.is_gcs_path(gcs_base_path):
                gcs_cache.copy_file(
                    counters_csv,
                    gcs_cache.join_path(gcs_base_path, 'raw_dumps', version,
                                        os.path.basename(counters_csv)),
                    client=gcs_client,
                )
        logging.info('Committed %s in %.1fs (SHA1=%s).', meta_uri, elapsed,
                     stats['sha1'])
        return metadata
    finally:
        if owns_session:
            sess.close()


def _define_flags():
    flags.DEFINE_string(
        'gcs_base_path', gcs_cache.DEFAULT_TEST_GCS_BASE,
        'Base GCS or local path (e.g. gs://datcom-prod-imports/scripts/wikidata).'
    )
    flags.DEFINE_string('dump_url', DEFAULT_DUMP_URL,
                        'Wikidata JSON bz2 dump URL.')
    flags.DEFINE_integer('dump_max_age_days', 6,
                         'Max age in days to reuse an existing cached dump.')
    flags.DEFINE_bool('force_download', False,
                      'Bypass GCS cache and force a fresh download.')
    flags.DEFINE_integer(
        'num_workers', 4,
        'Number of parallel HTTP Range workers (1 = single-stream).')
    flags.DEFINE_integer('part_size_mb', 256,
                         'Part size in MiB for parallel range downloads.')
    flags.DEFINE_list(
        'mirror_urls', list(DEFAULT_MIRROR_URLS),
        'Comma-separated Wikimedia mirror URLs verified by Content-Length/ETag.'
    )
    flags.DEFINE_string(
        'parts_staging_dir', '',
        'Optional local staging directory for resumable byte-range parts.')
    flags.DEFINE_integer(
        'max_bytes', 0,
        'Optional byte cap for partial-dump staging/benchmarks (0 = full dump).'
    )
    flags.DEFINE_string('counters_csv', 'download_counters.csv',
                        'Path to write Stage 0 download counters CSV.')


def main(_):
    FLAGS = flags.FLAGS
    run_download(
        gcs_base_path=FLAGS.gcs_base_path,
        dump_url=FLAGS.dump_url,
        max_age_days=FLAGS.dump_max_age_days,
        force_download=FLAGS.force_download,
        num_workers=FLAGS.num_workers,
        part_size_bytes=FLAGS.part_size_mb * 1024 * 1024,
        mirror_urls=FLAGS.mirror_urls,
        parts_staging_dir=FLAGS.parts_staging_dir or None,
        max_bytes=FLAGS.max_bytes,
        counters_csv=FLAGS.counters_csv or None,
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
