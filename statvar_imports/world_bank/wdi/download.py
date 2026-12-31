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
"""Downloads raw World Bank WDI per-country CSV (and Excel fallback) files.

For each ISO 3166 alpha-3 code in WorldBankCountries.csv, fetches the World Bank
bulk CSV ZIP archive and extracts the raw `_DS2_` WDI CSV file unchanged into
`<output_dir>/csv/`. When the CSV ZIP lacks an `API_*_DS2_*.csv` file or
contains no numeric observations, falls back to the World Bank Excel endpoint
and saves the raw `.xls`/`.xlsx` workbook unchanged into `<output_dir>/xls/`.
"""

from collections.abc import Mapping
import csv
import io
import math
import os
import re
import sys
import tempfile
import zipfile

from absl import app
from absl import flags
from absl import logging
import pandas as pd
import requests
from retry.api import retry_call

_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_MODULE_DIR, '..', '..', '..'))
if _REPO_ROOT not in sys.path:
    sys.path.append(_REPO_ROOT)

from util import log_util

_FLAGS = flags.FLAGS

# Keep http:// unchanged from the legacy WDI import per Stage 1 URL rule.
_CSV_URL_TEMPLATE = (
    'http://api.worldbank.org/v2/en/country/{iso3}?downloadformat=csv')
_EXCEL_URL_TEMPLATE = (
    'http://api.worldbank.org/v2/en/country/{iso3}?downloadformat=excel')
_CSV_SKIP_ROWS = 4
_EXCEL_SKIP_ROWS = 3
_EXCEL_SHEET_NAME = 'Data'
_METADATA_COLUMNS = frozenset({
    'Country Name',
    'Country Code',
    'Indicator Name',
    'Indicator Code',
})
_FILENAME_RE = re.compile(r'filename="?([^";\r\n]+)"?', re.IGNORECASE)


def _define_flags() -> None:
    """Defines command-line flags for the WDI download script."""
    flags.DEFINE_string(
        'output_dir',
        os.path.join(_MODULE_DIR, 'artifacts', 'WorldDevelopmentIndicators',
                     'input_files'),
        'Directory where raw extracted csv/ and xls/ files are written.')
    flags.DEFINE_string(
        'countries_csv', os.path.join(_MODULE_DIR, 'WorldBankCountries.csv'),
        'Path to CSV listing ISO3166Alpha3 country codes to download.')
    flags.DEFINE_string(
        'pv_map', os.path.join(_MODULE_DIR, 'wdi_pvmap.csv'),
        'Path to WDI PV map CSV used to verify configured indicators exist.')
    flags.DEFINE_integer(
        'request_timeout', 60,
        'HTTP request timeout in seconds for each World Bank API call.')
    flags.DEFINE_integer(
        'max_retries', 3,
        'Maximum retry attempts for transient HTTP or network errors.')
    flags.DEFINE_float('retry_delay', 20.0,
                       'Initial retry delay in seconds for transient errors.')
    flags.DEFINE_float('retry_backoff', 1.5,
                       'Exponential backoff multiplier between retries.')
    flags.DEFINE_string(
        'countries', '',
        'Optional comma-separated subset of ISO3166Alpha3 codes to download.')


def load_country_codes(countries_csv: str, subset_csv: str = '') -> list[str]:
    """Loads ISO 3166 alpha-3 codes from WorldBankCountries.csv."""
    if subset_csv:
        codes = [c.strip() for c in subset_csv.split(',') if c.strip()]
        if not codes:
            raise ValueError('No valid country codes in --countries flag.')
        return codes

    codes: list[str] = []
    with open(countries_csv, mode='r', encoding='utf-8-sig', newline='') as f:
        reader = csv.DictReader(f)
        for row in reader:
            code = (row.get('ISO3166Alpha3') or '').strip()
            if code:
                codes.append(code)
    if not codes:
        raise ValueError(f'No ISO3166Alpha3 codes found in {countries_csv}.')
    return codes


