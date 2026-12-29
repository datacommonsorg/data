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
"""Downloads World Bank indicator source files for WorldBankDatasets.

Fetches the World Bank indicator catalog to determine each indicator's canonical
source dataset ID (`DS<id>`), downloads each indicator's CSV ZIP archive, and
validates that the extracted CSV matches the canonical dataset. When World
Bank's CSV endpoint serves a mismatched dataset (for example, DS40 projections
instead of DS2 WDI for SP.POP.65UP.FE.IN, or DS1 instead of DS57 for
IC.REG.COST.PC.MA.ZS) or a metadata-only archive, falls back to the Excel
endpoint and saves the raw `.xls` file unmodified for `process.py`.
"""

from collections.abc import Mapping
import glob
import io
import json
import os
import re
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
import zipfile
import zlib

from absl import app
from absl import logging
import pandas as pd
import requests

_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_MODULE_DIR, '../../..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from util import log_util
from util import redaction

_GCS_OUTPUT_DIR = os.path.join(_MODULE_DIR, 'gcs_output')
target_folder = os.path.join(_GCS_OUTPUT_DIR, 'input_files')
input_statvar_file = os.path.join(_MODULE_DIR, 'statvars.csv')
config_file = os.path.join(_GCS_OUTPUT_DIR, 'config.json')

_WB_API_BASE = 'https://api.worldbank.org/v2'
_WB_CATALOG_URL = f'{_WB_API_BASE}/indicator'
_WB_INDICATOR_CSV_URL = (
    f'{_WB_API_BASE}/en/indicator/{{series_id}}?downloadformat=csv')
_WB_INDICATOR_EXCEL_URL = (
    f'{_WB_API_BASE}/en/indicator/{{series_id}}?downloadformat=excel')

_CATALOG_PER_PAGE = 10000
_REQUEST_TIMEOUT = (10, 60)  # (connect_seconds, read_seconds)
_MAX_RETRIES = 4
_RETRY_BACKOFF_BASE_SECONDS = 2.0
_RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504, 520, 522, 524})
_DS_ID_RE = re.compile(r'_DS(\d+)_')
_FILENAME_RE = re.compile(r'filename="?([^";\r\n]+)"?')
_SERIES_FROM_URL_RE = re.compile(r'/indicator/([^/?]+)')


class _TransientDownloadError(RuntimeError):
    """Error raised for retryable response-body glitches (e.g., soft 200 error)."""


def _atomic_write_bytes(dest_path: str, content: bytes) -> None:
    """Writes bytes to dest_path atomically via a temporary file."""
    parent_dir = os.path.dirname(os.path.abspath(dest_path))
    os.makedirs(parent_dir, exist_ok=True)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(dir=parent_dir,
                                         prefix='.tmp_',
                                         suffix='.part',
                                         delete=False) as tmp_file:
            tmp_path = tmp_file.name
            tmp_file.write(content)
            tmp_file.flush()
        os.replace(tmp_path, dest_path)
        tmp_path = None
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.remove(tmp_path)


def _atomic_write_json(dest_path: str, payload) -> None:
    """Serializes JSON and writes atomically to dest_path."""
    encoded = (json.dumps(payload, indent=4) + '\n').encode('utf-8')
    _atomic_write_bytes(dest_path, encoded)


def _remove_stale_series_files(series_id: str,
                               output_dir: str,
                               keep_path: str | None = None) -> None:
    """Removes prior downloaded files for series_id except keep_path."""
    escaped_id = glob.escape(series_id)
    keep_abs = os.path.abspath(keep_path) if keep_path else None
    for ext in ('csv', 'xls', 'xlsx'):
        pattern = os.path.join(output_dir, f'API_{escaped_id}_*.{ext}')
        for existing in glob.glob(pattern):
            if keep_abs and os.path.abspath(existing) == keep_abs:
                continue
            os.remove(existing)


def _extract_ds_id(filename: str) -> str | None:
    """Extracts numeric dataset ID from a World Bank filename (e.g., _DS2_)."""
    match = _DS_ID_RE.search(filename)
    return match.group(1) if match else None


def _extract_content_disposition_filename(headers) -> str:
    """Extracts a safe basename from HTTP Content-Disposition headers."""
    if not isinstance(headers, Mapping):
        return ''
    content_disposition = str(
        headers.get('Content-Disposition') or
        headers.get('content-disposition') or '')
    match = _FILENAME_RE.search(content_disposition)
    if not match:
        return ''
    return os.path.basename(match.group(1).strip())


