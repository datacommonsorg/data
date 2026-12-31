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
"""Filters observation rows whose place DCID is not yet defined in Data Commons.

Used by the stats import (USCensusGeos_SurfaceArea) when Place ingestion
(USCensusGazetteer_Places) is decoupled and newer Census Gazetteer releases
introduce places not yet present in the target Data Commons Knowledge Graph.

Reuses the MCF/DC-API utilities from ``tools/statvar_importer/mcf_filter.py``
(``mcf_file_util.strip_namespace``, ``mcf_file_util.load_mcf_nodes``, and
``dc_api_wrapper.dc_api_is_defined_dcid``). Uses ``dc_api_is_defined_dcid``
(which queries only ``typeOf``) rather than ``mcf_filter.drop_existing_mcf_nodes``
(which fetches all properties ``->*`` and drops existing nodes) so checking
~220K US Census places stays lightweight while retaining only defined places.
"""

import argparse
import concurrent.futures
import csv
import math
import os
import sys
import tempfile
from typing import Dict, List, Optional, Sequence, Set

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, '..', '..', '..'))
_SVP_DIR = os.path.join(_REPO_ROOT, 'tools', 'statvar_importer')
_UTIL_DIR = os.path.join(_REPO_ROOT, 'util')
for _path in (_REPO_ROOT, _SVP_DIR, _UTIL_DIR):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from tools.statvar_importer import mcf_file_util
from util import dc_api_wrapper
from util import log_util
from util import redaction


def _atomic_write_text(dest_path: str, lines: Sequence[str]) -> None:
    """Writes newline-delimited lines to dest_path atomically."""
    dest_dir = os.path.dirname(os.path.abspath(dest_path))
    os.makedirs(dest_dir, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix='.tmp_filter_', dir=dest_dir)
    os.close(fd)
    try:
        with open(tmp_path, 'w', encoding='utf-8', newline='\n') as fp:
            for line in lines:
                fp.write(f'{line}\n')
        os.replace(tmp_path, dest_path)
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


def _atomic_write_counters(dest_path: str, counters: Dict[str, int]) -> None:
    """Writes CSV counters atomically."""
    dest_dir = os.path.dirname(os.path.abspath(dest_path))
    os.makedirs(dest_dir, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix='.tmp_cnt_', dir=dest_dir)
    os.close(fd)
    try:
        with open(tmp_path, 'w', encoding='utf-8', newline='') as fp:
            writer = csv.writer(fp, lineterminator='\n')
            writer.writerow(['counter', 'value'])
            for key, val in counters.items():
                writer.writerow([key, val])
        os.replace(tmp_path, dest_path)
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


def load_known_defined_places(defined_places_mcf: str) -> Set[str]:
    """Loads stripped node DCIDs from MCF files/globs to skip API lookups."""
    if not defined_places_mcf or not defined_places_mcf.strip():
        return set()
    nodes = mcf_file_util.load_mcf_nodes(defined_places_mcf)
    return {
        mcf_file_util.strip_namespace(dcid)
        for dcid in nodes.keys()
        if dcid and mcf_file_util.strip_namespace(dcid)
    }


def collect_unique_places(input_csv: str, place_column: str) -> Set[str]:
    """Collects unique stripped place DCIDs from input_csv."""
    if not os.path.isfile(input_csv):
        raise FileNotFoundError(f'Input CSV not found: {input_csv}')
    unique_places: Set[str] = set()
    with open(input_csv, 'r', encoding='utf-8', newline='') as fp:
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
            raise ValueError(f'Empty CSV header in {input_csv}')
        if place_column not in reader.fieldnames:
            raise ValueError(
                f'Place column {place_column!r} not found in {input_csv}: '
                f'{reader.fieldnames}')
        for row in reader:
            raw_place = (row.get(place_column) or '').strip()
            if raw_place:
                unique_places.add(mcf_file_util.strip_namespace(raw_place))
    return unique_places


