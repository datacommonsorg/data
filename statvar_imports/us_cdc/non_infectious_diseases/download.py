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
"""Downloads the raw CDC NORS Non-Infectious Diseases CSV export."""

import csv
import os
import sys
import time
from typing import Sequence

from absl import app
from absl import flags
from absl import logging
import requests

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, '..', '..', '..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from util import log_util
from util import redaction

_FLAGS = flags.FLAGS

DEFAULT_OUTPUT_DIR = os.path.join(_SCRIPT_DIR, 'artifacts',
                                  'CDC_NORS_NonInfectious', 'input_files')
DEFAULT_FILENAME = 'export.csv'

# Official CDC Socrata SODA3 CSV export endpoint for dataset 5xkq-dg7x (NORS).
# Replaces the legacy unsorted SODA2 pagination (which caused page-boundary
# duplication/drops at offsets 40k and 60k) and the sunset SODA1 rows.csv URL.
SOURCE_URL = 'https://data.cdc.gov/api/v3/views/5xkq-dg7x/export.csv'

REQUIRED_COLUMNS: tuple[str, ...] = (
    'Year',
    'Month',
    'State',
    'Primary Mode',
    'Etiology',
    'Etiology Status',
    'Illnesses',
    'Hospitalizations',
    'Deaths',
)

DOWNLOAD_TIMEOUT_SECS = 60
DOWNLOAD_TIMEOUT_MULTIPLIER = 2
DOWNLOAD_MAX_TIMEOUT_SECS = 240
DOWNLOAD_MAX_ATTEMPTS = 3
DOWNLOAD_RETRY_DELAY_SECS = 5
RETRYABLE_STATUS_CODES = frozenset({408, 429, 500, 502, 503, 504})
_NON_CSV_PREFIXES = ('<!doctype', '<html', '<?xml', '{')
_SOFT_ERROR_MARKERS = ('404 not found', 'page not found', 'access denied')


def _define_flags() -> None:
    """Defines command-line flags for this script."""
    flags.DEFINE_string(
        'output_dir',
        DEFAULT_OUTPUT_DIR,
        'Directory where the unmodified raw CDC NORS CSV export is saved.',
    )
    flags.DEFINE_string(
        'source_url',
        SOURCE_URL,
        'CDC SODA3 CSV export URL to download.',
    )
    flags.DEFINE_string(
        'output_filename',
        DEFAULT_FILENAME,
        'Filename for the downloaded raw CSV inside output_dir.',
    )


class _PermanentDownloadError(IOError):
    """Non-retryable HTTP download error (for example 404 or 410)."""


def validate_raw_csv(filepath: str, url: str) -> int:
    """Validates a downloaded CSV is non-empty, not HTML/soft-404, and has expected columns.

    Args:
        filepath: Path to the downloaded CSV file.
        url: Source URL used in error messages.

    Returns:
        Count of non-empty data rows in the validated CSV.
    """
    if not os.path.exists(filepath) or os.path.getsize(filepath) == 0:
        raise ValueError(f'Downloaded file {filepath} from {url} is empty.')

    with open(filepath, 'r', encoding='utf-8-sig', newline='') as fh:
        preview = fh.read(512).lstrip()
        preview_lower = preview.lower()
        if any(preview_lower.startswith(p) for p in _NON_CSV_PREFIXES) or any(
                marker in preview_lower for marker in _SOFT_ERROR_MARKERS):
            raise ValueError(
                f'Received HTML/JSON or soft-404 content instead of CSV from '
                f'{url}: {preview[:120]!r}')

        fh.seek(0)
        reader = csv.reader(fh)
        header = next(reader, None)
        if not header:
            raise ValueError(
                f'Downloaded CSV {filepath} from {url} has no header row.')
        missing = [col for col in REQUIRED_COLUMNS if col not in header]
        if missing:
            raise ValueError(
                f'Downloaded CSV {filepath} from {url} is missing required '
                f'columns {missing}; got header {header!r}.')

        row_count = sum(
            1 for row in reader
            if not all(cell is None or cell.strip() == '' for cell in row))
        if row_count == 0:
            raise ValueError(
                f'Downloaded CSV {filepath} from {url} contains header only '
                f'with 0 data rows.')
        return row_count


