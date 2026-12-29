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
"""Preprocesses paginated SingStat raw JSON files into wide CSVs.

Preprocessing is required outside stat_var_processor because:
1. SingStat truncates large tables (M810011, M810671, M810121) at 5,000 cells
   per response, splitting individual data series across multiple JSON page
   files that must be merged by seriesNo.
2. Existing PV maps (Population_Resident_age_pvmap.csv,
   Population_Citizen_age_pvmap.csv, mortality_by_ethnicty_sex_pvmap.csv) rely
   on #Header context inheritance, which requires rows in strict numeric
   hierarchical seriesNo order with repeated labels ("0 - 4 Years (Number)",
   "Malays (Number)") preserved per section rather than collapsed.
"""

from datetime import datetime
import glob
import json
import os
import sys
import tempfile
from typing import Any

from absl import app
from absl import flags
import pandas as pd

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(SCRIPT_DIR, '..', '..'))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from statvar_imports.singapore_census.download_script import TABLE_ID_CONFIGS
from util import log_util

FLAGS = flags.FLAGS


def _define_flags(flag_values: flags.FlagValues = FLAGS) -> None:
    """Defines command-line flags for this script."""
    flags.DEFINE_string(
        'raw_dir',
        os.path.join(SCRIPT_DIR, 'input_files', 'raw'),
        'Directory containing raw SingStat JSON files.',
        flag_values=flag_values,
    )
    flags.DEFINE_string(
        'output_dir',
        os.path.join(SCRIPT_DIR, 'input_files'),
        'Directory to write processed wide CSV files.',
        flag_values=flag_values,
    )
    flags.DEFINE_list(
        'tables',
        None,
        'Optional comma-separated list of SingStat table IDs to preprocess.',
        flag_values=flag_values,
    )
    flags.DEFINE_boolean(
        'require_metadata',
        True,
        'Require {table_id}_metadata.json for row/cell completeness checks.',
        flag_values=flag_values,
    )


def series_no_sort_key(series_no: str) -> tuple[tuple[int, int | str], ...]:
    """Returns a numeric hierarchical sort key for SingStat seriesNo strings.

    Ensures '1' < '1.1' < '1.2' < '1.10' < '2' < '10' rather than
    lexicographical order.
    """
    parts = []
    for part in str(series_no).split('.'):
        if part.isdigit():
            parts.append((0, int(part)))
        else:
            parts.append((1, part))
    return tuple(parts)


def _column_sort_key(col_name: str) -> tuple[int, int, int, str]:
    """Sorts year columns descending, then monthly YYYY Mon descending."""
    col_str = str(col_name).strip()
    if col_str.isdigit():
        return (0, -int(col_str), 0, col_str)
    try:
        dt = datetime.strptime(col_str, '%Y %b')
        return (1, -dt.year, -dt.month, col_str)
    except ValueError:
        return (2, 0, 0, col_str)


def _format_data_series(row_text: str | None, uom: str | None) -> str:
    """Formats the wide CSV first column to match existing SingStat PV maps."""
    text = '' if row_text is None else str(row_text)
    if uom is None or str(uom).strip() == '':
        return text
    return f'{text} ({uom})'


