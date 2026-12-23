# Copyright 2025 Google LLC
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
"""Downloads raw BLS CPI supplemental Excel files (CPI-U, CPI-W, C-CPI-U).

Source: https://www.bls.gov/cpi/tables/supplemental-files/

By default (backward-compatible mode used by statvar_imports/us_bls/us_cpi):
  - cpi-u / cpi-w: January files for prior years + January and latest month for
    the current year.
  - c-cpi-u: even months from December 2021 onward.

With --all_months (used by BLS_CPI_Category):
  - cpi-u / cpi-w: all available monthly files from 2012 through the current
    month (extracted from yearly archive ZIPs when available, with per-month
    fallback when a yearly ZIP does not exist yet).
  - c-cpi-u: all available monthly files from December 2021 through the current
    month (both even and odd months, so odd-month releases and post-gap months
    are never skipped).
"""

import argparse
import contextlib
import datetime
import logging
import os
import re
import shutil
import sys
import tempfile
import time
import zipfile

from curl_cffi import requests

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, '..', '..', '..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from util import log_util

_BASE_URL = 'https://www.bls.gov/cpi/tables/supplemental-files'
_START_YEAR_CPI_UW = 2012
_START_YEAR_CCPIU = 2021
_START_MONTH_CCPIU_FIRST_YEAR = 12
_CATEGORIES = ('cpi-u', 'cpi-w', 'c-cpi-u')

_REQUEST_HEADERS = {
    'User-Agent':
        ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
         '(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36'),
    'Accept': (
        'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,'
        'image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7'
    ),
    'Accept-Language': 'en-US,en;q=0.9',
    'Referer': 'https://www.bls.gov/cpi/',
    'DNT': '1',
}

# Magic byte prefixes for valid binary downloads (ZIP/XLSX and legacy OLE2 XLS).
_VALID_MAGIC_PREFIXES = (b'PK\x03\x04', b'\xd0\xcf\x11\xe0')


class DownloadError(RuntimeError):
    """Raised when a non-404 download failure or corrupt payload occurs."""


def generate_zip_url(year: int) -> str:
    """Returns the BLS supplemental archive ZIP URL for a given year."""
    return f'{_BASE_URL}/archive-{year}.zip'


def generate_monthly_url(category: str, year: int, month: int) -> str:
    """Returns the BLS monthly Excel URL for a category, year, and month."""
    return f'{_BASE_URL}/{category}-{year}{month:02d}.xlsx'


def _is_valid_binary_payload(file_path: str) -> bool:
    """Returns True if file starts with ZIP/XLSX or OLE2 XLS magic bytes."""
    if not os.path.exists(file_path) or os.path.getsize(file_path) == 0:
        return False
    with open(file_path, 'rb') as f:
        header = f.read(8)
    if any(header.startswith(prefix) for prefix in _VALID_MAGIC_PREFIXES):
        return True
    return False


