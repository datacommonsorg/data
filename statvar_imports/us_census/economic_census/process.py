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
"""Runs stat_var_processor.py concurrently over normalized CSV shards and merges outputs.

Works around tools/statvar_importer/stat_var_processor.py:parallel_process()
blocking serially on each shard (task.get() inside submission loop) and avoids
redundant GCS downloads of --existing_statvar_mcf across worker processes by
staging remote MCFs locally once before fanning out.
"""

from collections import OrderedDict
import concurrent.futures
import csv
import glob
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Dict, List, Optional, Set, Tuple
import zlib

from absl import app
from absl import flags
from absl import logging

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, '..', '..', '..'))
for _path in (_REPO_ROOT, os.path.join(_REPO_ROOT, 'util'),
              os.path.join(_REPO_ROOT, 'tools', 'statvar_importer')):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import file_util
from mcf_file_util import write_mcf_nodes

from statvar_imports.us_census.economic_census.download import CENSUS_DIVISIONS
from statvar_imports.us_census.economic_census.download import get_division_for_geo

FLAGS = flags.FLAGS

_SVP_SCRIPT = os.path.join(_REPO_ROOT, 'tools', 'statvar_importer',
                           'stat_var_processor.py')

_FATAL_ERROR_COUNTERS = (
    'error-statvar-with-dup-svobs',
    'error-mismatched-svobs',
    'dropped-svobs-invalid',
    'dropped-svobs-unresolved-place',
    'dropped-svobs-unresolved-date',
    'dropped-svobs-with-invalid-statvar',
)


def _define_flags() -> None:
    """Defines CLI flags for parallel StatVar Processor execution."""
    flags.DEFINE_string(
        'input_glob',
        os.path.join(_SCRIPT_DIR, 'input_files', 'shards', '*.csv'),
        'Glob pattern or comma-separated paths of normalized input CSV shards.',
    )
    flags.DEFINE_string(
        'pv_map',
        os.path.join(_SCRIPT_DIR, 'us_economic_census_pvmap.csv'),
        'Path(s) to PV map CSV file(s) passed to stat_var_processor.py.',
    )
    flags.DEFINE_string(
        'config_file',
        os.path.join(_SCRIPT_DIR, 'us_economic_census_metadata.csv'),
        'Path to config/metadata CSV file passed to stat_var_processor.py.',
    )
    flags.DEFINE_string(
        'existing_statvar_mcf',
        'gs://unresolved_mcf/scripts/statvar/stat_vars.mcf',
        'Comma-separated existing StatVar MCF paths (local or gs://).',
    )
    flags.DEFINE_string(
        'output_path',
        os.path.join(_SCRIPT_DIR, 'output', 'us_economic_census'),
        'Output file prefix for merged or per-division .csv/.tmcf and shared '
        '_stat_vars.mcf.',
    )
    flags.DEFINE_string(
        'output_counters',
        os.path.join(_SCRIPT_DIR, 'counters',
                     'us_economic_census_counters.csv'),
        'Path to merged counters CSV file.',
    )
    flags.DEFINE_integer(
        'workers',
        0,
        'Max parallel stat_var_processor.py worker processes (0 = auto).',
    )
    flags.DEFINE_integer(
        'max_rows_per_shard',
        60000,
        'Maximum data rows per worker shard before splitting by LOCATION_DCID '
        'hash to prevent large-state stragglers (0 disables splitting).',
    )
    flags.DEFINE_boolean(
        'shard_output_by_division',
        True,
        'If True, emit deterministic per-US-Census-Division .csv and .tmcf '
        'files (<output_path>_<division>.csv/.tmcf) matching manifest.json '
        'import_inputs so genmcf, differ, and validation run per shard.',
    )
    flags.DEFINE_integer(
        'log_level',
        0,
        'Log level forwarded to stat_var_processor.py.',
    )
    flags.DEFINE_integer(
        'log_every_n',
        10000,
        'Log sampling interval forwarded to stat_var_processor.py.',
    )


_POP_TYPE_RE = re.compile(r'^populationType:\s*(?:dcid:|dcs:)?(\S+)',
                          re.MULTILINE)


def _strip_dc_namespace(value: str) -> str:
    """Strips optional dcid:/dcs: prefix from a Data Commons identifier."""
    cleaned = value.strip().strip('"\'')
    for prefix in ('dcid:', 'dcs:'):
        if cleaned.startswith(prefix):
            return cleaned[len(prefix):]
    return cleaned


def _extract_pvmap_population_types(pv_map: str) -> Set[str]:
    """Extracts all populationType values declared across PV map CSV files."""
    pop_types: Set[str] = set()
    for raw_path in pv_map.split(','):
        path = raw_path.strip()
        if not path or not os.path.exists(path):
            continue
        with open(path, 'r', encoding='utf-8', newline='') as fp:
            for row in csv.reader(fp):
                if not row or row[0].strip().startswith('#'):
                    continue
                for idx in range(1, len(row) - 1, 2):
                    if row[idx].strip() == 'populationType':
                        val = _strip_dc_namespace(row[idx + 1])
                        if val and '{' not in val:
                            pop_types.add(val)
    return pop_types