def check_defined_places(
    dcids: Sequence[str],
    api_config: Dict[str, object],
    max_workers: int = 4,
) -> Dict[str, bool]:
    """Checks DCID existence via ``dc_api_wrapper.dc_api_is_defined_dcid``."""
    sorted_dcids = sorted({d for d in dcids if d})
    if not sorted_dcids:
        return {}

    workers = max(1, int(max_workers))
    # Avoid concurrent SQLite/session patching if HTTP caching is enabled.
    if api_config.get('dc_api_use_cache', False):
        workers = 1

    if workers == 1 or len(sorted_dcids) <= int(
            api_config.get('dc_api_batch_size', 500)):
        return dc_api_wrapper.dc_api_is_defined_dcid(sorted_dcids,
                                                     dict(api_config))

    chunk_size = max(1, math.ceil(len(sorted_dcids) / workers))
    chunks: List[List[str]] = [
        sorted_dcids[i:i + chunk_size]
        for i in range(0, len(sorted_dcids), chunk_size)
    ]
    results: Dict[str, bool] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(chunks)) as pool:
        futures = [
            pool.submit(dc_api_wrapper.dc_api_is_defined_dcid, chunk,
                        dict(api_config)) for chunk in chunks
        ]
        for future in concurrent.futures.as_completed(futures):
            chunk_result = future.result()
            if not isinstance(chunk_result, dict):
                raise RuntimeError(
                    'dc_api_is_defined_dcid returned unexpected response type: '
                    f'{type(chunk_result).__name__}')
            results.update(chunk_result)
    return results


