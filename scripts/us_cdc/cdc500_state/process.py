# Copyright 2021 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Processes CDC 500 cities data into aggregated state-level health indicators."""

from collections.abc import Sequence
import os
import re

from absl import app
from absl import flags
from absl import logging
from google.cloud import bigquery

_FLAGS = flags.FLAGS
_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
_DEFAULT_OUTPUT_DIR = os.path.join(_MODULE_DIR, 'CDC500State_Output')
OUTPUT_FILENAME = 'CDC500State_Output.csv'
DEFAULT_BQ_TIMEOUT_SECONDS = 600
DATASET = 'datcom-store.spanner_dc_graph_prod_DEFAULT'

# Exclude 4 cancer screening StatVars with custom age brackets (50To74Years,
# 21To65Years, 50-75Years) that lack matching single-variable population
# denominators in CensusACS5YearSurvey (see b/530863116).
EXCLUDED_STATVARS = (
    'Percent_Person_50To74Years_Female_ReceivedMammography',
    'Percent_Person_21To65Years_Female_ReceivedCervicalCancerScreening',
    'Percent_Person_21To65Years_Female_ReceivedPapSmearTest',
    'Percent_Person_50To75Years_ReceivedColorectalCancerScreening',
)
_EXCLUDED_STATVARS_SET = frozenset(EXCLUDED_STATVARS)
_STATVAR_DCID_RE = re.compile(r'^[A-Za-z0-9_]+$')
_FEMALE_65_RE = re.compile(r'65OrMoreYears.*Female')
_MALE_65_RE = re.compile(r'65OrMoreYears.*Male')
_SEX_TOKEN_RE = re.compile(r'(?:^|_)(?:Female|Male)(?:_|$)')


def _validate_statvar_dcid(dcid: str) -> str:
    """Validates a StatVar DCID before interpolating it as a SQL literal."""
    if not isinstance(dcid, str) or not _STATVAR_DCID_RE.fullmatch(dcid):
        raise ValueError(f"Invalid StatVar DCID: {dcid!r}")
    return dcid


def _format_sql_string_list(values: Sequence[str]) -> str:
    """Formats validated StatVar DCIDs as a comma-separated SQL literal list."""
    return ', '.join(f"'{_validate_statvar_dcid(value)}'" for value in values)


def get_population_statvar(cdc_statvar: str) -> str:
    """Maps a CDC 500 percentage StatVar to its ACS denominator StatVar.

    This checks explicit DCID tokens only (not implicit cohorts omitted from a
    DCID, such as adult indicators without an age token).

    Args:
        cdc_statvar: A CDC 500 percentage StatVar DCID.

    Returns:
        The matching Census ACS 5-Year population denominator StatVar DCID.

    Raises:
        ValueError: If the StatVar contains an unhandled sex or age token.
    """
    if _FEMALE_65_RE.search(cdc_statvar):
        return 'Count_Person_65OrMoreYears_Female'
    if _MALE_65_RE.search(cdc_statvar):
        return 'Count_Person_65OrMoreYears_Male'
    if _SEX_TOKEN_RE.search(cdc_statvar):
        raise ValueError(
            f"Unhandled sex cohort in CDC 500 StatVar: {cdc_statvar!r}. "
            "Map it explicitly in get_population_statvar() or exclude it in "
            "EXCLUDED_STATVARS.")
    if '65OrMoreYears' in cdc_statvar:
        return 'Count_Person_65OrMoreYears'
    if '18To64Years' in cdc_statvar:
        return 'Count_Person_18To64Years'
    if '18OrMoreYears' in cdc_statvar:
        return 'Count_Person_18OrMoreYears'
    if 'Years' in cdc_statvar:
        raise ValueError(
            f"Unhandled age cohort in CDC 500 StatVar: {cdc_statvar!r}. "
            "Map it explicitly in get_population_statvar() or exclude it in "
            "EXCLUDED_STATVARS.")
    return 'Count_Person'


STATVAR_DISCOVERY_QUERY = f"""
SELECT DISTINCT variable_measured AS cdc500
FROM `{DATASET}.TimeSeries`
WHERE JSON_VALUE(facet.provenance) = 'dc/base/CDC500'
  -- Keep LIKE 'Percent_%': TimeSeries is clustered on variable_measured, so
  -- removing this prefix filter inflates the scan from ~5.5 GiB to ~456 GiB.
  AND variable_measured LIKE 'Percent_%'
  AND variable_measured NOT IN ({_format_sql_string_list(EXCLUDED_STATVARS)})
ORDER BY cdc500
"""

