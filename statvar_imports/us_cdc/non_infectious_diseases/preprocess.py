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
"""Prepares staged CSV inputs for StatVar Processor from the raw CDC NORS export.

Only steps that stat_var_processor.py cannot perform natively are handled here:
1. Filling blank Hospitalizations/Deaths counts with "0" (and stripping
   thousands commas from numeric count strings): stat_var_processor.py skips
   blank value cells and does not evaluate #Eval on empty cells; dropping blank
   cells would delete 15,273 baseline observations (5.43%).
2. Partitioning rows into the three aggregation levels (Transmission Mode,
   Etiology, Etiology Status):
   - Blank-etiology and multi-etiology (semicolon-delimited) rows must be
     included in Transmission Mode totals (excluding multi-etiology rows from
     Transmission Mode deletes 1,452 observations / 0.52%) while being excluded
     from Etiology and Etiology Status levels, and stat_var_processor.py would
     otherwise substring-match individual etiologies inside semicolon-delimited
     cells.
   - stat_var_processor.py multi_value_properties expands a Cartesian product
     across constraint properties, which would emit invalid StatVars combining
     ConfirmedCase/SuspectedCase without an etiology.

All place mapping, country/USA roll-up, YYYY-MM date formatting, sum
aggregation, schema mapping, and StatVar DCID generation are performed by
stat_var_processor.py via the PV maps and config.
"""

import csv
import math
import os
import sys
from typing import Sequence

from absl import app
from absl import flags
from absl import logging

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, '..', '..', '..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from util import log_util

_FLAGS = flags.FLAGS

DEFAULT_INPUT_CSV = os.path.join(_SCRIPT_DIR, 'artifacts',
                                 'CDC_NORS_NonInfectious', 'input_files',
                                 'export.csv')
DEFAULT_STAGED_DIR = os.path.join(_SCRIPT_DIR, 'artifacts',
                                  'CDC_NORS_NonInfectious', 'staged')

_REQUIRED_COLUMNS: tuple[str, ...] = (
    'Year',
    'Month',
    'State',
    'Primary Mode',
    'Etiology',
    'Etiology Status',
    'Illnesses',
    'Hospitalizations',
    'Deaths',
)
_COUNT_COLUMNS: tuple[str, ...] = ('Illnesses', 'Hospitalizations', 'Deaths')
_ZERO_FILL_COUNT_COLUMNS: frozenset[str] = frozenset(
    {'Hospitalizations', 'Deaths'})

STAGED_COLUMNS: tuple[str, ...] = (
    'Year',
    'Month',
    'State',
    'Primary Mode',
    'Etiology',
    'Etiology Status',
    'Illnesses',
    'Hospitalizations',
    'Deaths',
)


def _define_flags() -> None:
    """Defines command-line flags for this script."""
    flags.DEFINE_string(
        'input_csv',
        DEFAULT_INPUT_CSV,
        'Path to the unmodified raw CDC NORS CSV export.',
    )
    flags.DEFINE_string(
        'staged_dir',
        DEFAULT_STAGED_DIR,
        'Directory where staged CSV inputs for stat_var_processor.py are written.',
    )


def _normalize_count(raw_value: str, *, fill_blank_with_zero: bool) -> str:
    """Normalizes a numeric count cell without coercing non-numeric placeholders.

    Step not supported by stat_var_processor.py: blank Hospitalizations/Deaths
    cells are skipped by the processor instead of being defaulted to 0; filling
    blank cells in those two columns matches the legacy production pipeline's
    fillna(0) behavior and prevents deleting 15,273 baseline observations.
    Blank Illnesses cells, non-numeric placeholders (e.g. '-', 'Suppressed'),
    and non-finite values ('NaN', 'inf') are left uncoerced so
    stat_var_processor.py handles or flags them explicitly.
    """
    stripped = raw_value.strip()
    cleaned = stripped.replace(',', '')
    if not cleaned:
        return '0' if fill_blank_with_zero else ''
    try:
        numeric = float(cleaned)
    except ValueError:
        return stripped
    if not math.isfinite(numeric):
        return stripped
    if numeric.is_integer():
        return str(int(numeric))
    return cleaned


def _atomic_write_csv(target_path: str, fieldnames: Sequence[str],
                      rows: Sequence[dict[str, str]]) -> None:
    """Writes rows to target_path atomically using a temporary file."""
    tmp_path = f'{target_path}.tmp.{os.getpid()}'
    try:
        with open(tmp_path, 'w', encoding='utf-8', newline='') as fh:
            writer = csv.DictWriter(fh,
                                    fieldnames=fieldnames,
                                    extrasaction='ignore')
            writer.writeheader()
            writer.writerows(rows)
        os.replace(tmp_path, target_path)
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