def load_configured_indicators(pv_map_path: str) -> set[str]:
    """Loads configured WDI IndicatorCode keys from the PV map CSV."""
    indicators: set[str] = set()
    with open(pv_map_path, mode='r', encoding='utf-8-sig', newline='') as f:
        reader = csv.reader(f)
        for row in reader:
            if not row:
                continue
            key = row[0].strip()
            if not key or key.startswith('#'):
                continue
            # Configured indicator rows explicitly set KeepIndicator=1.
            pairs = list(zip(row[1::2], row[2::2]))
            if any(p.strip() == 'KeepIndicator' and v.strip() == '1'
                   for p, v in pairs):
                if ':' in key:
                    _, key = key.split(':', 1)
                indicators.add(key.strip())
    if not indicators:
        raise ValueError(
            f'No configured WDI indicators (KeepIndicator=1) found in '
            f'{pv_map_path}.')
    return indicators


def _is_numeric(value: object) -> bool:
    """Returns True if value parses as a finite float."""
    if value is None:
        return False
    text = str(value).strip()
    if not text:
        return False
    try:
        num = float(text)
    except ValueError:
        return False
    return math.isfinite(num)


def _is_wdi_csv_member(member_name: str) -> bool:
    """Returns True if a ZIP member is a WDI (_DS2_) CSV file."""
    base = os.path.basename(member_name.replace('\\', '/'))
    return (base.startswith('API_') and '_DS2_' in base and
            base.lower().endswith('.csv'))


def _sanitize_csv_filename(member_name: str, fallback_name: str) -> str:
    """Normalizes a WDI CSV member basename to match run.sh's glob."""
    candidate = os.path.basename(member_name.replace('\\', '/')).strip()
    if (not candidate or candidate in ('.', '..') or ',' in candidate or
            not candidate.startswith('API_') or '_DS2_' not in candidate):
        return fallback_name
    stem, ext = os.path.splitext(candidate)
    if not stem or ext.lower() != '.csv':
        return fallback_name
    return f'{stem}.csv'


def _inspect_csv_bytes(raw_bytes: bytes,
                       configured_indicators: set[str]) -> tuple[int, set[str]]:
    """Counts finite numeric observations and matched indicators in CSV."""
    text = raw_bytes.decode('utf-8-sig')
    reader = csv.reader(io.StringIO(text))
    for _ in range(_CSV_SKIP_ROWS):
        next(reader, None)
    header = next(reader, None)
    if not header:
        return 0, set()

    header_stripped = [col.strip() for col in header]
    if 'Indicator Code' not in header_stripped:
        return 0, set()
    indicator_idx = header_stripped.index('Indicator Code')
    value_indices = [
        i for i, col in enumerate(header_stripped)
        if col and col not in _METADATA_COLUMNS
    ]
    if not value_indices:
        return 0, set()

    numeric_obs = 0
    matched_indicators: set[str] = set()
    for row in reader:
        if len(row) <= indicator_idx:
            continue
        indicator_code = row[indicator_idx].strip()
        row_has_numeric = False
        for col_idx in value_indices:
            if col_idx < len(row) and _is_numeric(row[col_idx]):
                numeric_obs += 1
                row_has_numeric = True
        if row_has_numeric and indicator_code in configured_indicators:
            matched_indicators.add(indicator_code)
    return numeric_obs, matched_indicators


def _inspect_excel_bytes(
        raw_bytes: bytes,
        configured_indicators: set[str]) -> tuple[int, set[str]]:
    """Counts finite numeric observations and matched indicators in XLS/XLSX."""
    df = pd.read_excel(io.BytesIO(raw_bytes),
                       sheet_name=_EXCEL_SHEET_NAME,
                       skiprows=_EXCEL_SKIP_ROWS)
    if df is None or df.empty or 'Indicator Code' not in df.columns:
        return 0, set()

    value_cols = [
        c for c in df.columns if str(c).strip() not in _METADATA_COLUMNS
    ]
    if not value_cols:
        return 0, set()

    numeric_df = df[value_cols].apply(pd.to_numeric, errors='coerce')
    finite_mask = numeric_df.notna() & ~numeric_df.isin([math.inf, -math.inf])
    row_counts = finite_mask.sum(axis=1)
    total_numeric = int(row_counts.sum())
    if total_numeric == 0:
        return 0, set()

    matched_mask = (row_counts > 0) & (df['Indicator Code'].astype(
        str).str.strip().isin(configured_indicators))
    matched_indicators = set(df.loc[matched_mask,
                                    'Indicator Code'].astype(str).str.strip())
    return total_numeric, matched_indicators


