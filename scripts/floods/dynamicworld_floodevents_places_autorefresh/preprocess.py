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
"""Preprocessing script for DynamicWorld_FloodEvents_Places_AutoRefresh.

Converts downloaded monthly GeoTIFF tiles (`<input_dir>/geotiff/<YYYY-MM>/*.tif`)
into S2 Level-13 raster CSVs (`scripts/earthengine/raster_to_csv.py`), aggregates
flood events and place-level SVObs (`P1M` and `P1Y`) via
`scripts/earthengine/process_events.py` using the production settings from
`scripts/floods/flood_events_pipeline_config.py`, verifies historical prior-year
completeness, and writes deterministic 6-split output CSVs under `--output_dir`
(`output/` by default) for direct static TMCF ingestion (`genmcf`).
"""

import csv
import glob
import os
import shutil
import subprocess
import sys
import tempfile
from typing import Dict, List, Optional, Tuple

from absl import app
from absl import flags
from absl import logging

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(_SCRIPT_DIR)))
_UTIL_DIR = os.path.join(_REPO_ROOT, 'util')
_EE_SCRIPTS_DIR = os.path.join(_REPO_ROOT, 'scripts', 'earthengine')
_FLOODS_SCRIPTS_DIR = os.path.join(_REPO_ROOT, 'scripts', 'floods')

for _path in (_REPO_ROOT, _UTIL_DIR, _EE_SCRIPTS_DIR):
    if _path not in sys.path:
        sys.path.append(_path)

from scripts.floods.dynamicworld_floodevents_places_autorefresh import download_script  # pylint: disable=wrong-import-position

_DEFAULT_INPUT_DIR = os.path.join(_SCRIPT_DIR, 'input_files')
_DEFAULT_OUTPUT_DIR = os.path.join(_SCRIPT_DIR, 'output')
_DEFAULT_PIPELINE_CONFIG = os.path.join(_FLOODS_SCRIPTS_DIR,
                                        'flood_events_pipeline_config.py')
_DEFAULT_PLACE_CACHE_FILENAME = 'place_properties_cache_with_s2_10.pkl'
_DEFAULT_SUBPROCESS_TIMEOUT_SECS = 10800

_PLACE_SVOBS_HEADER = [
    'observationAbout',
    'observationDate',
    'observationPeriod',
    'area',
    'count',
]
_YEAR_SPLITS: Tuple[Tuple[str, int, Optional[int]], ...] = (
    ('2015_2017', 2015, 2017),
    ('2018_2019', 2018, 2019),
    ('2020_2021', 2020, 2021),
    ('2022_2023', 2022, 2023),
    ('2024_2025', 2024, 2025),
    ('2026_onwards', 2026, None),
)
_SPLIT_FILENAME_TEMPLATE = 'dynamicworld_floodevents_places_{split_name}.csv'
_CONSOLIDATED_FILENAME = 'dynamicworld_floodevents_places_svobs.csv'
_LEGACY_PLACE_SVOBS_FILENAME_TEMPLATE = (
    download_script._LEGACY_PLACE_SVOBS_FILENAME_TEMPLATE)

_FLAGS = flags.FLAGS