def _filter_mcf_by_population_types(
        src_path: str, dst_path: str,
        population_types: Set[str]) -> Tuple[int, int]:
    """Filters an MCF file to nodes matching population_types (or non-SV nodes).

    Preserves every node whose populationType is in population_types and any
    node without a populationType property, dropping unrelated StatVars so each
    SVP worker loads a compact MCF in ~2s instead of ~50s.
    """
    kept = 0
    total = 0

    def _flush(block_lines: List[str], out_fp) -> None:
        nonlocal kept, total
        if not block_lines:
            return
        text = ''.join(block_lines)
        if not text.strip():
            return
        total += 1
        match = _POP_TYPE_RE.search(text)
        if match is None or match.group(1).strip('"\'') in population_types:
            out_fp.write(text)
            if not text.endswith('\n\n'):
                out_fp.write('\n')
            kept += 1

    with open(src_path,
              'r', encoding='utf-8') as fin, open(dst_path,
                                                  'w',
                                                  encoding='utf-8') as fout:
        block: List[str] = []
        for line in fin:
            if not line.strip():
                _flush(block, fout)
                block = []
            else:
                block.append(line)
        _flush(block, fout)
    return kept, total


def _resolve_input_shards(input_glob: str) -> List[str]:
    """Expands comma-separated globs/paths into a sorted list of shard files."""
    shards: List[str] = []
    for pattern in input_glob.split(','):
        pattern = pattern.strip()
        if not pattern:
            continue
        if not os.path.isabs(pattern):
            pattern = os.path.join(_SCRIPT_DIR, pattern)
        shards.extend(glob.glob(pattern))
    shards = sorted(set(shards))
    if not shards:
        raise FileNotFoundError(
            f'No input CSV shards matched --input_glob={input_glob!r}')
    return shards


def _balance_shards(
    shards: List[str],
    work_dir: str,
    max_rows_per_shard: int = 60000,
) -> List[str]:
    """Splits oversized shards by LOCATION_DCID hash and sorts largest-first.

    Partitioning by LOCATION_DCID keeps all rows for a (year, place) in the
    same sub-shard so StatVar Processor duplicate/conflict checks stay intact.
    """
    balanced: List[Tuple[int, str]] = []
    split_dir = os.path.join(work_dir, 'split_shards')

    for shard_path in shards:
        with open(shard_path, 'r', encoding='utf-8', newline='') as fp:
            header_line = fp.readline()
            if not header_line:
                continue
            row_count = sum(1 for _ in fp)
        if row_count == 0:
            continue
        if max_rows_per_shard <= 0 or row_count <= max_rows_per_shard:
            balanced.append((row_count, shard_path))
            continue

        num_parts = math.ceil(row_count / max_rows_per_shard)
        os.makedirs(split_dir, exist_ok=True)
        stem = os.path.splitext(os.path.basename(shard_path))[0]
        part_paths = [
            os.path.join(split_dir, f'{stem}_p{idx:02d}.csv')
            for idx in range(num_parts)
        ]
        part_counts = [0] * num_parts
        part_fps = [
            open(path, 'w', encoding='utf-8', newline='') for path in part_paths
        ]
        try:
            for part_fp in part_fps:
                part_fp.write(header_line)
            header_cols = next(csv.reader([header_line]))
            loc_idx = (header_cols.index('LOCATION_DCID')
                       if 'LOCATION_DCID' in header_cols else 1)
            with open(shard_path, 'r', encoding='utf-8', newline='') as fp:
                fp.readline()
                for line in fp:
                    cols = next(csv.reader([line]))
                    key = cols[loc_idx] if loc_idx < len(cols) else line
                    part_idx = zlib.crc32(key.encode('utf-8')) % num_parts
                    part_fps[part_idx].write(line)
                    part_counts[part_idx] += 1
        finally:
            for part_fp in part_fps:
                part_fp.close()

        for count, part_path in zip(part_counts, part_paths):
            if count > 0:
                balanced.append((count, part_path))
            elif os.path.exists(part_path):
                os.remove(part_path)

    # Largest-processing-time-first scheduling minimizes parallel tail latency.
    balanced.sort(key=lambda item: (-item[0], item[1]))
    return [path for _, path in balanced]


def _stage_existing_statvar_mcfs(
    existing_mcf: str,
    staging_dir: str,
    population_types: Optional[Set[str]] = None,
) -> str:
    """Downloads remote gs:// MCFs once and pre-filters to relevant pop types."""
    if not existing_mcf:
        return ''
    staged_paths: List[str] = []
    for idx, raw_path in enumerate(existing_mcf.split(',')):
        path = raw_path.strip()
        if not path:
            continue
        if path.startswith('gs://'):
            local_name = f'existing_statvars_{idx}_{os.path.basename(path)}'
            local_path = os.path.join(staging_dir, local_name)
            logging.info('Staging remote %s locally to %s...', path, local_path)
            file_util.file_copy(path, local_path)
            src_path = local_path
        else:
            if not os.path.isabs(path):
                path = os.path.join(_SCRIPT_DIR, path)
            src_path = path

        if population_types and os.path.exists(src_path):
            filtered_name = (
                f'filtered_existing_statvars_{idx}_{os.path.basename(src_path)}'
            )
            filtered_path = os.path.join(staging_dir, filtered_name)
            kept, total = _filter_mcf_by_population_types(
                src_path, filtered_path, population_types)
            logging.info(
                'Filtered %s to %d/%d nodes matching populationTypes %s',
                os.path.basename(src_path),
                kept,
                total,
                sorted(population_types),
            )
            if src_path.startswith(staging_dir) and src_path != filtered_path:
                os.remove(src_path)
            staged_paths.append(filtered_path)
        else:
            staged_paths.append(src_path)
    return ','.join(staged_paths)


