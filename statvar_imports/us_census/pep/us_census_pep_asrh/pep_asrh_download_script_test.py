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
"""Unit tests for pep_asrh_download_script.py."""

import datetime
import os
import sys
import tempfile
import unittest
from unittest import mock

_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_MODULE_DIR, '../../../..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from scripts.us_census.pep import download_util
from statvar_imports.us_census.pep.us_census_pep_asrh import pep_asrh_download_script as asrh


def _mock_resp(status_code: int, headers: dict, chunks: list = None):
    resp = mock.MagicMock()
    resp.status_code = status_code
    resp.headers = headers
    resp.iter_content.return_value = chunks or []
    resp.__enter__.return_value = resp
    resp.__exit__.return_value = False
    resp.raise_for_status.return_value = None
    return resp


class TestPepAsrhDownloadScript(unittest.TestCase):
    """Tests WAF block-page rejection on probes, baseline fallback, and downloads."""

    @mock.patch('scripts.us_census.pep.download_util.time.sleep')
    def test_waf_200_html_on_future_year_does_not_skip_real_2025_files(
            self, mock_sleep):
        """Regression test for Nov 29 incident: a 200 text/html WAF page on a future year must not be treated as valid."""
        session = download_util.create_retry_session(
            min_request_interval=0,
            max_attempts=2,
            circuit_breaker_threshold=20)

        def fake_head(url, **kwargs):
            # Future year (e.g. 2027) returns WAF HTTP 200 text/html block page!
            if '2020-2027' in url:
                return _mock_resp(200,
                                  {'Content-Type': 'text/html; charset=utf-8'})
            if '2020-2026' in url:
                return _mock_resp(404, {'Content-Type': 'text/html'})
            if '2020-2025' in url:
                return _mock_resp(200, {'Content-Type': 'text/csv'})
            return _mock_resp(404, {'Content-Type': 'text/html'})

        session.head = fake_head
        urls = asrh.add_future_year_urls(2030, 2022, 2020, session=session)

        self.assertEqual(len(urls['national']), 12)
        self.assertTrue(all('2020-2025' in u for u in urls['national']))
        self.assertEqual(len(urls['county']), 1)
        self.assertIn('2020-2025', urls['county'][0])
        self.assertEqual(len(urls['state']), 1)
        self.assertIn('2020-2025', urls['state'][0])
        session.close()

    @mock.patch('scripts.us_census.pep.download_util.time.sleep')
    def test_all_probes_failing_falls_back_to_baseline_2025(self, mock_sleep):
        session = download_util.create_retry_session(
            min_request_interval=0,
            max_attempts=1,
            circuit_breaker_threshold=20)
        session.head = mock.MagicMock(
            return_value=_mock_resp(503, {'Content-Type': 'text/plain'}))

        urls = asrh.add_future_year_urls(2030, 2022, 2020, session=session)
        self.assertEqual(len(urls['national']), 12)
        self.assertTrue(
            all(f'2020-{asrh._BASELINE_YEAR}' in u for u in urls['national']))
        self.assertEqual(len(urls['county']), 1)
        self.assertEqual(len(urls['state']), 1)
        session.close()

    @mock.patch('scripts.us_census.pep.download_util.time.sleep')
    def test_download_files_bypasses_waf_with_cache_buster(self, mock_sleep):
        session = download_util.create_retry_session(min_request_interval=0,
                                                     max_attempts=3)
        calls = []

        def fake_get(url, **kwargs):
            calls.append(url)
            if '_cb=' not in url:
                return _mock_resp(
                    200, {'Content-Type': 'text/html; charset=utf-8'},
                    [b'<html><title>Request Rejected</title></html>'])
            return _mock_resp(200, {'Content-Type': 'text/csv'},
                              [b'STATE,POP\n01,100\n'])

        session.get = fake_get
        with tempfile.TemporaryDirectory() as tmp_dir:
            out_dir = os.path.join(tmp_dir, 'input_files')
            asrh.download_files(
                {
                    'state': [
                        'https://www2.census.gov/programs-surveys/popest/datasets/2020-2025/state/asrh/sc-est2025-alldata6.csv'
                    ]
                },
                out_dir,
                session=session,
            )
            dest = os.path.join(out_dir, 'state', 'sc-est2025-alldata6.csv')
            self.assertTrue(os.path.isfile(dest))
            with open(dest, 'rb') as f:
                self.assertEqual(f.read(), b'STATE,POP\n01,100\n')
        self.assertEqual(len(calls), 2)
        self.assertNotIn('_cb=', calls[0])
        self.assertIn('_cb=', calls[1])
        session.close()

    @mock.patch('scripts.us_census.pep.download_util.time.sleep')
    def test_national_shards_not_dropped_when_shard_01_succeeds(
            self, mock_sleep):
        """Once shard 01 confirms a vintage, all vintage shards must be enqueued."""
        session = download_util.create_retry_session(
            min_request_interval=0,
            max_attempts=1,
            circuit_breaker_threshold=20)

        def fake_head(url, **kwargs):
            # Shard 01 succeeds for 2025, while shards 02..12 would return 503 if probed.
            if '2020-2025' in url and ('file01.csv' in url or 'alldata6.csv'
                                       in url or 'alldata.csv' in url):
                return _mock_resp(200, {'Content-Type': 'text/csv'})
            return _mock_resp(503, {'Content-Type': 'text/plain'})

        session.head = fake_head
        urls = asrh.add_future_year_urls(2025, 2022, 2020, session=session)
        self.assertEqual(len(urls['national']), 12)
        for i in range(1, 13):
            self.assertTrue(
                any(f'file{i:02}.csv' in u for u in urls['national']),
                f'Missing national shard {i:02}')
        session.close()

    @mock.patch('scripts.us_census.pep.download_util.time.sleep')
    def test_future_vintage_2026_scales_national_shards_dynamically(
            self, mock_sleep):
        """When Vintage 2026 is published, national shards automatically scale to 14 (2020..2026)."""
        session = download_util.create_retry_session(
            min_request_interval=0,
            max_attempts=1,
            circuit_breaker_threshold=20)

        def fake_head(url, **kwargs):
            if '2020-2026' in url:
                return _mock_resp(200, {'Content-Type': 'text/csv'})
            return _mock_resp(404, {'Content-Type': 'text/html'})

        session.head = fake_head
        fixed_today = datetime.date(2026, 7, 1)
        with mock.patch.object(asrh.datetime, 'date') as mock_date:
            mock_date.today.return_value = fixed_today
            urls = asrh.add_future_year_urls(None, 2022, 2020, session=session)
        self.assertEqual(len(urls['national']), 14)
        self.assertTrue(all('2020-2026' in u for u in urls['national']))
        for i in range(1, 15):
            self.assertTrue(
                any(f'file{i:02}.csv' in u for u in urls['national']),
                f'Missing national shard {i:02}')
        session.close()

    def test_national_shard_count_for_vintage(self):
        self.assertEqual(asrh.national_shard_count_for_vintage(2022, 2020), 6)
        self.assertEqual(asrh.national_shard_count_for_vintage(2023, 2020), 8)
        self.assertEqual(asrh.national_shard_count_for_vintage(2024, 2020), 10)
        self.assertEqual(asrh.national_shard_count_for_vintage(2025, 2020), 12)
        self.assertEqual(asrh.national_shard_count_for_vintage(2026, 2020), 14)
        with self.assertRaises(ValueError):
            asrh.national_shard_count_for_vintage(2019, 2020)


if __name__ == '__main__':
    unittest.main()
