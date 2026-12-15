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
"""Downloads UK MHCLG English Indices of Deprivation File 7 CSV via GOV.UK API.

Uses requests.Session directly rather than util/download_util.py or
util/download_util_script.py because this import needs:
  1. Dynamic discovery of the current File 7 CSV URL from the GOV.UK Content
     API JSON response (media hashes rotate when MHCLG publishes corrections).
  2. Per-request INFO logging of HTTP status codes, method, and payload sizes.
  3. Explicit separation of transient retries (429/5xx/network) from permanent
     failures (4xx) without creating an http_cache.sqlite file in the import
     directory.
  4. Soft-404/header validation and atomic temp-file writes so partial
     downloads are never exposed as valid outputs.
"""

import csv
import io
import json
import os
import tempfile
import time
from typing import Optional, Tuple

from absl import app
from absl import flags
from absl import logging
import requests

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

GOVUK_CONTENT_API_TEMPLATE = (
    'https://www.gov.uk/api/content/government/statistics/'
    'english-indices-of-deprivation-{year}')

_TRANSIENT_STATUS_CODES = frozenset({429, 500, 502, 503, 504})
_HTML_PREFIXES = (b'<!doctype html', b'<html')
_MIN_EXPECTED_CSV_COLUMNS = 52  # 4 geography columns + 48 deprivation columns

FLAGS = flags.FLAGS


def _define_flags() -> None:
    """Defines CLI flags when running this module as a script."""
    flags.DEFINE_string(
        'release_year',
        '2019',
        'English Indices of Deprivation release year slug (e.g., 2019, 2025).',
    )
    flags.DEFINE_string(
        'output_dir',
        'input_files',
        'Directory (absolute or relative to this script) to store raw source '
        'files.',
    )
    flags.DEFINE_integer(
        'timeout_secs',
        60,
        'HTTP request timeout in seconds.',
    )
    flags.DEFINE_integer(
        'max_retries',
        3,
        'Maximum number of attempts for transient HTTP or network errors.',
    )
    flags.DEFINE_float(
        'retry_backoff_secs',
        2.0,
        'Base exponential backoff delay in seconds between retries.',
    )


def _resolve_output_dir(output_dir: str) -> str:
    """Resolves output_dir relative to this script's directory if relative."""
    if os.path.isabs(output_dir):
        return output_dir
    return os.path.join(_SCRIPT_DIR, output_dir)


def _fetch_with_retries(
    session: requests.Session,
    url: str,
    timeout_secs: int = 60,
    max_retries: int = 3,
    retry_backoff_secs: float = 2.0,
) -> bytes:
    """Fetches a URL with bounded retries on transient errors only."""
    if max_retries < 1:
        raise ValueError(f'max_retries must be >= 1, got {max_retries}')

    last_error: Optional[Exception] = None
    for attempt in range(1, max_retries + 1):
        try:
            response = session.get(url, timeout=timeout_secs)
            status_code = response.status_code
            content = response.content
            logging.info(
                'HTTP GET url=%s params={} body=None attempt=%d/%d '
                'status=%d bytes=%d outcome=%s',
                url,
                attempt,
                max_retries,
                status_code,
                len(content),
                'success' if response.ok else 'error',
            )
            if response.ok:
                return content
            if status_code not in _TRANSIENT_STATUS_CODES:
                raise RuntimeError(
                    f'Permanent HTTP {status_code} error downloading {url}')
            last_error = RuntimeError(
                f'Transient HTTP {status_code} error downloading {url}')
        except (requests.exceptions.Timeout,
                requests.exceptions.ConnectionError) as exc:
            logging.warning(
                'HTTP GET url=%s params={} body=None attempt=%d/%d '
                'status=None outcome=network_error error=%s',
                url,
                attempt,
                max_retries,
                exc,
            )
            last_error = exc

        if attempt < max_retries:
            sleep_secs = retry_backoff_secs * (2**(attempt - 1))
            logging.info('Retrying %s in %.1fs...', url, sleep_secs)
            time.sleep(sleep_secs)

    raise RuntimeError(
        f'Failed to download {url} after {max_retries} attempts: {last_error}'
    ) from last_error


def _reject_if_html(content: bytes, url: str) -> None:
    """Rejects empty payloads or HTML error/landing pages returned as HTTP 200."""
    stripped = content.lstrip()
    if not stripped:
        raise ValueError(f'Downloaded empty response body from {url}')
    lower_prefix = stripped[:64].lower()
    if any(lower_prefix.startswith(prefix) for prefix in _HTML_PREFIXES):
        raise ValueError(
            f'Soft-404 or HTML page returned instead of expected data from {url}'
        )


def find_file7_csv_url(content_api_payload: dict, api_url: str) -> str:
    """Finds the direct File 7 CSV attachment URL from GOV.UK Content API JSON."""
    if not isinstance(content_api_payload, dict):
        raise ValueError(
            f'Expected a dictionary payload from GOV.UK API {api_url}, got '
            f'{type(content_api_payload).__name__}')
    details = content_api_payload.get('details')
    if not isinstance(details, dict):
        details = {}
    attachments = details.get('attachments', [])
    if not isinstance(attachments, list):
        raise ValueError(
            f'Unexpected details.attachments structure in GOV.UK API response '
            f'from {api_url}')

    matches = []
    for attachment in attachments:
        if not isinstance(attachment, dict):
            continue
        title = str(attachment.get('title', ''))
        url = str(attachment.get('url', ''))
        content_type = str(attachment.get('content_type', '')).lower()
        is_csv = ('text/csv' in content_type or
                  url.lower().split('?', 1)[0].endswith('.csv'))
        is_file7 = ('file 7' in title.lower() or 'file_7' in url.lower())
        if is_csv and is_file7 and url:
            matches.append(url)

    if len(matches) != 1:
        raise ValueError(
            f'Expected exactly 1 File 7 CSV attachment in {api_url}, found '
            f'{len(matches)}: {matches}')
    return matches[0]


