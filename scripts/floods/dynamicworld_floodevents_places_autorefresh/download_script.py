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
"""Source download script for DynamicWorld_FloodEvents_Places_AutoRefresh.

Fetches and caches source data under `--input_dir` (`input_files/` by default)
for downstream processing by `preprocess.py`:
  - Monthly flood extent GeoTIFF tiles directly from Google Earth Engine's
    Dynamic World V1 catalog (`GOOGLE/DYNAMICWORLD/V1`) masked against
    permanent water (`UMD/hansen/global_forest_change_2025_v1_13`), saved under
    `<input_dir>/geotiff/<YYYY-MM>/*.tif` when no cached/legacy raster CSV is
    available.
  - Persistent cached or legacy production monthly S2-13 raster CSVs
    (`gs://datcom-prod-imports/scripts/floods/raster_csv/`) copied to
    `<input_dir>/raster_csv/dw_flood_<YYYY-MM>.csv`.
  - Historical `2015`–`2025` (and complete cached `2026+` prior-year) annual
    `place_svobs` CSVs bootstrapped from
    `gs://datcom-prod-imports/scripts/floods/events/place_svobs/` into
    `<input_dir>/place_svobs/`.
  - The S2 place-properties cache (`place_properties_cache_with_s2_10.pkl`)
    saved under `<input_dir>/cache/`.

Historical 2015-2025 annual `place_svobs` CSVs (2025 through `2025-10`) and
legacy `2026-01`..`2026-09` monthly raster CSVs were originally generated with
`UMD/hansen/global_forest_change_2015` (preserved verbatim for prod parity),
while newly downloaded `2026-10+` months use
`UMD/hansen/global_forest_change_2025_v1_13`.
"""

from concurrent import futures
import csv
import datetime
import os
import shutil
import sys
import tempfile
import threading
import time
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlparse

from absl import app
from absl import flags
from absl import logging
import google.auth
from google.auth.transport.requests import Request as GoogleAuthRequest
import requests

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(_SCRIPT_DIR)))
_UTIL_DIR = os.path.join(_REPO_ROOT, 'util')

for _path in (_REPO_ROOT, _UTIL_DIR):
    if _path not in sys.path:
        sys.path.append(_path)

import download_util_script  # pylint: disable=wrong-import-position

_DW_COLLECTION_ID = 'GOOGLE/DYNAMICWORLD/V1'
# Newly downloaded 2026-10+ months use Hansen v1.13; legacy bootstrapped
# 2015-2025 place_svobs CSVs and 2026-01..2026-09 raster CSVs used
# UMD/hansen/global_forest_change_2015 (preserved verbatim for prod parity).
_DEFAULT_LAND_MASK_ASSET = 'UMD/hansen/global_forest_change_2025_v1_13'
_DEFAULT_BOUNDS = '-60,-180,75,180'
_DEFAULT_INPUT_DIR = os.path.join(_SCRIPT_DIR, 'input_files')
_DEFAULT_GCS_MOUNT_DIR = os.path.join(_SCRIPT_DIR, 'gcs_folder')
_DEFAULT_PLACE_CACHE_FILE = (
    'gs://datcom-prod-imports/place_cache/place_properties_cache_with_s2_10.pkl'
)
_DEFAULT_LEGACY_RASTER_GCS_PREFIX = (
    'gs://datcom-prod-imports/scripts/floods/raster_csv')
_LEGACY_RASTER_FILENAME_TEMPLATE = (
    'ee_image_dynamic_world-band_water-r_max-mask_land-s_1000-from_'
    '{month}-01-raster_csv.csv')
_DEFAULT_LEGACY_PLACE_SVOBS_GCS_PREFIX = (
    'gs://datcom-prod-imports/scripts/floods/events/place_svobs')
_LEGACY_PLACE_SVOBS_FILENAME_TEMPLATE = (
    'DynamicWorldFloods-events-{year}-place_svobs.csv')
_DEFAULT_HISTORY_START_YEAR = 2015

_FLAGS = flags.FLAGS
_EE_INIT_LOCK = threading.Lock()
_THREAD_LOCAL = threading.local()