def _create_worker_config(config_file: str, work_dir: str) -> str:
    """Creates a worker metadata CSV that defers DC API filtering to Pass 2.

    Parallel shard workers still resolve existing StatVar DCIDs locally via
    --existing_statvar_mcf while disabling per-shard DC API lookups
    (output_only_new_statvars and generate_schema_mcf, which run once in Pass 2
    on the deduplicated StatVar union). Also disables resolve_places (places are
    pre-resolved in download.py), reconcile_nodes (canonical DCIDs come from
    --existing_statvar_mcf and the PV map; running reconciliation after Pass 1
    CSVs are written could desync CSV variableMeasured values), and spell_check
    (diagnostic-only), and clears dc_api_key/maps_api_key so
    stat_var_processor.py:setup_config() does not re-enable resolve_places=True.
    """
    worker_cfg = os.path.join(work_dir, 'worker_metadata.csv')
    with open(config_file, 'r', encoding='utf-8') as src:
        content = src.read()
    if content and not content.endswith('\n'):
        content += '\n'
    overrides = ('reconcile_nodes,False\n'
                 'output_only_new_statvars,False\n'
                 'generate_schema_mcf,False\n'
                 'spell_check,False\n'
                 'resolve_places,False\n'
                 'dc_api_key,""\n'
                 'maps_api_key,""\n')
    with open(worker_cfg, 'w', encoding='utf-8') as dst:
        dst.write(content + overrides)
    return worker_cfg


def _format_worker_error(stderr: str, stdout: str, max_lines: int = 40) -> str:
    """Extracts the relevant error tail, stripping Counters.__del__ shutdown noise."""
    raw = stderr or stdout or ''
    lines = raw.splitlines()
    # Trim noisy Python interpreter shutdown tracebacks from util/counters.py.
    cleaned: List[str] = []
    skip_del_tb = False
    for line in lines:
        if line.startswith('Exception ignored in: <function Counters.__del__'):
            skip_del_tb = True
            continue
        if skip_del_tb:
            if line.startswith(
                ('Traceback ', '  File ', 'KeyError: \'psutil\'')):
                continue
            skip_del_tb = False
        cleaned.append(line)
    return '\n'.join(cleaned[-max_lines:])


_PASS1_SUBPROCESS_SCRIPT = r"""
import json
import os
import runpy
import sys

repo_root, svp_script, extra_naics_path = sys.argv[1:4]
svp_args = sys.argv[4:]
for p in (repo_root, os.path.join(repo_root, 'util'),
          os.path.join(repo_root, 'tools', 'statvar_importer')):
    if p not in sys.path:
        sys.path.insert(0, p)

if extra_naics_path and os.path.exists(extra_naics_path):
    with open(extra_naics_path, 'r', encoding='utf-8') as fp:
        extra_codes = json.load(fp)
    if extra_codes:
        import naics_codes
        for code in extra_codes:
            naics_codes.NAICS_CODES.setdefault(code, code)

sys.argv = [svp_script, *svp_args]
runpy.run_path(svp_script, run_name='__main__')
"""


def _collect_unmapped_naics_codes(shard_paths: List[str]) -> List[str]:
    """Finds NAICS codes in input shards missing from util/naics_codes.py.

    Economic Census publishes 7- and 8-digit sub-industry NAICS codes that are
    not in util/naics_codes.py (which maps only 2-6 digit codes). Registering
    those codes in Pass 1 worker memory lets statvar_dcid_generator emit clean
    NAICS<code> DCIDs instead of raising TypeError and falling back to '/'
    DCIDs, without modifying shared util/ files.
    """
    import naics_codes

    known_codes = naics_codes.NAICS_CODES
    unmapped: Set[str] = set()
    for path in shard_paths:
        with open(path, 'r', encoding='utf-8', newline='') as fp:
            reader = csv.reader(fp)
            header = next(reader, None)
            if not header:
                continue
            naics_idx = header.index('NAICS') if 'NAICS' in header else 2
            for row in reader:
                if naics_idx >= len(row):
                    continue
                code = row[naics_idx].strip()
                if code and code not in known_codes:
                    unmapped.add(code)
    return sorted(unmapped)