QUERY_TEMPLATE = f"""
WITH cdc_sv AS (
  {{cdc_sv_cte}}
),

svo_percent AS (
  SELECT
    O.variable_measured AS statvar,
    O.entity1 AS observation_about,
    O.date AS observation_date,
    O.value AS percent,
    JSON_VALUE(T.facet.measurementMethod) AS measurement_method,
    cdc_sv.pop_statvar
  FROM `{DATASET}.Observation` AS O
  INNER JOIN `{DATASET}.TimeSeries` AS T
    ON O.variable_measured = T.variable_measured
    AND O.entity1 = T.entity1
    AND O.extra_entities_id = T.extra_entities_id
    AND O.facet_id = T.facet_id
    AND JSON_VALUE(T.facet.provenance) = 'dc/base/CDC500'
  INNER JOIN cdc_sv
    ON O.variable_measured = cdc_sv.cdc500
  WHERE O.variable_measured IN ({{cdc_statvars_sql}})
    AND T.variable_measured IN ({{cdc_statvars_sql}})
    AND O.entity1 LIKE 'geoId/%'
    AND (
      -- Filter input entities to 13-char city/CDP DCIDs (geoId/XXXXXXX) before
      -- rolling up to 8-char state DCIDs (geoId/NN) via SUBSTR(..., 1, 8),
      -- preventing county (11-char) and tract (17-char) double-counting.
      LENGTH(O.entity1) = 13
      OR (
        -- Hawaii has no incorporated 13-char municipal cities; Honolulu is a
        -- consolidated city-county (geoId/15003, 11 chars) in earlier releases.
        O.entity1 = 'geoId/15003'
        AND (
          -- Scope geoId/15003 to <= 2017: from 2018+, Hawaii is reported under
          -- 13-char CDPs (e.g. geoId/1571550) captured by LENGTH(O.entity1) = 13.
          O.date <= '2016'
          OR (
            O.date = '2017'
            -- 2017 odd-year BRFSS BP/Cholesterol modules were backfilled under
            -- 13-char geoId/1571550; exclude here to avoid double-counting.
            AND NOT REGEXP_CONTAINS(
              O.variable_measured, r'HighBloodPressure|Cholesterol'
            )
          )
        )
      )
    )
    AND SAFE_CAST(O.value AS FLOAT64) IS NOT NULL
  QUALIFY ROW_NUMBER() OVER (
    PARTITION BY
      O.variable_measured, O.entity1, O.date,
      JSON_VALUE(T.facet.measurementMethod)
    ORDER BY O.last_update_timestamp DESC, O.facet_id DESC
  ) = 1
),

svo_count AS (
  SELECT
    O.variable_measured AS population_statvar,
    O.entity1 AS observation_about,
    O.date AS observation_date,
    O.value AS population
  FROM `{DATASET}.Observation` AS O
  INNER JOIN `{DATASET}.TimeSeries` AS T
    ON O.variable_measured = T.variable_measured
    AND O.entity1 = T.entity1
    AND O.extra_entities_id = T.extra_entities_id
    AND O.facet_id = T.facet_id
    AND JSON_VALUE(T.facet.provenance) = 'dc/base/CensusACS5YearSurvey'
  WHERE O.variable_measured IN ({{pop_statvars_sql}})
    AND T.variable_measured IN ({{pop_statvars_sql}})
    AND O.entity1 LIKE 'geoId/%'
    AND (LENGTH(O.entity1) = 13 OR O.entity1 = 'geoId/15003')
    AND SAFE_CAST(O.value AS FLOAT64) IS NOT NULL
  QUALIFY ROW_NUMBER() OVER (
    PARTITION BY O.variable_measured, O.entity1, O.date
    ORDER BY O.last_update_timestamp DESC, O.facet_id DESC
  ) = 1
)

SELECT
  p.statvar,
  SUBSTR(p.observation_about, 1, 8) AS observation_about,
  p.observation_date,
  COALESCE(
    'dcAggregate/' || NULLIF(TRIM(p.measurement_method), ''),
    'DataCommonsAggregate'
  ) AS measurement_method,
  SAFE_DIVIDE(
    SUM(SAFE_CAST(c.population AS FLOAT64) * SAFE_CAST(p.percent AS FLOAT64)),
    SUM(SAFE_CAST(c.population AS FLOAT64))
  ) AS percent
FROM svo_percent AS p
INNER JOIN svo_count AS c
  ON p.observation_about = c.observation_about
  AND p.observation_date = c.observation_date
  AND p.pop_statvar = c.population_statvar
GROUP BY 1, 2, 3, 4
HAVING percent IS NOT NULL
"""


def _define_flags() -> None:
    """Defines command-line flags for this script."""
    flags.DEFINE_string('output_dir', _DEFAULT_OUTPUT_DIR,
                        'Directory to write output CSV.')
    flags.DEFINE_string(
        'project', None,
        'GCP project ID for BigQuery. Defaults to ambient environment if omitted.'
    )
    flags.DEFINE_integer('timeout', DEFAULT_BQ_TIMEOUT_SECONDS,
                         'Timeout in seconds for BigQuery query and download.')