def _define_flags():
    flags.DEFINE_string(
        'start_date',
        '',
        'Start date (YYYY-MM-DD, inclusive) for Earth Engine Dynamic World query. '
        'Defaults to Jan 1 of the current YTD cycle (prior year Jan 1 in January).',
    )
    flags.DEFINE_string(
        'end_date',
        '',
        'End date (YYYY-MM-DD, exclusive) for Earth Engine Dynamic World query. '
        'Defaults to the first day of the current calendar month.',
    )
    flags.DEFINE_string(
        'bounds',
        _DEFAULT_BOUNDS,
        'Geographic bounding box "south,west,north,east" in degrees for Earth '
        'Engine GeoTIFF tiling.',
    )
    flags.DEFINE_float(
        'tile_size_deg',
        4.0,
        'Maximum tile width/height in degrees per Earth Engine getDownloadURL '
        'request so each tile completes well within HTTP size/timeout limits.',
    )
    flags.DEFINE_integer(
        'max_workers',
        10,
        'Maximum concurrent Earth Engine tile download workers.',
    )
    flags.DEFINE_integer(
        'scale',
        1000,
        'Spatial resolution in meters for Earth Engine GeoTIFF downloads.',
    )
    flags.DEFINE_float(
        'water_threshold',
        0.7,
        'Minimum Dynamic World water band probability to classify a flooded pixel.',
    )
    flags.DEFINE_string(
        'land_mask_asset',
        _DEFAULT_LAND_MASK_ASSET,
        'Hansen Global Forest Change Earth Engine asset for masking permanent water.',
    )
    flags.DEFINE_string(
        'ee_project',
        '',
        'GCP project ID with Earth Engine API enabled. Defaults to '
        'GOOGLE_CLOUD_PROJECT, ADC project, or datcom-import-automation-prod.',
    )
    flags.DEFINE_string(
        'input_dir',
        _DEFAULT_INPUT_DIR,
        'Local directory where downloaded GeoTIFFs, cached/legacy raster CSVs, '
        'historical annual place_svobs CSVs, and place cache files are saved.',
    )
    flags.DEFINE_string(
        'cache_dir',
        '',
        'Persistent directory (such as the executor-mounted gcs_folder) used to '
        'cache monthly raster CSVs and completed annual place_svobs CSVs across '
        'runs for global default bounds. Auto-uses ./gcs_folder if present.',
    )
    flags.DEFINE_string(
        'legacy_raster_gcs_prefix',
        _DEFAULT_LEGACY_RASTER_GCS_PREFIX,
        'Optional GCS prefix containing existing legacy monthly raster CSVs '
        '(used via object-only reads for global default bounds to bootstrap YTD '
        'months without re-downloading from Earth Engine).',
    )
    flags.DEFINE_string(
        'legacy_place_svobs_gcs_prefix',
        _DEFAULT_LEGACY_PLACE_SVOBS_GCS_PREFIX,
        'Optional GCS prefix containing historical annual place_svobs CSVs '
        '(DynamicWorldFloods-events-<YYYY>-place_svobs.csv) bootstrapped via '
        'object-only reads for default global YTD runs to preserve 2015-2025 '
        'history.',
    )
    flags.DEFINE_integer(
        'history_start_year',
        _DEFAULT_HISTORY_START_YEAR,
        'Earliest historical calendar year to bootstrap/carry forward on '
        'default global YTD runs.',
    )
    flags.DEFINE_bool(
        'carry_forward_prior_years',
        True,
        'Bootstrap/carry forward historical and cached prior-year annual '
        'place_svobs CSVs on default global YTD runs so history (2015+) and '
        'completed years across February rollovers are preserved.',
    )
    flags.DEFINE_string(
        'place_cache_file',
        _DEFAULT_PLACE_CACHE_FILE,
        'Path (local or gs://) to place_properties_cache_with_s2_10.pkl '
        'downloaded into <input_dir>/cache/ for parent place rollups.',
    )
    flags.DEFINE_bool(
        'use_gcs_cache',
        True,
        'Reuse persistent monthly raster CSVs from --cache_dir (gcs_folder) '
        'and legacy prod GCS bootstrap when running with global default bounds.',
    )
    flags.DEFINE_bool(
        'skip_existing',
        False,
        'Reuse existing local downloaded files in --input_dir instead of '
        'cleaning them at startup.',
    )


def default_month_date_range(
    reference_date: Optional[datetime.date] = None,) -> Tuple[str, str]:
    """Returns (start_date, end_date) for the previous complete calendar month."""
    today = reference_date or datetime.date.today()
    first_of_current = today.replace(day=1)
    last_of_prev = first_of_current - datetime.timedelta(days=1)
    first_of_prev = last_of_prev.replace(day=1)
    return first_of_prev.strftime('%Y-%m-%d'), first_of_current.strftime(
        '%Y-%m-%d')


def default_ytd_date_range(
    reference_date: Optional[datetime.date] = None,) -> Tuple[str, str]:
    """Returns (start_date, end_date) covering complete YTD calendar months.

    In January, returns the full previous calendar year (Jan 1..Jan 1) so
    December's final refresh completes the prior year's annual rollup.
    """
    today = reference_date or datetime.date.today()
    first_of_current = today.replace(day=1)
    if first_of_current.month == 1:
        start = first_of_current.replace(year=first_of_current.year - 1,
                                         month=1)
    else:
        start = first_of_current.replace(month=1)
    return start.strftime('%Y-%m-%d'), first_of_current.strftime('%Y-%m-%d')


def _next_month_start(dt: datetime.date) -> datetime.date:
    if dt.month == 12:
        return datetime.date(dt.year + 1, 1, 1)
    return datetime.date(dt.year, dt.month + 1, 1)