def preprocess_nors_csv(
    input_csv: str = DEFAULT_INPUT_CSV,
    staged_dir: str = DEFAULT_STAGED_DIR,
) -> dict[str, int]:
    """Reads the raw NORS CSV and writes the three staged CSV inputs atomically.

    Args:
        input_csv: Path to the raw downloaded export.csv (read-only).
        staged_dir: Output directory for staged CSV files.

    Returns:
        Dictionary with row counts written for each staged input and skipped
        multi/blank etiology counts.
    """
    if not os.path.exists(input_csv):
        raise FileNotFoundError(
            f'Raw CDC NORS CSV not found at {input_csv}. Run download.py first.'
        )

    os.makedirs(staged_dir, exist_ok=True)

    transmission_rows: list[dict[str, str]] = []
    etiology_rows: list[dict[str, str]] = []
    etiology_status_rows: list[dict[str, str]] = []
    blank_etiology_count = 0
    multi_etiology_count = 0

    with open(input_csv, 'r', encoding='utf-8-sig', newline='') as fh:
        reader = csv.DictReader(fh)
        if not reader.fieldnames:
            raise ValueError(f'Raw CDC NORS CSV {input_csv} has no header row.')
        missing_cols = [
            col for col in _REQUIRED_COLUMNS if col not in reader.fieldnames
        ]
        if missing_cols:
            raise ValueError(
                f'Raw CDC NORS CSV {input_csv} is missing required columns '
                f'{missing_cols}; got {reader.fieldnames!r}.')

        for raw_row in reader:
            year = (raw_row.get('Year') or '').strip()
            month = (raw_row.get('Month') or '').strip()
            state = (raw_row.get('State') or '').strip()
            primary_mode = (raw_row.get('Primary Mode') or '').strip()
            if not (year and month and state and primary_mode):
                continue

            row = {
                'Year':
                    year,
                'Month':
                    month,
                'State':
                    state,
                'Primary Mode':
                    primary_mode,
                'Etiology': (raw_row.get('Etiology') or '').strip(),
                'Etiology Status': (raw_row.get('Etiology Status') or
                                    '').strip(),
            }
            for count_col in _COUNT_COLUMNS:
                row[count_col] = _normalize_count(
                    raw_row.get(count_col) or '',
                    fill_blank_with_zero=(count_col
                                          in _ZERO_FILL_COUNT_COLUMNS),
                )

            # Level 1 (Transmission Mode): includes all rows, including rows
            # with blank etiology or semicolon-separated multiple etiologies.
            # Keep the unified 9-column layout with blank Etiology/Status so
            # mapped_columns="2,3,4,5,6" applies uniformly across all passes.
            transmission_rows.append({
                **row,
                'Etiology': '',
                'Etiology Status': '',
            })

            # Levels 2 & 3: single-etiology rows only (matches production scope;
            # stat_var_processor.py cannot prevent substring matching inside
            # semicolon-delimited multi-etiology strings while retaining those
            # same rows for Level 1).
            etiology = row['Etiology']
            if not etiology:
                blank_etiology_count += 1
                continue
            if ';' in etiology:
                multi_etiology_count += 1
                continue

            etiology_rows.append({**row, 'Etiology Status': ''})

            etiology_status = row['Etiology Status']
            if etiology_status and ';' not in etiology_status:
                etiology_status_rows.append(row)

    if not transmission_rows:
        raise ValueError(
            f'No valid outbreak rows produced from raw CDC NORS CSV {input_csv}.'
        )
    if not etiology_rows:
        raise ValueError(
            f'No valid single-etiology rows produced from {input_csv}.')
    if not etiology_status_rows:
        raise ValueError(
            f'No valid etiology-status rows produced from {input_csv}.')

    _atomic_write_csv(
        os.path.join(staged_dir, 'nors_transmission_mode.csv'),
        STAGED_COLUMNS,
        transmission_rows,
    )
    _atomic_write_csv(
        os.path.join(staged_dir, 'nors_etiology.csv'),
        STAGED_COLUMNS,
        etiology_rows,
    )
    _atomic_write_csv(
        os.path.join(staged_dir, 'nors_etiology_status.csv'),
        STAGED_COLUMNS,
        etiology_status_rows,
    )

    stats = {
        'transmission_mode_rows': len(transmission_rows),
        'etiology_rows': len(etiology_rows),
        'etiology_status_rows': len(etiology_status_rows),
        'blank_etiology_rows': blank_etiology_count,
        'multi_etiology_rows': multi_etiology_count,
    }
    log_util.log_struct(
        'INFO',
        'Preprocessed CDC NORS CSV into staged level inputs',
        {
            'input_csv': input_csv,
            'staged_dir': staged_dir,
            **stats,
        },
    )
    logging.info(
        'Preprocessed %s -> %s: transmission_mode=%d, etiology=%d, '
        'etiology_status=%d (blank_etiology=%d, multi_etiology=%d)',
        input_csv,
        staged_dir,
        stats['transmission_mode_rows'],
        stats['etiology_rows'],
        stats['etiology_status_rows'],
        stats['blank_etiology_rows'],
        stats['multi_etiology_rows'],
    )
    return stats


def main(argv: Sequence[str]) -> None:
    del argv
    log_util.configure_logging(enable_cloud_logging=True)
    preprocess_nors_csv(
        input_csv=_FLAGS.input_csv,
        staged_dir=_FLAGS.staged_dir,
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
