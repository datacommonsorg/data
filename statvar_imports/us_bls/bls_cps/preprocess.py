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
"""Filter raw BLS CPS TSV to the 8 target LNS* series for StatVar Processor.

Preprocessing rationale (why this step cannot be done in stat_var_processor):
- Step: Row-level allowlist filtering of input_files/raw/ln.data.1.AllData
  (~376 MB, ~9.37M rows spanning ~200,000+ BLS CPS series) to retain only the
  8 seasonally adjusted national LNS* series (~5,048 rows, ~0.05% of the file),
  while trimming fixed-width TSV whitespace padding.
- Reason: stat_var_processor.py supports denylisting enumerated keys via
  #IgnoreRow, but does not support a pre-lookup allowlist to discard ~200,000+
  arbitrary unmapped series IDs before PV-map evaluation. Passing all ~9.37M
  rows directly to stat_var_processor.py would waste hours of CPU time and emit
  tens of millions of unmapped-key warnings.

All schema mapping (series_id -> StatVar properties, observationAbout,
measurementMethod, observationPeriod), date construction (year + period ->
observationDate), 1000x count scaling (#Multiply), and dropping of non-numeric
'-' placeholders are intentionally left to stat_var_processor.py via
bls_cps_pvmap.csv and bls_cps_metadata.csv.
"""

from collections import Counter
import csv
import os
from pathlib import Path
from typing import Dict, Sequence, Tuple

from absl import app
from absl import flags
from absl import logging

_FLAGS = flags.FLAGS

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_RAW_FILE = os.path.join(SCRIPT_DIR, 'input_files', 'raw',
                                'ln.data.1.AllData')
DEFAULT_STAGED_FILE = os.path.join(SCRIPT_DIR, 'input_files', 'staged',
                                   'bls_cps_input.csv')

TARGET_SERIES_IDS = frozenset({
    'LNS11000000',
    'LNS11000000Q',
    'LNS12000000',
    'LNS12000000Q',
    'LNS13000000',
    'LNS13000000Q',
    'LNS14000000',
    'LNS14000000Q',
})

REQUIRED_COLUMNS: Tuple[str, ...] = ('series_id', 'year', 'period', 'value')


def _define_flags() -> None:
    """Define CLI flags when executed as a standalone script."""
    flags.DEFINE_string(
        'raw_file',
        DEFAULT_RAW_FILE,
        'Path to the unmodified raw BLS CPS ln.data.1.AllData TSV file.',
    )
    flags.DEFINE_string(
        'output_file',
        DEFAULT_STAGED_FILE,
        'Path to the staged filtered CSV file for stat_var_processor.py.',
    )


def _resolve_column_indices(header_fields: Sequence[str],
                            raw_file: str) -> Dict[str, int]:
    """Map required column names (case-insensitive, stripped) to TSV indices."""
    col_map: Dict[str, int] = {}
    for idx, name in enumerate(header_fields):
        normalized = name.strip().lower()
        if normalized and normalized not in col_map:
            col_map[normalized] = idx

    missing = [col for col in REQUIRED_COLUMNS if col not in col_map]
    if missing:
        raise ValueError(
            f'Raw BLS CPS file {raw_file} is missing required TSV columns '
            f'{missing}; found columns {sorted(col_map.keys())}')
    return {col: col_map[col] for col in REQUIRED_COLUMNS}


def preprocess_bls_cps(
    raw_file: str = DEFAULT_RAW_FILE,
    output_file: str = DEFAULT_STAGED_FILE,
) -> Dict[str, int]:
    """Stream-filter raw BLS CPS TSV to the 8 target series and write CSV.

    Preserves raw value tokens (including '-' missing-value placeholders) so
    stat_var_processor.py drops non-numeric values without silent conversion.

    Args:
      raw_file: Path to the raw ln.data.1.AllData TSV file.
      output_file: Path to the staged CSV written atomically.

    Returns:
      Dictionary of processing counters: total_rows, matched_rows,
      placeholder_rows.

    Raises:
      FileNotFoundError: If raw_file does not exist.
      ValueError: If raw_file is empty, malformed on target rows, or missing
        any of the 8 expected target series.
    """
    if not os.path.exists(raw_file):
        raise FileNotFoundError(f'Raw BLS CPS input file not found: {raw_file}')

    output_dir = os.path.dirname(os.path.abspath(output_file))
    Path(output_dir).mkdir(parents=True, exist_ok=True)
    tmp_output = f'{output_file}.tmp'

    total_rows = 0
    matched_rows = 0
    placeholder_rows = 0
    series_counts: Counter = Counter()

    try:
        with (open(raw_file, 'r', encoding='utf-8-sig', errors='replace') as
              in_fh, open(tmp_output, 'w', encoding='utf-8',
                          newline='') as out_fh):
            header_line = in_fh.readline()
            if not header_line.strip():
                raise ValueError(f'Raw BLS CPS file {raw_file} is empty.')

            col_idx = _resolve_column_indices(
                header_line.rstrip('\r\n').split('\t'), raw_file)
            sid_idx = col_idx['series_id']
            yr_idx = col_idx['year']
            per_idx = col_idx['period']
            val_idx = col_idx['value']
            min_cols = max(sid_idx, yr_idx, per_idx, val_idx) + 1

            writer = csv.writer(out_fh, lineterminator='\n')
            writer.writerow(REQUIRED_COLUMNS)

            for line_num, raw_line in enumerate(in_fh, start=2):
                if not raw_line.strip():
                    continue
                total_rows += 1
                parts = raw_line.rstrip('\r\n').split('\t')
                if len(parts) <= sid_idx:
                    continue

                series_id = parts[sid_idx].strip().upper()
                if series_id not in TARGET_SERIES_IDS:
                    continue

                if len(parts) < min_cols:
                    raise ValueError(
                        f'Malformed TSV row at {raw_file}:{line_num} for '
                        f'series {series_id}: expected at least {min_cols} '
                        f'tab-separated columns, got {len(parts)}')

                year = parts[yr_idx].strip()
                period = parts[per_idx].strip()
                value = parts[val_idx].strip()

                if value == '-':
                    placeholder_rows += 1

                writer.writerow((series_id, year, period, value))
                matched_rows += 1
                series_counts[series_id] += 1

        missing_series = sorted(TARGET_SERIES_IDS - set(series_counts.keys()))
        if missing_series:
            raise ValueError(
                f'Raw BLS CPS file {raw_file} is missing expected target '
                f'series: {missing_series} (scanned {total_rows} rows, '
                f'matched {matched_rows} rows)')

        os.replace(tmp_output, output_file)
    except Exception:
        if os.path.exists(tmp_output):
            os.remove(tmp_output)
        raise

    logging.info(
        'Preprocess complete: scanned=%d raw rows, matched=%d staged rows '
        '(including %d "-" placeholder rows), series_counts=%s -> %s',
        total_rows,
        matched_rows,
        placeholder_rows,
        dict(sorted(series_counts.items())),
        output_file,
    )
    return {
        'total_rows': total_rows,
        'matched_rows': matched_rows,
        'placeholder_rows': placeholder_rows,
    }


def main(argv: Sequence[str]) -> None:
    del argv
    preprocess_bls_cps(
        raw_file=_FLAGS.raw_file,
        output_file=_FLAGS.output_file,
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
