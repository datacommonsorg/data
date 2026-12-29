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
"""Downloads and extracts BLS QCEW NAICS-based CSV Single Files (2026+).

Thin wrapper around ``util/download_util_script.py`` that loops from
``--start_year`` through ``--end_year`` (default: current calendar year) using
BLS's predictable ``{year}`` singlefile URLs, skips HTTP 404 for archives that
may not be published yet, saves raw ZIPs to ``--raw_dir``, and extracts each
CSV into ``--extract_dir/{quarter,annual}/{year}/``.

Historical data prior to 2026 (1990-2025) is preserved separately in storage
and excluded by the default ``--start_year=2026``.
"""

import argparse
import datetime
import logging
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time

import requests

_SCRIPT_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _SCRIPT_DIR.parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from util import download_util_script
from util import log_util

URL_TEMPLATES = {
    'quarter': ('https://data.bls.gov/cew/data/files/{year}/csv/'
                '{year}_qtrly_singlefile.zip'),
    'annual': ('https://data.bls.gov/cew/data/files/{year}/csv/'
               '{year}_annual_singlefile.zip'),
}
_HEADERS = {'User-Agent': 'support@datacommons.org'}
DEFAULT_START_YEAR = 2026
DEFAULT_RAW_DIR = _SCRIPT_DIR / 'raw_files'
DEFAULT_EXTRACT_DIR = _SCRIPT_DIR / 'input_files' / 'extracted'
DEFAULT_RETRIES = 3
DEFAULT_RETRY_SECS = 5
_RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})
_MAX_ERROR_BODY_BYTES = 1024 * 1024  # Cap saved HTTP error payloads at 1 MiB.


def _save_error_response(
    raw_dir: Path,
    filename: str,
    method: str,
    url: str,
    resp: requests.Response,
) -> Path:
    """Writes HTTP error status, headers, and bounded body to raw_dir."""
    raw_dir.mkdir(parents=True, exist_ok=True)
    error_path = raw_dir / f'{filename}.error.txt'
    header_lines = [
        f'{method} {url}',
        f'HTTP {resp.status_code}',
        *(f'{k}: {v}' for k, v in resp.headers.items()),
        '',
        '',
    ]
    chunks: list[bytes] = []
    if resp.raw is not None:
        remaining = _MAX_ERROR_BODY_BYTES
        for chunk in resp.iter_content(chunk_size=65536):
            if not chunk:
                continue
            chunks.append(chunk[:remaining])
            remaining -= len(chunks[-1])
            if remaining <= 0:
                break
    elif resp.content:
        chunks.append(resp.content[:_MAX_ERROR_BODY_BYTES])
    error_path.write_bytes('\n'.join(header_lines).encode('utf-8') +
                           b''.join(chunks))
    logging.info('Saved HTTP %d %s error payload to %s', resp.status_code,
                 method, error_path)
    return error_path


def _is_optional(frequency: str, year: int, current_year: int) -> bool:
    """Returns True if BLS may not have published this archive yet.

    Quarterly files start publishing ~5-6 months after Q1 ends (mid-year);
    annual averages publish ~5-7 months after the year ends.
    """
    if frequency == 'annual':
        return year >= current_year - 1
    return year >= current_year


def _is_url_available(
    session: requests.Session,
    url: str,
    raw_dir: Path,
    retries: int = DEFAULT_RETRIES,
    retry_secs: int = DEFAULT_RETRY_SECS,
    optional: bool = False,
) -> bool:
    """Returns True on HTTP 2xx, False on optional 404; saves & raises on errors."""
    filename = url.rsplit('/', 1)[-1]
    for attempt in range(1, retries + 1):
        try:
            resp = session.head(url,
                                headers=_HEADERS,
                                allow_redirects=True,
                                timeout=30)
        except (requests.exceptions.ConnectionError,
                requests.exceptions.Timeout) as exc:
            if attempt == retries:
                raise RuntimeError(f'HEAD {url} failed: {exc}') from exc
            logging.warning('HEAD %s attempt %d/%d failed (%s); retrying.', url,
                            attempt, retries, exc)
            time.sleep(retry_secs * (2**(attempt - 1)))
            continue

        logging.info('HEAD %s params={} body=None -> HTTP %d', url,
                     resp.status_code)
        if resp.status_code == 404:
            if not optional:
                _save_error_response(raw_dir, filename, 'HEAD', url, resp)
            return False
        if resp.status_code in _RETRYABLE_STATUS_CODES and attempt < retries:
            time.sleep(retry_secs * (2**(attempt - 1)))
            continue
        if resp.status_code >= 400:
            _save_error_response(raw_dir, filename, 'HEAD', url, resp)
        resp.raise_for_status()
        return True
    raise RuntimeError(f'HEAD {url} exhausted {retries} attempts.')


def _replace_dir(src: Path, dst: Path) -> None:
    """Swaps src into dst using a same-parent backup so failures restore dst."""
    backup_parent: Path | None = None
    backup_dst: Path | None = None
    if dst.exists():
        backup_parent = Path(
            tempfile.mkdtemp(prefix=f'.{dst.name}_bak_', dir=dst.parent))
        backup_dst = backup_parent / dst.name
        os.replace(dst, backup_dst)
    try:
        os.replace(src, dst)
    except Exception:
        if backup_dst is not None and backup_dst.exists() and not dst.exists():
            os.replace(backup_dst, dst)
        if backup_parent is not None and backup_parent.exists():
            shutil.rmtree(backup_parent, ignore_errors=True)
        raise
    if backup_parent is not None and backup_parent.exists():
        shutil.rmtree(backup_parent)