def _extract_series_id(item: Mapping) -> str | None:
    """Extracts series_id from a config item or its URL."""
    series_id = item.get('series_id')
    if isinstance(series_id, str) and series_id.strip():
        return series_id.strip()
    url = item.get('URL') or item.get('url') or ''
    if isinstance(url, str):
        match = _SERIES_FROM_URL_RE.search(url)
        if match:
            return match.group(1)
    return None


def _is_invalid_indicator_xml(content: bytes) -> bool:
    """Returns True if content is a World Bank XML error id=120 (Invalid value)."""
    if not content:
        return False
    try:
        root = ET.fromstring(content)
    except ET.ParseError:
        return False
    if not root.tag.endswith('error'):
        return False
    for elem in root.iter():
        if elem.tag.endswith('message') and elem.attrib.get('id') == '120':
            return True
    return False


def _is_retryable_status(status_code: int) -> bool:
    """Returns True for transient HTTP status codes worth retrying."""
    return status_code in _RETRYABLE_STATUS_CODES or status_code >= 500


def _excel_data_has_rows(excel_bytes: bytes) -> bool:
    """Validates an Excel workbook and reports whether its Data sheet has rows."""
    try:
        try:
            df = pd.read_excel(io.BytesIO(excel_bytes),
                               sheet_name='Data',
                               header=None,
                               engine='calamine')
        except ImportError:
            df = pd.read_excel(io.BytesIO(excel_bytes),
                               sheet_name='Data',
                               header=None)
    except Exception as exc:
        raise _TransientDownloadError(
            f'Failed to parse Excel Data sheet: {exc}') from exc

    header_row_idx = None
    country_code_col = None
    for idx in range(len(df)):
        row_values = [
            str(val).strip().lower() if pd.notna(val) else ''
            for val in df.iloc[idx].tolist()
        ]
        if 'country code' in row_values:
            header_row_idx = idx
            country_code_col = row_values.index('country code')
            break

    if header_row_idx is None:
        raise _TransientDownloadError(
            'Excel Data sheet missing required "Country Code" header row')

    for idx in range(header_row_idx + 1, len(df)):
        val = df.iloc[idx, country_code_col]
        if pd.notna(val) and str(val).strip():
            return True
    return False


def download_url(
    url: str,
    params: dict | None = None,
    session: requests.Session | None = None,
    timeout: tuple[int, int] | float = _REQUEST_TIMEOUT,
    max_retries: int = _MAX_RETRIES,
    backoff_base: float = _RETRY_BACKOFF_BASE_SECONDS,
) -> requests.Response:
    """Performs a bounded-retry GET request with explicit timeouts and logging."""
    safe_url = redaction.redact_url(url)
    safe_params = redaction.redact_http_params(params) if params else {}
    requester = session if session is not None else requests

    last_exc: Exception | None = None
    for attempt in range(max_retries):
        try:
            response = requester.get(url, params=params, timeout=timeout)
        except (requests.exceptions.Timeout,
                requests.exceptions.ConnectionError,
                requests.exceptions.ChunkedEncodingError) as exc:
            last_exc = exc
            logging.warning(
                'HTTP GET %s params=%s failed (attempt %d/%d): %s',
                safe_url,
                safe_params,
                attempt + 1,
                max_retries,
                exc,
            )
            if attempt + 1 < max_retries:
                time.sleep(backoff_base * (2**attempt))
                continue
            raise

        status = response.status_code
        if status == 200:
            logging.info(
                'HTTP GET %s params=%s status=%d bytes=%d',
                safe_url,
                safe_params,
                status,
                len(response.content),
            )
            return response

        if _is_retryable_status(status) and attempt + 1 < max_retries:
            logging.warning(
                'HTTP GET %s params=%s status=%d (attempt %d/%d); retrying',
                safe_url,
                safe_params,
                status,
                attempt + 1,
                max_retries,
            )
            time.sleep(backoff_base * (2**attempt))
            continue

        logging.error(
            'HTTP GET %s params=%s failed with status=%d',
            safe_url,
            safe_params,
            status,
        )
        if status >= 400:
            response.raise_for_status()
        raise requests.exceptions.HTTPError(
            f'Unexpected HTTP status {status} for {safe_url}',
            response=response,
        )

    assert last_exc is not None
    raise last_exc


