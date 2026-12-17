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
"""Dynamic discovery and Excel parsing for FBI Hate Crime publication tables."""

import os
import re
from typing import Dict, List, Tuple

import pandas as pd

_YEAR_DIR_PATTERN = re.compile(r'hate_crime_publication_(\d{4})_data$',
                               re.IGNORECASE)
_FOOTNOTE_PATTERN = re.compile(r'^(?:\d+\s+|note:)', re.IGNORECASE)

# Canonical column name mappings keyed by normalized Excel header label.
_COMMON_OFFENSE_COLUMNS: Dict[str, str] = {
    'murder and nonnegligent manslaughter':
        'murder',
    'rape':
        'rape',
    'aggravated assault':
        'aggravated assault',
    'simple assault':
        'simple assault',
    'intimidation':
        'intimidation',
    'human trafficking':
        'trafficking',
    'human trafficking, commercial sex acts':
        'trafficking',
    'human trafficking, involuntary servitude':
        'trafficking involuntary servitude',
    'robbery':
        'robbery',
    'burglary':
        'burglary',
    'larceny-theft':
        'larceny theft',
    'larceny theft':
        'larceny theft',
    'motor vehicle theft':
        'motor vehicle theft',
    'arson':
        'arson',
    'destruction/damage/vandalism':
        'vandalism',
    'crimes against society':
        'crimes against society',
}

_TABLE_COLUMN_MAPS: Dict[str, Dict[str, str]] = {
    '1': {
        'bias motivation': 'bias motivation',
        'incidents': 'incidents',
        'offenses': 'offenses',
        'victims': 'victims',
        'known offenders': 'known offenders',
    },
    '2': {
        'offense type': 'offense type',
        'incidents': 'incidents',
        'offenses': 'offenses',
        'victims': 'victims',
        'known offenders': 'known offenders',
    },
    '3': {
        'offense type':
            'offense type',
        'total offenses':
            'total offenses',
        'white':
            'white',
        'black or african american':
            'black or african american',
        'american indian or alaska native':
            'american indian or alaska native',
        'asian':
            'asian',
        'native hawaiian or other pacific islander':
            'native hawaiian or other pacific islander',
        'multiple':
            'multiple races',
        'group of multiple races':
            'multiple races',
        'unknown race':
            'unknown race',
        'hispanic or latino':
            'hispanic or latino',
        'not hispanic or latino':
            'not hispanic or latino',
        'group of multiple ethnicities':
            'group of multiple ethnicities',
        'unknown ethnicity':
            'unknown ethnicity',
        'unknown offender':
            'unknown offender',
    },
    '4': {
        'bias motivation': 'bias motivation',
        'total offenses': 'total offenses',
        **_COMMON_OFFENSE_COLUMNS,
    },
    '5': {
        'bias motivation':
            'bias motivation',
        'total offenses':
            'total offenses',
        'white':
            'white',
        'black or african american':
            'black or african american',
        'american indian or alaska native':
            'american indian or alaska native',
        'asian':
            'asian',
        'native hawaiian or other pacific islander':
            'native hawaiian or other pacific islander',
        'multiple':
            'multiple races',
        'group of multiple races':
            'multiple races',
        'unknown race':
            'unknown race',
        'hispanic or latino':
            'hispanic or latino',
        'not hispanic or latino':
            'not hispanic or latino',
        'group of multiple ethnicities':
            'group of multiple ethnicities',
        'unknown ethnicity':
            'unknown ethnicity',
        'unknown offender':
            'unknown offender',
    },
    '6': {
        'offense type': 'offense type',
        'total offenses': 'total offenses',
        'individual': 'individual',
        'business/financial institution': 'business',
        'government': 'government',
        'religious organization': 'religious organization',
        'society/public': 'society',
        'other/unknown/multiple': 'other/unknown/multiple',
    },
    '7': {
        'bias motivation': 'bias motivation',
        'total victims': 'total victims',
        'total number of adult victims': 'adult victims',
        'adult victims': 'adult victims',
        'total number of juvenile victims': 'juvenile victims',
        'juvenile victims': 'juvenile victims',
        **_COMMON_OFFENSE_COLUMNS,
    },
    '8': {
        'bias motivation': 'bias motivation',
        'total incidents': 'total incidents',
        'individual': 'individual',
        'business/financial institution': 'business',
        'government': 'government',
        'religious organization': 'religious organization',
        'society/public': 'society',
        'other/unknown/multiple': 'other/unknown/multiple',
    },
    '9': {
        'race/ethnicity/age': 'r/e/a',
        'total': 'total',
    },
    '10': {
        'location': 'location',
        'total incidents': 'total',
        'race/ethnicity/ancestry': 'r/e/a',
        'religion': 'religion',
        'sexual orientation': 'sexual orientation',
        'disability': 'disability',
        'gender': 'gender',
        'gender identity': 'gender identity',
        'multiple-bias incidents': 'multiple',
    },
    '11': {
        'participating state/federal': 'state',
        'participating state/territory/federal': 'state',
        'participating state': 'state',
        'state': 'state',
        'total offenses': 'total offenses',
        **_COMMON_OFFENSE_COLUMNS,
    },
    '12': {
        'participating state/federal': 'state',
        'participating state/territory/federal': 'state',
        'participating state': 'state',
        'state': 'state',
        'number of participating agencies': 'agencies',
        'population covered': 'pop covered',
        'agencies submitting incident reports': 'agencies submitting reports',
        'total number of incidents reported': 'incidents',
    },
    '13': {
        'state': 'state',
        'state/federal': 'state',
        'agency type': 'agency type',
        'agency name': 'agency',
        'agency unit': 'agency unit',
        'campus/unit/office': 'agency unit',
        'race/ethnicity/ancestry': 'r/e/a',
        'religion': 'religion',
        'sexual orientation': 'sexual orientation',
        'disability': 'disability',
        'gender': 'gender',
        'gender identity': 'gender identity',
        '1st quarter': '1st quarter',
        '2nd quarter': '2nd quarter',
        '3rd quarter': '3rd quarter',
        '4th quarter': '4th quarter',
        'population': 'population',
    },
    '14': {
        'state': 'state',
        'state/federal': 'state',
        'agency type': 'agency type',
        'agency name': 'agency',
        'agency unit': 'agency unit',
        'campus/unit/office': 'agency unit',
        '1st quarter': '1st quarter',
        '2nd quarter': '2nd quarter',
        '3rd quarter': '3rd quarter',
        '4th quarter': '4th quarter',
        'population': 'population',
    },
}


