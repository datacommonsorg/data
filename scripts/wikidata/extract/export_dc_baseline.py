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
"""Pre-Stage 1: Export existing DC places and non-Wikidata pop baseline from prod Spanner BQ."""

import csv
from datetime import datetime
from datetime import timezone
import os
import re
import shutil
import sys
from typing import Optional

from absl import app
from absl import flags
from absl import logging

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, '..', '..', '..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

_UTIL_DIR = os.path.join(_REPO_ROOT, 'util')
if _UTIL_DIR not in sys.path:
    sys.path.insert(0, _UTIL_DIR)

from counters import Counters

from scripts.wikidata.common import gcs_cache

DEFAULT_BQ_PROJECT = 'datcom-store'
DEFAULT_BQ_DATASET = 'spanner_dc_graph_prod_DEFAULT'
DEFAULT_MIN_EXISTING_PLACES_ROWS = 1_000_000
_BQ_IDENT_RE = re.compile(r'\A[A-Za-z0-9_-]+\Z')


def _validate_bq_identifier(value: str, name: str) -> str:
    if not value or not _BQ_IDENT_RE.fullmatch(value):
        raise ValueError(
            f'Invalid BigQuery {name}: {value!r} (must match ^[A-Za-z0-9_-]+$)')
    return value


EXISTING_PLACES_SQL = """
WITH wd_nodes AS (
  SELECT
    subject_id AS dcid,
    SPLIT(object_id, ':')[OFFSET(0)] AS qid
  FROM `{project}.{dataset}.Edge`
  WHERE predicate = 'wikidataId'
),
props AS (
  SELECT
    e.subject_id AS dcid,
    STRING_AGG(DISTINCT IF(e.predicate = 'typeOf', e.object_id, NULL), '|') AS existing_type_of,
    ANY_VALUE(IF(e.predicate = 'name', n.value, NULL)) AS existing_name,
    STRING_AGG(DISTINCT IF(e.predicate = 'containedInPlace', e.object_id, NULL), '|') AS existing_contained_in
  FROM `{project}.{dataset}.Edge` e
  LEFT JOIN `{project}.{dataset}.Node` n
    ON e.predicate = 'name' AND e.object_id = n.subject_id
  WHERE e.subject_id IN (SELECT DISTINCT dcid FROM wd_nodes)
    AND e.predicate IN ('typeOf', 'name', 'containedInPlace')
  GROUP BY e.subject_id
)
SELECT
  w.dcid,
  w.qid,
  COALESCE(p.existing_type_of, '') AS existing_type_of,
  COALESCE(p.existing_name, '') AS existing_name,
  COALESCE(p.existing_contained_in, '') AS existing_contained_in
FROM wd_nodes w
LEFT JOIN props p ON w.dcid = p.dcid
ORDER BY w.dcid, w.qid
"""

NON_WIKIDATA_POP_SQL = """
WITH non_wiki_facets AS (
  SELECT
    entity1 AS dcid,
    facet_id,
    JSON_VALUE(facet, '$.provenance') AS provenance
  FROM `{project}.{dataset}.TimeSeries`
  WHERE variable_measured = 'Count_Person'
    AND COALESCE(JSON_VALUE(facet, '$.provenance'), '') NOT IN (
      'dc/base/WikidataPopulation',
      'dc/base/WikipediaStatsData'
    )
),
latest_obs AS (
  SELECT
    o.entity1 AS dcid,
    f.provenance,
    o.date AS observation_date,
    o.value,
    ROW_NUMBER() OVER (
      PARTITION BY o.entity1
      ORDER BY o.date DESC
    ) AS rn
  FROM `{project}.{dataset}.Observation` o
  JOIN non_wiki_facets f
    ON o.entity1 = f.dcid AND o.facet_id = f.facet_id
  WHERE o.variable_measured = 'Count_Person'
    AND REGEXP_CONTAINS(o.date, r'^(19|20)[0-9]{{2}}')
    AND SUBSTR(o.date, 1, 4) <= '{max_year}'
)
SELECT dcid, provenance, observation_date, value
FROM latest_obs
WHERE rn = 1
ORDER BY dcid
"""


def _count_csv_data_rows(csv_path: str) -> int:
    with open(csv_path, 'r', encoding='utf-8') as f:
        return max(0, sum(1 for _ in f) - 1)