def fetch_indicator_sources(
    session: requests.Session | None = None,
    per_page: int = _CATALOG_PER_PAGE,
) -> dict[str, str]:
    """Fetches canonical World Bank source IDs for all indicators via /v2/indicator."""
    sources: dict[str, str] = {}
    page = 1
    total_pages = 1

    while page <= total_pages:
        response = download_url(
            _WB_CATALOG_URL,
            params={
                'format': 'json',
                'per_page': per_page,
                'page': page,
            },
            session=session,
        )
        try:
            payload = response.json()
        except ValueError as exc:
            raise RuntimeError(
                f'Invalid JSON from World Bank indicator catalog page {page}'
            ) from exc

        if (not isinstance(payload, list) or len(payload) < 2 or
                not isinstance(payload[0], Mapping) or
                not isinstance(payload[1], list)):
            raise RuntimeError(
                f'Unexpected World Bank indicator catalog payload on page {page}'
            )

        meta, items = payload[0], payload[1]
        total_pages = int(meta.get('pages') or 0)
        if total_pages <= 0:
            raise RuntimeError(
                f'World Bank indicator catalog returned pages={total_pages}')

        for item in items:
            if not isinstance(item, Mapping):
                continue
            indicator_id = item.get('id')
            source_obj = item.get('source')
            if (isinstance(indicator_id, str) and indicator_id and
                    isinstance(source_obj, Mapping) and
                    source_obj.get('id') is not None):
                sources[indicator_id] = str(source_obj['id']).strip()

        page += 1

    if not sources:
        raise RuntimeError(
            'World Bank indicator catalog returned zero indicators')

    logging.info(
        'Loaded %d indicator source mappings from World Bank catalog (%d pages).',
        len(sources),
        total_pages,
    )
    return sources


def create_config_for_series(
    statvar_path: str = input_statvar_file,
    config_path: str = config_file,
) -> list[dict]:
    """Creates config.json with canonical URL and download status for each series."""
    df = pd.read_csv(statvar_path)
    first_column_list = df.iloc[:, 0].tolist()
    all_configs = []
    for raw_series_id in first_column_list:
        series_id = str(raw_series_id).strip()
        if not series_id:
            continue
        url = _WB_INDICATOR_CSV_URL.format(series_id=series_id)
        all_configs.append({
            'series_id': series_id,
            'URL': url,
            'is_downloaded': False,
        })

    _atomic_write_json(config_path, all_configs)
    logging.info(
        "Config file '%s' created successfully with %d series.",
        config_path,
        len(all_configs),
    )
    return all_configs


def _download_excel_fallback(
    series_id: str,
    expected_source_id: str | None,
    output_dir: str,
    session: requests.Session | None = None,
    allow_empty: bool = False,
) -> tuple[str, str | None]:
    """Downloads raw Excel fallback when CSV archive has wrong DS or no data."""
    excel_url = _WB_INDICATOR_EXCEL_URL.format(series_id=series_id)
    response = download_url(excel_url, session=session)
    filename = _extract_content_disposition_filename(response.headers)
    if not filename or not filename.lower().endswith(('.xls', '.xlsx')):
        raise RuntimeError(
            f'Excel fallback for {series_id} ({excel_url}) did not return an '
            f'Excel filename (Content-Disposition={response.headers.get("Content-Disposition")!r})'
        )

    actual_ds = _extract_ds_id(filename)
    if expected_source_id is not None and actual_ds != expected_source_id:
        raise RuntimeError(
            f'Excel fallback for {series_id} ({excel_url}) returned dataset '
            f'DS{actual_ds} instead of expected DS{expected_source_id} '
            f'(filename={filename!r})')

    has_rows = _excel_data_has_rows(response.content)
    if not has_rows:
        if allow_empty:
            _remove_stale_series_files(series_id, output_dir)
            logging.warning(
                'Indicator %s (DS%s) has 0 data rows in both CSV and Excel; '
                'marking as empty_upstream.',
                series_id,
                expected_source_id,
            )
            return ('empty_upstream', None)
        raise RuntimeError(
            f'Excel fallback for {series_id} ({excel_url}, filename={filename!r}) '
            f'contained 0 data rows')

    dest_path = os.path.join(output_dir, filename)
    _atomic_write_bytes(dest_path, response.content)
    _remove_stale_series_files(series_id, output_dir, keep_path=dest_path)
    logging.info(
        'Saved Excel fallback for %s (DS%s) to %s',
        series_id,
        actual_ds,
        filename,
    )
    return ('downloaded_excel_fallback', filename)