def validate_csv_payload(content: bytes, url: str) -> int:
    """Validates File 7 CSV structure and returns the number of data rows."""
    _reject_if_html(content, url)
    try:
        text = content.decode('utf-8-sig')
    except UnicodeDecodeError as exc:
        raise ValueError(f'File 7 CSV from {url} is not valid UTF-8') from exc

    reader = csv.reader(io.StringIO(text))
    header = next(reader, None)
    if not header:
        raise ValueError(f'File 7 CSV from {url} has no header row')
    if not header[0].strip().lower().startswith('lsoa code'):
        raise ValueError(
            f'Unexpected first column {header[0]!r} in File 7 CSV from {url}; '
            'expected header starting with "LSOA code"')
    if len(header) < _MIN_EXPECTED_CSV_COLUMNS:
        raise ValueError(
            f'File 7 CSV from {url} has {len(header)} columns; expected at '
            f'least {_MIN_EXPECTED_CSV_COLUMNS}')

    data_rows = sum(
        1 for row in reader if not all(c is None or c == '' for c in row))
    if data_rows == 0:
        raise ValueError(f'File 7 CSV from {url} contains 0 data rows')
    return data_rows


def _atomic_write_bytes(dest_path: str, content: bytes) -> None:
    """Writes bytes to a temp file in the destination dir and renames atomically."""
    parent_dir = os.path.dirname(os.path.abspath(dest_path))
    os.makedirs(parent_dir, exist_ok=True)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
                mode='wb',
                dir=parent_dir,
                prefix='.tmp_',
                delete=False,
        ) as tmp_file:
            tmp_path = tmp_file.name
            tmp_file.write(content)
            tmp_file.flush()
            os.fsync(tmp_file.fileno())
        os.replace(tmp_path, dest_path)
    except Exception:
        if tmp_path and os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


def download_imd_file7(
    release_year: str,
    output_dir: str,
    timeout_secs: int = 60,
    max_retries: int = 3,
    retry_backoff_secs: float = 2.0,
    session: Optional[requests.Session] = None,
) -> Tuple[str, str]:
    """Downloads GOV.UK Content API JSON and File 7 CSV for release_year.

    Args:
      release_year: Year slug of the English Indices of Deprivation release.
      output_dir: Destination directory for raw downloaded source files.
      timeout_secs: Per-request HTTP timeout in seconds.
      max_retries: Maximum attempts for transient HTTP/network errors.
      retry_backoff_secs: Base backoff interval in seconds.
      session: Optional requests.Session (created and closed if omitted).

    Returns:
      Tuple of (api_json_path, file7_csv_path).
    """
    api_url = GOVUK_CONTENT_API_TEMPLATE.format(year=release_year)
    own_session = session is None
    active_session = session if session is not None else requests.Session()
    try:
        api_bytes = _fetch_with_retries(
            session=active_session,
            url=api_url,
            timeout_secs=timeout_secs,
            max_retries=max_retries,
            retry_backoff_secs=retry_backoff_secs,
        )
        _reject_if_html(api_bytes, api_url)
        try:
            api_payload = json.loads(api_bytes.decode('utf-8'))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(
                f'Invalid JSON returned from GOV.UK Content API {api_url}'
            ) from exc

        csv_url = find_file7_csv_url(api_payload, api_url)
        logging.info(
            'Resolved File 7 CSV URL for release %s (public_updated_at=%s): %s',
            release_year,
            api_payload.get('public_updated_at'),
            csv_url,
        )

        csv_bytes = _fetch_with_retries(
            session=active_session,
            url=csv_url,
            timeout_secs=timeout_secs,
            max_retries=max_retries,
            retry_backoff_secs=retry_backoff_secs,
        )
        data_rows = validate_csv_payload(csv_bytes, csv_url)

        api_json_path = os.path.join(output_dir,
                                     f'govuk_content_api_{release_year}.json')
        csv_path = os.path.join(output_dir, f'iod{release_year}_file7.csv')
        _atomic_write_bytes(api_json_path, api_bytes)
        _atomic_write_bytes(csv_path, csv_bytes)
        logging.info(
            'Saved raw GOV.UK API JSON (%d bytes) to %s and File 7 CSV '
            '(%d bytes, %d data rows) to %s',
            len(api_bytes),
            api_json_path,
            len(csv_bytes),
            data_rows,
            csv_path,
        )
        return api_json_path, csv_path
    finally:
        if own_session:
            active_session.close()


def main(_argv) -> None:
    resolved_output_dir = _resolve_output_dir(FLAGS.output_dir)
    download_imd_file7(
        release_year=FLAGS.release_year,
        output_dir=resolved_output_dir,
        timeout_secs=FLAGS.timeout_secs,
        max_retries=FLAGS.max_retries,
        retry_backoff_secs=FLAGS.retry_backoff_secs,
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
