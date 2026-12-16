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
"""Downloads raw U.S. BLS Consumer Price Index (CPI) time-series flat files.

Downloads the three BLS All-Items flat text files (CPI-U, CPI-W, and C-CPI-U)
unchanged into the import run folder (`artifacts/BLS_CPI/input_files/` by
default).

This script uses `curl_cffi.requests` with browser TLS impersonation
(`chrome124`) rather than `util/download_util.py` or
`util/download_util_script.py` because `download.bls.gov` rejects standard
`requests` TLS fingerprints with HTTP 403.

Usage:
  python3 download.py --output_dir=artifacts/BLS_CPI/input_files
"""

from collections.abc import Mapping
import os
import tempfile

from absl import app
from absl import flags
from absl import logging
from curl_cffi import requests
import frozendict
from retry import retry

_FLAGS = flags.FLAGS
_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))

DEFAULT_OUTPUT_DIR = 'artifacts/BLS_CPI/input_files'
DEFAULT_TIMEOUT_SECONDS = 60
DEFAULT_RETRY_TRIES = 3
DEFAULT_RETRY_DELAY_SECONDS = 5
DEFAULT_RETRY_BACKOFF = 2
_IMPERSONATE_BROWSER = 'chrome124'

CSV_URLS = frozendict.frozendict({
    'cpi_u': 'https://download.bls.gov/pub/time.series/cu/cu.data.1.AllItems',
    'cpi_w': 'https://download.bls.gov/pub/time.series/cw/cw.data.1.AllItems',
    'c_cpi_u': 'https://download.bls.gov/pub/time.series/su/su.data.1.AllItems',
})

REQUEST_HEADERS = frozendict.frozendict({
    'User-Agent': 'Individual/1.0',
    'Accept': '*/*',
})

_EXPECTED_HEADER_COLUMNS = frozenset({'series_id', 'year', 'period', 'value'})


class DownloadError(RuntimeError):
    """Raised when downloading or validating a BLS CPI source file fails."""


class _TransientDownloadError(DownloadError):
    """Raised for transient HTTP statuses (429, 5xx) that should be retried."""


def _define_flags() -> None:
    """Defines command-line flags for this script."""
    flags.DEFINE_string(
        'output_dir',
        DEFAULT_OUTPUT_DIR,
        'Directory where raw BLS CPI source files will be saved.',
    )
    flags.DEFINE_integer(
        'timeout_seconds',
        DEFAULT_TIMEOUT_SECONDS,
        'HTTP request timeout in seconds.',
    )
    flags.register_validator(
        'timeout_seconds',
        lambda value: value > 0,
        message='--timeout_seconds must be positive.',
    )


def _is_transient_status(status_code: int) -> bool:
    """Returns True for HTTP status codes eligible for retry."""
    return status_code == 429 or status_code >= 500


def _validate_response_content(url: str, content: bytes) -> None:
    """Validates that downloaded bytes are non-empty BLS tab-delimited text.

    Guards against empty payloads, HTML soft-404 error pages, header-only
    truncated files, and non-data text responses served with HTTP 200.

    Args:
        url: Source URL for diagnostic error messages.
        content: Raw HTTP response body bytes.

    Raises:
        DownloadError: If the payload is empty, HTML, missing the expected BLS
            tab-delimited header columns, or contains no valid data rows.
    """
    if not content or not content.strip():
        raise DownloadError(f'Empty response body for GET {url}.')

    head = content.lstrip()[:512].lower()
    if (head.startswith((b'<!doctype', b'<html')) or b'<html' in head or
            b'<title>' in head):
        raise DownloadError(
            f'Received HTML/soft-404 page instead of BLS text data for '
            f'GET {url}.')

    lines = content.splitlines()
    first_line = lines[0].decode('utf-8-sig', errors='replace')
    header_fields = [col.strip().lower() for col in first_line.split('\t')]
    header_indices = {name: idx for idx, name in enumerate(header_fields)}
    if not _EXPECTED_HEADER_COLUMNS.issubset(header_indices):
        raise DownloadError(
            f'Unexpected response header for GET {url}: {first_line[:120]!r}.')

    required_indices = [
        header_indices[col] for col in sorted(_EXPECTED_HEADER_COLUMNS)
    ]
    min_columns = max(required_indices) + 1
    has_data_row = any(
        len(fields := line.split(b'\t')) >= min_columns and all(
            fields[idx].strip()
            for idx in required_indices)
        for line in lines[1:]
        if line.strip())
    if not has_data_row:
        raise DownloadError(
            f'Response for GET {url} contains header only and no valid data '
            f'rows.')