def _download_indicator_once(
    series_id: str,
    expected_source_id: str | None,
    output_dir: str,
    session: requests.Session | None = None,
) -> tuple[str, str | None]:
    """Downloads one indicator once, raising _TransientDownloadError on soft glitches."""
    csv_url = _WB_INDICATOR_CSV_URL.format(series_id=series_id)
    response = download_url(csv_url, session=session)
    content = response.content

    if not zipfile.is_zipfile(io.BytesIO(content)):
        if expected_source_id is None and _is_invalid_indicator_xml(content):
            _remove_stale_series_files(series_id, output_dir)
            logging.warning(
                'Indicator %s is absent from World Bank catalog and returned '
                'XML error id=120; marking skipped_invalid_indicator.',
                series_id,
            )
            return ('skipped_invalid_indicator', None)
        raise _TransientDownloadError(
            f'Non-ZIP response for {series_id} from {csv_url} '
            f'(HTTP {response.status_code}, bytes={len(content)}, '
            f'expected_source=DS{expected_source_id})')

    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            file_list = archive.namelist()
            data_csvs = [
                f for f in file_list
                if f.endswith('.csv') and 'Metadata' not in f
            ]
            metadata_csvs = [
                f for f in file_list if f.endswith('.csv') and 'Metadata' in f
            ]

            if data_csvs:
                chosen_csv = data_csvs[0]
                if expected_source_id is not None:
                    matching = [
                        f for f in data_csvs
                        if _extract_ds_id(f) == expected_source_id
                    ]
                    if matching:
                        chosen_csv = matching[0]

                actual_ds = _extract_ds_id(chosen_csv)
                if (expected_source_id is not None and
                        actual_ds != expected_source_id):
                    logging.warning(
                        'Indicator %s CSV archive returned DS%s (%s) instead '
                        'of canonical DS%s; falling back to Excel.',
                        series_id,
                        actual_ds,
                        chosen_csv,
                        expected_source_id,
                    )
                    return _download_excel_fallback(
                        series_id=series_id,
                        expected_source_id=expected_source_id,
                        output_dir=output_dir,
                        session=session,
                        allow_empty=False,
                    )

                csv_bytes = archive.read(chosen_csv)
                if not csv_bytes:
                    raise _TransientDownloadError(
                        f'Extracted CSV {chosen_csv} for {series_id} is empty')

                out_filename = os.path.basename(chosen_csv)
                dest_path = os.path.join(output_dir, out_filename)
                _atomic_write_bytes(dest_path, csv_bytes)
                _remove_stale_series_files(series_id,
                                           output_dir,
                                           keep_path=dest_path)
                return ('downloaded_csv', out_filename)

            if metadata_csvs and expected_source_id is not None:
                logging.warning(
                    'Indicator %s CSV archive contained only metadata files '
                    '(%s); checking Excel fallback.',
                    series_id,
                    metadata_csvs,
                )
                return _download_excel_fallback(
                    series_id=series_id,
                    expected_source_id=expected_source_id,
                    output_dir=output_dir,
                    session=session,
                    allow_empty=True,
                )

            raise _TransientDownloadError(
                f'ZIP archive for {series_id} contained no data CSV '
                f'(members={file_list})')
    except (zipfile.BadZipFile, zlib.error) as exc:
        raise _TransientDownloadError(
            f'Corrupt ZIP archive for {series_id} from {csv_url}: {exc}'
        ) from exc


def download_indicator(
    series_id: str,
    expected_source_id: str | None,
    output_dir: str,
    session: requests.Session | None = None,
    max_retries: int = _MAX_RETRIES,
    backoff_base: float = _RETRY_BACKOFF_BASE_SECONDS,
) -> tuple[str, str | None]:
    """Downloads an indicator with bounded retries on transient body glitches."""
    for attempt in range(max_retries):
        try:
            return _download_indicator_once(
                series_id=series_id,
                expected_source_id=expected_source_id,
                output_dir=output_dir,
                session=session,
            )
        except _TransientDownloadError as exc:
            if attempt + 1 < max_retries:
                logging.warning(
                    'Transient download error for %s (attempt %d/%d): %s; retrying',
                    series_id,
                    attempt + 1,
                    max_retries,
                    exc,
                )
                time.sleep(backoff_base * (2**attempt))
                continue
            raise
    raise RuntimeError(f'Exhausted retries downloading {series_id}')