def _validate_statvar_dcids(dcids: Set[str]) -> None:
    """Raises RuntimeError if any newly generated StatVar DCID contains '/'."""
    bad = sorted(
        dcid for dcid in dcids if '/' in dcid and not dcid.startswith('dc/'))
    if bad:
        raise RuntimeError(
            f'Generated {len(bad)} malformed StatVar DCID(s) containing "/": '
            f'{bad[:5]}')


def _run_svp_for_shard(
    shard_path: str,
    shard_out_prefix: str,
    shard_counters_path: str,
    pv_map: str,
    config_file: str,
    existing_statvar_mcf: str,
    worker_cwd: Optional[str] = None,
    log_level: int = 0,
    log_every_n: int = 10000,
    extra_naics_path: str = '',
) -> Tuple[str, str, str]:
    """Runs stat_var_processor.py on a single CSV shard."""
    svp_args = [
        f'--input_data={shard_path}',
        f'--pv_map={pv_map}',
        f'--config_file={config_file}',
        f'--output_path={shard_out_prefix}',
        f'--output_counters={shard_counters_path}',
        f'--log_level={log_level}',
        f'--log_every_n={log_every_n}',
    ]
    if existing_statvar_mcf:
        svp_args.append(f'--existing_statvar_mcf={existing_statvar_mcf}')

    if extra_naics_path:
        cmd = [
            sys.executable,
            '-c',
            _PASS1_SUBPROCESS_SCRIPT,
            _REPO_ROOT,
            _SVP_SCRIPT,
            extra_naics_path,
            *svp_args,
        ]
    else:
        cmd = [sys.executable, _SVP_SCRIPT, *svp_args]

    # Strip DC_API_KEY/MAPS_API_KEY in Pass 1 worker env so config_flags.py
    # never auto-enables resolve_places=True; Pass 2 keeps full env for API use.
    worker_env = {
        key: val
        for key, val in os.environ.items()
        if key not in ('DC_API_KEY', 'MAPS_API_KEY')
    }

    run_cwd = worker_cwd or _SCRIPT_DIR
    os.makedirs(run_cwd, exist_ok=True)
    shard_name = os.path.basename(shard_path)
    logging.info('Starting SVP worker for shard %s', shard_name)
    start_time = time.monotonic()
    result = subprocess.run(
        cmd,
        cwd=run_cwd,
        env=worker_env,
        capture_output=True,
        text=True,
        check=False,
    )
    elapsed = time.monotonic() - start_time
    if result.returncode != 0:
        tail = _format_worker_error(result.stderr, result.stdout)
        raise RuntimeError(
            f'stat_var_processor.py failed for shard {shard_path} '
            f'(exit code {result.returncode} after {elapsed:.1f}s):\n{tail}')
    logging.info('Finished SVP worker for shard %s in %.1fs', shard_name,
                 elapsed)
    return shard_path, shard_out_prefix, shard_counters_path


def _rewrite_tmcf_table_name(tmcf_content: str, old_stem: str,
                             new_stem: str) -> str:
    """Rewrites shard-specific table references in a TMCF to the merged stem."""
    escaped = re.escape(old_stem)
    rewritten = re.sub(rf'\bE:{escaped}->E0\b', f'E:{new_stem}->E0',
                       tmcf_content)
    rewritten = re.sub(rf'\bC:{escaped}->', f'C:{new_stem}->', rewritten)
    return rewritten


def merge_shard_csvs(shard_csvs: List[str], output_csv: str) -> int:
    """Concatenates shard CSVs atomically with a single verified header."""
    if not shard_csvs:
        raise RuntimeError('No shard CSV outputs were produced.')

    os.makedirs(os.path.dirname(os.path.abspath(output_csv)), exist_ok=True)
    tmp_csv = f'{output_csv}.tmp'
    expected_header: Optional[str] = None
    data_rows = 0

    try:
        with open(tmp_csv, 'w', encoding='utf-8', newline='') as out_fp:
            for csv_path in sorted(shard_csvs):
                with open(csv_path, 'r', encoding='utf-8', newline='') as in_fp:
                    header = in_fp.readline()
                    if not header:
                        continue
                    if expected_header is None:
                        expected_header = header
                        out_fp.write(header)
                    elif header != expected_header:
                        raise ValueError(
                            f'Header mismatch in shard {csv_path}: '
                            f'{header!r} != {expected_header!r}')
                    for line in in_fp:
                        out_fp.write(line)
                        data_rows += 1
        if expected_header is None:
            raise RuntimeError('All shard CSV files were empty.')
        os.replace(tmp_csv, output_csv)
    except Exception:
        if os.path.exists(tmp_csv):
            os.remove(tmp_csv)
        raise

    return data_rows


def merge_shard_tmcf(shard_tmcf_path: str, shard_stem: str, output_tmcf: str,
                     output_stem: str) -> None:
    """Rewrites one shard TMCF to match output_stem and publishes atomically."""
    with open(shard_tmcf_path, 'r', encoding='utf-8') as fp:
        content = fp.read()
    merged = _rewrite_tmcf_table_name(content, shard_stem, output_stem)
    os.makedirs(os.path.dirname(os.path.abspath(output_tmcf)), exist_ok=True)
    tmp_tmcf = f'{output_tmcf}.tmp'
    try:
        with open(tmp_tmcf, 'w', encoding='utf-8', newline='\n') as fp:
            fp.write(merged)
        os.replace(tmp_tmcf, output_tmcf)
    except Exception:
        if os.path.exists(tmp_tmcf):
            os.remove(tmp_tmcf)
        raise


