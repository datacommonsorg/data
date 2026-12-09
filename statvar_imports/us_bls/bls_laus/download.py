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
"""Download and stage BLS Local Area Unemployment Statistics (LAUS) files."""

import csv
import glob
import math
import os
from pathlib import Path
import time
from typing import Dict, List, Optional, Sequence, Tuple
import zlib

from absl import app
from absl import flags
from absl import logging
from curl_cffi import requests as curl_requests

_FLAGS = flags.FLAGS

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_RAW_DIR = os.path.join(SCRIPT_DIR, 'input_files', 'raw')
DEFAULT_STAGED_DIR = os.path.join(SCRIPT_DIR, 'input_files', 'staged')
DEFAULT_PLACES_OVERRIDE_CSV = os.path.join(SCRIPT_DIR,
                                           'bls_laus_places_override.csv')

BLS_BASE_URL = 'https://download.bls.gov/pub/time.series/la'
AREA_FILE = 'la.area'
OBS_FILES: Tuple[str, ...] = (
    'la.data.2.AllStatesU',
    'la.data.3.AllStatesS',
    'la.data.60.Metro',
    'la.data.64.County',
    'la.data.65.City',
)

# Historical 1976-2020 observations are immutable (BLS annual April benchmark
# revisions only update the preceding 5 years) and are carried via the import
# automation GCS `historic/` folder. Setting start_year=2021 covers the full
# active revision window plus all future years with no upper year cap.
DEFAULT_START_YEAR = 2021
DEFAULT_NUM_SHARDS = 8

DOWNLOAD_TIMEOUT_SECS = 120
DOWNLOAD_MAX_ATTEMPTS = 3
DOWNLOAD_RETRY_DELAY_SECS = 5
DOWNLOAD_IMPERSONATE = 'chrome124'
RETRYABLE_STATUS_CODES = frozenset({403, 408, 429, 500, 502, 503, 504})

VALID_AREA_TYPES = frozenset({'A', 'B', 'F', 'G', 'H'})
SEASONAL_METHODS = {
    'U': 'BLSSeasonallyUnadjusted',
    'S': 'BLSSeasonallyAdjusted',
}
MEASURE_COLUMNS = {
    '03': 0,  # unemployment_rate
    '04': 1,  # unemployed
    '05': 2,  # employed
    '06': 3,  # labor_force
}
STAGED_HEADER = [
    'place',
    'date',
    'period',
    'seasonal',
    'unemployment_rate',
    'unemployed',
    'employed',
    'labor_force',
]


def _define_flags() -> None:
    """Define CLI flags when executed as a script."""
    flags.DEFINE_string(
        'raw_dir',
        DEFAULT_RAW_DIR,
        'Directory where unmodified raw BLS LAUS files are stored.',
    )
    flags.DEFINE_string(
        'staged_dir',
        DEFAULT_STAGED_DIR,
        'Directory where wide-format staged CSV shards are written.',
    )
    flags.DEFINE_integer(
        'start_year',
        DEFAULT_START_YEAR,
        'First calendar year (inclusive) to stage for StatVar Processor.',
    )
    flags.DEFINE_integer(
        'end_year',
        0,
        'Optional last calendar year (inclusive); 0 disables upper cutoff.',
    )
    flags.DEFINE_integer(
        'num_shards',
        DEFAULT_NUM_SHARDS,
        'Number of deterministic place-partitioned CSV shards to write.',
    )
    flags.DEFINE_bool(
        'skip_download',
        False,
        'If true, reuse existing raw BLS files in --raw_dir without downloading.',
    )


def geo_id_from_area_code(area_code: str, area_type: str) -> str:
    """Convert a 15-character BLS LAUS area_code into a Data Commons geoId DCID."""
    if len(area_code) != 15:
        raise ValueError(
            f'Invalid BLS LAUS area_code length ({len(area_code)} != 15): '
            f'{area_code!r}')
    if area_type == 'A':
        return f'geoId/{area_code[2:4]}'
    if area_type == 'B':
        return f'geoId/C{area_code[4:9]}'
    if area_type == 'F':
        return f'geoId/{area_code[2:7]}'
    if area_type in ('G', 'H'):
        return f'geoId/{area_code[2:9]}'
    raise ValueError(f'Unsupported BLS LAUS area_type_code: {area_type!r}')


def normalize_numeric_value(raw_value: str) -> str:
    """Validate a numeric BLS value and strip trailing .0 on integer values."""
    try:
        num = float(raw_value)
    except ValueError as exc:
        raise ValueError(f'Non-numeric BLS LAUS value: {raw_value!r}') from exc
    if not math.isfinite(num):
        raise ValueError(f'Non-finite BLS LAUS value: {raw_value!r}')
    if num.is_integer():
        return str(int(num))
    return str(num)