def download_file(url: str,
                  save_path: str,
                  timeout: int = 60,
                  session=None,
                  max_retries: int = 3,
                  retry_delay: float = 5.0) -> bool:
    """Downloads a single binary file atomically with retry and soft-404 checks.

  Args:
    url: Full HTTP/HTTPS URL to fetch.
    save_path: Destination file path on disk.
    timeout: Request timeout in seconds.
    session: Optional reusable curl_cffi requests.Session.
    max_retries: Maximum attempts for transient failures.
    retry_delay: Base delay in seconds (exponential backoff).

  Returns:
    True if the file was downloaded and verified; False if HTTP 404 Not Found.

  Raises:
    DownloadError: On persistent non-404 HTTP errors, network errors, or HTML
      soft-404 payloads.
  """
    os.makedirs(os.path.dirname(os.path.abspath(save_path)), exist_ok=True)
    client = session if session is not None else requests

    last_error = None
    for attempt in range(1, max_retries + 1):
        tmp_path = None
        try:
            kwargs = {
                'stream': True,
                'headers': _REQUEST_HEADERS,
                'timeout': timeout,
            }
            if session is None:
                kwargs['impersonate'] = 'chrome124'

            with contextlib.closing(client.get(url, **kwargs)) as response:
                status = response.status_code

                if status == 404:
                    logging.info('GET %s -> HTTP 404 (Not Found, skipping)',
                                 url)
                    return False

                if status != 200:
                    logging.warning('GET %s -> HTTP %d (attempt %d/%d)', url,
                                    status, attempt, max_retries)
                    last_error = DownloadError(
                        f'GET {url} failed with HTTP {status} on attempt {attempt}'
                    )
                else:
                    fd, tmp_path = tempfile.mkstemp(
                        dir=os.path.dirname(os.path.abspath(save_path)),
                        prefix='.download_',
                        suffix='.tmp',
                    )
                    try:
                        with os.fdopen(fd, 'wb') as tmp_file:
                            for chunk in response.iter_content(chunk_size=8192):
                                if chunk:
                                    tmp_file.write(chunk)
                    except Exception:
                        if tmp_path and os.path.exists(tmp_path):
                            os.remove(tmp_path)
                        raise

                    content_type = (response.headers.get('Content-Type') or
                                    '').lower()
                    if ('text/html' in content_type or
                            not _is_valid_binary_payload(tmp_path)):
                        if os.path.exists(tmp_path):
                            os.remove(tmp_path)
                        logging.warning(
                            'GET %s -> HTTP 200 soft-404 / invalid binary '
                            'payload (Content-Type=%s, attempt %d/%d)', url,
                            content_type, attempt, max_retries)
                        last_error = DownloadError(
                            f'GET {url} returned invalid/HTML payload '
                            f'(Content-Type={content_type})')
                    else:
                        os.replace(tmp_path, save_path)
                        logging.info('GET %s -> HTTP 200 (saved %s, %d bytes)',
                                     url, os.path.basename(save_path),
                                     os.path.getsize(save_path))
                        return True
        except DownloadError as e:
            last_error = e
        except Exception as e:
            if tmp_path and os.path.exists(tmp_path):
                os.remove(tmp_path)
            logging.warning('GET %s -> error on attempt %d/%d: %s', url,
                            attempt, max_retries, e)
            last_error = DownloadError(f'GET {url} failed: {e}')

        if attempt < max_retries:
            time.sleep(retry_delay * (2**(attempt - 1)))

    raise DownloadError(
        f'Failed to download {url} after {max_retries} attempts: {last_error}')


def get_cpi_category_from_filename(filename: str) -> str:
    """Determines CPI category (cpi-u, cpi-w, c-cpi-u) from filename."""
    if re.match(r'^(c-cpi-u|C-CPI-U)', filename, re.IGNORECASE):
        return 'c-cpi-u'
    if re.match(r'^(cpi-u|CPI-U|CPI_U)', filename, re.IGNORECASE):
        return 'cpi-u'
    if re.match(r'^(cpi-w|CPI-W)', filename, re.IGNORECASE):
        return 'cpi-w'
    return 'other'


def get_year_month_from_filename(filename: str) -> tuple[int, int] | None:
    """Extracts (year, month) from a filename like cpi-u-YYYYMM.xlsx."""
    match = re.search(r'(\d{4})(\d{2})\.(?:xls|xlsx)$', filename, re.IGNORECASE)
    if match:
        return (int(match.group(1)), int(match.group(2)))
    return None


def _should_extract_file(category: str, year: int, month: int,
                         cpi_u_w_rules: dict, c_cpi_u_rules: dict,
                         all_months: bool) -> bool:
    """Decides whether an Excel member from a yearly ZIP should be kept."""
    if category in ('cpi-u', 'cpi-w'):
        if all_months:
            return year >= _START_YEAR_CPI_UW
        required_months = cpi_u_w_rules['months']
        latest_year = cpi_u_w_rules['latest_year']
        latest_month = cpi_u_w_rules['latest_month']
        if year < latest_year and month in required_months:
            return True
        if year == latest_year:
            if month == 1:
                return True
            if latest_month != 0 and month == latest_month:
                return True
        return False

    if category == 'c-cpi-u':
        start_year = c_cpi_u_rules['start_year']
        if year < start_year:
            return False
        if year == start_year and month < _START_MONTH_CCPIU_FIRST_YEAR:
            return False
        if all_months:
            return True
        if year == start_year and month == _START_MONTH_CCPIU_FIRST_YEAR:
            return True
        return year > start_year and month % 2 == 0

    return False


