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
"""Unit tests for scripts/wikidata/extract pipeline."""

import bz2
import csv
import gzip
import hashlib
import io
import json
import os
import tempfile
import unittest
from unittest import mock

from scripts.wikidata.extract import compile_property_list
from scripts.wikidata.extract import download_dump
from scripts.wikidata.extract import export_dc_baseline
from scripts.wikidata.extract import extract_places
from scripts.wikidata.extract import fetch_redirects


class CompilePropertyListTest(unittest.TestCase):

    def test_keeps_allowlist_and_carries_filter_y_denylist(self):
        with tempfile.TemporaryDirectory() as tmp:
            curated = os.path.join(tmp, 'curated_ids.csv')
            with open(curated, 'w', encoding='utf-8', newline='') as f:
                w = csv.writer(f)
                w.writerow([
                    'id_space', 'name', 'num_ids', 'generated_id',
                    'filter (reason)', 'new_name'
                ])
                w.writerow([
                    'https://www.wikidata.org/wiki/Property:P442',
                    'China admin code', '742627',
                    'chinaAdministrativeDivisionCode', '', ''
                ])
                w.writerow([
                    'https://www.wikidata.org/wiki/Property:P2002',
                    'Twitter username', '3603', 'twitterUsername',
                    'Y (not useful)', ''
                ])
                # Canonical P605 must stay in allowlist even if filter=Y in curated_ids.csv
                w.writerow([
                    'https://www.wikidata.org/wiki/Property:P605', 'NUTS code',
                    '1557', 'nutsCode', 'Y (we already have these)', ''
                ])

            cfg, cands = compile_property_list.compile_property_config(
                curated_ids_csv=curated,
                sparql_props={
                    'P99999': {
                        'label': 'New Country Stat ID',
                        'datatype': 'external-id'
                    },
                    'P2002': {
                        'label': 'Twitter username',
                        'datatype': 'external-id'
                    },
                },
            )
            self.assertIn('P442', cfg['external_id_properties'])
            self.assertIn('P605', cfg['external_id_properties'])
            self.assertIn('P2002', cfg['rejected_properties'])
            self.assertNotIn('P605', cfg['rejected_properties'])
            self.assertEqual(list(cands.keys()), ['P99999'])


class DownloadDumpTest(unittest.TestCase):

    def test_download_with_sha1_and_cache_hit(self):
        payload = b'[\n{"id":"Q1","type":"item"}\n]\n'
        sha1_hex = hashlib.sha1(payload).hexdigest()

        class FakeResp:

            def __init__(self, status=200, url='', headers=None, content=b''):
                self.status_code = status
                self.url = url
                self.headers = headers or {}
                self._content = content
                self.text = content.decode('utf-8', errors='ignore')

            def raise_for_status(self):
                if self.status_code >= 400:
                    raise RuntimeError(f'HTTP {self.status_code}')

            def iter_content(self, chunk_size=1024):
                yield self._content

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        fake_session = mock.MagicMock()
        dated_url = 'https://dumps.wikimedia.org/wikidatawiki/entities/20261207/wikidata-20261207-all.json.bz2'
        index_html = (b'<html><body>'
                      b'<a href="20261207/">20261207/</a>'
                      b'<a href="20261209/">20261209/</a>'
                      b'</body></html>')
        sha1sums_20261209 = b'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa  wikidata-20261209-lexemes.json.bz2\n'
        sha1sums_20261207 = (
            f'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb  wikidata-20261207-lexemes.json.bz2\n'
            f'{sha1_hex}  wikidata-20261207-all.json.bz2\n').encode()
        payload_gets = []

        def _fake_get(url, **kwargs):
            if url.endswith('/entities/'):
                return FakeResp(200, url=url, content=index_html)
            if url.endswith('wikidata-20261209-sha1sums.txt'):
                return FakeResp(200, url=url, content=sha1sums_20261209)
            if url.endswith('wikidata-20261207-sha1sums.txt'):
                return FakeResp(200, url=url, content=sha1sums_20261207)
            if url == dated_url:
                payload_gets.append(url)
                return FakeResp(200, url=url, content=payload)
            return FakeResp(404, url=url)

        fake_session.head.return_value = FakeResp(
            200,
            url=dated_url,
            headers={
                'ETag': '"etag-v1"',
                'Last-Modified': 'Mon, 07 Dec 2026 00:00:00 GMT',
                'Content-Length': str(len(payload)),
            },
        )
        fake_session.get.side_effect = _fake_get

        with tempfile.TemporaryDirectory() as tmp:
            meta1 = download_dump.run_download(gcs_base_path=tmp,
                                               session=fake_session)
            self.assertEqual(meta1['dump_version'], '20261207')
            self.assertEqual(meta1['sha1'], sha1_hex)
            self.assertEqual(meta1['source_url'], dated_url)
            self.assertTrue(os.path.exists(meta1['gcs_uri']))
            self.assertEqual(len(payload_gets), 1)

            # Second call hits cache and does not download payload again.
            meta2 = download_dump.run_download(gcs_base_path=tmp,
                                               session=fake_session)
            self.assertEqual(meta2['sha1'], sha1_hex)
            self.assertEqual(len(payload_gets), 1)

    def test_download_fails_when_sha1_checksum_missing(self):

        class FakeResp:

            def __init__(self, status=200, url='', headers=None, content=b''):
                self.status_code = status
                self.url = url
                self.headers = headers or {}
                self.text = content.decode('utf-8', errors='ignore')

            def raise_for_status(self):
                if self.status_code >= 400:
                    raise RuntimeError(f'HTTP {self.status_code}')

        fake_session = mock.MagicMock()
        fake_session.get.side_effect = lambda url, **kw: (
            FakeResp(200, url, content=b'<a href="20261207/">20261207/</a>')
            if url.endswith('/entities/') else FakeResp(404, url))
        with self.assertRaisesRegex(RuntimeError, 'SHA1'):
            download_dump.resolve_immutable_dump_info(fake_session)