def filter_csv_by_defined_places(
    input_csv: str,
    output_csv: str,
    place_column: str = 'observationAbout',
    defined_places_mcf: str = '',
    dc_api_root: str = '',
    batch_size: int = 500,
    max_workers: int = 4,
    retries: int = 5,
    retry_secs: int = 10,
    use_cache: bool = False,
    max_drop_fraction: float = 0.05,
    dropped_places_output: Optional[str] = None,
    counters_output: Optional[str] = None,
) -> Dict[str, int]:
    """Filters rows in input_csv whose place DCID is undefined in KG."""
    if not 0.0 <= max_drop_fraction <= 1.0:
        raise ValueError(
            f'--max_drop_fraction must be between 0.0 and 1.0, got '
            f'{max_drop_fraction}')

    unique_places = collect_unique_places(input_csv, place_column)
    if not unique_places:
        raise ValueError(
            f'No non-empty {place_column!r} values found in {input_csv}')

    preknown_places = load_known_defined_places(defined_places_mcf)
    places_to_query = sorted(unique_places - preknown_places)

    api_config: Dict[str, object] = {
        'dc_api_batch_size': max(1, int(batch_size)),
        'dc_api_retries': max(1, int(retries)),
        'dc_api_retry_secs': max(0, int(retry_secs)),
        'dc_api_use_cache': bool(use_cache),
    }
    if dc_api_root:
        api_config['dc_api_root'] = dc_api_root

    log_util.log_struct(
        'INFO',
        f'Checking existence of {len(places_to_query)} unique places in KG '
        f'({len(preknown_places)} pre-loaded from local MCF)',
        {
            'unique_places': len(unique_places),
            'preknown_places': len(preknown_places),
            'places_to_query': len(places_to_query),
            'dc_api_root': (dc_api_root or os.environ.get('DC_API_ROOT', '') or
                            'https://api.datacommons.org'),
            'batch_size': api_config['dc_api_batch_size'],
            'max_workers': max_workers,
        },
    )

    try:
        api_status = check_defined_places(
            places_to_query,
            api_config=api_config,
            max_workers=max_workers,
        )
    except Exception as exc:
        safe_err = redaction.redact_text(str(exc))
        log_util.log_struct(
            'ERROR',
            f'Failed querying Data Commons API for place existence: '
            f'{safe_err}',
            {'error': safe_err},
        )
        raise RuntimeError(
            f'Failed querying Data Commons API for place existence: '
            f'{safe_err}') from exc

    defined_places = set(preknown_places & unique_places)
    undefined_places: List[str] = []
    for dcid in places_to_query:
        if api_status.get(dcid, False):
            defined_places.add(dcid)
        else:
            undefined_places.append(dcid)
    undefined_places.sort()
    undefined_set = set(undefined_places)

    drop_fraction = len(undefined_places) / len(unique_places)
    if drop_fraction > max_drop_fraction:
        sample = undefined_places[:20]
        msg = (f'Refusing to filter {len(undefined_places)}/'
               f'{len(unique_places)} places ({drop_fraction:.2%}), exceeding '
               f'--max_drop_fraction={max_drop_fraction:.2%}. '
               f'Sample undefined places: {sample}')
        log_util.log_struct(
            'ERROR',
            msg,
            {
                'undefined_places': len(undefined_places),
                'unique_places': len(unique_places),
                'drop_fraction': drop_fraction,
                'max_drop_fraction': max_drop_fraction,
                'sample_undefined_places': sample,
            },
        )
        raise RuntimeError(msg)

    input_rows = 0
    output_rows = 0
    dropped_rows = 0

    out_dir = os.path.dirname(os.path.abspath(output_csv))
    os.makedirs(out_dir, exist_ok=True)
    fd, tmp_out = tempfile.mkstemp(prefix='.tmp_filtered_', dir=out_dir)
    os.close(fd)
    try:
        with open(input_csv, 'r', encoding='utf-8', newline='') as in_fp:
            reader = csv.DictReader(
                in_fp,
                doublequote=False,
                escapechar='\\',
            )
            if reader.fieldnames:
                reader.fieldnames = [
                    name.strip() if name else '' for name in reader.fieldnames
                ]
            fieldnames = list(reader.fieldnames or [])
            with open(tmp_out, 'w', encoding='utf-8', newline='') as out_fp:
                writer = csv.DictWriter(
                    out_fp,
                    fieldnames=fieldnames,
                    doublequote=False,
                    escapechar='\\',
                    lineterminator='\n',
                )
                writer.writeheader()
                for row in reader:
                    input_rows += 1
                    raw_place = (row.get(place_column) or '').strip()
                    stripped = mcf_file_util.strip_namespace(raw_place)
                    if not stripped or stripped in undefined_set:
                        dropped_rows += 1
                        continue
                    writer.writerow(row)
                    output_rows += 1
        os.replace(tmp_out, output_csv)
    except Exception:
        if os.path.exists(tmp_out):
            os.remove(tmp_out)
        raise

    if dropped_places_output is not None:
        _atomic_write_text(dropped_places_output, undefined_places)

    counters: Dict[str, int] = {
        'input-rows': input_rows,
        'output-rows': output_rows,
        'dropped-rows': dropped_rows,
        'unique-places-checked': len(unique_places),
        'defined-places': len(defined_places),
        'undefined-places-dropped': len(undefined_places),
    }
    if counters_output:
        _atomic_write_counters(counters_output, counters)

    log_util.log_struct(
        'INFO',
        f'Filtered undefined places from {input_csv} -> {output_csv}: '
        f'dropped {dropped_rows} rows across {len(undefined_places)} '
        f'undefined places; kept {output_rows} rows.',
        {
            **counters,
            'sample_undefined_places': undefined_places[:20],
        },
    )
    return counters


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    """Parses command-line flags for undefined-place filtering."""
    parser = argparse.ArgumentParser(
        description='Drop observation rows whose place DCID is undefined in KG.'
    )
    parser.add_argument(
        '--input_csv',
        required=True,
        help='Input observation CSV generated by StatVarProcessor.',
    )
    parser.add_argument(
        '--output_csv',
        required=True,
        help='Output filtered CSV path (supports in-place overwrite).',
    )
    parser.add_argument(
        '--place_column',
        default='observationAbout',
        help='CSV column holding the place DCID (default: observationAbout).',
    )
    parser.add_argument(
        '--defined_places_mcf',
        default='',
        help='Optional comma-separated MCF paths/globs with pre-known places.',
    )
    parser.add_argument(
        '--dc_api_root',
        default='',
        help='Optional DC API root override (defaults to DC_API_ROOT env).',
    )
    parser.add_argument(
        '--batch_size',
        type=int,
        default=500,
        help='Number of place DCIDs per DC API batch (default: 500).',
    )
    parser.add_argument(
        '--max_workers',
        type=int,
        default=4,
        help='Max concurrent worker threads for batched DC API calls.',
    )
    parser.add_argument(
        '--retries',
        type=int,
        default=5,
        help='Max retry attempts per DC API batch (default: 5).',
    )
    parser.add_argument(
        '--retry_secs',
        type=int,
        default=10,
        help='Delay in seconds between retries (default: 10).',
    )
    parser.add_argument(
        '--use_cache',
        action='store_true',
        default=False,
        help='Enable requests_cache for DC API calls (forces sequential mode).',
    )
    parser.add_argument(
        '--max_drop_fraction',
        type=float,
        default=0.05,
        help='Fail if fraction of undefined unique places exceeds this value.',
    )
    parser.add_argument(
        '--dropped_places_output',
        default=None,
        help='Optional output path to write sorted dropped place DCIDs.',
    )
    parser.add_argument(
        '--counters_output',
        default='',
        help='Optional CSV path to write filter counters.',
    )
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Entrypoint for undefined-place filtering."""
    log_util.configure_logging(True)
    args = parse_args(argv)
    filter_csv_by_defined_places(
        input_csv=args.input_csv,
        output_csv=args.output_csv,
        place_column=args.place_column,
        defined_places_mcf=args.defined_places_mcf,
        dc_api_root=args.dc_api_root,
        batch_size=args.batch_size,
        max_workers=args.max_workers,
        retries=args.retries,
        retry_secs=args.retry_secs,
        use_cache=args.use_cache,
        max_drop_fraction=args.max_drop_fraction,
        dropped_places_output=args.dropped_places_output,
        counters_output=args.counters_output or None,
    )
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
