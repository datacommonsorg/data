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
"""Shards extracted BLS QCEW singlefile CSVs by the 2-char area_fips prefix.

Why this preprocessing step exists outside stat_var_processor.py:
  1. Each QCEW singlefile CSV is ~0.4-2+ GB and expands to tens of millions of
     StatVarObservations. stat_var_processor.py accumulates observations in
     memory to compute ``#Aggregate,sum`` across ``own_code`` for each
     ``(area_fips, industry_code, year, qtr)``. Splitting by the 2-character
     ``area_fips`` prefix keeps every row for a given place in the same shard so
     ownership aggregation stays exact while bounding per-worker memory and
     runtime.
  2. stat_var_processor.py's built-in ``--shard_input_by_column`` only triggers
     under ``--parallelism > 1``, and its ``parallel_process()`` currently calls
     ``task.get()`` inside the submission loop (executing shards sequentially
     rather than concurrently). Sharding here lets ``run.sh`` execute shards
     concurrently across CPU cores with bounded parallelism and deterministic
     ``<prefix>_{quarter,annual}_<year>.csv`` output names.

Rows and headers are copied verbatim; all filtering, mapping, and aggregation
remain in the PV maps and stat_var_processor.py.
"""

import argparse
import csv
import json
import logging
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
from typing import TextIO