def unzip_all_excel_files(zip_file_path: str,
                          temp_extract_base_path: str,
                          final_destination_base_path: str,
                          cpi_u_w_rules: dict,
                          c_cpi_u_rules: dict,
                          all_months: bool = False) -> list[str]:
    """Unzips a yearly BLS archive and moves matching CPI Excel files.

  Returns:
    List of destination file paths moved from the archive.

  Raises:
    DownloadError: If the archive is missing or corrupted.
  """
    if not os.path.exists(zip_file_path):
        raise DownloadError(f'ZIP file not found at {zip_file_path}')

    zip_basename = os.path.basename(zip_file_path).replace('.zip', '')
    temp_extract_dir = os.path.join(temp_extract_base_path,
                                    f'{zip_basename}_unzipped_temp')
    os.makedirs(temp_extract_dir, exist_ok=True)
    extracted_paths = []
    excel_pattern = re.compile(r'\.(?:xls|xlsx)$', re.IGNORECASE)

    try:
        with zipfile.ZipFile(zip_file_path, 'r') as zip_ref:
            zip_ref.extractall(temp_extract_dir)

        for root, _, files in os.walk(temp_extract_dir):
            for file_name in sorted(files):
                if not excel_pattern.search(file_name):
                    continue
                category = get_cpi_category_from_filename(file_name)
                ym = get_year_month_from_filename(file_name)
                if not ym:
                    continue
                year, month = ym
                if not _should_extract_file(category, year, month,
                                            cpi_u_w_rules, c_cpi_u_rules,
                                            all_months):
                    continue

                src = os.path.join(root, file_name)
                dest_dir = os.path.join(final_destination_base_path, category)
                os.makedirs(dest_dir, exist_ok=True)
                dest = os.path.join(dest_dir, file_name)
                shutil.move(src, dest)
                extracted_paths.append(dest)
    except zipfile.BadZipFile as e:
        raise DownloadError(
            f'{os.path.basename(zip_file_path)} is a bad ZIP: {e}') from e
    finally:
        if os.path.exists(temp_extract_dir):
            shutil.rmtree(temp_extract_dir, ignore_errors=True)
        if os.path.exists(zip_file_path):
            os.remove(zip_file_path)

    logging.info('Extracted %d CPI Excel files from %s', len(extracted_paths),
                 os.path.basename(zip_file_path))
    return extracted_paths


def _existing_year_months(category_dir: str) -> set[tuple[int, int]]:
    """Returns the set of (year, month) tuples already present in a folder."""
    present = set()
    if not os.path.isdir(category_dir):
        return present
    for fname in os.listdir(category_dir):
        ym = get_year_month_from_filename(fname)
        if ym:
            present.add(ym)
    return present


def _list_and_log_files(folder_path: str) -> list[str]:
    """Lists files alphabetically in a folder, logs them, and returns names."""
    if not os.path.isdir(folder_path):
        return []
    files = sorted(f for f in os.listdir(folder_path)
                   if os.path.isfile(os.path.join(folder_path, f)))
    logging.info('Folder %s contains %d files (earliest=%s, latest=%s)',
                 os.path.basename(folder_path), len(files),
                 files[0] if files else 'none', files[-1] if files else 'none')
    return files