def iter_month_ranges(
    start_date: str,
    end_date: str,
) -> List[Tuple[str, str]]:
    """Splits [start_date, end_date) into per-month (start, end) ISO strings."""
    start_dt = datetime.date.fromisoformat(start_date)
    end_dt = datetime.date.fromisoformat(end_date)
    if start_dt >= end_dt:
        raise ValueError(
            f'start_date ({start_date}) must be strictly before end_date ({end_date})'
        )
    ranges: List[Tuple[str, str]] = []
    cur = start_dt
    while cur < end_dt:
        nxt = min(end_dt, _next_month_start(cur.replace(day=1)))
        ranges.append((cur.strftime('%Y-%m-%d'), nxt.strftime('%Y-%m-%d')))
        cur = nxt
    return ranges


def parse_bounds(bounds_str: str) -> Tuple[float, float, float, float]:
    """Parses 'south,west,north,east' into validated float coordinates."""
    parts = [p.strip() for p in bounds_str.split(',') if p.strip()]
    if len(parts) != 4:
        raise ValueError(
            f'Expected "south,west,north,east" bounds, got: {bounds_str!r}')
    south, west, north, east = (float(p) for p in parts)
    if not (-90.0 <= south < north <= 90.0):
        raise ValueError(
            f'Invalid latitude bounds (require -90 <= south < north <= 90): '
            f'{bounds_str!r}')
    if not (-180.0 <= west < east <= 180.0):
        raise ValueError(
            f'Invalid longitude bounds (require -180 <= west < east <= 180): '
            f'{bounds_str!r}')
    return south, west, north, east


def _is_default_global_bounds(bounds_str: str) -> bool:
    """Returns True if bounds_str matches the default global bounding box."""
    return parse_bounds(bounds_str) == parse_bounds(_DEFAULT_BOUNDS)


def generate_tiles(
    south: float,
    west: float,
    north: float,
    east: float,
    tile_size_deg: float,
) -> List[Tuple[float, float, float, float]]:
    """Splits a bounding box into sub-tiles of at most tile_size_deg."""
    if tile_size_deg < 1e-4:
        raise ValueError(
            f'tile_size_deg must be at least 1e-4 to avoid infinite loops due '
            f'to rounding, got {tile_size_deg}')
    tiles: List[Tuple[float, float, float, float]] = []
    lat = south
    while lat < north - 1e-9:
        lat_top = min(north, round(lat + tile_size_deg, 6))
        lon = west
        while lon < east - 1e-9:
            lon_right = min(east, round(lon + tile_size_deg, 6))
            tiles.append((round(lat, 6), round(lon, 6), lat_top, lon_right))
            lon = lon_right
        lat = lat_top
    return tiles


def resolve_ee_project_and_credentials(explicit_project: str = ''):
    """Resolves ADC credentials and GCP billing/EE project ID."""
    creds, adc_project = google.auth.default(scopes=[
        'https://www.googleapis.com/auth/earthengine',
        'https://www.googleapis.com/auth/cloud-platform',
    ])
    creds.refresh(GoogleAuthRequest())
    project = (explicit_project or os.environ.get('GOOGLE_CLOUD_PROJECT', '') or
               adc_project or 'datcom-import-automation-prod')
    return creds, project


def init_earth_engine(explicit_project: str = ''):
    """Initializes the Earth Engine SDK with ADC credentials."""
    import ee  # pylint: disable=import-outside-toplevel

    with _EE_INIT_LOCK:
        creds, project = resolve_ee_project_and_credentials(explicit_project)
        logging.info('Initializing Earth Engine with project %s', project)
        ee.Initialize(credentials=creds, project=project)
        return ee


def build_dynamic_world_flood_image(
    ee_module,
    start_date: str,
    end_date: str,
    region_geometry,
    water_threshold: float = 0.7,
    land_mask_asset: str = _DEFAULT_LAND_MASK_ASSET,
):
    """Builds a binary non-permanent water image from GOOGLE/DYNAMICWORLD/V1."""
    dw_water = (ee_module.ImageCollection(_DW_COLLECTION_ID).filterDate(
        start_date, end_date).filterBounds(region_geometry).select('water').map(
            lambda img: img.gte(water_threshold).rename('water')).max())
    if land_mask_asset:
        land_mask = ee_module.Image(land_mask_asset).select('datamask').eq(1)
        dw_water = dw_water.updateMask(land_mask)
    # Unmask to 0 before exporting so masked ocean/dry pixels become 0.0
    # rather than -inf nodata, which scripts/earthengine/raster_to_csv.py
    # would otherwise process via `np.where(arr != 0)`.
    return dw_water.unmask(0).toFloat()


def _tile_has_flood_pixels(tif_path: str) -> bool:
    """Returns True if a GeoTIFF tile contains at least one flood pixel (>= 1).

    Used during download to discard completely empty ocean/desert tiles from
    the 4x4 degree global grid (analogous to skipping empty/no-bands responses).
    """
    import numpy as np
    import rasterio

    with rasterio.open(tif_path) as src:
        band = src.read(1)
        return bool(np.any(np.isfinite(band) & (band >= 1.0)))


def _sanitize_url(url: str) -> str:
    parsed = urlparse(url)
    return f'{parsed.scheme}://{parsed.netloc}{parsed.path}'