def _define_flags():
    flags.DEFINE_string(
        'start_date',
        '',
        'Start date (YYYY-MM-DD, inclusive) matching download_script.py. '
        'Defaults to Jan 1 of the current YTD cycle (prior year Jan 1 in January).',
    )
    flags.DEFINE_string(
        'end_date',
        '',
        'End date (YYYY-MM-DD, exclusive) matching download_script.py. '
        'Defaults to the first day of the current calendar month.',
    )
    flags.DEFINE_string(
        'bounds',
        download_script._DEFAULT_BOUNDS,
        'Geographic bounding box matching download_script.py; used to gate '
        'global cache write-through and historical split consolidation.',
    )
    flags.DEFINE_string(
        'input_dir',
        _DEFAULT_INPUT_DIR,
        'Local working directory populated by download_script.py containing '
        'geotiff/, raster_csv/, place_svobs/, and cache/.',
    )
    flags.DEFINE_string(
        'output_dir',
        _DEFAULT_OUTPUT_DIR,
        'Local output directory where final consolidated place SVObs CSVs '
        'are written.',
    )
    flags.DEFINE_string(
        'cache_dir',
        '',
        'Persistent directory (such as the executor-mounted gcs_folder) used to '
        'persist converted monthly raster CSVs and completed annual place_svobs '
        'CSVs across runs for global default bounds. Auto-uses ./gcs_folder if present.',
    )
    flags.DEFINE_integer(
        'history_start_year',
        download_script._DEFAULT_HISTORY_START_YEAR,
        'Earliest historical calendar year required on default global YTD runs.',
    )
    flags.DEFINE_bool(
        'carry_forward_prior_years',
        True,
        'Include bootstrapped/carried-forward historical and prior-year annual '
        'place_svobs CSVs on default global YTD runs.',
    )
    flags.DEFINE_bool(
        'write_year_splits',
        True,
        'Write 6 chronological split CSVs (2015_2017 .. 2026_onwards) under '
        '--output_dir on default global YTD runs for bounded-memory '
        'genmcf and ImportDiffer execution.',
    )
    flags.DEFINE_string(
        'consolidated_csv',
        _CONSOLIDATED_FILENAME,
        'Filename inside --output_dir for the single consolidated place SVObs '
        'CSV used on custom date/bounds runs or when --nowrite_year_splits.',
    )
    flags.DEFINE_string(
        'place_cache_file',
        '',
        'Local path to place_properties_cache_with_s2_10.pkl. Defaults to '
        '<input_dir>/cache/place_properties_cache_with_s2_10.pkl if present.',
    )
    flags.DEFINE_bool(
        'use_gcs_cache',
        True,
        'Write through converted monthly raster CSVs and annual place_svobs '
        'CSVs to --cache_dir when running with global default bounds.',
    )
    flags.DEFINE_bool(
        'skip_existing',
        False,
        'Reuse existing local intermediate events/ outputs in --input_dir '
        'instead of cleaning them at startup.',
    )
    flags.DEFINE_integer(
        'subprocess_timeout_secs',
        _DEFAULT_SUBPROCESS_TIMEOUT_SECS,
        'Timeout in seconds for raster_to_csv.py and process_events.py subprocesses.',
    )


def _clean_local_preprocessing_outputs(
    input_dir: str,
    output_dir: str,
) -> None:
    """Removes stale local event intermediates and prior split CSVs."""
    events_dir = os.path.join(input_dir, 'events')
    if os.path.isdir(events_dir):
        logging.info('Cleaning stale events directory: %s', events_dir)
        shutil.rmtree(events_dir)
    for split_name, _, _ in _YEAR_SPLITS:
        split_csv = os.path.join(
            output_dir, _SPLIT_FILENAME_TEMPLATE.format(split_name=split_name))
        if os.path.isfile(split_csv):
            os.remove(split_csv)


