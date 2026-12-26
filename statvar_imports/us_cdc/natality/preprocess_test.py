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
"""Hermetic unit tests for preprocess.py of the CDC Wonder Natality import."""

import csv
import glob
import json
import os
import sys
import tempfile
import unittest

import pandas as pd

_SCRIPT_PATH = os.path.dirname(os.path.abspath(__file__))
try:
    from . import preprocess
except ImportError:
    if _SCRIPT_PATH not in sys.path:
        sys.path.append(_SCRIPT_PATH)
    import preprocess

_ALL_MEASURES_HEADER = '\t'.join(
    [spec[0] for spec in preprocess._MEASURE_SPECS])


class PreprocessTest(unittest.TestCase):

    def test_stage_all_end_to_end_with_historical_and_live_tsvs(self):
        """Verifies historical + live merge, filtering, country sum, and sharding."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            raw_dir = os.path.join(tmp_dir, 'raw')
            hist_dir = os.path.join(tmp_dir, 'historical')
            staged_dir = os.path.join(tmp_dir, 'staged')
            os.makedirs(raw_dir, exist_ok=True)
            os.makedirs(os.path.join(hist_dir, 'states'), exist_ok=True)
            os.makedirs(os.path.join(hist_dir, 'county'), exist_ok=True)

            # Historical state brackets (overlapping 2002 deduplicated chronologically)
            with open(os.path.join(hist_dir, 'states', 'cleaned_95-02.csv'),
                      'w',
                      encoding='utf-8') as f:
                f.write('Year,Geo,StatVar,Quantity,Unit\n')
                f.write('2002,geoId/01,Count_BirthEvent_LiveBirth,11111,\n')
                f.write(
                    '1995,geoId/01,Count_BirthEvent_LiveBirth_Mother14OrLessYears,324,\n'
                )

            with open(os.path.join(hist_dir, 'states', 'cleaned_03-06.csv'),
                      'w',
                      encoding='utf-8') as f:
                f.write('Year,Geo,StatVar,Quantity,Unit\n')
                f.write('2002,geoId/01,Count_BirthEvent_LiveBirth,22222,\n')
                f.write(
                    '2003,geoId/01,Mean_MothersAge_BirthEvent_LiveBirth,25.99,Years\n'
                )

            with open(os.path.join(hist_dir, 'states', 'cleaned_16-22.csv'),
                      'w',
                      encoding='utf-8') as f:
                f.write('Year,Geo,StatVar,Quantity,Unit\n')
                f.write(
                    '2020,geoId/01,Count_BirthEvent_LiveBirth_MotherRaceUnknownOrNotStated,0.0,\n'
                )
                f.write(
                    '2020,geoId/01,Count_BirthEvent_LiveBirth_MotherMaritalStatusUnknownOrNotStated,0,\n'
                )
                f.write('2020,geoId/01,Count_BirthEvent_LiveBirth,50000.0,\n')

            with open(os.path.join(hist_dir, 'county', 'cleaned_95-02.csv'),
                      'w',
                      encoding='utf-8') as f:
                f.write('Year,Geo,StatVar,Quantity,Unit\n')
                f.write('1995,geoId/01003,Count_BirthEvent_LiveBirth,1234,\n')
                f.write('1995,geoId/01999,Count_BirthEvent_LiveBirth,999,\n')

            # Live raw TSVs (override 2020 state total + add 2025 + Age slice)
            with open(os.path.join(raw_dir, 'state_raw.tsv'),
                      'w',
                      encoding='utf-8') as f:
                f.write(
                    f'"Notes"\t"State of Residence"\t"State of Residence Code"\t'
                    f'"Year"\t"Year Code"\t{_ALL_MEASURES_HEADER}\n')
                f.write(
                    '\t"Alabama"\t"01"\t"2020"\t"2020"\t57647\t28.10\t38.20\t'
                    '38.40\t3179.09\t27.50\t10.50\t42.10\t35.20\n')
                f.write('\t"Alaska"\t"02"\t"2020"\t"2020"\t9469\t29.00\t38.60\t'
                        '38.80\t3378.93\t27.10\t10.80\t40.30\t33.80\n')
                f.write(
                    '\t"Unidentified"\t"99"\t"2020"\t"2020"\t500\t27.00\t38.00\t'
                    '38.00\t3100.00\t26.00\t10.00\t40.00\t30.00\n')
                f.write('"Total"\t\t\t\t\t67116\t\t\t\t\t\t\t\t\n')
                f.write('"---"\n')
                f.write('"Caveats: prose with 2020 and Births"\n')

            with open(os.path.join(raw_dir, 'state_age_2023_2025_raw.tsv'),
                      'w',
                      encoding='utf-8') as f:
                f.write(
                    f'"Notes"\t"State of Residence"\t"State of Residence Code"\t'
                    f'"Year"\t"Year Code"\t"Age of Mother 13"\t'
                    f'"Age of Mother 13 Code"\t{_ALL_MEASURES_HEADER}\n')
                f.write('\t"Alabama"\t"01"\t"2025"\t"2025"\t"Under 15 years"\t'
                        '"15-"\t45\t13.80\t38.10\t37.90\t3010.00\t24.00\t8.50\t'
                        '12.00\tNot Applicable\n')

            with open(os.path.join(raw_dir, 'county_raw.tsv'),
                      'w',
                      encoding='utf-8') as f:
                f.write(
                    f'"Notes"\t"County of Residence"\t"County of Residence Code"\t'
                    f'"Year"\t"Year Code"\t{_ALL_MEASURES_HEADER}\n')
                f.write(
                    '\t"Baldwin County, AL"\t"01003"\t"2025"\t"2025"\t2245\t'
                    '28.50\t38.30\t38.50\t3250.50\t26.90\t11.00\t43.00\t36.00\n'
                )
                f.write(
                    '\t"Unidentified County, AL"\t"01999"\t"2025"\t"2025"\t100\t'
                    '28.00\t38.00\t38.00\t3200.00\t26.00\t10.00\t40.00\t30.00\n'
                )

            stats = preprocess.stage_all(raw_dir,
                                         hist_dir,
                                         staged_dir,
                                         num_county_shards=4)
            self.assertGreater(stats['country_rows'], 0)
            self.assertGreater(stats['state_wide_rows'], 0)
            self.assertGreater(stats['county_wide_rows'], 0)
            self.assertEqual(stats['county_shards_written'], 1)

            # Verify state.csv
            with open(os.path.join(staged_dir, 'state.csv'),
                      encoding='utf-8') as f:
                state_rows = list(csv.DictReader(f))
            by_key = {
                (r['place'], r['year'], r['demographic']): r for r in state_rows
            }

            # Chronological bracket dedup: 03-06 (22222) overrides 95-02 (11111)
            self.assertEqual(by_key[('geoId/01', '2002', '')]['births'],
                             '22222')
            # Live TSV (57647) overrides historical 16-22 (50000.0)
            self.assertEqual(by_key[('geoId/01', '2020', '')]['births'],
                             '57647')
            # Invalid state FIPS 99 dropped
            self.assertFalse(any(r['place'] == 'geoId/99' for r in state_rows))
            # 0.0 unknown placeholders dropped
            self.assertNotIn(
                ('geoId/01', '2020', 'motherraceunknownornotstated'), by_key)
            self.assertNotIn(
                ('geoId/01', '2020', 'mothermaritalstatusunknownornotstated'),
                by_key)
            # Age of Mother 13 excludes avg_mothers_age, drops Not Applicable
            age_row = by_key[('geoId/01', '2025', 'mother15ormoreyears')]
            self.assertEqual(age_row['births'], '45')
            self.assertEqual(age_row['avg_mothers_age'], '')
            self.assertEqual(age_row['avg_birth_weight'], '3010.00')
            self.assertEqual(age_row['avg_interval_last_other_outcome'], '')

            # Verify country.csv aggregation (57647 + 9469 = 67116 for 2020)
            with open(os.path.join(staged_dir, 'country.csv'),
                      encoding='utf-8') as f:
                country_rows = list(csv.DictReader(f))
            country_by_key = {
                (r['year'], r['demographic']): r for r in country_rows
            }
            self.assertEqual(country_by_key[('2020', '')]['births'], '67116')
            self.assertEqual(country_by_key[('2020', '')]['measurement_method'],
                             'DataCommonsAggregate')
            self.assertEqual(country_by_key[('2020', '')]['place'],
                             'country/USA')
            self.assertEqual(
                country_by_key[('1995', 'mother14orlessyears')]['births'],
                '324')

            # Verify county shard drops 01999 and retains 01003
            county_shards = glob.glob(
                os.path.join(staged_dir, 'county_shard_*.csv'))
            self.assertEqual(len(county_shards), 1)
            with open(county_shards[0], encoding='utf-8') as f:
                county_rows = list(csv.DictReader(f))
            self.assertTrue(
                all(r['place'] == 'geoId/01003' for r in county_rows))

    def test_ingest_wonder_tsv_missing_measure_raises(self):
        """Verifies ValueError when expected measure columns are missing."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            bad_tsv = os.path.join(tmp_dir, 'state_raw.tsv')
            with open(bad_tsv, 'w', encoding='utf-8') as f:
                f.write(
                    '"Notes"\t"State of Residence"\t"State of Residence Code"\t'
                    '"Year"\t"Year Code"\tBirths\n')
                f.write('\t"Alabama"\t"01"\t"2025"\t"2025"\t58000\n')
            with self.assertRaisesRegex(ValueError,
                                        'Missing expected measure columns'):
                preprocess.ingest_wonder_tsv(bad_tsv, 'state', {})

    def test_ingest_wonder_tsv_missing_code_or_year_column_raises(self):
        """Verifies ValueError when geo code or year columns are missing."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            missing_code = os.path.join(tmp_dir, 'no_code.tsv')
            with open(missing_code, 'w', encoding='utf-8') as f:
                f.write(f'"Notes"\t"Year"\t{_ALL_MEASURES_HEADER}\n')
                f.write('\t"2025"\t58000\t28\t38\t38\t3200\t27\t10\t40\t35\n')
            with self.assertRaisesRegex(ValueError,
                                        'Missing State or County Code column'):
                preprocess.ingest_wonder_tsv(missing_code, 'state', {})

            missing_year = os.path.join(tmp_dir, 'no_year.tsv')
            with open(missing_year, 'w', encoding='utf-8') as f:
                f.write(f'"Notes"\t"State of Residence Code"\t'
                        f'{_ALL_MEASURES_HEADER}\n')
                f.write('\t"01"\t58000\t28\t38\t38\t3200\t27\t10\t40\t35\n')
            with self.assertRaisesRegex(ValueError, 'Missing Year column'):
                preprocess.ingest_wonder_tsv(missing_year, 'state', {})

    def test_ingest_wonder_tsv_sample_fixture(self):
        """Verifies test_data/sample_state_raw.tsv parses cleanly with footer stripped."""
        sample_tsv = os.path.join(_SCRIPT_PATH, 'test_data',
                                  'sample_state_raw.tsv')
        wide_rows = {}
        added = preprocess.ingest_wonder_tsv(sample_tsv, 'state', wide_rows)

        # 3 state-year rows x 9 measures = 27 observations (Total & footer stripped).
        self.assertEqual(added, 27)
        self.assertEqual(
            sorted(wide_rows.keys()),
            [
                ('geoId/01', '2024', ''),
                ('geoId/01', '2025', ''),
                ('geoId/02', '2025', ''),
            ],
        )
        self.assertEqual(wide_rows[('geoId/01', '2024', '')][0], '58118')
        self.assertEqual(wide_rows[('geoId/01', '2025', '')][4], '3195.40')
        self.assertEqual(wide_rows[('geoId/02', '2025', '')][0], '9150')

    def test_aggregate_state_to_country_handles_floats_and_rejects_invalid(
            self):
        """Verifies float count parsing and ASCII digit validation."""
        rows = {
            ('geoId/01', '2025', ''): ['50000.0'] + [''] * 8,
            ('geoId/02', '2025', ''): ['9000'] + [''] * 8,
        }
        totals = preprocess.aggregate_state_to_country(rows)
        self.assertEqual(totals[('2025', '')], 59000)

        for bad_val in ('²', '٥٠', 'abc', '50000.bad', '-10'):
            with self.assertRaises(ValueError):
                preprocess.aggregate_state_to_country({
                    ('geoId/01', '2025', ''): [bad_val] + [''] * 8
                })

    def test_ingest_historical_csv_errors_fail_fast(self):
        """Verifies missing columns or unrecognized StatVars raise ValueError."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            bad_cols = os.path.join(tmp_dir, 'bad_cols.csv')
            with open(bad_cols, 'w', encoding='utf-8') as f:
                f.write('ColA,ColB\n1,2\n')
            with self.assertRaises(ValueError):
                preprocess.ingest_historical_csv(bad_cols, 'state', {})

            bad_sv = os.path.join(tmp_dir, 'bad_sv.csv')
            with open(bad_sv, 'w', encoding='utf-8') as f:
                f.write('Year,Geo,StatVar,Quantity,Unit\n')
                f.write('2020,geoId/01,Unknown_StatVar,100,\n')
            with self.assertRaisesRegex(ValueError,
                                        'Unrecognized historical StatVar'):
                preprocess.ingest_historical_csv(bad_sv, 'state', {})

    def test_shard_index_deterministic(self):
        """Verifies deterministic sharding and rejects non-positive shards."""
        idx1 = preprocess.shard_index_for_place('geoId/01003', 8)
        idx2 = preprocess.shard_index_for_place('geoId/01003', 8)
        self.assertEqual(idx1, idx2)
        self.assertGreaterEqual(idx1, 0)
        self.assertLess(idx1, 8)
        with self.assertRaises(ValueError):
            preprocess.shard_index_for_place('geoId/01003', 0)

    def test_manifest_and_validation_config_rules(self):
        """Verifies manifest structure and DuckDB validation_config.json rules."""
        with open(os.path.join(_SCRIPT_PATH, 'manifest.json'),
                  encoding='utf-8') as f:
            manifest = json.load(f)
        spec = manifest['import_specifications'][0]
        self.assertEqual(spec['import_name'], 'CDCWonderNatality')
        self.assertEqual(spec['scripts'],
                         ['download.py', 'preprocess.py', 'run_processor.sh'])
        self.assertEqual(spec['validation_config_file'],
                         'validation_config.json')
        self.assertEqual(len(spec['import_inputs']), 3)

        with open(os.path.join(_SCRIPT_PATH, 'validation_config.json'),
                  encoding='utf-8') as f:
            cfg = json.load(f)
        self.assertEqual(cfg.get('schema_version'), '1.0')
        rules = {r['rule_id']: r for r in cfg.get('rules', [])}
        self.assertIn('check_latest_date_freshness', rules)
        self.assertIn('check_scoped_date_consistency_active_statvars', rules)
        # Global default 0.1% deletion threshold is inherited without override.
        self.assertNotIn('check_deleted_records_percent', rules)

        try:
            import duckdb
        except ImportError:
            return

        con = duckdb.connect()

        # Rule 1: check_latest_date_freshness
        rule1 = rules['check_latest_date_freshness']
        q1 = rule1['params']['query']
        c1 = rule1['params']['condition']

        con.register(
            'stats',
            pd.DataFrame([{
                'StatVar': 'Count_BirthEvent_LiveBirth',
                'MaxDate': '2025'
            }]),
        )
        self.assertTrue(
            con.execute(f'WITH d AS ({q1}) SELECT * FROM d WHERE NOT ({c1})').
            fetchdf().empty)

        con.register(
            'stats',
            pd.DataFrame([{
                'StatVar': 'Count_BirthEvent_LiveBirth',
                'MaxDate': '2018'
            }]),
        )
        self.assertFalse(
            con.execute(f'WITH d AS ({q1}) SELECT * FROM d WHERE NOT ({c1})').
            fetchdf().empty)

        # Rule 2: check_scoped_date_consistency_active_statvars
        rule2 = rules['check_scoped_date_consistency_active_statvars']
        q2 = rule2['params']['query']
        c2 = rule2['params']['condition']

        active_401 = [spec[2] for spec in preprocess._MEASURE_SPECS] + [
            f'Count_BirthEvent_LiveBirth_Slice{i}' for i in range(392)
        ]
        con.register(
            'stats',
            pd.DataFrame([{
                'StatVar': sv,
                'MaxDate': '2025'
            } for sv in active_401]),
        )
        self.assertTrue(
            con.execute(f'WITH d AS ({q2}) SELECT * FROM d WHERE NOT ({c2})').
            fetchdf().empty)

        country_46 = [{
            'StatVar': 'Count_BirthEvent_LiveBirth',
            'MaxDate': '2025'
        }] + [{
            'StatVar': f'Count_BirthEvent_LiveBirth_Country{i}',
            'MaxDate': '2025'
        } for i in range(45)]
        con.register('stats', pd.DataFrame(country_46))
        self.assertTrue(
            con.execute(f'WITH d AS ({q2}) SELECT * FROM d WHERE NOT ({c2})').
            fetchdf().empty)

        mismatch = pd.DataFrame([{
            'StatVar': sv,
            'MaxDate': '2025'
        } for sv in active_401])
        mismatch.loc[0, 'MaxDate'] = '2024'
        con.register('stats', mismatch)
        self.assertFalse(
            con.execute(f'WITH d AS ({q2}) SELECT * FROM d WHERE NOT ({c2})').
            fetchdf().empty)


if __name__ == '__main__':
    unittest.main()
