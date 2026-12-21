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
"""Unit tests for Stage 2B Wikidata population processing and anomaly checks."""

import csv
import gzip
import json
import os
import sys
import tempfile
import unittest

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, '..', '..', '..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from scripts.wikidata.population import process_population
from scripts.wikidata.population import validate_anomalies


def _make_p1082_stmt(
    stmt_id: str,
    amount: str,
    time_str: str = '+2020-00-00T00:00:00Z',
    precision: int = 9,
    unit: str = '1',
    rank: str = 'normal',
    snaktype: str = 'value',
    p459: str = '',
):
    stmt = {
        'id': stmt_id,
        'rank': rank,
        'snaktype': snaktype,
        'datatype': 'quantity',
        'value': {
            'amount': amount,
            'unit': unit
        } if snaktype == 'value' else None,
        'qualifiers': {},
    }
    if time_str:
        stmt['qualifiers']['P585'] = [{
            'time': time_str,
            'precision': precision
        }]
    if p459:
        stmt['qualifiers']['P459'] = [p459]
    return stmt


class PopulationPipelineTest(unittest.TestCase):

    def test_process_population_filtering_redirects_and_dedup(self):
        with tempfile.TemporaryDirectory() as tmp:
            snap_dir = os.path.join(tmp, 'snap')
            os.makedirs(snap_dir)
            snap_path = os.path.join(snap_dir, 'places_snapshot_00.jsonl.gz')

            records = [
                {
                    'qid': 'Q142',
                    'claims': {
                        'P1082': [
                            # Deprecated -> drop
                            _make_p1082_stmt('Q142$1',
                                             '+999',
                                             rank='deprecated'),
                            # Non-unit-1 -> drop
                            _make_p1082_stmt('Q142$2', '+100', unit='Q11573'),
                            # Negative -> drop
                            _make_p1082_stmt('Q142$3', '-50'),
                            # Non-integer -> drop
                            _make_p1082_stmt('Q142$4', '+12.5'),
                            # Missing date -> drop
                            _make_p1082_stmt('Q142$5', '+1000', time_str=''),
                            # Pre-1000 -> drop
                            _make_p1082_stmt('Q142$6',
                                             '+1000',
                                             time_str='+0999-00-00T00:00:00Z'),
                            # Future date -> drop
                            _make_p1082_stmt('Q142$7',
                                             '+70000000',
                                             time_str='+2030-00-00T00:00:00Z'),
                            # Dedup 2020: normal estimate vs normal census -> census wins
                            _make_p1082_stmt('Q142$a',
                                             '+67000000',
                                             time_str='+2020-00-00T00:00:00Z',
                                             precision=9),
                            _make_p1082_stmt('Q142$b',
                                             '+67500000',
                                             time_str='+2020-00-00T00:00:00Z',
                                             precision=9,
                                             p459='Q39825'),
                            # Dedup 2021: preferred beats census normal
                            _make_p1082_stmt('Q142$c',
                                             '+67700000',
                                             time_str='+2021-01-01T00:00:00Z',
                                             precision=11,
                                             p459='Q39825'),
                            _make_p1082_stmt('Q142$d',
                                             '+67750000.0',
                                             time_str='+2021-01-01T00:00:00Z',
                                             precision=11,
                                             rank='preferred'),
                        ]
                    },
                },
                # Redirected entity Q999 (old Q888 mapped to wikidataId/Q888) with zero pop
                {
                    'qid': 'Q999',
                    'claims': {
                        'P1082': [
                            _make_p1082_stmt('Q999$1',
                                             '+0',
                                             time_str='+2021-06-00T00:00:00Z',
                                             precision=10),
                        ]
                    },
                },
            ]
            with gzip.open(snap_path, 'wt', encoding='utf-8') as f:
                for r in records:
                    f.write(json.dumps(r) + '\n')

            qid_csv = os.path.join(tmp, 'qid_to_dcid.csv')
            with open(qid_csv, 'w', encoding='utf-8', newline='') as f:
                w = csv.writer(f)
                w.writerow(['qid', 'dcid', 'is_existing_dc'])
                w.writerow(['Q142', 'country/FRA', '1'])
                w.writerow(['Q888', 'wikidataId/Q888', '1'])

            redirects_csv = os.path.join(tmp, 'redirects.csv')
            with open(redirects_csv, 'w', encoding='utf-8', newline='') as f:
                w = csv.writer(f)
                w.writerow(['q_old', 'q_new', 'status'])
                w.writerow(['Q888', 'Q999', 'redirected'])

            out_dir = os.path.join(tmp, 'pop_work')
            res = process_population.process_population(
                snapshot_dir=snap_dir,
                qid_to_dcid_csv=qid_csv,
                output_dir=out_dir,
                redirects_csv=redirects_csv,
                run_date='2026-12-09',
            )

            self.assertEqual(res['counters']['observations_kept'], 3)
            with open(res['raw_population_csv'], 'r', encoding='utf-8') as f:
                kept = list(csv.DictReader(f))
            by_key = {
                (r['observationAbout'], r['observationDate']): int(r['value'])
                for r in kept
            }
            self.assertEqual(by_key[('country/FRA', '2020')], 67500000)
            self.assertEqual(by_key[('country/FRA', '2021')], 67750000)
            self.assertEqual(by_key[('wikidataId/Q888', '2021-06')], 0)

            with open(res['dropped_rows_audit_csv'], 'r',
                      encoding='utf-8') as f:
                dropped_reasons = {r['reason'] for r in csv.DictReader(f)}
            for expected in ('deprecated_rank', 'non_unit_1:Q11573',
                             'negative_value', 'non_integer', 'missing_date',
                             'pre_1000_date', 'future_date', 'dedup_loser'):
                self.assertIn(expected, dropped_reasons)

    def test_validate_anomalies_outlier_parent_and_cross_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            raw_csv = os.path.join(tmp, 'raw_population.csv')
            with open(raw_csv, 'w', encoding='utf-8', newline='') as f:
                w = csv.writer(f)
                w.writerow([
                    'observationAbout', 'observationDate', 'value', 'qid',
                    'statement_id', 'rank', 'is_census'
                ])
                # Normal country series + 100x vandalized spike in 2019 (older than 2020)
                w.writerow([
                    'country/TST', '2018-07', '100000', 'Q1', 's1', 'normal', 0
                ])
                w.writerow([
                    'country/TST', '2019', '90000000', 'Q1', 's2', 'normal', 0
                ])
                w.writerow(
                    ['country/TST', '2020', '105000', 'Q1', 's3', 'normal', 0])
                # Child exceeds parent by >1.05x
                w.writerow(
                    ['geoId/01', '2020', '200000', 'Q2', 's4', 'normal', 0])
                # Uninhabited island with 0 pop (kept!)
                w.writerow(
                    ['wikidataId/Q3', '2020', '0', 'Q3', 's5', 'normal', 0])
                # Large city with 0 pop vs >10k baseline (flagged cross-source)
                w.writerow(['geoId/02', '2020', '0', 'Q4', 's6', 'normal', 0])

            reconciled_path = os.path.join(tmp, 'reconciled_places.jsonl.gz')
            with gzip.open(reconciled_path, 'wt', encoding='utf-8') as f:
                f.write(
                    json.dumps({
                        'dcid': 'geoId/01',
                        'contained_in_place': ['country/TST']
                    }) + '\n')

            baseline_csv = os.path.join(tmp, 'non_wikidata_pop_baseline.csv')
            with open(baseline_csv, 'w', encoding='utf-8', newline='') as f:
                w = csv.writer(f)
                w.writerow(['dcid', 'provenance', 'observation_date', 'value'])
                w.writerow(['geoId/01', 'dc/base/Census', '2020', '20000'])
                w.writerow(['geoId/02', 'dc/base/Census', '2020', '50000'])

            meta_json = os.path.join(tmp, 'metadata.json')
            with open(meta_json, 'w', encoding='utf-8') as f:
                json.dump({'dump_version': '20261207'}, f)

            res = validate_anomalies.validate_anomalies(
                raw_population_csv=raw_csv,
                output_dir=tmp,
                reconciled_places_jsonl_gz=reconciled_path,
                baseline_pop_csv=baseline_csv,
                dump_metadata_json=meta_json,
            )

            with open(res['anomalies_audit_csv'], 'r', encoding='utf-8') as f:
                checks = {r['check_type'] for r in csv.DictReader(f)}
            self.assertIn('time_series_outlier', checks)
            self.assertIn('parent_child_exceeds', checks)
            self.assertIn('cross_source_high_divergence', checks)
            self.assertIn('cross_source_zero_on_large_place', checks)

            with open(res['output_csv'], 'r', encoding='utf-8') as f:
                out_rows = list(csv.DictReader(f))
            out_keys = {
                (r['observationAbout'], r['observationDate']) for r in out_rows
            }
            self.assertNotIn(('country/TST', '2019'), out_keys)
            self.assertIn(('country/TST', '2020'), out_keys)
            self.assertIn(('wikidataId/Q3', '2020'), out_keys)

            with open(res['provenance_dynamic_mcf'], 'r',
                      encoding='utf-8') as f:
                mcf_text = f.read()
            self.assertIn('sourceDataRefreshDate: "2026-12-07"', mcf_text)
            self.assertIn('earliestObservationDate: "2018-07"', mcf_text)
            self.assertIn('latestObservationDate: "2020"', mcf_text)

    def test_five_digit_future_year_and_invalid_calendar_day_dropped(self):
        with tempfile.TemporaryDirectory() as tmp:
            snap_dir = os.path.join(tmp, 'snap')
            os.makedirs(snap_dir)
            with gzip.open(os.path.join(snap_dir,
                                        'places_snapshot_00.jsonl.gz'),
                           'wt',
                           encoding='utf-8') as f:
                f.write(
                    json.dumps({
                        'qid': 'Q1',
                        'claims': {
                            'P1082': [
                                _make_p1082_stmt('Q1$1',
                                                 '+50000',
                                                 '+10000-00-00T00:00:00Z',
                                                 precision=9),
                                _make_p1082_stmt('Q1$2',
                                                 '+50000',
                                                 '+2020-02-30T00:00:00Z',
                                                 precision=11),
                            ]
                        },
                    }) + '\n')
            qid_csv = os.path.join(tmp, 'qid_to_dcid.csv')
            with open(qid_csv, 'w', encoding='utf-8', newline='') as f:
                w = csv.writer(f)
                w.writerow(['qid', 'dcid', 'is_existing_dc'])
                w.writerow(['Q1', 'country/TST', '1'])

            pop_res = process_population.process_population(
                snapshot_dir=snap_dir,
                qid_to_dcid_csv=qid_csv,
                output_dir=os.path.join(tmp, 'pop_work'),
                run_date='2026-12-09',
            )
            self.assertEqual(pop_res['counters']['observations_kept'], 0)
            self.assertEqual(pop_res['counters']['dropped:future_date'], 1)
            self.assertEqual(pop_res['counters']['dropped:invalid_day'], 1)

    def test_same_effective_day_collision_filtered_and_original_date_logged(
            self):
        with tempfile.TemporaryDirectory() as tmp:
            raw_csv = os.path.join(tmp, 'raw_population.csv')
            with open(raw_csv, 'w', encoding='utf-8', newline='') as f:
                w = csv.writer(f)
                w.writerow([
                    'observationAbout', 'observationDate', 'value', 'qid',
                    'statement_id', 'rank', 'is_census'
                ])
                w.writerow(
                    ['country/TST', '2020', '100000', 'Q1', 's1', 'normal', 0])
                w.writerow([
                    'country/TST', '2020-12-31', '999999999999', 'Q1', 's2',
                    'normal', 0
                ])
                w.writerow(
                    ['country/TST', '2021', '102000', 'Q1', 's3', 'normal', 0])
                # YYYY-MM outlier should log original YYYY-MM in anomalies_audit.csv
                w.writerow(
                    ['country/OTH', '2018', '100000', 'Q2', 's4', 'normal', 0])
                w.writerow([
                    'country/OTH', '2019-07', '90000000', 'Q2', 's5', 'normal',
                    0
                ])
                w.writerow(
                    ['country/OTH', '2020', '105000', 'Q2', 's6', 'normal', 0])

            res = validate_anomalies.validate_anomalies(
                raw_population_csv=raw_csv,
                output_dir=tmp,
            )
            with open(res['output_csv'], 'r', encoding='utf-8') as f:
                kept_keys = {(r['observationAbout'], r['observationDate'])
                             for r in csv.DictReader(f)}
            self.assertNotIn(('country/TST', '2020-12-31'), kept_keys)
            self.assertIn(('country/TST', '2020'), kept_keys)

            with open(res['anomalies_audit_csv'], 'r', encoding='utf-8') as f:
                audit_dates = {
                    (r['dcid'], r['observationDate']) for r in csv.DictReader(f)
                }
            self.assertIn(('country/TST', '2020-12-31'), audit_dates)
            self.assertIn(('country/OTH', '2019-07'), audit_dates)

    def test_load_qid_to_dcid_redirect_convergence_uses_ranked_id_props(self):
        with tempfile.TemporaryDirectory() as tmp:
            q2d_csv = os.path.join(tmp, 'qid_to_dcid.csv')
            with open(q2d_csv, 'w', encoding='utf-8', newline='') as f:
                w = csv.writer(f)
                w.writerow(['qid', 'dcid'])
                w.writerow(['Q100', 'wikidataId/Q100'])
                w.writerow(['Q200', 'country/XYZ'])
            redirects = {'Q100': 'Q999', 'Q200': 'Q999'}
            mapping = process_population.load_qid_to_dcid(q2d_csv,
                                                          redirects=redirects)
            self.assertEqual(mapping['Q999'], 'country/XYZ')

    def test_empty_snapshot_dir_raises_file_not_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            empty_snap = os.path.join(tmp, 'empty_snap')
            os.makedirs(empty_snap)
            qid_csv = os.path.join(tmp, 'qid_to_dcid.csv')
            with open(qid_csv, 'w', encoding='utf-8', newline='') as f:
                w = csv.writer(f)
                w.writerow(['qid', 'dcid'])
                w.writerow(['Q1', 'country/TST'])
            with self.assertRaises(FileNotFoundError):
                process_population.process_population(
                    snapshot_dir=empty_snap,
                    qid_to_dcid_csv=qid_csv,
                    output_dir=os.path.join(tmp, 'pop_work'),
                )

    def test_process_population_resolves_via_gcs_base_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            snap_dir = os.path.join(tmp, 'snapshots', '20261207')
            os.makedirs(snap_dir)
            with gzip.open(os.path.join(snap_dir,
                                        'places_snapshot_00.jsonl.gz'),
                           'wt',
                           encoding='utf-8') as f:
                f.write(
                    json.dumps({
                        'qid': 'Q142',
                        'claims': {
                            'P1082': [
                                _make_p1082_stmt('Q142$1', '+67000000',
                                                 '+2020-00-00T00:00:00Z', 9)
                            ]
                        },
                    }) + '\n')
            with open(os.path.join(snap_dir, 'snapshot_meta.json'),
                      'w',
                      encoding='utf-8') as f:
                json.dump({
                    'status': 'COMMITTED',
                    'dump_version': '20261207'
                }, f)
            base_dir = os.path.join(tmp, 'baselines')
            os.makedirs(base_dir)
            with open(os.path.join(base_dir, 'existing_places.csv'),
                      'w',
                      encoding='utf-8',
                      newline='') as f:
                w = csv.writer(f)
                w.writerow(['dcid', 'qid'])
                w.writerow(['country/FRA', 'Q142'])

            pop_res = process_population.process_population(
                snapshot_dir='',
                qid_to_dcid_csv='',
                output_dir=os.path.join(tmp, 'pop_work'),
                run_date='2026-12-09',
                gcs_base_path=tmp,
            )
            self.assertEqual(pop_res['counters']['observations_kept'], 1)
            self.assertFalse(
                os.path.exists(pop_res['dropped_rows_audit_csv'] + '.tmp'))

    def test_maybe_round_to_year(self):
        self.assertEqual(process_population.maybe_round_to_year('2020-01-01'),
                         '2020')
        self.assertEqual(process_population.maybe_round_to_year('2020-12-31'),
                         '2021')
        self.assertEqual(process_population.maybe_round_to_year('2020-04-01'),
                         '2020-04-01')
        self.assertEqual(process_population.maybe_round_to_year('2020-06'),
                         '2020-06')
        self.assertEqual(process_population.maybe_round_to_year('2020'), '2020')

    def test_validate_anomalies_skip_undefined_places(self):
        with tempfile.TemporaryDirectory() as tmp:
            raw_csv = os.path.join(tmp, 'raw_population.csv')
            with open(raw_csv, 'w', encoding='utf-8', newline='') as f:
                w = csv.writer(f)
                w.writerow([
                    'observationAbout', 'observationDate', 'value', 'qid',
                    'statement_id', 'rank', 'is_census'
                ])
                w.writerow(
                    ['country/TST', '2020', '100000', 'Q1', 's1', 'normal', 0])
                w.writerow([
                    'wikidataId/Q999999', '2021', '500', 'Q999999', 's2',
                    'normal', 0
                ])
                w.writerow([
                    'wikidataId/Q999999', '2022', '520', 'Q999999', 's3',
                    'normal', 0
                ])

            existing_csv = os.path.join(tmp, 'existing_places.csv')
            with open(existing_csv, 'w', encoding='utf-8', newline='') as f:
                w = csv.writer(f)
                w.writerow(['dcid', 'qid'])
                w.writerow(['country/TST', 'Q1'])

            # Missing existing_places_csv fails closed when skip_undefined_places=True
            with self.assertRaises(FileNotFoundError):
                validate_anomalies.validate_anomalies(
                    raw_population_csv=raw_csv,
                    output_dir=os.path.join(tmp, 'fail_out'),
                    skip_undefined_places=True,
                )

            res = validate_anomalies.validate_anomalies(
                raw_population_csv=raw_csv,
                output_dir=os.path.join(tmp, 'filtered_out'),
                existing_places_csv=existing_csv,
                skip_undefined_places=True,
            )
            self.assertEqual(res['output_rows'], 1)
            self.assertEqual(res['skipped_undefined_places_rows'], 2)
            self.assertEqual(res['skipped_undefined_places_count'], 1)
            self.assertEqual(res['latest_date'], '2020')

            with open(res['output_csv'], 'r', encoding='utf-8') as f:
                out_rows = list(csv.DictReader(f))
            self.assertEqual([r['observationAbout'] for r in out_rows],
                             ['country/TST'])

            with open(res['skipped_undefined_places_csv'],
                      'r',
                      encoding='utf-8') as f:
                skipped = list(csv.DictReader(f))
            self.assertEqual(len(skipped), 1)
            self.assertEqual(skipped[0]['dcid'], 'wikidataId/Q999999')
            self.assertEqual(skipped[0]['observation_count'], '2')
            self.assertEqual(skipped[0]['earliest_date'], '2021')
            self.assertEqual(skipped[0]['latest_date'], '2022')


if __name__ == '__main__':
    unittest.main()