def _build_events_config(
    place_cache_file: str = '',
    pipeline_config_path: str = _DEFAULT_PIPELINE_CONFIG,
) -> Dict:
    """Builds process_events config matching scripts/floods/flood_events_pipeline_config.py.

    Mirrors EventsRunner (process_events._DEFAULT_CONFIG overlaid with the
    `events` stage from flood_events_pipeline_config.py) without loading
    scripts/earthengine/event_config.py, which would otherwise inject
    max_event_duration_days=90 and max_event_places=10000 and split long-lived
    or large-basin flood events differently from production.
    """
    from config_map import ConfigMap  # pylint: disable=import-outside-toplevel

    pipeline_cfg = ConfigMap(filename=pipeline_config_path)
    events_stage = {}
    for stage_cfg in pipeline_cfg.get('stages', []):
        if stage_cfg.get('stage') == 'events':
            events_stage = dict(stage_cfg)
            break

    has_place_cache = bool(place_cache_file)
    return {
        'event_type':
            events_stage.get('event_type', 'FloodEvent'),
        'data_columns':
            events_stage.get('data_columns', ['area']),
        'input_rename_columns':
            events_stage.get('input_rename_columns',
                             {'date': 'observationDate'}),
        'date_column':
            events_stage.get('date_column', 'observationDate'),
        'place_column':
            events_stage.get('place_column', 's2CellId'),
        'max_overlap_distance_km':
            events_stage.get('max_overlap_distance_km', 0),
        'max_overlap_place_hop':
            events_stage.get('max_overlap_place_hop', 2),
        's2_level':
            events_stage.get('s2_level', 10),
        'aggregate':
            events_stage.get('aggregate', 'sum'),
        'property_config':
            events_stage.get(
                'property_config',
                {
                    'area': {
                        'aggregate': 'sum',
                        'unit': 'SquareKilometer',
                    },
                    'affectedPlace': {
                        'aggregate': 'list',
                    },
                },
            ),
        'max_event_interval_days':
            events_stage.get('max_event_interval_days', 45),
        'dc_api_enabled':
            False,
        'place_property_cache_file':
            place_cache_file or '',
        'aggregate_by_contained_in_place':
            has_place_cache,
        'output_delimiter':
            events_stage.get('output_delimiter', ','),
        'output_events':
            False,
        'output_svobs':
            False,
        'output_active_svobs':
            False,
        'output_place_svobs':
            True,
        'output_place_svobs_properties':
            events_stage.get('output_place_svobs_properties',
                             ['area', 'count']),
        'output_place_svobs_dates':
            events_stage.get('output_place_svobs_dates',
                             ['YYYY-MM-DD', 'YYYY-MM', 'YYYY']),
    }


def _consolidate_place_svobs_csvs(
    csv_files: List[str],
    output_csv: str,
) -> int:
    """Merges place SVObs CSVs into a deterministic CSV with header."""
    os.makedirs(os.path.dirname(output_csv), exist_ok=True)
    seen_rows: Dict[Tuple[str, str, str], Tuple[str, str]] = {}
    rows_out: List[List[str]] = []
    duplicate_count = 0

    for csv_file in sorted(csv_files):
        if not os.path.exists(csv_file) or os.path.getsize(csv_file) == 0:
            continue
        with open(csv_file, 'r', encoding='utf-8', newline='') as fh:
            reader = csv.DictReader(fh)
            for row in reader:
                key = (
                    row.get('observationAbout', ''),
                    row.get('observationDate', ''),
                    row.get('observationPeriod', ''),
                )
                if not key[0]:
                    continue
                values = (row.get('area', ''), row.get('count', ''))
                if key in seen_rows:
                    if seen_rows[key] != values:
                        logging.error(
                            'Conflicting duplicate SVObs key %s in %s: '
                            'existing=%s vs new=%s',
                            key,
                            csv_file,
                            seen_rows[key],
                            values,
                        )
                        raise ValueError(
                            f'Conflicting duplicate SVObs for key {key}: '
                            f'{seen_rows[key]} vs {values}')
                    duplicate_count += 1
                    continue
                seen_rows[key] = values
                rows_out.append([
                    key[0],
                    key[1],
                    key[2],
                    values[0],
                    values[1],
                ])

    if duplicate_count:
        logging.warning(
            'Skipped %d identical duplicate SVObs row(s) while consolidating %s',
            duplicate_count,
            output_csv,
        )

    rows_out.sort(key=lambda r: (r[1], r[0], r[2]))
    tmp_path = f'{output_csv}.tmp.{os.getpid()}'
    try:
        with open(tmp_path, 'w', encoding='utf-8', newline='') as fh:
            writer = csv.writer(fh)
            writer.writerow(_PLACE_SVOBS_HEADER)
            writer.writerows(rows_out)
        os.replace(tmp_path, output_csv)
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise
    return len(rows_out)


