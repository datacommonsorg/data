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
"""Download the unmodified raw BLS Current Population Survey (CPS) TSV file.

Uses curl_cffi with browser TLS impersonation rather than
util/download_util.py or util/download_util_script.py because
download.bls.gov Akamai WAF blocks standard Python requests TLS fingerprints
with HTTP 403 on GCP virtual machines.
"""

import os
from pathlib import Path
import time
from typing import Mapping, Optional, Sequence
from urllib import parse as urllib_parse

from absl import app
from absl import flags
from absl import logging
from curl_cffi import requests as curl_requests

_FLAGS = flags.FLAGS

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_RAW_DIR = os.path.join(SCRIPT_DIR, 'input_files', 'raw')

BLS_CPS_URL = 'https://download.bls.gov/pub/time.series/ln/ln.data.1.AllData'
RAW_FILENAME = 'ln.data.1.AllData'

DOWNLOAD_TIMEOUT_SECS = 600
DOWNLOAD_MAX_ATTEMPTS = 3
DOWNLOAD_RETRY_DELAY_SECS = 5.0
DOWNLOAD_CHUNK_BYTES = 1024 * 1024
DOWNLOAD_IMPERSONATE = 'chrome124'
SOFT_404_PREFIX_BYTES = 2048
RETRYABLE_STATUS_CODES = frozenset({403, 408, 429, 500, 502, 503, 504})
EXPECTED_REQUIRED_COLUMNS = frozenset({'series_id', 'year', 'period', 'value'})


class PermanentDownloadError(IOError):
    """Non-retryable HTTP download error (e.g., 404 Not Found)."""


def _define_flags() -> None:
    """Define CLI flags when executed as a standalone script."""
    flags.DEFINE_string(
        'raw_dir',
        DEFAULT_RAW_DIR,
        'Directory where the unmodified raw BLS CPS TSV file is saved.',
    )
    flags.DEFINE_string(
        'source_url',
        BLS_CPS_URL,
        'Source URL for the BLS CPS ln.data.1.AllData TSV file.',
    )


def _close_response(response: object) -> None:
    """Safely close a response object across curl_cffi versions."""
    close_fn = getattr(response, 'close', None)
    if callable(close_fn):
        close_fn()


def _cleanup_file(filepath: str) -> None:
    """Remove a temporary file if it exists."""
    if os.path.exists(filepath):
        os.remove(filepath)


def _redact_url_for_log(url: str) -> str:
    """Redact query string values before logging a URL."""
    parsed = urllib_parse.urlsplit(url)
    if not parsed.query:
        return url
    redacted_pairs = [(key, '<redacted>') for key, _ in urllib_parse.parse_qsl(
        parsed.query, keep_blank_values=True)]
    redacted_query = urllib_parse.urlencode(redacted_pairs)
    return urllib_parse.urlunsplit(
        (parsed.scheme, parsed.netloc, parsed.path, redacted_query, ''))


def _get_header_ci(headers: Optional[Mapping[str, str]],
                   name: str) -> Optional[str]:
    """Retrieve an HTTP header value case-insensitively."""
    if not headers:
        return None
    target = name.lower()
    for key, value in headers.items():
        if key.lower() == target:
            return value
    return None


def _validate_response_headers(response: object, log_url: str) -> Optional[int]:
    """Validate HTTP 200 Content-Type and extract expected Content-Length."""
    headers = getattr(response, 'headers', None)
    content_type = (_get_header_ci(headers, 'content-type') or '').lower()
    if ('text/html' in content_type or 'application/xhtml+xml' in content_type):
        raise ValueError(
            f'Received HTML error response (Content-Type={content_type!r}) '
            f'from {log_url}')

    content_encoding = (_get_header_ci(headers, 'content-encoding') or
                        '').strip().lower()
    raw_length = _get_header_ci(headers, 'content-length')
    if raw_length and (not content_encoding or content_encoding == 'identity'):
        try:
            expected_length = int(raw_length.strip())
            if expected_length >= 0:
                return expected_length
        except ValueError:
            logging.warning(
                'Ignoring non-numeric Content-Length header %r from %s',
                raw_length, log_url)
    return None


