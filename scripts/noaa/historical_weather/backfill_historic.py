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
"""Backfills 1900-2023 historical GHCN-Daily data into compressed MCF shards.

Run this operator driver outside scheduled Cloud Batch to produce static
historical MCF files (`historic_shard_*.mcf.gz`) for staging into:
gs://<bucket>/scripts/noaa/historical_weather/NOAA_GHCN_Historical_Weather/historic/
"""

import glob
import gzip
import os
import shutil
import subprocess
import sys

from absl import app
from absl import flags
from absl import logging

_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_DIR = os.path.abspath(os.path.join(_MODULE_DIR, '..', '..', '..'))
if _MODULE_DIR not in sys.path:
    sys.path.insert(0, _MODULE_DIR)
if _REPO_DIR not in sys.path:
    sys.path.insert(0, _REPO_DIR)

import download
import process

from util import log_util

_FLAGS = flags.FLAGS


def _define_flags() -> None:
    flags.DEFINE_string(
        'work_dir',
        '/tmp/ghcn_historic_backfill',
        'Working directory outside the repo for downloaded archives and outputs.',
    )
    flags.DEFINE_string(
        'places_file',
        'gs://unresolved_mcf/noaa/historical_weather/places_centroids.parquet',
        'Path to place centroids Parquet or CSV (local or gs://).',
    )
    flags.DEFINE_string(
        'import_tool_jar',
        '/import-tool.jar',
        'Path to datacommons import-tool.jar.',
    )
    flags.DEFINE_integer(
        'start_year',
        1900,
        'First historical year (inclusive).',
    )
    flags.DEFINE_integer(
        'end_year',
        2023,
        'Last historical year (inclusive; keep < scheduled manifest start_year).',
    )
    flags.DEFINE_integer(
        'num_shards',
        16,
        'Number of deterministic place-hashed historic shards.',
    )
    flags.DEFINE_integer(
        'parts_per_shard',
        4,
        'Number of deterministic sub-part CSV files per historic shard.',
    )
    flags.DEFINE_integer(
        'num_threads',
        8,
        'Threads (-n) passed to import-tool.jar genmcf.',
    )
    flags.DEFINE_boolean(
        'run_genmcf',
        True,
        'Whether to invoke import-tool.jar genmcf to emit compressed .mcf.gz files.',
    )
    flags.DEFINE_boolean(
        'existence_checks',
        True,
        'Whether to enable import-tool.jar API existence checks (-e).',
    )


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
    """Downloads, processes, and optionally resolves 1900-2023 historic shards."""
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

    download.download_ghcn_daily(
        output_dir=input_dir,
        start_year=start_year,
        end_year=end_year,
        cleanup_stale=False,
    )
    process.run_pipeline(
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

    tmcf_path = os.path.join(_MODULE_DIR, 'historical_weather.tmcf')
    schema_mcf = os.path.join(_MODULE_DIR, 'schema.mcf')
    stat_vars_mcf = os.path.join(_MODULE_DIR, 'stat_vars.mcf')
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
        cmd.extend([
            tmcf_path,
            schema_mcf,
            stat_vars_mcf,
            *part_csvs,
        ])
        logging.info('Running genmcf for historic shard %d/%d', shard_id + 1,
                     num_shards)
        subprocess.run(cmd, check=True)
        emitted_gz.extend(
            _compress_mcf_dir(genmcf_dir, historic_dir,
                              f'historic_shard_{shard_id}'))

    logging.info('Generated %d historic .mcf.gz files in %s', len(emitted_gz),
                 historic_dir)
    return emitted_gz


def main(_) -> None:
    log_util.configure_logging(enable_cloud_logging=True)
    run_backfill(
        work_dir=_FLAGS.work_dir,
        places_file=_FLAGS.places_file,
        import_tool_jar=_FLAGS.import_tool_jar,
        start_year=_FLAGS.start_year,
        end_year=_FLAGS.end_year,
        num_shards=_FLAGS.num_shards,
        parts_per_shard=_FLAGS.parts_per_shard,
        num_threads=_FLAGS.num_threads,
        run_genmcf=_FLAGS.run_genmcf,
        existence_checks=_FLAGS.existence_checks,
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