def merge_shard_counters(counter_paths: List[str],
                         output_counters: str) -> Dict[str, int]:
    """Aggregates integer counters across shard counter CSV files."""
    totals: Dict[str, int] = {}
    for path in sorted(counter_paths):
        if not os.path.exists(path):
            continue
        with open(path, 'r', encoding='utf-8', newline='') as fp:
            reader = csv.reader(fp)
            for row in reader:
                if len(row) < 2:
                    continue
                key = row[0].strip()
                raw_val = row[1].strip()
                if not key or key.lower() in ('counter', 'key'):
                    continue
                try:
                    num = float(raw_val)
                except ValueError:
                    continue
                # Skip per-file processing rate metrics when summing across shards.
                if 'rate' in key or 'remaining_time' in key:
                    continue
                totals[key] = totals.get(key, 0) + int(round(num))

    ordered = OrderedDict(sorted(totals.items()))
    os.makedirs(os.path.dirname(os.path.abspath(output_counters)),
                exist_ok=True)
    tmp_counters = f'{output_counters}.tmp'
    try:
        with open(tmp_counters, 'w', encoding='utf-8', newline='') as fp:
            writer = csv.writer(fp)
            writer.writerow(['counter', 'count'])
            for key, value in ordered.items():
                writer.writerow([key, value])
        os.replace(tmp_counters, output_counters)
    except Exception:
        if os.path.exists(tmp_counters):
            os.remove(tmp_counters)
        raise
    return ordered


def _validate_merged_counters(counters: Dict[str, int]) -> None:
    """Raises RuntimeError if fatal SVP error counters are non-zero."""
    failures: List[str] = []
    for key, value in counters.items():
        if value <= 0:
            continue
        for fatal in _FATAL_ERROR_COUNTERS:
            if key == fatal or key.endswith(f'_{fatal}'):
                failures.append(f'{key}={value}')
                break
    if failures:
        raise RuntimeError(
            'StatVar Processor reported fatal error/drop counters: ' +
            ', '.join(sorted(failures)))


def _write_nodes_atomically(nodes: Dict[str, dict], output_mcf: str,
                            header: str) -> int:
    """Writes MCF nodes atomically or removes output_mcf if empty."""
    if not nodes:
        if os.path.exists(output_mcf):
            os.remove(output_mcf)
        return 0
    os.makedirs(os.path.dirname(os.path.abspath(output_mcf)), exist_ok=True)
    tmp_mcf = f'{output_mcf}.tmp'
    try:
        write_mcf_nodes(
            node_dicts=[nodes],
            filename=tmp_mcf,
            mode='w',
            sort=True,
            header=header,
        )
        os.replace(tmp_mcf, output_mcf)
    except Exception:
        if os.path.exists(tmp_mcf):
            os.remove(tmp_mcf)
        raise
    return len(nodes)


_NODE_DCID_RE = re.compile(r'^Node:\s*(?:dcid:|dcs:)?(\S+)', re.MULTILINE)


def _load_existing_dcids(staged_existing_mcf: str) -> Set[str]:
    """Collects all Node DCIDs already present in staged_existing_mcf files."""
    existing: Set[str] = set()
    if not staged_existing_mcf:
        return existing
    for raw_path in staged_existing_mcf.split(','):
        path = raw_path.strip()
        if not path or not os.path.exists(path):
            continue
        with open(path, 'r', encoding='utf-8') as fp:
            for match in _NODE_DCID_RE.finditer(fp.read()):
                existing.add(match.group(1).strip('"\''))
    return existing


def _dedup_mcf_blocks_to_file(
    mcf_paths: List[str],
    dst_path: str,
    exclude_dcids: Optional[Set[str]] = None,
) -> Tuple[int, int]:
    """Streams MCF files and writes unique non-excluded Node blocks to dst_path.

    Deduplicating raw MCF blocks by Node DCID before calling load_mcf_nodes()
    avoids re-parsing ~1.4M redundant StatVar definitions across 90+ shards.
    Returns (total_unique_dcids, written_candidate_dcids).
    """
    seen: Set[str] = set()
    written = 0
    excluded = exclude_dcids or set()

    def _flush(block_lines: List[str], out_fp) -> None:
        nonlocal written
        if not block_lines:
            return
        text = ''.join(block_lines)
        match = _NODE_DCID_RE.search(text)
        if not match:
            return
        dcid = match.group(1).strip('"\'')
        if not dcid or dcid in seen:
            return
        seen.add(dcid)
        if dcid in excluded:
            return
        out_fp.write(text)
        if not text.endswith('\n\n'):
            out_fp.write('\n')
        written += 1

    with open(dst_path, 'w', encoding='utf-8') as out_fp:
        for path in sorted(mcf_paths):
            with open(path, 'r', encoding='utf-8') as in_fp:
                block: List[str] = []
                for line in in_fp:
                    if not line.strip():
                        _flush(block, out_fp)
                        block = []
                    else:
                        block.append(line)
                _flush(block, out_fp)
    return len(seen), written