def fetch_url(
    url: str,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
    tries: int = DEFAULT_RETRY_TRIES,
    delay: float = DEFAULT_RETRY_DELAY_SECONDS,
    backoff: float = DEFAULT_RETRY_BACKOFF,
) -> bytes:
    """Fetches a single BLS URL with retries for transient failures only.

    Retries transient HTTP statuses (429, 5xx) and network/timeout errors from
    `curl_cffi.requests.RequestsError`. Permanent HTTP errors (such as 4xx) and
    invalid payloads fail fast without retry.

    Args:
        url: Source URL to fetch.
        timeout: Per-request timeout in seconds.
        tries: Maximum number of attempts for transient failures.
        delay: Initial retry backoff delay in seconds.
        backoff: Exponential backoff multiplier between retries.

    Returns:
        Raw response body bytes.

    Raises:
        ValueError: If timeout, tries, delay, or backoff bounds are invalid.
        DownloadError: On permanent HTTP failure, exhausted retries, or invalid
            response content.
        requests.RequestsError: If a network or timeout error persists after
            all retries.
    """
    if timeout <= 0:
        raise ValueError(f'timeout must be positive, got {timeout}.')
    if tries < 1:
        raise ValueError(f'tries must be >= 1, got {tries}.')
    if delay < 0:
        raise ValueError(f'delay must be non-negative, got {delay}.')
    if backoff < 1:
        raise ValueError(f'backoff must be >= 1, got {backoff}.')

    @retry(
        exceptions=(_TransientDownloadError, requests.RequestsError),
        tries=tries,
        delay=delay,
        backoff=backoff,
    )
    def _request_once() -> bytes:
        try:
            response = requests.get(
                url,
                headers=dict(REQUEST_HEADERS),
                impersonate=_IMPERSONATE_BROWSER,
                timeout=timeout,
            )
        except requests.RequestsError as err:
            logging.warning(
                'HTTP GET %s failed with request error: %s',
                url,
                err,
            )
            raise

        status_code = response.status_code
        if _is_transient_status(status_code):
            logging.warning(
                'HTTP GET %s returned transient status %d; retrying if '
                'attempts remain.',
                url,
                status_code,
            )
            raise _TransientDownloadError(
                f'Transient HTTP status {status_code} for GET {url}.')

        if status_code != 200:
            logging.error(
                'HTTP GET %s failed permanently with status %d.',
                url,
                status_code,
            )
            raise DownloadError(
                f'Permanent HTTP status {status_code} for GET {url}.')

        content = response.content or b''
        try:
            _validate_response_content(url, content)
        except DownloadError as err:
            logging.error(
                'HTTP GET %s returned status %d (%d bytes) but failed '
                'content validation: %s',
                url,
                status_code,
                len(content),
                err,
            )
            raise DownloadError(
                f'HTTP GET {url} returned status {status_code} '
                f'({len(content)} bytes) with invalid content: {err}') from err

        logging.info(
            'HTTP GET %s succeeded with status %d (%d bytes).',
            url,
            status_code,
            len(content),
        )
        return content

    try:
        return _request_once()
    except (_TransientDownloadError, requests.RequestsError) as err:
        logging.error(
            'HTTP GET %s failed after %d attempt(s): %s',
            url,
            tries,
            err,
        )
        raise


def _write_file_atomically(target_path: str, content: bytes) -> None:
    """Writes bytes to a temporary file in the target directory and renames it.

    Args:
        target_path: Final destination path for the downloaded file.
        content: Raw bytes to persist.
    """
    target_dir = os.path.dirname(os.path.abspath(target_path))
    os.makedirs(target_dir, exist_ok=True)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
                dir=target_dir,
                prefix=f'.{os.path.basename(target_path)}.',
                suffix='.tmp',
                delete=False,
        ) as tmp_file:
            tmp_path = tmp_file.name
            tmp_file.write(content)
            tmp_file.flush()
            os.fsync(tmp_file.fileno())
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, target_path)
        tmp_path = None
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.remove(tmp_path)


def download_all(
    output_dir: str,
    urls: Mapping[str, str] = CSV_URLS,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
    tries: int = DEFAULT_RETRY_TRIES,
    delay: float = DEFAULT_RETRY_DELAY_SECONDS,
    backoff: float = DEFAULT_RETRY_BACKOFF,
) -> list[str]:
    """Downloads all configured BLS CPI files into `output_dir`.

    Relative `output_dir` values are resolved against this script's directory.

    Args:
        output_dir: Destination directory path (relative to script dir or
            absolute).
        urls: Mapping from series output stem (e.g., `cpi_u`) to source URL.
        timeout: Per-request HTTP timeout in seconds.
        tries: Maximum attempts for transient failures.
        delay: Initial retry delay in seconds.
        backoff: Exponential retry backoff multiplier.

    Returns:
        List of written destination file paths.
    """
    resolved_dir = os.path.join(_MODULE_DIR, output_dir)

    # Fetch and validate all series before writing any files so a partial
    # download failure cannot leave a mixed set of outputs in `output_dir`.
    fetched: list[tuple[str, str, bytes]] = []
    for series_name, url in urls.items():
        content = fetch_url(
            url,
            timeout=timeout,
            tries=tries,
            delay=delay,
            backoff=backoff,
        )
        fetched.append((series_name, url, content))

    os.makedirs(resolved_dir, exist_ok=True)
    written_paths: list[str] = []
    for series_name, url, content in fetched:
        target_path = os.path.join(resolved_dir, f'{series_name}.csv')
        _write_file_atomically(target_path, content)
        logging.info(
            'Saved %s from GET %s (%d bytes).',
            target_path,
            url,
            len(content),
        )
        written_paths.append(target_path)
    return written_paths


def main(_) -> None:
    """CLI entry point for downloading BLS CPI source files."""
    download_all(
        output_dir=_FLAGS.output_dir,
        timeout=_FLAGS.timeout_seconds,
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