def parse_observation_date_and_period(year_str: str,
                                      period: str) -> Tuple[str, str]:
    """Map BLS (year, period) to (observationDate, observationPeriod)."""
    if period == 'M13':
        return year_str, 'P1Y'
    if len(period) == 3 and period.startswith('M') and period[1:].isdigit():
        month = int(period[1:])
        if 1 <= month <= 12:
            return f'{year_str}-{period[1:]}', 'P1M'
    raise ValueError(
        f'Unexpected BLS LAUS period {period!r} for year {year_str!r}')


def shard_index_for_place(place: str, num_shards: int) -> int:
    """Return a deterministic shard index in [0, num_shards) for a place DCID."""
    if num_shards <= 0:
        raise ValueError(f'num_shards must be positive, got {num_shards}')
    return zlib.crc32(place.encode('utf-8')) % num_shards


class _PermanentDownloadError(IOError):
    """Non-retryable HTTP download error (e.g., 404 Not Found)."""


def _validate_raw_header(filepath: str, expected_first_col: str,
                         url: str) -> None:
    """Verify a downloaded BLS TSV is non-empty, non-HTML/soft-404, has expected header and data."""
    if not os.path.exists(filepath) or os.path.getsize(filepath) == 0:
        raise ValueError(f'Downloaded file {filepath} from {url} is empty.')
    with open(filepath, 'r', encoding='utf-8', errors='replace') as fh:
        first_line = fh.readline().strip()
        second_line = ''
        for line in fh:
            if line.strip():
                second_line = line.strip()
                break
    lower_line = first_line.lower()
    if (lower_line.startswith('<!doctype') or lower_line.startswith('<html') or
            lower_line.startswith('<?xml') or 'access denied' in lower_line or
            'not found' in lower_line or '404' in lower_line):
        raise ValueError(
            f'Received HTML or soft-404 error page instead of TSV from {url}: '
            f'{first_line[:120]!r}')
    first_cols = [c.strip().lower() for c in first_line.split('\t')]
    if not first_cols or first_cols[0] != expected_first_col.lower():
        raise ValueError(
            f'Unexpected header in {filepath} from {url}: expected first '
            f'column {expected_first_col!r}, got {first_cols[:4]!r}')
    if not second_line:
        raise ValueError(
            f'Downloaded file {filepath} from {url} contains header only with '
            f'no data rows.')


def download_bls_file(
    filename: str,
    raw_dir: str,
    base_url: str = BLS_BASE_URL,
    max_attempts: int = DOWNLOAD_MAX_ATTEMPTS,
    retry_delay_secs: float = DOWNLOAD_RETRY_DELAY_SECS,
    timeout_secs: int = DOWNLOAD_TIMEOUT_SECS,
    session: Optional[curl_requests.Session] = None,
) -> str:
    """Download one BLS LAUS file atomically with bounded retries.

    Uses curl_cffi with browser TLS impersonation rather than
    util/download_util_script.py because download.bls.gov Akamai WAF blocks
    standard Python requests TLS fingerprints with HTTP 403 on GCP VMs.
    """
    Path(raw_dir).mkdir(parents=True, exist_ok=True)
    url = f'{base_url.rstrip("/")}/{filename}'
    dest_path = os.path.join(raw_dir, filename)
    tmp_path = f'{dest_path}.tmp'
    expected_first_col = 'area_type_code' if filename == AREA_FILE else 'series_id'

    delay = retry_delay_secs
    last_error: Optional[Exception] = None
    last_status: Optional[int] = None
    for attempt in range(1, max_attempts + 1):
        last_status = None
        try:
            logging.info(
                'Download attempt %d/%d: GET %s (params=None, body=None, '
                'impersonate=%s, timeout=%ds)', attempt, max_attempts, url,
                DOWNLOAD_IMPERSONATE, timeout_secs)
            if session is not None:
                response = session.get(
                    url,
                    timeout=timeout_secs,
                    stream=True,
                )
            else:
                response = curl_requests.get(
                    url,
                    impersonate=DOWNLOAD_IMPERSONATE,
                    timeout=timeout_secs,
                    stream=True,
                )
            status_code = response.status_code
            last_status = status_code
            if status_code != 200:
                response.close()
                msg = (f'HTTP {status_code} downloading GET {url} '
                       f'(attempt {attempt}/{max_attempts})')
                if status_code not in RETRYABLE_STATUS_CODES:
                    logging.error(
                        'Download status=FAILED: GET %s (params=None, '
                        'body=None, status=%d, attempt=%d/%d, retryable=False)',
                        url, status_code, attempt, max_attempts)
                    raise _PermanentDownloadError(msg)
                logging.warning(
                    'Download status=RETRY: GET %s (params=None, body=None, '
                    'status=%d, attempt=%d/%d); will retry.', url, status_code,
                    attempt, max_attempts)
                last_error = IOError(msg)
            else:
                bytes_written = 0
                try:
                    with open(tmp_path, 'wb') as out_fh:
                        for chunk in response.iter_content():
                            if chunk:
                                out_fh.write(chunk)
                                bytes_written += len(chunk)
                finally:
                    response.close()
                _validate_raw_header(tmp_path, expected_first_col, url)
                os.replace(tmp_path, dest_path)
                logging.info(
                    'Download status=SUCCESS: GET %s -> %s (params=None, '
                    'body=None, status=%d, bytes=%d)', url, dest_path,
                    status_code, bytes_written)
                return dest_path
        except _PermanentDownloadError:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            raise
        except (OSError, ValueError) as exc:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            last_error = exc
            logging.warning(
                'Download status=RETRY: GET %s (params=None, body=None, '
                'status=%s, attempt=%d/%d, error=%s)',
                url,
                last_status,
                attempt,
                max_attempts,
                exc,
            )
        except BaseException:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            raise
        if attempt < max_attempts:
            time.sleep(delay)
            delay *= 2

    logging.error(
        'Download status=FAILED: GET %s (params=None, body=None, status=%s, '
        'attempts=%d, error=%s)', url, last_status, max_attempts, last_error)
    raise IOError(
        f'Failed to download {url} to {dest_path} after {max_attempts} '
        f'attempts: {last_error}') from last_error