def _write_query_to_csv(
    bq_client,
    query: str,
    output_csv: str,
    counters: Optional[Counters] = None,
) -> int:
    os.makedirs(os.path.dirname(os.path.abspath(output_csv)), exist_ok=True)
    job = bq_client.query(query)
    rows = job.result()
    fieldnames = [field.name for field in rows.schema]
    count = 0
    with open(output_csv, 'w', encoding='utf-8', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(fieldnames)
        for row in rows:
            writer.writerow([row[name] for name in fieldnames])
            count += 1
            if counters is not None:
                counters.add_counter('processed', 1)
    return count


def export_baselines(
    output_dir: str,
    bq_project: str = DEFAULT_BQ_PROJECT,
    bq_dataset: str = DEFAULT_BQ_DATASET,
    existing_places_override: Optional[str] = None,
    baseline_pop_override: Optional[str] = None,
    gcs_base_path: Optional[str] = None,
    min_existing_places_rows: int = 0,
    bq_client=None,
    gcs_client=None,
) -> dict:
    """Exports existing_places.csv and non_wikidata_pop_baseline.csv (or copies local overrides)."""
    _validate_bq_identifier(bq_project, 'bq_project')
    _validate_bq_identifier(bq_dataset, 'bq_dataset')

    os.makedirs(output_dir, exist_ok=True)
    places_out = os.path.join(output_dir, 'existing_places.csv')
    pop_out = os.path.join(output_dir, 'non_wikidata_pop_baseline.csv')
    counters = Counters()

    if existing_places_override:
        if os.path.abspath(existing_places_override) != os.path.abspath(
                places_out):
            shutil.copyfile(existing_places_override, places_out)
        n_places = _count_csv_data_rows(places_out)
        counters.add_counter('processed', n_places)
        logging.info('Using local existing places override (%d rows) -> %s',
                     n_places, places_out)
    else:
        from google.cloud import bigquery  # pylint: disable=import-outside-toplevel
        bq_client = bq_client or bigquery.Client(project=bq_project)
        q1 = EXISTING_PLACES_SQL.format(project=bq_project, dataset=bq_dataset)
        n_places = _write_query_to_csv(bq_client,
                                       q1,
                                       places_out,
                                       counters=counters)
        logging.info('Exported %d existing DC places -> %s', n_places,
                     places_out)
    min_floor = max(1, min_existing_places_rows)
    if n_places < min_floor:
        raise RuntimeError(
            f'Refusing to publish partial/empty existing_places.csv: '
            f'got {n_places} rows (minimum required: {min_floor}).')
    counters.set_counter('existing_places_rows', n_places)

    if baseline_pop_override:
        if os.path.abspath(baseline_pop_override) != os.path.abspath(pop_out):
            shutil.copyfile(baseline_pop_override, pop_out)
        n_pop = _count_csv_data_rows(pop_out)
        counters.add_counter('processed', n_pop)
        logging.info('Using local pop baseline override (%d rows) -> %s', n_pop,
                     pop_out)
    else:
        from google.cloud import bigquery  # pylint: disable=import-outside-toplevel
        bq_client = bq_client or bigquery.Client(project=bq_project)
        max_year = str(datetime.now(timezone.utc).year)
        q2 = NON_WIKIDATA_POP_SQL.format(project=bq_project,
                                         dataset=bq_dataset,
                                         max_year=max_year)
        n_pop = _write_query_to_csv(bq_client, q2, pop_out, counters=counters)
        logging.info('Exported %d non-Wikidata pop baselines -> %s', n_pop,
                     pop_out)
    counters.set_counter('baseline_pop_rows', n_pop)
    counters.set_counter('total', n_places + n_pop)
    counters_csv = os.path.join(output_dir, 'baseline_counters.csv')
    gcs_cache.export_counters_csv(counters, counters_csv)

    if gcs_base_path and gcs_cache.is_gcs_path(gcs_base_path):
        baselines_uri = gcs_cache.join_path(gcs_base_path, 'baselines')
        gcs_cache.upload_dir_files(
            local_dir=output_dir,
            dst_dir=baselines_uri,
            filenames=[
                'existing_places.csv',
                'non_wikidata_pop_baseline.csv',
                'baseline_counters.csv',
            ],
            client=gcs_client,
        )

    return {
        'existing_places_csv': places_out,
        'baseline_pop_csv': pop_out,
        'counters_csv': counters_csv,
    }


def _define_flags():
    flags.DEFINE_string('output_dir', 'baselines',
                        'Directory to write exported baseline CSVs.')
    flags.DEFINE_string('bq_project', DEFAULT_BQ_PROJECT,
                        'BigQuery project ID.')
    flags.DEFINE_string('bq_dataset', DEFAULT_BQ_DATASET,
                        'Prod Spanner-mirrored BigQuery dataset.')
    flags.DEFINE_string('existing_places_csv', '',
                        'Optional local CSV override for existing DC places.')
    flags.DEFINE_string(
        'baseline_pop_csv', '',
        'Optional local CSV override for non-Wikidata population baseline.')
    flags.DEFINE_string(
        'gcs_base_path', '',
        'Optional GCS base path to upload exported baselines for Stage 2A/2B.')
    flags.DEFINE_integer(
        'min_existing_places_rows', DEFAULT_MIN_EXISTING_PLACES_ROWS,
        'Minimum required rows in existing_places.csv (fails closed below floor).'
    )


def main(_):
    FLAGS = flags.FLAGS
    export_baselines(
        output_dir=FLAGS.output_dir,
        bq_project=FLAGS.bq_project,
        bq_dataset=FLAGS.bq_dataset,
        existing_places_override=FLAGS.existing_places_csv or None,
        baseline_pop_override=FLAGS.baseline_pop_csv or None,
        gcs_base_path=gcs_cache.resolve_gcs_base_path(FLAGS.gcs_base_path),
        min_existing_places_rows=FLAGS.min_existing_places_rows,
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