_PASS2_SUBPROCESS_SCRIPT = r"""
import datetime
import json
import os
import sys

repo_root, candidate_mcf, output_sv_mcf, output_schema_mcf, num_shards = sys.argv[1:6]
for p in (repo_root, os.path.join(repo_root, 'util'),
          os.path.join(repo_root, 'tools', 'statvar_importer')):
    if p not in sys.path:
        sys.path.insert(0, p)

from counters import Counters
from mcf_file_util import load_mcf_nodes
from mcf_file_util import write_mcf_nodes
from mcf_filter import drop_existing_mcf_nodes
from schema.schema_generator import generate_schema_nodes


def write_atomically(nodes, path, header):
    if not nodes:
        if os.path.exists(path):
            os.remove(path)
        return 0
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = f'{path}.tmp'
    try:
        write_mcf_nodes(node_dicts=[nodes], filename=tmp, mode='w', sort=True,
                        header=header)
        os.replace(tmp, path)
    except Exception:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    return len(nodes)


raw_nodes = load_mcf_nodes([candidate_mcf])
candidates = {
    dcid: pvs
    for dcid, pvs in raw_nodes.items()
    if dcid and any(not prop.startswith('#') for prop in pvs)
}
diff_config = {
    'ignore_property': [
        'constraintProperties', 'memberOf', 'member', 'provenance',
        'relevantVariable', 'name', 'nameWithLanguage', 'description',
        'descriptionUrl', 'definition',
    ],
    'output_nodes_with_additions': True,
}
new_sv_nodes = (drop_existing_mcf_nodes(candidates, diff_config, Counters())
                if candidates else {})
schema_nodes = (generate_schema_nodes(
    new_sv_nodes, '', '', {'generate_provisional_schema': True})
                if new_sv_nodes else {})

ts = datetime.datetime.now(datetime.timezone.utc).isoformat()
sv_hdr = f'# Merged {len(new_sv_nodes)} new StatVar node(s) from {num_shards} shard(s) on {ts}\n'
schema_hdr = f'# Generated {len(schema_nodes)} schema node(s) from {len(new_sv_nodes)} new StatVars on {ts}\n'
num_sv = write_atomically(new_sv_nodes, output_sv_mcf, sv_hdr)
num_schema = write_atomically(schema_nodes, output_schema_mcf, schema_hdr)
print(json.dumps({'num_sv': num_sv, 'num_schema': num_schema}))
"""