def _normalize_header(text: str) -> str:
    """Normalizes an Excel header cell to lowercase without footnote digits."""
    cleaned = re.sub(r'\s+', ' ', str(text)).strip().lower()
    # Strip footnote markers attached to words (e.g., "victims1", "rape3",
    # "servitude2") while preserving ordinals like "1st quarter".
    cleaned = re.sub(r'(?<=[a-z\)\.\-])\d+\b', '', cleaned)
    # Normalize spaces introduced by line breaks around slashes or hyphens.
    cleaned = re.sub(r'\s*/\s*', '/', cleaned)
    cleaned = re.sub(r'\s*-\s*', '-', cleaned)
    cleaned = re.sub(r'\s+', ' ', cleaned).strip()
    return cleaned


def _cell_is_empty(val) -> bool:
    """Returns True if an Excel cell value is NaN or blank whitespace."""
    if pd.isna(val):
        return True
    return str(val).strip() == ''


def discover_table_files(data_dir: str,
                         table_num: str) -> List[Tuple[str, str]]:
    """Discovers per-year Excel files for a given FBI Hate Crime table number.

    Scans ``data_dir`` for subdirectories matching
    ``hate_crime_publication_<YYYY>_data`` and locates the single national
    workbook matching ``Table_<N>_..._<YYYY>.xls(x)`` or
    ``Hate_Crime_Table_<N>_..._<YYYY>.xls(x)``.

    Args:
        data_dir: Base directory holding per-year publication folders.
        table_num: Table number as a string (``'1'`` through ``'14'``).

    Returns:
        Sorted list of ``(year, file_path)`` tuples in ascending year order.

    Raises:
        FileNotFoundError: If ``data_dir`` does not exist or no matching table
            files are found.
        ValueError: If multiple matching workbooks are found for a single year.
    """
    table_num = str(table_num)
    if not os.path.isdir(data_dir):
        raise FileNotFoundError(
            f'Publication data directory does not exist: {data_dir}')

    discovered: List[Tuple[str, str]] = []
    for entry in sorted(os.listdir(data_dir)):
        year_match = _YEAR_DIR_PATTERN.match(entry)
        if not year_match:
            continue
        year = year_match.group(1)
        year_dir = os.path.join(data_dir, entry)
        if not os.path.isdir(year_dir):
            continue

        file_pattern = re.compile(
            rf'^(?:Hate_Crime_)?Table_{re.escape(table_num)}_.*?{year}\.xlsx?$',
            re.IGNORECASE,
        )
        matches = []
        for fname in sorted(os.listdir(year_dir)):
            full_path = os.path.join(year_dir, fname)
            if not os.path.isfile(full_path):
                continue
            if not file_pattern.match(fname):
                continue
            # Exclude per-state cut files if present from earlier extractions
            # (e.g., Table_13_Alabama_..._2020.xlsx). National Tables 13/14
            # always contain "by_State" in their filename.
            if table_num in ('13', '14') and 'by_state' not in fname.lower():
                continue
            matches.append(full_path)

        if not matches:
            raise FileNotFoundError(
                f'No file matched table {table_num} for year {year} '
                f'in {year_dir}')
        if len(matches) > 1:
            raise ValueError(
                f'Multiple files matched table {table_num} for year {year} '
                f'in {year_dir}: {matches}')
        discovered.append((year, matches[0]))

    if not discovered:
        raise FileNotFoundError(
            f'No files found for table {table_num} under {data_dir}')

    discovered.sort(key=lambda item: int(item[0]))
    return discovered


