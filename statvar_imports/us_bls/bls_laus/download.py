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
"""Download raw BLS Local Area Unemployment Statistics (LAUS) TSV files."""

import logging
import os
from pathlib import Path
import sys
import time
from typing import List, Optional, Sequence, Tuple

from absl import app
from absl import flags
from curl_cffi import requests as curl_requests

_FLAGS = flags.FLAGS

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(SCRIPT_DIR, '..', '..', '..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from util import log_util

DEFAULT_RAW_DIR = os.path.join(SCRIPT_DIR, 'input_files', 'raw')

BLS_BASE_URL = 'https://download.bls.gov/pub/time.series/la'
AREA_FILE = 'la.area'
OBS_FILES: Tuple[str, ...] = (
    'la.data.2.AllStatesU',
    'la.data.3.AllStatesS',
    'la.data.60.Metro',
    'la.data.64.County',
    'la.data.65.City',
)

DOWNLOAD_TIMEOUT_SECS = 60
DOWNLOAD_TIMEOUT_MULTIPLIER = 2
DOWNLOAD_MAX_TIMEOUT_SECS = 480
DOWNLOAD_MAX_ATTEMPTS = 3
DOWNLOAD_RETRY_DELAY_SECS = 5
DOWNLOAD_IMPERSONATE = 'chrome124'
RETRYABLE_STATUS_CODES = frozenset({403, 408, 429, 500, 502, 503, 504})


def _define_flags() -> None:
    """Define CLI flags when executed as a script."""
    flags.DEFINE_string(
        'raw_dir',
        DEFAULT_RAW_DIR,
        'Directory where unmodified raw BLS LAUS files are stored.',
    )


class _PermanentDownloadError(IOError):
    """Non-retryable HTTP download error (e.g., 404 Not Found)."""


def _validate_raw_header(filepath: str, expected_first_col: str,
                         url: str) -> None:
    """Verify a downloaded BLS TSV is non-empty, non-HTML/soft-404, has expected header and data."""
    if not os.path.exists(filepath) or os.path.getsize(filepath) == 0:
        raise ValueError(f'Downloaded file {filepath} from {url} is empty.')
    with open(filepath, 'r', encoding='utf-8', errors='replace') as fh:
        first_line = fh.readline().strip()
        second_line = ''
        for line in fh:
            if line.strip():
                second_line = line.strip()
                break
    lower_line = first_line.lower()
    if (lower_line.startswith('<!doctype') or lower_line.startswith('<html') or
            lower_line.startswith('<?xml') or 'access denied' in lower_line or
            'not found' in lower_line or '404' in lower_line):
        raise ValueError(
            f'Received HTML or soft-404 error page instead of TSV from {url}: '
            f'{first_line[:120]!r}')
    first_cols = [c.strip().lower() for c in first_line.split('\t')]
    if not first_cols or first_cols[0] != expected_first_col.lower():
        raise ValueError(
            f'Unexpected header in {filepath} from {url}: expected first '
            f'column {expected_first_col!r}, got {first_cols[:4]!r}')
    if not second_line:
        raise ValueError(
            f'Downloaded file {filepath} from {url} contains header only with '
            f'no data rows.')


def download_bls_file(
    filename: str,
    raw_dir: str,
    base_url: str = BLS_BASE_URL,
    max_attempts: int = DOWNLOAD_MAX_ATTEMPTS,
    retry_delay_secs: float = DOWNLOAD_RETRY_DELAY_SECS,
    timeout_secs: int = DOWNLOAD_TIMEOUT_SECS,
    timeout_multiplier: int = DOWNLOAD_TIMEOUT_MULTIPLIER,
    max_timeout_secs: int = DOWNLOAD_MAX_TIMEOUT_SECS,
    session: Optional[curl_requests.Session] = None,
) -> str:
    """Download one BLS LAUS file atomically with bounded retries.

    Uses exponential per-attempt request timeouts (e.g., 60s -> 120s -> 240s,
    capped at max_timeout_secs) and exponential retry backoff.

    Uses curl_cffi with browser TLS impersonation rather than
    util/download_util_script.py because download.bls.gov Akamai WAF blocks
    standard Python requests TLS fingerprints with HTTP 403 on GCP VMs.
    """
    Path(raw_dir).mkdir(parents=True, exist_ok=True)
    url = f'{base_url.rstrip("/")}/{filename}'
    dest_path = os.path.join(raw_dir, filename)
    tmp_path = f'{dest_path}.tmp'
    expected_first_col = 'area_type_code' if filename == AREA_FILE else 'series_id'

    delay = retry_delay_secs
    last_error: Optional[Exception] = None
    last_status: Optional[int] = None
    for attempt in range(1, max_attempts + 1):
        last_status = None
        attempt_timeout = min(
            timeout_secs * (timeout_multiplier**(attempt - 1)),
            max_timeout_secs,
        )
        try:
            logging.info(
                'Download attempt %d/%d: GET %s (params=None, body=None, '
                'impersonate=%s, timeout=%ds)', attempt, max_attempts, url,
                DOWNLOAD_IMPERSONATE, attempt_timeout)
            if session is not None:
                response = session.get(
                    url,
                    timeout=attempt_timeout,
                    stream=True,
                )
            else:
                response = curl_requests.get(
                    url,
                    impersonate=DOWNLOAD_IMPERSONATE,
                    timeout=attempt_timeout,
                    stream=True,
                )
            status_code = response.status_code
            last_status = status_code
            if status_code != 200:
                response.close()
                msg = (f'HTTP {status_code} downloading GET {url} '
                       f'(attempt {attempt}/{max_attempts})')
                if status_code not in RETRYABLE_STATUS_CODES:
                    log_util.log_struct(
                        'ERROR',
                        f'Download failed for {url} with status {status_code}.',
                        {
                            'event': 'download_failed',
                            'method': 'GET',
                            'url': url,
                            'filename': filename,
                            'params': None,
                            'body': None,
                            'status_code': status_code,
                            'attempt': attempt,
                            'max_attempts': max_attempts,
                            'retryable': False,
                        },
                    )
                    raise _PermanentDownloadError(msg)
                log_util.log_struct(
                    'WARNING',
                    f'Retrying download for {url} after HTTP {status_code}.',
                    {
                        'event': 'download_retry',
                        'method': 'GET',
                        'url': url,
                        'filename': filename,
                        'params': None,
                        'body': None,
                        'status_code': status_code,
                        'attempt': attempt,
                        'max_attempts': max_attempts,
                        'retryable': True,
                    },
                )
                last_error = IOError(msg)
            else:
                bytes_written = 0
                try:
                    with open(tmp_path, 'wb') as out_fh:
                        for chunk in response.iter_content():
                            if chunk:
                                out_fh.write(chunk)
                                bytes_written += len(chunk)
                finally:
                    response.close()
                _validate_raw_header(tmp_path, expected_first_col, url)
                os.replace(tmp_path, dest_path)
                log_util.log_struct(
                    'INFO',
                    f'Downloaded {url} to {dest_path} ({bytes_written} bytes).',
                    {
                        'event': 'download_success',
                        'method': 'GET',
                        'url': url,
                        'filename': filename,
                        'params': None,
                        'body': None,
                        'status_code': status_code,
                        'dest_path': dest_path,
                        'bytes': bytes_written,
                        'attempt': attempt,
                    },
                )
                return dest_path
        except _PermanentDownloadError:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            raise
        except (OSError, ValueError) as exc:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            last_error = exc
            log_util.log_struct(
                'WARNING',
                f'Retrying download for {url} after error: {exc}',
                {
                    'event': 'download_retry',
                    'method': 'GET',
                    'url': url,
                    'filename': filename,
                    'params': None,
                    'body': None,
                    'status_code': last_status,
                    'attempt': attempt,
                    'max_attempts': max_attempts,
                    'retryable': True,
                    'error': str(exc),
                },
            )
        except BaseException:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            raise
        if attempt < max_attempts:
            time.sleep(delay)
            delay *= 2

    log_util.log_struct(
        'ERROR',
        f'Download failed for {url} after {max_attempts} attempts: {last_error}',
        {
            'event': 'download_failed',
            'method': 'GET',
            'url': url,
            'filename': filename,
            'params': None,
            'body': None,
            'status_code': last_status,
            'attempts': max_attempts,
            'error': str(last_error),
        },
    )
    raise IOError(
        f'Failed to download {url} to {dest_path} after {max_attempts} '
        f'attempts: {last_error}') from last_error


def download_all_files(raw_dir: str, base_url: str = BLS_BASE_URL) -> List[str]:
    """Download la.area and all configured BLS LAUS observation files."""
    files = [AREA_FILE, *OBS_FILES]
    downloaded = []
    with curl_requests.Session(impersonate=DOWNLOAD_IMPERSONATE) as session:
        for filename in files:
            downloaded.append(
                download_bls_file(filename, raw_dir, base_url, session=session))
    log_util.log_struct(
        'INFO',
        f'Downloaded {len(downloaded)} BLS LAUS files to {raw_dir}.',
        {
            'event': 'download_complete',
            'raw_dir': raw_dir,
            'file_count': len(downloaded),
            'files': files,
        },
    )
    return downloaded


def main(argv: Sequence[str]) -> None:
    del argv
    log_util.configure_logging(enable_cloud_logging=True)
    download_all_files(_FLAGS.raw_dir)


if __name__ == '__main__':
    _define_flags()
    app.run(main)
