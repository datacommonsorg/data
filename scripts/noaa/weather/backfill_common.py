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
"""Shared historic backfill driver generating compressed .mcf.gz shards."""

from collections.abc import Callable, Sequence
import glob
import gzip
import os
import shutil
import subprocess

from absl import logging


def _compress_mcf_dir(genmcf_dir: str, dest_dir: str,
                      shard_name: str) -> list[str]:
    """Compresses generated MCF node files into dest_dir/*.mcf.gz."""
    os.makedirs(dest_dir, exist_ok=True)
    written: list[str] = []
    mcf_paths = sorted(glob.glob(os.path.join(genmcf_dir, '*.mcf')))
    if not mcf_paths:
        raise RuntimeError(f'No .mcf files emitted in {genmcf_dir}')
    for idx, mcf_path in enumerate(mcf_paths):
        out_name = f'{shard_name}_{idx}.mcf.gz'
        out_path = os.path.join(dest_dir, out_name)
        tmp_path = f'{out_path}.tmp'
        with open(mcf_path, 'rb') as src, gzip.open(tmp_path, 'wb') as dst:
            shutil.copyfileobj(src, dst)
        os.replace(tmp_path, out_path)
        written.append(out_path)
    return written


def run_backfill(
    download_fn: Callable[..., dict],
    process_fn: Callable[..., dict],
    tmcf_path: str,
    node_mcf_paths: Sequence[str],
    work_dir: str,
    places_file: str,
    import_tool_jar: str,
    start_year: int = 1900,
    end_year: int = 2023,
    num_shards: int = 16,
    parts_per_shard: int = 4,
    num_threads: int = 8,
    run_genmcf: bool = True,
    existence_checks: bool = True,
) -> list[str]:
    """Downloads, processes, and optionally resolves historical weather shards."""
    if start_year > end_year:
        raise ValueError(
            f'start_year ({start_year}) must be <= end_year ({end_year}).')
    if run_genmcf and not os.path.exists(import_tool_jar):
        raise FileNotFoundError(
            f'import-tool.jar not found at {import_tool_jar}')

    input_dir = os.path.join(work_dir, 'input_files')
    csv_dir = os.path.join(work_dir, 'csv_shards')
    historic_dir = os.path.join(work_dir, 'historic')
    counters_path = os.path.join(work_dir, 'counters_historic.json')

    download_fn(
        output_dir=input_dir,
        start_year=start_year,
        end_year=end_year,
        cleanup_stale=False,
    )
    process_fn(
        input_dir=input_dir,
        output_dir=csv_dir,
        places_file=places_file,
        start_year=start_year,
        end_year=end_year,
        num_shards=num_shards,
        parts_per_shard=parts_per_shard,
        output_counters=counters_path,
    )

    if not run_genmcf:
        return sorted(
            glob.glob(os.path.join(csv_dir, 'weather_shard_*_part_*.csv')))

    emitted_gz: list[str] = []
    for shard_id in range(num_shards):
        part_csvs = sorted(
            glob.glob(
                os.path.join(csv_dir, f'weather_shard_{shard_id}_part_*.csv')))
        if not part_csvs:
            continue
        genmcf_dir = os.path.join(work_dir, f'genmcf_shard_{shard_id}')
        os.makedirs(genmcf_dir, exist_ok=True)
        cmd = [
            'java',
            '-Djava.awt.headless=true',
            '-XX:MaxRAMPercentage=75.0',
            '-jar',
            import_tool_jar,
            f'-o={genmcf_dir}',
            f'-n={num_threads}',
            'genmcf',
        ]
        if not existence_checks:
            cmd.append('-e=false')
        cmd.extend([tmcf_path, *node_mcf_paths, *part_csvs])
        logging.info('Running genmcf for historic shard %d/%d', shard_id + 1,
                     num_shards)
        subprocess.run(cmd, check=True)
        emitted_gz.extend(
            _compress_mcf_dir(genmcf_dir, historic_dir,
                              f'historic_shard_{shard_id}'))

    logging.info('Generated %d historic .mcf.gz files in %s', len(emitted_gz),
                 historic_dir)
    return emitted_gz