def _get_http_session() -> requests.Session:
    """Returns a reusable per-thread requests.Session for tile downloads."""
    session = getattr(_THREAD_LOCAL, 'session', None)
    if session is None:
        session = requests.Session()
        _THREAD_LOCAL.session = session
    return session


def _csv_has_data_rows(csv_path: str) -> bool:
    """Returns True if csv_path exists and has at least one non-header row."""
    if not csv_path or not os.path.exists(csv_path) or os.path.getsize(
            csv_path) == 0:
        return False
    with open(csv_path, 'r', encoding='utf-8', newline='') as fh:
        reader = csv.reader(fh)
        header = next(reader, None)
        if not header:
            return False
        return next(reader, None) is not None


def _download_with_util_atomic(
    url: str,
    target_path: str,
    headers: Optional[Dict[str, str]] = None,
    tries: int = 3,
    delay: int = 5,
    backoff: int = 2,
    session: Optional[requests.Session] = None,
) -> bool:
    """Downloads a URL via download_util_script and moves it atomically."""
    os.makedirs(os.path.dirname(target_path), exist_ok=True)
    http_session = session or _get_http_session()
    with tempfile.TemporaryDirectory(dir=os.path.dirname(target_path),
                                     prefix='.dw_dl_') as tmp_dir:
        ok = download_util_script.download_file(
            url=url,
            output_folder=tmp_dir,
            unzip=False,
            headers=headers,
            tries=tries,
            delay=delay,
            backoff=backoff,
            session=http_session,
        )
        if not ok:
            return False
        downloaded_files = [
            f for f in os.listdir(tmp_dir)
            if os.path.isfile(os.path.join(tmp_dir, f))
        ]
        if not downloaded_files:
            return False
        src_file = os.path.join(tmp_dir, downloaded_files[0])
        if os.path.getsize(src_file) == 0:
            logging.warning('Downloaded empty file for %s', target_path)
            return False
        os.replace(src_file, target_path)
        return True


def _format_tile_name(
    start_date: str,
    end_date: str,
    tile: Tuple[float, float, float, float],
) -> str:
    south, west, north, east = tile
    return f'dw_flood_{start_date}_{end_date}_{south}_{west}_{north}_{east}.tif'


def _download_single_tile(
    idx: int,
    total_tiles: int,
    tile: Tuple[float, float, float, float],
    geotiff_dir: str,
    start_date: str,
    end_date: str,
    scale: int,
    water_threshold: float,
    land_mask_asset: str,
    skip_existing: bool,
    retry_tries: int,
    retry_delay: int,
    retry_backoff: int,
    ee_module,
) -> Optional[str]:
    """Downloads one GeoTIFF tile or returns None if the tile has no imagery."""
    tile_path = os.path.join(geotiff_dir,
                             _format_tile_name(start_date, end_date, tile))
    if skip_existing and os.path.exists(tile_path) and os.path.getsize(
            tile_path) > 0:
        if not _tile_has_flood_pixels(tile_path):
            os.remove(tile_path)
            return None
        logging.info('[%d/%d] Skipping existing tile: %s', idx, total_tiles,
                     tile_path)
        return tile_path

    t_south, t_west, t_north, t_east = tile
    region = ee_module.Geometry.Rectangle([t_west, t_south, t_east, t_north])
    image = build_dynamic_world_flood_image(
        ee_module=ee_module,
        start_date=start_date,
        end_date=end_date,
        region_geometry=region,
        water_threshold=water_threshold,
        land_mask_asset=land_mask_asset,
    )

    last_error = None
    url = ''
    current_delay = retry_delay
    for attempt in range(1, retry_tries + 1):
        try:
            url = image.getDownloadURL({
                'scale': scale,
                'crs': 'EPSG:4326',
                'region': region,
                'format': 'GEO_TIFF',
            })
            break
        except Exception as exc:  # pylint: disable=broad-except
            if 'no bands' in str(exc).lower():
                logging.debug(
                    '[%d/%d] No Dynamic World imagery for tile %s in [%s, %s); skipping.',
                    idx,
                    total_tiles,
                    tile,
                    start_date,
                    end_date,
                )
                return None
            last_error = exc
            logging.warning(
                'Tile %d/%d getDownloadURL attempt %d/%d failed: %s',
                idx,
                total_tiles,
                attempt,
                retry_tries,
                exc,
            )
            if attempt < retry_tries:
                time.sleep(current_delay)
                current_delay *= retry_backoff

    if not url:
        raise RuntimeError(
            f'Failed to get Earth Engine download URL for tile {tile}: {last_error}'
        )

    logging.info(
        '[%d/%d] Downloading tile %s from %s',
        idx,
        total_tiles,
        os.path.basename(tile_path),
        _sanitize_url(url),
    )
    if _download_with_util_atomic(
            url=url,
            target_path=tile_path,
            tries=retry_tries,
            delay=retry_delay,
            backoff=retry_backoff,
    ):
        if not _tile_has_flood_pixels(tile_path):
            logging.debug(
                '[%d/%d] Tile %s has no flood pixels; removing.',
                idx,
                total_tiles,
                os.path.basename(tile_path),
            )
            os.remove(tile_path)
            return None
        return tile_path
    raise RuntimeError(f'Download failed for Earth Engine tile {tile}')


