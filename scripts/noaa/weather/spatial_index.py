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
"""Builds a 50 km ECEF spherical chord spatial index between NOAA stations and places."""

import math
import os
import sys
import tempfile
from typing import Sequence

_REPO_DIR = os.path.abspath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..'))
if _REPO_DIR not in sys.path:
    sys.path.insert(0, _REPO_DIR)

from absl import app
from absl import flags
from absl import logging
from google.cloud import storage
import numpy as np
import pandas as pd
from scipy.spatial import cKDTree

from util import log_util

# Mean Earth radius in km used by S2Earth.
R_EARTH_KM = 6371.01
DEFAULT_RADIUS_KM = 50.0
DEFAULT_PLACES_FILE = 'gs://unresolved_mcf/noaa/weather/places_centroids.parquet'
_BATCH_SIZE = 50000

_FLAGS = flags.FLAGS


def _define_flags() -> None:
    flags.DEFINE_string(
        'stations_file',
        os.path.join(os.path.dirname(os.path.abspath(__file__)), 'input_files',
                     'ghcnd-stations.txt'),
        'Path to fixed-width station catalog (ghcnd-stations.txt or lcdv2-station-list.txt).',
    )
    flags.DEFINE_string(
        'places_file',
        DEFAULT_PLACES_FILE,
        'Path to place centroids Parquet or CSV (local or gs://).',
    )
    flags.DEFINE_string(
        'output_parquet',
        os.path.join(os.path.dirname(os.path.abspath(__file__)),
                     'station2places.parquet'),
        'Output Parquet path for (station_id, place_dcid) pairs.',
    )
    flags.DEFINE_float(
        'radius_km',
        DEFAULT_RADIUS_KM,
        'Maximum spherical chord distance in km between station and place.',
    )


def parse_ghcnd_stations(stations_path: str) -> pd.DataFrame:
    """Parses fixed-width GHCN/LCDv2 station catalog into (station_id, latitude, longitude)."""
    if not os.path.exists(stations_path):
        raise FileNotFoundError(
            f'Stations metadata file not found: {stations_path}')

    rows: list[tuple[str, float, float]] = []
    with open(stations_path, 'r', encoding='utf-8', errors='replace') as f:
        for line in f:
            if len(line) < 30:
                continue
            station_id = line[0:11].strip()
            if not station_id:
                continue
            try:
                lat = float(line[12:20].strip())
                lon = float(line[21:30].strip())
            except ValueError:
                continue
            if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
                continue
            if lat == 0.0 and lon == 0.0:
                continue
            rows.append((station_id, lat, lon))

    if not rows:
        raise ValueError(f'No valid stations parsed from {stations_path}.')

    df = pd.DataFrame(rows, columns=['station_id', 'latitude', 'longitude'])
    df = df.drop_duplicates(subset=['station_id']).reset_index(drop=True)
    logging.info('Parsed %d valid stations from %s', len(df), stations_path)
    return df


def merge_station_frames(frames: Sequence[pd.DataFrame]) -> pd.DataFrame:
    """Concatenates, validates, and deduplicates station coordinate frames."""
    non_empty = [f for f in frames if f is not None and not f.empty]
    if not non_empty:
        raise ValueError('No non-empty station frames provided.')

    required = {'station_id', 'latitude', 'longitude'}
    cleaned: list[pd.DataFrame] = []
    for frame in non_empty:
        missing = required - set(frame.columns)
        if missing:
            raise ValueError(
                f'Station frame missing required columns: {sorted(missing)}')
        sub = frame[['station_id', 'latitude', 'longitude']].copy()
        sub['station_id'] = sub['station_id'].astype(str).str.strip()
        sub['latitude'] = pd.to_numeric(sub['latitude'], errors='coerce')
        sub['longitude'] = pd.to_numeric(sub['longitude'], errors='coerce')
        sub = sub.dropna(subset=['station_id', 'latitude', 'longitude'])
        sub = sub[(sub['station_id'] != '') &
                  (sub['latitude'].between(-90.0, 90.0)) &
                  (sub['longitude'].between(-180.0, 180.0)) &
                  ~((sub['latitude'] == 0.0) & (sub['longitude'] == 0.0))]
        if not sub.empty:
            cleaned.append(sub)

    if not cleaned:
        raise ValueError('No valid stations remain after coordinate filtering.')

    merged = pd.concat(cleaned, ignore_index=True)
    merged = merged.drop_duplicates(subset=['station_id'],
                                    keep='first').reset_index(drop=True)
    logging.info('Merged %d unique valid stations from %d frame(s)',
                 len(merged), len(cleaned))
    return merged