def _extract_content_disposition_filename(headers: object,
                                          fallback_name: str) -> str:
    """Extracts a sanitized .xls/.xlsx basename from Content-Disposition."""
    content_disposition = ''
    if isinstance(headers, Mapping):
        content_disposition = str(
            headers.get('Content-Disposition') or
            headers.get('content-disposition') or '')
    match = _FILENAME_RE.search(content_disposition)
    if match:
        candidate = os.path.basename(match.group(1).strip().replace(
            '\\', '/')).strip()
        if candidate and candidate not in ('.', '..') and ',' not in candidate:
            stem, ext = os.path.splitext(candidate)
            if stem and ext.lower() in ('.xls', '.xlsx'):
                return f'{stem}{ext.lower()}'
    return fallback_name


def _write_bytes_atomically(dest_path: str, content: bytes) -> None:
    """Writes bytes to dest_path via a same-directory temp file and os.replace."""
    dest_dir = os.path.dirname(dest_path)
    os.makedirs(dest_dir, exist_ok=True)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(mode='wb',
                                         dir=dest_dir,
                                         prefix='.tmp_',
                                         delete=False) as tmp_file:
            tmp_path = tmp_file.name
            tmp_file.write(content)
            tmp_file.flush()
            os.fsync(tmp_file.fileno())
        os.replace(tmp_path, dest_path)
        tmp_path = None
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.remove(tmp_path)


def _fetch_url_once(session: requests.Session, url: str,
                    timeout: int) -> requests.Response:
    """Issues one GET request, logging URL/status and classifying errors."""
    try:
        response = session.get(url, timeout=timeout)
    except requests.RequestException as exc:
        log_util.log_struct(
            'WARNING',
            f'World Bank API GET {url} failed with network error: {exc}',
            {
                'http_method': 'GET',
                'url': url,
                'http_status': None,
                'success': False,
                'error': str(exc),
            },
        )
        raise

    status_code = response.status_code
    is_success = status_code == 200
    log_util.log_struct(
        'INFO' if is_success else 'WARNING',
        f'World Bank API GET {url} returned HTTP {status_code}',
        {
            'http_method': 'GET',
            'url': url,
            'http_status': status_code,
            'success': is_success,
        },
    )
    if status_code in (408, 429) or status_code >= 500:
        # Transient timeout/rate-limit/server error: raise HTTPError to retry.
        response.raise_for_status()
    if status_code != 200:
        # Permanent 4xx client error: fail immediately without retrying.
        raise RuntimeError(
            f'Permanent HTTP error fetching {url}: HTTP {status_code}')
    return response


def _fetch_url_with_retry(session: requests.Session, url: str, timeout: int,
                          max_retries: int, retry_delay: float,
                          retry_backoff: float) -> requests.Response:
    """Fetches a URL, retrying only transient network/408/429/5xx failures."""
    return retry_call(
        _fetch_url_once,
        fargs=[session, url, timeout],
        exceptions=(requests.RequestException,),
        tries=max_retries,
        delay=retry_delay,
        backoff=retry_backoff,
    )


