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
"""Backfills 1900-2023 historical GHCN-Daily data into compressed MCF shards."""

import os
import sys

from absl import app
from absl import flags

_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_DIR = os.path.abspath(os.path.join(_MODULE_DIR, '..', '..', '..', '..'))
if _REPO_DIR not in sys.path:
    sys.path.insert(0, _REPO_DIR)

from scripts.noaa.weather import backfill_common
from scripts.noaa.weather import spatial_index
from scripts.noaa.weather.historical import download
from scripts.noaa.weather.historical import process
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
        spatial_index.DEFAULT_PLACES_FILE,
        'Path to place centroids Parquet or CSV (local or gs://).',
    )
    flags.DEFINE_string(
        'import_tool_jar',
        '/import-tool.jar',
        'Path to datacommons import-tool.jar.',
    )
    flags.DEFINE_integer('start_year', 1900, 'First historical year.')
    flags.DEFINE_integer('end_year', 2023, 'Last historical year.')
    flags.DEFINE_integer('num_shards', 16, 'Number of historic shards.')
    flags.DEFINE_integer('parts_per_shard', 4, 'Sub-part CSVs per shard.')
    flags.DEFINE_integer('num_threads', 8, 'Threads (-n) for genmcf.')
    flags.DEFINE_boolean('run_genmcf', True, 'Invoke import-tool.jar genmcf.')
    flags.DEFINE_boolean('existence_checks', True, 'Enable -e API checks.')


def main(_) -> None:
    log_util.configure_logging(enable_cloud_logging=True)
    backfill_common.run_backfill(
        download_fn=download.download_ghcn_daily,
        process_fn=process.run_pipeline,
        tmcf_path=os.path.join(_MODULE_DIR, 'historical_weather.tmcf'),
        node_mcf_paths=[
            os.path.join(_MODULE_DIR, 'schema.mcf'),
            os.path.join(_MODULE_DIR, 'stat_vars.mcf'),
        ],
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