def download_qcew_files(
    start_year: int = DEFAULT_START_YEAR,
    end_year: int | None = None,
    raw_dir: Path = DEFAULT_RAW_DIR,
    extract_dir: Path = DEFAULT_EXTRACT_DIR,
    retries: int = DEFAULT_RETRIES,
    retry_secs: int = DEFAULT_RETRY_SECS,
    current_year: int | None = None,
) -> list[Path]:
    """Downloads and extracts published QCEW singlefile ZIPs for a year range."""
    today_year = (datetime.date.today().year
                  if current_year is None else current_year)
    last_year = today_year if end_year is None else end_year
    if last_year < start_year:
        raise ValueError(
            f'end_year ({last_year}) must be >= start_year ({start_year}).')
    if retries < 1:
        raise ValueError(f'retries must be >= 1, got {retries}.')

    raw_dir = Path(raw_dir)
    extract_dir = Path(extract_dir)
    raw_dir.parent.mkdir(parents=True, exist_ok=True)
    extract_dir.parent.mkdir(parents=True, exist_ok=True)

    # Clear stale files before starting, then write downloaded ZIPs and any
    # HTTP error/corrupt payloads directly into raw_dir (never deleted on
    # exception so failed Cloud Batch runs still upload them via source_files).
    # Keep only extract_dir atomic so downstream run.sh never reads partial
    # extracts.
    if raw_dir.exists():
        shutil.rmtree(raw_dir)
    raw_dir.mkdir(parents=True, exist_ok=True)

    staged_extract = Path(
        tempfile.mkdtemp(prefix=f'.{extract_dir.name}_tmp_',
                         dir=extract_dir.parent))
    extracted_relpaths: list[Path] = []

    try:
        with requests.Session() as session:
            for year in range(start_year, last_year + 1):
                for freq, template in URL_TEMPLATES.items():
                    url = template.format(year=year)
                    filename = url.rsplit('/', 1)[-1]
                    optional = _is_optional(freq, year, today_year)
                    if not _is_url_available(session,
                                             url,
                                             raw_dir,
                                             retries=retries,
                                             retry_secs=retry_secs,
                                             optional=optional):
                        if optional:
                            logging.info(
                                'Skipping unpublished %s %d archive (404): %s',
                                freq, year, url)
                            continue
                        raise RuntimeError(
                            f'Required {freq} {year} archive returned 404: '
                            f'{url}')

                    ok = download_util_script.download_file(
                        url=url,
                        output_folder=str(raw_dir),
                        unzip=False,
                        headers=_HEADERS,
                        tries=retries,
                        delay=retry_secs,
                        backoff=2,
                        session=session,
                    )
                    logging.info('GET %s params={} body=None -> %s', url,
                                 'SUCCESS' if ok else 'FAILED')
                    zip_path = raw_dir / filename
                    if not ok:
                        # download_file() deletes partial files and swallows
                        # HTTP error bodies; capture a diagnostic response so
                        # failed runs upload the server payload in raw_dir.
                        if not zip_path.exists():
                            try:
                                with session.get(url,
                                                 headers=_HEADERS,
                                                 stream=True,
                                                 timeout=30) as err_resp:
                                    _save_error_response(
                                        raw_dir, filename, 'GET', url, err_resp)
                            except Exception as exc:  # pylint: disable=broad-except
                                logging.warning(
                                    'Could not capture GET error payload for %s: %s',
                                    url, exc)
                        raise RuntimeError(f'Failed to download {url}.')

                    dest_dir = staged_extract / freq / str(year)
                    dest_dir.mkdir(parents=True, exist_ok=True)
                    download_util_script.unzip_file(str(zip_path),
                                                    str(dest_dir))

                    csv_files = sorted(dest_dir.glob('*.csv'))
                    if len(csv_files) != 1 or csv_files[0].stat().st_size == 0:
                        raise ValueError(
                            f'Expected 1 non-empty CSV in {zip_path.name}, '
                            f'found {[p.name for p in csv_files]}.')
                    extracted_relpaths.append(
                        csv_files[0].relative_to(staged_extract))

        if not extracted_relpaths:
            raise RuntimeError(
                f'No QCEW singlefile archives found for {start_year}..'
                f'{last_year}.')

        _replace_dir(staged_extract, extract_dir)
    finally:
        shutil.rmtree(staged_extract, ignore_errors=True)

    return [extract_dir / rel for rel in extracted_relpaths]


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description='Download and extract BLS QCEW NAICS CSV Single Files.')
    parser.add_argument(
        '--start_year',
        type=int,
        default=DEFAULT_START_YEAR,
        help='Inclusive first year to download (default: 2026).')
    parser.add_argument(
        '--end_year',
        type=int,
        default=None,
        help='Inclusive last year to download (default: current year).')
    parser.add_argument('--raw_dir',
                        type=Path,
                        default=DEFAULT_RAW_DIR,
                        help='Directory for unmodified downloaded ZIPs.')
    parser.add_argument('--extract_dir',
                        type=Path,
                        default=DEFAULT_EXTRACT_DIR,
                        help='Directory for extracted singlefile CSVs.')
    args = parser.parse_args(argv)

    log_util.configure_logging(enable_cloud_logging=log_util.running_on_cloud())
    logging.getLogger().setLevel(logging.INFO)
    extracted = download_qcew_files(
        start_year=args.start_year,
        end_year=args.end_year,
        raw_dir=args.raw_dir,
        extract_dir=args.extract_dir,
    )
    logging.info('Downloaded and extracted %d QCEW CSV file(s).',
                 len(extracted))


if __name__ == '__main__':
    main()