def convert_geotiffs_to_raster_csv(
    geotiff_files: List[str],
    input_dir: str,
    obs_month: str,
    subprocess_timeout: int = _DEFAULT_SUBPROCESS_TIMEOUT_SECS,
) -> Optional[str]:
    """Converts one month of GeoTIFF tiles into a single S2 Level-13 raster CSV."""
    if not geotiff_files:
        return None
    raster_dir = os.path.join(input_dir, 'raster_csv')
    os.makedirs(raster_dir, exist_ok=True)

    raster_script = os.path.join(_EE_SCRIPTS_DIR, 'raster_to_csv.py')
    raster_config_path = os.path.join(raster_dir, 'raster_filter_config.py')
    with open(raster_config_path, 'w', encoding='utf-8') as fh:
        fh.write(
            "{\n    'input_data_filter': {\n        'area': {'aggregate': 'max'},\n"
            "        'water': {'min': 1.0},\n    }\n}\n")

    raster_csv = os.path.join(raster_dir, f'dw_flood_{obs_month}.csv')
    # Stage only the explicit geotiff_files via symlinks inside an isolated
    # per-run temp directory so raster_to_csv.py never picks up stale GeoTIFFs
    # from prior runs while keeping the CLI argument short (avoiding ARG_MAX).
    with tempfile.TemporaryDirectory(
            dir=raster_dir, prefix=f'.dw_tifs_{obs_month}_') as stage_dir:
        for idx, tif_path in enumerate(geotiff_files):
            link_name = f'{idx:05d}_{os.path.basename(tif_path)}'
            os.symlink(os.path.abspath(tif_path),
                       os.path.join(stage_dir, link_name))
        geotiff_glob = os.path.join(stage_dir, '*.tif')
        subprocess.run(
            [
                sys.executable,
                raster_script,
                f'--input_geotiff={geotiff_glob}',
                f'--output_csv={raster_csv}',
                f'--output_date={obs_month}',
                f'--config={raster_config_path}',
                '--s2_level=13',
                '--output_mode=w',
            ],
            check=True,
            timeout=subprocess_timeout,
        )
    if download_script._csv_has_data_rows(raster_csv):
        return raster_csv
    logging.info('Skipping header-only or empty raster CSV: %s', raster_csv)
    return None


def _ensure_month_raster_csv(
    input_dir: str,
    obs_month: str,
    cache_dir: str = '',
    use_global_cache: bool = False,
    subprocess_timeout: int = _DEFAULT_SUBPROCESS_TIMEOUT_SECS,
) -> Optional[str]:
    """Returns a month's S2-13 raster CSV, converting downloaded GeoTIFFs if needed."""
    local_raster_csv = os.path.join(input_dir, 'raster_csv',
                                    f'dw_flood_{obs_month}.csv')
    if download_script._csv_has_data_rows(local_raster_csv):
        return local_raster_csv

    month_geotiff_dir = os.path.join(input_dir, 'geotiff', obs_month)
    tifs = sorted(glob.glob(os.path.join(month_geotiff_dir, '*.tif')))
    if not tifs:
        logging.info(
            'No raster CSV or downloaded GeoTIFFs found for %s under %s',
            obs_month, input_dir)
        return None

    raster_csv = convert_geotiffs_to_raster_csv(
        geotiff_files=tifs,
        input_dir=input_dir,
        obs_month=obs_month,
        subprocess_timeout=subprocess_timeout,
    )
    if raster_csv and use_global_cache and cache_dir:
        cached_raster_csv = os.path.join(cache_dir, 'raster_csv',
                                         f'dw_flood_{obs_month}.csv')
        download_script._copy_file_atomic(raster_csv, cached_raster_csv)
        logging.info('Persisted raster CSV for %s to cache: %s', obs_month,
                     cached_raster_csv)
    return raster_csv


