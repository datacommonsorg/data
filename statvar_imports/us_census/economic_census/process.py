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
import datetime
import glob
import os
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Dict, List, Optional, Tuple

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
from mcf_file_util import load_mcf_nodes
from mcf_file_util import write_mcf_nodes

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
        'Output file prefix for merged .csv, .tmcf, and _stat_vars.mcf.',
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
        'log_level',
        0,
        'Log level forwarded to stat_var_processor.py.',
    )
    flags.DEFINE_integer(
        'log_every_n',
        10000,
        'Log sampling interval forwarded to stat_var_processor.py.',
    )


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


def _stage_existing_statvar_mcfs(existing_mcf: str, staging_dir: str) -> str:
    """Downloads any remote gs:// existing_statvar_mcf once for all workers."""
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
            staged_paths.append(local_path)
        else:
            if not os.path.isabs(path):
                path = os.path.join(_SCRIPT_DIR, path)
            staged_paths.append(path)
    return ','.join(staged_paths)


def _run_svp_for_shard(
    shard_path: str,
    shard_out_prefix: str,
    shard_counters_path: str,
    pv_map: str,
    config_file: str,
    existing_statvar_mcf: str,
    log_level: int = 0,
    log_every_n: int = 10000,
) -> Tuple[str, str, str]:
    """Runs stat_var_processor.py on a single CSV shard."""
    cmd = [
        sys.executable,
        _SVP_SCRIPT,
        f'--input_data={shard_path}',
        f'--pv_map={pv_map}',
        f'--config_file={config_file}',
        f'--output_path={shard_out_prefix}',
        f'--output_counters={shard_counters_path}',
        f'--log_level={log_level}',
        f'--log_every_n={log_every_n}',
    ]
    if existing_statvar_mcf:
        cmd.append(f'--existing_statvar_mcf={existing_statvar_mcf}')

    logging.info('Starting SVP worker for shard %s',
                 os.path.basename(shard_path))
    result = subprocess.run(
        cmd,
        cwd=_SCRIPT_DIR,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        tail = '\n'.join((result.stderr or result.stdout).splitlines()[-30:])
        raise RuntimeError(
            f'stat_var_processor.py failed for shard {shard_path} '
            f'(exit code {result.returncode}):\n{tail}')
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


def merge_shard_mcfs(mcf_paths: List[str], output_mcf: str) -> int:
    """Deduplicates and writes MCF nodes across shards into output_mcf."""
    non_empty = [
        p for p in sorted(mcf_paths)
        if os.path.exists(p) and os.path.getsize(p) > 0
    ]
    if not non_empty:
        if os.path.exists(output_mcf):
            os.remove(output_mcf)
        return 0

    raw_nodes = load_mcf_nodes(non_empty)
    nodes = {
        dcid: pvs
        for dcid, pvs in raw_nodes.items()
        if dcid and any(not prop.startswith('#') for prop in pvs)
    }
    if not nodes:
        if os.path.exists(output_mcf):
            os.remove(output_mcf)
        return 0

    os.makedirs(os.path.dirname(os.path.abspath(output_mcf)), exist_ok=True)
    tmp_mcf = f'{output_mcf}.tmp'
    header = (f'# Merged {len(nodes)} nodes from {len(non_empty)} shard(s) on '
              f'{datetime.datetime.now(datetime.timezone.utc).isoformat()}\n')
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


def run_parallel_svp(
    input_glob: str,
    pv_map: str,
    config_file: str,
    existing_statvar_mcf: str,
    output_path: str,
    output_counters: str,
    workers: int = 0,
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

    max_workers = workers if workers > 0 else min(os.cpu_count() or 1, 16)
    max_workers = min(max_workers, len(shards))

    output_dir = os.path.dirname(os.path.abspath(output_path))
    os.makedirs(output_dir, exist_ok=True)
    work_dir = tempfile.mkdtemp(prefix='.svp_shards_', dir=output_dir)

    try:
        staged_existing_mcf = _stage_existing_statvar_mcfs(
            existing_statvar_mcf, work_dir)
        logging.info(
            'Running stat_var_processor.py on %d shard(s) with %d worker(s)...',
            len(shards),
            max_workers,
        )

        futures = {}
        with concurrent.futures.ThreadPoolExecutor(
                max_workers=max_workers) as executor:
            for shard_path in shards:
                shard_stem = os.path.splitext(os.path.basename(shard_path))[0]
                shard_out_prefix = os.path.join(work_dir, shard_stem)
                shard_counters_path = os.path.join(
                    work_dir, f'{shard_stem}_counters.csv')
                fut = executor.submit(
                    _run_svp_for_shard,
                    shard_path=shard_path,
                    shard_out_prefix=shard_out_prefix,
                    shard_counters_path=shard_counters_path,
                    pv_map=pv_map,
                    config_file=config_file,
                    existing_statvar_mcf=staged_existing_mcf,
                    log_level=log_level,
                    log_every_n=log_every_n,
                )
                futures[fut] = (shard_path, shard_stem, shard_out_prefix,
                                shard_counters_path)

            completed: List[Tuple[str, str, str]] = []
            for fut in concurrent.futures.as_completed(futures):
                completed.append(fut.result())

        completed.sort(key=lambda item: item[0])
        shard_csvs = [
            f'{prefix}.csv' for _, prefix, _ in completed
            if os.path.exists(f'{prefix}.csv')
        ]
        shard_tmcfs = [(os.path.basename(prefix), f'{prefix}.tmcf')
                       for _, prefix, _ in completed
                       if os.path.exists(f'{prefix}.tmcf')]
        shard_sv_mcfs = [
            f'{prefix}_stat_vars.mcf' for _, prefix, _ in completed
        ]
        shard_schema_mcfs = [
            f'{prefix}_stat_vars_schema.mcf' for _, prefix, _ in completed
        ]
        shard_counters = [cpath for _, _, cpath in completed]

        if not shard_tmcfs:
            raise RuntimeError('No shard TMCF outputs were produced.')

        output_csv = f'{output_path}.csv'
        output_tmcf = f'{output_path}.tmcf'
        output_sv_mcf = f'{output_path}_stat_vars.mcf'
        output_schema_mcf = f'{output_path}_stat_vars_schema.mcf'
        output_stem = os.path.basename(output_path)

        total_rows = merge_shard_csvs(shard_csvs, output_csv)
        merge_shard_tmcf(shard_tmcfs[0][1], shard_tmcfs[0][0], output_tmcf,
                         output_stem)
        num_sv_nodes = merge_shard_mcfs(shard_sv_mcfs, output_sv_mcf)
        num_schema_nodes = merge_shard_mcfs(shard_schema_mcfs,
                                            output_schema_mcf)
        merged_counters = merge_shard_counters(shard_counters, output_counters)

        logging.info(
            'Merged %d SVObs rows into %s (%d new StatVars, %d schema nodes).',
            total_rows,
            output_csv,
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
        log_level=FLAGS.log_level,
        log_every_n=FLAGS.log_every_n,
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