def download_earthengine_tiles(
    output_dir: str,
    start_date: str,
    end_date: str,
    bounds_str: str,
    tile_size_deg: float = 4.0,
    scale: int = 1000,
    water_threshold: float = 0.7,
    land_mask_asset: str = _DEFAULT_LAND_MASK_ASSET,
    ee_project: str = '',
    skip_existing: bool = False,
    retry_tries: int = 3,
    retry_delay: int = 5,
    retry_backoff: int = 2,
    max_workers: int = 10,
    ee_module=None,
) -> List[str]:
    """Downloads GeoTIFF flood tiles directly from GOOGLE/DYNAMICWORLD/V1."""
    south, west, north, east = parse_bounds(bounds_str)
    tiles = generate_tiles(south, west, north, east, tile_size_deg)
    obs_month = start_date[:7]
    geotiff_dir = os.path.join(output_dir, 'geotiff', obs_month)
    os.makedirs(geotiff_dir, exist_ok=True)

    if ee_module is None:
        ee_module = init_earth_engine(ee_project)

    workers = max(1, min(max_workers, len(tiles)))
    results: Dict[int, str] = {}
    if workers == 1:
        for idx, tile in enumerate(tiles, start=1):
            path = _download_single_tile(
                idx=idx,
                total_tiles=len(tiles),
                tile=tile,
                geotiff_dir=geotiff_dir,
                start_date=start_date,
                end_date=end_date,
                scale=scale,
                water_threshold=water_threshold,
                land_mask_asset=land_mask_asset,
                skip_existing=skip_existing,
                retry_tries=retry_tries,
                retry_delay=retry_delay,
                retry_backoff=retry_backoff,
                ee_module=ee_module,
            )
            if path:
                results[idx] = path
    else:
        with futures.ThreadPoolExecutor(max_workers=workers) as executor:
            future_to_idx = {
                executor.submit(
                    _download_single_tile,
                    idx,
                    len(tiles),
                    tile,
                    geotiff_dir,
                    start_date,
                    end_date,
                    scale,
                    water_threshold,
                    land_mask_asset,
                    skip_existing,
                    retry_tries,
                    retry_delay,
                    retry_backoff,
                    ee_module,
                ):
                    idx for idx, tile in enumerate(tiles, start=1)
            }
            for future in futures.as_completed(future_to_idx):
                idx = future_to_idx[future]
                path = future.result()
                if path:
                    results[idx] = path

    return [results[idx] for idx in sorted(results)]


def _resolve_place_cache_file(
    place_cache_file: str,
    input_dir: str,
) -> str:
    """Downloads a gs:// place cache pickle locally using object-only read."""
    if not place_cache_file or not place_cache_file.startswith('gs://'):
        return place_cache_file

    parsed = urlparse(place_cache_file)
    bucket_name = parsed.netloc
    blob_name = parsed.path.lstrip('/')
    cache_dir = os.path.join(input_dir, 'cache')
    os.makedirs(cache_dir, exist_ok=True)
    local_path = os.path.join(cache_dir, os.path.basename(blob_name))

    if os.path.exists(local_path) and os.path.getsize(local_path) > 0:
        logging.info('Using cached place property file: %s', local_path)
        return local_path

    from google.cloud import storage  # pylint: disable=import-outside-toplevel

    client = storage.Client()
    blob = client.bucket(bucket_name).blob(blob_name)
    tmp_path = f'{local_path}.tmp.{os.getpid()}'
    logging.info('Downloading place cache %s to %s', place_cache_file,
                 local_path)
    try:
        blob.download_to_filename(tmp_path)
        os.replace(tmp_path, local_path)
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise
    return local_path


def _copy_file_atomic(src_path: str, dst_path: str) -> None:
    """Copies src_path to dst_path atomically via a temp file in dst_path's dir."""
    dst_dir = os.path.dirname(dst_path)
    if dst_dir:
        os.makedirs(dst_dir, exist_ok=True)
    tmp_path = f'{dst_path}.tmp.{os.getpid()}'
    try:
        shutil.copyfile(src_path, tmp_path)
        os.replace(tmp_path, dst_path)
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


def _try_download_gcs_object(gcs_uri: str, local_path: str) -> bool:
    """Downloads a single gs:// object atomically without bucket listing.

    Returns True if the object was found and downloaded with non-zero size,
    or False if the object does not exist or cannot be read.
    """
    if not gcs_uri or not gcs_uri.startswith('gs://'):
        return False
    parsed = urlparse(gcs_uri)
    bucket_name = parsed.netloc
    blob_name = parsed.path.lstrip('/')
    if not bucket_name or not blob_name:
        return False

    os.makedirs(os.path.dirname(local_path), exist_ok=True)
    tmp_path = f'{local_path}.tmp.{os.getpid()}'
    try:
        from google.api_core import exceptions as gcp_exceptions  # pylint: disable=import-outside-toplevel
        from google.cloud import storage  # pylint: disable=import-outside-toplevel

        client = storage.Client()
        blob = client.bucket(bucket_name).blob(blob_name)
        blob.download_to_filename(tmp_path)
        if not os.path.exists(tmp_path) or os.path.getsize(tmp_path) == 0:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            return False
        os.replace(tmp_path, local_path)
        return True
    except gcp_exceptions.NotFound:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        logging.info('Legacy GCS object not found: %s', gcs_uri)
        return False
    except Exception as exc:  # pylint: disable=broad-except
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        logging.warning('Could not download GCS object %s (%s).', gcs_uri, exc)
        return False