def download_country(
    session: requests.Session,
    iso3166alpha3: str,
    output_dir: str,
    configured_indicators: set[str],
    timeout: int = 60,
    max_retries: int = 3,
    retry_delay: float = 20.0,
    retry_backoff: float = 1.5,
) -> tuple[str, str]:
    """Downloads and saves the raw WDI CSV or Excel fallback for one country.

    Args:
        session: Reusable requests.Session.
        iso3166alpha3: ISO 3166 alpha-3 code (e.g., 'AFG').
        output_dir: Root directory where `csv/` and `xls/` folders are written.
        configured_indicators: Set of IndicatorCodes expected in WDI.
        timeout: Per-request timeout in seconds.
        max_retries: Number of retry attempts for transient failures.
        retry_delay: Initial backoff delay in seconds.
        retry_backoff: Backoff multiplier.

    Returns:
        Tuple of (format_used, saved_file_path) where format_used is 'csv' or
        'xls'.

    Raises:
        RuntimeError: On HTTP failure, invalid/non-WDI payload, zero numeric
            observations, or zero matched configured indicators.
    """
    csv_url = _CSV_URL_TEMPLATE.format(iso3=iso3166alpha3)
    try:
        csv_resp = _fetch_url_with_retry(session, csv_url, timeout, max_retries,
                                         retry_delay, retry_backoff)
    except Exception as exc:
        raise RuntimeError(
            f'Failed to retrieve CSV ZIP for {iso3166alpha3} from {csv_url}: '
            f'{exc}') from exc

    try:
        with zipfile.ZipFile(io.BytesIO(csv_resp.content)) as myzipfile:
            zip_members = myzipfile.namelist()
            # Require API_*_DS2_*.csv (World Development Indicators); World
            # Bank's CSV endpoint occasionally serves non-WDI archives (e.g.,
            # _DS6_ Debt Statistics), which must fall back to Excel.
            file_to_open = next(
                (f for f in zip_members if _is_wdi_csv_member(f)), None)
            raw_csv_bytes = (myzipfile.read(file_to_open)
                             if file_to_open else b'')
    except zipfile.BadZipFile as exc:
        snippet = csv_resp.content[:200].decode('utf-8', errors='replace')
        raise RuntimeError(
            f'Invalid ZIP response for {iso3166alpha3} from {csv_url} '
            f'(HTTP {csv_resp.status_code}, body_snippet={snippet!r})') from exc

    if file_to_open and raw_csv_bytes:
        try:
            numeric_obs, matched = _inspect_csv_bytes(raw_csv_bytes,
                                                      configured_indicators)
        except (UnicodeDecodeError, csv.Error) as exc:
            snippet = raw_csv_bytes[:200].decode('utf-8', errors='replace')
            raise RuntimeError(
                f'Invalid CSV payload {file_to_open} for {iso3166alpha3} from '
                f'{csv_url} (HTTP {csv_resp.status_code}, '
                f'body_snippet={snippet!r}): {exc}') from exc
        if numeric_obs > 0:
            if not matched:
                raise RuntimeError(
                    f'No configured WDI indicators found for country '
                    f'{iso3166alpha3} in {file_to_open} from {csv_url} '
                    f'(matched 0 of {len(configured_indicators)} configured '
                    f'indicators)')
            dest_name = _sanitize_csv_filename(
                file_to_open, f'API_{iso3166alpha3}_DS2_en_csv_v2.csv')
            dest_path = os.path.join(output_dir, 'csv', dest_name)
            _write_bytes_atomically(dest_path, raw_csv_bytes)
            return 'csv', dest_path

    # Fallback: download Excel when WDI (_DS2_) CSV was missing or had no
    # numeric observations.
    if file_to_open is None:
        logging.info(
            'WDI (_DS2_) API file not in CSV zip (files=%s). '
            'Trying Excel fallback for %s', zip_members, iso3166alpha3)
    else:
        logging.info(
            'WDI (_DS2_) API CSV %s had no numeric observations. '
            'Trying Excel fallback for %s', file_to_open, iso3166alpha3)

    excel_url = _EXCEL_URL_TEMPLATE.format(iso3=iso3166alpha3)
    try:
        excel_resp = _fetch_url_with_retry(session, excel_url, timeout,
                                           max_retries, retry_delay,
                                           retry_backoff)
    except Exception as exc:
        raise RuntimeError(
            f'Failed to retrieve WDI data for {iso3166alpha3}: Excel fallback '
            f'{excel_url} failed ({exc}, row_count=0)') from exc

    headers = getattr(excel_resp, 'headers', None)
    content_disposition = ''
    if isinstance(headers, Mapping):
        content_disposition = str(
            headers.get('Content-Disposition') or
            headers.get('content-disposition') or '')
    if ('filename=' in content_disposition.lower() and
            '_ds2_' not in content_disposition.lower()):
        raise RuntimeError(
            f'Non-WDI Excel fallback returned for {iso3166alpha3} from '
            f'{excel_url} (Content-Disposition={content_disposition!r}, '
            f'HTTP {excel_resp.status_code}, row_count=0)')

    try:
        numeric_obs, matched = _inspect_excel_bytes(excel_resp.content,
                                                    configured_indicators)
    except Exception as exc:
        snippet = excel_resp.content[:200].decode('utf-8', errors='replace')
        raise RuntimeError(
            f'Invalid Excel fallback response for {iso3166alpha3} from '
            f'{excel_url} (HTTP {excel_resp.status_code}, '
            f'body_snippet={snippet!r}): {exc}') from exc

    if numeric_obs == 0:
        raise RuntimeError(
            f'No numeric WDI observations found for {iso3166alpha3} from '
            f'{excel_url} (HTTP {excel_resp.status_code}, row_count=0)')
    if not matched:
        raise RuntimeError(
            f'No configured WDI indicators found for country {iso3166alpha3} '
            f'in Excel fallback from {excel_url} '
            f'(matched 0 of {len(configured_indicators)} configured '
            f'indicators)')

    excel_filename = _extract_content_disposition_filename(
        headers, f'API_{iso3166alpha3}_DS2_en_excel_v2.xls')
    dest_path = os.path.join(output_dir, 'xls', excel_filename)
    _write_bytes_atomically(dest_path, excel_resp.content)
    return 'xls', dest_path


