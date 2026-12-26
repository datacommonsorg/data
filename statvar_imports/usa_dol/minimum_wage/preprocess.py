# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#    https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Preprocesses raw DOL minimum wage HTML pages into a tidy CSV for SVP.

Why preprocessing cannot be performed in stat_var_processor alone:
1. DOL publishes historical minimum wages (1968-2024) across 6 separate wide
   HTML <table> blocks on /agencies/whd/state/minimum-wage/history, and active
   current-year rates (2026+) as unstructured per-state <h2> prose blocks on
   /agencies/whd/minimum-wage/state; stat_var_processor does not scrape HTML
   prose or join multiple HTML tables.
2. Multi-rate state blocks (NY, OR, NJ, OH) require contextual label matching
   ("(remainder of the state)", "(standard state rate)") to match the historical
   series convention.
3. Post-2024 annual rollover retention automatically carries forward prior
   accepted post-history rows from GCS (source_files/previous_final_data.csv,
   seeded/backed up by post_2024_snapshots.csv) so that when DOL updates
   /minimum-wage/state to a new year (e.g., 2027, 2028+), earlier post-2024
   years are not deleted while /history remains unrevised.
"""

import argparse
import csv
import os
from pathlib import Path
import re
import sys

from absl import logging
from bs4 import BeautifulSoup
import pandas as pd

_SCRIPT_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _SCRIPT_DIR.parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from util import log_util

KEY_COLUMN = 'State or otherjurisdiction'
FEDERAL_COLUMN = 'Federal (FLSA)'

# Maps heading names on /agencies/whd/minimum-wage/state to canonical column
# names expected by us_dol_wages_pvmap.csv.
STATE_HEADING_ALIASES = {
    'Virgin Islands': 'U.S. Virgin Islands',
    'American Samoa': 'AS',
    'Northern Mariana Islands': 'MP',
}

_TRAILING_FOOTNOTE_RE = re.compile(
    r'(?:\s*(?:\([a-z0-9,\s]+\)|\[[a-z0-9,\s]+\]))+$',
    re.IGNORECASE,
)
_CLEAN_NUMBER_RE = re.compile(r'^\d+(?:\.\d+)?$')
_YEAR_PREFIX_RE = re.compile(r'^((?:19|20)\d{2})\b')
_UPDATED_YEAR_RE = re.compile(
    r'Updated\s+[A-Za-z]+\s+\d{1,2},\s+((?:19|20)\d{2})',
    re.IGNORECASE,
)
_FEDERAL_RATE_RE = re.compile(
    r'federal\s+minimum\s+wage\s+of\s+\$([0-9]+(?:\.[0-9]+)?)',
    re.IGNORECASE,
)
_STANDARD_STATE_RATE_RE = re.compile(
    r'\$([0-9]+(?:\.[0-9]+)?)\s*\(\s*standard\s+state\s+rate\s*\)',
    re.IGNORECASE,
)
_REMAINDER_STATE_RATE_RE = re.compile(
    r'\$([0-9]+(?:\.[0-9]+)?)\s*\(\s*remainder\s+of\s+the\s+state\s*\)',
    re.IGNORECASE,
)
_BASIC_MIN_RATE_RE = re.compile(
    r'Basic\s+Minimum\s+Rate\s*\(per\s+hour\)\s*:\s*\$([0-9]+(?:\.[0-9]+)?)',
    re.IGNORECASE,
)

# Minimum number of jurisdictions with numeric rates expected on the live
# /agencies/whd/minimum-wage/state page (50 states + DC + territories minus
# 5 no-law states and AS = ~48). Guards against silent upstream HTML redesigns.
_MIN_EXPECTED_LIVE_RATES = 40


def clean_wage_value(raw_value: str) -> str:
    """Cleans single numeric wage values with leading '$' or footnote suffixes.

    Returns the cleaned numeric string only when stripping leading '$' and
    trailing footnote markers yields a valid single decimal/integer value.
    Ranges (e.g., '5.25-6.15'), multi-rate strings ('$1.15 & $1.60'), malformed
    source typos ('4..65(g,,j)'), and placeholders ('...', 'NA') are returned
    unchanged so stat_var_processor handles them identically to baseline.
    """
    if raw_value is None or pd.isna(raw_value):
        return ''
    text = str(raw_value).strip()
    if not text:
        return text

    candidate = text
    if candidate.startswith('$'):
        candidate = candidate[1:].strip()
    candidate = _TRAILING_FOOTNOTE_RE.sub('', candidate).strip()

    if _CLEAN_NUMBER_RE.match(candidate):
        return candidate
    return text


def _normalize_jurisdiction_header(header: str) -> str:
    collapsed = re.sub(r'\s+', ' ', header).strip().lower()
    if collapsed in ('state or otherjurisdiction',
                     'state or other jurisdiction'):
        return KEY_COLUMN
    return header.strip()


def _extract_year_int(year_label: str) -> int:
    match = _YEAR_PREFIX_RE.match(year_label.strip())
    if not match:
        raise ValueError(f'Unrecognized year label: {year_label!r}')
    return int(match.group(1))


def parse_history_html(html_content: str) -> pd.DataFrame:
    """Parses DOL /state/minimum-wage/history HTML into a Year x State DataFrame.

    Returns a DataFrame whose index is year labels (e.g., '1968 (a)', ...,
    '2024') with index name KEY_COLUMN, and columns are jurisdiction names.
    """
    soup = BeautifulSoup(html_content, 'html.parser')
    tables = soup.find_all('table')
    if not tables:
        raise ValueError('No <table> elements found in DOL history HTML.')

    merged_df: pd.DataFrame | None = None
    seen_jurisdictions: list[str] = []
    seen_set: set[str] = set()
    for idx, table in enumerate(tables):
        rows = []
        for tr in table.find_all('tr'):
            cells = [
                col.get_text().strip() for col in tr.find_all(['td', 'th'])
            ]
            if cells:
                rows.append(cells)
        if len(rows) < 2:
            continue

        headers = [_normalize_jurisdiction_header(h) for h in rows[0]]
        if KEY_COLUMN not in headers:
            raise ValueError(
                f'History table {idx} missing {KEY_COLUMN!r}; got {headers!r}')

        table_df = pd.DataFrame(rows[1:], columns=headers)
        for jurisdiction in table_df[KEY_COLUMN]:
            if jurisdiction not in seen_set:
                seen_set.add(jurisdiction)
                seen_jurisdictions.append(jurisdiction)

        if merged_df is None:
            merged_df = table_df
        else:
            merged_df = pd.merge(
                merged_df,
                table_df,
                on=[KEY_COLUMN],
                how='outer',
                sort=False,
            )

    if merged_df is None or merged_df.empty:
        raise ValueError('Merged DOL history table is empty.')

    merged_df = merged_df.fillna('...')
    # Reindex explicitly: pandas outer merge sorts join keys lexicographically
    # even with sort=False, which would otherwise move Federal (FLSA) out of
    # column 1 and interleave territories alphabetically.
    merged_df = merged_df.set_index(KEY_COLUMN).reindex(seen_jurisdictions)
    year_df = merged_df.transpose()
    year_df.index.name = KEY_COLUMN

    for col in year_df.columns:
        year_df[col] = year_df[col].map(clean_wage_value)

    return year_df


def _extract_state_rate(section_text: str) -> str:
    """Extracts a single hourly minimum wage string from one state prose block.

    Selection rules align with the historical DOL table conventions:
      - No state minimum wage law or special rates -> '...'
      - Explicit '(standard state rate)' label (e.g., Oregon) -> that rate
      - Explicit '(remainder of the state)' label (e.g., New York) -> that rate
      - Otherwise -> first dollar amount after 'Basic Minimum Rate (per hour):'
    """
    lower_text = section_text.lower()
    if ('no state minimum wage law' in lower_text or
            'special minimum wage rates' in lower_text):
        return '...'

    std_match = _STANDARD_STATE_RATE_RE.search(section_text)
    if std_match:
        return std_match.group(1)

    rem_match = _REMAINDER_STATE_RATE_RE.search(section_text)
    if rem_match:
        return rem_match.group(1)

    basic_match = _BASIC_MIN_RATE_RE.search(section_text)
    if basic_match:
        return basic_match.group(1)

    return '...'


def parse_state_minimum_wage_html(
    html_content: str,
    min_expected_rates: int = _MIN_EXPECTED_LIVE_RATES,
) -> tuple[int, dict[str, str]]:
    """Parses DOL /agencies/whd/minimum-wage/state HTML into (year, {place: rate})."""
    soup = BeautifulSoup(html_content, 'html.parser')
    main = soup.find('main') or soup
    main_text = main.get_text(' ', strip=True)

    year_match = _UPDATED_YEAR_RE.search(main_text)
    if not year_match:
        raise ValueError(
            'Could not find "Updated <Month> <Day>, <Year>" in DOL state '
            'minimum wage HTML.')
    effective_year = int(year_match.group(1))

    fed_match = _FEDERAL_RATE_RE.search(main_text)
    if not fed_match:
        raise ValueError(
            'Could not find federal minimum wage rate in DOL state minimum '
            'wage HTML.')
    rates: dict[str, str] = {FEDERAL_COLUMN: fed_match.group(1)}

    numeric_count = 0
    for heading in main.find_all('h2'):
        raw_name = heading.get_text(' ', strip=True).replace('\xa0',
                                                             ' ').strip()
        if not raw_name:
            continue
        canonical_name = STATE_HEADING_ALIASES.get(raw_name, raw_name)

        parts: list[str] = []
        for sibling in heading.find_next_siblings():
            if sibling.name in ('h2', 'h3'):
                break
            parts.append(sibling.get_text(' ', strip=True))
        section_text = ' '.join(' '.join(parts).replace('\xa0', ' ').split())
        if not section_text:
            continue

        rate = _extract_state_rate(section_text)
        rates[canonical_name] = rate
        if _CLEAN_NUMBER_RE.match(rate):
            numeric_count += 1

    if numeric_count < min_expected_rates:
        raise ValueError(
            f'Parsed only {numeric_count} numeric state rates for '
            f'{effective_year} (expected at least {min_expected_rates}). '
            'DOL page structure may have changed.')

    return effective_year, rates


def load_snapshot_rows(
    snapshot_csv: Path,
    min_year: int | None = None,
) -> dict[int, dict[str, str]]:
    """Loads retained annual rows from a snapshot or prior final CSV if present."""
    if not snapshot_csv.is_file():
        return {}

    snapshots: dict[int, dict[str, str]] = {}
    with snapshot_csv.open('r', encoding='utf-8', newline='') as f:
        reader = csv.DictReader(f)
        if not reader.fieldnames or KEY_COLUMN not in reader.fieldnames:
            raise ValueError(
                f'Snapshot CSV {snapshot_csv} missing required {KEY_COLUMN!r} '
                'header.')
        for row in reader:
            year_label = (row.get(KEY_COLUMN) or '').strip()
            if not year_label:
                continue
            year_int = _extract_year_int(year_label)
            if min_year is not None and year_int < min_year:
                continue
            snapshots[year_int] = {
                k: clean_wage_value(v or '')
                for k, v in row.items()
                if k != KEY_COLUMN
            }
    return snapshots


def merge_datasets(
    history_df: pd.DataFrame,
    live_year: int,
    live_rates: dict[str, str],
    snapshot_rows: dict[int, dict[str, str]] | None = None,
) -> pd.DataFrame:
    """Merges /history, retained post-2024 snapshots, and live current-year rates.

    Year precedence (highest to lowest):
      1. DOL /history table (authoritative whenever a year appears there)
      2. Live /minimum-wage/state page (for live_year if absent from /history)
      3. Retained post-2024 snapshots (prevents losing prior post-2024 years on
         annual rollover when DOL updates /minimum-wage/state before /history)
    """
    result = history_df.copy()
    history_years = {_extract_year_int(str(idx)) for idx in result.index}

    extra_rows: dict[int, dict[str, str]] = {}
    for snap_year, snap_data in (snapshot_rows or {}).items():
        if snap_year not in history_years:
            extra_rows[snap_year] = dict(snap_data)

    if live_year not in history_years:
        extra_rows[live_year] = dict(live_rates)

    # Preserve existing column order; append any newly mapped territories (e.g.,
    # MP for Northern Mariana Islands) if they have a numeric rate in extra rows.
    columns = list(result.columns)
    for row_data in extra_rows.values():
        for col, val in row_data.items():
            if col not in columns and _CLEAN_NUMBER_RE.match(val):
                columns.append(col)
                result[col] = '...'

    for year_int in sorted(extra_rows):
        row_data = extra_rows[year_int]
        result.loc[str(year_int)] = [
            row_data.get(col, '...') for col in columns
        ]

    # Sort chronologically by leading 4-digit year while preserving labels like
    # '1968 (a)'.
    ordered_index = sorted(result.index,
                           key=lambda lbl: _extract_year_int(str(lbl)))
    result = result.loc[ordered_index, columns]
    result.index.name = KEY_COLUMN
    return result


def _atomic_write_csv(df: pd.DataFrame, output_csv: Path) -> None:
    """Writes DataFrame to CSV atomically."""
    output_csv.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = output_csv.with_suffix(output_csv.suffix + '.tmp')
    try:
        df.to_csv(tmp_path, index=True, header=True)
        os.replace(tmp_path, output_csv)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def preprocess(
    history_html_path: Path,
    state_html_path: Path,
    output_csv_path: Path,
    snapshot_csv_path: Path | None = None,
    prior_final_csv_path: Path | None = None,
    min_expected_rates: int = _MIN_EXPECTED_LIVE_RATES,
) -> pd.DataFrame:
    """Runs full preprocessing from raw HTML files to input_files/final_data.csv."""
    if not history_html_path.is_file():
        raise FileNotFoundError(
            f'Missing historical HTML input: {history_html_path}')
    if not state_html_path.is_file():
        raise FileNotFoundError(
            f'Missing current-year state HTML input: {state_html_path}')

    history_df = parse_history_html(
        history_html_path.read_text(encoding='utf-8', errors='replace'))
    live_year, live_rates = parse_state_minimum_wage_html(
        state_html_path.read_text(encoding='utf-8', errors='replace'),
        min_expected_rates=min_expected_rates,
    )

    max_history_year = max(
        _extract_year_int(str(idx)) for idx in history_df.index)
    min_retained_year = max_history_year + 1

    seed_rows = (load_snapshot_rows(snapshot_csv_path,
                                    min_year=min_retained_year)
                 if snapshot_csv_path is not None else {})
    prior_gcs_rows = (load_snapshot_rows(prior_final_csv_path,
                                         min_year=min_retained_year)
                      if prior_final_csv_path is not None else {})
    # Precedence across retained sources: prior accepted GCS output overrides
    # the checked-in seed snapshot, while /history and live /minimum-wage/state
    # still take precedence over both in merge_datasets().
    retained_rows = dict(seed_rows)
    retained_rows.update(prior_gcs_rows)

    merged_df = merge_datasets(
        history_df=history_df,
        live_year=live_year,
        live_rates=live_rates,
        snapshot_rows=retained_rows,
    )
    _atomic_write_csv(merged_df, output_csv_path)

    log_util.log_struct(
        'INFO',
        'Preprocessed DOL minimum wage HTML pages into CSV',
        {
            'history_rows': len(history_df),
            'live_year': live_year,
            'snapshot_years': sorted(seed_rows.keys()),
            'prior_gcs_years': sorted(prior_gcs_rows.keys()),
            'retained_years': sorted(retained_rows.keys()),
            'output_rows': len(merged_df),
            'output_columns': len(merged_df.columns),
            'max_year': str(merged_df.index[-1]),
            'output_csv': str(output_csv_path),
        },
    )
    return merged_df


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        '--history_html',
        type=Path,
        default=_SCRIPT_DIR / 'source_files' / 'history.html',
        help='Path to raw DOL historical minimum wage HTML.',
    )
    parser.add_argument(
        '--state_html',
        type=Path,
        default=_SCRIPT_DIR / 'source_files' / 'state_minimum_wage.html',
        help='Path to raw DOL current state minimum wage HTML.',
    )
    parser.add_argument(
        '--snapshot_csv',
        type=Path,
        default=_SCRIPT_DIR / 'post_2024_snapshots.csv',
        help='Optional CSV holding seed/fallback post-2024 annual snapshots.',
    )
    parser.add_argument(
        '--prior_final_csv',
        type=Path,
        default=_SCRIPT_DIR / 'source_files' / 'previous_final_data.csv',
        help='Optional prior accepted final_data.csv downloaded from GCS for '
        'automatic post-history annual rollover retention.',
    )
    parser.add_argument(
        '--output_csv',
        type=Path,
        default=_SCRIPT_DIR / 'input_files' / 'final_data.csv',
        help='Destination path for preprocessed CSV.',
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    log_util.configure_logging(enable_cloud_logging=True)
    logging.set_verbosity(logging.INFO)
    args = _parse_args(argv)
    preprocess(
        history_html_path=args.history_html,
        state_html_path=args.state_html,
        output_csv_path=args.output_csv,
        snapshot_csv_path=args.snapshot_csv,
        prior_final_csv_path=args.prior_final_csv,
    )


if __name__ == '__main__':
    main()