def finalize_statvar_and_schema_mcfs(
    shard_sv_mcfs: List[str],
    staged_existing_mcf: str,
    output_sv_mcf: str,
    output_schema_mcf: str,
    work_dir: str,
) -> Tuple[int, int]:
    """Pass 2: dedups StatVars across shards, filters existing once, emits schema.

    Running drop_existing_mcf_nodes() and generate_schema_nodes() once in an
    isolated subprocess on the deduplicated StatVar union avoids both N-way DC
    API rate-limiting across parallel shard workers and absl flag collisions
    with config_flags.py.
    """
    non_empty = [
        p for p in sorted(shard_sv_mcfs)
        if os.path.exists(p) and os.path.getsize(p) > 0
    ]
    if not non_empty:
        _write_nodes_atomically({}, output_sv_mcf, '')
        _write_nodes_atomically({}, output_schema_mcf, '')
        return 0, 0

    existing_dcids = _load_existing_dcids(staged_existing_mcf)
    candidate_mcf = os.path.join(work_dir, 'deduped_candidate_stat_vars.mcf')
    total_unique, num_candidates = _dedup_mcf_blocks_to_file(
        non_empty, candidate_mcf, exclude_dcids=existing_dcids)
    logging.info(
        'Pass 2: %d unique StatVars across %d shard(s); %d matched staged '
        'existing MCF, %d candidate new StatVars to verify via DC API.',
        total_unique,
        len(non_empty),
        total_unique - num_candidates,
        num_candidates,
    )
    if num_candidates == 0:
        _write_nodes_atomically({}, output_sv_mcf, '')
        _write_nodes_atomically({}, output_schema_mcf, '')
        return 0, 0

    _validate_statvar_dcids(_load_existing_dcids(candidate_mcf))

    pass2_cwd = os.path.join(work_dir, 'cwd_pass2')
    os.makedirs(pass2_cwd, exist_ok=True)
    result = subprocess.run(
        [
            sys.executable,
            '-c',
            _PASS2_SUBPROCESS_SCRIPT,
            _REPO_ROOT,
            candidate_mcf,
            output_sv_mcf,
            output_schema_mcf,
            str(len(non_empty)),
        ],
        cwd=pass2_cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        tail = _format_worker_error(result.stderr, result.stdout)
        raise RuntimeError(f'Pass 2 StatVar/schema finalization failed '
                           f'(exit code {result.returncode}):\n{tail}')

    summary_line = ''
    for line in reversed(result.stdout.splitlines()):
        stripped = line.strip()
        if stripped.startswith('{') and stripped.endswith('}'):
            summary_line = stripped
            break
    if not summary_line:
        raise RuntimeError(f'Pass 2 finalization did not emit summary JSON. '
                           f'stdout={result.stdout[-500:]!r}')
    counts = json.loads(summary_line)
    return int(counts['num_sv']), int(counts['num_schema'])


_LEGACY_SHARD_RE = re.compile(r'^\d{4}_([A-Za-z0-9]+?)(?:_p\d+)?$')


def _extract_division_from_shard_path(shard_path: str) -> str:
    """Extracts the canonical US Census Division ID from a shard filename.

    Supports both year-independent '{division}__{geo}[_pNN].csv' shards and
    legacy '{year}_{geo}[_pNN].csv' shards.
    """
    stem = os.path.splitext(os.path.basename(shard_path))[0]
    if '__' in stem:
        division = stem.split('__', 1)[0]
        if division in CENSUS_DIVISIONS:
            return division
        raise ValueError(
            f'Unknown US Census Division prefix {division!r} in shard '
            f'{shard_path!r}')
    match = _LEGACY_SHARD_RE.match(stem)
    if match:
        return get_division_for_geo(match.group(1))
    raise ValueError(
        f'Cannot determine US Census Division for shard path {shard_path!r}')


def merge_outputs_by_division(
    completed: List[Tuple[str, str, str]],
    output_path: str,
) -> Dict[str, int]:
    """Merges completed worker outputs into per-US-Census-Division CSV + TMCF.

    Args:
        completed: Sorted list of (shard_path, shard_out_prefix, counters_path).
        output_path: Output prefix (e.g. '.../output/us_economic_census').

    Returns:
        Ordered dict mapping division ID -> merged SVObs row count.
    """
    div_csvs: Dict[str, List[str]] = {}
    div_tmcfs: Dict[str, List[Tuple[str, str]]] = {}

    for shard_path, prefix, _ in completed:
        division = _extract_division_from_shard_path(shard_path)
        csv_path = f'{prefix}.csv'
        tmcf_path = f'{prefix}.tmcf'
        if os.path.exists(csv_path):
            div_csvs.setdefault(division, []).append(csv_path)
        if os.path.exists(tmcf_path):
            div_tmcfs.setdefault(division, []).append(
                (os.path.basename(prefix), tmcf_path))

    if not div_csvs:
        raise RuntimeError('No shard CSV outputs were produced.')

    output_stem = os.path.basename(output_path)
    division_order = [div for div in CENSUS_DIVISIONS if div in div_csvs]
    division_rows: Dict[str, int] = OrderedDict()

    for division in division_order:
        if division not in div_tmcfs:
            raise RuntimeError(
                f'No shard TMCF outputs were produced for division {division}.')
        div_prefix = f'{output_path}_{division}'
        div_csv = f'{div_prefix}.csv'
        div_tmcf = f'{div_prefix}.tmcf'
        div_stem = f'{output_stem}_{division}'
        rows = merge_shard_csvs(div_csvs[division], div_csv)
        first_stem, first_tmcf = div_tmcfs[division][0]
        merge_shard_tmcf(first_tmcf, first_stem, div_tmcf, div_stem)
        division_rows[division] = rows
        logging.info(
            'Division %s: merged %d shard(s) -> %s (%d SVObs rows).',
            division,
            len(div_csvs[division]),
            div_csv,
            rows,
        )

    return division_rows


def run_parallel_svp(
    input_glob: str,
    pv_map: str,
    config_file: str,
    existing_statvar_mcf: str,
    output_path: str,
    output_counters: str,
    workers: int = 0,
    max_rows_per_shard: int = 60000,
    shard_output_by_division: bool = True,
    log_level: int = 0,
    log_every_n: int = 10000,
) -> Dict[str, int]:
    """Executes SVP concurrently across all input shards and merges outputs."""
    shards = _resolve_input_shards(input_glob)
    if not os.path.isabs(pv_map):
        pv_map = ','.join(
            os.path.join(_SCRIPT_DIR, p.strip()
                        ) if not os.path.isabs(p.strip()) else p.strip()
            for p in pv_map.split(',')
            if p.strip())
    if not os.path.isabs(config_file):
        config_file = os.path.join(_SCRIPT_DIR, config_file)
    if not os.path.isabs(output_path):
        output_path = os.path.join(_SCRIPT_DIR, output_path)
    if not os.path.isabs(output_counters):
        output_counters = os.path.join(_SCRIPT_DIR, output_counters)

    output_dir = os.path.dirname(os.path.abspath(output_path))
    os.makedirs(output_dir, exist_ok=True)
    work_dir = tempfile.mkdtemp(prefix='.svp_shards_', dir=output_dir)

    try:
        work_shards = _balance_shards(shards,
                                      work_dir,
                                      max_rows_per_shard=max_rows_per_shard)
        if not work_shards:
            raise RuntimeError(
                f'All input shards matching {input_glob!r} were empty.')
        max_workers = workers if workers > 0 else min(os.cpu_count() or 1, 16)
        max_workers = min(max_workers, len(work_shards))

        pop_types = _extract_pvmap_population_types(pv_map)
        staged_existing_mcf = _stage_existing_statvar_mcfs(
            existing_statvar_mcf, work_dir, population_types=pop_types)
        worker_config_file = _create_worker_config(config_file, work_dir)
        unmapped_naics = _collect_unmapped_naics_codes(shards)
        extra_naics_path = ''
        if unmapped_naics:
            extra_naics_path = os.path.join(work_dir, 'extra_naics.json')
            with open(extra_naics_path, 'w', encoding='utf-8') as fp:
                json.dump(unmapped_naics, fp)
            logging.info(
                'Registered %d unmapped NAICS code(s) for Pass 1 DCID '
                'generation (sample: %s).',
                len(unmapped_naics),
                unmapped_naics[:5],
            )
        logging.info(
            'Running stat_var_processor.py on %d balanced shard(s) (from %d '
            'input shard(s)) with %d worker(s)...',
            len(work_shards),
            len(shards),
            max_workers,
        )

        futures = {}
        executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=max_workers)
        try:
            for shard_path in work_shards:
                shard_stem = os.path.splitext(os.path.basename(shard_path))[0]
                shard_out_prefix = os.path.join(work_dir, shard_stem)
                shard_counters_path = os.path.join(
                    work_dir, f'{shard_stem}_counters.csv')
                worker_cwd = os.path.join(work_dir, f'cwd_{shard_stem}')
                fut = executor.submit(
                    _run_svp_for_shard,
                    shard_path=shard_path,
                    shard_out_prefix=shard_out_prefix,
                    shard_counters_path=shard_counters_path,
                    pv_map=pv_map,
                    config_file=worker_config_file,
                    existing_statvar_mcf=staged_existing_mcf,
                    worker_cwd=worker_cwd,
                    log_level=log_level,
                    log_every_n=log_every_n,
                    extra_naics_path=extra_naics_path,
                )
                futures[fut] = (shard_path, shard_stem, shard_out_prefix,
                                shard_counters_path)

            completed: List[Tuple[str, str, str]] = []
            for fut in concurrent.futures.as_completed(futures):
                completed.append(fut.result())
        except Exception:
            executor.shutdown(wait=False, cancel_futures=True)
            raise
        else:
            executor.shutdown(wait=True)

        completed.sort(key=lambda item: item[0])
        shard_sv_mcfs = [
            f'{prefix}_stat_vars.mcf' for _, prefix, _ in completed
        ]
        shard_counters = [cpath for _, _, cpath in completed]

        output_sv_mcf = f'{output_path}_stat_vars.mcf'
        output_schema_mcf = f'{output_path}_stat_vars_schema.mcf'

        if shard_output_by_division:
            division_rows = merge_outputs_by_division(completed, output_path)
            total_rows = sum(division_rows.values())
            output_desc = (f'{len(division_rows)} US Census Division shard(s) '
                           f'under {output_path}_*.csv')
        else:
            shard_csvs = [
                f'{prefix}.csv' for _, prefix, _ in completed
                if os.path.exists(f'{prefix}.csv')
            ]
            shard_tmcfs = [(os.path.basename(prefix), f'{prefix}.tmcf')
                           for _, prefix, _ in completed
                           if os.path.exists(f'{prefix}.tmcf')]
            if not shard_tmcfs:
                raise RuntimeError('No shard TMCF outputs were produced.')
            output_csv = f'{output_path}.csv'
            output_tmcf = f'{output_path}.tmcf'
            output_stem = os.path.basename(output_path)
            total_rows = merge_shard_csvs(shard_csvs, output_csv)
            merge_shard_tmcf(shard_tmcfs[0][1], shard_tmcfs[0][0], output_tmcf,
                             output_stem)
            output_desc = output_csv

        num_sv_nodes, num_schema_nodes = finalize_statvar_and_schema_mcfs(
            shard_sv_mcfs=shard_sv_mcfs,
            staged_existing_mcf=staged_existing_mcf,
            output_sv_mcf=output_sv_mcf,
            output_schema_mcf=output_schema_mcf,
            work_dir=work_dir,
        )
        merged_counters = merge_shard_counters(shard_counters, output_counters)

        logging.info(
            'Merged %d SVObs rows into %s (%d new StatVars, %d schema nodes).',
            total_rows,
            output_desc,
            num_sv_nodes,
            num_schema_nodes,
        )
        _validate_merged_counters(merged_counters)
        return merged_counters
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def main(_):
    run_parallel_svp(
        input_glob=FLAGS.input_glob,
        pv_map=FLAGS.pv_map,
        config_file=FLAGS.config_file,
        existing_statvar_mcf=FLAGS.existing_statvar_mcf,
        output_path=FLAGS.output_path,
        output_counters=FLAGS.output_counters,
        workers=FLAGS.workers,
        max_rows_per_shard=FLAGS.max_rows_per_shard,
        shard_output_by_division=FLAGS.shard_output_by_division,
        log_level=FLAGS.log_level,
        log_every_n=FLAGS.log_every_n,
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