def merge_paginated_singstat_json(
    page_payloads: list[dict[str, Any]],) -> list[dict[str, Any]]:
    """Merges paginated SingStat tabledata JSON dicts by seriesNo.

    Preserves repeated rowText labels across hierarchical sections (e.g.,
    '0 - 4 Years' under Total, Male, Female, Malays, Chinese, Indians, Others)
    by keying on seriesNo instead of rowText/Data Series.
    """
    merged: dict[str, dict[str, Any]] = {}
    for page_idx, payload in enumerate(page_payloads):
        data = payload.get('Data') if isinstance(payload, dict) else None
        rows = data.get('row') if isinstance(data, dict) else None
        if not isinstance(rows, list):
            raise ValueError(
                f'Invalid SingStat JSON payload on page {page_idx}: '
                f'missing Data.row list.')
        for row_item in rows:
            if not isinstance(row_item, dict):
                raise ValueError(
                    f'Invalid SingStat row on page {page_idx}: '
                    f'expected dict, got {type(row_item).__name__}.')
            series_no = row_item.get('seriesNo')
            if series_no is None or str(series_no).strip() == '':
                raise ValueError(
                    f'Missing seriesNo in SingStat row on page {page_idx}: '
                    f'{row_item.get("rowText")!r}')
            sn_key = str(series_no).strip()
            if sn_key not in merged:
                merged[sn_key] = {
                    'seriesNo': sn_key,
                    'rowText': row_item.get('rowText'),
                    'uoM': row_item.get('uoM'),
                    'columns': {},
                }
            columns_data = row_item.get('columns')
            if not isinstance(columns_data, list):
                raise ValueError(
                    f'Invalid SingStat columns for seriesNo={sn_key!r} on '
                    f'page {page_idx}: expected list, got '
                    f'{type(columns_data).__name__}.')
            for col_item in columns_data:
                if not isinstance(col_item, dict):
                    raise ValueError(
                        f'Invalid SingStat column item for '
                        f'seriesNo={sn_key!r} on page {page_idx}: expected '
                        f'dict, got {type(col_item).__name__}.')
                col_key = col_item.get('key')
                if col_key is None or str(col_key).strip() == '':
                    raise ValueError(
                        f'Missing column key for seriesNo={sn_key!r} on page '
                        f'{page_idx}: {col_item!r}.')
                merged[sn_key]['columns'][str(col_key)] = col_item.get('value')

    ordered_keys = sorted(merged.keys(), key=series_no_sort_key)
    return [merged[k] for k in ordered_keys]


def build_wide_dataframe(merged_rows: list[dict[str, Any]]) -> pd.DataFrame:
    """Converts merged hierarchical SingStat rows into a wide DataFrame."""
    if not merged_rows:
        raise ValueError('No SingStat rows available to convert to wide CSV.')

    all_col_keys: set[str] = set()
    wide_records: list[dict[str, Any]] = []
    for item in merged_rows:
        row_dict: dict[str, Any] = {
            'Data Series': _format_data_series(item['rowText'], item['uoM']),
        }
        for col_key, value in item['columns'].items():
            row_dict[col_key] = value
            all_col_keys.add(col_key)
        wide_records.append(row_dict)

    sorted_cols = sorted(all_col_keys, key=_column_sort_key)
    df_wide = pd.DataFrame(wide_records)
    return df_wide.reindex(columns=['Data Series'] + sorted_cols)


def _atomic_write_csv(df: pd.DataFrame, dest_path: str) -> None:
    """Writes a DataFrame to CSV atomically using a temp file and os.replace."""
    parent_dir = os.path.dirname(os.path.abspath(dest_path))
    os.makedirs(parent_dir, exist_ok=True)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(dir=parent_dir,
                                         prefix='.tmp_',
                                         suffix='.csv',
                                         delete=False) as tmp_file:
            tmp_path = tmp_file.name
        df.to_csv(tmp_path, index=False)
        os.replace(tmp_path, dest_path)
    except Exception:
        if tmp_path and os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


