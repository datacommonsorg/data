# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Automated raw data downloader for CDC Wonder Natality.

Fetches unmodified source files only ([rule-separate-download]):
1. Historical baseline CSV snapshots (1995-2022) from GCS into
   input_files/historical/{states,county}/.
2. Live CDC WONDER Expanded Natality (2016-Present) TSV exports via headless
   Chrome into input_files/raw/.
"""

import glob
import os
import re
import shutil
import sys
import tempfile
import time
from typing import List, Optional, Sequence

from absl import app
from absl import flags
from absl import logging
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import Select

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, '..', '..', '..'))
_UTIL_DIR = os.path.join(_REPO_ROOT, 'util')
if _UTIL_DIR not in sys.path:
    sys.path.insert(0, _UTIL_DIR)

import file_util
import log_util


class PermanentDownloadError(RuntimeError):
    """Raised for non-retryable CDC WONDER form or query-limit failures."""


_DEFAULT_RAW_DIR = os.path.join(_SCRIPT_DIR, 'input_files', 'raw')
_DEFAULT_HISTORICAL_DIR = os.path.join(_SCRIPT_DIR, 'input_files', 'historical')
_DEFAULT_HISTORICAL_GCS_BASE = 'gs://unresolved_mcf/cdc/wonder/natality'


def _define_flags() -> None:
    """Defines command-line flags for this script."""
    flags.DEFINE_string(
        'raw_dir',
        _DEFAULT_RAW_DIR,
        'Directory where unmodified raw CDC WONDER TSV exports will be saved.',
    )
    flags.DEFINE_string(
        'historical_dir',
        _DEFAULT_HISTORICAL_DIR,
        'Directory where unmodified historical GCS baseline CSVs will be saved.',
    )
    flags.DEFINE_string(
        'historical_gcs_base',
        _DEFAULT_HISTORICAL_GCS_BASE,
        'GCS base URI for historical CDC Wonder Natality CSV baselines.',
    )
    flags.DEFINE_boolean('headless', True, 'Run Chrome in headless mode.')
    flags.DEFINE_integer(
        'timeout_seconds',
        180,
        'Maximum time in seconds to wait for a single CDC WONDER export.',
    )
    flags.DEFINE_integer(
        'max_retries',
        3,
        'Maximum number of retry attempts per geographic level.',
    )


_FLAGS = flags.FLAGS

_CDC_WONDER_NATALITY_URL = 'https://wonder.cdc.gov/natality-expanded-current.html'

# CDC WONDER form field values for expanded natality (2016-Present).
_GEO_SELECTIONS = {
    'state': 'D149.V21-level1',  # State of Residence
    'county': 'D149.V21-level2',  # County of Residence
}
_YEAR_SELECTION = 'D149.V20'  # Year

# Group By level 3 (B_3) demographic breakdowns for active 2016+ StatVars.
_DEMOGRAPHIC_SLICES = {
    'total': '*None*',
    'age': 'D149.V39',  # Age of Mother 13
    'race': 'D149.V49',  # Mother's Single Race 15
    'education': 'D149.V5',  # Mother's Education
    'hispanic': 'D149.V43',  # Mother's Hispanic Origin
    'marital': 'D149.V27',  # Marital Status
    'nativity': 'D149.V48',  # Mother's Nativity
}

_OPTIONAL_MEASURES = [
    'CM_070',  # Average Age of Mother (years)
    'CM_080',  # Average OE Gestational Age (weeks)
    'CM_090',  # Average LMP Gestational Age (weeks)
    'CM_095',  # Average Birth Weight (grams)
    'CM_100',  # Average Pre-pregnancy BMI
    'CM_110',  # Average Number of Prenatal Visits
    'CM_120',  # Average Interval Since Last Live Birth (months)
    'CM_130',  # Average Interval Since Last Other Pregnancy Outcome (months)
]

# Historical GCS baseline covers 1995-2022; live demographic slices start at 2023.
_MIN_LIVE_DEMOGRAPHIC_YEAR = 2023

# Maximum years per CDC WONDER demographic export query. County demographic
# slices (notably Mother's Education, D149.V5) exceed CDC WONDER's per-query
# data limit (HTTP 400: "Your request returned too much data") when 3+ years
# are combined.
_MAX_YEARS_PER_QUERY = {
    'state': 5,
    'county': 1,
}

_DATE_DIR_RE = re.compile(r'/([0-9]{8})/[^/]+\.csv$')


def _atomic_copy_file(src_path: str, dest_path: str) -> int:
    """Copies a local file atomically to dest_path and returns its byte size."""
    os.makedirs(os.path.dirname(os.path.abspath(dest_path)), exist_ok=True)
    tmp_path = f'{dest_path}.tmp'
    try:
        shutil.copyfile(src_path, tmp_path)
        size = os.path.getsize(tmp_path)
        if size == 0:
            raise RuntimeError(
                f'Downloaded file is empty (0 bytes): {dest_path}')
        os.replace(tmp_path, dest_path)
        return size
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


def _chunk_years(years: Sequence[str], chunk_size: int) -> List[List[str]]:
    """Splits a list of years into consecutive chunks of at most chunk_size."""
    if chunk_size <= 0:
        raise ValueError(f'chunk_size must be positive, got {chunk_size}')
    years_list = list(years)
    return [
        years_list[i:i + chunk_size]
        for i in range(0, len(years_list), chunk_size)
    ]


def _extract_live_years(
        year_select, min_year: int = _MIN_LIVE_DEMOGRAPHIC_YEAR) -> List[str]:
    """Extracts and numerically sorts available years >= min_year from a Select."""
    return sorted(
        [
            val for opt in year_select.options
            for val in [opt.get_attribute('value')]
            if isinstance(val, str) and val.isdigit() and int(val) >= min_year
        ],
        key=int,
    )


def get_available_live_years(driver,
                             min_year: int = _MIN_LIVE_DEMOGRAPHIC_YEAR
                            ) -> List[str]:
    """Discovers available live years >= min_year from the CDC WONDER form."""
    logging.info('HTTP GET %s (discovering available years >= %d)',
                 _CDC_WONDER_NATALITY_URL, min_year)
    driver.get(_CDC_WONDER_NATALITY_URL)
    time.sleep(2)

    agree_buttons = driver.find_elements(By.NAME, 'action-I Agree')
    if agree_buttons:
        agree_buttons[0].click()
        time.sleep(3)

    year_filter = driver.find_elements(By.NAME, 'V_D149.V20')
    if not year_filter:
        raise PermanentDownloadError(
            f'Year selection listbox (V_D149.V20) not found on {_CDC_WONDER_NATALITY_URL}.'
        )

    year_select = Select(year_filter[0])
    avail_years = _extract_live_years(year_select, min_year=min_year)
    if not avail_years:
        raise PermanentDownloadError(
            f'No available years >= {min_year} found in CDC WONDER year '
            f'selector (V_D149.V20) at {_CDC_WONDER_NATALITY_URL}.')
    logging.info(
        'HTTP GET %s status=OK discovered available live years (>= %d): %s',
        _CDC_WONDER_NATALITY_URL, min_year, avail_years)
    return avail_years


def _check_for_wonder_error(driver, download_tmp_dir: str) -> Optional[str]:
    """Detects immediate CDC WONDER error pages so failed exports fail fast."""
    in_progress = [
        f for f in os.listdir(download_tmp_dir)
        if f.endswith('.crdownload') or f.endswith('.tmp')
    ]
    if in_progress:
        return None

    try:
        ready_state = driver.execute_script('return document.readyState')
        cur_url = driver.current_url
        title = driver.title
    except Exception:
        return None

    if ready_state != 'complete' or not isinstance(
            cur_url, str) or not isinstance(title, str):
        return None

    if ('datarequest' not in cur_url and 'chrome-error://' not in cur_url and
            title != 'WONDER Message'):
        return None

    try:
        body_text = driver.find_element(By.TAG_NAME, 'body').text
    except Exception:
        body_text = ''
    if not isinstance(body_text, str):
        body_text = ''

    if 'ERR_INVALID_RESPONSE' in body_text:
        return (
            'CDC WONDER returned an invalid download response '
            '(ERR_INVALID_RESPONSE; likely HTTP 400 / request returned too much data).'
        )
    if title == 'WONDER Message' or 'too much data' in body_text.lower():
        for line in body_text.splitlines():
            stripped = line.strip()
            if 'too much data' in stripped.lower():
                return f'CDC WONDER error: {stripped}'
        return 'CDC WONDER returned a WONDER Message error page instead of an export.'
    return None


def create_chrome_driver(download_dir: str, headless: bool = True):
    """Initializes and returns a configured Selenium Chrome WebDriver."""
    chrome_options = Options()
    if headless:
        chrome_options.add_argument('--headless=new')
    chrome_options.add_argument('--no-sandbox')
    chrome_options.add_argument('--disable-dev-shm-usage')
    chrome_options.add_argument('--disable-gpu')
    chrome_options.add_argument('--window-size=1920,1080')

    prefs = {
        'download.default_directory': download_dir,
        'download.prompt_for_download': False,
        'download.directory_upgrade': True,
        'safebrowsing.enabled': True,
    }
    chrome_options.add_experimental_option('prefs', prefs)
    try:
        driver = webdriver.Chrome(options=chrome_options)
    except Exception:
        service = Service(service_args=['--disable-build-check'])
        driver = webdriver.Chrome(options=chrome_options, service=service)
    try:
        driver.execute_cdp_cmd('Page.setDownloadBehavior', {
            'behavior': 'allow',
            'downloadPath': download_dir,
        })
    except Exception:
        driver.quit()
        raise
    return driver


def download_natality_dataset(
    driver,
    geo_level: str,
    download_tmp_dir: str,
    dest_path: str,
    timeout: int = 180,
    group_by_3: str = '*None*',
    years: Optional[Sequence[str]] = None,
) -> int:
    """Navigates to CDC WONDER, selects query options, and saves raw TSV export."""
    b1_val = _GEO_SELECTIONS[geo_level]
    req_params = (f'B_1={b1_val}, B_2={_YEAR_SELECTION}, B_3={group_by_3}, '
                  f'years={list(years) if years is not None else "*All*"}')
    logging.info('HTTP GET %s -> POST action-Send (%s)',
                 _CDC_WONDER_NATALITY_URL, req_params)
    driver.get(_CDC_WONDER_NATALITY_URL)
    time.sleep(2)

    # Accept Data Use Agreement if presented.
    agree_buttons = driver.find_elements(By.NAME, 'action-I Agree')
    if agree_buttons:
        agree_buttons[0].click()
        time.sleep(3)

    # Set Group By level 1 (State or County).
    b1_select = Select(driver.find_element(By.NAME, 'B_1'))
    b1_select.select_by_value(b1_val)
    time.sleep(1)

    # Set Group By level 2 (Year).
    b2_select = Select(driver.find_element(By.NAME, 'B_2'))
    b2_select.select_by_value(_YEAR_SELECTION)

    # Set Group By level 3 (Demographic variable or *None*).
    if group_by_3 and group_by_3 != '*None*':
        b3_elements = driver.find_elements(By.NAME, 'B_3')
        if not b3_elements:
            raise PermanentDownloadError(
                f'Group By level 3 listbox (B_3) not found at '
                f'{_CDC_WONDER_NATALITY_URL} ({req_params}).')
        b3_select = Select(b3_elements[0])
        b3_select.select_by_value(group_by_3)
        time.sleep(0.5)

    # Select years in Year listbox.
    year_filter = driver.find_elements(By.NAME, 'V_D149.V20')
    if not year_filter:
        raise PermanentDownloadError(
            f'Year selection listbox (V_D149.V20) not found at '
            f'{_CDC_WONDER_NATALITY_URL} ({req_params}).')
    year_select = Select(year_filter[0])
    try:
        year_select.deselect_all()
        selected_specific_years = False
        if group_by_3 and group_by_3 != '*None*':
            target_years = list(years) if years is not None else None
            if target_years is None:
                avail_years = _extract_live_years(year_select)
                max_years = _MAX_YEARS_PER_QUERY.get(geo_level, 1)
                target_years = (avail_years[-max_years:]
                                if avail_years else None)
            if target_years:
                for yr_val in target_years:
                    year_select.select_by_value(str(yr_val))
                selected_specific_years = True
        if not selected_specific_years:
            year_select.select_by_value('*All*')
    except Exception as exc:
        raise PermanentDownloadError(
            f'Failed to select years in V_D149.V20 at '
            f'{_CDC_WONDER_NATALITY_URL} ({req_params}): {exc}') from exc

    # Check all optional health and demographic measures.
    for measure_id in _OPTIONAL_MEASURES:
        try:
            chk = driver.find_element(By.ID, measure_id)
            if not chk.is_selected():
                driver.execute_script('arguments[0].click();', chk)
        except Exception as exc:
            raise PermanentDownloadError(
                f'Optional measure {measure_id} could not be checked at '
                f'{_CDC_WONDER_NATALITY_URL} ({req_params}): {exc}') from exc

    # Check Export Results.
    export_chk = driver.find_element(By.ID, 'export-option')
    if not export_chk.is_selected():
        driver.execute_script('arguments[0].click();', export_chk)

    # Clear previous downloads in temp folder.
    for fname in os.listdir(download_tmp_dir):
        os.remove(os.path.join(download_tmp_dir, fname))

    # Click Send to initiate export download.
    send_btn = driver.find_element(By.NAME, 'action-Send')
    driver.execute_script('arguments[0].click();', send_btn)

    # Wait for file to finish downloading.
    start_time = time.time()
    downloaded_file = None
    while time.time() - start_time < timeout:
        time.sleep(1)
        valid_candidates = [
            f for f in os.listdir(download_tmp_dir) if not f.startswith('.') and
            not f.endswith('.crdownload') and not f.endswith('.tmp')
        ]
        if valid_candidates:
            candidate_path = os.path.join(download_tmp_dir, valid_candidates[0])
            if os.path.exists(candidate_path) and os.path.getsize(
                    candidate_path) > 0:
                downloaded_file = candidate_path
                break
        if time.time() - start_time > 5:
            wonder_error = _check_for_wonder_error(driver, download_tmp_dir)
            if wonder_error:
                logging.error('POST %s (%s) status=FAILED error=%s',
                              _CDC_WONDER_NATALITY_URL, req_params,
                              wonder_error)
                err_msg = (
                    f'Failed to download {geo_level} ({req_params}) from '
                    f'{_CDC_WONDER_NATALITY_URL}: {wonder_error}')
                if ('too much data' in wonder_error.lower() or
                        'wonder message' in wonder_error.lower()):
                    raise PermanentDownloadError(err_msg)
                raise RuntimeError(err_msg)

    if not downloaded_file or not os.path.exists(downloaded_file):
        logging.error('POST %s (%s) status=TIMEOUT after %ss',
                      _CDC_WONDER_NATALITY_URL, req_params, timeout)
        raise TimeoutError(
            f'Failed to download {geo_level} ({req_params}) from '
            f'{_CDC_WONDER_NATALITY_URL} within {timeout} seconds.')

    byte_size = _atomic_copy_file(downloaded_file, dest_path)
    logging.info('POST %s (%s) status=OK bytes=%d dest=%s',
                 _CDC_WONDER_NATALITY_URL, req_params, byte_size, dest_path)
    return byte_size


def download_historical_baseline(
    historical_dir: str,
    gcs_base: str = _DEFAULT_HISTORICAL_GCS_BASE,
) -> int:
    """Downloads unmodified historical baseline CSVs (1995-2022) from GCS."""
    gcs_base_clean = gcs_base.rstrip('/')
    total_files = 0
    for level in ('states', 'county'):
        pattern = f'{gcs_base_clean}/{level}/*/*.csv'
        logging.info('GCS LIST %s', pattern)
        matched_uris = file_util.file_get_matching(pattern)
        dated_by_dir = {}
        for uri in matched_uris:
            match = _DATE_DIR_RE.search(uri)
            if match:
                dated_by_dir.setdefault(match.group(1), []).append(uri)

        if not dated_by_dir:
            raise RuntimeError(
                f'No dated historical baseline CSV snapshots found matching '
                f'{pattern}.')

        latest_date = sorted(dated_by_dir.keys())[-1]
        latest_uris = sorted(dated_by_dir[latest_date])
        level_dir = os.path.join(historical_dir, level)
        os.makedirs(level_dir, exist_ok=True)

        # Remove stale CSVs from prior snapshots in this directory.
        for existing in glob.glob(os.path.join(level_dir, '*.csv')):
            os.remove(existing)

        logging.info('Downloading %d historical %s baseline files from %s/%s/',
                     len(latest_uris), level, f'{gcs_base_clean}/{level}',
                     latest_date)
        for uri in latest_uris:
            dest_path = os.path.join(level_dir, os.path.basename(uri))
            tmp_path = f'{dest_path}.tmp'
            try:
                file_util.file_copy(uri, tmp_path)
                if not os.path.exists(tmp_path) or os.path.getsize(
                        tmp_path) == 0:
                    raise RuntimeError(
                        f'Copied historical baseline file is missing or empty: '
                        f'{uri} -> {dest_path}')
                os.replace(tmp_path, dest_path)
                byte_size = os.path.getsize(dest_path)
                logging.info('GCS GET %s status=OK bytes=%d dest=%s', uri,
                             byte_size, dest_path)
                total_files += 1
            except Exception as exc:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
                raise RuntimeError(
                    f'Failed to copy historical {level} baseline {uri} -> '
                    f'{dest_path}: {exc}') from exc

    return total_files


def _clear_stale_raw_exports(raw_dir: str) -> None:
    """Removes prior raw TSV exports so each run fetches fresh CDC WONDER data."""
    if not os.path.isdir(raw_dir):
        return
    for pattern in ('*_raw.tsv', '*.tmp'):
        for stale_path in glob.glob(os.path.join(raw_dir, pattern)):
            os.remove(stale_path)


def download_all(
    raw_dir: str,
    historical_dir: str,
    gcs_base: str = _DEFAULT_HISTORICAL_GCS_BASE,
    headless: bool = True,
    timeout: int = 180,
    max_retries: int = 3,
) -> None:
    """Downloads unmodified historical baselines and live CDC WONDER TSVs."""
    os.makedirs(raw_dir, exist_ok=True)
    os.makedirs(historical_dir, exist_ok=True)

    # 1. Download unmodified historical baseline CSVs (1995-2022) from GCS.
    hist_count = download_historical_baseline(historical_dir, gcs_base=gcs_base)
    logging.info('Downloaded %d historical baseline files to %s.', hist_count,
                 historical_dir)

    # 2. Clear prior raw TSVs so each run downloads fresh data from CDC WONDER,
    # while retries within this run skip slices already downloaded in this run.
    _clear_stale_raw_exports(raw_dir)

    # 3. Download live state and county TSVs (un-sliced + 6 demographic slices).
    live_years: Optional[List[str]] = None
    for geo_level in ('state', 'county'):
        success = False
        last_error: Optional[Exception] = None
        chunk_size = _MAX_YEARS_PER_QUERY.get(geo_level, 1)
        for attempt in range(1, max_retries + 1):
            with tempfile.TemporaryDirectory() as tmp_download_dir:
                driver = None
                try:
                    logging.info(
                        'Downloading %s natality datasets (attempt %d/%d)...',
                        geo_level, attempt, max_retries)
                    driver = create_chrome_driver(tmp_download_dir,
                                                  headless=headless)
                    if live_years is None:
                        live_years = get_available_live_years(driver)
                    year_chunks = _chunk_years(live_years, chunk_size)
                    for slice_name, b3_val in _DEMOGRAPHIC_SLICES.items():
                        if slice_name == 'total':
                            dest_path = os.path.join(raw_dir,
                                                     f'{geo_level}_raw.tsv')
                            if os.path.exists(dest_path) and os.path.getsize(
                                    dest_path) > 0:
                                continue
                            download_natality_dataset(
                                driver,
                                geo_level,
                                tmp_download_dir,
                                dest_path,
                                timeout=timeout,
                            )
                        else:
                            for year_chunk in year_chunks:
                                year_tag = (year_chunk[0]
                                            if len(year_chunk) == 1 else
                                            f'{year_chunk[0]}_{year_chunk[-1]}')
                                dest_filename = (
                                    f'{geo_level}_{slice_name}_{year_tag}_raw.tsv'
                                )
                                dest_path = os.path.join(raw_dir, dest_filename)
                                if os.path.exists(
                                        dest_path) and os.path.getsize(
                                            dest_path) > 0:
                                    continue
                                download_natality_dataset(
                                    driver,
                                    geo_level,
                                    tmp_download_dir,
                                    dest_path,
                                    timeout=timeout,
                                    group_by_3=b3_val,
                                    years=year_chunk,
                                )
                    success = True
                    break
                except PermanentDownloadError:
                    raise
                except Exception as exc:
                    logging.warning('Attempt %d/%d failed for %s: %s', attempt,
                                    max_retries, geo_level, exc)
                    last_error = exc
                    if attempt < max_retries:
                        backoff_delay = 5 * (2**(attempt - 1))
                        logging.info('Retrying %s in %d seconds...', geo_level,
                                     backoff_delay)
                        time.sleep(backoff_delay)
                finally:
                    if driver is not None:
                        driver.quit()

        if not success:
            raise RuntimeError(
                f'Could not download {geo_level} CDC WONDER dataset from '
                f'{_CDC_WONDER_NATALITY_URL} after {max_retries} attempts: '
                f'{last_error}') from last_error


def main(argv: Sequence[str]) -> None:
    del argv
    log_util.configure_logging(enable_cloud_logging=True)
    log_util.install_redacting_filter()
    raw_dir = os.path.abspath(_FLAGS.raw_dir)
    historical_dir = os.path.abspath(_FLAGS.historical_dir)
    log_util.log_struct(
        'INFO',
        'Starting CDC Wonder Natality download',
        {
            'import_name': 'CDCWonderNatality',
            'stage': 'download',
            'raw_dir': raw_dir,
            'historical_dir': historical_dir,
        },
    )
    download_all(
        raw_dir=raw_dir,
        historical_dir=historical_dir,
        gcs_base=_FLAGS.historical_gcs_base,
        headless=_FLAGS.headless,
        timeout=_FLAGS.timeout_seconds,
        max_retries=_FLAGS.max_retries,
    )
    log_util.log_struct(
        'INFO',
        'CDC Wonder Natality download completed successfully',
        {
            'import_name': 'CDCWonderNatality',
            'stage': 'download',
            'status': 'ok',
        },
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
