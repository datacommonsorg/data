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
"""Parallel StatVarProcessor runner for DynamicWorld_FloodEvents_Places_AutoRefresh.

Invokes `tools/statvar_importer/stat_var_processor.py` concurrently across the
6 chronological input CSV splits (`2015_2017` .. `2026_onwards`) produced by
`download_script.py`, reusing canonical `Area_FloodEvent` and `Count_FloodEvent`
definitions via `--existing_statvar_mcf`.
"""

from concurrent import futures
import glob
import os
import subprocess
import sys
from typing import Dict, List, Tuple
from urllib.parse import urlparse

from absl import app
from absl import flags
from absl import logging

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(_SCRIPT_DIR)))
_SVP_SCRIPT = os.path.join(_REPO_ROOT, 'tools', 'statvar_importer',
                           'stat_var_processor.py')

_SPLIT_NAMES: Tuple[str, ...] = (
    '2015_2017',
    '2018_2019',
    '2020_2021',
    '2022_2023',
    '2024_2025',
    '2026_onwards',
)
_FILE_PREFIX = 'dynamicworld_floodevents_places_'
_DEFAULT_EXISTING_STATVAR_MCF = 'gs://unresolved_mcf/scripts/statvar/stat_vars.mcf'
_DEFAULT_TIMEOUT_SECS = 10800

_FLAGS = flags.FLAGS


def _define_flags():
    flags.DEFINE_string(
        'input_dir',
        os.path.join(_SCRIPT_DIR, 'input_files'),
        'Directory containing chronological split input CSVs.',
    )
    flags.DEFINE_string(
        'output_dir',
        os.path.join(_SCRIPT_DIR, 'output'),
        'Directory for StatVarProcessor CSV and TMCF outputs.',
    )
    flags.DEFINE_string(
        'counters_dir',
        os.path.join(_SCRIPT_DIR, 'counters'),
        'Directory for per-split StatVarProcessor counter CSVs.',
    )
    flags.DEFINE_string(
        'pv_map',
        os.path.join(_SCRIPT_DIR, 'dynamicworld_floodevents_places_pvmap.csv'),
        'Path to the StatVarProcessor PV map CSV.',
    )
    flags.DEFINE_string(
        'config_file',
        os.path.join(_SCRIPT_DIR,
                     'dynamicworld_floodevents_places_metadata.csv'),
        'Path to the StatVarProcessor metadata config CSV.',
    )
    flags.DEFINE_string(
        'existing_statvar_mcf',
        _DEFAULT_EXISTING_STATVAR_MCF,
        'Path (local or gs://) to canonical StatVar MCF reused by '
        'stat_var_processor.py.',
    )
    flags.DEFINE_integer(
        'max_workers',
        6,
        'Maximum concurrent stat_var_processor.py subprocesses.',
    )
    flags.DEFINE_integer(
        'subprocess_timeout_secs',
        _DEFAULT_TIMEOUT_SECS,
        'Per-split subprocess timeout in seconds.',
    )


def _resolve_existing_statvar_mcf(
    mcf_path: str,
    cache_dir: str,
) -> str:
    """Downloads gs:// existing_statvar_mcf once locally so workers share it."""
    if not mcf_path or not mcf_path.startswith('gs://'):
        return mcf_path

    parsed = urlparse(mcf_path)
    bucket_name = parsed.netloc
    blob_name = parsed.path.lstrip('/')
    os.makedirs(cache_dir, exist_ok=True)
    local_path = os.path.join(cache_dir, os.path.basename(blob_name))

    if os.path.exists(local_path) and os.path.getsize(local_path) > 0:
        logging.info('Reusing locally cached existing_statvar_mcf: %s',
                     local_path)
        return local_path

    from google.cloud import storage  # pylint: disable=import-outside-toplevel

    client = storage.Client()
    blob = client.bucket(bucket_name).blob(blob_name)
    tmp_path = f'{local_path}.tmp.{os.getpid()}'
    logging.info('Downloading existing_statvar_mcf %s to %s', mcf_path,
                 local_path)
    try:
        blob.download_to_filename(tmp_path)
        os.replace(tmp_path, local_path)
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise
    return local_path


def _clean_output_dir(output_dir: str) -> None:
    """Removes stale split outputs before running StatVarProcessor."""
    if not os.path.isdir(output_dir):
        return
    for pattern in (
            f'{_FILE_PREFIX}*.csv',
            f'{_FILE_PREFIX}*.tmcf',
            f'{_FILE_PREFIX}*.mcf',
    ):
        for stale in glob.glob(os.path.join(output_dir, pattern)):
            if os.path.isfile(stale):
                os.remove(stale)