def download_all_files(raw_dir: str, base_url: str = BLS_BASE_URL) -> List[str]:
    """Download la.area and all configured BLS LAUS observation files."""
    files = [AREA_FILE, *OBS_FILES]
    downloaded = []
    with curl_requests.Session(impersonate=DOWNLOAD_IMPERSONATE) as session:
        for filename in files:
            downloaded.append(
                download_bls_file(filename, raw_dir, base_url, session=session))
    return downloaded


def load_places_override(override_csv_path: Optional[str]) -> Dict[str, str]:
    """Load explicit BLS area_code -> KG DCID overrides (empty dcid skips)."""
    if not override_csv_path:
        return {}
    if not os.path.exists(override_csv_path):
        raise FileNotFoundError(
            f'Places override CSV not found: {override_csv_path}')
    overrides: Dict[str, str] = {}
    with open(override_csv_path, 'r', encoding='utf-8', newline='') as fh:
        reader = csv.DictReader(fh)
        if not reader.fieldnames or 'area_code' not in reader.fieldnames or 'dcid' not in reader.fieldnames:
            raise ValueError(
                f'Missing area_code/dcid columns in {override_csv_path}: '
                f'{reader.fieldnames!r}')
        for row in reader:
            area_code = (row.get('area_code') or '').strip().upper()
            if not area_code or area_code.startswith('#'):
                continue
            if area_code in overrides:
                raise ValueError(
                    f'Duplicate area_code {area_code!r} in {override_csv_path}')
            overrides[area_code] = (row.get('dcid') or '').strip()
    logging.info('Loaded %d place overrides from %s.', len(overrides),
                 override_csv_path)
    return overrides


def load_area_map(
    area_file_path: str,
    places_override_csv: Optional[str] = DEFAULT_PLACES_OVERRIDE_CSV,
) -> Dict[str, str]:
    """Parse la.area into a mapping from 15-char area_code to geoId DCID."""
    if not os.path.exists(area_file_path):
        raise FileNotFoundError(
            f'Required BLS area file not found: {area_file_path}')
    overrides = load_places_override(places_override_csv)
    area_map: Dict[str, str] = {}
    skipped_overrides = 0
    applied_overrides = 0
    with open(area_file_path, 'r', encoding='utf-8', newline='') as fh:
        reader = csv.reader(fh, delimiter='\t')
        header = next(reader, None)
        if not header:
            raise ValueError(f'Empty BLS area file: {area_file_path}')
        cols = [c.strip().lower() for c in header]
        if 'area_type_code' not in cols or 'area_code' not in cols:
            raise ValueError(
                f'Missing area_type_code/area_code columns in {area_file_path}: '
                f'{cols!r}')
        type_idx = cols.index('area_type_code')
        code_idx = cols.index('area_code')
        for row in reader:
            if len(row) <= max(type_idx, code_idx):
                continue
            area_type = row[type_idx].strip().upper()
            if area_type not in VALID_AREA_TYPES:
                continue
            area_code = row[code_idx].strip().upper()
            if not area_code:
                continue
            if area_code in overrides:
                override_dcid = overrides[area_code]
                if not override_dcid:
                    skipped_overrides += 1
                    continue
                area_map[area_code] = override_dcid
                applied_overrides += 1
            else:
                area_map[area_code] = geo_id_from_area_code(
                    area_code, area_type)
    if not area_map:
        raise ValueError(f'No valid areas loaded from {area_file_path}')
    logging.info(
        'Loaded %d valid LAUS areas from %s (overrides_applied=%d, '
        'overrides_skipped=%d).', len(area_map), area_file_path,
        applied_overrides, skipped_overrides)
    return area_map


