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
"""Merges per-geography StatVarProcessor Place CSVs into one TMCF-ready CSV.

StatVarProcessor writes CSVs with ``doublequote=False, escapechar='\\\\'`` and
wraps values containing spaces or commas (such as ``[SquareMeter ...]``,
``[LatLong ...]``, multi-valued ``typeOf``, and ``overlapsWith``) in outer
double quotes inside ``format_svobs()``. ``dc-import genmcf`` treats a quoted
bracketed expression as a string literal rather than a typed MCF expression.

This helper reads one or more StatVarProcessor Place CSV files, strips the
outer double quotes on typed/reference columns, ensures string-literal columns
retain MCF quotes (preserving leading zeros in FIPS/GEOID/ANSI codes and
commas in place names), deduplicates by ``dcid``, and writes an RFC-4180 CSV
matching ``gazetteer_places.tmcf``.
"""

import argparse
from collections import OrderedDict
import csv
import glob
import os
import sys
import tempfile
from typing import Dict, List, Optional, Sequence, Tuple

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, '..', '..', '..'))
_UTIL_DIR = os.path.join(_REPO_ROOT, 'util')
for _path in (_REPO_ROOT, _UTIL_DIR):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from util import log_util

PLACE_COLUMNS: Tuple[str, ...] = (
    'dcid',
    'typeOf',
    'name',
    'geoId',
    'usCensusGeoId',
    'ansiCode',
    'censusAreaDescriptionCode',
    'censusFunctionalStatusCode',
    'containedInPlace',
    'overlapsWith',
    'landArea',
    'waterArea',
    'latitude',
    'longitude',
    'location',
    'lowestGrade',
    'highestGrade',
    'combinedStatisticalAreaCode',
    'statisticalAreaType',
)

UNQUOTED_MCF_COLUMNS = frozenset({
    'dcid',
    'typeOf',
    'containedInPlace',
    'overlapsWith',
    'landArea',
    'waterArea',
    'location',
    'lowestGrade',
    'highestGrade',
})

STRING_LITERAL_COLUMNS = frozenset({
    'name',
    'geoId',
    'usCensusGeoId',
    'ansiCode',
    'censusAreaDescriptionCode',
    'censusFunctionalStatusCode',
    'latitude',
    'longitude',
    'combinedStatisticalAreaCode',
    'statisticalAreaType',
})


def _strip_outer_quotes(value: str) -> str:
    """Strips a single matching pair of outer double quotes if present."""
    stripped = value.strip()
    if len(stripped) >= 2 and stripped[0] == '"' and stripped[-1] == '"':
        return stripped[1:-1].strip()
    return stripped


def _ensure_mcf_string_literal(value: str) -> str:
    """Ensures non-empty string values are wrapped in MCF double quotes."""
    stripped = value.strip()
    if not stripped:
        return ''
    if len(stripped) >= 2 and stripped[0] == '"' and stripped[-1] == '"':
        return stripped
    return f'"{stripped}"'


def normalize_place_row(raw_row: Dict[str, str]) -> Dict[str, str]:
    """Normalizes one StatVarProcessor Place CSV row for ``gazetteer_places.tmcf``.

    Workaround for [rule-svp-no-preprocess]: StatVarProcessor writes CSVs with
    ``doublequote=False, escapechar='\\\\'``, while ``file_util.file_load_csv_dict``
    in ``stat_var_test_runner.py`` reads CSVs without ``escapechar='\\\\'``. To
    keep SVP CSV regression fixtures parseable, PV maps encode literal commas in
    ``name`` as ``&#44;`` and separate multi-value references in ``typeOf`` and
    ``overlapsWith`` with ``;``, which this post-processor restores to ``,``.
    """
    normalized: Dict[str, str] = {}
    for col in PLACE_COLUMNS:
        val = (raw_row.get(col) or '').strip()
        if not val:
            normalized[col] = ''
        elif col in UNQUOTED_MCF_COLUMNS:
            unquoted = _strip_outer_quotes(val)
            if col in ('typeOf', 'overlapsWith'):
                tokens = [
                    tok.strip()
                    for tok in unquoted.replace(';', ',').split(',')
                    if tok.strip()
                ]
                normalized[col] = ','.join(tokens)
            else:
                normalized[col] = unquoted
        elif col in STRING_LITERAL_COLUMNS:
            restored = val.replace('&#44;', ',') if col == 'name' else val
            normalized[col] = _ensure_mcf_string_literal(restored)
        else:
            normalized[col] = val
    return normalized


def _resolve_input_paths(input_patterns: str) -> List[str]:
    """Expands comma-separated file paths/globs into sorted unique existing files."""
    resolved: List[str] = []
    seen = set()
    for token in input_patterns.split(','):
        pattern = token.strip()
        if not pattern:
            continue
        matches = sorted(glob.glob(pattern))
        if not matches and os.path.isfile(pattern):
            matches = [pattern]
        for path in matches:
            abs_path = os.path.abspath(path)
            if abs_path not in seen and os.path.isfile(abs_path):
                seen.add(abs_path)
                resolved.append(abs_path)
    return resolved


