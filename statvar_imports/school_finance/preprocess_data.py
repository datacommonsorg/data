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
"""Preprocesses raw CRDC School Finance input files into standardized CSVs.

Reads raw downloaded files from input_files/ without modifying them and writes
standardized UTF-8 CSVs into processed_files/ for stat_var_processor.

Why preprocessing is required outside stat_var_processor ([rule-svp-no-preprocess]):
  1. Wide CSV column pruning & mixed-encoding normalization: the 2015-16 CRDC
     school CSV has 1,836 columns x 96,360 rows (~177M cells, of which only 4
     columns are mapped) and fails UTF-8 decoding (byte 0xa0; 2017-18 fails on
     byte 0x96), while 2009-14 files are .xlsx workbooks. stat_var_processor
     only accepts one global input_encoding and iterates every unmapped cell in
     Python (>60s for 2,000 rows on the raw 2015-16 CSV); pruning via pandas
     usecols with UTF-8 -> latin-1 fallback processes all 96,360 rows in ~3s.
  2. Multi-column school ID repair & validation: in the 2015-16 CSV, 78,034 of
     96,360 rows (81%) have COMBOKEY corrupted by Excel scientific notation
     (e.g. 1.00001E+11). Reconstructing ncesid via LEAID.zfill(7) +
     SCHID.zfill(5) (falling back to COMBOKEY only when LEAID/SCHID are absent)
     recovers all 96,360 unique 12-char IDs including valid alphanumeric charter
     LEAIDs (e.g. 06CC00100001) while dropping and logging malformed IDs (PVMap
     #Eval fails silently without fallback or validation).
  3. Dynamic survey year extraction from filenames: raw CRDC tables omit the
     survey year; stat_var_processor filename keys match only exact literal
     filenames, whereas extracting the 4-digit end year (2010-2018) from
     crdc_YYYY-YY_* avoids hardcoding all 7 normalized filenames in the PVMap.

Value-level filtering (dropping negative CRDC sentinels such as -9/-9.00/-6.00/
-5/-5.00 and skipping non-numeric suppression markers such as '‡') is left to
stat_var_processor via #Filter in school_finance_pvmap.csv.
"""

import csv
import glob
import os
import re
import sys

from absl import app
from absl import logging
import pandas as pd

_SCRIPT_PATH = os.path.dirname(os.path.abspath(__file__))
_UTIL_PATH = os.path.join(_SCRIPT_PATH, '../../util/')
if _UTIL_PATH not in sys.path:
    sys.path.append(_UTIL_PATH)

import log_util

_INPUT_DIR = os.path.join(_SCRIPT_PATH, 'input_files')
_PROCESSED_DIR = os.path.join(_SCRIPT_PATH, 'processed_files')
_PVMAP_PATH = os.path.join(_SCRIPT_PATH, 'school_finance_pvmap.csv')

_IDENTIFIER_COLS = frozenset({'NCESID', 'YEAR'})
_ID_INPUT_COLS = frozenset({'LEAID', 'SCHID', 'COMBOKEY', 'NCESID', 'YEAR'})
_INVALID_ID_STRINGS = frozenset({'', 'nan', 'none', 'null', 'na', '<na>'})
_SURVEY_YEAR_RE = re.compile(r'crdc_(\d{4})[-_](?:20)?(\d{2})(?!\d)',
                             re.IGNORECASE)


def load_pv_mapped_columns(pvmap_path: str) -> dict[str, str]:
    """Reads mapped column headers from the PVMap file as {UPPER: canonical}."""
    if not os.path.exists(pvmap_path):
        raise FileNotFoundError(f'PV map file not found at: {pvmap_path}')

    mapped_cols: dict[str, str] = {}
    with open(pvmap_path, 'r', encoding='utf-8-sig', newline='') as f:
        reader = csv.reader(f)
        for row in reader:
            if not row:
                continue
            col_name = row[0].strip()
            if not col_name or col_name.startswith('#'):
                continue
            mapped_cols[col_name.upper()] = col_name

    logging.info(f'Loaded {len(mapped_cols)} mapped keys from {pvmap_path}')
    return mapped_cols


