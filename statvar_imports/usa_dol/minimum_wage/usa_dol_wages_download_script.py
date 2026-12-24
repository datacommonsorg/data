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
"""

import argparse
import os
from pathlib import Path
import sys

from absl import logging

_SCRIPT_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _SCRIPT_DIR.parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from util import download_util
from util import log_util

HISTORY_URL = 'https://www.dol.gov/agencies/whd/state/minimum-wage/history'
STATE_CURRENT_URL = 'https://www.dol.gov/agencies/whd/minimum-wage/state'

HISTORY_FILENAME = 'history.html'
STATE_CURRENT_FILENAME = 'state_minimum_wage.html'

# Omit custom User-Agent headers: dol.gov Akamai returns HTTP 403 to custom
# User-Agent strings from GCP Cloud Batch us-central1 VMs, while default
# python-requests headers return HTTP 200 reliably.

_SOFT_404_MARKERS = (
    'page not found',
    '404 not found',
    'access denied',
    'the requested page could not be found',
)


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


def download_all(source_dir: Path,
                 history_url: str = HISTORY_URL,
                 state_url: str = STATE_CURRENT_URL,
                 timeout: int = 30,
                 retries: int = 5) -> tuple[Path, Path]:
    """Downloads both historical and current-year DOL minimum wage HTML pages."""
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
        timeout=args.timeout,
        retries=args.retries,
    )


if __name__ == '__main__':
    main()