def _merge_row(
    existing: Dict[str, str],
    incoming: Dict[str, str],
    dcid: str,
) -> Tuple[Dict[str, str], bool]:
    """Merges an incoming row with an existing row for the same ``dcid``.

    Returns:
        (merged_row, updated) where ``updated`` is True if any empty field in
        ``existing`` was filled from ``incoming``.
    Raises:
        ValueError: If non-empty values conflict for any property.
    """
    merged = dict(existing)
    updated = False
    for col in PLACE_COLUMNS:
        old_val = existing.get(col, '')
        new_val = incoming.get(col, '')
        if not new_val:
            continue
        if not old_val:
            merged[col] = new_val
            updated = True
        elif old_val != new_val:
            raise ValueError(f'Conflicting values for {dcid} column {col!r}: '
                             f'{old_val!r} vs {new_val!r}')
    return merged, updated


def merge_places_csv(
    input_csvs: str,
    output_csv: str,
    counters_output: Optional[str] = None,
) -> Dict[str, int]:
    """Merges multiple StatVarProcessor Place CSVs into one RFC-4180 CSV."""
    input_files = _resolve_input_paths(input_csvs)
    if not input_files:
        raise FileNotFoundError(
            f'No input Place CSV files matched: {input_csvs}')

    places_by_dcid: 'OrderedDict[str, Dict[str, str]]' = OrderedDict()
    counters: Dict[str, int] = {
        'input-files': len(input_files),
        'input-rows': 0,
        'output-rows': 0,
        'duplicate-dcids-merged': 0,
    }

    for csv_path in input_files:
        with open(csv_path, 'r', encoding='utf-8', newline='') as fp:
            reader = csv.DictReader(
                fp,
                doublequote=False,
                escapechar='\\',
            )
            if reader.fieldnames:
                reader.fieldnames = [
                    name.strip() if name else '' for name in reader.fieldnames
                ]
            if not reader.fieldnames:
                raise ValueError(f'Empty CSV header in {csv_path}')
            if 'dcid' not in reader.fieldnames:
                raise ValueError(f'Missing required column dcid in {csv_path}: '
                                 f'{reader.fieldnames}')
            for line_num, raw_row in enumerate(reader, start=2):
                counters['input-rows'] += 1
                row = normalize_place_row(raw_row)
                dcid = row['dcid']
                type_of = row['typeOf']
                if not dcid or not type_of:
                    raise ValueError(
                        f'Missing dcid or typeOf at {csv_path}:{line_num}: '
                        f'{raw_row}')
                if dcid in places_by_dcid:
                    merged, _ = _merge_row(places_by_dcid[dcid], row, dcid)
                    places_by_dcid[dcid] = merged
                    counters['duplicate-dcids-merged'] += 1
                else:
                    places_by_dcid[dcid] = row

    counters['output-rows'] = len(places_by_dcid)
    if counters['output-rows'] <= 0:
        raise ValueError(
            f'Merged Place CSV produced 0 rows from inputs: {input_files}')

    out_dir = os.path.dirname(os.path.abspath(output_csv))
    os.makedirs(out_dir, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix='.tmp_places_', dir=out_dir)
    os.close(fd)
    try:
        with open(tmp_path, 'w', encoding='utf-8', newline='') as out_fp:
            writer = csv.DictWriter(
                out_fp,
                fieldnames=PLACE_COLUMNS,
                lineterminator='\n',
            )
            writer.writeheader()
            for row in places_by_dcid.values():
                writer.writerow(row)
        os.replace(tmp_path, output_csv)
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise

    if counters_output:
        cnt_dir = os.path.dirname(os.path.abspath(counters_output))
        os.makedirs(cnt_dir, exist_ok=True)
        cnt_fd, cnt_tmp = tempfile.mkstemp(prefix='.tmp_cnt_', dir=cnt_dir)
        os.close(cnt_fd)
        try:
            with open(cnt_tmp, 'w', encoding='utf-8', newline='') as cnt_fp:
                cnt_writer = csv.writer(cnt_fp, lineterminator='\n')
                cnt_writer.writerow(['counter', 'value'])
                for key, val in counters.items():
                    cnt_writer.writerow([key, val])
            os.replace(cnt_tmp, counters_output)
        except Exception:
            if os.path.exists(cnt_tmp):
                os.remove(cnt_tmp)
            raise

    log_util.log_struct(
        'INFO',
        f'Merged {counters["output-rows"]} Place rows from '
        f'{counters["input-files"]} CSV files into {output_csv}',
        counters,
    )
    return counters


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    """Parses command-line flags for Place CSV merging."""
    parser = argparse.ArgumentParser(
        description=
        'Merge StatVarProcessor Place CSVs for gazetteer_places.tmcf.')
    parser.add_argument(
        '--input_csvs',
        required=True,
        help='Comma-separated list of input CSV paths or globs.',
    )
    parser.add_argument(
        '--output_csv',
        required=True,
        help='Destination merged RFC-4180 Place CSV path.',
    )
    parser.add_argument(
        '--counters_output',
        default='',
        help='Optional path to write CSV merge counters.',
    )
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Entrypoint for merging Gazetteer Place CSVs."""
    log_util.configure_logging(True)
    args = parse_args(argv)
    merge_places_csv(
        input_csvs=args.input_csvs,
        output_csv=args.output_csv,
        counters_output=args.counters_output or None,
    )
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