def process_config(
    config_path: str,
    indicator_sources: Mapping[str, str],
    output_dir: str = target_folder,
    session: requests.Session | None = None,
) -> dict[str, int]:
    """Processes config.json, downloads pending indicators, and updates status."""
    os.makedirs(output_dir, exist_ok=True)
    with open(config_path, 'r', encoding='utf-8') as f:
        data = json.load(f)

    if not isinstance(data, list):
        raise RuntimeError(
            f"Config file '{config_path}' must contain a JSON list.")

    summary = {
        'total': len(data),
        'downloaded_csv': 0,
        'downloaded_excel_fallback': 0,
        'empty_upstream': 0,
        'skipped_invalid_indicator': 0,
        'resumed': 0,
        'failed': 0,
    }

    try:
        for idx, item in enumerate(data):
            if not isinstance(item, dict):
                logging.warning('Invalid item format in config file: %s', item)
                summary['failed'] += 1
                continue

            url = item.get('URL') or item.get('url')
            series_id = _extract_series_id(item)
            if not url or not series_id or 'is_downloaded' not in item:
                logging.warning('Invalid item format in config file: %s', item)
                summary['failed'] += 1
                continue

            already_downloaded = bool(item.get('is_downloaded'))
            existing_file = item.get('file')
            if already_downloaded and existing_file:
                if not os.path.exists(os.path.join(output_dir, existing_file)):
                    logging.warning(
                        'Recorded output file %s for %s is missing; re-downloading.',
                        existing_file,
                        series_id,
                    )
                    already_downloaded = False

            if already_downloaded:
                data[idx] = {
                    'series_id': series_id,
                    'URL': url,
                    'is_downloaded': True,
                    'status': item.get('status', 'resumed'),
                    **({
                        'file': existing_file
                    } if existing_file else {}),
                }
                summary['resumed'] += 1
                continue

            expected_source_id = indicator_sources.get(series_id)
            try:
                status, out_filename = download_indicator(
                    series_id=series_id,
                    expected_source_id=expected_source_id,
                    output_dir=output_dir,
                    session=session,
                )
                updated_item = {
                    'series_id': series_id,
                    'URL': url,
                    'is_downloaded': True,
                    'status': status,
                }
                if out_filename:
                    updated_item['file'] = out_filename
                data[idx] = updated_item
                summary[status] += 1
            except (requests.exceptions.RequestException, RuntimeError,
                    OSError) as exc:
                logging.error('Error downloading %s (%s): %s', series_id,
                              redaction.redact_url(url), exc)
                data[idx] = {
                    'series_id': series_id,
                    'URL': url,
                    'is_downloaded': False,
                    'status': 'failed',
                    'error': str(exc),
                }
                summary['failed'] += 1
    finally:
        _atomic_write_json(config_path, data)
        logging.info('Config file updated with download status.')

    log_util.log_struct('INFO', 'WorldBankDatasets download summary', summary)
    return summary


def main(_) -> None:
    log_util.configure_logging(enable_cloud_logging=True)
    os.makedirs(_GCS_OUTPUT_DIR, exist_ok=True)
    os.makedirs(target_folder, exist_ok=True)

    with requests.Session() as session:
        indicator_sources = fetch_indicator_sources(session=session)
        if not os.path.exists(config_file):
            create_config_for_series(statvar_path=input_statvar_file,
                                     config_path=config_file)
        process_config(
            config_path=config_file,
            indicator_sources=indicator_sources,
            output_dir=target_folder,
            session=session,
        )

    with open(config_file, 'r', encoding='utf-8') as f:
        data = json.load(f)

    failed_items = [
        item for item in data
        if not isinstance(item, dict) or not item.get('is_downloaded')
    ]
    if failed_items:
        sample = [
            f"{_extract_series_id(item) or item}: {item.get('error', 'not downloaded')}"
            if isinstance(item, dict) else str(item)
            for item in failed_items[:10]
        ]
        log_util.log_struct(
            'ERROR',
            'WorldBankDatasets download failed for one or more indicators',
            {
                'failed_count': len(failed_items),
                'total_count': len(data),
                'sample_failures': sample,
            },
        )
        raise RuntimeError(
            f'Failed to download {len(failed_items)} of {len(data)} '
            f'World Bank indicators. Sample failures: {"; ".join(sample)}')


if __name__ == '__main__':
    app.run(main)