def preprocess_table(
    table_id: str,
    raw_dir: str,
    output_path: str,
    require_metadata: bool = True,
) -> dict[str, Any]:
    """Merges raw JSON pages for one table_id and writes a wide CSV."""
    page_paths = sorted(
        glob.glob(os.path.join(raw_dir, f'{table_id}_page_*.json')))
    if not page_paths:
        raise FileNotFoundError(
            f'No raw JSON pages found for {table_id} in {raw_dir}.')

    payloads = []
    for path in page_paths:
        with open(path, 'r', encoding='utf-8') as f:
            payloads.append(json.load(f))

    merged_rows = merge_paginated_singstat_json(payloads)
    merged_cells = sum(len(row['columns']) for row in merged_rows)

    meta_path = os.path.join(raw_dir, f'{table_id}_metadata.json')
    expected_rows = None
    expected_cells = None
    if not os.path.exists(meta_path):
        if require_metadata:
            raise FileNotFoundError(
                f'Missing SingStat metadata JSON for {table_id}: {meta_path}.')
    else:
        with open(meta_path, 'r', encoding='utf-8') as f:
            meta_json = json.load(f)
        meta_data = (meta_json.get('Data')
                     if isinstance(meta_json, dict) else None)
        records = (meta_data.get('records')
                   if isinstance(meta_data, dict) else None)
        meta_rows = (records.get('row') if isinstance(records, dict) else None)
        if not isinstance(meta_rows, list) or not meta_rows:
            raise ValueError(
                f'Invalid SingStat metadata JSON for {table_id} at '
                f'{meta_path}: missing non-empty Data.records.row list.')
        expected_rows = len(meta_rows)
        if len(merged_rows) != expected_rows:
            raise RuntimeError(
                f'Row count mismatch for {table_id}: merged '
                f'{len(merged_rows)} rows, metadata expected {expected_rows}.')

        raw_total = records.get('total')
        if raw_total is None:
            raise ValueError(
                f'Invalid SingStat metadata JSON for {table_id} at '
                f'{meta_path}: missing Data.records.total.')
        try:
            expected_cells = int(raw_total)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f'Invalid SingStat metadata total for {table_id} at '
                f'{meta_path}: {raw_total!r}.') from exc
        if expected_cells <= 0:
            raise ValueError(
                f'Invalid SingStat metadata total for {table_id} at '
                f'{meta_path}: expected positive integer, got '
                f'{expected_cells}.')
        if merged_cells != expected_cells:
            raise RuntimeError(
                f'Cell count mismatch for {table_id}: merged {merged_cells} '
                f'cells, metadata expected {expected_cells}.')

    df_wide = build_wide_dataframe(merged_rows)
    _atomic_write_csv(df_wide, output_path)

    summary = {
        'table_id': table_id,
        'pages_merged': len(page_paths),
        'output_rows': len(df_wide),
        'expected_rows': expected_rows,
        'merged_cells': merged_cells,
        'expected_cells': expected_cells,
        'output_columns': len(df_wide.columns),
        'output_path': output_path,
    }
    log_util.log_struct('INFO', 'Preprocessed SingStat table to wide CSV',
                        summary)
    return summary


def preprocess_all_tables(
    raw_dir: str,
    output_dir: str,
    table_ids: list[str] | None = None,
    require_metadata: bool = True,
) -> list[dict[str, Any]]:
    """Preprocesses all configured SingStat tables from raw_dir to output_dir."""
    selected = table_ids if table_ids is not None else list(
        TABLE_ID_CONFIGS.keys())
    summaries = []
    for table_id in selected:
        if table_id not in TABLE_ID_CONFIGS:
            raise ValueError(f'Unknown SingStat table ID: {table_id}')
        output_path = os.path.join(output_dir, TABLE_ID_CONFIGS[table_id])
        summaries.append(
            preprocess_table(
                table_id,
                raw_dir,
                output_path,
                require_metadata=require_metadata,
            ))
    return summaries


def main(argv: list[str]) -> None:
    if len(argv) > 1:
        raise app.UsageError('Too many command-line arguments.')
    log_util.configure_logging(enable_cloud_logging=True)
    table_ids = [t.strip() for t in FLAGS.tables if t.strip()
                ] if FLAGS.tables else None
    preprocess_all_tables(
        raw_dir=FLAGS.raw_dir,
        output_dir=FLAGS.output_dir,
        table_ids=table_ids,
        require_metadata=FLAGS.require_metadata,
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