def download_all_months(output_base_folder: str,
                        today: datetime.date,
                        timeout: int = 60,
                        session=None) -> dict[str, list[str]]:
    """Downloads all available monthly files for cpi-u, cpi-w, and c-cpi-u."""
    current_year = today.year
    current_month = today.month
    category_dirs = {
        cat: os.path.join(output_base_folder, cat) for cat in _CATEGORIES
    }
    for path in category_dirs.values():
        os.makedirs(path, exist_ok=True)

    cpi_u_w_rules = {
        'months': [1],
        'latest_year': current_year,
        'latest_month': 0
    }
    c_cpi_u_rules = {'start_year': _START_YEAR_CCPIU}

    # 1. Historical years (2012 .. current_year - 1): try yearly ZIP archive first,
    #    falling back to monthly files for any year without an archive ZIP (e.g.
    #    the prior year before BLS bundles it).
    for year in range(_START_YEAR_CPI_UW, current_year):
        zip_url = generate_zip_url(year)
        zip_path = os.path.join(output_base_folder, f'archive-{year}.zip')
        if download_file(zip_url, zip_path, timeout=timeout, session=session):
            extracted = unzip_all_excel_files(
                zip_path,
                output_base_folder,
                output_base_folder,
                cpi_u_w_rules=cpi_u_w_rules,
                c_cpi_u_rules=c_cpi_u_rules,
                all_months=True,
            )
            if not extracted:
                raise DownloadError(
                    f'Archive {zip_url} extracted zero matching CPI Excel files.'
                )
        else:
            logging.warning(
                'Archive ZIP %s returned 404; falling back to individual '
                'monthly .xlsx files (BLS only serves 2018+ standalone; '
                '2012-2017 require yearly archive ZIPs).', zip_url)
            fallback_downloaded = 0
            for month in range(1, 13):
                for cat in _CATEGORIES:
                    if cat == 'c-cpi-u' and (
                            year < _START_YEAR_CCPIU or
                        (year == _START_YEAR_CCPIU and
                         month < _START_MONTH_CCPIU_FIRST_YEAR)):
                        continue
                    url = generate_monthly_url(cat, year, month)
                    dest = os.path.join(category_dirs[cat],
                                        f'{cat}-{year}{month:02d}.xlsx')
                    if download_file(url,
                                     dest,
                                     timeout=timeout,
                                     session=session):
                        fallback_downloaded += 1
            if fallback_downloaded == 0:
                raise DownloadError(
                    f'Archive {zip_url} returned 404 and no monthly fallback '
                    f'files were found for historical year {year}.')

    # 2. Backfill any c-cpi-u months >= 2021-12 missing from historical ZIPs.
    present_ccpiu = _existing_year_months(category_dirs['c-cpi-u'])
    for year in range(_START_YEAR_CCPIU, current_year):
        start_m = (_START_MONTH_CCPIU_FIRST_YEAR
                   if year == _START_YEAR_CCPIU else 1)
        for month in range(start_m, 13):
            if (year, month) in present_ccpiu:
                continue
            url = generate_monthly_url('c-cpi-u', year, month)
            dest = os.path.join(category_dirs['c-cpi-u'],
                                f'c-cpi-u-{year}{month:02d}.xlsx')
            download_file(url, dest, timeout=timeout, session=session)

    # 3. Current year: download all available months 1..current_month for all three
    #    categories so every monthly Index, MoM, and YoY release is captured.
    for month in range(1, current_month + 1):
        for cat in _CATEGORIES:
            url = generate_monthly_url(cat, current_year, month)
            dest = os.path.join(category_dirs[cat],
                                f'{cat}-{current_year}{month:02d}.xlsx')
            download_file(url, dest, timeout=timeout, session=session)

    # 4. Verify completeness: every category must have files, every expected
    #    historical year must have at least one file (warn on partial years
    #    such as the Oct 2025 BLS lapse in appropriations), and at least one
    #    recent file (within the last 2 months) must exist per category.
    results = {}
    min_recent_ym = _subtract_months(current_year, current_month, 2)
    for cat in _CATEGORIES:
        files = _list_and_log_files(category_dirs[cat])
        if not files:
            raise DownloadError(f'No files downloaded for category {cat}.')
        yms = _existing_year_months(category_dirs[cat])
        if not yms:
            raise DownloadError(
                f'No valid monthly files identified for category {cat}.')
        start_year = (_START_YEAR_CCPIU
                      if cat == 'c-cpi-u' else _START_YEAR_CPI_UW)
        for year in range(start_year, current_year):
            months_in_year = {m for y, m in yms if y == year}
            if not months_in_year:
                raise DownloadError(
                    f'Missing all files for category {cat} in historical year '
                    f'{year}.')
            expected_start = (_START_MONTH_CCPIU_FIRST_YEAR if
                              (cat == 'c-cpi-u' and
                               year == _START_YEAR_CCPIU) else 1)
            expected_months = set(range(expected_start, 13))
            if months_in_year < expected_months:
                missing = sorted(expected_months - months_in_year)
                logging.warning(
                    'Category %s has %d/%d monthly files for %d (missing '
                    'months: %s).', cat, len(months_in_year),
                    len(expected_months), year, missing)
        max_ym = max(yms)
        if max_ym < min_recent_ym:
            raise DownloadError(
                f'Latest file for {cat} is {max_ym[0]}-{max_ym[1]:02d}, older than '
                f'expected threshold {min_recent_ym[0]}-{min_recent_ym[1]:02d}.'
            )
        results[cat] = files
    return results


