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
"""Shared download, politeness, WAF-bypass, and persistent-cache utilities for Census PEP."""

import datetime
import email.utils
import enum
import hashlib
import json
import os
import random
import re
import shutil
import tempfile
import time
from typing import Optional
from urllib import parse as urlparse

from absl import logging
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

DEFAULT_USER_AGENT = 'DataCommonsImport/1.0 (https://datacommons.org)'

TRANSIENT_STATUS_CODES = (408, 429, 500, 502, 503, 504, 520)
BLOCK_STATUS_CODES = (403, 429)

DEFAULT_MAX_ATTEMPTS = 4
DEFAULT_MIN_REQUEST_INTERVAL_SECS = 1.0
DEFAULT_BASE_BACKOFF_SECS = 2.0
DEFAULT_MAX_BACKOFF_SECS = 120.0
DEFAULT_MAX_RETRY_AFTER_SECS = 900.0
DEFAULT_CIRCUIT_BREAKER_THRESHOLD = 3
DEFAULT_MIN_SIZE_RATIO = 0.5
DEFAULT_MIN_SIZE_CHECK_BYTES = 1024
DEFAULT_MAX_FALLBACK_RUNS = 2
DEFAULT_MAX_FALLBACK_DAYS = 30.0

_HISTORICAL_YEAR_SEGMENT_RE = re.compile(
    r'/popest/(?:datasets|tables)/(\d{4})-(\d{4})/', re.IGNORECASE)
_CACHE_METADATA_FILENAME = '_cache_metadata.json'


class FailureClass(str, enum.Enum):
    """Structured failure classes for PEP download diagnostics and triage."""

    SOURCE_TRANSIENT = 'SOURCE_TRANSIENT'
    SOURCE_CHANGED = 'SOURCE_CHANGED'
    CODE_OR_INFRA = 'CODE_OR_INFRA'


class TransientDownloadError(Exception):
    """Raised when a transient download error occurs (e.g. WAF, HTML block, 429, 5xx)."""

    def __init__(
        self,
        message: str,
        failure_class: FailureClass = FailureClass.SOURCE_TRANSIENT,
        is_block: bool = False,
    ):
        super().__init__(message)
        self.failure_class = failure_class
        self.is_block = is_block


class CircuitBreakerOpenError(TransientDownloadError):
    """Raised when consecutive block responses trip the per-session circuit breaker."""

    def __init__(self, message: str):
        super().__init__(
            message,
            failure_class=FailureClass.SOURCE_TRANSIENT,
            is_block=True,
        )


class SourceChangedError(Exception):
    """Raised when an expected upstream Census file or format appears changed."""

    def __init__(self, message: str):
        super().__init__(message)
        self.failure_class = FailureClass.SOURCE_CHANGED


def _log_structured_event(
    level: str,
    failure_class: FailureClass,
    action: str,
    url: str,
    detail: str,
) -> None:
    """Emits a consistent structured log line for PEP triage and monitoring."""
    msg = (f'[PEP_DOWNLOAD] failure_class={failure_class.value} '
           f'action={action} url={url} detail={detail}')
    if level == 'error':
        logging.error(msg)
    elif level == 'warning':
        logging.warning(msg)
    else:
        logging.info(msg)


def is_html_response(response_or_content_type='',
                     first_bytes: bytes = b'') -> bool:
    """Returns True if the response headers or body indicate an HTML/WAF error page."""
    if hasattr(response_or_content_type, 'headers'):
        content_type = response_or_content_type.headers.get('Content-Type', '')
    else:
        content_type = str(response_or_content_type or '')
    if 'html' in content_type.lower():
        return True
    if first_bytes:
        head = first_bytes[:512].lstrip().lower()
        if (head.startswith(b'<html') or head.startswith(b'<!doctype html') or
                b'<title>request rejected</title>' in head or
                b'the requested url was rejected' in head or
                head.startswith(b'<head') or head.startswith(b'<body')):
            return True
    return False


def is_historical_census_url(url: str) -> bool:
    """Returns True if a Census PEP URL belongs to a frozen pre-2020 vintage.

    Frozen pre-2020 directories (e.g. 1900-1980, 1980-1990, 1990-2000,
    2000-2009, 2000-2010, 2010-2019, 2010-2020) never change upstream and can
    be served indefinitely from persistent cache once validated. Active 2020+
    vintages (e.g. 2020-2025) return False so they are refreshed on each run.
    """
    match = _HISTORICAL_YEAR_SEGMENT_RE.search(url or '')
    if not match:
        return False
    start_year = int(match.group(1))
    return start_year < 2020


