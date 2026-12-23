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
"""Lightweight preprocessor converting BLS CPI Excel files into tidy CSVs.

Why this preprocessor is required instead of pure stat_var_processor PV mapping:
  1. In C-CPI-U tables, BLS places the target observation month in the group
     header row ("Unadjusted percent change to Nov. 2026 from--") and the
     baseline month in the sub-header row ("Nov. 2025" for YoY, "Oct. 2026" for
     MoM). stat_var_processor cannot distinguish baseline vs. target rows
     natively, which previously shifted C-CPI-U MoM back 1 month and YoY back 1
     full year.
  2. In CPI-U and CPI-W tables, percent-change columns use date ranges
     ("Nov. 2025- Nov. 2026", "May 2024- May 2025", "Oct. 2026- Nov. 2026")
     alongside "Relative importance Oct. 2026" in column C. Without range-end
     date extraction, YoY columns inherit the prior month's date from column C
     and require hardcoded per-year PVMap keys.
  3. CPI-U workbooks include a second "Regional" sheet and non-imported
     statistical columns ("One Month"/"Twelve Month" effects and standard
     errors) that must be excluded while keeping Sheet 0 (U.S. city average).
"""

import argparse
import csv
from decimal import Decimal
from decimal import InvalidOperation
import logging
import math
import os
import re
import sys
import tempfile

import pandas as pd

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, '..', '..', '..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from util import log_util

_CATEGORIES = ('cpi-u', 'cpi-w', 'c-cpi-u')

_MONTH_MAP = {
    'jan': 1,
    'january': 1,
    'feb': 2,
    'february': 2,
    'mar': 3,
    'march': 3,
    'apr': 4,
    'april': 4,
    'may': 5,
    'jun': 6,
    'june': 6,
    'jul': 7,
    'july': 7,
    'aug': 8,
    'august': 8,
    'sep': 9,
    'sept': 9,
    'september': 9,
    'oct': 10,
    'october': 10,
    'nov': 11,
    'november': 11,
    'dec': 12,
    'december': 12,
}

_MONTH_YEAR_RE = re.compile(
    r'\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|'
    r'jul(?:y)?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|'
    r'dec(?:ember)?)\.?\s+(\d{4})\b',
    re.IGNORECASE,
)

_CCPIU_PCT_GROUP_RE = re.compile(
    r'unadjusted\s+percent\s+change\s+to\s+(.+?)\s+from',
    re.IGNORECASE,
)

_PLACEHOLDER_VALUES = frozenset({'', '-', '–', '—', 'n/a', 'na', 'nan', '..'})
_TRAILING_FOOTNOTE_RE = re.compile(r'(?:\(\d+\))+$')


def _normalize_whitespace(value) -> str:
    if value is None or pd.isna(value):
        return ''
    if hasattr(value, 'strftime'):
        return value.strftime('%b %Y')
    return re.sub(r'\s+', ' ', str(value)).strip()


def _is_valid_indent_level(value) -> bool:
    """Returns True if an Excel Indent Level cell is a non-negative integer."""
    if value is None or isinstance(value, bool) or pd.isna(value):
        return False
    if isinstance(value, int):
        return value >= 0
    if isinstance(value, float):
        return math.isfinite(value) and value.is_integer() and value >= 0
    text = _normalize_whitespace(value)
    if not text:
        return False
    try:
        parsed = float(text)
    except ValueError:
        return False
    return math.isfinite(parsed) and parsed.is_integer() and parsed >= 0


def parse_month_years(text: str) -> list[tuple[int, int]]:
    """Extracts all (year, month) pairs in order from a header string."""
    normalized = _normalize_whitespace(text)
    results = []
    for month_str, year_str in _MONTH_YEAR_RE.findall(normalized):
        month = _MONTH_MAP[month_str.lower()]
        results.append((int(year_str), month))
    return results