def extract_survey_end_year(filename: str) -> int:
    """Extracts the 4-digit survey end year from a crdc_YYYY-YY_* filename."""
    match = _SURVEY_YEAR_RE.search(os.path.basename(filename))
    if not match:
        raise ValueError(
            f'Cannot extract survey completion year from filename: {filename}')
    start_year = match.group(1)
    end_yy = match.group(2)
    century = start_year[:2]
    end_year = int(f'{century}{end_yy}')
    if end_year < int(start_year):
        end_year += 100
    return end_year


def _pad_id_series(series: pd.Series, width: int) -> pd.Series:
    """Zero-pads valid alphanumeric IDs to width; invalid values become ''."""
    cleaned = (series.fillna('').astype(str).str.strip().str.replace(
        r'\.0$', '', regex=True))
    return cleaned.apply(lambda x: x.zfill(width) if (x and x.lower(
    ) not in _INVALID_ID_STRINGS and x.isalnum() and len(x) <= width) else '')


def _build_ncesid_series(df: pd.DataFrame, col_lookup: dict[str, str],
                         filename: str) -> pd.Series:
    """Builds 12-char ncesid, preferring LEAID+SCHID over COMBOKEY."""
    if 'LEAID' in col_lookup and 'SCHID' in col_lookup:
        leaid = _pad_id_series(df[col_lookup['LEAID']], 7)
        schid = _pad_id_series(df[col_lookup['SCHID']], 5)
        valid_both = (leaid.str.len() == 7) & (schid.str.len() == 5)
        return (leaid + schid).where(valid_both, '')
    if 'NCESID' in col_lookup:
        return _pad_id_series(df[col_lookup['NCESID']], 12)
    if 'COMBOKEY' in col_lookup:
        return _pad_id_series(df[col_lookup['COMBOKEY']], 12)
    raise ValueError(
        f"Cannot resolve 'ncesid' (missing LEAID/SCHID and COMBOKEY) in "
        f'{filename}')


def preprocess_dataframe(df: pd.DataFrame, filename: str,
                         mapped_cols: dict[str, str]) -> pd.DataFrame:
    """Standardizes ncesid/year and prunes unmapped columns for stat_var_processor.

    Raw finance cell values (including decimals, negative sentinels, and
    non-numeric placeholders such as '‡') are preserved as stripped strings so
    stat_var_processor handles value filtering via PVMap #Filter.
    """
    df = df.copy()
    df.columns = [str(col).lstrip('\ufeff').strip() for col in df.columns]
    col_lookup = {col.upper(): col for col in df.columns}

    ncesid = _build_ncesid_series(df, col_lookup, filename)
    survey_year = extract_survey_end_year(filename)

    finance_col_pairs: list[tuple[str, str]] = []
    for col in df.columns:
        upper = col.upper()
        if upper in _IDENTIFIER_COLS:
            continue
        if upper in mapped_cols:
            finance_col_pairs.append((col, mapped_cols[upper]))

    if not finance_col_pairs:
        raise ValueError(f'No PVMap-mapped finance columns found in {filename}')

    out_data: dict[str, pd.Series | str] = {
        'ncesid': ncesid,
        'year': str(survey_year),
    }
    canonical_finance_cols: list[str] = []
    for raw_col, canonical_col in finance_col_pairs:
        out_data[canonical_col] = df[raw_col].fillna('').astype(str).str.strip()
        canonical_finance_cols.append(canonical_col)

    result = pd.DataFrame(out_data)

    initial_rows = len(result)
    result = result[result['ncesid'].str.len() == 12].copy()
    dropped_nces = initial_rows - len(result)
    if dropped_nces > 0:
        logging.warning(
            f"Dropped {dropped_nces} rows with invalid 'ncesid' in {filename}.")

    dropped_cols = len(df.columns) - len(canonical_finance_cols)
    log_util.log_struct(
        'INFO',
        'Preprocessed CRDC school finance dataframe.',
        {
            'filename': filename,
            'year': survey_year,
            'rows_retained': len(result),
            'rows_dropped_invalid_id': dropped_nces,
            'finance_cols_retained': len(canonical_finance_cols),
            'non_finance_cols_dropped': dropped_cols,
        },
    )
    return result