def append_cache_buster(url: str, token: Optional[str] = None) -> str:
    """Appends or replaces a `_cb` query parameter to bypass poisoned CDN cache."""
    parts = urlparse.urlsplit(url)
    query_items = [
        (k, v)
        for k, v in urlparse.parse_qsl(parts.query, keep_blank_values=True)
        if k != '_cb'
    ]
    if token is None:
        token = f'{int(time.time())}_{random.randint(1000, 9999)}'
    query_items.append(('_cb', str(token)))
    new_query = urlparse.urlencode(query_items)
    return urlparse.urlunsplit(
        (parts.scheme, parts.netloc, parts.path, new_query, parts.fragment))


def parse_retry_after(
    header_value: Optional[str],
    max_seconds: float = DEFAULT_MAX_RETRY_AFTER_SECS,
) -> Optional[float]:
    """Parses an HTTP Retry-After header (seconds or HTTP-date), capped at max_seconds."""
    if not header_value:
        return None
    raw = str(header_value).strip()
    if not raw:
        return None
    try:
        seconds = float(raw)
        return max(0.0, min(seconds, max_seconds))
    except ValueError:
        pass
    try:
        dt = email.utils.parsedate_to_datetime(raw)
        if dt is None:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        now = datetime.datetime.now(datetime.timezone.utc)
        delta = (dt - now).total_seconds()
        return max(0.0, min(delta, max_seconds))
    except (TypeError, ValueError, OverflowError):
        return None


def _compute_backoff(
    attempt: int,
    retry_after_header: Optional[str] = None,
    base_backoff: float = DEFAULT_BASE_BACKOFF_SECS,
    max_backoff: float = DEFAULT_MAX_BACKOFF_SECS,
    max_retry_after: float = DEFAULT_MAX_RETRY_AFTER_SECS,
) -> float:
    """Computes retry delay honouring Retry-After or using jittered exponential backoff."""
    retry_after = parse_retry_after(retry_after_header,
                                    max_seconds=max_retry_after)
    if retry_after is not None:
        return retry_after
    exp_delay = min(base_backoff * (2**(attempt - 1)), max_backoff)
    return random.uniform(0.5 * exp_delay, exp_delay)


class _HostRateLimiter:
    """Enforces a minimum delay between consecutive requests to the same host."""

    def __init__(self,
                 min_interval_secs: float = DEFAULT_MIN_REQUEST_INTERVAL_SECS):
        self.min_interval_secs = max(0.0, float(min_interval_secs))
        self._last_request_by_host: dict[str, float] = {}

    def wait(self, url: str) -> None:
        if self.min_interval_secs <= 0:
            return
        host = urlparse.urlsplit(url).netloc.lower()
        now = time.monotonic()
        last = self._last_request_by_host.get(host)
        if last is not None:
            remaining = self.min_interval_secs - (now - last)
            if remaining > 0:
                time.sleep(remaining)
        self._last_request_by_host[host] = time.monotonic()


class DownloadCircuitBreaker:
    """Trips after N consecutive unrecovered 403/429/origin-WAF block responses."""

    def __init__(self, threshold: int = DEFAULT_CIRCUIT_BREAKER_THRESHOLD):
        self.threshold = max(1, int(threshold))
        self.consecutive_blocks = 0
        self.tripped = False
        self.last_reason = ''

    def check(self, url: str) -> None:
        if self.tripped:
            detail = (f'Circuit breaker open after {self.consecutive_blocks} '
                      f'consecutive block responses (last: {self.last_reason})')
            _log_structured_event('warning', FailureClass.SOURCE_TRANSIENT,
                                  'CIRCUIT_BREAKER_OPEN', url, detail)
            raise CircuitBreakerOpenError(detail)

    def record_success(self) -> None:
        self.consecutive_blocks = 0

    def record_block(self, url: str, reason: str) -> None:
        self.consecutive_blocks += 1
        self.last_reason = reason
        if self.consecutive_blocks >= self.threshold:
            self.tripped = True
            _log_structured_event(
                'warning',
                FailureClass.SOURCE_TRANSIENT,
                'CIRCUIT_BREAKER_TRIPPED',
                url,
                f'Consecutive blocks={self.consecutive_blocks}/{self.threshold}; {reason}',
            )


def _get_session_rate_limiter(
        session: requests.Session) -> Optional[_HostRateLimiter]:
    limiter = getattr(session, '_pep_rate_limiter', None)
    return limiter if isinstance(limiter, _HostRateLimiter) else None