def download_legacy_subset(output_base_folder: str,
                           today: datetime.date,
                           timeout: int = 60,
                           session=None) -> dict[str, list[str]]:
    """Backward-compatible download mode (Jan + latest for cpi-u/w, even c-cpi-u)."""
    current_year = today.year
    current_month = today.month
    category_dirs = {
        cat: os.path.join(output_base_folder, cat) for cat in _CATEGORIES
    }
    for path in category_dirs.values():
        os.makedirs(path, exist_ok=True)

    c_cpi_u_rules = {'start_year': _START_YEAR_CCPIU}

    for year in range(_START_YEAR_CCPIU, current_year + 1):
        start_m = (_START_MONTH_CCPIU_FIRST_YEAR
                   if year == _START_YEAR_CCPIU else 2)
        end_m = current_month if year == current_year else 12
        for month in range(start_m, end_m + 1):
            if month % 2 == 0:
                url = generate_monthly_url('c-cpi-u', year, month)
                dest = os.path.join(category_dirs['c-cpi-u'],
                                    f'c-cpi-u-{year}{month:02d}.xlsx')
                download_file(url, dest, timeout=timeout, session=session)

    latest_current_year_month = 0
    for cat in ('cpi-u', 'cpi-w'):
        url_jan = generate_monthly_url(cat, current_year, 1)
        dest_jan = os.path.join(category_dirs[cat],
                                f'{cat}-{current_year}01.xlsx')
        if download_file(url_jan, dest_jan, timeout=timeout, session=session):
            latest_current_year_month = max(latest_current_year_month, 1)

        for month_iter in range(current_month, 0, -1):
            url_latest = generate_monthly_url(cat, current_year, month_iter)
            dest_latest = os.path.join(
                category_dirs[cat],
                f'{cat}-{current_year}{month_iter:02d}.xlsx')
            if download_file(url_latest,
                             dest_latest,
                             timeout=timeout,
                             session=session):
                latest_current_year_month = max(latest_current_year_month,
                                                month_iter)
                break

    cpi_u_w_rules = {
        'months': [1],
        'latest_year': current_year,
        'latest_month': latest_current_year_month,
    }

    for year in range(_START_YEAR_CPI_UW, current_year):
        zip_url = generate_zip_url(year)
        zip_path = os.path.join(output_base_folder, f'archive-{year}.zip')
        if download_file(zip_url, zip_path, timeout=timeout, session=session):
            extracted = unzip_all_excel_files(
                zip_path,
                output_base_folder,
                output_base_folder,
                cpi_u_w_rules=cpi_u_w_rules,
                c_cpi_u_rules=c_cpi_u_rules,
                all_months=False,
            )
            if not extracted:
                raise DownloadError(
                    f'Archive {zip_url} extracted zero matching CPI Excel files.'
                )
        else:
            for month in range(1, 13):
                for cat in ('cpi-u', 'cpi-w'):
                    url = generate_monthly_url(cat, year, month)
                    dest = os.path.join(category_dirs[cat],
                                        f'{cat}-{year}{month:02d}.xlsx')
                    download_file(url, dest, timeout=timeout, session=session)

    results = {}
    for cat in _CATEGORIES:
        files = _list_and_log_files(category_dirs[cat])
        if not files:
            raise DownloadError(f'No files downloaded for category {cat}.')
        results[cat] = files
    return results


def _subtract_months(year: int, month: int, delta: int) -> tuple[int, int]:
    """Subtracts delta months from (year, month)."""
    total = year * 12 + (month - 1) - delta
    return (total // 12, (total % 12) + 1)


def main(argv=None):
    """CLI entry point for downloading BLS CPI supplemental files."""
    log_util.configure_logging(enable_cloud_logging=True)
    logging.getLogger().setLevel(logging.INFO)
    parser = argparse.ArgumentParser(description='Download BLS CPI data.')
    parser.add_argument(
        '--timeout',
        type=int,
        default=60,
        help='Timeout for file downloads in seconds (default: 60).',
    )
    parser.add_argument(
        '--output_folder',
        type=str,
        default=os.path.join(_SCRIPT_DIR, 'input_data'),
        help='Folder where downloaded raw Excel files will be stored.',
    )
    parser.add_argument(
        '--all_months',
        action='store_true',
        default=False,
        help=(
            'Download all monthly files for cpi-u, cpi-w, and c-cpi-u '
            '(required for complete MoM/YoY and odd-month C-CPI-U freshness).'),
    )
    args = parser.parse_args(argv)
    today = datetime.date.today()

    logging.info('Starting BLS CPI download (all_months=%s, output_folder=%s)',
                 args.all_months, args.output_folder)
    with requests.Session(impersonate='chrome124') as session:
        if args.all_months:
            download_all_months(args.output_folder,
                                today=today,
                                timeout=args.timeout,
                                session=session)
        else:
            download_legacy_subset(args.output_folder,
                                   today=today,
                                   timeout=args.timeout,
                                   session=session)
    logging.info('BLS CPI download completed successfully.')


if __name__ == '__main__':
    main()
