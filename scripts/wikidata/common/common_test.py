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
"""Unit tests for scripts/wikidata/common modules."""

import csv
from datetime import datetime
from datetime import timezone
import json
import os
import tempfile
import unittest

from scripts.wikidata.common import config_loader
from scripts.wikidata.common import gcs_cache
from scripts.wikidata.common import wikidata_json


class GcsCacheTest(unittest.TestCase):

    def test_parse_and_join_gcs_paths(self):
        self.assertTrue(gcs_cache.is_gcs_path('gs://bucket/a/b'))
        self.assertEqual(gcs_cache.parse_gcs_uri('gs://my-bkt/a/b/c.json'),
                         ('my-bkt', 'a/b/c.json'))
        self.assertEqual(
            gcs_cache.join_path('gs://my-bkt/root/', '/raw_dumps/', '20261209'),
            'gs://my-bkt/root/raw_dumps/20261209')

    def test_find_latest_valid_dump_and_snapshot_local(self):
        with tempfile.TemporaryDirectory() as tmp:
            meta_path = gcs_cache.join_path(tmp, 'raw_dumps', '20261207',
                                            'metadata.json')
            gcs_cache.write_json_atomic(
                meta_path, {
                    'status': 'COMMITTED',
                    'dump_version': '20261207',
                    'etag': '"abc123"',
                    'created_utc': '2026-12-07T02:00:00+00:00',
                })
            now = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
            found = gcs_cache.find_latest_valid_dump(tmp,
                                                     max_age_days=6,
                                                     now_utc=now)
            self.assertIsNotNone(found)
            self.assertEqual(found['dump_version'], '20261207')

            # Expired by age, but matches ETag.
            later = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
            self.assertIsNone(
                gcs_cache.find_latest_valid_dump(tmp,
                                                 max_age_days=6,
                                                 now_utc=later))
            etag_hit = gcs_cache.find_latest_valid_dump(
                tmp, max_age_days=6, expected_etag='"abc123"', now_utc=later)
            self.assertIsNotNone(etag_hit)

            # Snapshot cache check.
            snap_meta = gcs_cache.join_path(tmp, 'snapshots', '20261207',
                                            'snapshot_meta.json')
            gcs_cache.write_json_atomic(
                snap_meta, {
                    'status': 'COMMITTED',
                    'dump_version': '20261207',
                    'config_hash': 'deadbeef',
                })
            self.assertIsNotNone(
                gcs_cache.find_valid_snapshot(tmp, '20261207', 'deadbeef'))
            self.assertIsNone(
                gcs_cache.find_valid_snapshot(tmp, '20261207', 'different'))

    def test_export_counters_csv(self):
        with tempfile.TemporaryDirectory() as tmp:
            counters = gcs_cache.Counters()
            counters.set_counter('total', 100)
            counters.add_counter('processed', 42)
            counters.set_counter('matched_places', 7)
            out_csv = os.path.join(tmp, 'counters.csv')
            gcs_cache.export_counters_csv(counters, out_csv)
            with open(out_csv, 'r', encoding='utf-8') as f:
                rows = {r['counter']: r['count'] for r in csv.DictReader(f)}
            self.assertEqual(rows['total'], '100')
            self.assertEqual(rows['processed'], '42')
            self.assertEqual(rows['matched_places'], '7')
            self.assertIn('processing_rate', rows)
            self.assertIn('process_elapsed_time', rows)