def _resolve_local_place_cache(
    explicit_place_cache_file: str,
    input_dir: str,
) -> str:
    """Resolves the local place-properties cache file saved by download_script.py."""
    if explicit_place_cache_file:
        if os.path.isfile(explicit_place_cache_file):
            return explicit_place_cache_file
        raise FileNotFoundError(
            f'Specified --place_cache_file not found: {explicit_place_cache_file}'
        )
    default_local = os.path.join(input_dir, 'cache',
                                 _DEFAULT_PLACE_CACHE_FILENAME)
    if os.path.isfile(default_local) and os.path.getsize(default_local) > 0:
        return default_local
    return ''


def generate_place_svobs_for_year(
    raster_csvs: List[str],
    input_dir: str,
    year: str,
    place_cache_file: str = '',
    subprocess_timeout: int = _DEFAULT_SUBPROCESS_TIMEOUT_SECS,
) -> List[str]:
    """Runs process_events.py across a year's raster CSVs to produce P1M + P1Y place SVObs."""
    non_empty_csvs = [
        p for p in sorted(raster_csvs) if download_script._csv_has_data_rows(p)
    ]
    if not non_empty_csvs:
        return []
    events_dir = os.path.join(input_dir, 'events')
    os.makedirs(events_dir, exist_ok=True)

    events_script = os.path.join(_EE_SCRIPTS_DIR, 'process_events.py')
    event_cfg = _build_events_config(place_cache_file=place_cache_file)
    event_prefix = os.path.join(events_dir,
                                f'DynamicWorldFloods-events-{year}-')
    subprocess.run(
        [
            sys.executable,
            events_script,
            f'--input_csv={",".join(non_empty_csvs)}',
            f'--output_path={event_prefix}',
            f'--config_string={repr(event_cfg)}',
        ],
        check=True,
        timeout=subprocess_timeout,
    )
    return sorted(
        glob.glob(
            os.path.join(events_dir, '**',
                         f'DynamicWorldFloods-events-{year}-*place_svobs.csv'),
            recursive=True,
        ))


def _persist_annual_place_svobs(
    year: str,
    place_svobs_csvs: List[str],
    cache_dir: str,
) -> Optional[str]:
    """Saves a completed/updated annual place_svobs CSV to persistent cache."""
    if not cache_dir or not place_svobs_csvs:
        return None
    cache_place_dir = os.path.join(cache_dir, 'place_svobs')
    os.makedirs(cache_place_dir, exist_ok=True)
    dest = os.path.join(cache_place_dir,
                        f'DynamicWorldFloods-events-{year}-place_svobs.csv')
    _consolidate_place_svobs_csvs(place_svobs_csvs, dest)
    logging.info('Persisted annual place SVObs for %s to cache: %s', year, dest)
    return dest


def _collect_prior_year_place_svobs(
    csvs_by_year: Dict[int, List[str]],
    input_dir: str,
    cache_dir: str,
    history_start_year: int,
    min_active_year: int,
    use_global_cache: bool,
    place_cache_file: str,
    subprocess_timeout: int,
) -> None:
    """Loads complete prior-year CSVs or recomputes incomplete 2026+ prior years."""
    for yr in range(history_start_year, min_active_year):
        filename = _LEGACY_PLACE_SVOBS_FILENAME_TEMPLATE.format(year=yr)
        local_path = os.path.join(input_dir, 'place_svobs', filename)
        cached_path = (os.path.join(cache_dir, 'place_svobs', filename) if
                       (use_global_cache and cache_dir) else '')

        if download_script._is_place_svobs_year_complete([local_path], yr):
            csvs_by_year[yr] = [local_path]
            continue

        if cached_path and download_script._is_place_svobs_year_complete(
            [cached_path], yr):
            csvs_by_year[yr] = [cached_path]
            continue

        if yr < 2026:
            continue

        yr_raster_csvs: List[str] = []
        for m_start, _ in download_script.iter_month_ranges(
                f'{yr}-01-01', f'{yr + 1}-01-01'):
            raster_csv = _ensure_month_raster_csv(
                input_dir=input_dir,
                obs_month=m_start[:7],
                cache_dir=cache_dir,
                use_global_cache=use_global_cache,
                subprocess_timeout=subprocess_timeout,
            )
            if raster_csv:
                yr_raster_csvs.append(raster_csv)

        yr_place_csvs = generate_place_svobs_for_year(
            raster_csvs=yr_raster_csvs,
            input_dir=input_dir,
            year=str(yr),
            place_cache_file=place_cache_file,
            subprocess_timeout=subprocess_timeout,
        )
        expected_month = download_script._expected_completed_month_for_year(yr)
        if not download_script._is_place_svobs_year_complete(yr_place_csvs, yr):
            raise RuntimeError(
                f'Prior-year place_svobs CSV for {yr} is missing or incomplete '
                f'after recomputation (expected observationDate={expected_month})'
            )
        if use_global_cache and cache_dir:
            persisted = _persist_annual_place_svobs(str(yr), yr_place_csvs,
                                                    cache_dir)
            csvs_by_year[yr] = [persisted] if persisted else yr_place_csvs
        else:
            csvs_by_year[yr] = yr_place_csvs