def _get_session_circuit_breaker(
        session: requests.Session) -> Optional[DownloadCircuitBreaker]:
    breaker = getattr(session, '_pep_circuit_breaker', None)
    return breaker if isinstance(breaker, DownloadCircuitBreaker) else None


def _get_session_max_attempts(
    session: requests.Session,
    max_attempts: Optional[int],
) -> int:
    if max_attempts is not None:
        return max(1, int(max_attempts))
    session_attempts = getattr(session, '_pep_max_attempts', None)
    if isinstance(session_attempts, int) and session_attempts >= 1:
        return session_attempts
    return DEFAULT_MAX_ATTEMPTS


def create_retry_session(
    retries: Optional[int] = None,
    backoff_factor: Optional[float] = None,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    min_request_interval: float = DEFAULT_MIN_REQUEST_INTERVAL_SECS,
    circuit_breaker_threshold: int = DEFAULT_CIRCUIT_BREAKER_THRESHOLD,
) -> requests.Session:
    """Creates a polite, single-connection requests.Session with no nested urllib3 retries.

    All retry, backoff, Retry-After, rate-limiting, cache-busting, and
    circuit-breaker logic is handled in a single layer by `head_with_html_retry`,
    `download_with_retry`, and `fetch_url_bytes`.

    Args:
        retries: Optional legacy alias for max_attempts (capped to single-layer).
        backoff_factor: Deprecated legacy parameter kept for signature compatibility.
        max_attempts: Maximum total attempts per URL in single-layer retry helpers.
        min_request_interval: Minimum seconds between requests to the same host.
        circuit_breaker_threshold: Consecutive block responses before tripping breaker.
    """
    del backoff_factor  # Backoff is managed centrally with jitter and Retry-After.
    effective_attempts = max(
        1, int(retries if retries is not None else max_attempts))
    session = requests.Session()
    session.headers.update({
        'User-Agent': DEFAULT_USER_AGENT,
        'Accept': '*/*',
    })
    # Disable urllib3's hidden retry layer to prevent nested retry amplification,
    # and cap connection pool size to 1 so only one connection hits Census at a time.
    no_nested_retry = Retry(
        total=0,
        connect=0,
        read=0,
        status=0,
        raise_on_status=False,
    )
    adapter = HTTPAdapter(
        pool_connections=1,
        pool_maxsize=1,
        max_retries=no_nested_retry,
    )
    session.mount('https://', adapter)
    session.mount('http://', adapter)
    session._pep_rate_limiter = _HostRateLimiter(
        min_interval_secs=min_request_interval)
    session._pep_circuit_breaker = DownloadCircuitBreaker(
        threshold=circuit_breaker_threshold)
    session._pep_max_attempts = effective_attempts
    return session


def head_with_html_retry(
    session: requests.Session,
    url: str,
    timeout: int = 30,
    max_attempts: Optional[int] = None,
) -> requests.Response:
    """Performs a polite HEAD request with single-layer retry and retry-only cache-busting."""
    attempts = _get_session_max_attempts(session, max_attempts)
    limiter = _get_session_rate_limiter(session)
    breaker = _get_session_circuit_breaker(session)
    is_html_url = url.lower().endswith(('.html', '.htm'))
    use_cache_buster = False
    last_error: Optional[Exception] = None

    for attempt in range(1, attempts + 1):
        if breaker is not None:
            breaker.check(url)
        request_url = (append_cache_buster(url) if use_cache_buster else url)
        if limiter is not None:
            limiter.wait(request_url)

        logging.info(f'Requesting HEAD URL (attempt {attempt}/{attempts}): '
                     f'{request_url}')
        try:
            response = session.head(request_url,
                                    timeout=timeout,
                                    allow_redirects=True)
        except (requests.exceptions.Timeout,
                requests.exceptions.ConnectionError) as exc:
            last_error = exc
            _log_structured_event('warning', FailureClass.SOURCE_TRANSIENT,
                                  'HEAD_NETWORK_ERROR', url,
                                  f'attempt={attempt}/{attempts} err={exc}')
            if attempt < attempts:
                time.sleep(_compute_backoff(attempt))
                continue
            raise TransientDownloadError(
                f'HEAD request failed after {attempts} attempts for {url}: {exc}'
            ) from exc

        status = response.status_code
        retry_after = response.headers.get('Retry-After')

        if status == 404:
            if breaker is not None:
                breaker.record_success()
            return response

        if status == 403:
            reason = f'HTTP 403 Forbidden on HEAD for {url}'
            if breaker is not None:
                breaker.record_block(url, reason)
            _log_structured_event('warning', FailureClass.SOURCE_TRANSIENT,
                                  'HEAD_BLOCKED_403', url, reason)
            raise TransientDownloadError(reason, is_block=True)

        if status in TRANSIENT_STATUS_CODES:
            reason = f'HTTP {status} on HEAD for {url}'
            if status in BLOCK_STATUS_CODES and breaker is not None:
                breaker.record_block(url, reason)
            _log_structured_event(
                'warning', FailureClass.SOURCE_TRANSIENT, f'HEAD_HTTP_{status}',
                url, f'attempt={attempt}/{attempts} retry_after={retry_after}')
            last_error = TransientDownloadError(
                reason, is_block=(status in BLOCK_STATUS_CODES))
            if attempt < attempts:
                if breaker is not None:
                    breaker.check(url)
                time.sleep(
                    _compute_backoff(attempt, retry_after_header=retry_after))
                continue
            raise last_error

        if status == 200 and not is_html_url and is_html_response(response):
            content_type = response.headers.get('Content-Type', '')
            reason = (f'Server returned HTML (Content-Type: {content_type}) '
                      f'for non-HTML URL: {url}')
            if use_cache_buster and breaker is not None:
                breaker.record_block(url, reason)
            _log_structured_event(
                'warning', FailureClass.SOURCE_TRANSIENT, 'HEAD_WAF_HTML', url,
                f'attempt={attempt}/{attempts} cache_busted={use_cache_buster} '
                f'content_type={content_type}')
            last_error = TransientDownloadError(reason, is_block=True)
            use_cache_buster = True
            if attempt < attempts:
                if breaker is not None:
                    breaker.check(url)
                time.sleep(_compute_backoff(attempt))
                continue
            if breaker is not None and not breaker.tripped:
                breaker.record_block(url, reason)
            raise last_error

        if breaker is not None:
            breaker.record_success()
        return response

    raise last_error or TransientDownloadError(
        f'HEAD failed after {attempts} attempts for {url}')


