# Copyright 2026 Google LLC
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
"""Unit tests for CDC 500 State aggregation script."""

import os
import re
import tempfile
import unittest
from unittest import mock

import duckdb
import pandas as pd

from scripts.us_cdc.cdc500_state import process


def _prepare_duckdb_query(sql: str) -> str:
    """Adapts BigQuery SQL syntax for in-memory DuckDB execution."""
    adapted = sql.replace(
        '`datcom-store.spanner_dc_graph_prod_DEFAULT.TimeSeries`', 'TimeSeries')
    adapted = adapted.replace(
        '`datcom-store.spanner_dc_graph_prod_DEFAULT.Observation`',
        'Observation')
    adapted = adapted.replace('SAFE_CAST(', 'TRY_CAST(')
    adapted = adapted.replace('AS FLOAT64)', 'AS DOUBLE)')
    adapted = adapted.replace("r'", "'")
    adapted = re.sub(r'JSON_VALUE\(([^)]+)\)', r'\1', adapted)
    return adapted


def _new_duckdb_connection() -> duckdb.DuckDBPyConnection:
    """Creates an in-memory DuckDB connection with BigQuery helper UDFs."""
    con = duckdb.connect(':memory:')
    con.create_function(
        'REGEXP_CONTAINS', lambda s, p: bool(re.search(p, s))
        if s and p else False, [str, str], bool)
    con.create_function(
        'SAFE_DIVIDE', lambda a, b: float(a) / float(b)
        if (a is not None and b) else None, [float, float], float)
    return con


def _with_default_extra_entities(rows: list[dict]) -> pd.DataFrame:
    """Builds a DataFrame with extra_entities_id defaulting to empty string."""
    normalized = [{'extra_entities_id': '', **row} for row in rows]
    return pd.DataFrame(normalized)


def _make_mock_client(
        discovered_statvars: list[str],
        agg_df: pd.DataFrame | mock.MagicMock | None = None,
        agg_df_error: Exception | None = None) -> tuple[mock.MagicMock, ...]:
    """Creates a mock BigQuery client for discovery and aggregation jobs."""
    mock_client = mock.MagicMock()
    discovery_job = mock.MagicMock()
    discovery_job.job_id = 'discovery-job-1'
    discovery_job.total_bytes_billed = 5905580032
    discovery_job.result.return_value = [{
        'cdc500': sv
    } for sv in discovered_statvars]

    agg_job = mock.MagicMock()
    agg_job.job_id = 'agg-job-1'
    agg_job.total_bytes_billed = 32111591424
    if agg_df_error is not None:
        agg_job.to_dataframe.side_effect = agg_df_error
    else:
        agg_job.to_dataframe.return_value = agg_df

    mock_client.query.side_effect = [discovery_job, agg_job]
    return mock_client, discovery_job, agg_job