def _read_raw_file(filepath: str,
                   mapped_cols: dict[str, str] | None = None) -> pd.DataFrame:
    """Reads a raw CSV (UTF-8 with latin-1 fallback) or XLSX file as strings."""
    ext = os.path.splitext(filepath)[1].lower()
    if ext == '.csv':
        usecols = None
        if mapped_cols is not None:
            wanted = set(mapped_cols.keys()) | _ID_INPUT_COLS

            def _is_wanted_col(col: str) -> bool:
                return str(col).lstrip('\ufeff').strip().upper() in wanted

            usecols = _is_wanted_col

        try:
            return pd.read_csv(filepath,
                               encoding='utf-8-sig',
                               low_memory=False,
                               dtype=str,
                               usecols=usecols)
        except UnicodeDecodeError:
            logging.info(
                f'UTF-8 decoding failed for {os.path.basename(filepath)}; '
                'falling back to latin-1.')
            return pd.read_csv(filepath,
                               encoding='latin-1',
                               low_memory=False,
                               dtype=str,
                               usecols=usecols)
    if ext == '.xlsx':
        return pd.read_excel(filepath, sheet_name=0, dtype=str)
    raise ValueError(f'Unsupported raw file extension for {filepath}')


def process_file(filepath: str,
                 mapped_cols: dict[str, str],
                 processed_dir: str = _PROCESSED_DIR) -> str:
    """Processes one raw CRDC file and writes its cleaned CSV atomically."""
    filename = os.path.basename(filepath)
    base, ext = os.path.splitext(filename)
    if ext.lower() not in ('.csv', '.xlsx'):
        raise ValueError(f'Unsupported raw file extension for {filepath}')

    os.makedirs(processed_dir, exist_ok=True)
    output_csv_path = os.path.join(processed_dir, f'{base}.csv')
    temp_csv_path = f'{output_csv_path}.tmp'

    logging.info(f'Processing raw file: {filename}')
    try:
        df = _read_raw_file(filepath, mapped_cols=mapped_cols)
        processed_df = preprocess_dataframe(df, filename, mapped_cols)
        if processed_df.empty:
            raise RuntimeError(
                f'No valid rows produced after preprocessing {filename}.')

        processed_df.to_csv(temp_csv_path, index=False, encoding='utf-8')
        os.replace(temp_csv_path, output_csv_path)
        logging.info(f'Wrote processed file: {output_csv_path}')
        return output_csv_path
    except Exception:
        if os.path.exists(temp_csv_path):
            os.remove(temp_csv_path)
        raise


def preprocess_all_files(input_dir: str = _INPUT_DIR,
                         processed_dir: str = _PROCESSED_DIR,
                         pvmap_path: str = _PVMAP_PATH) -> list[str]:
    """Preprocesses all raw crdc_* CSV and XLSX files from input_files/."""
    os.makedirs(processed_dir, exist_ok=True)
    for stale_csv in glob.glob(os.path.join(processed_dir, '*.csv')):
        os.remove(stale_csv)

    mapped_cols = load_pv_mapped_columns(pvmap_path)

    raw_files = sorted(
        glob.glob(os.path.join(input_dir, 'crdc_*.csv')) +
        glob.glob(os.path.join(input_dir, 'crdc_*.xlsx')))
    if not raw_files:
        raise FileNotFoundError(
            f'No raw crdc_*.csv or crdc_*.xlsx files found in {input_dir}')

    logging.info(f'Found {len(raw_files)} raw file(s) in {input_dir}.')
    written_files = [
        process_file(filepath, mapped_cols, processed_dir=processed_dir)
        for filepath in raw_files
    ]

    log_util.log_struct(
        'INFO',
        'CRDC school finance preprocessing finished.',
        {
            'input_dir': input_dir,
            'processed_dir': processed_dir,
            'files_processed': len(written_files),
        },
    )
    return written_files


def main(argv):
    """Main entry point for preprocessing CRDC school finance files."""
    if len(argv) > 1:
        raise app.UsageError('Too many command-line arguments.')
    log_util.configure_logging(enable_cloud_logging=log_util.running_on_cloud())
    logging.set_verbosity(logging.INFO)
    preprocess_all_files()


if __name__ == '__main__':
    app.run(main)