def _download_gcs_to_local(gcs_uri: str, dest_path: str) -> None:
    bucket_and_blob = gcs_uri[len('gs://'):]
    if '/' not in bucket_and_blob:
        raise ValueError(f'Invalid GCS URI: {gcs_uri}')
    bucket_name, blob_name = bucket_and_blob.split('/', 1)
    client = storage.Client()
    blob = client.bucket(bucket_name).blob(blob_name)
    if not blob.exists():
        raise FileNotFoundError(f'GCS object not found: {gcs_uri}')
    blob.download_to_filename(dest_path)


def load_places(places_path: str,
                place_filter: set[str] | None = None) -> pd.DataFrame:
    """Loads place centroids from Parquet or CSV (local or gs://)."""
    if places_path.startswith('gs://'):
        suffix = '.parquet' if places_path.endswith('.parquet') else '.csv'
        with tempfile.TemporaryDirectory() as tmpdir:
            local_tmp = os.path.join(tmpdir, f'places{suffix}')
            logging.info('Downloading place centroids from %s', places_path)
            _download_gcs_to_local(places_path, local_tmp)
            return load_places(local_tmp, place_filter=place_filter)

    if not os.path.exists(places_path):
        raise FileNotFoundError(f'Places file not found: {places_path}')

    if places_path.endswith('.parquet'):
        df = pd.read_parquet(places_path)
    else:
        df = pd.read_csv(places_path)

    if 'id' in df.columns and 'place_dcid' not in df.columns:
        df = df.rename(columns={'id': 'place_dcid'})

    required = {'place_dcid', 'latitude', 'longitude'}
    missing = required - set(df.columns)
    if missing:
        raise ValueError(
            f'Places file {places_path} missing required columns: {sorted(missing)}'
        )

    df = df[['place_dcid', 'latitude', 'longitude']].copy()
    df['place_dcid'] = df['place_dcid'].astype(str).str.strip()
    df['latitude'] = pd.to_numeric(df['latitude'], errors='coerce')
    df['longitude'] = pd.to_numeric(df['longitude'], errors='coerce')
    df = df.dropna(subset=['place_dcid', 'latitude', 'longitude'])
    df = df[(df['place_dcid'] != '') & (df['latitude'].between(-90.0, 90.0)) &
            (df['longitude'].between(-180.0, 180.0)) &
            ~((df['latitude'] == 0.0) & (df['longitude'] == 0.0))]

    if place_filter is not None:
        df = df[df['place_dcid'].isin(place_filter)]

    df = df.drop_duplicates(
        subset=['place_dcid']).sort_values('place_dcid').reset_index(drop=True)
    if df.empty:
        raise ValueError(f'No valid places loaded from {places_path}.')

    logging.info('Loaded %d valid place centroids from %s', len(df),
                 places_path)
    return df


def latlon_to_ecef(lat_deg: np.ndarray, lon_deg: np.ndarray) -> np.ndarray:
    """Converts geographic coordinates (degrees) to 3D spherical coordinates (km)."""
    lat_rad = np.radians(lat_deg)
    lon_rad = np.radians(lon_deg)
    cos_lat = np.cos(lat_rad)
    x = R_EARTH_KM * cos_lat * np.cos(lon_rad)
    y = R_EARTH_KM * cos_lat * np.sin(lon_rad)
    z = R_EARTH_KM * np.sin(lat_rad)
    return np.column_stack((x, y, z))