def _resolve_effective_cache_dir(explicit_cache_dir: str) -> str:
    """Returns explicit cache dir, or ./gcs_folder if mounted by executor."""
    if explicit_cache_dir:
        return os.path.abspath(explicit_cache_dir)
    if os.path.isdir(_DEFAULT_GCS_MOUNT_DIR):
        return _DEFAULT_GCS_MOUNT_DIR
    return ''


def _clean_local_downloads(input_dir: str) -> None:
    """Removes stale local download directories before a fresh fetch."""
    for subdir in ('geotiff', 'raster_csv', 'place_svobs'):
        path = os.path.join(input_dir, subdir)
        if os.path.isdir(path):
            logging.info('Cleaning stale download directory: %s', path)
            shutil.rmtree(path)


def _expected_completed_month_for_year(year: int) -> str:
    """Returns the required terminal YYYY-MM observationDate for a prior year.

    Legacy production 2025 history ends at 2025-10; all other completed
    calendar years (2015-2024 and 2026+) must be complete through YYYY-12.
    """
    if year == 2025:
        return '2025-10'
    return f'{year}-12'


def _place_svobs_csv_has_date(csv_path: str, target_date: str) -> bool:
    """Returns True if csv_path has a row with observationDate == target_date."""
    if (not csv_path or not os.path.isfile(csv_path) or
            os.path.getsize(csv_path) == 0):
        return False
    with open(csv_path, 'r', encoding='utf-8', newline='') as fh:
        reader = csv.reader(fh)
        header = next(reader, None)
        if not header:
            return False
        try:
            date_idx = header.index('observationDate')
        except ValueError:
            return False
        for row in reader:
            if len(row) > date_idx and row[date_idx].strip() == target_date:
                return True
    return False


def _is_place_svobs_year_complete(csv_paths: List[str], year: int) -> bool:
    """Returns True if any CSV in csv_paths has rows through year's final month."""
    expected_month = _expected_completed_month_for_year(year)
    return any(
        _csv_has_data_rows(p) and _place_svobs_csv_has_date(p, expected_month)
        for p in csv_paths)


def fetch_month_source_data(
    input_dir: str,
    start_date: str,
    end_date: str,
    bounds_str: str = _DEFAULT_BOUNDS,
    tile_size_deg: float = 4.0,
    scale: int = 1000,
    water_threshold: float = 0.7,
    land_mask_asset: str = _DEFAULT_LAND_MASK_ASSET,
    ee_project: str = '',
    skip_existing: bool = False,
    use_gcs_cache: bool = True,
    max_workers: int = 10,
    cache_dir: str = '',
    legacy_raster_gcs_prefix: str = _DEFAULT_LEGACY_RASTER_GCS_PREFIX,
    ee_module=None,
) -> Tuple[Optional[str], List[str], object]:
    """Fetches one month's cached/legacy raster CSV or raw Earth Engine GeoTIFFs.

    Lookup order:
      1. Local <input_dir>/raster_csv/dw_flood_<YYYY-MM>.csv (if skip_existing)
      2. Persistent cache <cache_dir>/raster_csv/dw_flood_<YYYY-MM>.csv
         (if use_gcs_cache and global default bounds)
      3. Legacy prod GCS raster CSV (object-only read, written through to cache,
         if use_gcs_cache and global default bounds)
      4. Direct Earth Engine GeoTIFF download into <input_dir>/geotiff/<YYYY-MM>/
         for downstream conversion by preprocess.py.

    Returns:
      (raster_csv_path_or_none, downloaded_geotiff_paths, ee_module)
    """
    obs_month = start_date[:7]
    raster_dir = os.path.join(input_dir, 'raster_csv')
    local_raster_csv = os.path.join(raster_dir, f'dw_flood_{obs_month}.csv')
    use_global_cache = use_gcs_cache and _is_default_global_bounds(bounds_str)
    cached_raster_csv = (os.path.join(cache_dir, 'raster_csv',
                                      f'dw_flood_{obs_month}.csv') if
                         (use_global_cache and cache_dir) else '')

    if skip_existing and _csv_has_data_rows(local_raster_csv):
        logging.info('Reusing existing local raster CSV for %s: %s', obs_month,
                     local_raster_csv)
        return local_raster_csv, [], ee_module

    if cached_raster_csv and _csv_has_data_rows(cached_raster_csv):
        logging.info('Reusing cached raster CSV for %s from %s', obs_month,
                     cached_raster_csv)
        _copy_file_atomic(cached_raster_csv, local_raster_csv)
        return local_raster_csv, [], ee_module

    if use_global_cache and legacy_raster_gcs_prefix:
        legacy_name = _LEGACY_RASTER_FILENAME_TEMPLATE.format(month=obs_month)
        legacy_uri = f'{legacy_raster_gcs_prefix.rstrip("/")}/{legacy_name}'
        if _try_download_gcs_object(legacy_uri, local_raster_csv):
            if _csv_has_data_rows(local_raster_csv):
                logging.info('Bootstrapped raster CSV for %s from %s',
                             obs_month, legacy_uri)
                if cached_raster_csv:
                    _copy_file_atomic(local_raster_csv, cached_raster_csv)
                return local_raster_csv, [], ee_module
            os.remove(local_raster_csv)

    if ee_module is None:
        ee_module = init_earth_engine(ee_project)

    tifs = download_earthengine_tiles(
        output_dir=input_dir,
        start_date=start_date,
        end_date=end_date,
        bounds_str=bounds_str,
        tile_size_deg=tile_size_deg,
        scale=scale,
        water_threshold=water_threshold,
        land_mask_asset=land_mask_asset,
        ee_project=ee_project,
        skip_existing=skip_existing,
        max_workers=max_workers,
        ee_module=ee_module,
    )
    return None, tifs, ee_module