def _verify_prior_years_complete(
    csvs_by_year: Dict[int, List[str]],
    history_start_year: int,
    min_active_year: int,
) -> None:
    """Raises RuntimeError if any year in [history_start_year, min_active_year) is missing or incomplete."""
    incomplete: List[str] = []
    for yr in range(history_start_year, min_active_year):
        paths = csvs_by_year.get(yr, [])
        if not download_script._is_place_svobs_year_complete(paths, yr):
            incomplete.append(
                f'{yr} (expected '
                f'{download_script._expected_completed_month_for_year(yr)})')
    if incomplete:
        raise RuntimeError(
            f'Missing or incomplete prior-year place_svobs CSVs: '
            f'{", ".join(incomplete)}')


def _write_year_split_csvs(
    csvs_by_year: Dict[int, List[str]],
    output_dir: str,
) -> Dict[str, int]:
    """Consolidates annual place_svobs CSVs into chronological split CSVs."""
    split_counts: Dict[str, int] = {}
    for split_name, start_yr, end_yr in _YEAR_SPLITS:
        split_files: List[str] = []
        for yr in sorted(csvs_by_year):
            if yr >= start_yr and (end_yr is None or yr <= end_yr):
                split_files.extend(csvs_by_year[yr])
        split_csv = os.path.join(
            output_dir, _SPLIT_FILENAME_TEMPLATE.format(split_name=split_name))
        row_count = _consolidate_place_svobs_csvs(split_files, split_csv)
        if row_count == 0:
            raise RuntimeError(
                f'Split place SVObs CSV {split_csv} ({split_name}) has 0 rows')
        split_counts[split_name] = row_count
        logging.info(
            'Wrote %d consolidated place SVObs rows for split %s to %s',
            row_count, split_name, split_csv)
    return split_counts


