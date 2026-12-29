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
"""Downloads raw metadata and paginated tabledata JSON from SingStat API."""

import glob
import json
import os
import shutil
import sys
import tempfile
from typing import Any

from absl import app
from absl import flags

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(SCRIPT_DIR, '..', '..'))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from util import download_util
from util import log_util

FLAGS = flags.FLAGS


def _define_flags(flag_values: flags.FlagValues = FLAGS) -> None:
    """Defines command-line flags for this script."""
    flags.DEFINE_string(
        'raw_dir',
        os.path.join(SCRIPT_DIR, 'input_files', 'raw'),
        'Directory to save raw unmodified SingStat JSON responses.',
        flag_values=flag_values,
    )
    flags.DEFINE_list(
        'tables',
        None,
        'Optional comma-separated list of SingStat table IDs to download.',
        flag_values=flag_values,
    )


SINGSTAT_API_BASE = 'https://tablebuilder.singstat.gov.sg/api/table'
# SingStat tabledata endpoint hard-caps each response at 5,000 data cells.
PAGE_SIZE_CELLS = 5000
REQUEST_TIMEOUT_SECS = 60
MAX_RETRIES = 3
RETRY_DELAY_SECS = 5

DEFAULT_HEADERS = {
    'User-Agent': 'Mozilla/5.0',
    'Accept': 'application/json, text/plain, */*',
}

TABLE_ID_CONFIGS = {
    'M810001': 'Population_Indicator.csv',
    'M810011': 'Population_Resident.csv',
    'M810671': 'Population_Citizens.csv',
    'M810121': 'Mortality.csv',
    'M810481': 'Death_DeathRate.csv',
    'M810501': 'Life_Expectancy.csv',
    'M810131': 'DeathByCause.csv',
}


def _atomic_write_text(dest_path: str, content: str) -> None:
    """Writes text to dest_path atomically using a temp file and os.replace."""
    parent_dir = os.path.dirname(os.path.abspath(dest_path))
    os.makedirs(parent_dir, exist_ok=True)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(mode='w',
                                         encoding='utf-8',
                                         dir=parent_dir,
                                         prefix='.tmp_',
                                         delete=False) as tmp_file:
            tmp_path = tmp_file.name
            tmp_file.write(content)
        os.replace(tmp_path, dest_path)
    except Exception:
        if tmp_path and os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


def _fetch_json_text(url: str,
                     params: dict[str, Any] | None = None) -> tuple[str, dict]:
    """Downloads a SingStat API endpoint and validates its JSON payload."""
    raw_text = download_util.request_url(
        url=url,
        params=params,
        method='GET',
        headers=DEFAULT_HEADERS,
        output='text',
        timeout=REQUEST_TIMEOUT_SECS,
        retries=MAX_RETRIES,
        retry_secs=RETRY_DELAY_SECS,
        use_cache=False,
    )
    if not raw_text or not isinstance(raw_text, str):
        log_util.log_struct(
            'ERROR',
            'SingStat API download failed',
            {
                'url': url,
                'method': 'GET',
                'params': params or {},
                'status': 'failure',
            },
        )
        raise RuntimeError(
            f'Failed to download SingStat URL {url} with params {params}.')

    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        snippet = raw_text[:200].replace('\n', ' ')
        log_util.log_struct(
            'ERROR',
            'SingStat API returned non-JSON response',
            {
                'url': url,
                'method': 'GET',
                'params': params or {},
                'status': 'invalid_json',
            },
        )
        raise RuntimeError(
            f'SingStat URL {url} (params={params}) returned invalid JSON '
            f'(possible soft-404/error page): {snippet!r}') from exc

    if not isinstance(parsed, dict):
        raise RuntimeError(
            f'SingStat URL {url} (params={params}) returned unexpected JSON '
            f'type: {type(parsed).__name__}')

    status_code = parsed.get('StatusCode')
    if status_code is not None and str(status_code) != '200':
        msg = parsed.get('Message', '')
        log_util.log_struct(
            'ERROR',
            'SingStat API returned error status in JSON body',
            {
                'url': url,
                'method': 'GET',
                'params': params or {},
                'api_status_code': status_code,
                'api_message': msg,
                'status': 'failure',
            },
        )
        raise RuntimeError(
            f'SingStat URL {url} (params={params}) returned StatusCode='
            f'{status_code}, Message={msg!r}.')

    log_util.log_struct(
        'INFO',
        'Downloaded SingStat API payload',
        {
            'url': url,
            'method': 'GET',
            'params': params or {},
            'http_status': 200,
            'bytes': len(raw_text.encode('utf-8')),
            'status': 'success',
        },
    )
    return raw_text, parsed


