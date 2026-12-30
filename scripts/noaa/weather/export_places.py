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
"""Exports Data Commons subnational Place centroids from the BigQuery Spanner prod copy."""

import os
import sys
import tempfile

_REPO_DIR = os.path.abspath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..'))
if _REPO_DIR not in sys.path:
    sys.path.insert(0, _REPO_DIR)

from absl import app
from absl import flags
from absl import logging
from google.cloud import bigquery
from google.cloud import storage

from util import log_util

TARGET_PLACE_TYPES = (
    'City',
    'County',
    'CensusZipCodeTabulationArea',
    'CensusCountyDivision',
    'IPCCPlace_50',
    'AdministrativeArea2',
    'AdministrativeArea3',
    'EurostatNUTS2',
    'EurostatNUTS3',
)

DEFAULT_PROJECT_ID = 'datcom-store'
DEFAULT_DATASET = 'spanner_dc_graph_prod_DEFAULT'

_FLAGS = flags.FLAGS


def _define_flags() -> None:
    flags.DEFINE_string(
        'project_id',
        DEFAULT_PROJECT_ID,
        'GCP project ID used to execute the BigQuery Spanner prod copy query.',
    )
    flags.DEFINE_string(
        'dataset',
        DEFAULT_DATASET,
        'BigQuery dataset containing the Spanner prod copy (Node and Edge tables).',
    )
    flags.DEFINE_string(
        'output_path',
        os.path.join(os.path.dirname(os.path.abspath(__file__)),
                     'places_centroids.parquet'),
        'Destination Parquet path (local path or gs://bucket/object).',
    )


def build_places_query(project_id: str, dataset: str) -> str:
    """Returns the BigQuery SQL query against Spanner prod copy Node & Edge tables."""
    types_sql = ', '.join(f"'{t}'" for t in TARGET_PLACE_TYPES)
    node_table = f'`{project_id}.{dataset}.Node`'
    edge_table = f'`{project_id}.{dataset}.Edge`'
    return f"""
    WITH target_places AS (
      SELECT
        n.subject_id AS place_dcid,
        (
          SELECT t
          FROM UNNEST(JSON_VALUE_ARRAY(n.types)) AS t
          WHERE t IN ({types_sql})
          ORDER BY t
          LIMIT 1
        ) AS place_type
      FROM {node_table} n
      WHERE EXISTS (
        SELECT 1
        FROM UNNEST(JSON_VALUE_ARRAY(n.types)) AS t
        WHERE t IN ({types_sql})
      )
    ),
    coords AS (
      SELECT
        tp.place_dcid,
        ANY_VALUE(tp.place_type) AS place_type,
        AVG(CASE
          WHEN e.predicate = 'latitude'
            AND SAFE_CAST(v.value AS FLOAT64) BETWEEN -90.0 AND 90.0
          THEN SAFE_CAST(v.value AS FLOAT64)
        END) AS latitude,
        MIN(CASE
          WHEN e.predicate = 'longitude'
            AND SAFE_CAST(v.value AS FLOAT64) BETWEEN -180.0 AND 180.0
          THEN SAFE_CAST(v.value AS FLOAT64)
        END) AS min_lon,
        MAX(CASE
          WHEN e.predicate = 'longitude'
            AND SAFE_CAST(v.value AS FLOAT64) BETWEEN -180.0 AND 180.0
          THEN SAFE_CAST(v.value AS FLOAT64)
        END) AS max_lon,
        AVG(CASE
          WHEN e.predicate = 'longitude'
            AND SAFE_CAST(v.value AS FLOAT64) BETWEEN -180.0 AND 180.0
          THEN SAFE_CAST(v.value AS FLOAT64)
        END) AS avg_lon
      FROM target_places tp
      JOIN {edge_table} e
        ON e.subject_id = tp.place_dcid
      JOIN {node_table} v
        ON e.object_id = v.subject_id
      WHERE e.predicate IN ('latitude', 'longitude')
      GROUP BY tp.place_dcid
    )
    SELECT
      place_dcid,
      place_type,
      latitude,
      CASE
        WHEN max_lon - min_lon <= 180.0 THEN avg_lon
        ELSE min_lon
      END AS longitude
    FROM coords
    WHERE latitude IS NOT NULL
      AND avg_lon IS NOT NULL
      AND NOT (latitude = 0.0 AND avg_lon = 0.0)
    ORDER BY place_dcid
    """


def _upload_gcs_file(local_path: str, gcs_uri: str) -> None:
    if not gcs_uri.startswith('gs://'):
        raise ValueError(f'Expected gs:// URI, got: {gcs_uri}')
    bucket_and_blob = gcs_uri[len('gs://'):]
    if '/' not in bucket_and_blob:
        raise ValueError(f'Invalid GCS URI (missing object path): {gcs_uri}')
    bucket_name, blob_name = bucket_and_blob.split('/', 1)
    client = storage.Client()
    blob = client.bucket(bucket_name).blob(blob_name)
    blob.upload_from_filename(local_path)


def export_places_centroids(project_id: str, dataset: str,
                            output_path: str) -> int:
    """Queries Spanner prod copy Node/Edge tables and writes centroids to Parquet."""
    query = build_places_query(project_id, dataset)
    logging.info(
        'Executing BigQuery Place centroid export from %s.%s (Node/Edge)',
        project_id,
        dataset,
    )
    client = bigquery.Client(project=project_id)
    df = client.query(query).to_dataframe()

    if df.empty:
        raise RuntimeError(
            f'BigQuery query returned 0 places from {project_id}.{dataset}.Node/Edge.'
        )

    df['place_dcid'] = df['place_dcid'].astype(str)
    df['place_type'] = df['place_type'].astype(str)
    df['latitude'] = df['latitude'].astype('float64')
    df['longitude'] = df['longitude'].astype('float64')

    if output_path.startswith('gs://'):
        with tempfile.TemporaryDirectory() as tmpdir:
            local_tmp = os.path.join(tmpdir, 'places_centroids.parquet')
            df.to_parquet(local_tmp, index=False)
            _upload_gcs_file(local_tmp, output_path)
    else:
        os.makedirs(os.path.dirname(os.path.abspath(output_path)),
                    exist_ok=True)
        tmp_path = f'{output_path}.tmp'
        df.to_parquet(tmp_path, index=False)
        os.replace(tmp_path, output_path)

    logging.info('Exported %d place centroids to %s', len(df), output_path)
    return len(df)


def main(_) -> None:
    log_util.configure_logging(enable_cloud_logging=True)
    export_places_centroids(
        project_id=_FLAGS.project_id,
        dataset=_FLAGS.dataset,
        output_path=_FLAGS.output_path,
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