def _run_single_split(
    split_name: str,
    input_csv: str,
    output_dir: str,
    counters_dir: str,
    pv_map: str,
    config_file: str,
    existing_statvar_mcf: str,
    timeout_secs: int,
) -> Tuple[str, str]:
    """Runs stat_var_processor.py for one chronological split."""
    if not os.path.isfile(input_csv) or os.path.getsize(input_csv) == 0:
        raise FileNotFoundError(
            f'Missing or empty input CSV for split {split_name}: {input_csv}')

    output_prefix = os.path.join(output_dir, f'{_FILE_PREFIX}{split_name}')
    counters_csv = os.path.join(counters_dir,
                                f'{_FILE_PREFIX}{split_name}_counters.csv')
    cmd = [
        sys.executable,
        _SVP_SCRIPT,
        f'--input_data={input_csv}',
        f'--pv_map={pv_map}',
        f'--config_file={config_file}',
        f'--output_path={output_prefix}',
        f'--existing_statvar_mcf={existing_statvar_mcf}',
        f'--output_counters={counters_csv}',
    ]
    logging.info('Running StatVarProcessor for split %s: %s', split_name,
                 input_csv)
    subprocess.run(cmd, check=True, timeout=timeout_secs)

    out_csv = f'{output_prefix}.csv'
    out_tmcf = f'{output_prefix}.tmcf'
    if not os.path.isfile(out_csv) or os.path.getsize(out_csv) == 0:
        raise RuntimeError(
            f'StatVarProcessor produced missing/empty CSV for {split_name}: '
            f'{out_csv}')
    if not os.path.isfile(out_tmcf) or os.path.getsize(out_tmcf) == 0:
        raise RuntimeError(
            f'StatVarProcessor produced missing/empty TMCF for {split_name}: '
            f'{out_tmcf}')
    logging.info('Completed StatVarProcessor for split %s -> %s', split_name,
                 out_csv)
    return out_csv, out_tmcf


def process_all_splits(
    input_dir: str,
    output_dir: str,
    counters_dir: str,
    pv_map: str,
    config_file: str,
    existing_statvar_mcf: str,
    max_workers: int = 6,
    timeout_secs: int = _DEFAULT_TIMEOUT_SECS,
    split_names: Tuple[str, ...] = _SPLIT_NAMES,
) -> Dict[str, Tuple[str, str]]:
    """Processes all chronological split CSVs via StatVarProcessor in parallel."""
    os.makedirs(output_dir, exist_ok=True)
    os.makedirs(counters_dir, exist_ok=True)
    _clean_output_dir(output_dir)

    resolved_mcf = _resolve_existing_statvar_mcf(
        existing_statvar_mcf, os.path.join(input_dir, 'cache'))
    split_inputs: List[Tuple[str, str]] = [
        (name, os.path.join(input_dir, f'{_FILE_PREFIX}{name}.csv'))
        for name in split_names
    ]
    workers = max(1, min(max_workers, len(split_inputs)))
    results: Dict[str, Tuple[str, str]] = {}

    if workers == 1:
        for split_name, input_csv in split_inputs:
            results[split_name] = _run_single_split(
                split_name=split_name,
                input_csv=input_csv,
                output_dir=output_dir,
                counters_dir=counters_dir,
                pv_map=pv_map,
                config_file=config_file,
                existing_statvar_mcf=resolved_mcf,
                timeout_secs=timeout_secs,
            )
    else:
        with futures.ThreadPoolExecutor(max_workers=workers) as executor:
            future_to_name = {
                executor.submit(
                    _run_single_split,
                    split_name,
                    input_csv,
                    output_dir,
                    counters_dir,
                    pv_map,
                    config_file,
                    resolved_mcf,
                    timeout_secs,
                ):
                    split_name for split_name, input_csv in split_inputs
            }
            for future in futures.as_completed(future_to_name):
                split_name = future_to_name[future]
                results[split_name] = future.result()

    return results


def main(_):
    results = process_all_splits(
        input_dir=os.path.abspath(_FLAGS.input_dir),
        output_dir=os.path.abspath(_FLAGS.output_dir),
        counters_dir=os.path.abspath(_FLAGS.counters_dir),
        pv_map=os.path.abspath(_FLAGS.pv_map),
        config_file=os.path.abspath(_FLAGS.config_file),
        existing_statvar_mcf=_FLAGS.existing_statvar_mcf,
        max_workers=_FLAGS.max_workers,
        timeout_secs=_FLAGS.subprocess_timeout_secs,
    )
    logging.info('Processed all %d StatVarProcessor splits successfully.',
                 len(results))


if __name__ == '__main__':
    _define_flags()
    app.run(main)