def _find_data_start(raw: pd.DataFrame, table_num: str, file_path: str) -> int:
    """Locates the 0-based row index where data begins."""
    max_scan = min(20, len(raw))
    if table_num in ('1', '2', '3', '4', '5', '6', '7', '8', '10', '11', '12'):
        for idx in range(max_scan):
            val = raw.iloc[idx, 0]
            if not _cell_is_empty(val):
                cleaned = re.sub(r'[\d:]+', '', str(val)).strip().lower()
                if cleaned == 'total':
                    return idx
        raise ValueError(
            f"Could not find 'Total' data start row in table {table_num}: "
            f'{file_path}')

    if table_num == '9':
        for idx in range(max_scan):
            val = raw.iloc[idx, 0]
            if not _cell_is_empty(val) and str(val).strip().lower() == 'race':
                return idx
        raise ValueError(
            f"Could not find 'Race' data start row in table 9: {file_path}")

    if table_num in ('13', '14'):
        header_row = None
        for idx in range(max_scan):
            val = raw.iloc[idx, 0]
            if _cell_is_empty(val):
                continue
            norm = _normalize_header(val)
            if norm in ('state', 'state/federal'):
                header_row = idx
                break
        if header_row is None:
            raise ValueError(
                f"Could not find 'State' header row in table {table_num}: "
                f'{file_path}')
        for idx in range(header_row + 1, min(header_row + 5, len(raw))):
            if not _cell_is_empty(raw.iloc[idx, 0]):
                return idx
        raise ValueError(
            f'Could not find first data row after header row {header_row} in '
            f'table {table_num}: {file_path}')

    raise ValueError(f'Unsupported table number: {table_num}')


def _find_data_end(raw: pd.DataFrame, data_start: int) -> int:
    """Locates the exclusive 0-based row index where data ends (before footers)."""
    data_end = len(raw)
    for idx in range(data_start, len(raw)):
        row = raw.iloc[idx]
        first_cell = row.iloc[0]
        rest_empty = all(_cell_is_empty(v) for v in row.iloc[1:])
        if not _cell_is_empty(first_cell) and rest_empty:
            if _FOOTNOTE_PATTERN.match(str(first_cell).strip()):
                data_end = idx
                break

    # Strip any trailing all-empty rows directly before footnotes or EOF.
    while data_end > data_start:
        if all(_cell_is_empty(v) for v in raw.iloc[data_end - 1]):
            data_end -= 1
        else:
            break

    return data_end