def fetch_cdc_statvars(client: bigquery.Client,
                       timeout: int = DEFAULT_BQ_TIMEOUT_SECONDS) -> list[str]:
    """Fetches eligible CDC 500 percentage StatVars from TimeSeries."""
    logging.info(
        "Discovering CDC 500 StatVars from TimeSeries on project %s...",
        client.project)
    discovery_job = client.query(STATVAR_DISCOVERY_QUERY, timeout=timeout)
    logging.info("BigQuery StatVar discovery job started with ID: %s",
                 discovery_job.job_id)
    statvars = sorted({
        _validate_statvar_dcid(row['cdc500'])
        for row in discovery_job.result(timeout=timeout)
    })
    logging.info(
        "Discovered %d CDC 500 StatVars (discovery job %s billed %s bytes).",
        len(statvars), discovery_job.job_id, discovery_job.total_bytes_billed)
    if not statvars:
        logging.error("No CDC 500 Percent_* StatVars found in TimeSeries.")
        raise ValueError("No CDC 500 Percent_* StatVars found in TimeSeries.")
    return statvars


def build_query(cdc_statvars: Sequence[str]) -> str:
    """Builds the aggregation query with literal variable_measured IN filters.

    BigQuery requires literal predicates on variable_measured to prune
    clustered Observation and TimeSeries blocks effectively.

    Args:
        cdc_statvars: Eligible CDC 500 percentage StatVar DCIDs.

    Returns:
        SQL query string ready for execution against BigQuery.

    Raises:
        ValueError: If any DCID is invalid or no eligible StatVars remain.
    """
    validated = sorted({_validate_statvar_dcid(sv) for sv in cdc_statvars})
    eligible = [
        sv for sv in validated
        if sv.startswith('Percent_') and sv not in _EXCLUDED_STATVARS_SET
    ]
    if not eligible:
        raise ValueError("No eligible CDC 500 Percent_* StatVars provided.")
    pairs = [(sv, get_population_statvar(sv)) for sv in eligible]
    pop_statvars = sorted({pop for _, pop in pairs})
    cdc_sv_cte = '\n  UNION ALL\n  '.join(
        f"SELECT '{sv}' AS cdc500, '{pop}' AS pop_statvar" for sv, pop in pairs)
    return QUERY_TEMPLATE.format(
        cdc_sv_cte=cdc_sv_cte,
        cdc_statvars_sql=_format_sql_string_list(eligible),
        pop_statvars_sql=_format_sql_string_list(pop_statvars),
    )


def run_process(client: bigquery.Client,
                output_file: str,
                timeout: int = DEFAULT_BQ_TIMEOUT_SECONDS) -> bool:
    """Executes the BigQuery query and writes the resulting DataFrame to output_file."""
    cdc_statvars = fetch_cdc_statvars(client, timeout=timeout)
    query = build_query(cdc_statvars)

    logging.info("Running BigQuery aggregation query on project %s...",
                 client.project)
    query_job = client.query(query, timeout=timeout)
    logging.info("BigQuery job started with ID: %s", query_job.job_id)

    logging.info("Fetching query results into dataframe...")
    df = query_job.to_dataframe(timeout=timeout)
    logging.info("BigQuery job %s billed %s bytes.", query_job.job_id,
                 query_job.total_bytes_billed)

    if df.empty:
        logging.error("BigQuery query returned 0 rows.")
        raise ValueError("BigQuery query returned 0 rows.")

    output_dir = os.path.dirname(output_file)
    if output_dir:
        os.makedirs(output_dir, exist_ok=True)
    logging.info("Writing %d rows to %s", len(df), output_file)
    temp_file = output_file + ".tmp"
    try:
        df.to_csv(temp_file, index=False)
        if not os.path.exists(temp_file) or os.path.getsize(temp_file) == 0:
            logging.error("Output file %s was created empty or missing.",
                          temp_file)
            raise ValueError(
                f"Output file {temp_file} was created empty or missing.")
        with open(temp_file, 'r', encoding='utf-8') as f:
            written_lines = sum(1 for _ in f) - 1
        if written_lines != len(df):
            logging.error("Written record count %d != expected %d for file %s",
                          written_lines, len(df), temp_file)
            raise ValueError(
                f"Output file {temp_file} truncated: wrote {written_lines}, "
                f"expected {len(df)}")
        os.replace(temp_file, output_file)
    finally:
        if os.path.exists(temp_file):
            os.remove(temp_file)
    return True


def run_aggregation(output_dir: str,
                    project: str | None = None,
                    timeout: int = DEFAULT_BQ_TIMEOUT_SECONDS) -> None:
    """Runs the CDC 500 state aggregation and writes the CSV to output_dir.

    Args:
        output_dir: Directory to write the output CSV to.
        project: GCP project ID for BigQuery. Uses the ambient environment if
            None.
        timeout: Timeout in seconds for the BigQuery query and download.
    """
    output_file = os.path.join(output_dir, OUTPUT_FILENAME)
    try:
        client = bigquery.Client(project=project)
        run_process(client, output_file, timeout=timeout)
    except Exception as e:  # pylint: disable=broad-exception-caught
        logging.fatal("CDC 500 state aggregation failed: %s", e, exc_info=True)


def main(argv):
    """Main entry point for the CDC 500 state aggregation script."""
    del argv  # Unused.
    run_aggregation(_FLAGS.output_dir,
                    project=_FLAGS.project,
                    timeout=_FLAGS.timeout)


if __name__ == '__main__':
    _define_flags()
    app.run(main)