def _cleanup_stale_files(subdir: str, kept_paths: set[str]) -> None:
    """Removes files in subdir from earlier runs not in kept_paths."""
    if not os.path.isdir(subdir):
        return
    kept_abs = {os.path.abspath(p) for p in kept_paths}
    for entry in os.listdir(subdir):
        full_path = os.path.abspath(os.path.join(subdir, entry))
        if os.path.isfile(full_path) and full_path not in kept_abs:
            os.remove(full_path)


def _cleanup_country_stale_files(output_dir: str, iso3: str,
                                 kept_path: str) -> None:
    """Removes prior versioned CSV/XLS files for iso3 on subset reruns."""
    kept_abs = os.path.abspath(kept_path)
    prefix = f'api_{iso3.lower()}_ds2_'
    for subdir_name in ('csv', 'xls'):
        subdir = os.path.join(output_dir, subdir_name)
        if not os.path.isdir(subdir):
            continue
        for entry in os.listdir(subdir):
            if not entry.lower().startswith(prefix):
                continue
            full_path = os.path.abspath(os.path.join(subdir, entry))
            if os.path.isfile(full_path) and full_path != kept_abs:
                os.remove(full_path)


def download_all_countries(
    countries_csv: str,
    pv_map_path: str,
    output_dir: str,
    timeout: int = 60,
    max_retries: int = 3,
    retry_delay: float = 20.0,
    retry_backoff: float = 1.5,
    subset_csv: str = '',
) -> dict[str, list[str]]:
    """Downloads raw WDI files for all countries and cleans stale files."""
    country_codes = load_country_codes(countries_csv, subset_csv=subset_csv)
    configured_indicators = load_configured_indicators(pv_map_path)

    os.makedirs(os.path.join(output_dir, 'csv'), exist_ok=True)
    os.makedirs(os.path.join(output_dir, 'xls'), exist_ok=True)

    saved: dict[str, list[str]] = {'csv': [], 'xls': []}
    xls_countries: list[str] = []
    with requests.Session() as session:
        for idx, iso3 in enumerate(country_codes, start=1):
            logging.info('Downloading WDI country %d/%d: %s', idx,
                         len(country_codes), iso3)
            fmt, path = download_country(
                session=session,
                iso3166alpha3=iso3,
                output_dir=output_dir,
                configured_indicators=configured_indicators,
                timeout=timeout,
                max_retries=max_retries,
                retry_delay=retry_delay,
                retry_backoff=retry_backoff,
            )
            saved[fmt].append(path)
            if fmt == 'xls':
                xls_countries.append(iso3)
            if subset_csv:
                _cleanup_country_stale_files(output_dir, iso3, path)

    if not subset_csv:
        _cleanup_stale_files(os.path.join(output_dir, 'csv'), set(saved['csv']))
        _cleanup_stale_files(os.path.join(output_dir, 'xls'), set(saved['xls']))

    log_util.log_struct(
        'INFO',
        'Completed World Bank WDI download',
        {
            'total_countries': len(country_codes),
            'csv_count': len(saved['csv']),
            'xls_count': len(saved['xls']),
            'xls_countries': xls_countries,
            'output_dir': output_dir,
        },
    )
    return saved


def main(argv) -> None:
    del argv  # Unused.
    log_util.configure_logging(enable_cloud_logging=True)
    download_all_countries(
        countries_csv=_FLAGS.countries_csv,
        pv_map_path=_FLAGS.pv_map,
        output_dir=_FLAGS.output_dir,
        timeout=_FLAGS.request_timeout,
        max_retries=_FLAGS.max_retries,
        retry_delay=_FLAGS.retry_delay,
        retry_backoff=_FLAGS.retry_backoff,
        subset_csv=_FLAGS.countries,
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