def download_with_retry(
    session: requests.Session,
    url: str,
    dest_path: str,
    timeout: int = 120,
    max_attempts: Optional[int] = None,
    expected_min_bytes: Optional[int] = None,
) -> str:
    """Downloads a URL to dest_path atomically with single-layer retry and WAF bypass.

    Attempt 1 always requests the canonical CDN URL. Only if an HTML/WAF block
    page is detected (in headers or initial body bytes) do subsequent retries
    append a fresh `_cb` cache-busting query parameter to bypass poisoned CDN
    edge entries.
    """
    attempts = _get_session_max_attempts(session, max_attempts)
    limiter = _get_session_rate_limiter(session)
    breaker = _get_session_circuit_breaker(session)
    is_html_url = url.lower().endswith(('.html', '.htm'))
    use_cache_buster = False
    last_error: Optional[Exception] = None

    dest_dir = os.path.dirname(os.path.abspath(dest_path)) or '.'
    os.makedirs(dest_dir, exist_ok=True)
    suffix = os.path.splitext(dest_path)[1] or '.tmp'

    for attempt in range(1, attempts + 1):
        if breaker is not None:
            breaker.check(url)
        request_url = (append_cache_buster(url) if use_cache_buster else url)
        if limiter is not None:
            limiter.wait(request_url)

        logging.info(f'Downloading file (GET attempt {attempt}/{attempts}) '
                     f'from URL: {request_url} -> {dest_path}')
        tmp_path = None
        try:
            with session.get(request_url, stream=True,
                             timeout=timeout) as response:
                status = response.status_code
                retry_after = response.headers.get('Retry-After')

                if status == 403:
                    reason = f'HTTP 403 Forbidden for URL: {url}'
                    if breaker is not None:
                        breaker.record_block(url, reason)
                    _log_structured_event('warning',
                                          FailureClass.SOURCE_TRANSIENT,
                                          'GET_BLOCKED_403', url, reason)
                    raise TransientDownloadError(reason, is_block=True)

                if status in TRANSIENT_STATUS_CODES:
                    reason = (f'Server returned transient status code {status} '
                              f'for URL: {url}')
                    if status in BLOCK_STATUS_CODES and breaker is not None:
                        breaker.record_block(url, reason)
                    _log_structured_event(
                        'warning', FailureClass.SOURCE_TRANSIENT,
                        f'GET_HTTP_{status}', url,
                        f'attempt={attempt}/{attempts} retry_after={retry_after}'
                    )
                    last_error = TransientDownloadError(
                        reason, is_block=(status in BLOCK_STATUS_CODES))
                    if attempt < attempts:
                        if breaker is not None:
                            breaker.check(url)
                        time.sleep(
                            _compute_backoff(attempt,
                                             retry_after_header=retry_after))
                        continue
                    raise last_error

                if status == 404:
                    if breaker is not None:
                        breaker.record_success()
                    _log_structured_event('warning',
                                          FailureClass.SOURCE_CHANGED,
                                          'GET_HTTP_404', url,
                                          'Upstream file returned 404')
                    response.raise_for_status()

                response.raise_for_status()

                content_type = response.headers.get('Content-Type', '')
                if not is_html_url and is_html_response(content_type):
                    reason = (
                        f'Server returned HTML error page '
                        f'(Content-Type: {content_type}) for non-HTML URL: {url}'
                    )
                    if use_cache_buster and breaker is not None:
                        breaker.record_block(url, reason)
                    _log_structured_event(
                        'warning', FailureClass.SOURCE_TRANSIENT,
                        'GET_WAF_HTML_HEADER', url,
                        f'attempt={attempt}/{attempts} '
                        f'cache_busted={use_cache_buster} '
                        f'content_type={content_type}')
                    last_error = TransientDownloadError(reason, is_block=True)
                    use_cache_buster = True
                    if attempt < attempts:
                        if breaker is not None:
                            breaker.check(url)
                        time.sleep(_compute_backoff(attempt))
                        continue
                    if breaker is not None and not breaker.tripped:
                        breaker.record_block(url, reason)
                    raise last_error

                fd, tmp_path = tempfile.mkstemp(dir=dest_dir, suffix=suffix)
                first_chunk = b''
                total_bytes = 0
                waf_detected = False
                with os.fdopen(fd, 'wb') as f:
                    for chunk in response.iter_content(chunk_size=65536):
                        if chunk:
                            if not first_chunk:
                                first_chunk = chunk[:512]
                                if not is_html_url and is_html_response(
                                        content_type, first_chunk):
                                    waf_detected = True
                                    break
                            f.write(chunk)
                            total_bytes += len(chunk)

                if waf_detected:
                    reason = (
                        f'Server returned HTML error page '
                        f'(Content-Type: {content_type}) for non-HTML URL: {url}'
                    )
                    if use_cache_buster and breaker is not None:
                        breaker.record_block(url, reason)
                    _log_structured_event(
                        'warning', FailureClass.SOURCE_TRANSIENT,
                        'GET_WAF_HTML_BODY', url,
                        f'attempt={attempt}/{attempts} '
                        f'cache_busted={use_cache_buster}')
                    last_error = TransientDownloadError(reason, is_block=True)
                    use_cache_buster = True
                    if attempt < attempts:
                        if breaker is not None:
                            breaker.check(url)
                        time.sleep(_compute_backoff(attempt))
                        continue
                    if breaker is not None and not breaker.tripped:
                        breaker.record_block(url, reason)
                    raise last_error

                if total_bytes == 0:
                    reason = f'Downloaded empty file from URL: {url}'
                    _log_structured_event('warning',
                                          FailureClass.SOURCE_TRANSIENT,
                                          'GET_EMPTY_FILE', url,
                                          f'attempt={attempt}/{attempts}')
                    last_error = TransientDownloadError(reason)
                    if attempt < attempts:
                        time.sleep(_compute_backoff(attempt))
                        continue
                    raise last_error

                if (expected_min_bytes is not None and
                        total_bytes < expected_min_bytes):
                    reason = (
                        f'Downloaded file appears truncated ({total_bytes} bytes '
                        f'< expected minimum {expected_min_bytes} bytes) for URL: {url}'
                    )
                    _log_structured_event('warning',
                                          FailureClass.SOURCE_TRANSIENT,
                                          'GET_TRUNCATED_FILE', url, reason)
                    last_error = TransientDownloadError(reason)
                    if attempt < attempts:
                        time.sleep(_compute_backoff(attempt))
                        continue
                    raise last_error

                os.replace(tmp_path, dest_path)
                tmp_path = None
                if breaker is not None:
                    breaker.record_success()
                logging.info(
                    f'Downloaded file: {dest_path} ({total_bytes} bytes)')
                return dest_path

        except (requests.exceptions.Timeout,
                requests.exceptions.ConnectionError) as exc:
            last_error = exc
            _log_structured_event('warning', FailureClass.SOURCE_TRANSIENT,
                                  'GET_NETWORK_ERROR', url,
                                  f'attempt={attempt}/{attempts} err={exc}')
            if attempt < attempts:
                time.sleep(_compute_backoff(attempt))
                continue
            raise TransientDownloadError(
                f'Download failed after {attempts} attempts for {url}: {exc}'
            ) from exc
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass

    raise last_error or TransientDownloadError(
        f'Download failed after {attempts} attempts for {url}')