class WikidataJsonTest(unittest.TestCase):

    def test_parse_qid_int(self):
        self.assertEqual(wikidata_json.parse_qid_int('Q42'), 42)
        self.assertIsNone(wikidata_json.parse_qid_int('P1082'))
        self.assertIsNone(wikidata_json.parse_qid_int(''))

    def test_normalize_quantity_int(self):
        self.assertEqual(wikidata_json.normalize_quantity_int('+353', '1'),
                         (353, None))
        self.assertEqual(wikidata_json.normalize_quantity_int('+353.0', '1'),
                         (353, None))
        self.assertEqual(wikidata_json.normalize_quantity_int('0', '1'),
                         (0, None))
        self.assertEqual(wikidata_json.normalize_quantity_int('-5', '1'),
                         (None, 'negative_value'))
        self.assertEqual(wikidata_json.normalize_quantity_int('+12.5', '1'),
                         (None, 'non_integer'))
        self.assertEqual(
            wikidata_json.normalize_quantity_int(
                '+100', 'http://www.wikidata.org/entity/Q11573'),
            (None, 'non_unit_1:Q11573'))

    def test_format_wikidata_time(self):
        self.assertEqual(
            wikidata_json.format_wikidata_time('+2020-00-00T00:00:00Z', 9),
            ('2020', None))
        self.assertEqual(
            wikidata_json.format_wikidata_time('+2020-07-00T00:00:00Z', 10),
            ('2020-07', None))
        self.assertEqual(
            wikidata_json.format_wikidata_time('+2020-07-01T00:00:00Z', 11),
            ('2020-07-01', None))
        self.assertEqual(
            wikidata_json.format_wikidata_time('+0200-01-01T00:00:00Z', 9),
            (None, 'pre_1000_date'))
        self.assertEqual(
            wikidata_json.format_wikidata_time('-0109-01-01T00:00:00Z', 9),
            (None, 'bce_date'))
        self.assertEqual(
            wikidata_json.format_wikidata_time('+2020-02-30T00:00:00Z', 11),
            (None, 'invalid_day'))
        self.assertEqual(
            wikidata_json.format_wikidata_time('+2021-02-29T00:00:00Z', 11),
            (None, 'invalid_day'))
        self.assertEqual(
            wikidata_json.format_wikidata_time('+2020-02-29T00:00:00Z', 11),
            ('2020-02-29', None))

    def test_extract_claim_statements_preserves_qualifiers_and_rank(self):
        claims = {
            'P1082': [{
                'id': 'Q1$stmt1',
                'rank': 'preferred',
                'mainsnak': {
                    'snaktype': 'value',
                    'datatype': 'quantity',
                    'datavalue': {
                        'type': 'quantity',
                        'value': {
                            'amount': '+12345',
                            'unit': '1'
                        },
                    },
                },
                'qualifiers': {
                    'P585': [{
                        'snaktype': 'value',
                        'datavalue': {
                            'type': 'time',
                            'value': {
                                'time': '+2024-01-01T00:00:00Z',
                                'precision': 9
                            },
                        },
                    }],
                    'P459': [{
                        'snaktype': 'value',
                        'datavalue': {
                            'type': 'wikibase-entityid',
                            'value': {
                                'id': 'Q39825'
                            },
                        },
                    }],
                },
            }]
        }
        stmts = wikidata_json.extract_claim_statements(claims, 'P1082')
        self.assertEqual(len(stmts), 1)
        self.assertEqual(stmts[0]['rank'], 'preferred')
        self.assertEqual(stmts[0]['value'], {'amount': '+12345', 'unit': '1'})
        self.assertEqual(stmts[0]['qualifiers']['P459'], ['Q39825'])
        self.assertEqual(stmts[0]['qualifiers']['P585'][0]['precision'], 9)


class ConfigLoaderTest(unittest.TestCase):

    def test_compute_config_hash_deterministic(self):
        with tempfile.TemporaryDirectory() as tmp:
            pt = os.path.join(tmp, 'place_types.json')
            ep = os.path.join(tmp, 'extract_properties.json')
            with open(pt, 'w', encoding='utf-8') as f:
                json.dump(
                    {
                        'base_types': {
                            'Q6256': 'Country'
                        },
                        'excluded_types': {}
                    }, f)
            with open(ep, 'w', encoding='utf-8') as f:
                json.dump(
                    {
                        'core_properties': {
                            'P31': 'instanceOf'
                        },
                        'external_id_properties': {
                            'P1566': {
                                'dc_name': 'geoNamesId'
                            }
                        },
                        'stat_properties': {
                            'P1082': {
                                'dc_name': 'Count_Person'
                            }
                        },
                        'rejected_properties': {
                            'P2002': {
                                'reason': 'Y'
                            }
                        },
                    }, f)
            h1 = config_loader.compute_config_hash(pt, ep)
            h2 = config_loader.compute_config_hash(pt, ep)
            self.assertEqual(h1, h2)
            allowed, rejected = config_loader.get_allowed_and_rejected_props(
                config_loader.load_extract_properties(ep))
            self.assertEqual(allowed, {'P31', 'P1566', 'P1082'})
            self.assertEqual(rejected, {'P2002'})

    def test_resolve_gcs_base_path_and_write_csv_atomic(self):
        with tempfile.TemporaryDirectory() as tmp:
            old_env = os.environ.get('WIKIDATA_GCS_BASE_PATH')
            try:
                os.environ.pop('WIKIDATA_GCS_BASE_PATH', None)
                self.assertEqual(
                    gcs_cache.resolve_gcs_base_path(''),
                    gcs_cache.DEFAULT_GCS_BASE_PATH,
                )
                self.assertEqual(
                    gcs_cache.resolve_gcs_base_path('gs://flag-bucket/wd'),
                    'gs://flag-bucket/wd',
                )
                os.environ['WIKIDATA_GCS_BASE_PATH'] = 'gs://env-bucket/wd'
                self.assertEqual(
                    gcs_cache.resolve_gcs_base_path('gs://flag-bucket/wd'),
                    'gs://env-bucket/wd',
                )
            finally:
                if old_env is None:
                    os.environ.pop('WIKIDATA_GCS_BASE_PATH', None)
                else:
                    os.environ['WIKIDATA_GCS_BASE_PATH'] = old_env

            out_csv = os.path.join(tmp, 'sub', 'atomic.csv')
            gcs_cache.write_csv_atomic(out_csv, ['k', 'v'], [['a', '1']])
            with open(out_csv, 'r', encoding='utf-8') as f:
                self.assertEqual(f.read().splitlines(), ['k,v', 'a,1'])


if __name__ == '__main__':
    unittest.main()
