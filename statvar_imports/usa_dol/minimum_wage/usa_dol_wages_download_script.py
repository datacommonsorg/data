# Copyright 2025 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#    https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Downloads raw U.S. Department of Labor minimum wage HTML pages.

Saves unmodified upstream HTML pages to source_files/ for downstream
preprocessing by preprocess.py:
  - history.html: Historical state/federal minimum wages (1968-2024+)
  - state_minimum_wage.html: Actively updated current-year state rates (2026+)
  - previous_final_data.csv (optional): Prior accepted GCS final_data.csv for
    automatic post-2024 annual rollover retention.
"""

import argparse
import os
from pathlib import Path
import re
import sys

from absl import logging
from google.api_core.exceptions import GoogleAPIError
from google.auth.exceptions import GoogleAuthError
import requests

_SCRIPT_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _SCRIPT_DIR.parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from util import download_util
from util import log_util

HISTORY_URL = 'https://www.dol.gov/agencies/whd/state/minimum-wage/history'
STATE_CURRENT_URL = 'https://www.dol.gov/agencies/whd/minimum-wage/state'
DEFAULT_PRIOR_GCS_PREFIX = (
    'gs://datcom-prod-imports/statvar_imports/usa_dol/minimum_wage/'
    'USA_DOL_Wages')

HISTORY_FILENAME = 'history.html'
STATE_CURRENT_FILENAME = 'state_minimum_wage.html'
PREVIOUS_FINAL_CSV_FILENAME = 'previous_final_data.csv'
_EXPECTED_CSV_HEADER = 'State or otherjurisdiction'

# Omit custom User-Agent headers: dol.gov Akamai returns HTTP 403 to custom
# User-Agent strings from GCP Cloud Batch us-central1 VMs, while default
# python-requests headers return HTTP 200 reliably.

_SOFT_404_MARKERS = (
    'page not found',
    '404 not found',
    'access denied',
    'the requested page could not be found',
)
_SAFE_VERSION_RE = re.compile(r'^[A-Za-z0-9._-]+$')
_PRIOR_GCS_ERRORS = (GoogleAPIError, GoogleAuthError, requests.RequestException)


def _validate_html_payload(content: bytes, url: str,
                           required_marker: str) -> None:
    """Validates downloaded HTML payload against empty bodies and soft 404s."""
    if not content or not content.strip():
        raise RuntimeError(f'Empty response body downloaded from {url}')

    decoded = content.decode('utf-8', errors='replace')
    lower_decoded = decoded.lower()
    for phrase in _SOFT_404_MARKERS:
        if phrase in lower_decoded and required_marker.lower(
        ) not in lower_decoded:
            raise RuntimeError(
                f'Soft-404 or error page detected (matched {phrase!r}) '
                f'for {url}')

    if required_marker.lower() not in lower_decoded:
        raise RuntimeError(
            f'Expected content marker {required_marker!r} missing from {url} '
            f'({len(content)} bytes)')


def _atomic_write_bytes(dest_path: Path, content: bytes) -> None:
    """Writes bytes atomically via a temporary file in the same directory."""
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.with_suffix(dest_path.suffix + '.tmp')
    try:
        tmp_path.write_bytes(content)
        os.replace(tmp_path, dest_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def download_page(url: str,
                  dest_path: Path,
                  required_marker: str,
                  timeout: int = 30,
                  retries: int = 5,
                  retry_secs: int = 5) -> Path:
    """Downloads one DOL HTML page, validates it, and writes it atomically."""
    log_util.log_struct(
        'INFO',
        'Downloading DOL minimum wage page',
        {
            'url': url,
            'http_method': 'GET',
            'output_file': str(dest_path),
        },
    )
    content = download_util.request_url(
        url=url,
        method='GET',
        output='bytes',
        timeout=timeout,
        retries=retries,
        retry_secs=retry_secs,
        use_cache=False,
    )
    if content is None:
        log_util.log_struct(
            'ERROR',
            'Failed to download DOL minimum wage page',
            {
                'url': url,
                'http_method': 'GET',
                'status': 'failed',
            },
        )
        raise RuntimeError(
            f'Failed to download {url} after {retries} attempts.')

    if isinstance(content, str):
        content_bytes = content.encode('utf-8')
    else:
        content_bytes = bytes(content)

    _validate_html_payload(content_bytes, url, required_marker)
    _atomic_write_bytes(dest_path, content_bytes)

    log_util.log_struct(
        'INFO',
        'Successfully downloaded DOL minimum wage page',
        {
            'url': url,
            'http_method': 'GET',
            'status': 'success',
            'bytes': len(content_bytes),
            'output_file': str(dest_path),
        },
    )
    return dest_path


def download_prior_final_csv(
    source_dir: Path,
    prior_gcs_prefix: str = DEFAULT_PRIOR_GCS_PREFIX,
) -> Path | None:
    """Best-effort download of prior accepted final_data.csv from GCS.

    Allows preprocess.py to carry forward all previously ingested post-2024
    years automatically across annual rollovers (2027 -> 2028+) without manual
    commits. Falls back cleanly to None when offline or inaccessible so
    post_2024_snapshots.csv remains a deterministic fallback.
    """
    dest_path = source_dir / PREVIOUS_FINAL_CSV_FILENAME
    prefix = (prior_gcs_prefix or '').rstrip('/')
    if not prefix:
        dest_path.unlink(missing_ok=True)
        return None

    version_uri = f'{prefix}/latest_version.txt'
    active_uri = version_uri
    try:
        raw_version = download_util.request_url(url=version_uri,
                                                method='GET',
                                                output='text',
                                                use_cache=False)
        if not raw_version:
            log_util.log_struct(
                'WARNING',
                'Prior GCS latest_version.txt unavailable; skipping carry-forward',
                {'url': version_uri},
            )
            dest_path.unlink(missing_ok=True)
            return None
        version = (raw_version.decode('utf-8', errors='replace') if isinstance(
            raw_version, bytes) else str(raw_version)).strip()
        if not _SAFE_VERSION_RE.match(version):
            log_util.log_struct(
                'WARNING',
                'Ignoring unexpected prior GCS version string',
                {
                    'url': version_uri,
                    'version': version,
                },
            )
            dest_path.unlink(missing_ok=True)
            return None

        prior_csv_uri = (
            f'{prefix}/{version}/source_files/input_files/final_data.csv')
        active_uri = prior_csv_uri
        raw_csv = download_util.request_url(url=prior_csv_uri,
                                            method='GET',
                                            output='text',
                                            use_cache=False)
    except _PRIOR_GCS_ERRORS as exc:
        logging.warning(
            'Could not fetch prior GCS file %s; using local fallback',
            active_uri,
            exc_info=True,
        )
        log_util.log_struct(
            'WARNING',
            'Could not fetch prior GCS final_data.csv; using local fallback',
            {
                'url': active_uri,
                'error': f'{type(exc).__name__}: {exc}',
            },
        )
        dest_path.unlink(missing_ok=True)
        return None

    if not raw_csv:
        log_util.log_struct(
            'WARNING',
            'Prior GCS final_data.csv unavailable; skipping carry-forward',
            {'url': prior_csv_uri},
        )
        dest_path.unlink(missing_ok=True)
        return None

    csv_text = (raw_csv.decode('utf-8', errors='replace') if isinstance(
        raw_csv, bytes) else str(raw_csv))
    lines = csv_text.splitlines()
    if not lines or _EXPECTED_CSV_HEADER not in lines[0]:
        log_util.log_struct(
            'WARNING',
            'Ignoring prior GCS final_data.csv with unexpected header',
            {'url': prior_csv_uri},
        )
        dest_path.unlink(missing_ok=True)
        return None

    csv_bytes = csv_text.encode('utf-8')
    _atomic_write_bytes(dest_path, csv_bytes)
    log_util.log_struct(
        'INFO',
        'Downloaded prior accepted final_data.csv for rollover retention',
        {
            'url': prior_csv_uri,
            'prior_version': version,
            'bytes': len(csv_bytes),
            'output_file': str(dest_path),
        },
    )
    return dest_path


def download_all(
    source_dir: Path,
    history_url: str = HISTORY_URL,
    state_url: str = STATE_CURRENT_URL,
    prior_gcs_prefix: str = DEFAULT_PRIOR_GCS_PREFIX,
    timeout: int = 30,
    retries: int = 5,
) -> tuple[Path, Path]:
    """Downloads DOL historical and current-year HTML pages plus prior CSV."""
    history_path = download_page(
        url=history_url,
        dest_path=source_dir / HISTORY_FILENAME,
        required_marker='<table',
        timeout=timeout,
        retries=retries,
    )
    state_path = download_page(
        url=state_url,
        dest_path=source_dir / STATE_CURRENT_FILENAME,
        required_marker='Basic Minimum Rate',
        timeout=timeout,
        retries=retries,
    )
    download_prior_final_csv(source_dir=source_dir,
                             prior_gcs_prefix=prior_gcs_prefix)
    return history_path, state_path


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        '--source_dir',
        type=Path,
        default=_SCRIPT_DIR / 'source_files',
        help='Directory to save raw downloaded HTML files.',
    )
    parser.add_argument(
        '--history_url',
        default=HISTORY_URL,
        help='DOL historical minimum wage table URL.',
    )
    parser.add_argument(
        '--state_url',
        default=STATE_CURRENT_URL,
        help='DOL current state minimum wage laws URL.',
    )
    parser.add_argument(
        '--prior_gcs_prefix',
        default=DEFAULT_PRIOR_GCS_PREFIX,
        help='GCS prefix holding latest_version.txt for rollover retention '
        '(empty string to disable).',
    )
    parser.add_argument(
        '--timeout',
        type=int,
        default=30,
        help='HTTP request timeout in seconds.',
    )
    parser.add_argument(
        '--retries',
        type=int,
        default=5,
        help='Number of HTTP retry attempts.',
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    log_util.configure_logging(enable_cloud_logging=True)
    logging.set_verbosity(logging.INFO)
    args = _parse_args(argv)
    download_all(
        source_dir=args.source_dir,
        history_url=args.history_url,
        state_url=args.state_url,
        prior_gcs_prefix=args.prior_gcs_prefix,
        timeout=args.timeout,
        retries=args.retries,
    )


if __name__ == '__main__':
    main()