def _month_diff(end_ym: tuple[int, int], start_ym: tuple[int, int]) -> int:
    return (end_ym[0] - start_ym[0]) * 12 + (end_ym[1] - start_ym[1])


def _format_ym(ym: tuple[int, int]) -> str:
    return f'{ym[0]:04d}-{ym[1]:02d}'


def format_numeric_value(val) -> str | None:
    """Parses a numeric cell into a clean decimal string, or None if missing."""
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return None
    if isinstance(val, bool):
        return None
    if isinstance(val, int):
        return str(val)
    if isinstance(val, float):
        if not math.isfinite(val):
            return None
        # Round to 6 decimals to eliminate IEEE-754 Excel representation noise
        # (e.g. 336.04000000000002 -> 336.04).
        dec = Decimal(f'{val:.6f}').normalize()
        if dec == 0:
            return '0'
        return format(dec, 'f')

    text = _normalize_whitespace(val)
    if text.lower() in _PLACEHOLDER_VALUES:
        return None
    try:
        dec = Decimal(text)
    except InvalidOperation:
        return None
    if not dec.is_finite():
        return None
    dec = dec.normalize()
    if dec == 0:
        return '0'
    return format(dec, 'f')


def extract_file_sort_key(filename: str) -> tuple[int, int, str]:
    """Sorts Excel files chronologically by YYYYMM embedded in filename."""
    match = re.search(r'(\d{4})(\d{2})\.(?:xls|xlsx)$', filename, re.IGNORECASE)
    if match:
        return (int(match.group(1)), int(match.group(2)), filename)
    return (0, 0, filename)


def _find_header_layout(df: pd.DataFrame) -> tuple[int, bool, int, int]:
    """Locates header row and returns (hdr_row, has_indent_col, cat_col, first_data_col).

  Most BLS workbooks put 'Indent Level' in col 0 and 'Expenditure category' or
  'Item and group' in col 1 (data starts at col 3 after Relative importance).
  Some historical workbooks (e.g., Sep/Oct 2019) omit the Indent Level column
  and place 'Expenditure category' in col 0 (data starts at col 2).
  """
    max_scan = min(15, len(df))
    for idx in range(max_scan):
        c0 = _normalize_whitespace(df.iloc[idx, 0]).lower()
        if c0 == 'indent level':
            return (idx, True, 1, 3)
        if c0 in ('expenditure category', 'item and group'):
            return (idx, False, 0, 2)
    raise ValueError(
        'Could not locate "Indent Level" or "Expenditure category" header row.')


def _fix_ccpiu_january_december_typo(
    ym: tuple[int, int],
    ref_ym: tuple[int, int] | None,
) -> tuple[int, int]:
    """Corrects BLS's 2022-2025 January C-CPI-U header typo ('Dec. YYYY' -> Dec. YYYY-1)."""
    if ref_ym and ref_ym[1] == 1 and ym == (ref_ym[0], 12):
        return (ref_ym[0] - 1, 12)
    return ym