def _extract_canonical_columns(raw: pd.DataFrame, data_start: int,
                               data_end: int, table_num: str,
                               file_path: str) -> Tuple[List[int], List[str]]:
    """Extracts non-empty column indices and maps Excel headers to canonical names."""
    header_rows = [
        idx for idx in range(data_start)
        if sum(not _cell_is_empty(v) for v in raw.iloc[idx]) >= 2
    ]
    if not header_rows:
        raise ValueError(
            f'Could not find header rows before data row {data_start} in '
            f'table {table_num}: {file_path}')

    col_map = _TABLE_COLUMN_MAPS[table_num]
    kept_indices: List[int] = []
    canonical_cols: List[str] = []

    # Track the spanning group header (e.g. "Crimes against persons" vs
    # "Crimes against property") to disambiguate duplicate "Other" columns.
    current_group = ''
    other_count = 0

    for col_idx in range(raw.shape[1]):
        header_cells = [
            _normalize_header(raw.iloc[r, col_idx])
            for r in header_rows
            if not _cell_is_empty(raw.iloc[r, col_idx])
        ]
        # Skip completely empty trailing columns (e.g., col 2 in Table 9).
        if not header_cells:
            data_non_empty = any(not _cell_is_empty(raw.iloc[r, col_idx])
                                 for r in range(data_start, data_end))
            if not data_non_empty:
                continue
            raise ValueError(
                f'Column {col_idx} has data but no header in table {table_num}: '
                f'{file_path}')

        # Update group context from top-level spanning header cells.
        if len(header_rows) >= 2 and not _cell_is_empty(raw.iloc[header_rows[0],
                                                                 col_idx]):
            top_header = _normalize_header(raw.iloc[header_rows[0], col_idx])
            if 'crimes against person' in top_header:
                current_group = 'person'
            elif 'crimes against property' in top_header:
                current_group = 'property'
            elif 'crimes against society' in top_header:
                current_group = 'society'

        leaf_header = header_cells[-1]

        if table_num in ('4', '7', '11') and leaf_header == 'other':
            if current_group == 'person' or (not current_group and
                                             other_count == 0):
                canonical = 'other crimes against person'
            elif current_group == 'property' or (not current_group and
                                                 other_count == 1):
                canonical = 'other crimes against property'
            else:
                raise ValueError(
                    f"Ambiguous 'other' column at index {col_idx} in table "
                    f'{table_num}: {file_path}')
            other_count += 1
        elif leaf_header in col_map:
            canonical = col_map[leaf_header]
        elif table_num in (
                '11', '12') and leaf_header.startswith('participating state'):
            canonical = 'state'
        else:
            raise ValueError(
                f'Unrecognized header {leaf_header!r} (raw={header_cells}) at '
                f'column {col_idx} in table {table_num}: {file_path}')

        kept_indices.append(col_idx)
        canonical_cols.append(canonical)

    return kept_indices, canonical_cols


def _get_excel_engine(file_path: str) -> str:
    """Returns the explicit pandas Excel engine for a workbook extension."""
    ext = os.path.splitext(file_path)[1].lower()
    if ext == '.xls':
        return 'xlrd'
    if ext == '.xlsx':
        return 'openpyxl'
    raise ValueError(
        f'Unsupported Excel file extension {ext!r} for {file_path}')


def read_publication_table(file_path: str, table_num: str) -> pd.DataFrame:
    """Dynamically reads an FBI Hate Crime publication Excel table.

    Auto-detects header rows, data boundaries (stripping footnotes and blank
    trailing rows), and column names from the Excel headers without hardcoded
    per-year row offsets or column positions.

    Args:
        file_path: Path to the ``.xls`` or ``.xlsx`` workbook.
        table_num: Table number as a string (``'1'`` through ``'14'``).

    Returns:
        DataFrame containing the table's data rows with canonical column names.
    """
    table_num = str(table_num)
    if table_num not in _TABLE_COLUMN_MAPS:
        raise ValueError(f'Unsupported table number: {table_num}')

    engine = _get_excel_engine(file_path)
    raw = pd.read_excel(file_path, header=None, engine=engine)
    data_start = _find_data_start(raw, table_num, file_path)
    data_end = _find_data_end(raw, data_start)
    if data_end <= data_start:
        raise ValueError(
            f'No data rows found in table {table_num}: {file_path}')

    kept_indices, canonical_cols = _extract_canonical_columns(
        raw, data_start, data_end, table_num, file_path)

    # Re-read only the exact data slice so pandas preserves native numeric
    # dtypes (matching historical pd.read_excel behavior) without string header
    # or footnote contamination.
    df = pd.read_excel(
        file_path,
        header=None,
        skiprows=data_start,
        nrows=data_end - data_start,
        usecols=kept_indices,
        engine=engine,
    )
    df.columns = canonical_cols
    return df