class ExtractPlacesTest(unittest.TestCase):

    def _make_item(self, qid, p31_list, extra_claims=None, label_en='Place'):
        claims = {
            'P31': [{
                'id': f'{qid}$p31',
                'rank': 'normal',
                'mainsnak': {
                    'snaktype': 'value',
                    'datatype': 'wikibase-item',
                    'datavalue': {
                        'type': 'wikibase-entityid',
                        'value': {
                            'id': t
                        }
                    },
                },
            } for t in p31_list]
        }
        if extra_claims:
            claims.update(extra_claims)
        return {
            'id': qid,
            'type': 'item',
            'labels': {
                'en': {
                    'value': label_en
                },
                'fr': {
                    'value': f'{label_en}_fr'
                }
            },
            'claims': claims,
        }

    def test_option_ac_selection_stratified_audit_and_cache_skip(self):
        with tempfile.TemporaryDirectory() as tmp:
            pt_path = os.path.join(tmp, 'place_types.json')
            ep_path = os.path.join(tmp, 'extract_properties.json')
            sub_path = os.path.join(tmp, 'resolved_subtypes.json')
            existing_csv = os.path.join(tmp, 'existing_places.csv')
            dump_path = os.path.join(tmp, 'wikidata-20261207-all.json.bz2')
            out_dir = os.path.join(tmp, 'snap')

            with open(pt_path, 'w', encoding='utf-8') as f:
                json.dump(
                    {
                        'base_types': {
                            'Q7930989': 'City'
                        },
                        'excluded_types': {
                            'Q473972': 'Protected Area'
                        },
                    }, f)
            with open(ep_path, 'w', encoding='utf-8') as f:
                json.dump(
                    {
                        'core_properties': {
                            'P31': {
                                'dc_name': 'typeOf'
                            },
                            'P17': {
                                'dc_name': 'country'
                            }
                        },
                        'external_id_properties': {},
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
            with open(sub_path, 'w', encoding='utf-8') as f:
                json.dump({'Q7930989': ['Q7930989']}, f)
            with open(existing_csv, 'w', encoding='utf-8', newline='') as f:
                w = csv.writer(f)
                w.writerow(['dcid', 'qid'])
                w.writerow(['geoId/01001',
                            'Q100'])  # Existing DC place with unmapped P31

            country_claim = {
                'P17': [{
                    'id': 'c1',
                    'rank': 'normal',
                    'mainsnak': {
                        'snaktype': 'value',
                        'datatype': 'wikibase-item',
                        'datavalue': {
                            'type': 'wikibase-entityid',
                            'value': {
                                'id': 'Q191'
                            }
                        },
                    },
                }],
                'P88888': [{
                    'id': 'r1',
                    'rank': 'normal',
                    'mainsnak': {
                        'snaktype': 'value',
                        'datatype': 'external-id',
                        'datavalue': {
                            'type': 'string',
                            'value': 'EST-1'
                        },
                    },
                }],
                'P2002': [{
                    'id': 'rej',
                    'rank': 'normal',
                    'mainsnak': {
                        'snaktype': 'value',
                        'datatype': 'external-id',
                        'datavalue': {
                            'type': 'string',
                            'value': '@tw'
                        },
                    },
                }],
            }
            entities = [
                # Existing DC place whose P31 migrated to Q23442 (island) -> still kept!
                self._make_item('Q100', ['Q23442'], extra_claims=country_claim),
                # Net-new city in Q191 -> kept, triggers country-stratified audit for P88888
                self._make_item('Q200', ['Q7930989'],
                                extra_claims=country_claim),
                # Protected area -> excluded
                self._make_item('Q300', ['Q7930989', 'Q473972']),
                # Random non-place -> skipped
                self._make_item('Q400', ['Q5']),
            ]
            with bz2.open(dump_path, 'wt', encoding='utf-8') as f:
                f.write('[\n')
                for idx, ent in enumerate(entities):
                    comma = ',' if idx < len(entities) - 1 else ''
                    f.write(json.dumps(ent) + comma + '\n')
                f.write(']\n')

            meta = extract_places.run_extract(
                dump_path=dump_path,
                dump_version='20261207',
                gcs_base_path=tmp,
                existing_places_csv=existing_csv,
                place_types_path=pt_path,
                extract_properties_path=ep_path,
                output_local_dir=out_dir,
                num_shards=2,
                resolved_subtypes_json=sub_path,
                min_global_audit=500,
                min_stratified_count=2,
            )
            self.assertEqual(meta['matched_existing'], 1)
            self.assertEqual(meta['matched_new'], 1)
            self.assertEqual(meta['total_matched'], 2)

            # Verify missing_types_audit.csv caught Q23442 (island).
            with open(os.path.join(out_dir, 'missing_types_audit.csv'),
                      encoding='utf-8') as f:
                mt_rows = list(csv.DictReader(f))
            self.assertEqual(mt_rows[0]['p31_qid'], 'Q23442')

            # Verify 4-signal property_audit.csv caught P88888 via country coverage
            # (even though global_count=2 < 500) and excluded denylisted P2002.
            with open(os.path.join(out_dir, 'property_audit.csv'),
                      encoding='utf-8') as f:
                pa_rows = list(csv.DictReader(f))
            self.assertEqual(len(pa_rows), 1)
            self.assertEqual(pa_rows[0]['property_id'], 'P88888')
            self.assertIn('country', pa_rows[0]['trigger_reasons'])

            # Verify sharded snapshot contains both Q100 and Q200.
            qids_out = set()
            for s in range(2):
                with gzip.open(os.path.join(
                        out_dir, f'places_snapshot_{s:02d}.jsonl.gz'),
                               'rt',
                               encoding='utf-8') as f:
                    for line in f:
                        qids_out.add(json.loads(line)['qid'])
            self.assertEqual(qids_out, {'Q100', 'Q200'})

            # Second run with same config hits cache immediately.
            meta2 = extract_places.run_extract(
                dump_path='nonexistent.bz2',
                dump_version='20261207',
                gcs_base_path=tmp,
                existing_places_csv=existing_csv,
                place_types_path=pt_path,
                extract_properties_path=ep_path,
                output_local_dir=out_dir,
                num_shards=2,
                resolved_subtypes_json=sub_path,
            )
            self.assertEqual(meta2['total_matched'], 2)

            # Parallel single-stream extraction (num_workers=2) matches single-process.
            par_dir = os.path.join(tmp, 'snap_par')
            meta_par = extract_places.run_extract(
                dump_path=dump_path,
                dump_version='20261207',
                gcs_base_path=tmp,
                existing_places_csv=existing_csv,
                place_types_path=pt_path,
                extract_properties_path=ep_path,
                output_local_dir=par_dir,
                num_shards=2,
                num_workers=2,
                batch_lines=2,
                resolved_subtypes_json=sub_path,
                force_extract=True,
                min_global_audit=500,
                min_stratified_count=2,
            )
            self.assertEqual(meta_par['total_matched'], 2)
            self.assertEqual(meta_par['matched_existing'], 1)
            self.assertEqual(meta_par['matched_new'], 1)

            # Parallel multi-part directory extraction (Mode A) matches single-process.
            parts_dir = os.path.join(tmp, 'parts_in')
            os.makedirs(parts_dir)
            for idx, ent in enumerate(entities):
                p_file = os.path.join(parts_dir, f'part_{idx:02d}.jsonl.gz')
                with gzip.open(p_file, 'wt', encoding='utf-8') as pf:
                    pf.write(json.dumps(ent) + '\n')
            par_parts_dir = os.path.join(tmp, 'snap_par_parts')
            meta_parts = extract_places.run_extract(
                dump_path=parts_dir,
                dump_version='20261207',
                gcs_base_path=tmp,
                existing_places_csv=existing_csv,
                place_types_path=pt_path,
                extract_properties_path=ep_path,
                output_local_dir=par_parts_dir,
                num_shards=2,
                num_workers=2,
                resolved_subtypes_json=sub_path,
                force_extract=True,
                min_global_audit=500,
                min_stratified_count=2,
            )
            self.assertEqual(meta_parts['total_matched'], 2)
            self.assertEqual(meta_parts['total_scanned'], 4)


class ParallelDownloadTest(unittest.TestCase):

    def test_parallel_range_download_assembles_and_verifies_sha1(self):
        payload = b'0123456789abcdef' * 4  # 64 bytes
        expected_sha1 = hashlib.sha1(payload).hexdigest()

        class _FakeRangeSession:

            def get(self, url, headers=None, stream=True, timeout=None):
                del url, stream, timeout
                rng = headers['Range'].replace('bytes=', '')
                start_s, end_s = rng.split('-')
                chunk = payload[int(start_s):int(end_s) + 1]
                resp = mock.MagicMock()
                resp.status_code = 206
                resp.headers = {}
                resp.iter_content.return_value = [chunk]
                resp.__enter__.return_value = resp
                resp.__exit__.return_value = False
                return resp

        with tempfile.TemporaryDirectory() as tmp:
            out_path = os.path.join(tmp, 'assembled.bz2')
            parts_dir = os.path.join(tmp, 'parts')
            with open(out_path, 'wb') as out_f:
                stats = download_dump.download_dump_parallel(
                    urls=[
                        'https://mirror1/dump.bz2', 'https://mirror2/dump.bz2'
                    ],
                    out_stream=out_f,
                    total_bytes=len(payload),
                    parts_dir=parts_dir,
                    etag='"e1"',
                    part_size_bytes=16,
                    num_workers=2,
                    session_factory=_FakeRangeSession,
                )
            self.assertEqual(stats['bytes_written'], len(payload))
            self.assertEqual(stats['sha1'], expected_sha1)
            self.assertEqual(stats['num_parts'], 4)
            with open(out_path, 'rb') as f:
                self.assertEqual(f.read(), payload)

    def test_single_worker_max_bytes_retry_after_http_date_and_mirror_412(self):
        self.assertEqual(download_dump._parse_retry_after('15'), 15)
        self.assertGreaterEqual(
            download_dump._parse_retry_after('Wed, 09 Dec 2026 18:15:00 GMT'),
            0)
        self.assertEqual(download_dump._parse_retry_after('invalid'), 0)

        payload = b'0123456789abcdef' * 4
        primary = 'https://dumps.wikimedia.org/wikidatawiki/entities/wikidata-20261207-all.json.bz2'
        mirror = 'https://mirror.example.org/wikidata-20261207-all.json.bz2'

        class _FakeResp:

            def __init__(self,
                         status_code,
                         url=primary,
                         headers=None,
                         content=b''):
                self.status_code = status_code
                self.url = url
                self.headers = headers or {}
                self._content = content
                self.text = content.decode('utf-8', errors='ignore')

            def raise_for_status(self):
                if self.status_code >= 400:
                    raise RuntimeError(f'HTTP {self.status_code}')

            def iter_content(self, chunk_size=1024):
                yield self._content

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        sha1_hex = hashlib.sha1(payload).hexdigest()

        class _FakeSession:

            def head(self, url, **kwargs):
                if url == mirror:
                    return _FakeResp(200, url,
                                     {'Content-Length': str(len(payload))})
                return _FakeResp(200, url, {
                    'Content-Length': str(len(payload)),
                    'ETag': '"e1"'
                })

            def get(self, url, headers=None, **kwargs):
                if url.endswith('/entities/'):
                    return _FakeResp(
                        200, url, content=b'<a href="20261207/">20261207/</a>')
                if url.endswith('wikidata-20261207-sha1sums.txt'):
                    return _FakeResp(
                        200,
                        url,
                        content=f'{sha1_hex}  wikidata-20261207-all.json.bz2\n'.
                        encode())
                if url == mirror and (headers or {}).get('If-Match') == '"e1"':
                    return _FakeResp(412, url)
                rng = (headers or {}).get('Range', '').replace('bytes=', '')
                if rng:
                    s_str, e_str = rng.split('-')
                    s = int(s_str)
                    e = int(e_str) if e_str else len(payload) - 1
                    return _FakeResp(206, url, content=payload[s:e + 1])
                return _FakeResp(200, url, content=payload)

        with tempfile.TemporaryDirectory() as tmp:
            meta = download_dump.run_download(
                gcs_base_path=tmp,
                num_workers=1,
                max_bytes=16,
                session=_FakeSession(),
            )
            self.assertEqual(meta['byte_size'], 16)

            valid = download_dump.verify_matching_mirrors(
                primary, [mirror],
                expected_bytes=len(payload),
                expected_etag='"e1"',
                session=_FakeSession())
            self.assertIn(mirror, valid)
            _, _, written = download_dump._download_single_part(
                part_idx=1,
                start_byte=8,
                end_byte=15,
                candidate_urls=valid,
                part_path=os.path.join(tmp, 'p1.bz2part'),
                etag='"e1"',
                session_factory=_FakeSession,
            )
            self.assertEqual(written, 8)

    def test_oversized_part_tmp_file_discarded_and_redownloaded(self):
        with tempfile.TemporaryDirectory() as tmp:
            part_path = os.path.join(tmp, 'part_00000.bz2part')
            tmp_path = f'{part_path}.tmp'
            # Pre-seed a corrupt oversized .tmp file (stale from an aborted run).
            with open(tmp_path, 'wb') as f:
                f.write(b'Z' * 25)

            calls = {'n': 0}

            class _Resp:

                def __init__(self, data):
                    self.status_code = 206
                    self.headers = {}
                    self._data = data

                def iter_content(self, chunk_size=1024):
                    del chunk_size
                    yield self._data

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

            class _Sess:

                def get(self, url, headers=None, stream=True, timeout=None):
                    del url, headers, stream, timeout
                    calls['n'] += 1
                    if calls['n'] == 1:
                        return _Resp(b'X' * 15)
                    return _Resp(b'0123456789')

            with mock.patch.object(download_dump.time, 'sleep'):
                _, out_path, written = download_dump._download_single_part(
                    part_idx=0,
                    start_byte=0,
                    end_byte=9,
                    candidate_urls=['https://example.org/dump.bz2'],
                    part_path=part_path,
                    session_factory=_Sess,
                )
            self.assertEqual(written, 10)
            self.assertEqual(os.path.getsize(out_path), 10)
            with open(out_path, 'rb') as f:
                self.assertEqual(f.read(), b'0123456789')

    def test_extract_auto_discovers_latest_dump_when_omitted(self):
        with tempfile.TemporaryDirectory() as tmp:
            existing_csv = os.path.join(tmp, 'existing.csv')
            with open(existing_csv, 'w', encoding='utf-8', newline='') as f:
                csv.writer(f).writerow(['dcid', 'qid'])
            subtypes_json = os.path.join(tmp, 'subtypes.json')
            with open(subtypes_json, 'w', encoding='utf-8') as f:
                json.dump({}, f)
            script_dir = os.path.dirname(os.path.abspath(__file__))
            pt_path = os.path.join(script_dir, 'place_types.json')
            ep_path = os.path.join(script_dir, 'extract_properties.json')

            # Without any committed dump, raises FileNotFoundError cleanly.
            with self.assertRaises(FileNotFoundError):
                extract_places.run_extract(
                    dump_path='',
                    dump_version='',
                    gcs_base_path=tmp,
                    existing_places_csv=existing_csv,
                    place_types_path=pt_path,
                    extract_properties_path=ep_path,
                    output_local_dir=os.path.join(tmp, 'snap_missing'),
                    num_shards=2,
                    num_workers=1,
                    resolved_subtypes_json=subtypes_json,
                )

            # With a committed dump under raw_dumps/<version>, auto-discovers it.
            dump_dir = os.path.join(tmp, 'raw_dumps', '20261207')
            os.makedirs(dump_dir)
            dump_file = os.path.join(dump_dir,
                                     'wikidata-20261207-all.json.jsonl')
            with open(dump_file, 'w', encoding='utf-8') as f:
                f.write('[\n]\n')
            with open(os.path.join(dump_dir, 'metadata.json'),
                      'w',
                      encoding='utf-8') as f:
                json.dump(
                    {
                        'status': 'COMMITTED',
                        'dump_version': '20261207',
                        'gcs_uri': dump_file,
                        'created_utc': '2026-12-09T00:00:00+00:00',
                    }, f)

            meta = extract_places.run_extract(
                dump_path='',
                dump_version='',
                gcs_base_path=tmp,
                existing_places_csv=existing_csv,
                place_types_path=pt_path,
                extract_properties_path=ep_path,
                output_local_dir=os.path.join(tmp, 'snap'),
                num_shards=2,
                num_workers=1,
                resolved_subtypes_json=subtypes_json,
            )
            self.assertEqual(meta['status'], 'COMMITTED')
            self.assertEqual(meta['dump_version'], '20261207')


class FetchRedirectsTest(unittest.TestCase):

    def test_fetch_redirects_handles_redirected_missing_and_active(self):
        fake_session = mock.MagicMock()
        fake_resp = mock.MagicMock()
        fake_resp.status_code = 200
        fake_resp.json.return_value = {
            'entities': {
                'Q999': {
                    'id': 'Q999',
                    'redirects': {
                        'from': 'Q10',
                        'to': 'Q999'
                    }
                },
                'Q20': {
                    'id': 'Q20',
                    'missing': ''
                },
                'Q30': {
                    'id': 'Q30'
                },
            }
        }
        fake_session.get.return_value = fake_resp

        with tempfile.TemporaryDirectory() as tmp:
            existing_csv = os.path.join(tmp, 'existing.csv')
            seen_txt = os.path.join(tmp, 'seen.txt')
            out_csv = os.path.join(tmp, 'redirects.csv')
            with open(existing_csv, 'w', encoding='utf-8', newline='') as f:
                w = csv.writer(f)
                w.writerow(['dcid', 'qid'])
                w.writerow(['geoId/1', 'Q10'])
                w.writerow(['geoId/2', 'Q20'])
                w.writerow(['geoId/3', 'Q30'])
                w.writerow(['geoId/4', 'Q40'])
            with open(seen_txt, 'w', encoding='utf-8') as f:
                f.write('Q40\n')

            counts = fetch_redirects.run_fetch_redirects(
                existing_places_csv=existing_csv,
                seen_qids_path=seen_txt,
                output_csv=out_csv,
                sleep_sec=0.0,
                session=fake_session,
            )
            self.assertEqual(counts, {
                'redirected': 1,
                'missing': 1,
                'active': 1
            })
            with open(out_csv, encoding='utf-8') as f:
                rows = {r['q_old']: r for r in csv.DictReader(f)}
            self.assertEqual(rows['Q10']['q_new'], 'Q999')
            self.assertEqual(rows['Q10']['status'], 'redirected')
            self.assertEqual(rows['Q20']['status'], 'missing')
            self.assertEqual(rows['Q30']['status'], 'active')

    def test_fetch_redirects_http_date_retry_after_and_atomic_write(self):
        fake_session = mock.MagicMock()
        resp_429 = mock.MagicMock()
        resp_429.status_code = 429
        resp_429.headers = {'Retry-After': 'Wed, 21 Oct 2015 07:28:00 GMT'}
        resp_ok = mock.MagicMock()
        resp_ok.status_code = 200
        resp_ok.json.return_value = {'entities': {'Q10': {'id': 'Q10'}}}
        fake_session.get.side_effect = [resp_429, resp_ok]

        with tempfile.TemporaryDirectory() as tmp:
            existing_csv = os.path.join(tmp, 'existing.csv')
            seen_txt = os.path.join(tmp, 'seen.txt')
            out_csv = os.path.join(tmp, 'redirects.csv')
            with open(existing_csv, 'w', encoding='utf-8', newline='') as f:
                w = csv.writer(f)
                w.writerow(['dcid', 'qid'])
                w.writerow(['geoId/1', 'Q10'])
            with open(seen_txt, 'w', encoding='utf-8') as f:
                f.write('')

            with mock.patch('time.sleep'):
                counts = fetch_redirects.run_fetch_redirects(
                    existing_places_csv=existing_csv,
                    seen_qids_path=seen_txt,
                    output_csv=out_csv,
                    sleep_sec=0.0,
                    session=fake_session,
                )
            self.assertEqual(counts['active'], 1)
            self.assertTrue(os.path.exists(out_csv))
            self.assertFalse(os.path.exists(f'{out_csv}.tmp'))


class HardeningEdgeCaseTest(unittest.TestCase):

    def test_multistream_bz2_allow_truncated_reads_all_streams(self):
        with tempfile.TemporaryDirectory() as tmp:
            bz_path = os.path.join(tmp, 'multi.json.bz2')
            stream1 = bz2.compress(b'[\n{"id":"Q1","type":"item"},\n')
            stream2 = bz2.compress(b'{"id":"Q2","type":"item"}\n]\n')
            # Append a truncated 3rd stream (header only) to simulate partial dump.
            stream3_trunc = bz2.compress(b'{"id":"Q3","type":"item"}\n')[:12]
            with open(bz_path, 'wb') as f:
                f.write(stream1 + stream2 + stream3_trunc)

            lines = list(
                extract_places._iter_entity_lines(bz_path,
                                                  allow_truncated_bz2=True))
            joined = '\n'.join(lines)
            self.assertIn('"id":"Q1"', joined)
            self.assertIn('"id":"Q2"', joined)

    def test_lbzip2_nonzero_exit_raises_and_early_exit_terminates(self):
        with tempfile.TemporaryDirectory() as tmp:
            bz_path = os.path.join(tmp, 'dummy.json.bz2')
            with open(bz_path, 'wb') as f:
                f.write(bz2.compress(b'{"id":"Q1"}\n'))

            # Non-zero exit on normal EOF raises RuntimeError.
            fake_proc = mock.MagicMock()
            fake_proc.stdout = mock.MagicMock()
            fake_proc.stdout.__iter__.return_value = iter(['{"id":"Q1"}\n'])
            fake_proc.stdout.closed = False
            fake_proc.returncode = 2
            with mock.patch('shutil.which', return_value='/usr/bin/lbzip2'), \
                    mock.patch('subprocess.Popen', return_value=fake_proc):
                with self.assertRaises(RuntimeError):
                    list(
                        extract_places._iter_entity_lines(
                            bz_path, allow_truncated_bz2=False))
                fake_proc.stdout.close.assert_called_once()

            # Early break terminates still-running subprocess.
            fake_proc2 = mock.MagicMock()
            fake_proc2.stdout = mock.MagicMock()
            fake_proc2.stdout.__iter__.return_value = iter(
                ['{"id":"Q1"}\n', '{"id":"Q2"}\n'])
            fake_proc2.stdout.closed = False
            fake_proc2.poll.return_value = None
            with mock.patch('shutil.which', return_value='/usr/bin/lbzip2'), \
                    mock.patch('subprocess.Popen', return_value=fake_proc2):
                gen = extract_places._iter_entity_lines(
                    bz_path, allow_truncated_bz2=False)
                first = next(gen)
                self.assertIn('Q1', first)
                gen.close()
                fake_proc2.terminate.assert_called_once()
                fake_proc2.stdout.close.assert_called_once()

    def test_p576_deprecated_and_novalue_not_excluded_and_bad_json_has_line(
            self):

        def _make_place(qid, p576_stmts=None):
            claims = {
                'P31': [{
                    'rank': 'normal',
                    'mainsnak': {
                        'snaktype': 'value',
                        'datavalue': {
                            'type': 'wikibase-entityid',
                            'value': {
                                'id': 'Q515'
                            }
                        }
                    }
                }]
            }
            if p576_stmts is not None:
                claims['P576'] = p576_stmts
            return json.dumps({'id': qid, 'type': 'item', 'claims': claims})

        lines = [
            # Active P576 -> excluded
            _make_place(
                'Q10',
                [{
                    'rank': 'normal',
                    'mainsnak': {
                        'snaktype': 'value',
                        'datavalue': {
                            'type': 'time',
                            'value': {
                                'time': '+1990-01-01T00:00:00Z',
                                'precision': 9
                            }
                        }
                    }
                }],
            ),
            # Deprecated P576 -> kept
            _make_place(
                'Q20',
                [{
                    'rank': 'deprecated',
                    'mainsnak': {
                        'snaktype': 'value',
                        'datavalue': {
                            'type': 'time',
                            'value': {
                                'time': '+1990-01-01T00:00:00Z',
                                'precision': 9
                            }
                        }
                    }
                }],
            ),
            # novalue P576 -> kept
            _make_place(
                'Q30',
                [{
                    'rank': 'normal',
                    'mainsnak': {
                        'snaktype': 'novalue'
                    }
                }],
            ),
        ]
        _, _, matched_new, emitted, _ = extract_places._process_lines_core(
            lines=lines,
            existing_qids=extract_places.CompactQidSet([]),
            sub_to_bases={'Q515': ['Q515']},
            base_types={'Q515'},
            allowed_props={'P31', 'P576'},
            rejected_props=set(),
            allowed_subtypes={'Q515'},
            excluded_types=set(),
            dissolved_prop='P576',
            num_shards=2,
        )
        emitted_qids = {qid for _, qid, _ in emitted}
        self.assertEqual(matched_new, 2)
        self.assertEqual(emitted_qids, {'Q20', 'Q30'})

        with self.assertRaises(ValueError) as ctx:
            extract_places._process_lines_core(
                lines=['[', '{not valid json}'],
                existing_qids=extract_places.CompactQidSet([]),
                sub_to_bases={},
                base_types=set(),
                allowed_props=set(),
                rejected_props=set(),
                allowed_subtypes=set(),
                excluded_types=set(),
                dissolved_prop='P576',
                num_shards=1,
            )
        self.assertIn('line 2', str(ctx.exception))

    def test_gcs_snapshot_uploads_artifacts_before_commit_marker(self):
        uploaded_order = []

        class FakeBlob:

            def __init__(self, name):
                self.name = name

            def exists(self):
                return False

            def upload_from_string(self, data, content_type=None):
                del data, content_type
                uploaded_order.append(self.name)

        class FakeBucket:

            def blob(self, name):
                return FakeBlob(name)

        fake_client = mock.MagicMock()
        fake_client.bucket.return_value = FakeBucket()

        with tempfile.TemporaryDirectory() as tmp:
            dump_path = os.path.join(tmp, 'wikidata-20261207-all.jsonl')
            with open(dump_path, 'w', encoding='utf-8') as f:
                f.write(
                    json.dumps({
                        'id': 'Q142',
                        'type': 'item',
                        'claims': {}
                    }) + '\n')
            existing_csv = os.path.join(tmp, 'existing.csv')
            with open(existing_csv, 'w', encoding='utf-8', newline='') as f:
                w = csv.writer(f)
                w.writerow(['dcid', 'qid'])
                w.writerow(['country/FRA', 'Q142'])
            pt_path = os.path.join(tmp, 'pt.json')
            ep_path = os.path.join(tmp, 'ep.json')
            sub_path = os.path.join(tmp, 'sub.json')
            with open(pt_path, 'w', encoding='utf-8') as f:
                json.dump(
                    {
                        'base_types': {
                            'Q6256': 'Country'
                        },
                        'excluded_types': {}
                    }, f)
            with open(ep_path, 'w', encoding='utf-8') as f:
                json.dump(
                    {
                        'core_properties': {},
                        'external_id_properties': {},
                        'stat_properties': {},
                        'rejected_properties': {},
                    }, f)
            with open(sub_path, 'w', encoding='utf-8') as f:
                json.dump({'Q6256': ['Q6256']}, f)

            extract_places.run_extract(
                dump_path=dump_path,
                dump_version='20261207',
                gcs_base_path='gs://test-bucket/scripts/wikidata',
                existing_places_csv=existing_csv,
                place_types_path=pt_path,
                extract_properties_path=ep_path,
                output_local_dir=os.path.join(tmp, 'snap_out'),
                num_shards=2,
                num_workers=1,
                resolved_subtypes_json=sub_path,
                force_extract=True,
                gcs_client=fake_client,
            )

        self.assertTrue(uploaded_order)
        self.assertTrue(uploaded_order[-1].endswith('snapshot_meta.json'))
        basenames = [os.path.basename(p) for p in uploaded_order]
        for expected in ('places_snapshot_00.jsonl.gz',
                         'places_snapshot_01.jsonl.gz', 'seen_qids.txt',
                         'resolved_subtypes.json', 'missing_types_audit.csv',
                         'property_audit.csv', 'counters.csv'):
            self.assertIn(expected, basenames[:-1])

    def test_export_dc_baseline_validation_and_overrides(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Invalid BQ identifiers rejected before SQL .format().
            with self.assertRaises(ValueError):
                export_dc_baseline.export_baselines(
                    output_dir=tmp, bq_project='bad; DROP TABLE x')
            with self.assertRaises(ValueError):
                export_dc_baseline.export_baselines(output_dir=tmp,
                                                    bq_dataset='bad.dataset')

            # Valid local overrides copy cleanly.
            ov_places = os.path.join(tmp, 'ov_places.csv')
            ov_pop = os.path.join(tmp, 'ov_pop.csv')
            with open(ov_places, 'w', encoding='utf-8') as f:
                f.write('dcid,qid\ncountry/FRA,Q142\n')
            with open(ov_pop, 'w', encoding='utf-8') as f:
                f.write('dcid,provenance,observation_date,value\n')

            out_dir = os.path.join(tmp, 'out')
            res = export_dc_baseline.export_baselines(
                output_dir=out_dir,
                existing_places_override=ov_places,
                baseline_pop_override=ov_pop,
            )
            self.assertTrue(os.path.exists(res['existing_places_csv']))
            self.assertTrue(os.path.exists(res['baseline_pop_csv']))

    def test_download_dump_cleans_up_on_sha1_mismatch(self):
        payload = b'corrupt-payload'
        wrong_sha1 = '0' * 40

        class FakeResp:

            def __init__(self, status=200, url='', headers=None, content=b''):
                self.status_code = status
                self.url = url
                self.headers = headers or {}
                self._content = content
                self.text = content.decode('utf-8', errors='ignore')

            def raise_for_status(self):
                pass

            def iter_content(self, chunk_size=1024):
                yield self._content

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        dated_url = 'https://dumps.wikimedia.org/wikidatawiki/entities/20261207/wikidata-20261207-all.json.bz2'
        fake_session = mock.MagicMock()
        fake_session.head.return_value = FakeResp(
            200,
            url=dated_url,
            headers={
                'ETag': '"e1"',
                'Content-Length': str(len(payload)),
            },
        )
        fake_session.get.side_effect = [
            FakeResp(200, content=f'{wrong_sha1}  file\n'.encode('utf-8')),
            FakeResp(200, content=payload),
        ]

        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(RuntimeError):
                download_dump.run_download(
                    gcs_base_path=tmp,
                    dump_url=dated_url,
                    force_download=True,
                    num_workers=1,
                    session=fake_session,
                )
            target = os.path.join(tmp, 'raw_dumps', '20261207',
                                  'wikidata-20261207-all.json.bz2')
            self.assertFalse(os.path.exists(target))
            self.assertFalse(os.path.exists(f'{target}.part'))

    def test_multistream_bz2_final_line_without_trailing_newline(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Complete single-stream without trailing newline -> preserves last line.
            single_path = os.path.join(tmp, 'single_no_nl.json.bz2')
            with open(single_path, 'wb') as f:
                f.write(bz2.compress(b'{"id":"Q1"}\n{"id":"Q2"}'))
            lines = list(
                extract_places._iter_entity_lines(single_path,
                                                  allow_truncated_bz2=True))
            self.assertEqual(lines, ['{"id":"Q1"}', '{"id":"Q2"}'])

            # Complete multistream without trailing newline -> preserves last line.
            multi_path = os.path.join(tmp, 'multi_no_nl.json.bz2')
            s1 = bz2.compress(b'{"id":"Q1"}\n')
            s2 = bz2.compress(b'{"id":"Q2"}')
            with open(multi_path, 'wb') as f:
                f.write(s1 + s2)
            lines_multi = list(
                extract_places._iter_entity_lines(multi_path,
                                                  allow_truncated_bz2=True))
            self.assertEqual(lines_multi, ['{"id":"Q1"}', '{"id":"Q2"}'])

    def test_bq_identifier_rejects_trailing_newline(self):
        with self.assertRaises(ValueError):
            export_dc_baseline._validate_bq_identifier('datcom-store\n',
                                                       'bq_project')
        with self.assertRaises(ValueError):
            export_dc_baseline._validate_bq_identifier('spanner_prod\n',
                                                       'bq_dataset')

    def test_mode_b_parallel_reports_exact_file_line_on_bad_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            dump_path = os.path.join(tmp, 'wikidata-20261207-all.jsonl')
            with open(dump_path, 'w', encoding='utf-8') as f:
                f.write('[\n')
                f.write('{"id":"Q1","type":"item","claims":{}},\n')
                f.write('{"id":"Q2","type":"item","claims":{}},\n')
                f.write('{"id":"Q3","type":"item","claims":{}},\n')
                f.write('{broken json on line 5}\n')
            existing_csv = os.path.join(tmp, 'existing.csv')
            with open(existing_csv, 'w', encoding='utf-8', newline='') as f:
                w = csv.writer(f)
                w.writerow(['dcid', 'qid'])
            pt_path = os.path.join(tmp, 'pt.json')
            ep_path = os.path.join(tmp, 'ep.json')
            sub_path = os.path.join(tmp, 'sub.json')
            with open(pt_path, 'w', encoding='utf-8') as f:
                json.dump({
                    'base_types': {
                        'Q515': 'City'
                    },
                    'excluded_types': {}
                }, f)
            with open(ep_path, 'w', encoding='utf-8') as f:
                json.dump(
                    {
                        'core_properties': {},
                        'external_id_properties': {},
                        'stat_properties': {},
                        'rejected_properties': {},
                    }, f)
            with open(sub_path, 'w', encoding='utf-8') as f:
                json.dump({'Q515': ['Q515']}, f)

            with self.assertRaises(ValueError) as ctx:
                extract_places.run_extract(
                    dump_path=dump_path,
                    dump_version='20261207',
                    gcs_base_path=os.path.join(tmp, 'cache'),
                    existing_places_csv=existing_csv,
                    place_types_path=pt_path,
                    extract_properties_path=ep_path,
                    output_local_dir=os.path.join(tmp, 'snap_out'),
                    num_shards=2,
                    num_workers=2,
                    batch_lines=2,
                    resolved_subtypes_json=sub_path,
                    force_extract=True,
                )
            self.assertIn('line 5', str(ctx.exception))

    def test_stage1_cache_hit_and_fetch_redirects_continuity(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = os.path.join(tmp, 'cache')
            dump_path = os.path.join(tmp, 'wikidata-20261207-all.jsonl')
            with open(dump_path, 'w', encoding='utf-8') as f:
                f.write(
                    json.dumps({
                        'id': 'Q142',
                        'type': 'item',
                        'claims': {}
                    }) + '\n')
            existing_csv = os.path.join(tmp, 'existing.csv')
            with open(existing_csv, 'w', encoding='utf-8', newline='') as f:
                w = csv.writer(f)
                w.writerow(['dcid', 'qid'])
                w.writerow(['country/FRA', 'Q142'])
                w.writerow(['geoId/99', 'Q999'])
            pt_path = os.path.join(tmp, 'pt.json')
            ep_path = os.path.join(tmp, 'ep.json')
            sub_path = os.path.join(tmp, 'sub.json')
            with open(pt_path, 'w', encoding='utf-8') as f:
                json.dump(
                    {
                        'base_types': {
                            'Q6256': 'Country'
                        },
                        'excluded_types': {}
                    }, f)
            with open(ep_path, 'w', encoding='utf-8') as f:
                json.dump(
                    {
                        'core_properties': {},
                        'external_id_properties': {},
                        'stat_properties': {},
                        'rejected_properties': {},
                    }, f)
            with open(sub_path, 'w', encoding='utf-8') as f:
                json.dump({'Q6256': ['Q6256']}, f)

            # First run populates cache_dir/snapshots/20261207.
            extract_places.run_extract(
                dump_path=dump_path,
                dump_version='20261207',
                gcs_base_path=cache_dir,
                existing_places_csv=existing_csv,
                place_types_path=pt_path,
                extract_properties_path=ep_path,
                output_local_dir=os.path.join(tmp, 'snap1'),
                num_shards=2,
                num_workers=1,
                resolved_subtypes_json=sub_path,
                force_extract=False,
            )

            # Second run in fresh local output dir hits cache and materializes seen_qids.txt.
            snap2_dir = os.path.join(tmp, 'snap2')
            extract_places.run_extract(
                dump_path=dump_path,
                dump_version='20261207',
                gcs_base_path=cache_dir,
                existing_places_csv=existing_csv,
                place_types_path=pt_path,
                extract_properties_path=ep_path,
                output_local_dir=snap2_dir,
                num_shards=2,
                num_workers=1,
                resolved_subtypes_json=sub_path,
                force_extract=False,
            )
            self.assertTrue(
                os.path.exists(os.path.join(snap2_dir, 'seen_qids.txt')))

            # fetch_redirects works both with materialized file and with missing local path via gcs_base_path.
            fake_session = mock.MagicMock()
            resp_ok = mock.MagicMock()
            resp_ok.status_code = 200
            resp_ok.json.return_value = {
                'entities': {
                    'Q999': {
                        'id': 'Q999',
                        'missing': ''
                    }
                }
            }
            fake_session.get.return_value = resp_ok

            out_csv = os.path.join(tmp, 'snap3', 'redirects.csv')
            counts = fetch_redirects.run_fetch_redirects(
                existing_places_csv=existing_csv,
                seen_qids_path=os.path.join(tmp, 'snap3', 'seen_qids.txt'),
                output_csv=out_csv,
                sleep_sec=0.0,
                gcs_base_path=cache_dir,
                session=fake_session,
            )
            self.assertEqual(counts['missing'], 1)
            self.assertTrue(os.path.exists(out_csv))

    def test_export_baselines_rejects_empty_and_below_floor(self):
        with tempfile.TemporaryDirectory() as tmp:
            empty_places = os.path.join(tmp, 'empty_places.csv')
            with open(empty_places, 'w', encoding='utf-8') as f:
                f.write(
                    'dcid,qid,existing_type_of,existing_name,existing_contained_in\n'
                )
            pop_csv = os.path.join(tmp, 'pop.csv')
            with open(pop_csv, 'w', encoding='utf-8') as f:
                f.write('dcid,provenance,observation_date,value\n')
            with self.assertRaisesRegex(RuntimeError, 'partial/empty'):
                export_dc_baseline.export_baselines(
                    output_dir=os.path.join(tmp, 'out1'),
                    existing_places_override=empty_places,
                    baseline_pop_override=pop_csv,
                )

            small_places = os.path.join(tmp, 'small_places.csv')
            with open(small_places, 'w', encoding='utf-8') as f:
                f.write(
                    'dcid,qid,existing_type_of,existing_name,existing_contained_in\n'
                    'country/USA,Q30,Country,United States,northamerica\n')
            with self.assertRaisesRegex(RuntimeError, 'minimum required: 100'):
                export_dc_baseline.export_baselines(
                    output_dir=os.path.join(tmp, 'out2'),
                    existing_places_override=small_places,
                    baseline_pop_override=pop_csv,
                    min_existing_places_rows=100,
                )

    def test_gcs_bz2_pipes_through_lbzip2(self):
        payload = bz2.compress(b'[\n{"id":"Q30"}\n]\n')
        fake_client = mock.MagicMock()
        fake_blob = mock.MagicMock()
        fake_blob.open.return_value = io.BytesIO(payload)
        fake_client.bucket.return_value.blob.return_value = fake_blob

        fake_proc = mock.MagicMock()
        fake_stdin = io.BytesIO()
        fake_proc.stdin = fake_stdin
        fake_proc.stdout = io.BytesIO(b'[\n{"id":"Q30"}\n]\n')
        fake_proc.returncode = 0
        fake_proc.poll.return_value = 0

        with (
                mock.patch.object(extract_places.shutil,
                                  'which',
                                  return_value='/usr/bin/lbzip2'),
                mock.patch.object(extract_places.subprocess,
                                  'Popen',
                                  return_value=fake_proc) as mock_popen,
        ):
            lines = list(
                extract_places._iter_entity_lines(
                    'gs://datcom-test/raw_dumps/20261221/wikidata-20261221-all.json.bz2',
                    gcs_client=fake_client,
                ))
        self.assertEqual(lines, ['[\n', '{"id":"Q30"}\n', ']\n'])
        mock_popen.assert_called_once()
        self.assertEqual(mock_popen.call_args.args[0],
                         ['/usr/bin/lbzip2', '-dc'])

    def test_existing_places_sql_joins_node_value_for_plain_text_name(self):
        sql = export_dc_baseline.EXISTING_PLACES_SQL.format(
            project='datcom-store', dataset='spanner_dc_graph_prod_DEFAULT')
        self.assertIn('LEFT JOIN `datcom-store.spanner_dc_graph_prod_DEFAULT.Node` n', sql)
        self.assertIn("ON e.predicate = 'name' AND e.object_id = n.subject_id", sql)
        self.assertIn("ANY_VALUE(IF(e.predicate = 'name', n.value, NULL)) AS existing_name", sql)
        self.assertNotIn("IF(e.predicate = 'name', e.object_id", sql)

        class FakeField:
            def __init__(self, name):
                self.name = name

        class FakeRows:
            schema = [
                FakeField('dcid'),
                FakeField('qid'),
                FakeField('existing_type_of'),
                FakeField('existing_name'),
                FakeField('existing_contained_in'),
            ]
            def __iter__(self):
                yield {
                    'dcid': 'country/FRA',
                    'qid': 'Q142',
                    'existing_type_of': 'Country',
                    'existing_name': 'France',
                    'existing_contained_in': 'europe',
                }

        fake_bq = mock.MagicMock()
        fake_bq.query.return_value.result.return_value = FakeRows()
        with tempfile.TemporaryDirectory() as tmp:
            out_csv = os.path.join(tmp, 'existing_places.csv')
            count = export_dc_baseline._write_query_to_csv(fake_bq, sql, out_csv)
            self.assertEqual(count, 1)
            with open(out_csv, 'r', encoding='utf-8') as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(rows[0]['existing_name'], 'France')
            self.assertNotIn(':', rows[0]['existing_name'])


if __name__ == '__main__':
    unittest.main()