def download_nors_csv(
    url: str = SOURCE_URL,
    output_dir: str = DEFAULT_OUTPUT_DIR,
    output_filename: str = DEFAULT_FILENAME,
    max_attempts: int = DOWNLOAD_MAX_ATTEMPTS,
    base_timeout: int = DOWNLOAD_TIMEOUT_SECS,
    retry_delay: int = DOWNLOAD_RETRY_DELAY_SECS,
) -> str:
    """Downloads the raw CDC NORS CSV export atomically with retries and validation.

    Uses requests.Session directly rather than util/download_util.py so that
    large CSV responses stream to a temporary file, publish atomically via
    os.replace, use exponential timeouts/backoff, and log HTTP status codes for
    every request.
    """
    os.makedirs(output_dir, exist_ok=True)
    target_path = os.path.join(output_dir, output_filename)
    tmp_path = f'{target_path}.tmp.{os.getpid()}'

    session = requests.Session()
    session.headers.update({
        'User-Agent': 'DataCommons-Import/1.0 (+https://datacommons.org)',
        'Accept': 'text/csv, */*',
    })

    safe_url = redaction.redact_url(url)
    last_exc: Exception | None = None
    try:
        for attempt in range(1, max_attempts + 1):
            timeout = min(
                base_timeout * (DOWNLOAD_TIMEOUT_MULTIPLIER**(attempt - 1)),
                DOWNLOAD_MAX_TIMEOUT_SECS,
            )
            log_util.log_struct(
                'INFO',
                f'HTTP GET {safe_url}',
                {
                    'http_method': 'GET',
                    'url': safe_url,
                    'params': {},
                    'request_body': None,
                    'attempt': attempt,
                    'max_attempts': max_attempts,
                    'timeout_secs': timeout,
                },
            )
            try:
                with session.get(url, stream=True, timeout=timeout) as resp:
                    status_code = resp.status_code
                    if status_code != 200:
                        log_util.log_struct(
                            'WARNING',
                            f'HTTP GET {safe_url} returned non-200 status',
                            {
                                'http_method': 'GET',
                                'url': safe_url,
                                'params': {},
                                'request_body': None,
                                'http_status': status_code,
                                'status': 'failure',
                                'attempt': attempt,
                                'max_attempts': max_attempts,
                            },
                        )
                        logging.warning(
                            'HTTP GET %s returned status=%d (attempt=%d/%d)',
                            safe_url,
                            status_code,
                            attempt,
                            max_attempts,
                        )
                        if status_code in RETRYABLE_STATUS_CODES:
                            raise IOError(
                                f'Retryable HTTP {status_code} downloading '
                                f'{safe_url}')
                        raise _PermanentDownloadError(
                            f'Non-retryable HTTP {status_code} downloading '
                            f'{safe_url}')

                    bytes_written = 0
                    with open(tmp_path, 'wb') as out_fh:
                        for chunk in resp.iter_content(chunk_size=1024 * 1024):
                            if chunk:
                                out_fh.write(chunk)
                                bytes_written += len(chunk)

                row_count = validate_raw_csv(tmp_path, safe_url)
                os.replace(tmp_path, target_path)
                log_util.log_struct(
                    'INFO',
                    f'HTTP GET {safe_url} succeeded',
                    {
                        'http_method': 'GET',
                        'url': safe_url,
                        'params': {},
                        'request_body': None,
                        'http_status': 200,
                        'status': 'success',
                        'bytes': bytes_written,
                        'rows': row_count,
                        'saved_path': target_path,
                    },
                )
                return target_path

            except _PermanentDownloadError:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
                raise
            except (requests.RequestException, IOError, ValueError) as exc:
                last_exc = exc
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
                log_util.log_struct(
                    'WARNING',
                    f'Download attempt {attempt}/{max_attempts} failed',
                    {
                        'http_method': 'GET',
                        'url': safe_url,
                        'params': {},
                        'request_body': None,
                        'status': 'failure',
                        'attempt': attempt,
                        'max_attempts': max_attempts,
                        'error': str(exc),
                    },
                )
                logging.warning(
                    'Download attempt %d/%d failed for %s: %s',
                    attempt,
                    max_attempts,
                    safe_url,
                    exc,
                )
                if attempt < max_attempts:
                    sleep_secs = retry_delay * (2**(attempt - 1))
                    logging.info('Retrying %s in %ds...', safe_url, sleep_secs)
                    time.sleep(sleep_secs)
    finally:
        session.close()

    raise RuntimeError(
        f'Failed to download CDC NORS CSV from {safe_url} after {max_attempts} '
        f'attempts: {last_exc}') from last_exc


def main(argv: Sequence[str]) -> None:
    del argv
    log_util.configure_logging(enable_cloud_logging=True)
    download_nors_csv(
        url=_FLAGS.source_url,
        output_dir=_FLAGS.output_dir,
        output_filename=_FLAGS.output_filename,
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
