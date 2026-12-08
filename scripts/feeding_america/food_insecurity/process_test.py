#!/usr/bin/env python3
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
"""Unit tests for FeedingAmerica_FoodInsecurity process.py."""

import csv
import json
import os
import tempfile
import unittest
from unittest import mock

import requests

from scripts.feeding_america.food_insecurity import process

_TEST_DATA_DIR = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    'test_data',
)


class ProcessTest(unittest.TestCase):

    def test_format_dcid(self):
        self.assertEqual(process.format_dcid('state', '1'), 'dcid:geoId/01')
        self.assertEqual(process.format_dcid('state', '56'), 'dcid:geoId/56')
        self.assertEqual(process.format_dcid('county', '1001'),
                         'dcid:geoId/01001')
        self.assertEqual(process.format_dcid('county', 56045),
                         'dcid:geoId/56045')
        self.assertEqual(process.format_dcid('district', '101'),
                         'dcid:geoId/0101')
        self.assertEqual(process.format_dcid('district', '200'),
                         'dcid:geoId/0200')
        self.assertEqual(process.format_dcid('district', '1198'),
                         'dcid:geoId/1198')
        self.assertEqual(process.format_dcid('district', '5600'),
                         'dcid:geoId/5600')
        self.assertIsNone(process.format_dcid('county', ''))
        self.assertIsNone(process.format_dcid('county', None))
        self.assertIsNone(process.format_dcid('district', 'abc'))
        self.assertIsNone(process.format_dcid('other', '1001'))

    def test_resolve_bands_restores_zero(self):
        self.assertEqual(process.resolve_bands(1.0, None, None),
                         (1.0, None, 0.0))
        self.assertEqual(process.resolve_bands(0.8, 0.2, None), (0.8, 0.2, 0.0))
        self.assertEqual(process.resolve_bands(None, None, 1.0),
                         (0.0, None, 1.0))
        self.assertEqual(process.resolve_bands(0.452, None, 0.548),
                         (0.452, None, 0.548))
        self.assertEqual(process.resolve_bands(None, None, None),
                         (None, None, None))

    def test_to_pct(self):
        self.assertEqual(process.to_pct(None), '')
        self.assertEqual(process.to_pct(0.0), 0.0)
        self.assertEqual(process.to_pct(0.148), 14.8)
        self.assertEqual(process.to_pct(0.123456), 12.3456)

    def test_fetch_json_retries_on_transient_and_succeeds(self):
        transient_resp = mock.MagicMock()
        transient_resp.status_code = 503
        transient_resp.url = 'https://example.com/mapdata'

        good_resp = mock.MagicMock()
        good_resp.status_code = 200
        good_resp.url = 'https://example.com/mapdata'
        good_resp.content = b'{"state": []}'

        session = mock.MagicMock()
        session.get.side_effect = [transient_resp, good_resp]

        with mock.patch('time.sleep') as mock_sleep:
            data = process.fetch_json(
                'https://example.com/mapdata',
                params={'year': '2024'},
                session=session,
                max_retries=3,
            )
        self.assertEqual(data, {'state': []})
        mock_sleep.assert_called_once_with(1)

    def test_fetch_json_fails_immediately_on_permanent_4xx(self):
        bad_resp = mock.MagicMock()
        bad_resp.status_code = 404
        bad_resp.url = 'https://example.com/mapdata'
        bad_resp.raise_for_status.side_effect = requests.HTTPError(
            '404 Not Found', response=bad_resp)

        session = mock.MagicMock()
        session.get.return_value = bad_resp

        with mock.patch('time.sleep') as mock_sleep:
            with self.assertRaises(RuntimeError):
                process.fetch_json(
                    'https://example.com/mapdata',
                    session=session,
                    max_retries=3,
                )
        mock_sleep.assert_not_called()
        self.assertEqual(session.get.call_count, 1)

    def test_fetch_json_raises_after_max_retries(self):
        session = mock.MagicMock()
        session.get.side_effect = requests.ConnectionError('network down')

        with mock.patch('time.sleep'):
            with self.assertRaises(RuntimeError):
                process.fetch_json(
                    'https://example.com/mapdata',
                    session=session,
                    max_retries=2,
                )
        self.assertEqual(session.get.call_count, 2)

    def test_fetch_json_writes_unmodified_raw_bytes_atomically_and_overwrites(
            self):
        raw_v1 = b'{\n  "state":  [  ],\n  "county": []\n}\n'
        raw_v2 = b'{"county": [], "state": [{"fips": "1"}]}\n'

        resp_v1 = mock.MagicMock()
        resp_v1.status_code = 200
        resp_v1.url = 'https://example.com/mapdata'
        resp_v1.content = raw_v1

        resp_v2 = mock.MagicMock()
        resp_v2.status_code = 200
        resp_v2.url = 'https://example.com/mapdata'
        resp_v2.content = raw_v2

        bad_resp = mock.MagicMock()
        bad_resp.status_code = 200
        bad_resp.url = 'https://example.com/mapdata'
        bad_resp.content = b'["not-an-object"]'

        session = mock.MagicMock()
        session.get.side_effect = [resp_v1, resp_v2, bad_resp]

        with tempfile.TemporaryDirectory() as tmp_dir:
            raw_path = os.path.join(tmp_dir, 'raw_data',
                                    'mapdata_2024_county_overall.json')
            data_v1 = process.fetch_json(
                'https://example.com/mapdata',
                session=session,
                max_retries=1,
                raw_output_path=raw_path,
            )
            self.assertEqual(data_v1, {'state': [], 'county': []})
            with open(raw_path, 'rb') as f:
                self.assertEqual(f.read(), raw_v1)

            data_v2 = process.fetch_json(
                'https://example.com/mapdata',
                session=session,
                max_retries=1,
                raw_output_path=raw_path,
            )
            self.assertEqual(data_v2, {'county': [], 'state': [{'fips': '1'}]})
            with open(raw_path, 'rb') as f:
                self.assertEqual(f.read(), raw_v2)

            with self.assertRaises(RuntimeError):
                process.fetch_json(
                    'https://example.com/mapdata',
                    session=session,
                    max_retries=1,
                    raw_output_path=raw_path,
                )
            with open(raw_path, 'rb') as f:
                self.assertEqual(f.read(), raw_v2)

            tmp_files = [
                fn for fn in os.listdir(os.path.dirname(raw_path))
                if fn.startswith('.tmp_feedingamerica_')
            ]
            self.assertEqual(tmp_files, [])

    def test_discover_years_parses_inertia_script_payload(self):
        resp = mock.MagicMock()
        resp.text = ('<html><script data-page="app" type="application/json">'
                     '{"props":{"filters":{"years":[{"year":"2025"},'
                     '{"year":"2021"},{"year":"2020"}]}}}</script></html>')
        session = mock.MagicMock()
        session.get.return_value = resp

        years = process.discover_years(session=session)
        self.assertEqual(years, ['2022', '2023', '2024', '2025'])

    def test_discover_years_parses_escaped_attribute_fallback(self):
        resp = mock.MagicMock()
        resp.text = (
            '<div data-page="{&quot;props&quot;:{&quot;filters&quot;:'
            '{&quot;years&quot;:[{&quot;year&quot;:&quot;2026&quot;}]}}}">'
            '</div>')
        session = mock.MagicMock()
        session.get.return_value = resp

        years = process.discover_years(session=session)
        self.assertIn('2026', years)
        self.assertNotIn('2021', years)

    def test_build_session_disables_cookies(self):
        with process.build_session() as session:
            policy = session.cookies.get_policy()
            self.assertEqual(policy.allowed_domains(), ())

    def test_discover_years_retries_and_succeeds(self):
        transient_resp = mock.MagicMock()
        transient_resp.status_code = 500
        transient_resp.url = 'https://map.feedingamerica.org/'

        good_resp = mock.MagicMock()
        good_resp.status_code = 200
        good_resp.text = (
            '<html><script data-page="app" type="application/json">'
            '{"props":{"filters":{"years":[{"year":"2025"}]}}}'
            '</script></html>')
        session = mock.MagicMock()
        session.get.side_effect = [transient_resp, good_resp]

        with mock.patch('time.sleep') as mock_sleep:
            years = process.discover_years(session=session, max_retries=3)
        self.assertIn('2025', years)
        mock_sleep.assert_called_once_with(1)

    def test_discover_years_does_not_retry_permanent_4xx(self):
        bad_resp = mock.MagicMock()
        bad_resp.status_code = 404
        bad_resp.url = 'https://map.feedingamerica.org/'
        bad_resp.raise_for_status.side_effect = requests.HTTPError(
            '404 Not Found', response=bad_resp)
        session = mock.MagicMock()
        session.get.return_value = bad_resp

        with mock.patch('time.sleep') as mock_sleep:
            years = process.discover_years(session=session, max_retries=3)
        self.assertEqual(years, process.DEFAULT_YEARS)
        mock_sleep.assert_not_called()
        self.assertEqual(session.get.call_count, 1)

    def test_discover_years_fallback_on_error(self):
        session = mock.MagicMock()
        session.get.side_effect = requests.Timeout('timed out')

        with mock.patch('time.sleep'):
            years = process.discover_years(session=session, max_retries=2)
        self.assertEqual(years, process.DEFAULT_YEARS)

    def test_discover_years_warns_when_data_page_missing(self):
        resp = mock.MagicMock()
        resp.status_code = 200
        resp.text = '<html><body>Challenge or soft-404 page</body></html>'
        session = mock.MagicMock()
        session.get.return_value = resp

        with self.assertLogs(level='WARNING') as logs:
            years = process.discover_years(session=session)
        self.assertEqual(years, process.DEFAULT_YEARS)
        self.assertTrue(any('data-page' in msg for msg in logs.output))

    def test_discover_years_handles_null_and_non_dict_inertia_fields(self):
        payloads = [
            '[]',
            'null',
            '{"props": null}',
            '{"props": {"filters": null}}',
            '{"props": {"filters": {"years": null}}}',
            '{"props": {"filters": {"years": "2025"}}}',
        ]
        for body in payloads:
            with self.subTest(body=body):
                resp = mock.MagicMock()
                resp.status_code = 200
                resp.text = ('<script data-page="app" type="application/json">'
                             f'{body}</script>')
                session = mock.MagicMock()
                session.get.return_value = resp
                with self.assertLogs(level='WARNING'):
                    years = process.discover_years(session=session)
                self.assertEqual(years, process.DEFAULT_YEARS)

    def test_discover_years_skips_non_dict_year_entries(self):
        resp = mock.MagicMock()
        resp.status_code = 200
        resp.text = (
            '<script data-page="app" type="application/json">'
            '{"props":{"filters":{"years":[null,"bad",{"year":"2025"}]}}}'
            '</script>')
        session = mock.MagicMock()
        session.get.return_value = resp

        years = process.discover_years(session=session)
        self.assertEqual(years, ['2022', '2023', '2024', '2025'])

    def test_load_baseline_missing_raises(self):
        with self.assertRaises(FileNotFoundError):
            process.load_baseline('/nonexistent/path/baseline.csv')

    def test_load_baseline_normalizes_dot_zero(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            baseline_csv = os.path.join(tmp_dir, 'baseline.csv')
            with open(baseline_csv, 'w', newline='', encoding='utf-8') as f:
                writer = csv.DictWriter(f, fieldnames=process.FIELDNAMES)
                writer.writeheader()
                row = {k: '' for k in process.FIELDNAMES}
                row.update({
                    'dcid':
                        'geoId/13117',
                    'observationDate':
                        '2021',
                    'Count_Child_FoodInsecure_AsAFractionOf_Count_Child':
                        '0.0',
                    'Count_Person_FoodInsecure_AsAFractionOf_Count_Person':
                        '14.5',
                    'Count_Person_FoodInsecure':
                        '711370',
                })
                writer.writerow(row)
            rows = process.load_baseline(baseline_csv)
            loaded = rows[('dcid:geoId/13117', '2021')]
            self.assertEqual(
                loaded['Count_Child_FoodInsecure_AsAFractionOf_Count_Child'],
                '0',
            )
            self.assertEqual(
                loaded['Count_Person_FoodInsecure_AsAFractionOf_Count_Person'],
                '14.5',
            )
            self.assertEqual(loaded['Count_Person_FoodInsecure'], '711370')
            self.assertEqual(loaded['Mean_CostPerMeal_Person_FoodInSecure'], '')

    def test_build_row_with_mid_band_and_zero_restoration(self):
        row = process.build_row_from_api(
            level='state',
            dcid='dcid:geoId/01',
            year='2024',
            ov={
                'insecurity': 0.148,
                'population': 746550,
                'low_band': 0.405,
                'mid_band': 0.164,
                'high_band': 0.431,
                'cost_per_meal': 3.5,
                'money_needed': 461137000,
            },
            ch={
                'insecurity': 0.183,
                'population': 204830,
                'low_band': 1.0,
                'high_band': None,
            },
            bl={'insecurity': 0.26},
            hi={'insecurity': 0.12},
            wh={'insecurity': 0.10},
        )
        self.assertEqual(
            row['Count_Person_FoodInsecure_AsAFractionOf_Count_Person'], 14.8)
        self.assertEqual(
            row['Count_Person_FoodInsecure_HouseholdIncomeAboveStateLowThresholdAndBelowOrEqualStateHighThreshold_AsAFractionOf_Count_Person_FoodInsecure'],
            16.4,
        )
        self.assertEqual(
            row['Count_Person_FoodInsecure_HouseholdIncomeAboveStateHighThreshold_AsAFractionOf_Count_Person_FoodInsecure'],
            43.1,
        )
        self.assertEqual(
            row['Count_Person_FoodInsecure_HouseholdIncomeAboveStateLowThreshold_AsAFractionOf_Count_Person_FoodInsecure'],
            59.5,
        )
        self.assertEqual(
            row['Count_Child_FoodInsecure_HouseholdIncomeAbove185PercentOfFederalPovertyLine_AsAFractionOf_Count_Child_FoodInsecure'],
            0.0,
        )
        self.assertEqual(row['Mean_CostPerMeal_Person_FoodInSecure'], 3.5)
        self.assertEqual(
            row['Weekly_WeightedFoodSpendAmount_Person_FoodInSecure'], 20.36)
        self.assertEqual(row['Annual_WeightedBudgetShortfall_Food'], 461137000)

    def test_build_row_returns_none_for_all_empty_record(self):
        row = process.build_row_from_api(
            level='district',
            dcid='dcid:geoId/7298',
            year='2023',
            ov={
                'insecurity': None,
                'population': None
            },
            ch={},
            bl={},
            hi={},
            wh={},
        )
        self.assertIsNone(row)

    def test_main_merges_baseline_and_live_api(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            baseline_csv = os.path.join(tmp_dir, 'baseline.csv')
            raw_data_dir = os.path.join(tmp_dir, 'raw_data')
            output_csv = os.path.join(tmp_dir, 'output.csv')
            with open(baseline_csv, 'w', newline='', encoding='utf-8') as f:
                writer = csv.DictWriter(f, fieldnames=process.FIELDNAMES)
                writer.writeheader()
                baseline_row = {k: '' for k in process.FIELDNAMES}
                baseline_row.update({
                    'dcid':
                        'geoId/01',
                    'observationDate':
                        '2020',
                    'Count_Person_FoodInsecure_AsAFractionOf_Count_Person':
                        '14.8',
                    'Count_Person_FoodInsecure':
                        '746550',
                    'Count_Person_FoodInsecure_HouseholdIncomeAboveStateLowThresholdAndBelowOrEqualStateHighThreshold_AsAFractionOf_Count_Person_FoodInsecure':
                        '16.4',
                    'Count_Person_FoodInsecure_HouseholdIncomeAboveStateHighThreshold_AsAFractionOf_Count_Person_FoodInsecure':
                        '31.1',
                })
                writer.writerow(baseline_row)

            def fake_get(url, params=None, **_kwargs):
                mtype = params['maptype']
                dtype = params['type']
                if mtype == 'county':
                    if dtype == 'overall':
                        payload = {
                            'state': [{
                                'fips': '1',
                                'insecurity': 0.178,
                                'population': 919160,
                                'low_band': 0.452,
                                'mid_band': None,
                                'high_band': 0.548,
                                'cost_per_meal': 3.58,
                                'money_needed': 624874000,
                            }],
                            'county': [{
                                'fips': '1001',
                                'insecurity': 0.156,
                                'population': 9350,
                                'low_band': 1.0,
                                'mid_band': None,
                                'high_band': None,
                                'cost_per_meal': 3.68,
                                'money_needed': 6528000,
                            }],
                        }
                    elif dtype == 'child':
                        payload = {
                            'state': [{
                                'fips': '1',
                                'insecurity': 0.22,
                                'population': 240000,
                                'low_band': 0.77,
                                'high_band': 0.23,
                            }],
                            'county': [{
                                'fips': '1001',
                                'insecurity': 0.18,
                                'population': 2500,
                                'low_band': 1.0,
                                'high_band': None,
                            }],
                        }
                    else:
                        payload = {
                            'state': [{
                                'fips': '1',
                                'insecurity': 0.15
                            }],
                            'county': [{
                                'fips': '1001',
                                'insecurity': 0.14
                            }],
                        }
                elif dtype == 'overall':
                    payload = {
                        'district': [
                            {
                                'fips': '101',
                                'insecurity': 0.178,
                                'population': 135050,
                                'low_band': 0.492,
                                'mid_band': None,
                                'high_band': 0.508,
                                'cost_per_meal': 3.58,
                                'money_needed': 90000000,
                            },
                            {
                                'fips': '7298',
                                'insecurity': None,
                                'population': None,
                            },
                        ],
                    }
                elif dtype == 'child':
                    payload = {
                        'district': [{
                            'fips': '101',
                            'insecurity': 0.21,
                            'population': 35000,
                            'low_band': 0.75,
                            'high_band': 0.25,
                        }],
                    }
                else:
                    payload = {
                        'district': [{
                            'fips': '101',
                            'insecurity': 0.12
                        }]
                    }

                resp = mock.MagicMock()
                resp.status_code = 200
                resp.url = url
                resp.content = json.dumps(payload).encode('utf-8')
                return resp

            session = mock.MagicMock()
            session.__enter__.return_value = session
            session.get.side_effect = fake_get

            with (
                    mock.patch.object(process, 'BASELINE_GCS_PATH',
                                      baseline_csv),
                    mock.patch.object(process, 'RAW_DATA_DIR', raw_data_dir),
                    mock.patch.object(process, 'OUTPUT_CSV', output_csv),
                    mock.patch.object(process,
                                      'build_session',
                                      return_value=session),
                    mock.patch.object(process,
                                      'discover_years',
                                      return_value=['2024']),
            ):
                process.main()

            with open(output_csv, 'r', encoding='utf-8') as f:
                rows = {
                    (r['dcid'], r['observationDate']): r
                    for r in csv.DictReader(f)
                }

            # 1 baseline + 3 live (state, county, district; empty 7298 skipped)
            self.assertEqual(len(rows), 4)
            self.assertNotIn(('dcid:geoId/7298', '2024'), rows)

            # Baseline preserved verbatim with dcid: prefix
            b = rows[('dcid:geoId/01', '2020')]
            self.assertEqual(
                b['Count_Person_FoodInsecure_HouseholdIncomeAboveStateHighThreshold_AsAFractionOf_Count_Person_FoodInsecure'],
                '31.1',
            )

            # State 2024
            st = rows[('dcid:geoId/01', '2024')]
            self.assertEqual(st['Mean_CostPerMeal_Person_FoodInSecure'], '3.58')
            self.assertEqual(st['Annual_WeightedBudgetShortfall_Food'],
                             '624874000')
            self.assertEqual(
                st['Weekly_WeightedFoodSpendAmount_Person_FoodInSecure'],
                '22.41',
            )
            self.assertEqual(
                st['Count_Person_HispanicOrLatino_FoodInSecure_AsAFractionOf_Count_Person_HispanicOrLatino'],
                '15.0',
            )

            # County 2024 zero restoration on high_band
            cty = rows[('dcid:geoId/01001', '2024')]
            self.assertEqual(
                cty['Count_Person_FoodInsecure_HouseholdIncomeAboveStateLowThreshold_AsAFractionOf_Count_Person_FoodInsecure'],
                '0.0',
            )
            self.assertEqual(
                cty['Count_Child_FoodInsecure_HouseholdIncomeAbove185PercentOfFederalPovertyLine_AsAFractionOf_Count_Child_FoodInsecure'],
                '0.0',
            )

            # District 2024 excludes the 3 USDollar StatVars
            dist = rows[('dcid:geoId/0101', '2024')]
            self.assertEqual(dist['Mean_CostPerMeal_Person_FoodInSecure'], '')
            self.assertEqual(
                dist['Weekly_WeightedFoodSpendAmount_Person_FoodInSecure'], '')
            self.assertEqual(dist['Annual_WeightedBudgetShortfall_Food'], '')
            self.assertEqual(dist['Count_Person_FoodInsecure'], '135050')

            # All 10 raw JSON files written cleanly for 2024
            self.assertEqual(len(os.listdir(raw_data_dir)), 10)

            # No leftover temporary files
            tmp_files = [
                fn for fn in os.listdir(tmp_dir)
                if fn.startswith('.tmp_feedingamerica_')
            ] + [
                fn for fn in os.listdir(raw_data_dir)
                if fn.startswith('.tmp_feedingamerica_')
            ]
            self.assertEqual(tmp_files, [])

    def test_end_to_end_raw_json_fixtures_match_expected_output(self):
        raw_fixture_dir = os.path.join(_TEST_DATA_DIR, 'raw_json')
        baseline_fixture = os.path.join(_TEST_DATA_DIR,
                                        'sample_baseline_2020.csv')
        expected_csv = os.path.join(_TEST_DATA_DIR, 'expected_output.csv')

        def fake_get(url, params=None, **_kwargs):
            filename = (
                f'mapdata_{params["year"]}_{params["maptype"]}_{params["type"]}.json'
            )
            fixture_path = os.path.join(raw_fixture_dir, filename)
            resp = mock.MagicMock()
            resp.status_code = 200
            resp.url = url
            with open(fixture_path, 'rb') as f:
                resp.content = f.read()
            return resp

        session = mock.MagicMock()
        session.__enter__.return_value = session
        session.get.side_effect = fake_get

        with tempfile.TemporaryDirectory() as tmp_dir:
            archived_raw_dir = os.path.join(tmp_dir, 'raw_data')
            actual_csv = os.path.join(tmp_dir,
                                      'feedingamerica_foodinsecurity.csv')
            with (
                    mock.patch.object(process,
                                      'build_session',
                                      return_value=session),
                    mock.patch.object(process,
                                      'discover_years',
                                      return_value=['2024']),
            ):
                process.main([
                    f'--baseline_path={baseline_fixture}',
                    f'--raw_data_dir={archived_raw_dir}',
                    f'--output_csv={actual_csv}',
                ])

            # Output CSV must match expected_output.csv byte-for-byte
            with (
                    open(expected_csv, 'rb') as exp_f,
                    open(actual_csv, 'rb') as act_f,
            ):
                self.assertEqual(act_f.read(), exp_f.read())

            # Verify all 3 place types and all 16 StatVars are covered
            with open(actual_csv, 'r', encoding='utf-8') as f:
                rows = list(csv.DictReader(f))
            dcids = {r['dcid'] for r in rows}
            self.assertEqual(
                dcids,
                {
                    'dcid:geoId/01',
                    'dcid:geoId/01001',
                    'dcid:geoId/01011',
                    'dcid:geoId/0101',
                    'dcid:geoId/1198',
                },
            )
            self.assertNotIn('dcid:geoId/7298', dcids)
            for statvar in process.STATVAR_FIELDS:
                self.assertTrue(
                    any(r[statvar] != '' for r in rows),
                    f'Expected non-empty fixture coverage for {statvar}',
                )

            # Verify every archived raw JSON matches the source fixture byte-for-byte
            expected_raw_files = sorted(os.listdir(raw_fixture_dir))
            actual_raw_files = sorted(os.listdir(archived_raw_dir))
            self.assertEqual(actual_raw_files, expected_raw_files)
            for fn in expected_raw_files:
                with (
                        open(os.path.join(raw_fixture_dir, fn), 'rb') as src_f,
                        open(os.path.join(archived_raw_dir, fn), 'rb') as dst_f,
                ):
                    self.assertEqual(dst_f.read(), src_f.read())


if __name__ == '__main__':
    unittest.main()