def _bootstrap_legacy_place_svobs_csvs(
    input_dir: str,
    cache_dir: str,
    legacy_place_svobs_gcs_prefix: str,
    history_start_year: int,
    before_year: int,
    use_gcs_cache: bool = True,
) -> Dict[int, str]:
    """Fetches historical annual place_svobs CSVs for [history_start_year, before_year).

    Saves each verified year to `<input_dir>/place_svobs/` (checking persistent
    `<cache_dir>/place_svobs/` first, then falling back to object-only reads
    from `legacy_place_svobs_gcs_prefix` and writing through to `cache_dir`).
    """
    if history_start_year >= before_year:
        return {}
    local_place_dir = os.path.join(input_dir, 'place_svobs')
    os.makedirs(local_place_dir, exist_ok=True)
    resolved: Dict[int, str] = {}
    missing_years: List[int] = []

    for year in range(history_start_year, before_year):
        filename = _LEGACY_PLACE_SVOBS_FILENAME_TEMPLATE.format(year=year)
        expected_month = _expected_completed_month_for_year(year)
        cached_path = (os.path.join(cache_dir, 'place_svobs', filename) if
                       (use_gcs_cache and cache_dir) else '')
        local_path = os.path.join(local_place_dir, filename)

        if _is_place_svobs_year_complete([local_path], year):
            logging.info(
                'Reusing local historical place_svobs CSV for %d (verified %s): %s',
                year, expected_month, local_path)
            resolved[year] = local_path
            continue

        if cached_path and _is_place_svobs_year_complete([cached_path], year):
            logging.info(
                'Copying cached historical place_svobs CSV for %d (verified %s): %s',
                year, expected_month, cached_path)
            _copy_file_atomic(cached_path, local_path)
            resolved[year] = local_path
            continue

        if use_gcs_cache and legacy_place_svobs_gcs_prefix:
            legacy_uri = (
                f'{legacy_place_svobs_gcs_prefix.rstrip("/")}/{filename}')
            if _try_download_gcs_object(legacy_uri, local_path):
                if _is_place_svobs_year_complete([local_path], year):
                    logging.info(
                        'Bootstrapped historical place_svobs CSV for %d '
                        '(verified %s) from %s', year, expected_month,
                        legacy_uri)
                    if cached_path:
                        _copy_file_atomic(local_path, cached_path)
                    resolved[year] = local_path
                    continue
                logging.warning(
                    'Legacy place_svobs CSV %s is incomplete (missing %s)',
                    legacy_uri, expected_month)
                os.remove(local_path)

        missing_years.append(year)

    if missing_years:
        raise RuntimeError(
            f'Missing or incomplete historical place_svobs CSVs for year(s) '
            f'{missing_years} (checked cache_dir={cache_dir!r} and '
            f'legacy_place_svobs_gcs_prefix={legacy_place_svobs_gcs_prefix!r})')
    return resolved