class CDC500StateProcessTest(unittest.TestCase):
    """Unit tests for CDC 500 State aggregation processing."""

    def test_query_constants(self):
        """Verifies discovery and aggregation SQL clauses and exclusions."""
        discovery = process.STATVAR_DISCOVERY_QUERY
        self.assertIn("spanner_dc_graph_prod_DEFAULT.TimeSeries", discovery)
        self.assertIn("SELECT DISTINCT variable_measured AS cdc500", discovery)
        self.assertIn("JSON_VALUE(facet.provenance) = 'dc/base/CDC500'",
                      discovery)
        self.assertIn("variable_measured LIKE 'Percent_%'", discovery)
        self.assertIn("ORDER BY cdc500", discovery)
        for excluded_sv in process.EXCLUDED_STATVARS:
            self.assertIn(excluded_sv, discovery)

        query = process.build_query([
            'Percent_Person_WithArthritis',
            'Percent_Person_65OrMoreYears_Female_CorePreventiveServices',
        ])
        self.assertIn("spanner_dc_graph_prod_DEFAULT.TimeSeries", query)
        self.assertIn("spanner_dc_graph_prod_DEFAULT.Observation", query)
        self.assertNotIn("spanner_dc_graph_prod_snap_latest", query)
        self.assertIn("JSON_VALUE(T.facet.provenance) = 'dc/base/CDC500'",
                      query)
        self.assertIn(
            "JSON_VALUE(T.facet.provenance) = 'dc/base/CensusACS5YearSurvey'",
            query)
        self.assertIn("JSON_VALUE(T.facet.measurementMethod)", query)
        self.assertEqual(
            query.count("AND O.extra_entities_id = T.extra_entities_id"), 2)
        self.assertIn(
            "O.variable_measured IN ("
            "'Percent_Person_65OrMoreYears_Female_CorePreventiveServices', "
            "'Percent_Person_WithArthritis')", query)
        self.assertIn(
            "T.variable_measured IN ("
            "'Percent_Person_65OrMoreYears_Female_CorePreventiveServices', "
            "'Percent_Person_WithArthritis')", query)
        self.assertIn(
            "O.variable_measured IN "
            "('Count_Person', 'Count_Person_65OrMoreYears_Female')", query)
        self.assertIn(
            "T.variable_measured IN "
            "('Count_Person', 'Count_Person_65OrMoreYears_Female')", query)
        self.assertNotIn("WHERE provenance =", query)
        self.assertNotIn("T.provenance", query)
        self.assertNotIn("T.measurement_method", query)
        self.assertIn("SAFE_DIVIDE", query)
        self.assertIn("SAFE_CAST", query)
        self.assertIn("SAFE_CAST(O.value AS FLOAT64) IS NOT NULL", query)
        self.assertIn("HAVING percent IS NOT NULL", query)
        self.assertIn("SUBSTR(p.observation_about, 1, 8)", query)
        self.assertIn(
            "AND (LENGTH(O.entity1) = 13 OR O.entity1 = 'geoId/15003')", query)
        self.assertIn("O.entity1 = 'geoId/15003'", query)
        self.assertIn("O.date <= '2016'", query)
        self.assertIn("O.date = '2017'", query)
        self.assertIn("HighBloodPressure|Cholesterol", query)
        self.assertNotIn("svo_percent_dedup", query)
        self.assertIn("REGEXP_CONTAINS", query)
        self.assertIn("QUALIFY ROW_NUMBER() OVER", query)
        self.assertIn("O.last_update_timestamp DESC, O.facet_id DESC", query)
        self.assertIn(
            "SUM(SAFE_CAST(c.population AS FLOAT64) * "
            "SAFE_CAST(p.percent AS FLOAT64))", query)
        self.assertNotIn("p.pop_statvar AS population_statvar", query)

    def test_statvar_discovery_query_filtering(self):
        """Executes STATVAR_DISCOVERY_QUERY in DuckDB against TimeSeries rows."""
        con = _new_duckdb_connection()
        ts_rows = [
            # Eligible CDC500 rows (duplicated and out of order to verify
            # DISTINCT and ORDER BY cdc500).
            {
                'variable_measured': 'Percent_Person_Smoking',
                'entity1': 'geoId/0644000',
                'facet_id': 'f1',
                'facet': {
                    'provenance': 'dc/base/CDC500',
                },
            },
            {
                'variable_measured': 'Percent_Person_Smoking',
                'entity1': 'geoId/0666000',
                'facet_id': 'f2',
                'facet': {
                    'provenance': 'dc/base/CDC500',
                },
            },
            {
                'variable_measured': 'Percent_Person_Obesity',
                'entity1': 'geoId/0644000',
                'facet_id': 'f1',
                'facet': {
                    'provenance': 'dc/base/CDC500',
                },
            },
            # Wrong provenance must be excluded.
            {
                'variable_measured': 'Percent_Person_WithDiabetes',
                'entity1': 'geoId/0644000',
                'facet_id': 'f3',
                'facet': {
                    'provenance': 'dc/base/CensusACS5YearSurvey',
                },
            },
            # Non-Percent_* SDOH StatVar must be excluded.
            {
                'variable_measured':
                    'Count_Person_18OrMoreYears_FoodInsecurity_AsAFractionOf_Count_Person_18OrMoreYears',
                'entity1':
                    'geoId/0644000',
                'facet_id':
                    'f4',
                'facet': {
                    'provenance': 'dc/base/CDC500',
                },
            },
        ]
        # Excluded cancer screening StatVars must be filtered out.
        ts_rows.extend([{
            'variable_measured': excluded_sv,
            'entity1': 'geoId/0644000',
            'facet_id': 'f1',
            'facet': {
                'provenance': 'dc/base/CDC500',
            },
        } for excluded_sv in process.EXCLUDED_STATVARS])
        con.register('TimeSeries', _with_default_extra_entities(ts_rows))

        sql = _prepare_duckdb_query(process.STATVAR_DISCOVERY_QUERY)
        result_df = con.execute(sql).df()
        self.assertEqual(
            result_df['cdc500'].tolist(),
            ['Percent_Person_Obesity', 'Percent_Person_Smoking'],
        )

    def test_get_population_statvar_unhandled_cohort_raises(self):
        """Raises ValueError on unhandled explicit sex or age DCID tokens."""
        unhandled_sex_cases = [
            'Percent_Person_18OrMoreYears_Female_Depression',
            'Percent_Person_18To64Years_Male_HealthInsurance',
            'Percent_Person_Female_Smoking',
            'Percent_Person_Male',
            'Percent_Person_Female_65OrMoreYears_CorePreventiveServices',
            'Percent_Person_50To74Years_Female_ReceivedMammography',
        ]
        for sv in unhandled_sex_cases:
            with self.subTest(unhandled_sex=sv):
                with self.assertRaisesRegex(ValueError, "Unhandled sex cohort"):
                    process.get_population_statvar(sv)

        unhandled_age_cases = [
            'Percent_Person_50To75Years_ReceivedColorectalCancerScreening',
            'Percent_Person_18To44Years_Obesity',
            'Percent_Person_21To65Years_Screening',
        ]
        for sv in unhandled_age_cases:
            with self.subTest(unhandled_age=sv):
                with self.assertRaisesRegex(ValueError, "Unhandled age cohort"):
                    process.get_population_statvar(sv)

        # Unhandled non-excluded Percent_* StatVar must fail in build_query too.
        with self.assertRaisesRegex(ValueError, "Unhandled sex cohort"):
            process.build_query(
                ['Percent_Person_18OrMoreYears_Female_Depression'])
        with self.assertRaisesRegex(ValueError, "Unhandled age cohort"):
            process.build_query(['Percent_Person_18To44Years_Obesity'])

        # Non-token substrings containing Male/Female do not falsely trigger.
        self.assertEqual(
            process.get_population_statvar('Percent_Person_WithMalePattern'),
            'Count_Person')

    def test_demographic_cohort_regex_mapping(self):
        """Verifies cohort mapping and excluded StatVar filtering in cdc_sv."""
        test_cases = [
            ('Percent_Person_65OrMoreYears_Female_CorePreventiveServices',
             'Count_Person_65OrMoreYears_Female'),
            ('Percent_Person_65OrMoreYears_Male_CorePreventiveServices',
             'Count_Person_65OrMoreYears_Male'),
            ('Percent_Person_65OrMoreYears_CorePreventiveServices',
             'Count_Person_65OrMoreYears'),
            ('Percent_Person_18To64Years_HealthInsurance',
             'Count_Person_18To64Years'),
            ('Percent_Person_18OrMoreYears_WithAnyDisability',
             'Count_Person_18OrMoreYears'),
            ('Percent_Person_18OrMoreYears_WithHighBloodPressure',
             'Count_Person_18OrMoreYears'),
            ('Percent_Person_WithArthritis', 'Count_Person'),
            ('Percent_Person_WithHighCholesterol', 'Count_Person'),
        ]
        excluded_statvars = list(process.EXCLUDED_STATVARS)

        all_svs = [sv for sv, _ in test_cases] + excluded_statvars + [
            'Count_Person_18OrMoreYears_FoodInsecurity_AsAFractionOf_Count_Person_18OrMoreYears'
        ]
        adapted_sql = _prepare_duckdb_query(process.build_query(all_svs))
        cdc_sv_sql = adapted_sql.split('svo_percent AS (',
                                       maxsplit=1)[0].rstrip().rstrip(',')
        con = _new_duckdb_connection()
        result_df = con.execute(
            f"{cdc_sv_sql} SELECT cdc500, pop_statvar FROM cdc_sv").df()

        result_map = dict(zip(result_df['cdc500'], result_df['pop_statvar']))
        self.assertEqual(len(result_map), len(test_cases))
        for sv, expected_cohort in test_cases:
            with self.subTest(statvar=sv):
                self.assertEqual(process.get_population_statvar(sv),
                                 expected_cohort)
                self.assertEqual(result_map.get(sv), expected_cohort)
        for excluded_sv in excluded_statvars:
            with self.subTest(excluded=excluded_sv):
                self.assertNotIn(excluded_sv, result_map)

    def test_build_query_validation_and_determinism(self):
        """Rejects invalid DCIDs or empty inputs and sorts deterministically."""
        for bad_dcid in [
                "Percent_Person'; DROP TABLE Observation; --",
                "Percent_Person-WithDash",
                "Percent Person",
                "",
        ]:
            with self.subTest(bad_dcid=bad_dcid):
                with self.assertRaisesRegex(ValueError, "Invalid StatVar DCID"):
                    process.build_query([bad_dcid])

        with self.assertRaisesRegex(ValueError, "No eligible CDC 500"):
            process.build_query([])
        with self.assertRaisesRegex(ValueError, "No eligible CDC 500"):
            process.build_query(list(process.EXCLUDED_STATVARS))

        q1 = process.build_query([
            'Percent_Person_Smoking',
            'Percent_Person_Obesity',
            'Percent_Person_Smoking',
        ])
        q2 = process.build_query([
            'Percent_Person_Obesity',
            'Percent_Person_Smoking',
        ])
        self.assertEqual(q1, q2)

    def test_fetch_cdc_statvars_errors(self):
        """Tests empty and malformed results from TimeSeries discovery."""
        mock_client, _, _ = _make_mock_client([])
        with self.assertRaisesRegex(ValueError,
                                    "No CDC 500 Percent_\\* StatVars found"):
            process.fetch_cdc_statvars(mock_client)

        bad_client, _, _ = _make_mock_client(["Percent_Bad'"])
        with self.assertRaisesRegex(ValueError, "Invalid StatVar DCID"):
            process.fetch_cdc_statvars(bad_client)

    def test_population_weighted_average_calculation(self):
        """Executes full generated query in DuckDB to verify weighted average."""
        con = _new_duckdb_connection()
        ts_df = _with_default_extra_entities([
            {
                'variable_measured': 'Percent_Person_WithArthritis',
                'entity1': 'geoId/0644000',
                'facet_id': 'f1',
                'facet': {
                    'provenance': 'dc/base/CDC500',
                    'measurementMethod': 'CrudePrevalence'
                }
            },
            {
                'variable_measured': 'Percent_Person_WithArthritis',
                'entity1': 'geoId/0666000',
                'facet_id': 'f1',
                'facet': {
                    'provenance': 'dc/base/CDC500',
                    'measurementMethod': 'CrudePrevalence'
                }
            },
            {
                'variable_measured': 'Percent_Person_WithArthritis',
                'entity1': 'geoId/0667000',
                'facet_id': 'f1',
                'facet': {
                    'provenance': 'dc/base/CDC500',
                    'measurementMethod': 'CrudePrevalence'
                }
            },
            {
                'variable_measured': 'Count_Person',
                'entity1': 'geoId/0644000',
                'facet_id': 'f2',
                'facet': {
                    'provenance': 'dc/base/CensusACS5YearSurvey',
                    'measurementMethod': ''
                }
            },
            {
                'variable_measured': 'Count_Person',
                'entity1': 'geoId/0666000',
                'facet_id': 'f2',
                'facet': {
                    'provenance': 'dc/base/CensusACS5YearSurvey',
                    'measurementMethod': ''
                }
            },
            {
                'variable_measured': 'Count_Person',
                'entity1': 'geoId/0667000',
                'facet_id': 'f2',
                'facet': {
                    'provenance': 'dc/base/CensusACS5YearSurvey',
                    'measurementMethod': ''
                }
            },
        ])
        obs_df = _with_default_extra_entities([
            {
                'variable_measured': 'Percent_Person_WithArthritis',
                'entity1': 'geoId/0644000',
                'date': '2022',
                'value': '20.0',
                'facet_id': 'f1',
                'last_update_timestamp': 100
            },
            {
                'variable_measured': 'Percent_Person_WithArthritis',
                'entity1': 'geoId/0666000',
                'date': '2022',
                'value': '30.0',
                'facet_id': 'f1',
                'last_update_timestamp': 100
            },
            {
                'variable_measured': 'Percent_Person_WithArthritis',
                'entity1': 'geoId/0667000',
                'date': '2022',
                'value': '40.0',
                'facet_id': 'f1',
                'last_update_timestamp': 100
            },
            {
                'variable_measured': 'Count_Person',
                'entity1': 'geoId/0644000',
                'date': '2022',
                'value': '10000',
                'facet_id': 'f2',
                'last_update_timestamp': 100
            },
            {
                'variable_measured': 'Count_Person',
                'entity1': 'geoId/0666000',
                'date': '2022',
                'value': '20000',
                'facet_id': 'f2',
                'last_update_timestamp': 100
            },
            {
                'variable_measured': 'Count_Person',
                'entity1': 'geoId/0667000',
                'date': '2022',
                'value': '70000',
                'facet_id': 'f2',
                'last_update_timestamp': 100
            },
        ])
        con.register('TimeSeries', ts_df)
        con.register('Observation', obs_df)

        sql = _prepare_duckdb_query(
            process.build_query(['Percent_Person_WithArthritis']))
        result_df = con.execute(sql).df()

        # Expected: (10000*20 + 20000*30 + 70000*40) / 100000 = 36.0
        self.assertEqual(len(result_df), 1)
        self.assertEqual(result_df['statvar'].iloc[0],
                         'Percent_Person_WithArthritis')
        self.assertEqual(result_df['observation_about'].iloc[0], 'geoId/06')
        self.assertEqual(result_df['observation_date'].iloc[0], '2022')
        self.assertEqual(result_df['measurement_method'].iloc[0],
                         'dcAggregate/CrudePrevalence')
        self.assertAlmostEqual(result_df['percent'].iloc[0], 36.0, places=4)

    def test_extra_entities_id_mismatch_excluded(self):
        """Ensures Observation and TimeSeries join includes extra_entities_id."""
        con = _new_duckdb_connection()
        ts_df = _with_default_extra_entities([
            {
                'variable_measured': 'Percent_Person_WithArthritis',
                'entity1': 'geoId/0644000',
                'extra_entities_id': '',
                'facet_id': 'f1',
                'facet': {
                    'provenance': 'dc/base/CDC500',
                    'measurementMethod': 'CrudePrevalence'
                }
            },
            {
                'variable_measured': 'Count_Person',
                'entity1': 'geoId/0644000',
                'extra_entities_id': '',
                'facet_id': 'f2',
                'facet': {
                    'provenance': 'dc/base/CensusACS5YearSurvey',
                    'measurementMethod': ''
                }
            },
        ])
        obs_df = _with_default_extra_entities([
            {
                'variable_measured': 'Percent_Person_WithArthritis',
                'entity1': 'geoId/0644000',
                'extra_entities_id': '',
                'date': '2023',
                'value': '25.0',
                'facet_id': 'f1',
                'last_update_timestamp': 100
            },
            # Newer observation with different extra_entities_id must not join.
            {
                'variable_measured': 'Percent_Person_WithArthritis',
                'entity1': 'geoId/0644000',
                'extra_entities_id': 'other',
                'date': '2023',
                'value': '99.0',
                'facet_id': 'f1',
                'last_update_timestamp': 200
            },
            {
                'variable_measured': 'Count_Person',
                'entity1': 'geoId/0644000',
                'extra_entities_id': '',
                'date': '2023',
                'value': '10000',
                'facet_id': 'f2',
                'last_update_timestamp': 100
            },
        ])
        con.register('TimeSeries', ts_df)
        con.register('Observation', obs_df)

        sql = _prepare_duckdb_query(
            process.build_query(['Percent_Person_WithArthritis']))
        result_df = con.execute(sql).df()
        self.assertEqual(len(result_df), 1)
        self.assertAlmostEqual(result_df['percent'].iloc[0], 25.0, places=4)

    def test_hawaii_honolulu_county_edge_cases(self):
        """Tests Honolulu County (geoId/15003) filtering across 2016, 2017, 2018."""
        con = _new_duckdb_connection()
        ts_df = _with_default_extra_entities([
            {
                'variable_measured': 'Percent_Person_WithArthritis',
                'entity1': 'geoId/15003',
                'facet_id': 'f1',
                'facet': {
                    'provenance': 'dc/base/CDC500',
                    'measurementMethod': ''
                }
            },
            {
                'variable_measured': 'Percent_Person_WithArthritis',
                'entity1': 'geoId/1571550',
                'facet_id': 'f1',
                'facet': {
                    'provenance': 'dc/base/CDC500',
                    'measurementMethod': 'CrudePrevalence'
                }
            },
            {
                'variable_measured': 'Percent_Person_WithHighBloodPressure',
                'entity1': 'geoId/15003',
                'facet_id': 'f1',
                'facet': {
                    'provenance': 'dc/base/CDC500',
                    'measurementMethod': 'CrudePrevalence'
                }
            },
            {
                'variable_measured': 'Percent_Person_WithHighBloodPressure',
                'entity1': 'geoId/1571550',
                'facet_id': 'f1',
                'facet': {
                    'provenance': 'dc/base/CDC500',
                    'measurementMethod': 'CrudePrevalence'
                }
            },
            {
                'variable_measured': 'Count_Person',
                'entity1': 'geoId/15003',
                'facet_id': 'f2',
                'facet': {
                    'provenance': 'dc/base/CensusACS5YearSurvey',
                    'measurementMethod': ''
                }
            },
            {
                'variable_measured': 'Count_Person',
                'entity1': 'geoId/1571550',
                'facet_id': 'f2',
                'facet': {
                    'provenance': 'dc/base/CensusACS5YearSurvey',
                    'measurementMethod': ''
                }
            },
        ])
        obs_df = _with_default_extra_entities([
            {
                'variable_measured': 'Percent_Person_WithArthritis',
                'entity1': 'geoId/15003',
                'date': '2016',
                'value': '22.5',
                'facet_id': 'f1',
                'last_update_timestamp': 100
            },
            {
                'variable_measured': 'Count_Person',
                'entity1': 'geoId/15003',
                'date': '2016',
                'value': '950000',
                'facet_id': 'f2',
                'last_update_timestamp': 100
            },
            {
                'variable_measured': 'Percent_Person_WithArthritis',
                'entity1': 'geoId/15003',
                'date': '2017',
                'value': '24.0',
                'facet_id': 'f1',
                'last_update_timestamp': 100
            },
            {
                'variable_measured': 'Percent_Person_WithHighBloodPressure',
                'entity1': 'geoId/15003',
                'date': '2017',
                'value': '99.0',
                'facet_id': 'f1',
                'last_update_timestamp': 100
            },
            {
                'variable_measured': 'Percent_Person_WithHighBloodPressure',
                'entity1': 'geoId/1571550',
                'date': '2017',
                'value': '31.2',
                'facet_id': 'f1',
                'last_update_timestamp': 100
            },
            {
                'variable_measured': 'Count_Person',
                'entity1': 'geoId/15003',
                'date': '2017',
                'value': '950000',
                'facet_id': 'f2',
                'last_update_timestamp': 100
            },
            {
                'variable_measured': 'Count_Person',
                'entity1': 'geoId/1571550',
                'date': '2017',
                'value': '350000',
                'facet_id': 'f2',
                'last_update_timestamp': 100
            },
            {
                'variable_measured': 'Percent_Person_WithArthritis',
                'entity1': 'geoId/15003',
                'date': '2018',
                'value': '88.0',
                'facet_id': 'f1',
                'last_update_timestamp': 100
            },
            {
                'variable_measured': 'Percent_Person_WithArthritis',
                'entity1': 'geoId/1571550',
                'date': '2018',
                'value': '20.4',
                'facet_id': 'f1',
                'last_update_timestamp': 100
            },
            {
                'variable_measured': 'Count_Person',
                'entity1': 'geoId/15003',
                'date': '2018',
                'value': '950000',
                'facet_id': 'f2',
                'last_update_timestamp': 100
            },
            {
                'variable_measured': 'Count_Person',
                'entity1': 'geoId/1571550',
                'date': '2018',
                'value': '350000',
                'facet_id': 'f2',
                'last_update_timestamp': 100
            },
        ])
        con.register('TimeSeries', ts_df)
        con.register('Observation', obs_df)

        sql = _prepare_duckdb_query(
            process.build_query([
                'Percent_Person_WithArthritis',
                'Percent_Person_WithHighBloodPressure',
            ]))
        result_df = con.execute(sql).df().sort_values(
            by=['observation_date', 'statvar']).reset_index(drop=True)

        self.assertEqual(len(result_df), 4)
        self.assertEqual(result_df['observation_about'].iloc[0], 'geoId/15')
        self.assertEqual(result_df['observation_date'].iloc[0], '2016')
        self.assertEqual(result_df['statvar'].iloc[0],
                         'Percent_Person_WithArthritis')
        self.assertEqual(result_df['measurement_method'].iloc[0],
                         'DataCommonsAggregate')
        self.assertAlmostEqual(result_df['percent'].iloc[0], 22.5, places=4)
        self.assertEqual(result_df['observation_about'].iloc[1], 'geoId/15')
        self.assertEqual(result_df['observation_date'].iloc[1], '2017')
        self.assertEqual(result_df['statvar'].iloc[1],
                         'Percent_Person_WithArthritis')
        self.assertEqual(result_df['measurement_method'].iloc[1],
                         'DataCommonsAggregate')
        self.assertAlmostEqual(result_df['percent'].iloc[1], 24.0, places=4)
        self.assertEqual(result_df['observation_about'].iloc[2], 'geoId/15')
        self.assertEqual(result_df['observation_date'].iloc[2], '2017')
        self.assertEqual(result_df['statvar'].iloc[2],
                         'Percent_Person_WithHighBloodPressure')
        self.assertEqual(result_df['measurement_method'].iloc[2],
                         'dcAggregate/CrudePrevalence')
        self.assertAlmostEqual(result_df['percent'].iloc[2], 31.2, places=4)
        self.assertEqual(result_df['observation_about'].iloc[3], 'geoId/15')
        self.assertEqual(result_df['observation_date'].iloc[3], '2018')
        self.assertEqual(result_df['statvar'].iloc[3],
                         'Percent_Person_WithArthritis')
        self.assertEqual(result_df['measurement_method'].iloc[3],
                         'dcAggregate/CrudePrevalence')
        self.assertAlmostEqual(result_df['percent'].iloc[3], 20.4, places=4)

    def test_qualify_row_number_deduplication(self):
        """Tests QUALIFY ROW_NUMBER() deduplication by timestamp and facet_id."""
        con = _new_duckdb_connection()
        ts_df = _with_default_extra_entities([
            {
                'variable_measured': 'Percent_Person_WithArthritis',
                'entity1': 'geoId/0644000',
                'facet_id': 'f_old',
                'facet': {
                    'provenance': 'dc/base/CDC500',
                    'measurementMethod': 'CrudePrevalence'
                }
            },
            {
                'variable_measured': 'Percent_Person_WithArthritis',
                'entity1': 'geoId/0644000',
                'facet_id': 'f_new',
                'facet': {
                    'provenance': 'dc/base/CDC500',
                    'measurementMethod': 'CrudePrevalence'
                }
            },
            {
                'variable_measured': 'Percent_Person_WithArthritis',
                'entity1': 'geoId/0666000',
                'facet_id': 'f_city2',
                'facet': {
                    'provenance': 'dc/base/CDC500',
                    'measurementMethod': 'CrudePrevalence'
                }
            },
            {
                'variable_measured': 'Count_Person',
                'entity1': 'geoId/0644000',
                'facet_id': 'f_low',
                'facet': {
                    'provenance': 'dc/base/CensusACS5YearSurvey',
                    'measurementMethod': ''
                }
            },
            {
                'variable_measured': 'Count_Person',
                'entity1': 'geoId/0644000',
                'facet_id': 'f_high',
                'facet': {
                    'provenance': 'dc/base/CensusACS5YearSurvey',
                    'measurementMethod': ''
                }
            },
            {
                'variable_measured': 'Count_Person',
                'entity1': 'geoId/0666000',
                'facet_id': 'f_city2_pop',
                'facet': {
                    'provenance': 'dc/base/CensusACS5YearSurvey',
                    'measurementMethod': ''
                }
            },
        ])
        obs_df = _with_default_extra_entities([
            {
                'variable_measured': 'Percent_Person_WithArthritis',
                'entity1': 'geoId/0644000',
                'date': '2022',
                'value': '99.0',
                'facet_id': 'f_old',
                'last_update_timestamp': 100
            },
            {
                'variable_measured': 'Percent_Person_WithArthritis',
                'entity1': 'geoId/0644000',
                'date': '2022',
                'value': '25.0',
                'facet_id': 'f_new',
                'last_update_timestamp': 200
            },
            {
                'variable_measured': 'Percent_Person_WithArthritis',
                'entity1': 'geoId/0666000',
                'date': '2022',
                'value': '10.0',
                'facet_id': 'f_city2',
                'last_update_timestamp': 200
            },
            {
                'variable_measured': 'Count_Person',
                'entity1': 'geoId/0666000',
                'date': '2022',
                'value': '10000',
                'facet_id': 'f_city2_pop',
                'last_update_timestamp': 200
            },
            {
                'variable_measured': 'Count_Person',
                'entity1': 'geoId/0644000',
                'date': '2022',
                'value': '10000',
                'facet_id': 'f_high',
                'last_update_timestamp': 200
            },
            {
                'variable_measured': 'Count_Person',
                'entity1': 'geoId/0644000',
                'date': '2022',
                'value': '50000',
                'facet_id': 'f_low',
                'last_update_timestamp': 200
            },
        ])
        con.register('TimeSeries', ts_df)
        con.register('Observation', obs_df)

        sql = _prepare_duckdb_query(
            process.build_query(['Percent_Person_WithArthritis']))
        result_df = con.execute(sql).df()

        self.assertEqual(len(result_df), 1)
        # (25.0 * 50,000 + 10.0 * 10,000) / 60,000 = 22.5.
        self.assertAlmostEqual(result_df['percent'].iloc[0], 22.5, places=4)

    def test_run_process_success(self):
        """Tests discovery, aggregation query execution, and atomic write."""
        sv = 'Percent_Person_18OrMoreYears_WithAnyDisability'
        sample_data = pd.DataFrame({
            'statvar': [sv],
            'observation_about': ['geoId/06'],
            'observation_date': ['2022'],
            'measurement_method': ['dcAggregate/CrudePrevalence'],
            'percent': [29.6479]
        })
        mock_client, discovery_job, agg_job = _make_mock_client([sv],
                                                                sample_data)

        with tempfile.TemporaryDirectory() as tmp_dir:
            output_file = os.path.join(tmp_dir, process.OUTPUT_FILENAME)
            result = process.run_process(mock_client, output_file)
            self.assertTrue(result)
            expected_query = process.build_query([sv])
            self.assertEqual(mock_client.query.call_args_list, [
                mock.call(process.STATVAR_DISCOVERY_QUERY,
                          timeout=process.DEFAULT_BQ_TIMEOUT_SECONDS),
                mock.call(expected_query,
                          timeout=process.DEFAULT_BQ_TIMEOUT_SECONDS),
            ])
            discovery_job.result.assert_called_once_with(
                timeout=process.DEFAULT_BQ_TIMEOUT_SECONDS)
            agg_job.to_dataframe.assert_called_once_with(
                timeout=process.DEFAULT_BQ_TIMEOUT_SECONDS)
            self.assertTrue(os.path.exists(output_file))
            self.assertFalse(os.path.exists(output_file + '.tmp'))
            saved_df = pd.read_csv(output_file)
            self.assertEqual(len(saved_df), 1)
            self.assertEqual(saved_df['observation_about'].iloc[0], 'geoId/06')

    def test_run_process_empty_dataframe_raises_value_error(self):
        """Tests that empty query results raise ValueError."""
        mock_client, _, _ = _make_mock_client(['Percent_Person_Obesity'],
                                              pd.DataFrame())
        with tempfile.TemporaryDirectory() as tmp_dir:
            output_file = os.path.join(tmp_dir, process.OUTPUT_FILENAME)
            with self.assertRaisesRegex(ValueError,
                                        "BigQuery query returned 0 rows"):
                process.run_process(mock_client, output_file)

    def test_run_process_query_error(self):
        """Tests propagation of BigQuery query execution errors."""
        mock_client = mock.MagicMock()
        mock_client.query.side_effect = RuntimeError("BigQuery Access Denied")
        with tempfile.TemporaryDirectory() as tmp_dir:
            output_file = os.path.join(tmp_dir, process.OUTPUT_FILENAME)
            with self.assertRaisesRegex(RuntimeError, "BigQuery Access Denied"):
                process.run_process(mock_client, output_file)

    def test_run_process_dataframe_error(self):
        """Tests propagation of query result download errors."""
        mock_client, _, _ = _make_mock_client(
            ['Percent_Person_Obesity'],
            agg_df_error=RuntimeError("Failed to fetch dataframe"))
        with tempfile.TemporaryDirectory() as tmp_dir:
            output_file = os.path.join(tmp_dir, process.OUTPUT_FILENAME)
            with self.assertRaisesRegex(RuntimeError,
                                        "Failed to fetch dataframe"):
                process.run_process(mock_client, output_file)

    def test_run_process_empty_output_file_raises_value_error(self):
        """Tests that creating an empty (0-byte) output file raises ValueError."""
        mock_df = mock.MagicMock()
        mock_df.empty = False
        mock_df.__len__.return_value = 1

        def fake_to_csv(filepath, *args, **kwargs):
            del args, kwargs  # Unused.
            with open(filepath, 'w', encoding='utf-8'):
                pass  # Create 0-byte file

        mock_df.to_csv.side_effect = fake_to_csv
        mock_client, _, _ = _make_mock_client(['Percent_Person_Obesity'],
                                              mock_df)
        with tempfile.TemporaryDirectory() as tmp_dir:
            output_file = os.path.join(tmp_dir, process.OUTPUT_FILENAME)
            with self.assertRaisesRegex(ValueError,
                                        "was created empty or missing"):
                process.run_process(mock_client, output_file)
            self.assertFalse(os.path.exists(output_file))
            self.assertFalse(os.path.exists(output_file + '.tmp'))

    def test_run_process_truncated_output_file_raises_value_error(self):
        """Tests that writing fewer lines than DataFrame length raises ValueError."""
        mock_df = mock.MagicMock()
        mock_df.empty = False
        mock_df.__len__.return_value = 5

        def fake_to_csv(filepath, *args, **kwargs):
            del args, kwargs  # Unused.
            with open(filepath, 'w', encoding='utf-8') as f:
                f.write("header1,header2\nrow1,val1\n")

        mock_df.to_csv.side_effect = fake_to_csv
        mock_client, _, _ = _make_mock_client(['Percent_Person_Obesity'],
                                              mock_df)
        with tempfile.TemporaryDirectory() as tmp_dir:
            output_file = os.path.join(tmp_dir, process.OUTPUT_FILENAME)
            with self.assertRaisesRegex(ValueError,
                                        "truncated: wrote 1, expected 5"):
                process.run_process(mock_client, output_file)
            self.assertFalse(os.path.exists(output_file))
            self.assertFalse(os.path.exists(output_file + '.tmp'))

    @mock.patch('scripts.us_cdc.cdc500_state.process.run_process')
    @mock.patch('google.cloud.bigquery.Client')
    def test_run_aggregation(self, mock_bq_client_cls, mock_run_process):
        """Tests run_aggregation client instantiation and arguments."""
        mock_client_instance = mock.MagicMock()
        mock_bq_client_cls.return_value = mock_client_instance
        with tempfile.TemporaryDirectory() as tmp_dir:
            process.run_aggregation(tmp_dir,
                                    project='test-project',
                                    timeout=300)
            expected_output_file = os.path.join(tmp_dir,
                                                process.OUTPUT_FILENAME)
            mock_bq_client_cls.assert_called_once_with(project='test-project')
            mock_run_process.assert_called_once_with(mock_client_instance,
                                                     expected_output_file,
                                                     timeout=300)

    @mock.patch('scripts.us_cdc.cdc500_state.process.logging.fatal')
    @mock.patch('scripts.us_cdc.cdc500_state.process.run_process')
    @mock.patch('google.cloud.bigquery.Client')
    def test_run_aggregation_error_logs_fatal(self, mock_bq_client_cls,
                                              mock_run_process,
                                              mock_logging_fatal):
        """Tests run_aggregation catches unhandled exceptions and logs via logging.fatal."""
        del mock_bq_client_cls  # Unused.
        mock_run_process.side_effect = RuntimeError(
            "BigQuery query returned 0 rows.")
        with tempfile.TemporaryDirectory() as tmp_dir:
            process.run_aggregation(tmp_dir)
            mock_logging_fatal.assert_called_once()

    @mock.patch('scripts.us_cdc.cdc500_state.process.logging.fatal')
    @mock.patch('google.cloud.bigquery.Client')
    def test_run_aggregation_client_init_error_logs_fatal(
            self, mock_bq_client_cls, mock_logging_fatal):
        """Tests run_aggregation catches client init errors and logs via logging.fatal."""
        mock_bq_client_cls.side_effect = RuntimeError(
            "DefaultCredentialsError: Could not automatically determine credentials."
        )
        with tempfile.TemporaryDirectory() as tmp_dir:
            process.run_aggregation(tmp_dir)
            mock_logging_fatal.assert_called_once()


if __name__ == '__main__':
    unittest.main()