def fetch_url_bytes(
    session: requests.Session,
    url: str,
    timeout: int = 120,
    max_attempts: Optional[int] = None,
    expected_min_bytes: Optional[int] = None,
) -> bytes:
    """Downloads a URL into memory with the same single-layer retry and WAF bypass logic."""
    with tempfile.TemporaryDirectory() as tmp_dir:
        basename = os.path.basename(
            urlparse.urlsplit(url).path) or 'payload.bin'
        tmp_dest = os.path.join(tmp_dir, basename)
        download_with_retry(
            session,
            url,
            tmp_dest,
            timeout=timeout,
            max_attempts=max_attempts,
            expected_min_bytes=expected_min_bytes,
        )
        with open(tmp_dest, 'rb') as f:
            return f.read()


def get_gcs_cache_dir(
    module_dir: str,
    subdir: str = 'pep_download_cache',
) -> Optional[str]:
    """Returns a subdirectory under `<module_dir>/gcs_folder` when mounted, else None.

    In Cloud Batch, the import executor mounts `datcom-volume-mount` and symlinks
    `<import_dir>/gcs_folder` before running user scripts. Checking for the mount
    directory ensures Cloud Batch always gets persistent caching while local unit
    tests do not litter the repository tree.
    """
    gcs_root = os.path.join(module_dir, 'gcs_folder')
    if not os.path.isdir(gcs_root):
        return None
    cache_dir = os.path.join(gcs_root, subdir)
    os.makedirs(cache_dir, exist_ok=True)
    return cache_dir