def download_table(table_id: str, raw_dir: str) -> dict[str, Any]:
    """Downloads metadata and all paginated tabledata JSON files for a table.

    Args:
      table_id: SingStat table identifier (e.g., 'M810011').
      raw_dir: Directory where raw unmodified JSON files are saved.

    Returns:
      Summary dict with page count, row count, and cell count downloaded.
    """
    os.makedirs(raw_dir, exist_ok=True)

    meta_url = f'{SINGSTAT_API_BASE}/metadata/{table_id}'
    meta_text, meta_json = _fetch_json_text(meta_url)
    meta_data = meta_json.get('Data')
    records = meta_data.get('records') if isinstance(meta_data, dict) else None
    if not isinstance(records, dict) or records.get('total') is None:
        raise RuntimeError(
            f'Unexpected SingStat metadata schema for {table_id} from '
            f'{meta_url}: missing Data.records.total.')

    try:
        total_cells = int(records['total'])
    except (TypeError, ValueError) as exc:
        raise RuntimeError(
            f'Invalid SingStat metadata total for {table_id} from {meta_url}: '
            f'{records["total"]!r}.') from exc

    meta_rows = records.get('row')
    if not isinstance(meta_rows, list):
        raise RuntimeError(
            f'Unexpected SingStat metadata schema for {table_id} from '
            f'{meta_url}: missing Data.records.row list.')
    expected_rows = len(meta_rows)
    if total_cells <= 0 or expected_rows <= 0:
        raise RuntimeError(
            f'SingStat metadata for {table_id} reports empty table '
            f'(total_cells={total_cells}, expected_rows={expected_rows}).')

    staging_dir = tempfile.mkdtemp(prefix=f'.staging_{table_id}_', dir=raw_dir)
    try:
        staged_meta_path = os.path.join(staging_dir,
                                        f'{table_id}_metadata.json')
        _atomic_write_text(staged_meta_path, meta_text)

        data_url = f'{SINGSTAT_API_BASE}/tabledata/{table_id}'
        offset = 0
        page_idx = 0
        fetched_cells = 0
        seen_series: set[str] = set()
        staged_page_names: list[str] = []

        while offset < total_cells:
            params = {'limit': PAGE_SIZE_CELLS, 'offset': offset}
            page_text, page_json = _fetch_json_text(data_url, params=params)
            page_data = page_json.get('Data')
            rows = page_data.get('row') if isinstance(page_data, dict) else None
            if not isinstance(rows, list):
                raise RuntimeError(
                    f'Unexpected SingStat tabledata schema for {table_id} at '
                    f'offset={offset}: missing Data.row list.')

            page_cells = 0
            for row in rows:
                if not isinstance(row, dict):
                    raise RuntimeError(
                        f'Unexpected SingStat tabledata row for {table_id} at '
                        f'offset={offset}: expected dict, got '
                        f'{type(row).__name__}.')
                columns = row.get('columns')
                if not isinstance(columns, list):
                    raise RuntimeError(
                        f'Unexpected SingStat tabledata columns for {table_id} '
                        f'at offset={offset}: expected list, got '
                        f'{type(columns).__name__}.')
                for col_item in columns:
                    if (not isinstance(col_item, dict) or
                            col_item.get('key') is None or
                            str(col_item.get('key')).strip() == ''):
                        raise RuntimeError(
                            f'Unexpected SingStat tabledata column item for '
                            f'{table_id} at offset={offset}: {col_item!r}.')
                page_cells += len(columns)

            if not rows or page_cells == 0:
                raise RuntimeError(
                    f'SingStat tabledata for {table_id} ended early at '
                    f'offset={offset} (fetched {fetched_cells}/{total_cells} '
                    f'cells, {len(seen_series)}/{expected_rows} series).')

            for row in rows:
                series_no = row.get('seriesNo')
                if series_no is not None:
                    seen_series.add(str(series_no))

            page_name = f'{table_id}_page_{page_idx:03d}.json'
            _atomic_write_text(os.path.join(staging_dir, page_name), page_text)
            staged_page_names.append(page_name)

            fetched_cells += page_cells
            offset += page_cells
            page_idx += 1

        if len(seen_series) < expected_rows or fetched_cells < total_cells:
            raise RuntimeError(
                f'Incomplete download for SingStat table {table_id}: '
                f'series={len(seen_series)}/{expected_rows}, '
                f'cells={fetched_cells}/{total_cells}.')

        # Commit staged files only after completeness passes so a mid-table
        # failure never leaves partial raw files behind in raw_dir.
        os.replace(staged_meta_path,
                   os.path.join(raw_dir, f'{table_id}_metadata.json'))
        new_page_paths = set()
        for page_name in staged_page_names:
            dest_page = os.path.join(raw_dir, page_name)
            os.replace(os.path.join(staging_dir, page_name), dest_page)
            new_page_paths.add(os.path.abspath(dest_page))

        # Remove stale pages from previous runs if the page count shrank.
        for existing_page in glob.glob(
                os.path.join(raw_dir, f'{table_id}_page_*.json')):
            if os.path.abspath(existing_page) not in new_page_paths:
                os.remove(existing_page)
    finally:
        shutil.rmtree(staging_dir, ignore_errors=True)

    summary = {
        'table_id': table_id,
        'pages': page_idx,
        'series_count': len(seen_series),
        'expected_rows': expected_rows,
        'fetched_cells': fetched_cells,
        'total_cells': total_cells,
    }
    log_util.log_struct('INFO', 'Completed paginated download for table',
                        summary)
    return summary


def download_all_tables(
    raw_dir: str,
    table_ids: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Downloads raw metadata and paginated tabledata JSON for all tables."""
    selected = table_ids if table_ids is not None else list(
        TABLE_ID_CONFIGS.keys())
    summaries = []
    for table_id in selected:
        summaries.append(download_table(table_id, raw_dir))
    return summaries


def main(argv: list[str]) -> None:
    if len(argv) > 1:
        raise app.UsageError('Too many command-line arguments.')
    log_util.configure_logging(enable_cloud_logging=True)
    table_ids = [t.strip() for t in FLAGS.tables if t.strip()
                ] if FLAGS.tables else None
    download_all_tables(raw_dir=FLAGS.raw_dir, table_ids=table_ids)


if __name__ == '__main__':
    _define_flags()
    app.run(main)
