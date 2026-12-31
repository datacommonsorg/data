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
"""Unit tests for Stage 2A place reconciliation and MCF emission."""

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

from scripts.wikidata.places import emit_place_mcfs
from scripts.wikidata.places import reconcile_places

_PLACE_TYPES_JSON = os.path.join(_REPO_ROOT, 'scripts', 'wikidata', 'extract',
                                 'place_types.json')
_EXTRACT_PROPS_JSON = os.path.join(_REPO_ROOT, 'scripts', 'wikidata', 'extract',
                                   'extract_properties.json')


class PlacesPipelineTest(unittest.TestCase):

    def test_collision_precedence_and_french_nuts_tiebreaker(self):
        qid_to_dcids = {
            # rankedIDProps: geoId/ > wikidataId/
            'Q11342951': {'wikidataId/Q11342951', 'geoId/64060'},
            # rankedIDProps: country/ > nuts/ > wikidataId/
            'Q142': {'wikidataId/Q142', 'nuts/FR', 'country/FRA'},
            # 5 French NUTS same-prefix collisions from step1b_collisions.csv
            'Q12130': {'nuts/FR52', 'nuts/FRH'},
            'Q13947': {'nuts/FR24', 'nuts/FRB'},
            'Q14112': {'nuts/FR83', 'nuts/FRM'},
            'Q15104': {'nuts/FR82', 'nuts/FRL'},
            'Q16994': {'nuts/FR51', 'nuts/FRG'},
            # Self-match wikidataId tiebreaker
            'Q988104': {'wikidataId/Q139626', 'wikidataId/Q988104'},
        }
        q2d, collisions = reconcile_places.resolve_qid_collisions(qid_to_dcids,
                                                                  redirects={})
        self.assertEqual(q2d['Q11342951'], 'geoId/64060')
        self.assertEqual(q2d['Q142'], 'country/FRA')
        self.assertEqual(q2d['Q12130'], 'nuts/FRH')
        self.assertEqual(q2d['Q13947'], 'nuts/FRB')
        self.assertEqual(q2d['Q14112'], 'nuts/FRM')
        self.assertEqual(q2d['Q15104'], 'nuts/FRL')
        self.assertEqual(q2d['Q16994'], 'nuts/FRG')
        self.assertEqual(q2d['Q988104'], 'wikidataId/Q988104')
        self.assertEqual(len(collisions), 8)

    def test_reconcile_cycles_p131_filter_and_emit_mcfs(self):
        with tempfile.TemporaryDirectory() as tmp:
            snap_dir = os.path.join(tmp, 'snap')
            os.makedirs(snap_dir)
            snap_path = os.path.join(snap_dir, 'places_snapshot_00.jsonl.gz')

            records = [
                # Continent Q46 (Europe) -> Earth
                {
                    'qid': 'Q46',
                    'is_existing_dc': True,
                    'matched_base_types': ['Q5107'],
                    'label_en': 'Europe',
                    'aliases_en': ['Europa'],
                    'labels': {
                        'en': 'Europe',
                        'fr': 'Europe'
                    },
                    'claims': {},
                },
                # Country Q142 (France) with P36 capital, P625 valid Earth + invalid Mars, P297 ISO
                {
                    'qid': 'Q142',
                    'is_existing_dc': True,
                    'matched_base_types': ['Q6256'],
                    'label_en': 'French Republic',
                    'aliases_en': ['Republique francaise', '★☆', 'France'],
                    'labels': {
                        'en': 'France',
                        'fr': 'France',
                        'de': 'Frankreich'
                    },
                    'claims': {
                        'P30': [{
                            'id': 's1',
                            'rank': 'normal',
                            'snaktype': 'value',
                            'value': 'Q46'
                        }],
                        'P36': [{
                            'id': 's2',
                            'rank': 'normal',
                            'snaktype': 'value',
                            'value': 'Q90'
                        }],
                        'P625': [
                            {
                                'id': 's3',
                                'rank': 'preferred',
                                'snaktype': 'value',
                                'value': {
                                    'latitude': 47.0,
                                    'longitude': 2.0,
                                    'globe': 'Q111'
                                },
                            },
                            {
                                'id': 's4',
                                'rank': 'normal',
                                'snaktype': 'value',
                                'value': {
                                    'latitude': 46.2276,
                                    'longitude': 2.2137,
                                    'globe': 'Q2'
                                },
                            },
                        ],
                        'P297': [{
                            'id': 's5',
                            'rank': 'normal',
                            'snaktype': 'value',
                            'value': 'FR'
                        }],
                    },
                },
                # City Q90 (Paris) with end-dated P131 dropped -> falls back to P17 Q142
                {
                    'qid': 'Q90',
                    'is_existing_dc': False,
                    'matched_base_types': ['Q7930989'],
                    'label_en': 'Paris',
                    'aliases_en': ['City of Light'],
                    'labels': {
                        'en': 'Paris',
                        'ja': 'パリ'
                    },
                    'claims': {
                        'P131': [{
                            'id': 's6',
                            'rank': 'normal',
                            'snaktype': 'value',
                            'value': 'Q99999',
                            'qualifiers': {
                                'P582': [{
                                    'time': '+1968-01-01T00:00:00Z',
                                    'precision': 11
                                }]
                            },
                        }],
                        'P17': [{
                            'id': 's7',
                            'rank': 'normal',
                            'snaktype': 'value',
                            'value': 'Q142'
                        }],
                        'P1366': [{
                            'id': 's8',
                            'rank': 'normal',
                            'snaktype': 'value',
                            'value': 'Q142'
                        }],
                    },
                },
                # Cycle pair: Q500 <-> Q501
                {
                    'qid': 'Q500',
                    'is_existing_dc': False,
                    'matched_base_types': ['Q532'],
                    'label_en': 'CycleA',
                    'aliases_en': [],
                    'labels': {
                        'en': 'CycleA'
                    },
                    'claims': {
                        'P131': [{
                            'id': 's9',
                            'rank': 'normal',
                            'snaktype': 'value',
                            'value': 'Q501'
                        }],
                    },
                },
                {
                    'qid': 'Q501',
                    'is_existing_dc': False,
                    'matched_base_types': ['Q532'],
                    'label_en': 'CycleB',
                    'aliases_en': [],
                    'labels': {
                        'en': 'CycleB'
                    },
                    'claims': {
                        'P131': [{
                            'id': 's10',
                            'rank': 'normal',
                            'snaktype': 'value',
                            'value': 'Q500'
                        }],
                    },
                },
            ]
            with gzip.open(snap_path, 'wt', encoding='utf-8') as f:
                for r in records:
                    f.write(json.dumps(r) + '\n')

            existing_csv = os.path.join(tmp, 'existing_places.csv')
            with open(existing_csv, 'w', encoding='utf-8', newline='') as f:
                w = csv.writer(f)
                w.writerow([
                    'dcid', 'qid', 'existing_type_of', 'existing_name',
                    'existing_contained_in'
                ])
                w.writerow(['europe', 'Q46', 'Continent', 'Europe', 'Earth'])
                w.writerow(
                    ['country/FRA', 'Q142', 'Country', 'France', 'europe'])
                # Multi-QID DCID: country/FRA also holds Q14200
                w.writerow(
                    ['country/FRA', 'Q14200', 'Country', 'France', 'europe'])

            redirects_csv = os.path.join(tmp, 'redirects.csv')
            with open(redirects_csv, 'w', encoding='utf-8', newline='') as f:
                w = csv.writer(f)
                w.writerow(['q_old', 'q_new', 'status'])
                w.writerow(['Q9000', 'Q90', 'redirected'])

            rec_dir = os.path.join(tmp, 'reconcile_out')
            rec_res = reconcile_places.reconcile_places(
                snapshot_dir=snap_dir,
                existing_places_csv=existing_csv,
                place_types_json=_PLACE_TYPES_JSON,
                output_dir=rec_dir,
                redirects_csv=redirects_csv,
            )

            # Verify unique QID -> DCID
            with open(rec_res['qid_to_dcid_csv'], 'r', encoding='utf-8') as f:
                q_rows = list(csv.DictReader(f))
            qids_seen = [r['qid'] for r in q_rows]
            self.assertEqual(len(qids_seen), len(set(qids_seen)))

            # Verify cycle was broken and logged
            with open(rec_res['hierarchy_audit_csv'], 'r',
                      encoding='utf-8') as f:
                issues = {r['issue_type'] for r in csv.DictReader(f)}
            self.assertIn('cycle_broken', issues)
            self.assertIn('unreachable_earth', issues)

            # Emit MCFs
            mcf_dir = os.path.join(tmp, 'mcf_out')
            emit_res = emit_place_mcfs.emit_place_mcfs(
                reconciled_places_jsonl_gz=rec_res[
                    'reconciled_places_jsonl_gz'],
                extract_properties_json=_EXTRACT_PROPS_JSON,
                output_dir=mcf_dir,
            )

            with open(emit_res['geos_mcf'], 'r', encoding='utf-8') as f:
                geos_text = f.read()
            # Single name rule: existing_name "France" kept, new label "French Republic" -> alternateName
            self.assertIn('name: "France"', geos_text)
            self.assertIn('alternateName: "French Republic"', geos_text)
            # Non-ASCII punctuation-only alias stripped
            self.assertNotIn('★☆', geos_text)
            # Continent preserved
            self.assertIn('dcid:Continent', geos_text)
            # Earth coordinates selected (Mars Q111 skipped)
            self.assertIn('latitude: 46.2276', geos_text)
            self.assertNotIn('latitude: 47.0', geos_text)
            # sameAs from redirect & supersededBy from P1366
            self.assertIn('https://www.wikidata.org/entity/Q9000', geos_text)
            self.assertIn('supersededBy: dcid:country/FRA', geos_text)

            with open(emit_res['i18n_mcf'], 'r', encoding='utf-8') as f:
                i18n_text = f.read()
            self.assertIn('"Frankreich@de"', i18n_text)
            self.assertIn('"パリ@ja"', i18n_text)

            with open(emit_res['other_id_mcf'], 'r', encoding='utf-8') as f:
                other_text = f.read()
            self.assertIn('countryAlpha2Code: "FR"', other_text)

    def test_multi_qid_dcid_merge_preserves_claims_and_is_order_independent(
            self):
        rec_a = {
            'qid': 'Q100',
            'is_existing_dc': True,
            'matched_base_types': ['Q6256'],
            'label_en': '',
            'aliases_en': [],
            'labels': {
                'en': 'PlaceA'
            },
            'claims': {},
        }
        rec_b = {
            'qid': 'Q200',
            'is_existing_dc': True,
            'matched_base_types': ['Q6256'],
            'label_en': 'PlaceA',
            'aliases_en': [],
            'labels': {
                'fr': 'LieuA'
            },
            'claims': {
                'P625': [{
                    'id': 'c1',
                    'rank': 'normal',
                    'snaktype': 'value',
                    'value': {
                        'latitude': 48.85,
                        'longitude': 2.35,
                        'globe': 'Q2'
                    }
                }],
                'P297': [{
                    'id': 'c2',
                    'rank': 'normal',
                    'snaktype': 'value',
                    'value': 'AA'
                }],
            },
        }
        outputs = []
        for order in ([rec_a, rec_b], [rec_b, rec_a]):
            with tempfile.TemporaryDirectory() as tmp:
                snap_dir = os.path.join(tmp, 'snap')
                os.makedirs(snap_dir)
                with gzip.open(os.path.join(snap_dir,
                                            'places_snapshot_00.jsonl.gz'),
                               'wt',
                               encoding='utf-8') as f:
                    for r in order:
                        f.write(json.dumps(r) + '\n')
                existing_csv = os.path.join(tmp, 'existing_places.csv')
                with open(existing_csv, 'w', encoding='utf-8', newline='') as f:
                    w = csv.writer(f)
                    w.writerow([
                        'dcid', 'qid', 'existing_type_of', 'existing_name',
                        'existing_contained_in'
                    ])
                    w.writerow(
                        ['wikidataId/Q100', 'Q100', 'Country', '', 'Earth'])
                    w.writerow(
                        ['wikidataId/Q100', 'Q200', 'Country', '', 'Earth'])

                rec_res = reconcile_places.reconcile_places(
                    snapshot_dir=snap_dir,
                    existing_places_csv=existing_csv,
                    place_types_json=_PLACE_TYPES_JSON,
                    output_dir=os.path.join(tmp, 'rec'),
                )
                mcf_res = emit_place_mcfs.emit_place_mcfs(
                    reconciled_places_jsonl_gz=rec_res[
                        'reconciled_places_jsonl_gz'],
                    extract_properties_json=_EXTRACT_PROPS_JSON,
                    output_dir=os.path.join(tmp, 'mcf'),
                )
                with open(mcf_res['geos_mcf'], 'r', encoding='utf-8') as f:
                    geos = f.read()
                with open(mcf_res['other_id_mcf'], 'r', encoding='utf-8') as f:
                    other = f.read()
                outputs.append((geos, other))

        self.assertEqual(outputs[0][0], outputs[1][0])
        self.assertEqual(outputs[0][1], outputs[1][1])
        self.assertIn('name: "PlaceA"', outputs[0][0])
        self.assertIn('latitude: 48.85', outputs[0][0])
        self.assertIn('countryAlpha2Code: "AA"', outputs[0][1])

    def test_redirect_convergence_applies_ranked_id_props_and_logs_collision(
            self):
        qid_to_dcids = {
            'Q100': {'wikidataId/Q100'},
            'Q200': {'country/XYZ'},
            'Q300': {'nuts/FR52'},
            'Q400': {'nuts/FRH'},
        }
        redirects = {
            'Q100': 'Q999',
            'Q200': 'Q999',
            'Q300': 'Q888',
            'Q400': 'Q888',
        }
        q2d, collisions = reconcile_places.resolve_qid_collisions(
            qid_to_dcids, redirects)
        self.assertEqual(q2d['Q999'], 'country/XYZ')
        self.assertEqual(q2d['Q888'], 'nuts/FRH')
        by_qid = {c[0]: c for c in collisions}
        self.assertIn('Q999', by_qid)
        self.assertEqual(by_qid['Q999'][1], 'country/XYZ')
        self.assertEqual(by_qid['Q999'][2], 'wikidataId/Q100')
        self.assertIn('Q888', by_qid)
        self.assertEqual(by_qid['Q888'][1], 'nuts/FRH')
        self.assertEqual(by_qid['Q888'][2], 'nuts/FR52')

    def test_emit_place_mcfs_resolves_typeof_hierarchy_across_all_three_mcfs(
            self):
        with tempfile.TemporaryDirectory() as tmp:
            rec_path = os.path.join(tmp, 'reconciled_places.jsonl.gz')
            records = [
                # 1. Existing place -> preserves existing_type_of (Country)
                {
                    'dcid': 'country/FRA',
                    'qids': ['Q142'],
                    'existing_type_of': ['Country'],
                    'matched_dc_types': ['AdministrativeArea'],
                    'existing_name': 'France',
                    'label_en': 'France',
                    'labels': {
                        'en': 'France',
                        'fr': 'France'
                    },
                    'claims': {
                        'P297': [{
                            'rank': 'normal',
                            'value': 'FR'
                        }]
                    },
                },
                # 2. Net-new place -> uses matched_dc_types (City)
                {
                    'dcid': 'wikidataId/Q90',
                    'qids': ['Q90'],
                    'existing_type_of': [],
                    'matched_dc_types': ['City'],
                    'existing_name': '',
                    'label_en': 'Paris',
                    'labels': {
                        'en': 'Paris',
                        'ja': 'パリ'
                    },
                    'claims': {
                        'P1566': [{
                            'rank': 'normal',
                            'value': '2988507'
                        }]
                    },
                },
                # 3. Fallback place -> neither existing nor matched -> dcid:Place
                {
                    'dcid': 'wikidataId/Q999',
                    'qids': ['Q999'],
                    'existing_type_of': [],
                    'matched_dc_types': [],
                    'existing_name': '',
                    'label_en': 'Mystery Place',
                    'labels': {
                        'en': 'Mystery Place'
                    },
                    'claims': {
                        'P1566': [{
                            'rank': 'normal',
                            'value': '9999999'
                        }]
                    },
                },
            ]
            with gzip.open(rec_path, 'wt', encoding='utf-8') as f:
                for r in records:
                    f.write(json.dumps(r) + '\n')

            out_dir = os.path.join(tmp, 'mcf_out')
            res = emit_place_mcfs.emit_place_mcfs(
                reconciled_places_jsonl_gz=rec_path,
                extract_properties_json=_EXTRACT_PROPS_JSON,
                output_dir=out_dir,
            )

            for key in ('geos_mcf', 'i18n_mcf', 'other_id_mcf'):
                with open(res[key], 'r', encoding='utf-8') as f:
                    text = f.read()
                self.assertIn('Node: dcid:country/FRA\ntypeOf: dcid:Country\n',
                              text,
                              msg=f'Failed Country typeOf in {key}')
                self.assertIn('Node: dcid:wikidataId/Q90\ntypeOf: dcid:City\n',
                              text,
                              msg=f'Failed City typeOf in {key}')
                self.assertIn(
                    'Node: dcid:wikidataId/Q999\ntypeOf: dcid:Place\n',
                    text,
                    msg=f'Failed Place fallback typeOf in {key}')

    def test_break_cycles_treats_country_and_continent_as_root_anchors(self):
        parent_graph = {
            'country/USA': [],
            'geoId/06': ['country/USA'],
            'geoId/06085': ['geoId/06'],
            'wikidataId/Q_ORPHAN': ['wikidataId/Q_MISSING'],
        }
        cleaned, audit = reconcile_places.break_cycles_and_check_earth(
            parent_graph)
        self.assertEqual(cleaned['geoId/06085'], ['geoId/06'])
        unreachable = {
            dcid for dcid, issue, _ in audit if issue == 'unreachable_earth'
        }
        self.assertNotIn('country/USA', unreachable)
        self.assertNotIn('geoId/06', unreachable)
        self.assertNotIn('geoId/06085', unreachable)
        self.assertIn('wikidataId/Q_ORPHAN', unreachable)

    def test_emit_place_mcfs_sharding_preserves_all_nodes_without_splitting(
            self):
        with tempfile.TemporaryDirectory() as tmp:
            rec_path = os.path.join(tmp, 'reconciled_places.jsonl.gz')
            records = []
            for idx in range(1, 13):
                records.append({
                    'dcid': f'wikidataId/Q{idx}',
                    'qids': [f'Q{idx}'],
                    'existing_type_of': [],
                    'matched_dc_types': ['City'],
                    'existing_name': '',
                    'label_en': f'Place {idx}',
                    'aliases_en': [f'Alias {idx}'],
                    'labels': {
                        'en': f'Place {idx}',
                        'fr': f'Lieu {idx}',
                    },
                    'claims': {
                        'P625': [{
                            'rank': 'normal',
                            'snaktype': 'value',
                            'value': {
                                'latitude': 10.0 + idx * 0.1,
                                'longitude': 20.0 + idx * 0.1,
                                'globe': 'Q2',
                            },
                        }],
                        'P1566': [{
                            'rank': 'normal',
                            'value': str(100000 + idx),
                        }],
                    },
                })
            with gzip.open(rec_path, 'wt', encoding='utf-8') as f:
                for r in records:
                    f.write(json.dumps(r) + '\n')

            out_dir = os.path.join(tmp, 'mcf_sharded')
            res = emit_place_mcfs.emit_place_mcfs(
                reconciled_places_jsonl_gz=rec_path,
                extract_properties_json=_EXTRACT_PROPS_JSON,
                output_dir=out_dir,
                records_per_shard=4,
            )

            expected_dcids = {f'dcid:wikidataId/Q{idx}' for idx in range(1, 13)}
            for shards_key, expected_props in (
                ('geos_mcf_shards', ('Node:', 'typeOf:', 'name:', 'wikidataId:',
                                     'latitude:', 'longitude:')),
                ('i18n_mcf_shards', ('Node:', 'typeOf:', 'nameWithLanguage:')),
                ('other_id_mcf_shards', ('Node:', 'typeOf:', 'geoNamesId:')),
            ):
                shards = res[shards_key]
                self.assertEqual(len(shards),
                                 3,
                                 msg=f'Unexpected shards for {shards_key}')
                seen_dcids = set()
                for shard_path in shards:
                    with open(shard_path, 'r', encoding='utf-8') as f:
                        content = f.read().strip()
                    if not content:
                        continue
                    blocks = [
                        b.strip() for b in content.split('\n\n') if b.strip()
                    ]
                    for block in blocks:
                        lines = [
                            ln.strip()
                            for ln in block.splitlines()
                            if ln.strip()
                        ]
                        # Every block must be a complete MCF node starting with Node:
                        self.assertTrue(
                            lines[0].startswith('Node: '),
                            msg=
                            f'Split/malformed block in {shard_path}: {block}',
                        )
                        node_dcid = lines[0].split(':', 1)[1].strip()
                        self.assertNotIn(node_dcid, seen_dcids)
                        seen_dcids.add(node_dcid)
                        for prop in expected_props:
                            self.assertTrue(
                                any(ln.startswith(prop) for ln in lines),
                                msg=
                                f'Missing {prop} in {shard_path} block: {block}',
                            )
                self.assertEqual(seen_dcids, expected_dcids)


if __name__ == '__main__':
    unittest.main()