def _validate_raw_tsv(filepath: str, log_url: str) -> None:
    """Verify the downloaded file is a non-empty BLS CPS TSV, not a soft-404."""
    if not os.path.exists(filepath) or os.path.getsize(filepath) == 0:
        raise ValueError(f'Downloaded file {filepath} from {log_url} is empty.')

    with open(filepath, 'r', encoding='utf-8-sig', errors='replace') as fh:
        prefix = fh.read(SOFT_404_PREFIX_BYTES)

    lower_prefix = prefix.lower()
    non_empty_lines = [
        line.strip() for line in prefix.splitlines() if line.strip()
    ]
    first_line = non_empty_lines[0] if non_empty_lines else ''
    lower_first = first_line.lower()
    if (lower_first.startswith('<!doctype') or
            lower_first.startswith('<html') or
            lower_first.startswith('<?xml') or '<html' in lower_prefix or
            'access denied' in lower_prefix or
            '404 not found' in lower_prefix or
            'page not found' in lower_prefix):
        raise ValueError(
            f'Received HTML/XML or soft-404 error page instead of TSV from '
            f'{log_url}: {first_line[:120]!r}')

    if not first_line:
        raise ValueError(
            f'Downloaded file {filepath} from {log_url} contains only '
            f'whitespace.')

    header_cols = {
        col.strip().lower() for col in first_line.split('\t') if col.strip()
    }
    missing_cols = EXPECTED_REQUIRED_COLUMNS - header_cols
    if missing_cols:
        raise ValueError(
            f'Unexpected TSV header in {filepath} from {log_url}: missing '
            f'columns {sorted(missing_cols)} (got {sorted(header_cols)})')

    if len(non_empty_lines) < 2:
        # Handle files where a very long header exceeded SOFT_404_PREFIX_BYTES.
        with open(filepath, 'r', encoding='utf-8-sig', errors='replace') as fh:
            seen_header = False
            has_data = False
            for line in fh:
                if line.strip():
                    if not seen_header:
                        seen_header = True
                    else:
                        has_data = True
                        break
        if not has_data:
            raise ValueError(
                f'Downloaded file {filepath} from {log_url} has header only '
                f'and no data rows.')