def _resolve_column_specs(
    df: pd.DataFrame,
    hdr_row: int,
    first_data_col: int,
    file_path: str,
    category: str,
) -> list[tuple[int, str, str]]:
    """Maps Excel column indices to (col_idx, canonical_metric, YYYY-MM)."""
    if hdr_row + 1 >= len(df):
        raise ValueError(f'Missing date sub-header row in {file_path}.')

    file_ym_raw = extract_file_sort_key(os.path.basename(file_path))[:2]
    file_ym = file_ym_raw if file_ym_raw != (0, 0) else None

    # Forward-fill merged group headers across hdr_row.
    raw_groups = [_normalize_whitespace(v) for v in df.iloc[hdr_row].tolist()]
    groups = []
    current_group = ''
    for text in raw_groups:
        if text:
            current_group = text
        groups.append(current_group)

    date_cells = [
        _normalize_whitespace(v) for v in df.iloc[hdr_row + 1].tolist()
    ]
    specs = []

    for col_idx in range(first_data_col, len(groups)):
        group = groups[col_idx]
        group_lower = group.lower()
        date_text = date_cells[col_idx] if col_idx < len(date_cells) else ''
        if not date_text:
            continue

        if group_lower == 'unadjusted indexes':
            yms = parse_month_years(date_text)
            if len(yms) == 1:
                ym = yms[0]
                if category == 'c-cpi-u':
                    ym = _fix_ccpiu_january_december_typo(ym, file_ym)
                specs.append((col_idx, 'Unadjusted indexes', _format_ym(ym)))
            else:
                logging.warning(
                    'Skipping unparseable index column in %s col %d: '
                    'group=%r, sub=%r (expected 1 month-year, got %d)',
                    os.path.basename(file_path), col_idx, group, date_text,
                    len(yms))
        elif group_lower == 'seasonally adjusted indexes':
            yms = parse_month_years(date_text)
            if len(yms) == 1:
                specs.append((col_idx, 'Seasonally adjusted indexes',
                              _format_ym(yms[0])))
            else:
                logging.warning(
                    'Skipping unparseable index column in %s col %d: '
                    'group=%r, sub=%r (expected 1 month-year, got %d)',
                    os.path.basename(file_path), col_idx, group, date_text,
                    len(yms))
        elif _CCPIU_PCT_GROUP_RE.search(group):
            # C-CPI-U: target period is in group header; baseline is in Row 5.
            match = _CCPIU_PCT_GROUP_RE.search(group)
            target_yms = parse_month_years(match.group(1))
            baseline_yms = parse_month_years(date_text)
            if len(target_yms) != 1 or len(baseline_yms) != 1:
                raise ValueError(
                    f'Unparseable C-CPI-U percent-change header in {file_path} '
                    f'col {col_idx}: group={group!r}, sub={date_text!r}')
            target_ym = target_yms[0]
            baseline_ym = _fix_ccpiu_january_december_typo(
                baseline_yms[0], target_ym)
            diff = _month_diff(target_ym, baseline_ym)
            if diff == 12:
                specs.append((col_idx, 'Unadjusted percent change YoY',
                              _format_ym(target_ym)))
            elif diff == 1:
                specs.append((col_idx, 'Unadjusted percent change MoM',
                              _format_ym(target_ym)))
            else:
                raise ValueError(
                    f'Unexpected C-CPI-U month span ({diff}) in {file_path} '
                    f'col {col_idx}: group={group!r}, sub={date_text!r}')
        elif group_lower in ('unadjusted percent change',
                             'seasonally adjusted percent change'):
            yms = parse_month_years(date_text)
            if len(yms) != 2:
                raise ValueError(
                    f'Unparseable percent-change range in {file_path} col {col_idx}: '
                    f'group={group!r}, sub={date_text!r}')
            start_ym, end_ym = yms
            diff = _month_diff(end_ym, start_ym)
            if diff == 12 and group_lower == 'unadjusted percent change':
                specs.append((col_idx, 'Unadjusted percent change YoY',
                              _format_ym(end_ym)))
            elif diff == 1 and group_lower == 'unadjusted percent change':
                specs.append((col_idx, 'Unadjusted percent change MoM',
                              _format_ym(end_ym)))
            elif diff == 1 and group_lower == 'seasonally adjusted percent change':
                specs.append((col_idx, 'Seasonally adjusted percent change MoM',
                              _format_ym(end_ym)))
            else:
                logging.warning(
                    'Skipping unmapped percent-change column in %s col %d: '
                    'group=%r, sub=%r (month_diff=%d)',
                    os.path.basename(file_path), col_idx, group, date_text,
                    diff)

    if not specs:
        raise ValueError(f'No CPI observation columns detected in {file_path}.')
    return specs