def _atomic_copy_file(src_path: str, dest_path: str) -> None:
    """Copies src_path to dest_path atomically within dest_path's directory."""
    dest_dir = os.path.dirname(os.path.abspath(dest_path)) or '.'
    os.makedirs(dest_dir, exist_ok=True)
    suffix = os.path.splitext(dest_path)[1] or '.tmp'
    fd, tmp_path = tempfile.mkstemp(dir=dest_dir, suffix=suffix)
    os.close(fd)
    try:
        shutil.copyfile(src_path, tmp_path)
        os.replace(tmp_path, dest_path)
        tmp_path = None
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def _is_valid_cached_file(file_path: str, url: str) -> bool:
    """Returns True if file_path exists, is non-empty, and is not a cached HTML error page."""
    if not os.path.isfile(file_path):
        return False
    try:
        if os.path.getsize(file_path) == 0:
            return False
        if not url.lower().endswith(('.html', '.htm')):
            with open(file_path, 'rb') as f:
                head = f.read(512)
            if is_html_response('', head):
                return False
        return True
    except OSError:
        return False


class PersistentDownloadCache:
    """Persistent GCS-backed cache for frozen pre-2020 inputs and 2020+ fallback.

    - Frozen pre-2020 URLs (`is_historical=True`) are served from cache
      indefinitely after one validated download, eliminating >95% of Census
      requests.
    - Active 2020+ URLs (`is_historical=False`) are refreshed each run with
      integrity + size-drop verification. If a refresh fails due to a transient
      source block, the last-known-good cached copy is reused up to
      `max_fallback_runs` consecutive runs and `max_fallback_days` days before
      escalating loudly.
    """

    def __init__(
        self,
        cache_dir: str,
        max_fallback_runs: int = DEFAULT_MAX_FALLBACK_RUNS,
        max_fallback_days: float = DEFAULT_MAX_FALLBACK_DAYS,
        min_size_ratio: float = DEFAULT_MIN_SIZE_RATIO,
    ):
        self.cache_dir = cache_dir
        self.max_fallback_runs = max(0, int(max_fallback_runs))
        self.max_fallback_days = max(0.0, float(max_fallback_days))
        self.min_size_ratio = max(0.0, float(min_size_ratio))
        self._metadata_path = os.path.join(cache_dir, _CACHE_METADATA_FILENAME)
        os.makedirs(self.cache_dir, exist_ok=True)

    def _load_metadata(self) -> dict:
        if not os.path.isfile(self._metadata_path):
            return {}
        try:
            with open(self._metadata_path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError) as exc:
            logging.warning(
                f'Could not read cache metadata {self._metadata_path}: {exc}')
            return {}

    def _save_metadata(self, metadata: dict) -> None:
        fd, tmp_path = tempfile.mkstemp(dir=self.cache_dir, suffix='.json')
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                json.dump(metadata, f, indent=2, sort_keys=True)
            os.replace(tmp_path, self._metadata_path)
            tmp_path = None
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass

    def get_cached_path(self, url: str, cache_key: Optional[str] = None) -> str:
        """Returns the collision-safe cache path for a URL (or explicit cache_key)."""
        if cache_key:
            safe_key = os.path.basename(cache_key)
            return os.path.join(self.cache_dir, safe_key)
        digest = hashlib.sha256(url.encode('utf-8')).hexdigest()[:12]
        basename = os.path.basename(urlparse.urlsplit(url).path) or 'file.dat'
        safe_name = re.sub(r'[^A-Za-z0-9._-]', '_', basename)
        return os.path.join(self.cache_dir, f'{digest}_{safe_name}')

    def record_success(self, url: str, cached_path: str) -> None:
        """Updates metadata after a fresh validated download succeeds."""
        metadata = self._load_metadata()
        size = os.path.getsize(cached_path) if os.path.isfile(
            cached_path) else 0
        metadata[url] = {
            'cached_file': os.path.basename(cached_path),
            'size': size,
            'last_success_ts': time.time(),
            'fallback_runs': 0,
            'fallback_since_ts': None,
        }
        self._save_metadata(metadata)

    def check_and_record_fallback(
        self,
        url: str,
        cached_path: str,
        error: Exception,
    ) -> bool:
        """Records a fallback event and returns True if within staleness budget.

        Returns False (caller should escalate loudly) if the URL has been stuck
        in fallback longer than `max_fallback_runs` or `max_fallback_days`.
        """
        if not _is_valid_cached_file(cached_path, url):
            return False

        now = time.time()
        metadata = self._load_metadata()
        entry = metadata.get(url, {})
        fallback_runs = int(entry.get('fallback_runs') or 0) + 1
        fallback_since = entry.get('fallback_since_ts')
        if fallback_since is None:
            fallback_since = now
        fallback_age_days = max(0.0, (now - float(fallback_since)) / 86400.0)

        entry.update({
            'cached_file': os.path.basename(cached_path),
            'size': os.path.getsize(cached_path),
            'fallback_runs': fallback_runs,
            'fallback_since_ts': fallback_since,
            'last_fallback_ts': now,
            'last_error': str(error),
        })
        metadata[url] = entry
        self._save_metadata(metadata)

        if (fallback_runs <= self.max_fallback_runs and
                fallback_age_days <= self.max_fallback_days):
            _log_structured_event(
                'warning',
                FailureClass.SOURCE_TRANSIENT,
                'FALLBACK_TO_CACHE',
                url,
                f'Using last-known-good cached copy {cached_path} '
                f'(fallback_runs={fallback_runs}/{self.max_fallback_runs}, '
                f'fallback_age_days={fallback_age_days:.1f}/{self.max_fallback_days:.1f}, '
                f'err={error})',
            )
            return True

        _log_structured_event(
            'error',
            FailureClass.SOURCE_TRANSIENT,
            'ESCALATE_FALLBACK_EXHAUSTED',
            url,
            f'Fallback staleness budget exhausted '
            f'(fallback_runs={fallback_runs}/{self.max_fallback_runs}, '
            f'fallback_age_days={fallback_age_days:.1f}/{self.max_fallback_days:.1f}, '
            f'err={error}); manual or semi-automated intervention required',
        )
        return False

    def download_to_path(
        self,
        session: requests.Session,
        url: str,
        dest_path: str,
        is_historical: Optional[bool] = None,
        cache_key: Optional[str] = None,
        timeout: int = 120,
        max_attempts: Optional[int] = None,
    ) -> str:
        """Downloads url to dest_path using persistent cache and staleness-bounded fallback."""
        historical = (is_historical_census_url(url)
                      if is_historical is None else bool(is_historical))
        cached_path = self.get_cached_path(url, cache_key=cache_key)
        has_valid_cache = _is_valid_cached_file(cached_path, url)

        if historical and has_valid_cache:
            logging.info(
                f'Cache hit for immutable pre-2020 file: {url} -> {cached_path}'
            )
            _atomic_copy_file(cached_path, dest_path)
            return dest_path

        expected_min_bytes = None
        if has_valid_cache and self.min_size_ratio > 0:
            prev_size = os.path.getsize(cached_path)
            if prev_size >= DEFAULT_MIN_SIZE_CHECK_BYTES:
                expected_min_bytes = int(prev_size * self.min_size_ratio)

        try:
            download_with_retry(
                session,
                url,
                dest_path,
                timeout=timeout,
                max_attempts=max_attempts,
                expected_min_bytes=expected_min_bytes,
            )
            _atomic_copy_file(dest_path, cached_path)
            self.record_success(url, cached_path)
            return dest_path
        except (TransientDownloadError, requests.exceptions.RequestException,
                OSError) as exc:
            if has_valid_cache and self.check_and_record_fallback(
                    url, cached_path, exc):
                _atomic_copy_file(cached_path, dest_path)
                return dest_path
            raise

    def fetch_bytes(
        self,
        session: requests.Session,
        url: str,
        is_historical: Optional[bool] = None,
        cache_key: Optional[str] = None,
        timeout: int = 120,
        max_attempts: Optional[int] = None,
    ) -> bytes:
        """Fetches url bytes using persistent cache and staleness-bounded fallback."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            basename = os.path.basename(
                urlparse.urlsplit(url).path) or 'payload.bin'
            tmp_dest = os.path.join(tmp_dir, basename)
            self.download_to_path(
                session,
                url,
                tmp_dest,
                is_historical=is_historical,
                cache_key=cache_key,
                timeout=timeout,
                max_attempts=max_attempts,
            )
            with open(tmp_dest, 'rb') as f:
                return f.read()


def download_with_cache(
    session: requests.Session,
    url: str,
    dest_path: str,
    cache_dir: Optional[str] = None,
    is_historical: Optional[bool] = None,
    cache_key: Optional[str] = None,
    timeout: int = 120,
    max_attempts: Optional[int] = None,
    max_fallback_runs: int = DEFAULT_MAX_FALLBACK_RUNS,
    max_fallback_days: float = DEFAULT_MAX_FALLBACK_DAYS,
) -> str:
    """Downloads url to dest_path, using PersistentDownloadCache when cache_dir is set."""
    if not cache_dir:
        return download_with_retry(
            session,
            url,
            dest_path,
            timeout=timeout,
            max_attempts=max_attempts,
        )
    cache = PersistentDownloadCache(
        cache_dir=cache_dir,
        max_fallback_runs=max_fallback_runs,
        max_fallback_days=max_fallback_days,
    )
    return cache.download_to_path(
        session,
        url,
        dest_path,
        is_historical=is_historical,
        cache_key=cache_key,
        timeout=timeout,
        max_attempts=max_attempts,
    )


def fetch_url_bytes_with_cache(
    session: requests.Session,
    url: str,
    cache_dir: Optional[str] = None,
    is_historical: Optional[bool] = None,
    cache_key: Optional[str] = None,
    timeout: int = 120,
    max_attempts: Optional[int] = None,
    max_fallback_runs: int = DEFAULT_MAX_FALLBACK_RUNS,
    max_fallback_days: float = DEFAULT_MAX_FALLBACK_DAYS,
) -> bytes:
    """Fetches url bytes, using PersistentDownloadCache when cache_dir is set."""
    if not cache_dir:
        return fetch_url_bytes(
            session,
            url,
            timeout=timeout,
            max_attempts=max_attempts,
        )
    cache = PersistentDownloadCache(
        cache_dir=cache_dir,
        max_fallback_runs=max_fallback_runs,
        max_fallback_days=max_fallback_days,
    )
    return cache.fetch_bytes(
        session,
        url,
        is_historical=is_historical,
        cache_key=cache_key,
        timeout=timeout,
        max_attempts=max_attempts,
    )


def atomic_to_csv(df, target_path: str, **kwargs):
    """Writes a DataFrame to CSV atomically via a temporary file."""
    dest_dir = os.path.dirname(os.path.abspath(target_path)) or '.'
    os.makedirs(dest_dir, exist_ok=True)
    suffix = os.path.splitext(target_path)[1] or '.csv'
    fd, tmp_path = tempfile.mkstemp(dir=dest_dir, suffix=suffix)
    os.close(fd)
    try:
        df.to_csv(tmp_path, **kwargs)
        os.replace(tmp_path, target_path)
        tmp_path = None
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def atomic_to_excel(df, target_path: str, **kwargs):
    """Writes a DataFrame to Excel atomically via a temporary file."""
    dest_dir = os.path.dirname(os.path.abspath(target_path)) or '.'
    os.makedirs(dest_dir, exist_ok=True)
    suffix = os.path.splitext(target_path)[1] or '.xlsx'
    fd, tmp_path = tempfile.mkstemp(dir=dest_dir, suffix=suffix)
    os.close(fd)
    try:
        df.to_excel(tmp_path, **kwargs)
        os.replace(tmp_path, target_path)
        tmp_path = None
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


# Aliases for backwards compatibility with existing PEP code
_create_retry_session = create_retry_session
_is_html_response = is_html_response
_head_with_html_retry = head_with_html_retry