def stage_observations(
    raw_dir: str,
    staged_dir: str,
    start_year: int = DEFAULT_START_YEAR,
    end_year: int = 0,
    num_shards: int = DEFAULT_NUM_SHARDS,
    obs_files: Sequence[str] = OBS_FILES,
) -> Dict[str, int]:
    """Stream raw BLS TSV files into place-sharded wide CSVs for SVP."""
    if num_shards <= 0:
        raise ValueError(f'num_shards must be positive, got {num_shards}')
    if end_year and end_year < start_year:
        raise ValueError(
            f'end_year ({end_year}) cannot be less than start_year ({start_year})'
        )

    area_map = load_area_map(os.path.join(raw_dir, AREA_FILE))
    Path(staged_dir).mkdir(parents=True, exist_ok=True)

    # Prepare atomic temporary files for each shard.
    shard_final_paths = [
        os.path.join(staged_dir, f'bls_laus_shard_{idx:02d}.csv')
        for idx in range(num_shards)
    ]
    shard_tmp_paths = [f'{p}.tmp' for p in shard_final_paths]
    shard_handles = []
    shard_writers = []
    shard_row_counts = [0] * num_shards

    total_raw_rows = 0
    total_obs_staged = 0
    total_skipped_suppressed = 0
    total_skipped_year = 0
    total_skipped_area = 0
    total_skipped_measure = 0

    try:
        for tmp_path in shard_tmp_paths:
            fh = open(tmp_path, 'w', encoding='utf-8', newline='')
            shard_handles.append(fh)
            writer = csv.writer(fh, lineterminator='\n')
            writer.writerow(STAGED_HEADER)
            shard_writers.append(writer)

        for obs_filename in obs_files:
            obs_path = os.path.join(raw_dir, obs_filename)
            if not os.path.exists(obs_path):
                raise FileNotFoundError(
                    f'Required BLS observation file not found: {obs_path}')

            # Each BLS observation file covers disjoint area/seasonal series
            # (AllStatesU=U+ST, AllStatesS=S+ST, Metro=MT, County=CN,
            # City=CT/CS), so pivoting per file keeps memory bounded while
            # producing 4x fewer rows for StatVar Processor.
            file_rows: Dict[Tuple[str, str, str, str], List[str]] = {}
            file_obs = 0

            with open(obs_path, 'r', encoding='utf-8', newline='') as fh:
                reader = csv.reader(fh, delimiter='\t')
                header = next(reader, None)
                if not header:
                    raise ValueError(f'Empty BLS observation file: {obs_path}')
                cols = [c.strip().lower() for c in header]
                required = ('series_id', 'year', 'period', 'value')
                missing = [c for c in required if c not in cols]
                if missing:
                    raise ValueError(
                        f'Missing required columns {missing} in {obs_path}: '
                        f'{cols!r}')
                sid_idx = cols.index('series_id')
                year_idx = cols.index('year')
                period_idx = cols.index('period')
                val_idx = cols.index('value')
                min_cols = max(sid_idx, year_idx, period_idx, val_idx) + 1

                for line_num, row in enumerate(reader, start=2):
                    if not row:
                        continue
                    if len(row) < min_cols:
                        raise ValueError(
                            f'Malformed row {line_num} in {obs_path}: {row!r}')
                    total_raw_rows += 1

                    series_id = row[sid_idx].strip().upper()
                    if len(series_id) < 20 or not series_id.startswith('LA'):
                        raise ValueError(
                            f'Unexpected series_id {series_id!r} at '
                            f'{obs_path}:{line_num}')

                    measure_code = series_id[18:20]
                    measure_slot = MEASURE_COLUMNS.get(measure_code)
                    if measure_slot is None:
                        total_skipped_measure += 1
                        continue

                    area_code = series_id[3:18]
                    place = area_map.get(area_code)
                    if place is None:
                        total_skipped_area += 1
                        continue

                    year_str = row[year_idx].strip()
                    try:
                        year_int = int(year_str)
                    except ValueError as exc:
                        raise ValueError(f'Invalid year {year_str!r} at '
                                         f'{obs_path}:{line_num}') from exc
                    if year_int < start_year or (end_year and
                                                 year_int > end_year):
                        total_skipped_year += 1
                        continue

                    seasonal_code = series_id[2:3]
                    seasonal = SEASONAL_METHODS.get(seasonal_code)
                    if seasonal is None:
                        raise ValueError(
                            f'Invalid seasonal code {seasonal_code!r} in '
                            f'{series_id!r} at {obs_path}:{line_num}')

                    obs_date, obs_period = parse_observation_date_and_period(
                        year_str, row[period_idx].strip().upper())

                    raw_value = row[val_idx].strip()
                    if raw_value == '-':
                        # Skip non-numeric suppressed placeholders so genmcf
                        # passes check_lint_error_count with 0 errors; older
                        # pre-resolved suppressed nodes (including 2025-10) are
                        # preserved in the import automation GCS historic/
                        # folder.
                        total_skipped_suppressed += 1
                        continue
                    norm_value = normalize_numeric_value(raw_value)

                    key = (place, obs_date, obs_period, seasonal)
                    slots = file_rows.get(key)
                    if slots is None:
                        slots = ['', '', '', '']
                        file_rows[key] = slots
                    if slots[measure_slot]:
                        raise ValueError(
                            f'Duplicate observation for {key} measure '
                            f'{measure_code} at {obs_path}:{line_num}')
                    slots[measure_slot] = norm_value
                    file_obs += 1
                    total_obs_staged += 1

            for key in sorted(file_rows.keys()):
                place, obs_date, obs_period, seasonal = key
                slots = file_rows[key]
                shard_idx = shard_index_for_place(place, num_shards)
                shard_writers[shard_idx].writerow([
                    place,
                    obs_date,
                    obs_period,
                    seasonal,
                    slots[0],
                    slots[1],
                    slots[2],
                    slots[3],
                ])
                shard_row_counts[shard_idx] += 1

            logging.info(
                'Staged %s: %d observations -> %d wide rows.',
                obs_filename,
                file_obs,
                len(file_rows),
            )
            file_rows.clear()
    except BaseException:
        for fh in shard_handles:
            fh.close()
        for tmp_path in shard_tmp_paths:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        raise

    for fh in shard_handles:
        fh.close()

    if total_obs_staged == 0:
        for tmp_path in shard_tmp_paths:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        raise ValueError(
            f'No BLS LAUS observations staged for start_year={start_year}, '
            f'end_year={end_year} from {raw_dir}.')

    # Clean stale shard files from previous runs with a different shard count.
    expected_names = {os.path.basename(p) for p in shard_final_paths}
    for existing in glob.glob(os.path.join(staged_dir, 'bls_laus_shard_*.csv')):
        if os.path.basename(existing) not in expected_names:
            os.remove(existing)

    # Atomically promote non-empty shard temp files; remove empty shards if
    # running on tiny fixtures with fewer places than num_shards.
    active_shards = 0
    for tmp_path, final_path, count in zip(shard_tmp_paths, shard_final_paths,
                                           shard_row_counts):
        if count > 0:
            os.replace(tmp_path, final_path)
            active_shards += 1
        else:
            os.remove(tmp_path)
            if os.path.exists(final_path):
                os.remove(final_path)

    stats = {
        'raw_rows': total_raw_rows,
        'observations_staged': total_obs_staged,
        'skipped_suppressed': total_skipped_suppressed,
        'wide_rows_staged': sum(shard_row_counts),
        'active_shards': active_shards,
        'skipped_year': total_skipped_year,
        'skipped_area': total_skipped_area,
        'skipped_measure': total_skipped_measure,
    }
    logging.info('BLS LAUS staging complete: %s', stats)
    return stats


def main(argv: Sequence[str]) -> None:
    del argv
    if not _FLAGS.skip_download:
        download_all_files(_FLAGS.raw_dir)
    stage_observations(
        raw_dir=_FLAGS.raw_dir,
        staged_dir=_FLAGS.staged_dir,
        start_year=_FLAGS.start_year,
        end_year=_FLAGS.end_year,
        num_shards=_FLAGS.num_shards,
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