def parse_excel_file(file_path: str,
                     category: str) -> list[tuple[str, str, str, str]]:
    """Parses Sheet 0 of a BLS CPI Excel workbook into tidy observation tuples.

  Args:
    file_path: Path to a .xls or .xlsx BLS CPI supplemental file.
    category: One of 'cpi-u', 'cpi-w', 'c-cpi-u'.

  Returns:
    List of (category_label, metric, observation_date, numeric_value_str).
  """
    # Read Sheet 0 only (U.S. city average; skips CPI-U's "Regional" sheet).
    engine = 'xlrd' if file_path.lower().endswith('.xls') else 'openpyxl'
    df = pd.read_excel(file_path, sheet_name=0, header=None, engine=engine)
    hdr_row, has_indent_col, cat_col, first_data_col = _find_header_layout(df)
    col_specs = _resolve_column_specs(df, hdr_row, first_data_col, file_path,
                                      category)

    rows = []
    for row_idx in range(hdr_row + 2, len(df)):
        if has_indent_col and not _is_valid_indent_level(df.iloc[row_idx, 0]):
            continue
        cat_label = _normalize_whitespace(df.iloc[row_idx, cat_col])
        if not cat_label:
            continue
        if category == 'c-cpi-u':
            # C-CPI-U has a uniform December 1999=100 unit; footnote suffixes only
            # denote quarterly revisions and change dynamically across releases.
            cat_label = _TRAILING_FOOTNOTE_RE.sub('', cat_label).strip()

        for col_idx, metric, obs_date in col_specs:
            formatted = format_numeric_value(df.iloc[row_idx, col_idx])
            if formatted is None:
                continue
            rows.append((cat_label, metric, obs_date, formatted))

    return rows


def _warn_unmapped_categories(category: str, observed_categories: set[str],
                              pv_map_path: str) -> None:
    """Logs warnings for category labels missing from pv_map_path."""
    if not pv_map_path or not os.path.isfile(pv_map_path):
        return
    pv_keys = set()
    with open(pv_map_path, encoding='utf-8') as f:
        for row in csv.reader(f):
            if not row:
                continue
            key = row[0].strip()
            if key and not key.startswith('#'):
                pv_keys.add(key)

    unmapped = sorted(observed_categories - pv_keys)
    if not unmapped:
        return

    pv_stripped = {
        _TRAILING_FOOTNOTE_RE.sub('', key).strip() for key in pv_keys
    }
    footnote_drift = []
    other_unmapped = []
    for label in unmapped:
        if _TRAILING_FOOTNOTE_RE.sub('', label).strip() in pv_stripped:
            footnote_drift.append(label)
        else:
            other_unmapped.append(label)

    pv_name = os.path.basename(pv_map_path)
    if footnote_drift:
        logging.warning(
            '%d %s category label(s) match %s only after stripping trailing '
            'footnote markers (possible BLS footnote renumbering; verify '
            'base-period unit before updating PVMap): %s', len(footnote_drift),
            category, pv_name, footnote_drift)
    if other_unmapped:
        logging.warning('%d %s category label(s) are not mapped in %s: %s',
                        len(other_unmapped), category, pv_name, other_unmapped)


