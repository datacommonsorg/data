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
"""Download and filter the BLS Current Population Survey (CPS) TSV file.

Uses curl_cffi with browser TLS impersonation rather than
util/download_util.py or util/download_util_script.py because
download.bls.gov Akamai WAF blocks standard Python requests TLS fingerprints
with HTTP 403 on GCP virtual machines.

Saves the unmodified raw TSV to input_files/raw/ln.data.1.AllData and writes a
filtered CSV to input_files/staged/bls_cps_input.csv containing only the 8
seasonally adjusted national LNS* series (~5,048 of ~9.37M rows). Filtering is
done here with chunked pandas reads because stat_var_processor.py does not
support an allowlist pre-filter across ~200,000+ arbitrary unmapped series IDs,
while keeping all schema mapping, date assembly, 1000x count scaling, and '-'
placeholder dropping in stat_var_processor.py (kept in download.py per review
feedback because the pandas filter is minimal).
"""

import csv
import os
from pathlib import Path
import sys
from typing import Dict, Mapping, Optional, Sequence, Tuple

from absl import app
from absl import flags
from curl_cffi import requests as curl_requests
import pandas as pd
from retry import retry

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(SCRIPT_DIR, '..', '..', '..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(1, _REPO_ROOT)

from util import log_util
from util import redaction

_FLAGS = flags.FLAGS

DEFAULT_RAW_DIR = os.path.join(SCRIPT_DIR, 'input_files', 'raw')
DEFAULT_STAGED_FILE = os.path.join(SCRIPT_DIR, 'input_files', 'staged',
                                   'bls_cps_input.csv')

BLS_CPS_URL = 'https://download.bls.gov/pub/time.series/ln/ln.data.1.AllData'
RAW_FILENAME = 'ln.data.1.AllData'

DOWNLOAD_TIMEOUT_SECS = 600
DOWNLOAD_MAX_ATTEMPTS = 3
DOWNLOAD_RETRY_DELAY_SECS = 5.0
DOWNLOAD_RETRY_BACKOFF = 2.0
DOWNLOAD_RETRY_MAX_DELAY_SECS = 60.0
DOWNLOAD_CHUNK_BYTES = 1024 * 1024
DOWNLOAD_IMPERSONATE = 'chrome124'
SOFT_404_PREFIX_BYTES = 2048
RETRYABLE_STATUS_CODES = frozenset({403, 408, 429, 500, 502, 503, 504})

REQUIRED_COLUMNS: Tuple[str, ...] = ('series_id', 'year', 'period', 'value')
TARGET_SERIES_IDS = frozenset({
    'LNS11000000',
    'LNS11000000Q',
    'LNS12000000',
    'LNS12000000Q',
    'LNS13000000',
    'LNS13000000Q',
    'LNS14000000',
    'LNS14000000Q',
})
FILTER_CHUNK_SIZE = 500_000


class PermanentDownloadError(IOError):
    """Non-retryable HTTP download error (e.g., 404 Not Found)."""


class _RetryableDownloadError(IOError):
    """Transient download error retried with exponential backoff."""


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
    flags.DEFINE_string(
        'staged_file',
        DEFAULT_STAGED_FILE,
        'Path to the filtered staged CSV file for stat_var_processor.py.',
    )
    flags.DEFINE_boolean(
        'skip_download',
        False,
        'If true, skip downloading and filter the existing raw file in '
        '--raw_dir.',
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
            log_util.log_struct(
                'WARNING',
                f'Ignoring non-numeric Content-Length header {raw_length!r} '
                f'from {log_url}',
                {
                    'event': 'invalid_content_length',
                    'url': log_url,
                    'raw_content_length': raw_length,
                },
            )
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
    missing_cols = set(REQUIRED_COLUMNS) - header_cols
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
    retry_backoff: float = DOWNLOAD_RETRY_BACKOFF,
    retry_max_delay_secs: Optional[float] = DOWNLOAD_RETRY_MAX_DELAY_SECS,
    timeout_secs: int = DOWNLOAD_TIMEOUT_SECS,
    session: Optional[curl_requests.Session] = None,
) -> str:
    """Download the raw BLS CPS TSV atomically with exponential backoff retries.

    Args:
      raw_dir: Destination directory for the unmodified raw TSV file.
      source_url: Source URL to fetch via HTTP GET.
      filename: Output filename inside raw_dir.
      max_attempts: Maximum number of download attempts (must be >= 1).
      retry_delay_secs: Initial backoff delay in seconds between retries (>= 0).
      retry_backoff: Exponential backoff multiplier applied per retry (>= 1).
      retry_max_delay_secs: Optional upper cap in seconds on backoff delay.
      timeout_secs: Request timeout in seconds.
      session: Optional curl_cffi Session for connection reuse or testing.

    Returns:
      Absolute or normalized path to the atomically saved raw file.

    Raises:
      ValueError: If retry parameters are out of range.
      PermanentDownloadError: On non-retryable HTTP errors (e.g., 404).
      RuntimeError: If all retry attempts fail.
    """
    if max_attempts < 1:
        raise ValueError(f'max_attempts must be >= 1, got {max_attempts}')
    if retry_delay_secs < 0:
        raise ValueError(
            f'retry_delay_secs must be >= 0, got {retry_delay_secs}')
    if retry_backoff < 1:
        raise ValueError(f'retry_backoff must be >= 1, got {retry_backoff}')
    if retry_max_delay_secs is not None and retry_max_delay_secs < 0:
        raise ValueError(
            f'retry_max_delay_secs must be >= 0, got {retry_max_delay_secs}')

    Path(raw_dir).mkdir(parents=True, exist_ok=True)
    dest_path = os.path.join(raw_dir, filename)
    tmp_path = f'{dest_path}.tmp'
    log_url = redaction.redact_url(source_url)

    attempt = 0
    last_status: Optional[int] = None

    owned_session = None
    active_session = session
    if active_session is None:
        owned_session = curl_requests.Session(impersonate=DOWNLOAD_IMPERSONATE)
        active_session = owned_session

    @retry(
        exceptions=(_RetryableDownloadError,),
        tries=max_attempts,
        delay=retry_delay_secs,
        backoff=retry_backoff,
        max_delay=retry_max_delay_secs,
        logger=None,
    )
    def _attempt_download() -> str:
        nonlocal attempt, last_status
        attempt += 1
        last_status = None
        _cleanup_file(tmp_path)
        response = None
        committed = False
        try:
            log_util.log_struct(
                'INFO',
                f'Download attempt {attempt}/{max_attempts}: GET {log_url} '
                f'(impersonate={DOWNLOAD_IMPERSONATE}, '
                f'timeout={timeout_secs}s)',
                {
                    'event': 'download_attempt',
                    'method': 'GET',
                    'url': log_url,
                    'attempt': attempt,
                    'max_attempts': max_attempts,
                    'impersonate': DOWNLOAD_IMPERSONATE,
                    'timeout_secs': timeout_secs,
                },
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
                    log_util.log_struct(
                        'ERROR',
                        f'Download status=FAILED: GET {log_url} '
                        f'(status={status_code}, '
                        f'attempt={attempt}/{max_attempts}, retryable=False)',
                        {
                            'event': 'download_failed',
                            'status': 'FAILED',
                            'method': 'GET',
                            'url': log_url,
                            'status_code': status_code,
                            'attempt': attempt,
                            'max_attempts': max_attempts,
                            'retryable': False,
                        },
                    )
                    raise PermanentDownloadError(msg)
                raise _RetryableDownloadError(msg)

            expected_length = _validate_response_headers(response, log_url)
            bytes_written = 0
            with open(tmp_path, 'wb') as out_fh:
                for chunk in response.iter_content(
                        chunk_size=DOWNLOAD_CHUNK_BYTES):
                    if chunk:
                        out_fh.write(chunk)
                        bytes_written += len(chunk)

            if (expected_length is not None and
                    bytes_written != expected_length):
                raise IOError(f'Truncated download from {log_url}: wrote '
                              f'{bytes_written} bytes, expected Content-Length '
                              f'{expected_length} bytes')

            _validate_raw_tsv(tmp_path, log_url)
            os.replace(tmp_path, dest_path)
            committed = True
            log_util.log_struct(
                'INFO',
                f'Download status=SUCCESS: GET {log_url} -> {dest_path} '
                f'(status={status_code}, bytes={bytes_written})',
                {
                    'event': 'download_complete',
                    'status': 'SUCCESS',
                    'method': 'GET',
                    'url': log_url,
                    'dest_path': dest_path,
                    'status_code': status_code,
                    'bytes': bytes_written,
                },
            )
            return dest_path

        except PermanentDownloadError:
            raise
        except (OSError, ValueError, curl_requests.RequestsError) as exc:
            if attempt < max_attempts:
                log_util.log_struct(
                    'WARNING',
                    f'Download status=RETRY: GET {log_url} '
                    f'(status={last_status}, '
                    f'attempt={attempt}/{max_attempts}) failed with {exc}',
                    {
                        'event': 'download_retry',
                        'status': 'RETRY',
                        'method': 'GET',
                        'url': log_url,
                        'status_code': last_status,
                        'attempt': attempt,
                        'max_attempts': max_attempts,
                        'error': str(exc),
                    },
                )
            if isinstance(exc, _RetryableDownloadError):
                raise
            raise _RetryableDownloadError(str(exc)) from exc
        finally:
            if response is not None:
                _close_response(response)
            if not committed:
                _cleanup_file(tmp_path)

    try:
        return _attempt_download()
    except _RetryableDownloadError as exc:
        log_util.log_struct(
            'ERROR',
            f'Download status=FAILED: GET {log_url} (status={last_status}) '
            f'exhausted {max_attempts} attempts: {exc}',
            {
                'event': 'download_failed',
                'status': 'FAILED',
                'method': 'GET',
                'url': log_url,
                'status_code': last_status,
                'max_attempts': max_attempts,
                'error': str(exc),
            },
        )
        raise RuntimeError(
            f'Failed to download GET {log_url} after {max_attempts} '
            f'attempts (last_status={last_status}): {exc}') from exc
    finally:
        if owned_session is not None:
            owned_session.close()


def filter_bls_cps_file(
    raw_file: str,
    output_file: str = DEFAULT_STAGED_FILE,
    chunk_size: int = FILTER_CHUNK_SIZE,
) -> Dict[str, int]:
    """Filter the raw BLS CPS TSV to the 8 target series using pandas.

    Reads the ~376 MB TSV in bounded chunks so memory stays low while applying
    vectorized pandas filtering. Preserves raw value tokens (including '-') so
    stat_var_processor.py drops non-numeric placeholders without converting
    them to 0.

    Args:
      raw_file: Path to the unmodified raw ln.data.1.AllData TSV file.
      output_file: Path to the staged CSV written atomically.
      chunk_size: Number of rows per pandas chunk (must be >= 1).

    Returns:
      Dictionary of counters: total_rows, matched_rows, placeholder_rows.

    Raises:
      FileNotFoundError: If raw_file does not exist.
      ValueError: If chunk_size < 1, raw_file is empty, required columns are
        missing, a target row is malformed, or any target series is absent.
    """
    if chunk_size < 1:
        raise ValueError(f'chunk_size must be >= 1, got {chunk_size}')
    if not os.path.exists(raw_file):
        raise FileNotFoundError(f'Raw BLS CPS input file not found: {raw_file}')

    try:
        header_df = pd.read_csv(
            raw_file,
            sep='\t',
            nrows=0,
            encoding='utf-8-sig',
            encoding_errors='replace',
            quoting=csv.QUOTE_NONE,
        )
    except pd.errors.EmptyDataError as exc:
        raise ValueError(f'Raw BLS CPS file {raw_file} is empty.') from exc

    col_map: Dict[str, str] = {}
    for col in header_df.columns:
        normalized = str(col).strip().lower()
        if normalized and normalized not in col_map:
            col_map[normalized] = col
    if not col_map:
        raise ValueError(f'Raw BLS CPS file {raw_file} is empty.')

    missing_cols = [col for col in REQUIRED_COLUMNS if col not in col_map]
    if missing_cols:
        raise ValueError(
            f'Raw BLS CPS file {raw_file} is missing required TSV columns '
            f'{missing_cols}; found columns {sorted(col_map.keys())}')

    rename_map = {col_map[col]: col for col in REQUIRED_COLUMNS}
    required_list = list(REQUIRED_COLUMNS)
    value_cols = required_list[1:]

    total_rows = 0
    matched_chunks = []
    with pd.read_csv(
            raw_file,
            sep='\t',
            dtype=str,
            keep_default_na=False,
            encoding='utf-8-sig',
            encoding_errors='replace',
            quoting=csv.QUOTE_NONE,
            usecols=list(rename_map.keys()),
            chunksize=chunk_size,
            skip_blank_lines=True,
    ) as reader:
        for chunk in reader:
            total_rows += len(chunk)
            chunk = chunk.rename(columns=rename_map)
            series_ids = chunk['series_id'].str.strip().str.upper()
            filtered = chunk.loc[series_ids.isin(TARGET_SERIES_IDS),
                                 required_list].copy()
            if filtered.empty:
                continue
            filtered['series_id'] = series_ids.loc[filtered.index]
            for col in value_cols:
                filtered[col] = filtered[col].str.strip()
            if (filtered[value_cols] == '').any(axis=None):
                bad_series = sorted(
                    filtered.loc[(filtered[value_cols] == '').any(axis=1),
                                 'series_id'].unique().tolist())
                raise ValueError(
                    f'Malformed TSV row in {raw_file} for series {bad_series}: '
                    f'missing required value in {value_cols}')
            matched_chunks.append(filtered)

    result = (pd.concat(matched_chunks, ignore_index=True)
              if matched_chunks else pd.DataFrame(columns=required_list))
    series_counts = result['series_id'].value_counts().to_dict()
    missing_series = sorted(TARGET_SERIES_IDS - set(series_counts.keys()))
    if missing_series:
        raise ValueError(
            f'Raw BLS CPS file {raw_file} is missing expected target series: '
            f'{missing_series} (scanned {total_rows} rows, '
            f'matched {len(result)} rows)')

    output_dir = os.path.dirname(os.path.abspath(output_file))
    Path(output_dir).mkdir(parents=True, exist_ok=True)
    tmp_output = f'{output_file}.tmp'
    try:
        result.to_csv(tmp_output, index=False, lineterminator='\n')
        os.replace(tmp_output, output_file)
    except Exception:
        _cleanup_file(tmp_output)
        raise

    placeholder_rows = int((result['value'] == '-').sum())
    sorted_series_counts = dict(sorted(series_counts.items()))
    log_util.log_struct(
        'INFO',
        f'Filter complete: scanned={total_rows} raw rows, '
        f'matched={len(result)} staged rows (including {placeholder_rows} '
        f'"-" placeholder rows), series_counts={sorted_series_counts} -> '
        f'{output_file}',
        {
            'event': 'filter_complete',
            'raw_file': raw_file,
            'output_file': output_file,
            'total_rows': total_rows,
            'matched_rows': len(result),
            'placeholder_rows': placeholder_rows,
            'series_counts': sorted_series_counts,
        },
    )
    return {
        'total_rows': total_rows,
        'matched_rows': len(result),
        'placeholder_rows': placeholder_rows,
    }


def main(argv: Sequence[str]) -> None:
    del argv
    log_util.configure_logging(enable_cloud_logging=True)
    log_util.install_redacting_filter()
    if _FLAGS.skip_download:
        raw_path = os.path.join(_FLAGS.raw_dir, RAW_FILENAME)
        log_util.log_struct(
            'INFO',
            f'Skipping download; reusing existing raw file {raw_path}',
            {
                'event': 'download_skipped',
                'raw_file': raw_path,
            },
        )
    else:
        raw_path = download_bls_cps_file(
            raw_dir=_FLAGS.raw_dir,
            source_url=_FLAGS.source_url,
        )
    filter_bls_cps_file(
        raw_file=raw_path,
        output_file=_FLAGS.staged_file,
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