def _prepare_post_legacy_prior_years_for_download(
    input_dir: str,
    cache_dir: str,
    start_year: int,
    min_active_year: int,
    use_gcs_cache: bool,
) -> List[Tuple[str, str]]:
    """Copies complete cached 2026+ prior years locally; returns months to fetch.

    For any prior year in `[start_year, min_active_year)` whose cached annual
    CSV is missing or incomplete (missing `YYYY-12`), returns all 12 calendar
    month windows so `download_script.py` fetches its source rasters/GeoTIFFs
    for `preprocess.py` to recompute.
    """
    local_place_dir = os.path.join(input_dir, 'place_svobs')
    os.makedirs(local_place_dir, exist_ok=True)
    extra_months: List[Tuple[str, str]] = []

    for yr in range(start_year, min_active_year):
        expected_month = _expected_completed_month_for_year(yr)
        filename = _LEGACY_PLACE_SVOBS_FILENAME_TEMPLATE.format(year=yr)
        local_path = os.path.join(local_place_dir, filename)
        cached_path = (os.path.join(cache_dir, 'place_svobs', filename) if
                       (use_gcs_cache and cache_dir) else '')

        if _is_place_svobs_year_complete([local_path], yr):
            logging.info(
                'Reusing local complete place_svobs CSV for prior year %d '
                '(verified %s): %s', yr, expected_month, local_path)
            continue

        if cached_path and _is_place_svobs_year_complete([cached_path], yr):
            logging.info(
                'Copying complete cached place_svobs CSV for prior year %d '
                '(verified %s): %s', yr, expected_month, cached_path)
            _copy_file_atomic(cached_path, local_path)
            continue

        if cached_path and os.path.isfile(cached_path):
            logging.warning(
                'Cached place_svobs CSV for %d (%s) is incomplete (missing '
                '%s); queueing full calendar year %d for download.', yr,
                cached_path, expected_month, yr)
        else:
            logging.warning(
                'Missing cached place_svobs CSV for prior year %d '
                '(cache_dir=%r); queueing full calendar year %d for download.',
                yr, cache_dir or '<none>', yr)
        extra_months.extend(iter_month_ranges(f'{yr}-01-01', f'{yr + 1}-01-01'))

    return extra_months


def main(_):
    is_default_ytd = not _FLAGS.start_date and not _FLAGS.end_date
    start_default, end_default = default_ytd_date_range()
    start_date = _FLAGS.start_date or start_default
    end_date = _FLAGS.end_date or end_default
    input_dir = os.path.abspath(_FLAGS.input_dir)
    cache_dir = _resolve_effective_cache_dir(_FLAGS.cache_dir)
    use_global_cache = _is_default_global_bounds(_FLAGS.bounds)

    month_ranges = iter_month_ranges(start_date, end_date)
    os.makedirs(input_dir, exist_ok=True)
    if not _FLAGS.skip_existing:
        _clean_local_downloads(input_dir)

    logging.info(
        'DynamicWorld_FloodEvents_Places_AutoRefresh download: '
        'start=%s, end=%s (%d months, default_ytd=%s), bounds=%s, '
        'cache_dir=%s, use_gcs_cache=%s, skip_existing=%s, place_cache=%s, '
        'in=%s',
        start_date,
        end_date,
        len(month_ranges),
        is_default_ytd,
        _FLAGS.bounds,
        cache_dir or '<none>',
        _FLAGS.use_gcs_cache,
        _FLAGS.skip_existing,
        _FLAGS.place_cache_file,
        input_dir,
    )

    if _FLAGS.place_cache_file:
        _resolve_place_cache_file(_FLAGS.place_cache_file, input_dir)

    extra_prior_months: List[Tuple[str, str]] = []
    if (is_default_ytd and _FLAGS.carry_forward_prior_years and
            use_global_cache):
        min_active_year = min(int(m_start[:4]) for m_start, _ in month_ranges)
        bootstrap_end_year = min(min_active_year, 2026)
        _bootstrap_legacy_place_svobs_csvs(
            input_dir=input_dir,
            cache_dir=cache_dir,
            legacy_place_svobs_gcs_prefix=(
                _FLAGS.legacy_place_svobs_gcs_prefix),
            history_start_year=_FLAGS.history_start_year,
            before_year=bootstrap_end_year,
            use_gcs_cache=_FLAGS.use_gcs_cache,
        )
        post_legacy_start_year = max(_FLAGS.history_start_year, 2026)
        extra_prior_months = _prepare_post_legacy_prior_years_for_download(
            input_dir=input_dir,
            cache_dir=cache_dir,
            start_year=post_legacy_start_year,
            min_active_year=min_active_year,
            use_gcs_cache=_FLAGS.use_gcs_cache,
        )

    ee_module = None
    raster_csv_count = 0
    geotiff_count = 0
    for m_start, m_end in month_ranges + extra_prior_months:
        logging.info('Fetching month window [%s, %s)', m_start, m_end)
        raster_csv, tifs, ee_module = fetch_month_source_data(
            input_dir=input_dir,
            start_date=m_start,
            end_date=m_end,
            bounds_str=_FLAGS.bounds,
            tile_size_deg=_FLAGS.tile_size_deg,
            scale=_FLAGS.scale,
            water_threshold=_FLAGS.water_threshold,
            land_mask_asset=_FLAGS.land_mask_asset,
            ee_project=_FLAGS.ee_project,
            skip_existing=_FLAGS.skip_existing,
            use_gcs_cache=_FLAGS.use_gcs_cache,
            max_workers=_FLAGS.max_workers,
            cache_dir=cache_dir,
            legacy_raster_gcs_prefix=_FLAGS.legacy_raster_gcs_prefix,
            ee_module=ee_module,
        )
        if raster_csv:
            raster_csv_count += 1
        geotiff_count += len(tifs)

    logging.info(
        'Completed download stage: %d cached/legacy raster CSV(s), %d GeoTIFF '
        'tile(s) saved under %s',
        raster_csv_count,
        geotiff_count,
        input_dir,
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