_SCRIPT_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _SCRIPT_DIR.parents[2]
_UTIL_DIR = _REPO_ROOT / 'util'
for _path in (str(_REPO_ROOT), str(_UTIL_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from util import log_util

DEFAULT_INPUT_DIR = _SCRIPT_DIR / 'input_files' / 'extracted'
DEFAULT_OUTPUT_DIR = _SCRIPT_DIR / 'input_files' / 'shards'
DEFAULT_SUMMARY_PATH = _SCRIPT_DIR / 'counters' / 'shard_summary.json'

_FREQUENCIES = ('quarter', 'annual')
_YEAR_RE = re.compile(r'^\d{4}$')
_SAFE_PREFIX_RE = re.compile(r'^[A-Za-z0-9]{2}$')


def get_shard_prefix(area_fips: str) -> str:
    """Returns a safe 2-character shard prefix for an area_fips value.

    Four-digit numeric FIPS codes are left-padded with '0' solely for computing
    the shard key so they align with the PV map's ``len(Data) == 4`` handling;
    the row value itself is never modified.
    """
    fips = area_fips.strip().strip('"').strip()
    if len(fips) == 4 and fips.isdigit():
        fips = f'0{fips}'
    prefix = fips[:2]
    if not _SAFE_PREFIX_RE.match(prefix):
        return 'unknown'
    return prefix


def shard_csv_by_prefix(
    input_path: Path,
    output_dir: Path,
    frequency: str,
    year: str,
) -> dict[str, int]:
    """Splits one QCEW singlefile CSV into ``<prefix>_<frequency>_<year>.csv``.

    Args:
        input_path: Path to an extracted QCEW singlefile CSV.
        output_dir: Destination directory for the shard CSV files.
        frequency: Either ``'quarter'`` or ``'annual'``.
        year: Four-digit year string.

    Returns:
        Mapping of shard filename to number of data rows written.
    """
    if frequency not in _FREQUENCIES:
        raise ValueError(
            f'Unsupported frequency {frequency!r}; expected one of '
            f'{_FREQUENCIES}.')
    if not _YEAR_RE.match(year):
        raise ValueError(f'Invalid 4-digit year: {year!r}.')

    output_dir.mkdir(parents=True, exist_ok=True)
    handles: dict[str, TextIO] = {}
    writers: dict[str, csv.writer] = {}
    counts: dict[str, int] = {}
    total_rows = 0

    try:
        with input_path.open('r', encoding='utf-8-sig', newline='') as infile:
            reader = csv.reader(infile)
            try:
                header = next(reader)
            except StopIteration as exc:
                raise ValueError(f'Input CSV is empty: {input_path}') from exc

            normalized = [col.strip().strip('"').lower() for col in header]
            if 'area_fips' not in normalized:
                raise ValueError(
                    f"Missing required 'area_fips' column in {input_path}; "
                    f'header={header}')
            fips_idx = normalized.index('area_fips')

            for line_num, row in enumerate(reader, start=2):
                if not row:
                    continue
                if fips_idx >= len(row):
                    raise ValueError(
                        f'Truncated row at {input_path}:{line_num}: expected '
                        f'at least {fips_idx + 1} columns, got {len(row)}.')

                prefix = get_shard_prefix(row[fips_idx])
                shard_name = f'{prefix}_{frequency}_{year}.csv'
                writer = writers.get(shard_name)
                if writer is None:
                    shard_path = output_dir / shard_name
                    fh = shard_path.open('w', encoding='utf-8', newline='')
                    handles[shard_name] = fh
                    writer = csv.writer(fh)
                    writer.writerow(header)
                    writers[shard_name] = writer
                    counts[shard_name] = 0

                writer.writerow(row)
                counts[shard_name] += 1
                total_rows += 1
                if total_rows % 1_000_000 == 0:
                    logging.info('Sharded %d rows from %s into %d shard(s)...',
                                 total_rows, input_path.name, len(writers))
    finally:
        for fh in handles.values():
            fh.close()

    if total_rows == 0:
        raise ValueError(f'Input CSV contains no data rows: {input_path}')

    log_util.log_struct(
        'INFO',
        'Sharded QCEW singlefile CSV',
        {
            'input_file': input_path.name,
            'frequency': frequency,
            'year': year,
            'total_rows': total_rows,
            'num_shards': len(counts),
        },
    )
    return dict(sorted(counts.items()))


def _swap_directory(staged_dir: Path, target_dir: Path) -> None:
    """Replaces target_dir with staged_dir, restoring on rename failure."""
    target_dir.parent.mkdir(parents=True, exist_ok=True)
    backup_dir: Path | None = None
    if target_dir.exists():
        backup_dir = Path(
            tempfile.mkdtemp(prefix=f'.{target_dir.name}_bak_',
                             dir=target_dir.parent))
        backup_dir.rmdir()
        os.replace(target_dir, backup_dir)
    try:
        os.replace(staged_dir, target_dir)
    except OSError:
        if backup_dir is not None and backup_dir.exists():
            os.replace(backup_dir, target_dir)
        raise
    if backup_dir is not None and backup_dir.exists():
        shutil.rmtree(backup_dir)


def shard_extracted_dir(
    input_dir: Path = DEFAULT_INPUT_DIR,
    output_dir: Path = DEFAULT_OUTPUT_DIR,
    summary_path: Path | None = DEFAULT_SUMMARY_PATH,
) -> dict[str, dict[str, int]]:
    """Shards all extracted quarterly and annual CSVs under ``input_dir``.

    Expects layout ``<input_dir>/{quarter,annual}/<YYYY>/*.csv``. Either
    frequency may be absent (for example, annual averages are not published
    until after Q4 of a year), but at least one CSV must be present overall.

    Returns:
        Nested dict ``{f'{frequency}/{year}': {shard_filename: row_count}}``.
    """
    input_dir = Path(input_dir)
    output_dir = Path(output_dir)
    if not input_dir.is_dir():
        raise FileNotFoundError(
            f'Extracted input directory does not exist: {input_dir}')

    discovered: list[tuple[str, str, Path]] = []
    for freq in _FREQUENCIES:
        freq_dir = input_dir / freq
        if not freq_dir.is_dir():
            continue
        for year_dir in sorted(freq_dir.iterdir()):
            if not year_dir.is_dir():
                continue
            if not _YEAR_RE.match(year_dir.name):
                raise ValueError(
                    f'Unexpected non-year directory under {freq_dir}: '
                    f'{year_dir.name!r}')
            csv_files = sorted(p for p in year_dir.iterdir()
                               if p.is_file() and p.suffix.lower() == '.csv')
            if len(csv_files) != 1:
                raise ValueError(f'Expected exactly 1 CSV in {year_dir}, found '
                                 f'{[p.name for p in csv_files]}.')
            discovered.append((freq, year_dir.name, csv_files[0]))

    if not discovered:
        raise FileNotFoundError(
            f'No extracted QCEW CSV files found under {input_dir}.')

    output_dir.parent.mkdir(parents=True, exist_ok=True)
    staged_dir = Path(
        tempfile.mkdtemp(prefix=f'.{output_dir.name}_tmp_',
                         dir=output_dir.parent))
    summary: dict[str, dict[str, int]] = {}
    try:
        for freq, year, csv_path in discovered:
            counts = shard_csv_by_prefix(
                input_path=csv_path,
                output_dir=staged_dir / freq,
                frequency=freq,
                year=year,
            )
            summary[f'{freq}/{year}'] = counts
        _swap_directory(staged_dir, output_dir)
    finally:
        if staged_dir.exists():
            shutil.rmtree(staged_dir, ignore_errors=True)

    if summary_path is not None:
        summary_path = Path(summary_path)
        summary_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_summary = summary_path.with_suffix(summary_path.suffix + '.tmp')
        tmp_summary.write_text(json.dumps(summary, indent=2, sort_keys=True) +
                               '\n',
                               encoding='utf-8')
        os.replace(tmp_summary, summary_path)

    return summary


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description='Shard extracted BLS QCEW singlefile CSVs by area_fips '
        '2-character prefix.')
    parser.add_argument(
        '--input_dir',
        type=Path,
        default=DEFAULT_INPUT_DIR,
        help='Directory containing extracted/{quarter,annual}/<YYYY>/*.csv.',
    )
    parser.add_argument(
        '--output_dir',
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help='Directory where sharded CSVs are written under {quarter,annual}/.',
    )
    parser.add_argument(
        '--summary_path',
        type=Path,
        default=DEFAULT_SUMMARY_PATH,
        help='Path to write JSON summary of shard row counts.',
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    log_util.configure_logging(enable_cloud_logging=log_util.running_on_cloud())
    logging.getLogger().setLevel(logging.INFO)
    args = _parse_args(argv)
    summary = shard_extracted_dir(
        input_dir=args.input_dir,
        output_dir=args.output_dir,
        summary_path=args.summary_path,
    )
    total_shards = sum(len(v) for v in summary.values())
    total_rows = sum(sum(v.values()) for v in summary.values())
    logging.info('Sharding complete: %d dataset(s), %d shard(s), %d row(s).',
                 len(summary), total_shards, total_rows)


if __name__ == '__main__':
    main()