def preprocess_category(input_category_dir: str,
                        output_csv_path: str,
                        category: str,
                        pv_map_path: str | None = None) -> int:
    """Processes all Excel workbooks for one category chronologically into 1 CSV.

  Later workbooks overwrite earlier ones for the same (Category, Metric, Date)
  so official BLS revisions win, while missing placeholders ('–') in later files
  are skipped and never overwrite valid prior observations.

  Returns:
    Number of deduplicated observations written.
  """
    if not os.path.isdir(input_category_dir):
        raise FileNotFoundError(
            f'Input directory not found for {category}: {input_category_dir}')

    excel_files = sorted(
        (f for f in os.listdir(input_category_dir)
         if re.search(r'\.(?:xls|xlsx)$', f, re.IGNORECASE)),
        key=extract_file_sort_key,
    )
    if not excel_files:
        raise RuntimeError(
            f'No Excel files found for {category} in {input_category_dir}')

    # Deduplicate in chronological order so latest revision wins, and preserve
    # (file_idx, row_seq) so stat_var_processor's aggregate_duplicate_svobs=last
    # receives rows in chronological file order and original workbook row order
    # (preserving tie-breaking when footnotes change or multiple source rows
    # map to one StatVar).
    records: dict[tuple[str, str, str], tuple[int, int, str]] = {}
    for file_idx, fname in enumerate(excel_files):
        full_path = os.path.join(input_category_dir, fname)
        parsed = parse_excel_file(full_path, category)
        for row_seq, (cat_label, metric, obs_date, val) in enumerate(parsed):
            records[(cat_label, metric, obs_date)] = (file_idx, row_seq, val)

    if not records:
        raise RuntimeError(
            f'Zero observations extracted for {category} from {len(excel_files)} '
            f'files in {input_category_dir}.')

    if pv_map_path:
        _warn_unmapped_categories(category,
                                  {cat_label for (cat_label, _, _) in records},
                                  pv_map_path)

    os.makedirs(os.path.dirname(os.path.abspath(output_csv_path)),
                exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(
        dir=os.path.dirname(os.path.abspath(output_csv_path)),
        prefix='.preprocess_',
        suffix='.csv.tmp',
    )
    try:
        with os.fdopen(fd, 'w', newline='', encoding='utf-8') as f:
            writer = csv.writer(f)
            writer.writerow(['Category', 'Metric', 'observationDate', 'Value'])
            ordered = sorted(
                records.items(),
                key=lambda item: (item[1][0], item[1][1]),
            )
            for (cat_label, metric, obs_date), (_, _, val) in ordered:
                writer.writerow([cat_label, metric, obs_date, val])
        os.replace(tmp_path, output_csv_path)
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise

    dates = [obs_date for (_, _, obs_date) in records]
    logging.info('Preprocessed %s: %d files -> %d observations (%s..%s) -> %s',
                 category, len(excel_files), len(records), min(dates),
                 max(dates), output_csv_path)
    return len(records)


def main(argv=None):
    """CLI entry point for preprocessing BLS CPI Excel files into tidy CSVs."""
    log_util.configure_logging(enable_cloud_logging=True)
    logging.getLogger().setLevel(logging.INFO)
    parser = argparse.ArgumentParser(
        description='Preprocess raw BLS CPI Excel files into tidy CSVs.')
    parser.add_argument(
        '--input_dir',
        type=str,
        default=os.path.join(_SCRIPT_DIR, 'input_data'),
        help='Base directory containing cpi-u, cpi-w, and c-cpi-u subfolders.',
    )
    parser.add_argument(
        '--output_dir',
        type=str,
        default=os.path.join(_SCRIPT_DIR, 'preprocessed_data'),
        help='Base output directory for normalized CSV files.',
    )
    parser.add_argument(
        '--categories',
        type=str,
        default=','.join(_CATEGORIES),
        help='Comma-separated list of categories to preprocess.',
    )
    parser.add_argument(
        '--pv_map_dir',
        type=str,
        default=_SCRIPT_DIR,
        help=('Directory containing <category>_pvmap.csv files used to warn '
              'on unmapped or footnote-drifted category labels.'),
    )
    args = parser.parse_args(argv)

    categories = [c.strip() for c in args.categories.split(',') if c.strip()]
    for category in categories:
        in_dir = os.path.join(args.input_dir, category)
        cat_slug = category.replace('-', '_')
        out_csv = os.path.join(args.output_dir, category, f'{cat_slug}.csv')
        pv_map_path = (os.path.join(args.pv_map_dir, f'{cat_slug}_pvmap.csv')
                       if args.pv_map_dir else None)
        preprocess_category(in_dir, out_csv, category, pv_map_path=pv_map_path)


if __name__ == '__main__':
    main()