def max_chord_distance_km(radius_km: float) -> float:
    """Computes the 3D chord length corresponding to a surface arc of radius_km."""
    if radius_km <= 0.0:
        raise ValueError(f'radius_km must be positive, got: {radius_km}')
    return 2.0 * R_EARTH_KM * math.sin(radius_km / (2.0 * R_EARTH_KM))


def build_station_to_places(
    stations_df: pd.DataFrame,
    places_df: pd.DataFrame,
    radius_km: float = DEFAULT_RADIUS_KM,
    output_parquet: str | None = None,
) -> pd.DataFrame:
    """Builds deduplicated (station_id, place_dcid) pairs within strict < radius_km."""
    if stations_df.empty or places_df.empty:
        raise ValueError('stations_df and places_df must both be non-empty.')

    station_xyz = latlon_to_ecef(stations_df['latitude'].to_numpy(),
                                 stations_df['longitude'].to_numpy())
    place_xyz = latlon_to_ecef(places_df['latitude'].to_numpy(),
                               places_df['longitude'].to_numpy())

    station_ids = stations_df['station_id'].to_numpy()
    place_dcids = places_df['place_dcid'].to_numpy()

    chord_threshold = max_chord_distance_km(radius_km)
    tree = cKDTree(station_xyz)

    station_chunks: list[np.ndarray] = []
    place_chunks: list[np.ndarray] = []
    n_places = len(places_df)

    for start in range(0, n_places, _BATCH_SIZE):
        end = min(start + _BATCH_SIZE, n_places)
        batch_xyz = place_xyz[start:end]
        matches = tree.query_ball_point(batch_xyz, r=chord_threshold)

        # Enforce strict '<' threshold matching spherical chord radius.
        for offset, st_indices in enumerate(matches):
            if not st_indices:
                continue
            p_idx = start + offset
            idx_arr = np.asarray(st_indices, dtype=np.int64)
            dists = np.linalg.norm(station_xyz[idx_arr] - place_xyz[p_idx],
                                   axis=1)
            idx_arr = idx_arr[dists < chord_threshold]
            if idx_arr.size == 0:
                continue
            station_chunks.append(station_ids[idx_arr])
            place_chunks.append(np.repeat(place_dcids[p_idx], idx_arr.size))

    if not station_chunks:
        result_df = pd.DataFrame(columns=['station_id', 'place_dcid'])
    else:
        result_df = pd.DataFrame({
            'station_id': np.concatenate(station_chunks),
            'place_dcid': np.concatenate(place_chunks),
        })
        result_df = result_df.drop_duplicates().sort_values(
            ['station_id', 'place_dcid']).reset_index(drop=True)

    logging.info(
        'Built %d station-place pairs (radius < %.2f km, %d stations, %d places)',
        len(result_df),
        radius_km,
        len(stations_df),
        len(places_df),
    )

    if output_parquet:
        os.makedirs(os.path.dirname(os.path.abspath(output_parquet)),
                    exist_ok=True)
        tmp_path = f'{output_parquet}.tmp'
        result_df.to_parquet(tmp_path, index=False)
        os.replace(tmp_path, output_parquet)
        logging.info('Wrote spatial index to %s', output_parquet)

    return result_df


def main(_) -> None:
    log_util.configure_logging(enable_cloud_logging=True)
    stations_df = parse_ghcnd_stations(_FLAGS.stations_file)
    places_df = load_places(_FLAGS.places_file)
    build_station_to_places(
        stations_df=stations_df,
        places_df=places_df,
        radius_km=_FLAGS.radius_km,
        output_parquet=_FLAGS.output_parquet,
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