def download_bls_cps_file(
    raw_dir: str = DEFAULT_RAW_DIR,
    source_url: str = BLS_CPS_URL,
    filename: str = RAW_FILENAME,
    max_attempts: int = DOWNLOAD_MAX_ATTEMPTS,
    retry_delay_secs: float = DOWNLOAD_RETRY_DELAY_SECS,
    timeout_secs: int = DOWNLOAD_TIMEOUT_SECS,
    session: Optional[curl_requests.Session] = None,
) -> str:
    """Download the raw BLS CPS TSV file atomically with bounded retries.

    Args:
      raw_dir: Destination directory for the unmodified raw TSV file.
      source_url: Source URL to fetch via HTTP GET.
      filename: Output filename inside raw_dir.
      max_attempts: Maximum number of download attempts (must be >= 1).
      retry_delay_secs: Initial backoff delay in seconds between retries.
      timeout_secs: Request timeout in seconds.
      session: Optional curl_cffi Session for connection reuse or testing.

    Returns:
      Absolute or normalized path to the atomically saved raw file.

    Raises:
      ValueError: If max_attempts < 1.
      PermanentDownloadError: On non-retryable HTTP errors (e.g., 404).
      RuntimeError: If all retry attempts fail.
    """
    if max_attempts < 1:
        raise ValueError(f'max_attempts must be >= 1, got {max_attempts}')

    Path(raw_dir).mkdir(parents=True, exist_ok=True)
    dest_path = os.path.join(raw_dir, filename)
    tmp_path = f'{dest_path}.tmp'
    log_url = _redact_url_for_log(source_url)

    delay = retry_delay_secs
    last_error: Optional[Exception] = None
    last_status: Optional[int] = None

    owned_session = None
    active_session = session
    if active_session is None:
        owned_session = curl_requests.Session(impersonate=DOWNLOAD_IMPERSONATE)
        active_session = owned_session

    try:
        for attempt in range(1, max_attempts + 1):
            last_status = None
            _cleanup_file(tmp_path)
            response = None
            committed = False
            try:
                logging.info(
                    'Download attempt %d/%d: GET %s (params=None, body=None, '
                    'impersonate=%s, timeout=%ds)',
                    attempt,
                    max_attempts,
                    log_url,
                    DOWNLOAD_IMPERSONATE,
                    timeout_secs,
                )
                response = active_session.get(
                    source_url,
                    timeout=timeout_secs,
                    stream=True,
                )
                status_code = response.status_code
                last_status = status_code

                if status_code != 200:
                    msg = (f'HTTP {status_code} downloading GET {log_url} '
                           f'(attempt {attempt}/{max_attempts})')
                    if status_code not in RETRYABLE_STATUS_CODES:
                        logging.error(
                            'Download status=FAILED: GET %s (params=None, '
                            'body=None, status=%d, attempt=%d/%d, '
                            'retryable=False)',
                            log_url,
                            status_code,
                            attempt,
                            max_attempts,
                        )
                        raise PermanentDownloadError(msg)
                    logging.warning(
                        'Download status=RETRY: GET %s (params=None, '
                        'body=None, status=%d, attempt=%d/%d); will retry.',
                        log_url,
                        status_code,
                        attempt,
                        max_attempts,
                    )
                    last_error = IOError(msg)
                else:
                    expected_length = _validate_response_headers(
                        response, log_url)
                    bytes_written = 0
                    with open(tmp_path, 'wb') as out_fh:
                        for chunk in response.iter_content(
                                chunk_size=DOWNLOAD_CHUNK_BYTES):
                            if chunk:
                                out_fh.write(chunk)
                                bytes_written += len(chunk)

                    if (expected_length is not None and
                            bytes_written != expected_length):
                        raise IOError(
                            f'Truncated download from {log_url}: wrote '
                            f'{bytes_written} bytes, expected Content-Length '
                            f'{expected_length} bytes')

                    _validate_raw_tsv(tmp_path, log_url)
                    os.replace(tmp_path, dest_path)
                    committed = True
                    logging.info(
                        'Download status=SUCCESS: GET %s -> %s (params=None, '
                        'body=None, status=%d, bytes=%d)',
                        log_url,
                        dest_path,
                        status_code,
                        bytes_written,
                    )
                    return dest_path

            except PermanentDownloadError:
                raise
            except (OSError, ValueError, curl_requests.RequestsError) as exc:
                last_error = exc
                logging.warning(
                    'Download status=RETRY: GET %s (params=None, body=None, '
                    'status=%s, attempt=%d/%d) failed with %s',
                    log_url,
                    last_status,
                    attempt,
                    max_attempts,
                    exc,
                )
            finally:
                if response is not None:
                    _close_response(response)
                if not committed:
                    _cleanup_file(tmp_path)

            if attempt < max_attempts:
                time.sleep(delay)
                delay *= 2

        logging.error(
            'Download status=FAILED: GET %s (params=None, body=None, '
            'status=%s) exhausted %d attempts: %s',
            log_url,
            last_status,
            max_attempts,
            last_error,
        )
        raise RuntimeError(
            f'Failed to download GET {log_url} after {max_attempts} '
            f'attempts (last_status={last_status}): {last_error}'
        ) from last_error
    finally:
        if owned_session is not None:
            owned_session.close()


def main(argv: Sequence[str]) -> None:
    del argv
    download_bls_cps_file(
        raw_dir=_FLAGS.raw_dir,
        source_url=_FLAGS.source_url,
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