def main(_):
    is_default_ytd = not _FLAGS.start_date and not _FLAGS.end_date
    start_default, end_default = download_script.default_ytd_date_range()
    start_date = _FLAGS.start_date or start_default
    end_date = _FLAGS.end_date or end_default
    input_dir = os.path.abspath(_FLAGS.input_dir)
    output_dir = os.path.abspath(_FLAGS.output_dir)
    consolidated_path = os.path.join(output_dir, _FLAGS.consolidated_csv)
    cache_dir = download_script._resolve_effective_cache_dir(_FLAGS.cache_dir)
    use_global_cache = (_FLAGS.use_gcs_cache and
                        download_script._is_default_global_bounds(
                            _FLAGS.bounds))

    month_ranges = download_script.iter_month_ranges(start_date, end_date)
    os.makedirs(input_dir, exist_ok=True)
    os.makedirs(output_dir, exist_ok=True)
    if not _FLAGS.skip_existing:
        _clean_local_preprocessing_outputs(input_dir, output_dir)

    place_cache_file = _resolve_local_place_cache(_FLAGS.place_cache_file,
                                                  input_dir)
    logging.info(
        'DynamicWorld_FloodEvents_Places_AutoRefresh preprocess: '
        'start=%s, end=%s (%d months, default_ytd=%s), cache_dir=%s, '
        'place_cache=%s, in=%s, out=%s',
        start_date,
        end_date,
        len(month_ranges),
        is_default_ytd,
        cache_dir or '<none>',
        place_cache_file or '<none>',
        input_dir,
        output_dir,
    )

    raster_csvs_by_year: Dict[str, List[str]] = {}
    for m_start, _ in month_ranges:
        obs_month = m_start[:7]
        raster_csv = _ensure_month_raster_csv(
            input_dir=input_dir,
            obs_month=obs_month,
            cache_dir=cache_dir,
            use_global_cache=use_global_cache,
            subprocess_timeout=_FLAGS.subprocess_timeout_secs,
        )
        if raster_csv:
            raster_csvs_by_year.setdefault(m_start[:4], []).append(raster_csv)

    all_place_svobs_csvs: List[str] = []
    csvs_by_year: Dict[int, List[str]] = {}
    active_years = sorted(raster_csvs_by_year.keys())
    for year in active_years:
        csv_list = raster_csvs_by_year[year]
        year_place_csvs = generate_place_svobs_for_year(
            raster_csvs=csv_list,
            input_dir=input_dir,
            year=year,
            place_cache_file=place_cache_file,
            subprocess_timeout=_FLAGS.subprocess_timeout_secs,
        )
        all_place_svobs_csvs.extend(year_place_csvs)
        if year_place_csvs:
            csvs_by_year.setdefault(int(year), []).extend(year_place_csvs)
        is_ytd_for_year = any(
            os.path.basename(p) == f'dw_flood_{year}-01.csv' for p in csv_list)
        if (is_default_ytd and use_global_cache and cache_dir and
                is_ytd_for_year):
            _persist_annual_place_svobs(year, year_place_csvs, cache_dir)

    if (is_default_ytd and _FLAGS.carry_forward_prior_years and
            download_script._is_default_global_bounds(_FLAGS.bounds)):
        min_active_year = (min(int(y) for y in active_years)
                           if active_years else int(start_date[:4]))
        _collect_prior_year_place_svobs(
            csvs_by_year=csvs_by_year,
            input_dir=input_dir,
            cache_dir=cache_dir,
            history_start_year=_FLAGS.history_start_year,
            min_active_year=min_active_year,
            use_global_cache=use_global_cache,
            place_cache_file=place_cache_file,
            subprocess_timeout=_FLAGS.subprocess_timeout_secs,
        )
        _verify_prior_years_complete(
            csvs_by_year=csvs_by_year,
            history_start_year=_FLAGS.history_start_year,
            min_active_year=min_active_year,
        )
        all_place_svobs_csvs = [
            p for yr in sorted(csvs_by_year) for p in csvs_by_year[yr]
        ]

    if (is_default_ytd and
            download_script._is_default_global_bounds(_FLAGS.bounds) and
            _FLAGS.write_year_splits):
        split_counts = _write_year_split_csvs(csvs_by_year, output_dir)
        total_rows = sum(split_counts.values())
        logging.info(
            'Wrote %d total consolidated place SVObs rows across %d '
            'chronological splits (%s)',
            total_rows,
            len(split_counts),
            split_counts,
        )
    else:
        row_count = _consolidate_place_svobs_csvs(all_place_svobs_csvs,
                                                  consolidated_path)
        if row_count == 0:
            raise RuntimeError(
                f'Consolidated place SVObs CSV {consolidated_path} has 0 rows')
        logging.info(
            'Wrote %d consolidated place SVObs rows across %d months to %s',
            row_count,
            len(month_ranges),
            consolidated_path,
        )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
