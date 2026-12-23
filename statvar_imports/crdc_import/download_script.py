# Copyright 2025 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the 'License');
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#             https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an 'AS IS' BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Downloads and prepares CRDC Chronic Absenteeism, Offenses, and Restraint/Seclusion data.

Iterates through published CRDC school-year archives plus future release years,
downloads and extracts each ZIP, filters out non-school/metadata files, inserts
the end-year 'year' column into each CSV/XLSX table, and publishes matched
category files atomically into 'input_files/<category>/'.
"""

import datetime
import os
import re
import shutil
import sys
import tempfile
import time

from absl import app
from absl import logging
import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

_SCRIPT_PATH = os.path.dirname(os.path.abspath(__file__))
_UTIL_PATH = os.path.abspath(os.path.join(_SCRIPT_PATH, '../../util'))
if _UTIL_PATH not in sys.path:
    sys.path.append(_UTIL_PATH)

from download_util_script import download_file
import log_util

_BASE_URL = (
    'https://civilrightsdata.ed.gov/assets/ocr/docs/{year_range}-crdc-data.zip')
_OUTPUT_DIRECTORY = os.path.join(_SCRIPT_PATH, 'input_files')

# Published CRDC survey start years relevant to chronic absenteeism, offenses,
# and restraint/seclusion (2015-16 had no standalone tables for these categories;
# 2018-19 was skipped due to COVID-19 and delayed to 2020-21; 2021-22 resumed
# the odd-start-year biennial schedule).
_REQUIRED_SURVEY_START_YEARS = (2009, 2011, 2013, 2017, 2020, 2021, 2023)
_MAX_DOWNLOAD_ATTEMPTS = 3
_RETRY_INITIAL_DELAY_SECS = 5
_PERMANENT_HTTP_ERROR_CODES = frozenset({401, 403, 404, 410})

_LEA_TOKEN_RE = re.compile(r'(^|[^a-z0-9])leas?([^a-z0-9]|$)')
_IGNORED_FILENAME_TOKENS = ('layout', 'readme', 'codebook', 'dictionary')


def get_survey_start_years(current_year: int | None = None) -> list[int]:
    """Returns sorted CRDC survey start years (published baseline + 2024+)."""
    if current_year is None:
        current_year = datetime.datetime.now(datetime.timezone.utc).year
    future_years = range(2024, max(2024, current_year + 1))
    return sorted(set(_REQUIRED_SURVEY_START_YEARS).union(future_years))


def create_http_session() -> requests.Session:
    """Creates a shared HTTP session with bounded retries for probes/downloads."""
    session = requests.Session()
    retry_strategy = Retry(
        total=3,
        backoff_factor=2,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset({'HEAD', 'GET'}),
    )
    adapter = HTTPAdapter(max_retries=retry_strategy)
    session.mount('https://', adapter)
    session.mount('http://', adapter)
    return session


def _probe_optional_archive_available(
    url: str,
    session: requests.Session,
) -> bool | None:
    """Probes whether an optional future CRDC archive exists as a non-HTML file.

    Returns:
        True if the server confirms a non-HTML archive is available,
        False if 404/410 or HTML/XML soft-404 (not yet published),
        None if HEAD was inconclusive.
    """
    logging.info('Probing availability via HEAD request: %s', url)
    try:
        resp = session.head(url, allow_redirects=True, timeout=15)
    except requests.exceptions.RequestException as exc:
        logging.warning('HEAD probe inconclusive for %s: %s', url, exc)
        log_util.log_struct(
            'WARNING',
            'CRDC archive probe failed',
            {
                'method': 'HEAD',
                'url': url,
                'outcome': 'inconclusive',
                'error': str(exc),
            },
        )
        return None

    content_type = resp.headers.get('Content-Type', '').lower()
    logging.info(
        'HEAD %s -> status=%s, Content-Type=%s',
        url,
        resp.status_code,
        content_type or 'unknown',
    )
    log_util.log_struct(
        'INFO',
        'CRDC archive probe response',
        {
            'method': 'HEAD',
            'url': url,
            'status_code': resp.status_code,
            'content_type': content_type or 'unknown',
        },
    )
    if resp.status_code in (404, 410):
        return False

    if 200 <= resp.status_code < 300 and ('text/html' in content_type or
                                          'application/xml' in content_type):
        logging.info(
            'Archive not yet published (soft-404 Content-Type=%s): %s',
            content_type,
            url,
        )
        return False

    if 200 <= resp.status_code < 300:
        try:
            content_len = int(resp.headers.get('Content-Length', '0'))
        except ValueError:
            content_len = 0
        if 'zip' in content_type or content_len >= 1_000_000:
            return True

    return None


def _check_permanent_http_error(url: str,
                                session: requests.Session) -> int | None:
    """Returns a permanent HTTP 4xx status code if HEAD observes one, else None."""
    try:
        resp = session.head(url, allow_redirects=True, timeout=15)
    except requests.exceptions.RequestException:
        return None
    status_code = getattr(resp, 'status_code', None)
    if isinstance(status_code,
                  int) and status_code in _PERMANENT_HTTP_ERROR_CODES:
        return status_code
    return None


def download_year_archive(
    year_range: str,
    url: str,
    temp_output_dir: str,
    is_required: bool,
    session: requests.Session,
    sleep_fn=time.sleep,
) -> bool:
    """Downloads and extracts one CRDC year archive with bounded retries."""
    confirmed_available = is_required
    if not is_required:
        probe = _probe_optional_archive_available(url, session)
        if probe is False:
            return False
        if probe is True:
            confirmed_available = True

    max_attempts = _MAX_DOWNLOAD_ATTEMPTS if confirmed_available else 1
    for attempt in range(1, max_attempts + 1):
        if os.path.exists(temp_output_dir):
            shutil.rmtree(temp_output_dir)
        os.makedirs(temp_output_dir, exist_ok=True)

        logging.info(
            'Downloading CRDC archive for %s (attempt %d/%d): GET %s',
            year_range,
            attempt,
            max_attempts,
            url,
        )
        # Pass tries=1 so download_file delegates HTTP status retries cleanly to
        # session's urllib3.Retry adapter without stacking inner/outer retries.
        success = download_file(
            url=url,
            output_folder=temp_output_dir,
            unzip=True,
            tries=1,
            delay=0,
            backoff=1,
            session=session,
        )
        if success:
            logging.info(
                'GET %s succeeded for %s on attempt %d/%d.',
                url,
                year_range,
                attempt,
                max_attempts,
            )
            log_util.log_struct(
                'INFO',
                'CRDC archive downloaded',
                {
                    'method': 'GET',
                    'year_range': year_range,
                    'url': url,
                    'attempt': attempt,
                    'outcome': 'success',
                },
            )
            return True

        logging.warning(
            'GET %s failed for %s on attempt %d/%d.',
            url,
            year_range,
            attempt,
            max_attempts,
        )
        shutil.rmtree(temp_output_dir, ignore_errors=True)
        if confirmed_available:
            permanent_status = _check_permanent_http_error(url, session)
            if permanent_status is not None:
                log_util.log_struct(
                    'ERROR',
                    'CRDC archive permanent HTTP error',
                    {
                        'method': 'GET',
                        'year_range': year_range,
                        'url': url,
                        'attempt': attempt,
                        'status_code': permanent_status,
                        'outcome': 'permanent_error',
                    },
                )
                raise RuntimeError(
                    f'Permanent HTTP {permanent_status} fetching CRDC archive '
                    f"for {year_range} from '{url}'.")

        log_util.log_struct(
            'WARNING',
            'CRDC archive attempt failed',
            {
                'method': 'GET',
                'year_range': year_range,
                'url': url,
                'attempt': attempt,
                'outcome': 'retry' if attempt < max_attempts else 'exhausted',
            },
        )
        if attempt < max_attempts:
            delay_secs = _RETRY_INITIAL_DELAY_SECS * (2**(attempt - 1))
            sleep_fn(delay_secs)

    if confirmed_available:
        raise RuntimeError(
            f'Failed to download and extract CRDC archive for {year_range} '
            f"from '{url}' after {max_attempts} attempt(s).")

    logging.info(
        'Optional future CRDC archive %s is not available yet (%s).',
        year_range,
        url,
    )
    return False


def _is_ignored_directory(dir_name: str) -> bool:
    """Returns True if a directory inside an extracted ZIP should be pruned."""
    if dir_name == '__MACOSX' or dir_name.startswith('.'):
        return True
    return bool(_LEA_TOKEN_RE.search(dir_name.lower()))


def _classify_category(base_name: str) -> str | None:
    """Maps an input file basename to its CRDC category directory name."""
    lower = base_name.lower()
    if 'chronic' in lower:
        return 'chronic_absenteeism'
    if 'offenses' in lower:
        return 'offenses'
    if 'restraint' in lower or 'seclusion' in lower:
        return 'restraint_and_seclusion'
    return None


def discover_category_files(temp_output_dir: str) -> list[tuple[str, str]]:
    """Deterministically finds school-level CRDC files for enabled categories."""
    matched: list[tuple[str, str]] = []
    for root, dirs, files in os.walk(temp_output_dir, topdown=True):
        dirs[:] = sorted(d for d in dirs if not _is_ignored_directory(d))
        for filename in sorted(files):
            if filename.startswith('.') or filename.startswith('~$'):
                continue
            base, extension = os.path.splitext(filename)
            ext_lower = extension.lower()
            if ext_lower not in ('.csv', '.xlsx'):
                continue
            lower_name = filename.lower()
            if _LEA_TOKEN_RE.search(lower_name):
                continue
            if any(tok in lower_name for tok in _IGNORED_FILENAME_TOKENS):
                continue

            category = _classify_category(base)
            if category:
                matched.append((category, os.path.join(root, filename)))

    matched.sort(key=lambda item: (
        item[0],
        os.path.relpath(item[1], temp_output_dir).replace('\\', '/'),
    ))
    return matched


def _read_csv_with_fallback(filepath: str) -> pd.DataFrame:
    """Reads a CSV as strings using utf-8-sig with latin-1 fallback."""
    for encoding in ('utf-8-sig', 'latin-1'):
        try:
            return pd.read_csv(
                filepath,
                encoding=encoding,
                low_memory=False,
                dtype=str,
                keep_default_na=False,
            )
        except UnicodeDecodeError:
            continue
    raise ValueError(f'Unable to decode CSV file: {filepath}')


# Preprocessing rationale ([rule-svp-no-preprocess]): raw CRDC school tables omit
# the survey year column (present only in the ZIP archive URL/name), and
# stat_var_processor cannot derive observationDate from the source archive URL or
# fall back across utf-8-sig and latin-1 CSV encodings. Injecting 'year' here
# also preserves the existing manifest.json input_files/<category> contract.
def add_year_column(filepath: str, year: int) -> None:
    """Adds a 'year' column atomically to the given CSV or XLSX file."""
    base, extension = os.path.splitext(filepath)
    ext_lower = extension.lower()
    tmp_filepath = f'{base}.tmp{ext_lower}'
    try:
        if ext_lower == '.csv':
            df = _read_csv_with_fallback(filepath)
            if df.empty:
                raise ValueError(f'CSV file is empty: {filepath}')
            df['year'] = str(year)
            df.to_csv(tmp_filepath, index=False, encoding='utf-8')
        elif ext_lower == '.xlsx':
            df = pd.read_excel(
                filepath,
                dtype=str,
                keep_default_na=False,
                engine='openpyxl',
            )
            if df.empty:
                raise ValueError(f'XLSX file is empty: {filepath}')
            df['year'] = str(year)
            df.to_excel(tmp_filepath, index=False, engine='openpyxl')
        else:
            raise ValueError(
                f'Unsupported file extension for year column: {filepath}')

        os.replace(tmp_filepath, filepath)
        logging.info(
            "Added 'year' column (%s) to %s",
            year,
            os.path.basename(filepath),
        )
    except Exception:
        if os.path.exists(tmp_filepath):
            os.remove(tmp_filepath)
        raise


def _build_unique_destination(
    category_dir: str,
    temp_output_dir: str,
    item_path: str,
    year_range: str,
) -> str:
    """Builds a collision-safe output path inside category_dir."""
    filename = os.path.basename(item_path)
    base, extension = os.path.splitext(filename)
    clean_base = re.sub(r'[^a-zA-Z0-9]+', '_', base).strip('_').lower()
    ext_lower = extension.lower()
    candidate = os.path.join(category_dir,
                             f'crdc_{year_range}_{clean_base}{ext_lower}')
    if not os.path.exists(candidate):
        return candidate

    rel_dir = os.path.relpath(os.path.dirname(item_path), temp_output_dir)
    clean_rel_dir = re.sub(r'[^a-zA-Z0-9]+', '_', rel_dir).strip('_').lower()
    if clean_rel_dir:
        disambiguated = os.path.join(
            category_dir,
            f'crdc_{year_range}_{clean_rel_dir}_{clean_base}{ext_lower}',
        )
        if not os.path.exists(disambiguated):
            return disambiguated

    raise RuntimeError(
        f"Duplicate destination filename collision for '{item_path}' at "
        f"'{candidate}'.")


def _swap_staging_to_output(staging_dir: str, output_directory: str) -> None:
    """Atomically replaces output_directory with completed staging_dir."""
    abs_output_dir = os.path.abspath(output_directory)
    parent_dir = os.path.dirname(abs_output_dir)
    backup_dir: str | None = None
    try:
        if os.path.exists(abs_output_dir):
            backup_dir = tempfile.mkdtemp(
                dir=parent_dir,
                prefix=f'.{os.path.basename(abs_output_dir)}.backup_',
            )
            os.rmdir(backup_dir)
            os.replace(abs_output_dir, backup_dir)
        os.replace(staging_dir, abs_output_dir)
    except Exception:
        if backup_dir and os.path.exists(
                backup_dir) and not os.path.exists(abs_output_dir):
            os.replace(backup_dir, abs_output_dir)
        raise
    finally:
        if backup_dir and os.path.exists(backup_dir):
            shutil.rmtree(backup_dir, ignore_errors=True)


def run_download(
    output_directory: str = _OUTPUT_DIRECTORY,
    current_year: int | None = None,
) -> list[str]:
    """Downloads, extracts, filters, and adds 'year' atomically via staging."""
    abs_output_dir = os.path.abspath(output_directory)
    parent_dir = os.path.dirname(abs_output_dir)
    os.makedirs(parent_dir, exist_ok=True)
    staging_dir = tempfile.mkdtemp(
        dir=parent_dir,
        prefix=f'.{os.path.basename(abs_output_dir)}.staging_',
    )
    logging.info("Staging directory '%s' prepared.", staging_dir)

    years_to_try = get_survey_start_years(current_year=current_year)
    required_set = set(_REQUIRED_SURVEY_START_YEARS)
    staged_rel_paths: list[str] = []

    try:
        with create_http_session() as session:
            for year in years_to_try:
                year_range = f'{year}-{str(year + 1)[-2:]}'
                is_required = year in required_set
                url = _BASE_URL.format(year_range=year_range)
                temp_output_dir = os.path.join(staging_dir,
                                               f'temp_{year_range}')

                downloaded = download_year_archive(
                    year_range=year_range,
                    url=url,
                    temp_output_dir=temp_output_dir,
                    is_required=is_required,
                    session=session,
                )
                if not downloaded:
                    continue

                try:
                    matched = discover_category_files(temp_output_dir)
                    if not matched:
                        raise RuntimeError(
                            f'Zero CRDC category files matched for downloaded '
                            f"release {year_range} in '{temp_output_dir}'.")

                    end_year = year + 1
                    for category, item_path in matched:
                        add_year_column(item_path, end_year)
                        category_dir = os.path.join(staging_dir, category)
                        os.makedirs(category_dir, exist_ok=True)
                        new_filepath = _build_unique_destination(
                            category_dir=category_dir,
                            temp_output_dir=temp_output_dir,
                            item_path=item_path,
                            year_range=year_range,
                        )
                        logging.info("Moving '%s' to '%s'", item_path,
                                     new_filepath)
                        shutil.move(item_path, new_filepath)
                        staged_rel_paths.append(
                            os.path.relpath(new_filepath, staging_dir))
                finally:
                    logging.info('Removing temporary directory: %s',
                                 temp_output_dir)
                    shutil.rmtree(temp_output_dir, ignore_errors=True)

        _swap_staging_to_output(staging_dir, output_directory)
    finally:
        if os.path.exists(staging_dir):
            shutil.rmtree(staging_dir, ignore_errors=True)

    written_files = [
        os.path.join(output_directory, rel) for rel in staged_rel_paths
    ]
    logging.info('Script finished. Wrote %d file(s).', len(written_files))
    return written_files


def main(_):
    log_util.configure_logging(enable_cloud_logging=True)
    logging.set_verbosity(logging.INFO)
    run_download()


if __name__ == '__main__':
    app.run(main)
