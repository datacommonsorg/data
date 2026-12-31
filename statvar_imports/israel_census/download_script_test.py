# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the 'License');
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#         https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an 'AS IS' BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Unit tests for download_script.py."""

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, '..', '..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from statvar_imports.israel_census import download_script  # pylint: disable=wrong-import-position


class DownloadScriptTest(unittest.TestCase):

    def test_fetch_cbs_series_raw_csv_writes_unmodified_bytes(self):
        mock_session = mock.MagicMock()
        resp = mock.MagicMock()
        raw_csv = (
            b'id,time_name,unit_name,path_level4_name,path_name_id_name,obs_time_period,obs_value\n'
            b'3700,Year,Thousands,At End of Period,Total,2024-01,10065.5\n'
            b'3701,Year,Thousands,At End of Period,Jews,2024-01,7212.9\n'
            b'3702,Year,Thousands,At End of Period,Non-Jews,2024-01,2852.6\n'
            b'3703,Year,Thousands,At End of Period,Jews and Others,2024-01,7693.3\n'
            b'3704,Year,Thousands,At End of Period,Arab Population,2024-01,2111.8\n'
        )
        resp.content = raw_csv
        mock_session.get.return_value = resp

        with tempfile.TemporaryDirectory() as tmp_dir:
            dest_csv = os.path.join(tmp_dir, 'cbs_series_2_1_1_1.csv')
            byte_count = download_script.fetch_cbs_series_raw_csv(
                path_id='2,1,1,1',
                dest_path=dest_csv,
                session=mock_session,
                min_annual_rows={},
                required_earliest_years={},
                paired_series_year_parity=(),
            )
            self.assertEqual(byte_count, len(raw_csv))
            with open(dest_csv, 'rb') as fp:
                self.assertEqual(fp.read(), raw_csv)

    def test_fetch_cbs_series_raw_csv_fetches_multiple_pages(self):
        mock_session = mock.MagicMock()
        resp_page1 = mock.MagicMock()
        resp_page1.content = (
            b'id,time_name,obs_time_period,obs_value,page_current_page,page_last_page\r\n'
            b'3700,Year,2024-01,10065.5,1,2\r\n'
            b'3701,Year,2024-01,7212.9,1,2\r\n'
            b'3702,Year,2024-01,2852.6,1,2\r\n\r\n')
        resp_page2 = mock.MagicMock()
        resp_page2.content = (
            b'id,time_name,obs_time_period,obs_value,page_current_page,page_last_page\r\n'
            b'3703,Year,2024-01,7693.3,2,2\r\n'
            b'3704,Year,2024-01,2111.8,2,2\r\n\r\n')
        mock_session.get.side_effect = [resp_page1, resp_page2]

        with tempfile.TemporaryDirectory() as tmp_dir:
            dest_csv = os.path.join(tmp_dir, 'cbs_series_2_1_1_1.csv')
            byte_count = download_script.fetch_cbs_series_raw_csv(
                path_id='2,1,1,1',
                dest_path=dest_csv,
                session=mock_session,
                min_unique_series=5,
                min_annual_rows={},
                required_earliest_years={},
                paired_series_year_parity=(),
            )
            self.assertEqual(mock_session.get.call_count, 2)
            with open(dest_csv, 'rb') as fp:
                combined = fp.read()
            self.assertEqual(byte_count, len(combined))
            lines = combined.splitlines()
            self.assertEqual(len(lines), 6)
            self.assertTrue(all(line.strip() for line in lines))
            self.assertIn(b'3700,Year,2024-01,10065.5,1,2', combined)
            self.assertIn(b'3704,Year,2024-01,2111.8,2,2', combined)

    def test_fetch_cbs_series_raw_csv_stops_on_stalled_pagination(self):
        mock_session = mock.MagicMock()
        resp_stuck = mock.MagicMock()
        resp_stuck.content = (
            b'id,time_name,obs_time_period,obs_value,page_current_page,page_last_page\n'
            b'3700,Year,2024-01,10065.5,1,2\n')
        mock_session.get.return_value = resp_stuck

        with tempfile.TemporaryDirectory() as tmp_dir:
            dest_csv = os.path.join(tmp_dir, 'cbs_series_2_1_1_1.csv')
            with self.assertRaises(RuntimeError):
                download_script.fetch_cbs_series_raw_csv(
                    path_id='2,1,1,1',
                    dest_path=dest_csv,
                    session=mock_session,
                    min_unique_series=1,
                    min_annual_rows={},
                    required_earliest_years={},
                    paired_series_year_parity=(),
                )
            # 3 attempts x 2 requests (page 1 ok, page 2 returns page_current_page=1 -> stalled)
            self.assertEqual(mock_session.get.call_count, 6)

    def test_fetch_cbs_series_raw_csv_rejects_zero_page_last(self):
        mock_session = mock.MagicMock()
        resp_zero = mock.MagicMock()
        resp_zero.content = (
            b'id,time_name,obs_time_period,obs_value,page_current_page,page_last_page\n'
            b'3700,Year,2024-01,10065.5,1,0\n')
        mock_session.get.return_value = resp_zero

        with tempfile.TemporaryDirectory() as tmp_dir:
            dest_csv = os.path.join(tmp_dir, 'cbs_series_2_1_1_1.csv')
            with self.assertRaises(RuntimeError):
                download_script.fetch_cbs_series_raw_csv(
                    path_id='2,1,1,1',
                    dest_path=dest_csv,
                    session=mock_session,
                    min_unique_series=1,
                    min_annual_rows={},
                    required_earliest_years={},
                    paired_series_year_parity=(),
                )
            self.assertEqual(mock_session.get.call_count, 3)

    def test_fetch_cbs_series_raw_csv_retries_on_page2_timeout(self):
        mock_session = mock.MagicMock()
        resp_page1 = mock.MagicMock()
        resp_page1.content = (
            b'id,time_name,obs_time_period,obs_value,page_current_page,page_last_page\n'
            b'3700,Year,2024-01,10065.5,1,2\n')
        resp_page2 = mock.MagicMock()
        resp_page2.content = (
            b'id,time_name,obs_time_period,obs_value,page_current_page,page_last_page\n'
            b'3701,Year,2024-01,7212.9,2,2\n')
        mock_session.get.side_effect = [
            resp_page1,
            download_script.requests.exceptions.Timeout('page 2 timeout'),
            resp_page1,
            resp_page2,
        ]

        with tempfile.TemporaryDirectory() as tmp_dir:
            dest_csv = os.path.join(tmp_dir, 'cbs_series_2_1_1_1.csv')
            download_script.fetch_cbs_series_raw_csv(
                path_id='2,1,1,1',
                dest_path=dest_csv,
                session=mock_session,
                min_unique_series=1,
                min_annual_rows={},
                required_earliest_years={},
                paired_series_year_parity=(),
            )
            self.assertEqual(mock_session.get.call_count, 4)
            with open(dest_csv, 'rb') as fp:
                combined = fp.read()
            self.assertIn(b'3700,Year,2024-01,10065.5,1,2\n', combined)
            self.assertIn(b'3701,Year,2024-01,7212.9,2,2\n', combined)

    def test_fetch_cbs_series_raw_csv_handles_missing_trailing_newline(self):
        mock_session = mock.MagicMock()
        resp_page1 = mock.MagicMock()
        resp_page1.content = (
            b'id,time_name,obs_time_period,obs_value,page_current_page,page_last_page\n'
            b'3700,Year,2024-01,10065.5,1,2')
        resp_page2 = mock.MagicMock()
        resp_page2.content = (
            b'id,time_name,obs_time_period,obs_value,page_current_page,page_last_page\n'
            b'3701,Year,2024-01,7212.9,2,2')
        mock_session.get.side_effect = [resp_page1, resp_page2]

        with tempfile.TemporaryDirectory() as tmp_dir:
            dest_csv = os.path.join(tmp_dir, 'cbs_series_2_1_1_1.csv')
            download_script.fetch_cbs_series_raw_csv(
                path_id='2,1,1,1',
                dest_path=dest_csv,
                session=mock_session,
                min_unique_series=2,
                min_annual_rows={},
                required_earliest_years={},
                paired_series_year_parity=(),
            )
            with open(dest_csv, 'rb') as fp:
                lines = fp.read().splitlines()
            self.assertEqual(len(lines), 3)
            self.assertEqual(lines[1], b'3700,Year,2024-01,10065.5,1,2')
            self.assertEqual(lines[2], b'3701,Year,2024-01,7212.9,2,2')

    def test_fetch_cbs_series_raw_csv_cross_attempt_merge_upgrades_empty_value(
            self):
        mock_merge_session = mock.MagicMock()
        r1 = mock.MagicMock()
        r1.content = (b'id,time_name,obs_time_period,obs_value\n\n'
                      b'3700,Year,2023-01,9900.0\n'
                      b'3700,Year,2024-01,')
        r2 = mock.MagicMock()
        r2.content = (b'id,time_name,obs_time_period,obs_value\n'
                      b'3700,Year,2024-01,10065.5\n'
                      b'3700,Year,2022-01,9662.0')
        mock_merge_session.get.side_effect = [r1, r2]
        with tempfile.TemporaryDirectory() as tmp_dir:
            dest_csv = os.path.join(tmp_dir, 'cbs_merged.csv')
            download_script.fetch_cbs_series_raw_csv(
                path_id='2,1,1,1',
                dest_path=dest_csv,
                session=mock_merge_session,
                min_unique_series=1,
                min_annual_rows={'3700': 3},
                required_earliest_years={},
                paired_series_year_parity=(),
            )
            with open(dest_csv, 'rb') as fp:
                merged_lines = fp.read().splitlines()
            self.assertEqual(len(merged_lines), 4)
            self.assertIn(b'3700,Year,2023-01,9900.0', merged_lines)
            self.assertIn(b'3700,Year,2024-01,10065.5', merged_lines)
            self.assertIn(b'3700,Year,2022-01,9662.0', merged_lines)

    def test_cause_of_death_min_annual_rows_matches_exact_36_series(self):
        cod_map = download_script.CBS_SERIES_MIN_ANNUAL_ROWS[
            download_script.CBS_SERIES_CAUSE_OF_DEATH_PATH_ID]
        expected_ids = (set(str(sid) for sid in range(70001, 70007)) |
                        set(str(sid) for sid in range(70008, 70014)) |
                        set(str(sid) for sid in range(70015, 70021)) |
                        set(str(sid) for sid in range(70022, 70028)) |
                        set(str(sid) for sid in range(70136, 70142)) |
                        set(str(sid) for sid in range(70143, 70149)))
        self.assertEqual(len(cod_map), 36)
        self.assertEqual(set(cod_map.keys()), expected_ids)
        for unused_all_causes in ('70007', '70021', '70142'):
            self.assertNotIn(unused_all_causes, cod_map)
        self.assertEqual(cod_map['70001'], 71)
        self.assertEqual(cod_map['70002'], 72)
        self.assertEqual(cod_map['70013'], 72)
        self.assertEqual(cod_map['70015'], 52)
        self.assertEqual(cod_map['70027'], 52)
        self.assertEqual(cod_map['70136'], 24)
        self.assertEqual(cod_map['70148'], 24)

        # Verify population and vital-stats floors plus earliest-year anchors.
        self.assertEqual(
            download_script.CBS_SERIES_MIN_ANNUAL_ROWS[
                download_script.CBS_SERIES_POPULATION_PATH_ID],
            {
                '3700': 77,
                '3701': 77,
                '3702': 45,
                '3703': 31,
                '3704': 31,
            },
        )
        self.assertEqual(
            download_script.CBS_SERIES_MIN_ANNUAL_ROWS[
                download_script.CBS_SERIES_VITAL_STATS_PATH_ID],
            {
                '3729': 29,
                '3747': 29,
                '3751': 28,
                '3752': 28,
                '3755': 28,
                '3759': 29,
                '3762': 29,
            },
        )
        self.assertEqual(
            set(download_script.CBS_SERIES_REQUIRED_EARLIEST_YEARS.keys()),
            set(download_script.CBS_SERIES_MIN_ANNUAL_ROWS.keys()),
        )
        for path_id, row_map in download_script.CBS_SERIES_MIN_ANNUAL_ROWS.items(
        ):
            self.assertEqual(
                set(download_script.CBS_SERIES_REQUIRED_EARLIEST_YEARS[path_id].
                    keys()),
                set(row_map.keys()),
            )
        cod_anchors = download_script.CBS_SERIES_REQUIRED_EARLIEST_YEARS[
            download_script.CBS_SERIES_CAUSE_OF_DEATH_PATH_ID]
        self.assertEqual(cod_anchors['70001'], '1950')
        self.assertEqual(cod_anchors['70013'], '1950')
        self.assertEqual(cod_anchors['70015'], '1970')
        self.assertEqual(cod_anchors['70027'], '1970')
        self.assertEqual(cod_anchors['70136'], '1998')
        self.assertEqual(cod_anchors['70148'], '1998')

        # Verify allowed historical gaps for 4,2,1 cause-of-death series.
        cod_gaps = download_script.CBS_SERIES_ALLOWED_YEAR_GAPS[
            download_script.CBS_SERIES_CAUSE_OF_DEATH_PATH_ID]
        self.assertEqual(set(cod_gaps.keys()), expected_ids)
        self.assertEqual(cod_gaps['70001'], frozenset({'2017', '2019'}))
        for sid in expected_ids - {'70001'}:
            self.assertEqual(cod_gaps[sid], frozenset({'2019'}))

    def test_fetch_cbs_series_raw_csv_rejected_pages_do_not_leak(self):
        hdr = (b'id,time_name,obs_time_period,obs_value,page_current_page,'
               b'page_last_page\n')
        p1 = mock.MagicMock()
        p1.content = hdr + b'3700,Year,2020-01,100,1,2\n'
        p2_invalid_last = mock.MagicMock()
        p2_invalid_last.content = (hdr + b'3700,Year,2022-01,999,2,0\n'
                                   b'3700,Year,2024-01,888,2,0\n')
        p2_stalled = mock.MagicMock()
        p2_stalled.content = hdr + b'3700,Year,2099-01,777,1,2\n'
        p2_partial = mock.MagicMock()
        p2_partial.content = hdr + b'3700,Year,2021-01,101,2,2\n'

        mock_session = mock.MagicMock()
        mock_session.get.side_effect = [
            p1, p2_invalid_last, p1, p2_stalled, p1, p2_partial
        ]
        with tempfile.TemporaryDirectory() as tmp_dir:
            dest_csv = os.path.join(tmp_dir, 'cbs_clean.csv')
            with self.assertRaises(RuntimeError):
                download_script.fetch_cbs_series_raw_csv(
                    path_id='2,1,1,1',
                    dest_path=dest_csv,
                    session=mock_session,
                    min_unique_series=1,
                    min_annual_rows={'3700': 3},
                    required_earliest_years={},
                    paired_series_year_parity=(),
                )
            self.assertFalse(os.path.exists(dest_csv))

        # Verify rejected rows also do not leak when a later attempt succeeds.
        p2_valid = mock.MagicMock()
        p2_valid.content = (hdr + b'3700,Year,2021-01,101,2,2\n'
                            b'3700,Year,2023-01,103,2,2\n')
        mock_session2 = mock.MagicMock()
        mock_session2.get.side_effect = [
            p1, p2_invalid_last, p1, p2_stalled, p1, p2_valid
        ]
        with tempfile.TemporaryDirectory() as tmp_dir:
            dest_csv = os.path.join(tmp_dir, 'cbs_clean2.csv')
            download_script.fetch_cbs_series_raw_csv(
                path_id='2,1,1,1',
                dest_path=dest_csv,
                session=mock_session2,
                min_unique_series=1,
                min_annual_rows={'3700': 3},
                required_earliest_years={},
                paired_series_year_parity=(),
            )
            with open(dest_csv, 'rb') as fp:
                written = fp.read()
            self.assertNotIn(b'2022-01', written)
            self.assertNotIn(b'2024-01', written)
            self.assertNotIn(b'2099-01', written)
            self.assertIn(b'2023-01', written)

    def test_fetch_cbs_series_raw_csv_ignores_blank_obs_value_for_completeness(
            self):
        mock_session = mock.MagicMock()
        resp = mock.MagicMock()
        resp.content = (
            b'id,time_name,obs_time_period,obs_value,page_current_page,'
            b'page_last_page\n'
            b'3700,Year,2024-01,,1,1\n'
            b'3700,Year,2023-01,,1,1\n'
            b'3700,Year,2022-01,,1,1\n')
        mock_session.get.return_value = resp

        with tempfile.TemporaryDirectory() as tmp_dir:
            dest_csv = os.path.join(tmp_dir, 'cbs_blank.csv')
            with self.assertRaisesRegex(RuntimeError,
                                        r"incomplete=\{'3700': \(0, 3\)\}"):
                download_script.fetch_cbs_series_raw_csv(
                    path_id='2,1,1,1',
                    dest_path=dest_csv,
                    session=mock_session,
                    min_unique_series=1,
                    min_annual_rows={'3700': 3},
                    required_earliest_years={},
                    paired_series_year_parity=(),
                )
            self.assertEqual(mock_session.get.call_count, 3)

    def test_fetch_cbs_series_raw_csv_realigns_reordered_columns(self):
        h1 = (b'id,time_name,obs_time_period,obs_value,page_current_page,'
              b'page_last_page\n')
        h2 = (b'id,time_name,obs_value,obs_time_period,page_current_page,'
              b'page_last_page\n')
        # Case 1: Within-attempt multi-page column reordering.
        p1 = mock.MagicMock()
        p1.content = h1 + b'3700,Year,2023-01,9999.0,1,2\n'
        p2 = mock.MagicMock()
        p2.content = h2 + b'3700,Year,10065.5,2024-01,2,2\n'
        mock_session = mock.MagicMock()
        mock_session.get.side_effect = [p1, p2]
        with tempfile.TemporaryDirectory() as tmp_dir:
            dest_csv = os.path.join(tmp_dir, 'cbs_same_attempt.csv')
            download_script.fetch_cbs_series_raw_csv(
                path_id='2,1,1,1',
                dest_path=dest_csv,
                session=mock_session,
                min_unique_series=1,
                min_annual_rows={'3700': 2},
                required_earliest_years={},
                paired_series_year_parity=(),
            )
            with open(dest_csv, 'r', encoding='utf-8') as fp:
                rows = fp.read().splitlines()
            self.assertEqual(
                rows[0],
                'id,time_name,obs_time_period,obs_value,page_current_page,'
                'page_last_page')
            self.assertIn('3700,Year,2023-01,9999.0,1,2', rows)
            self.assertIn('3700,Year,2024-01,10065.5,2,2', rows)

        # Case 2: Cross-attempt merge with reordered columns and an extra column.
        a1p1 = mock.MagicMock()
        a1p1.content = h1 + b'3700,Year,2022-01,9000.0,1,2\n'
        a1p2_err = download_script.requests.ConnectionError('drop')
        h2_extra = (b'id,time_name,obs_value,obs_time_period,extra_col,'
                    b'page_current_page,page_last_page\n')
        a2p1 = mock.MagicMock()
        a2p1.content = h1 + b'3700,Year,2023-01,9999.0,1,2\n'
        a2p2 = mock.MagicMock()
        a2p2.content = h2_extra + b'3700,Year,10065.5,2024-01,meta,2,2\n'
        mock_session2 = mock.MagicMock()
        mock_session2.get.side_effect = [a1p1, a1p2_err, a2p1, a2p2]
        with tempfile.TemporaryDirectory() as tmp_dir:
            dest_csv = os.path.join(tmp_dir, 'cbs_cross_attempt.csv')
            download_script.fetch_cbs_series_raw_csv(
                path_id='2,1,1,1',
                dest_path=dest_csv,
                session=mock_session2,
                min_unique_series=1,
                min_annual_rows={'3700': 3},
                required_earliest_years={},
                paired_series_year_parity=(),
            )
            with open(dest_csv, 'r', encoding='utf-8') as fp:
                rows = fp.read().splitlines()
            self.assertEqual(
                rows[0],
                'id,time_name,obs_time_period,obs_value,page_current_page,'
                'page_last_page,extra_col')
            self.assertIn('3700,Year,2022-01,9000.0,1,2,', rows)
            self.assertIn('3700,Year,2023-01,9999.0,1,2,', rows)
            self.assertIn('3700,Year,2024-01,10065.5,2,2,meta', rows)

    def test_fetch_cbs_series_raw_csv_rejects_forward_skip_and_non_ascii_digits(
            self):
        hdr = (b'id,time_name,obs_time_period,obs_value,page_current_page,'
               b'page_last_page\n')
        # Forward skip: requested page 2 of 3, received page_current_page=3.
        p1 = mock.MagicMock()
        p1.content = hdr + b'3700,Year,2021-01,100,1,3\n'
        p3 = mock.MagicMock()
        p3.content = hdr + b'3700,Year,2023-01,300,3,3\n'
        mock_session = mock.MagicMock()
        mock_session.get.side_effect = [p1, p3, p1, p3, p1, p3]
        with tempfile.TemporaryDirectory() as tmp_dir:
            with self.assertRaises(RuntimeError):
                download_script.fetch_cbs_series_raw_csv(
                    path_id='2,1,1,1',
                    dest_path=os.path.join(tmp_dir, 'skip.csv'),
                    session=mock_session,
                    min_unique_series=1,
                    min_annual_rows={},
                    required_earliest_years={},
                    paired_series_year_parity=(),
                )
            self.assertEqual(mock_session.get.call_count, 6)

        # Non-ASCII digit ('²') should be rejected without raising ValueError.
        resp_non_ascii = mock.MagicMock()
        resp_non_ascii.content = (hdr +
                                  '3700,Year,2021-01,100,²,1\n'.encode('utf-8'))
        mock_session2 = mock.MagicMock()
        mock_session2.get.return_value = resp_non_ascii
        with tempfile.TemporaryDirectory() as tmp_dir:
            with self.assertRaises(RuntimeError):
                download_script.fetch_cbs_series_raw_csv(
                    path_id='2,1,1,1',
                    dest_path=os.path.join(tmp_dir, 'non_ascii.csv'),
                    session=mock_session2,
                    min_unique_series=1,
                    min_annual_rows={},
                    required_earliest_years={},
                    paired_series_year_parity=(),
                )

        # Conflicting page_last_page values within the same page.
        resp_conflict = mock.MagicMock()
        resp_conflict.content = (hdr + b'3700,Year,2021-01,100,1,3\n'
                                 b'3700,Year,2022-01,101,1,2\n')
        mock_session3 = mock.MagicMock()
        mock_session3.get.return_value = resp_conflict
        with tempfile.TemporaryDirectory() as tmp_dir:
            with self.assertRaises(RuntimeError):
                download_script.fetch_cbs_series_raw_csv(
                    path_id='2,1,1,1',
                    dest_path=os.path.join(tmp_dir, 'conflict.csv'),
                    session=mock_session3,
                    min_unique_series=1,
                    min_annual_rows={},
                    required_earliest_years={},
                    paired_series_year_parity=(),
                )

    def test_downloaders_fail_fast_on_404_and_retry_429(self):

        def _http_error(status: int) -> download_script.requests.HTTPError:
            resp_obj = download_script.requests.Response()
            resp_obj.status_code = status
            return download_script.requests.HTTPError(f'{status} error',
                                                      response=resp_obj)

        with tempfile.TemporaryDirectory() as tmp_dir:
            # Series CSV: 404 fails fast on attempt 1 with 0 sleeps.
            resp_404 = mock.MagicMock()
            resp_404.raise_for_status.side_effect = _http_error(404)
            sess = mock.MagicMock()
            sess.get.return_value = resp_404
            with mock.patch.object(download_script.time, 'sleep') as mock_sleep:
                with self.assertRaises(download_script.requests.HTTPError):
                    download_script.fetch_cbs_series_raw_csv(
                        path_id='2,1,1,1',
                        dest_path=os.path.join(tmp_dir, 's.csv'),
                        session=sess,
                        retry_delay=1.0,
                    )
            self.assertEqual(sess.get.call_count, 1)
            self.assertEqual(mock_sleep.call_count, 0)

            # Series CSV: 429 retries all 3 attempts.
            resp_429 = mock.MagicMock()
            resp_429.raise_for_status.side_effect = _http_error(429)
            sess_429 = mock.MagicMock()
            sess_429.get.return_value = resp_429
            with self.assertRaises(RuntimeError):
                download_script.fetch_cbs_series_raw_csv(
                    path_id='2,1,1,1',
                    dest_path=os.path.join(tmp_dir, 's429.csv'),
                    session=sess_429,
                )
            self.assertEqual(sess_429.get.call_count, 3)

            # BoardsGenerator JSON: 404 fails fast.
            sess_json = mock.MagicMock()
            sess_json.get.return_value = resp_404
            with self.assertRaises(download_script.requests.HTTPError):
                download_script.fetch_cbs_boardsgenerator_census_raw_json(
                    output_dir=tmp_dir,
                    session=sess_json,
                )
            self.assertEqual(sess_json.get.call_count, 1)

            # Mifkad XLS: 404 fails fast.
            sess_xls = mock.MagicMock()
            sess_xls.get.return_value = resp_404
            with self.assertRaises(download_script.requests.HTTPError):
                download_script.fetch_cbs_mifkad_table_raw(
                    xls_name='dem1_2.xls',
                    dest_path=os.path.join(tmp_dir, 'dem1_2.xls'),
                    session=sess_xls,
                )
            self.assertEqual(sess_xls.get.call_count, 1)

    def test_fetch_cbs_series_raw_csv_applies_retry_backoff(self):
        mock_session = mock.MagicMock()
        resp = mock.MagicMock()
        resp.content = b'<!DOCTYPE html><html>WAF</html>'
        mock_session.get.return_value = resp

        with tempfile.TemporaryDirectory() as tmp_dir:
            dest_csv = os.path.join(tmp_dir, 'cbs_series_2_1_1_1.csv')
            with mock.patch.object(download_script.time, 'sleep') as mock_sleep:
                with self.assertRaises(RuntimeError):
                    download_script.fetch_cbs_series_raw_csv(
                        path_id='2,1,1,1',
                        dest_path=dest_csv,
                        session=mock_session,
                        retry_delay=1.0,
                    )
            self.assertEqual(mock_sleep.call_args_list,
                             [mock.call(1.0), mock.call(2.0)])

    def test_fetch_cbs_series_raw_csv_raises_on_invalid_csv(self):
        mock_session = mock.MagicMock()
        resp = mock.MagicMock()
        resp.content = b'<!DOCTYPE html><html>Error</html>'
        mock_session.get.return_value = resp

        with tempfile.TemporaryDirectory() as tmp_dir:
            dest_csv = os.path.join(tmp_dir, 'cbs_series_2_1_1_1.csv')
            with self.assertRaises(RuntimeError):
                download_script.fetch_cbs_series_raw_csv(
                    path_id='2,1,1,1',
                    dest_path=dest_csv,
                    session=mock_session,
                )
            self.assertEqual(mock_session.get.call_count, 3)

    def test_fetch_cbs_series_raw_csv_raises_on_incomplete_series_after_retries(
            self):
        mock_session = mock.MagicMock()
        resp = mock.MagicMock()
        resp.content = (b'id,time_name,obs_time_period,obs_value\n'
                        b'3700,Year,2024-01,10065.5\n')
        mock_session.get.return_value = resp

        with tempfile.TemporaryDirectory() as tmp_dir:
            dest_csv = os.path.join(tmp_dir, 'cbs_series_2_1_1_1.csv')
            with self.assertRaisesRegex(RuntimeError,
                                        r"incomplete=\{'3700': \(1, 2\)\}"):
                download_script.fetch_cbs_series_raw_csv(
                    path_id='2,1,1,1',
                    dest_path=dest_csv,
                    session=mock_session,
                    min_unique_series=5,
                    min_annual_rows={'3700': 2},
                    required_earliest_years={},
                    paired_series_year_parity=(),
                )
            self.assertEqual(mock_session.get.call_count, 3)

    def test_fetch_cbs_boardsgenerator_census_raw_json(self):
        mock_session = mock.MagicMock()
        resp = mock.MagicMock()
        payload = {
            'Groups': [{
                'Id':
                    2,
                'Name':
                    'Demography',
                'Subjects': [{
                    'Id': sid,
                    'Name': f'Subject {sid}',
                    'Value': '104.5',
                } for sid in (18, 19, 20, 218, 219, 220, 221, 222, 223, 224)],
            }]
        }
        resp.json.return_value = payload
        mock_session.get.return_value = resp

        with tempfile.TemporaryDirectory() as tmp_dir:
            dest_json = download_script.fetch_cbs_boardsgenerator_census_raw_json(
                output_dir=tmp_dir,
                session=mock_session,
            )
            with open(dest_json, 'r', encoding='utf-8') as fp:
                records = json.load(fp)
            self.assertEqual(len(records),
                             len(download_script.CBS_CENSUS_2008_REGIONS))
            self.assertEqual(records[0]['region_code'], '999')
            self.assertEqual(records[0]['data_mode'], 'Machoz')
            self.assertEqual(records[0]['payload'], payload)

    def test_fetch_cbs_boardsgenerator_census_raw_json_empty_groups_warns_and_retries(
            self):
        mock_session = mock.MagicMock()
        resp = mock.MagicMock()
        resp.json.return_value = {'Groups': []}
        mock_session.get.return_value = resp

        with tempfile.TemporaryDirectory() as tmp_dir:
            with (mock.patch.object(download_script.time,
                                    'sleep') as mock_sleep,
                  mock.patch.object(download_script.logging, 'warning') as
                  mock_warn):
                with self.assertRaises(RuntimeError):
                    download_script.fetch_cbs_boardsgenerator_census_raw_json(
                        output_dir=tmp_dir,
                        session=mock_session,
                        retry_delay=1.0,
                    )
            self.assertEqual(mock_session.get.call_count, 3)
            self.assertEqual(mock_session.cookies.clear.call_count, 3)
            self.assertEqual(mock_sleep.call_args_list,
                             [mock.call(1.0), mock.call(2.0)])
            self.assertEqual(mock_warn.call_count, 3)

    def test_fetch_cbs_mifkad_table_raw_writes_untouched_bytes(self):
        mock_session = mock.MagicMock()
        resp = mock.MagicMock()
        raw_xls = b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1mock_xls_bytes'
        resp.content = raw_xls
        mock_session.get.return_value = resp

        with tempfile.TemporaryDirectory() as tmp_dir:
            dest_xls = os.path.join(tmp_dir, 'dem1_2.xls')
            byte_count = download_script.fetch_cbs_mifkad_table_raw(
                xls_name='dem1_2.xls',
                dest_path=dest_xls,
                session=mock_session,
            )
            self.assertEqual(byte_count, len(raw_xls))
            with open(dest_xls, 'rb') as fp:
                self.assertEqual(fp.read(), raw_xls)

    def test_fetch_cbs_mifkad_table_raw_rejects_lowercase_html_and_no_double_log(
            self):
        mock_session = mock.MagicMock()
        resp = mock.MagicMock()
        resp.content = b'<!doctype html><html><body>WAF Blocked</body></html>'
        mock_session.get.return_value = resp

        with tempfile.TemporaryDirectory() as tmp_dir:
            dest_xls = os.path.join(tmp_dir, 'dem1_2.xls')
            with (mock.patch.object(download_script.time,
                                    'sleep') as mock_sleep,
                  mock.patch.object(download_script.logging, 'warning') as
                  mock_warn):
                with self.assertRaises(RuntimeError):
                    download_script.fetch_cbs_mifkad_table_raw(
                        xls_name='dem1_2.xls',
                        dest_path=dest_xls,
                        session=mock_session,
                        retry_delay=1.0,
                    )
            self.assertFalse(os.path.exists(dest_xls))
            self.assertEqual(mock_session.get.call_count, 3)
            self.assertEqual(mock_session.cookies.clear.call_count, 3)
            self.assertEqual(mock_sleep.call_args_list,
                             [mock.call(1.0), mock.call(2.0)])
            self.assertEqual(mock_warn.call_count, 3)

        # RequestException should log only once per attempt (no double-logging).
        mock_session2 = mock.MagicMock()
        mock_session2.get.side_effect = download_script.requests.ConnectionError(
            'reset')
        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(download_script.logging,
                                   'warning') as mock_warn:
                with self.assertRaises(RuntimeError):
                    download_script.fetch_cbs_mifkad_table_raw(
                        xls_name='dem1_2.xls',
                        dest_path=os.path.join(tmp_dir, 'dem1_2.xls'),
                        session=mock_session2,
                    )
            self.assertEqual(mock_warn.call_count, 3)

    def test_fetch_cbs_series_raw_csv_rejects_placeholders_and_upgrades_on_merge(
            self):
        # CBS missing tokens ('-', '..', '...', '*') and non-finite strings
        # ('nan', 'inf') must not satisfy min_annual_rows.
        mock_session = mock.MagicMock()
        resp_placeholders = mock.MagicMock()
        resp_placeholders.content = (
            b'id,time_name,obs_time_period,obs_value,page_current_page,'
            b'page_last_page\n'
            b'3700,Year,2024-01,-,1,1\n'
            b'3700,Year,2023-01,..,1,1\n'
            b'3700,Year,2022-01,...,1,1\n'
            b'3700,Year,2021-01,*,1,1\n'
            b'3700,Year,2020-01,nan,1,1\n'
            b'3700,Year,2019-01,inf,1,1\n')
        mock_session.get.return_value = resp_placeholders
        with tempfile.TemporaryDirectory() as tmp_dir:
            with self.assertRaisesRegex(RuntimeError,
                                        r"incomplete=\{'3700': \(0, 2\)\}"):
                download_script.fetch_cbs_series_raw_csv(
                    path_id='2,1,1,1',
                    dest_path=os.path.join(tmp_dir, 'placeholders.csv'),
                    session=mock_session,
                    min_unique_series=1,
                    min_annual_rows={'3700': 2},
                    required_earliest_years={},
                    paired_series_year_parity=(),
                )
            self.assertEqual(mock_session.get.call_count, 3)

        # Cross-attempt merge must upgrade a placeholder ('-') to a numeric obs.
        r1 = mock.MagicMock()
        r1.content = (b'id,time_name,obs_time_period,obs_value\n'
                      b'3700,Year,2023-01,9900.0\n'
                      b'3700,Year,2024-01,-\n')
        r2 = mock.MagicMock()
        r2.content = (b'id,time_name,obs_time_period,obs_value\n'
                      b'3700,Year,2024-01,10065.5\n'
                      b'3700,Year,2022-01,9662.0\n')
        mock_merge = mock.MagicMock()
        mock_merge.get.side_effect = [r1, r2]
        with tempfile.TemporaryDirectory() as tmp_dir:
            dest_csv = os.path.join(tmp_dir, 'upgraded.csv')
            download_script.fetch_cbs_series_raw_csv(
                path_id='2,1,1,1',
                dest_path=dest_csv,
                session=mock_merge,
                min_unique_series=1,
                min_annual_rows={'3700': 3},
                required_earliest_years={},
                paired_series_year_parity=(),
            )
            with open(dest_csv, 'rb') as fp:
                lines = fp.read().splitlines()
            self.assertIn(b'3700,Year,2024-01,10065.5', lines)
            self.assertNotIn(b'3700,Year,2024-01,-', lines)

    def test_fetch_cbs_series_raw_csv_counts_unique_ascii_years(self):
        # Duplicate annual periods in the same year ('2024' and '2024-01')
        # collapse to 1 unique year; non-ASCII Arabic-Indic digits count as 0.
        mock_session = mock.MagicMock()
        resp = mock.MagicMock()
        resp.content = ('id,time_name,obs_time_period,obs_value\n'
                        '3700,Year,2024,10000.0\n'
                        '3700,Year,2024-01,10050.0\n'
                        '3700,Year,٢٠٢٣-01,9900.0\n'.encode('utf-8'))
        mock_session.get.return_value = resp
        with tempfile.TemporaryDirectory() as tmp_dir:
            with self.assertRaisesRegex(RuntimeError,
                                        r"incomplete=\{'3700': \(1, 2\)\}"):
                download_script.fetch_cbs_series_raw_csv(
                    path_id='2,1,1,1',
                    dest_path=os.path.join(tmp_dir, 'same_year.csv'),
                    session=mock_session,
                    min_unique_series=1,
                    min_annual_rows={'3700': 2},
                    required_earliest_years={},
                    paired_series_year_parity=(),
                )
            self.assertEqual(mock_session.get.call_count, 3)

        # Blank time_name with sub-annual '2024-02' marks series as sub-annual
        # (0 annual rows), and blank time_name falls back to time_unit='Month'.
        for csv_bytes in (
                b'id,time_name,obs_time_period,obs_value\n'
                b'3700,,2024-01,10000.0\n'
                b'3700,,2024-02,10050.0\n',
                b'id,time_name,time_unit,obs_time_period,obs_value\n'
                b'3700,,Month,2024-01,10000.0\n',
        ):
            sub_sess = mock.MagicMock()
            sub_resp = mock.MagicMock()
            sub_resp.content = csv_bytes
            sub_sess.get.return_value = sub_resp
            with tempfile.TemporaryDirectory() as tmp_dir:
                with self.assertRaisesRegex(RuntimeError,
                                            r"incomplete=\{'3700': \(0, 1\)\}"):
                    download_script.fetch_cbs_series_raw_csv(
                        path_id='2,1,1,1',
                        dest_path=os.path.join(tmp_dir, 'monthly_blank.csv'),
                        session=sub_sess,
                        min_unique_series=1,
                        min_annual_rows={'3700': 1},
                        required_earliest_years={},
                        paired_series_year_parity=(),
                    )

    def test_fetch_cbs_boardsgenerator_census_raw_json_rejects_malformed_groups(
            self):
        malformed_payloads = [
            {
                'Groups': ['bad']
            },
            {
                'Groups': [{
                    'Id': 1,
                    'Subjects': ['bad']
                }]
            },
            {
                'Groups': [{
                    'Id': 1,
                    'Subjects': [{
                        'Id': 18
                    }, 'bad']
                }]
            },
            {
                'Groups': [{
                    'Id': 1,
                    'Subjects': []
                }]
            },
        ]
        for payload in malformed_payloads:
            mock_session = mock.MagicMock()
            resp = mock.MagicMock()
            resp.json.return_value = payload
            mock_session.get.return_value = resp
            with tempfile.TemporaryDirectory() as tmp_dir:
                with self.assertRaises(RuntimeError):
                    download_script.fetch_cbs_boardsgenerator_census_raw_json(
                        output_dir=tmp_dir,
                        session=mock_session,
                    )
                self.assertEqual(mock_session.get.call_count, 3)

    def test_get_session_disables_inner_urllib3_retries(self):
        self.addCleanup(download_script._close_sessions)
        if hasattr(download_script._THREAD_LOCAL, 'session'):
            delattr(download_script._THREAD_LOCAL, 'session')
        sess = download_script._get_session()
        for prefix in ('https://', 'http://'):
            adapter = sess.get_adapter(f'{prefix}apis.cbs.gov.il')
            self.assertEqual(adapter.max_retries.total, 0)

    def test_cause_of_death_min_unique_ids_succeeds_with_only_36_series(self):
        cod_path_id = download_script.CBS_SERIES_CAUSE_OF_DEATH_PATH_ID
        self.assertEqual(
            download_script._CBS_SERIES_MIN_UNIQUE_IDS[cod_path_id], 36)
        sids = sorted(download_script.CBS_SERIES_MIN_ANNUAL_ROWS[cod_path_id])
        csv_lines = ['id,time_name,obs_time_period,obs_value'
                    ] + [f'{sid},Year,2022-01,10.5' for sid in sids]
        mock_session = mock.MagicMock()
        resp = mock.MagicMock()
        resp.content = ('\n'.join(csv_lines) + '\n').encode('utf-8')
        mock_session.get.return_value = resp
        with tempfile.TemporaryDirectory() as tmp_dir:
            dest_csv = os.path.join(tmp_dir, 'cbs_series_4_2_1.csv')
            byte_count = download_script.fetch_cbs_series_raw_csv(
                path_id=cod_path_id,
                dest_path=dest_csv,
                session=mock_session,
                min_annual_rows={},
                required_earliest_years={},
                paired_series_year_parity=(),
            )
            self.assertGreater(byte_count, 0)
            self.assertTrue(os.path.exists(dest_csv))

    def test_fetch_cbs_series_raw_csv_rejects_shrinking_and_invalid_page_last(
            self):
        hdr = (b'id,time_name,obs_time_period,obs_value,page_current_page,'
               b'page_last_page\n')
        # Case 1: page 1 claims 3 pages, page 2 claims page_last_page=1 (2 > 1).
        p1 = mock.MagicMock()
        p1.content = hdr + b'3700,Year,2021-01,100,1,3\n'
        p2_gt = mock.MagicMock()
        p2_gt.content = hdr + b'3700,Year,2022-01,200,2,1\n'
        sess1 = mock.MagicMock()
        sess1.get.side_effect = [p1, p2_gt, p1, p2_gt, p1, p2_gt]
        with tempfile.TemporaryDirectory() as tmp_dir:
            dest = os.path.join(tmp_dir, 'shrink_gt.csv')
            with self.assertRaises(RuntimeError):
                download_script.fetch_cbs_series_raw_csv(
                    path_id='2,1,1,1',
                    dest_path=dest,
                    session=sess1,
                    min_unique_series=1,
                    min_annual_rows={},
                    required_earliest_years={},
                    paired_series_year_parity=(),
                )
            self.assertFalse(os.path.exists(dest))

        # Case 2: page 1 claims 3 pages, page 2 shrinks page_last_page to 2.
        p2_shrink = mock.MagicMock()
        p2_shrink.content = hdr + b'3700,Year,2022-01,200,2,2\n'
        sess2 = mock.MagicMock()
        sess2.get.side_effect = [p1, p2_shrink, p1, p2_shrink, p1, p2_shrink]
        with tempfile.TemporaryDirectory() as tmp_dir:
            dest = os.path.join(tmp_dir, 'shrink_mid.csv')
            with self.assertRaises(RuntimeError):
                download_script.fetch_cbs_series_raw_csv(
                    path_id='2,1,1,1',
                    dest_path=dest,
                    session=sess2,
                    min_unique_series=1,
                    min_annual_rows={},
                    required_earliest_years={},
                    paired_series_year_parity=(),
                )
            self.assertFalse(os.path.exists(dest))

        # Case 3: across attempts, page_last_page shrinks from 3 to 2 on page 1.
        p1_shrink = mock.MagicMock()
        p1_shrink.content = hdr + b'3700,Year,2021-01,100,1,2\n'
        p2_err = download_script.requests.exceptions.Timeout('page 2 timeout')
        sess3 = mock.MagicMock()
        sess3.get.side_effect = [p1, p2_err, p1_shrink, p1_shrink]
        with tempfile.TemporaryDirectory() as tmp_dir:
            dest = os.path.join(tmp_dir, 'shrink_cross.csv')
            with self.assertRaises(RuntimeError):
                download_script.fetch_cbs_series_raw_csv(
                    path_id='2,1,1,1',
                    dest_path=dest,
                    session=sess3,
                    min_unique_series=1,
                    min_annual_rows={},
                    required_earliest_years={},
                    paired_series_year_parity=(),
                )
            self.assertFalse(os.path.exists(dest))

    def test_fetch_cbs_series_raw_csv_blocks_stale_single_page_merge_latches(
            self):
        # Case 1: attempt 1 omits page_last_page with 1 series (< page_size=2);
        # attempt 2 omits page_last_page with 2 series (== page_size=2) and
        # page 2 times out. Must NOT commit truncated data via stale latch.
        a1 = mock.MagicMock()
        a1.content = (b'id,time_name,obs_time_period,obs_value\n'
                      b'3700,Year,2021-01,100\n')
        a2_p1 = mock.MagicMock()
        a2_p1.content = (b'id,time_name,obs_time_period,obs_value\n'
                         b'3700,Year,2022-01,200\n'
                         b'3701,Year,2022-01,300\n')
        timeout_err = download_script.requests.exceptions.Timeout('p2 timeout')
        sess1 = mock.MagicMock()
        sess1.get.side_effect = [a1, a2_p1, timeout_err, a2_p1, timeout_err]
        with tempfile.TemporaryDirectory() as tmp_dir:
            dest = os.path.join(tmp_dir, 'latch1.csv')
            with self.assertRaises(RuntimeError):
                download_script.fetch_cbs_series_raw_csv(
                    path_id='2,1,1,1',
                    dest_path=dest,
                    session=sess1,
                    page_size=2,
                    min_unique_series=2,
                    min_annual_rows={'3700': 2},
                    required_earliest_years={},
                    paired_series_year_parity=(),
                )
            self.assertFalse(os.path.exists(dest))

        # Case 2: attempt 1 has page_last_page=1 (incomplete: 1/2 series);
        # attempt 2 omits page_last_page, returns 2 series (== page_size=2),
        # and page 2 times out. Must NOT treat known_last_page=1 as complete.
        a1_lp = mock.MagicMock()
        a1_lp.content = (
            b'id,time_name,obs_time_period,obs_value,page_current_page,'
            b'page_last_page\n'
            b'3700,Year,2024-01,100,1,1\n')
        sess2 = mock.MagicMock()
        sess2.get.side_effect = [a1_lp, a2_p1, timeout_err, a2_p1, timeout_err]
        with tempfile.TemporaryDirectory() as tmp_dir:
            dest = os.path.join(tmp_dir, 'latch2.csv')
            with self.assertRaises(RuntimeError):
                download_script.fetch_cbs_series_raw_csv(
                    path_id='2,1,1,1',
                    dest_path=dest,
                    session=sess2,
                    page_size=2,
                    min_unique_series=2,
                    min_annual_rows={},
                    required_earliest_years={},
                    paired_series_year_parity=(),
                )
            self.assertFalse(os.path.exists(dest))

    def test_fetch_cbs_series_raw_csv_rejects_short_page_before_state_commit_and_unbounded_timeout(
            self):
        hdr_lp = (b'id,time_name,obs_time_period,obs_value,page_current_page,'
                  b'page_last_page\n')
        hdr_no_lp = b'id,time_name,obs_time_period,obs_value\n'

        # Probe 1: Rejected short page must NOT satisfy incomplete_merged via
        # Attempt 1's completed_pages={1, 2}.
        a1_p1 = mock.MagicMock(
            content=hdr_lp +
            b'3700,Year,2021-01,100,1,2\n3701,Year,2021-01,50,1,2\n')
        a1_p2 = mock.MagicMock(content=hdr_lp + b'3701,Year,2022-01,60,2,2\n')
        a2_short = mock.MagicMock(content=hdr_no_lp +
                                  b'3700,Year,2022-01,999\n')
        sess1 = mock.MagicMock()
        sess1.get.side_effect = [a1_p1, a1_p2, a2_short, a2_short]
        with tempfile.TemporaryDirectory() as tmp_dir:
            dest = os.path.join(tmp_dir, 'probe1.csv')
            with self.assertRaisesRegex(RuntimeError,
                                        r'complete_pages=\[1, 2\]/2'):
                download_script.fetch_cbs_series_raw_csv(
                    path_id='2,1,1,1',
                    dest_path=dest,
                    session=sess1,
                    page_size=2,
                    min_unique_series=2,
                    min_annual_rows={'3700': 2},
                    required_earliest_years={},
                    paired_series_year_parity=(),
                )
            self.assertFalse(os.path.exists(dest))

        # Probe 1B: Poisoned row from a rejected short page must NOT leak into
        # a subsequent cross-attempt merge.
        b_a1_p1 = mock.MagicMock(
            content=hdr_no_lp +
            b'3700,Year,2021-01,100\n3701,Year,2021-01,200\n')
        timeout_err = download_script.requests.exceptions.Timeout('p2 timeout')
        b_a2_poison = mock.MagicMock(content=hdr_no_lp +
                                     b'3799,Year,2099-01,99999\n')
        b_a3_p1 = mock.MagicMock(
            content=hdr_no_lp + b'3700,Year,2021-01,-\n3701,Year,2021-01,200\n')
        b_a3_p2 = mock.MagicMock(content=hdr_no_lp + b'3700,Year,2022-01,110\n')
        sess1b = mock.MagicMock()
        sess1b.get.side_effect = [
            b_a1_p1,
            timeout_err,
            b_a2_poison,
            b_a3_p1,
            b_a3_p2,
        ]
        with tempfile.TemporaryDirectory() as tmp_dir:
            dest = os.path.join(tmp_dir, 'probe1b.csv')
            download_script.fetch_cbs_series_raw_csv(
                path_id='2,1,1,1',
                dest_path=dest,
                session=sess1b,
                page_size=2,
                min_unique_series=2,
                min_annual_rows={'3700': 2},
                required_earliest_years={},
                paired_series_year_parity=(),
            )
            with open(dest, 'rb') as fp:
                written = fp.read()
            self.assertNotIn(b'3799', written)
            self.assertIn(b'3700,Year,2021-01,100', written)
            self.assertIn(b'3700,Year,2022-01,110', written)

        # Probe 1C: Attempt 1 sets known_last_page=2; Attempt 2 omits
        # page_last_page, returns full page 1, and times out on page 2.
        # Must NOT prematurely succeed using Attempt 1's known_last_page=2.
        c_a2_full = mock.MagicMock(
            content=hdr_no_lp +
            b'3700,Year,2022-01,110\n3701,Year,2022-01,210\n')
        sess1c = mock.MagicMock()
        sess1c.get.side_effect = [
            a1_p1,
            a1_p2,
            c_a2_full,
            timeout_err,
            c_a2_full,
            timeout_err,
        ]
        with tempfile.TemporaryDirectory() as tmp_dir:
            dest = os.path.join(tmp_dir, 'probe1c.csv')
            with self.assertRaises(RuntimeError):
                download_script.fetch_cbs_series_raw_csv(
                    path_id='2,1,1,1',
                    dest_path=dest,
                    session=sess1c,
                    page_size=2,
                    min_unique_series=2,
                    min_annual_rows={'3700': 2},
                    required_earliest_years={},
                    paired_series_year_parity=(),
                )
            self.assertFalse(os.path.exists(dest))

    def test_fetch_cbs_series_raw_csv_fresher_merge_upgrade_and_ragged_pagination(
            self):
        hdr_no_lp = b'id,time_name,obs_time_period,obs_value\n'
        # Probe 1D: Fresher retry value overwrites stale earlier attempt value.
        m1 = mock.MagicMock(content=hdr_no_lp + b'3700,Year,2023-01,9999.0\n')
        m2 = mock.MagicMock(
            content=hdr_no_lp +
            b'3700,Year,2023-01,10065.5\n3700,Year,2024-01,10100.0\n')
        sess_fresh = mock.MagicMock()
        sess_fresh.get.side_effect = [m1, m2]
        with tempfile.TemporaryDirectory() as tmp_dir:
            dest = os.path.join(tmp_dir, 'fresher.csv')
            download_script.fetch_cbs_series_raw_csv(
                path_id='2,1,1,1',
                dest_path=dest,
                session=sess_fresh,
                min_unique_series=1,
                min_annual_rows={'3700': 2},
                required_earliest_years={},
                paired_series_year_parity=(),
            )
            with open(dest, 'rb') as fp:
                lines = fp.read().splitlines()
            self.assertIn(b'3700,Year,2023-01,10065.5', lines)
            self.assertNotIn(b'3700,Year,2023-01,9999.0', lines)

        # Probe 4: Page 2 upgrading a blank obs_value from page 1 is accepted.
        hdr_lp = (b'id,time_name,obs_time_period,obs_value,page_current_page,'
                  b'page_last_page\n')
        up_p1 = mock.MagicMock(content=hdr_lp + b'3700,Year,2024-01,,1,2\n')
        up_p2 = mock.MagicMock(content=hdr_lp +
                               b'3700,Year,2024-01,10065.5,2,2\n')
        sess_up = mock.MagicMock()
        sess_up.get.side_effect = [up_p1, up_p2]
        with tempfile.TemporaryDirectory() as tmp_dir:
            dest = os.path.join(tmp_dir, 'page_upgrade.csv')
            download_script.fetch_cbs_series_raw_csv(
                path_id='2,1,1,1',
                dest_path=dest,
                session=sess_up,
                min_unique_series=1,
                min_annual_rows={'3700': 1},
                required_earliest_years={},
                paired_series_year_parity=(),
            )
            with open(dest, 'rb') as fp:
                txt = fp.read()
            self.assertIn(b'3700,Year,2024-01,10065.5,2,2', txt)
            self.assertNotIn(b'3700,Year,2024-01,,1,2', txt)

        # Probe 2: Ragged page mixing populated and blank pagination cells fails.
        ragged = mock.MagicMock(
            content=hdr_lp +
            b'3700,Year,2024-01,100,1,1\n3701,Year,2024-01,200,,\n')
        sess_ragged = mock.MagicMock()
        sess_ragged.get.return_value = ragged
        with tempfile.TemporaryDirectory() as tmp_dir:
            with self.assertRaises(RuntimeError):
                download_script.fetch_cbs_series_raw_csv(
                    path_id='2,1,1,1',
                    dest_path=os.path.join(tmp_dir, 'ragged.csv'),
                    session=sess_ragged,
                    min_unique_series=1,
                    min_annual_rows={},
                    required_earliest_years={},
                    paired_series_year_parity=(),
                )

    def test_fetch_cbs_series_raw_csv_rejects_malformed_periods_and_negatives(
            self):
        mock_session = mock.MagicMock()
        resp = mock.MagicMock()
        resp.content = (b'id,time_name,obs_time_period,obs_value\n'
                        b'3700,Year,2024-Q2,10000\n'
                        b'3700,Year,2023xyz,10000\n'
                        b'3700,Year,2022-02,10000\n'
                        b'3700,Year,2021-01,-50\n')
        mock_session.get.return_value = resp
        with tempfile.TemporaryDirectory() as tmp_dir:
            with self.assertRaisesRegex(RuntimeError,
                                        r"incomplete=\{'3700': \(0, 1\)\}"):
                download_script.fetch_cbs_series_raw_csv(
                    path_id='2,1,1,1',
                    dest_path=os.path.join(tmp_dir, 'bad_rows.csv'),
                    session=mock_session,
                    min_unique_series=1,
                    min_annual_rows={'3700': 1},
                    required_earliest_years={},
                    paired_series_year_parity=(),
                )

    def test_is_valid_census_groups_payload_requires_expected_numeric_subject(
            self):
        for bad_payload in (
            {
                'Groups': [{
                    'Subjects': [{}]
                }]
            },
            {
                'Groups': [{
                    'Subjects': [{
                        'Error': 'blocked'
                    }]
                }]
            },
            {
                'Groups': [{
                    'Subjects': [{
                        'Id': 18,
                        'Value': None
                    }]
                }]
            },
            {
                'Groups': [{
                    'Subjects': [{
                        'Id': 18,
                        'Value': '-5.0'
                    }]
                }]
            },
            {
                'Groups': [{
                    'Subjects': [{
                        'Id': 999,
                        'Value': '10.0'
                    }]
                }]
            },
                # Partial Machoz (only 1 of 7 expected subjects) must be rejected.
            {
                'Groups': [{
                    'Subjects': [{
                        'Id': 218,
                        'Value': '10.0'
                    }]
                }]
            },
        ):
            self.assertFalse(
                download_script._is_valid_census_groups_payload(bad_payload))

        machoz_complete = {
            'Groups': [{
                'Subjects': [{
                    'Id': sid,
                    'Value': '10.0'
                } for sid in range(218, 225)]
            }]
        }
        nafa_complete = {
            'Groups': [{
                'Subjects': [{
                    'Id': sid,
                    'Value': '10.0'
                } for sid in (18, 19, 20, *range(218, 225))]
            }]
        }
        self.assertTrue(
            download_script._is_valid_census_groups_payload(machoz_complete,
                                                            data_mode='Machoz'))
        # Machoz-only (7 IDs) lacks Nafa population IDs 18..20.
        self.assertFalse(
            download_script._is_valid_census_groups_payload(machoz_complete,
                                                            data_mode='Nafa'))
        self.assertTrue(
            download_script._is_valid_census_groups_payload(nafa_complete,
                                                            data_mode='Nafa'))
        self.assertTrue(
            download_script._is_valid_census_groups_payload(nafa_complete,
                                                            data_mode='Machoz'))

    def test_download_all_closes_sessions_and_scopes_stale_file_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            stale_csv = os.path.join(tmp_dir, 'cbs_old_series.csv')
            stale_xls = os.path.join(tmp_dir, 'old_table.xls')
            keep_py = os.path.join(tmp_dir, 'custom_script.py')
            keep_json = os.path.join(tmp_dir, 'manifest.json')
            for path in (stale_csv, stale_xls, keep_py, keep_json):
                with open(path, 'w', encoding='utf-8') as fp:
                    fp.write('data\n')

            with (mock.patch.object(download_script,
                                    'fetch_cbs_series_datasets_raw',
                                    return_value=[]),
                  mock.patch.object(download_script,
                                    'fetch_cbs_mifkad_table_raw',
                                    return_value=10),
                  mock.patch.object(download_script,
                                    'fetch_cbs_boardsgenerator_census_raw_json',
                                    return_value=os.path.join(
                                        tmp_dir,
                                        'cbs_yishuv_census_2008.json')),
                  mock.patch.object(download_script, '_close_sessions') as
                  mock_close):
                download_script.download_all(tmp_dir, max_workers=1)
            mock_close.assert_called_once()
            self.assertFalse(os.path.exists(stale_csv))
            self.assertFalse(os.path.exists(stale_xls))
            self.assertTrue(os.path.exists(keep_py))
            self.assertTrue(os.path.exists(keep_json))

            # Symlink to _SCRIPT_DIR must skip stale-file cleanup via realpath.
            fake_script_dir = os.path.join(tmp_dir, 'fake_script_dir')
            os.makedirs(fake_script_dir)
            protected_xls = os.path.join(fake_script_dir, 'keep.xls')
            with open(protected_xls, 'w', encoding='utf-8') as fp:
                fp.write('keep\n')
            symlink_dir = os.path.join(tmp_dir, 'link_to_script_dir')
            os.symlink(fake_script_dir, symlink_dir)
            with (mock.patch.object(download_script, '_SCRIPT_DIR',
                                    fake_script_dir),
                  mock.patch.object(download_script,
                                    'fetch_cbs_series_datasets_raw',
                                    return_value=[]),
                  mock.patch.object(download_script,
                                    'fetch_cbs_mifkad_table_raw',
                                    return_value=10),
                  mock.patch.object(download_script,
                                    'fetch_cbs_boardsgenerator_census_raw_json',
                                    return_value=os.path.join(
                                        symlink_dir,
                                        'cbs_yishuv_census_2008.json'))):
                download_script.download_all(symlink_dir, max_workers=1)
            self.assertTrue(os.path.exists(protected_xls))

        # Verify _close_sessions closes tracked sessions and bumps generation.
        download_script._close_sessions()
        sess1 = download_script._get_session()
        with mock.patch.object(sess1, 'close') as mock_sess_close:
            download_script._close_sessions()
        mock_sess_close.assert_called_once()
        sess2 = download_script._get_session()
        self.assertIsNot(sess1, sess2)
        download_script._close_sessions()

    def _build_population_2_1_1_1_csv(
        self,
        years_3700: range,
        years_3701: range,
        years_3702: range = range(1949, 1994),
        years_3703: range = range(1995, 2026),
        years_3704: range = range(1995, 2026),
        extra_monthly_ids: tuple[str, ...] = (
            '3711',
            '3712',
            '3763',
            '3764',
            '3765',
            '3771',
            '3772',
            '3773',
        ),
        page_total_items: int = 13,
    ) -> bytes:
        lines = [
            'id,time_name,obs_time_period,obs_value,page_current_page,'
            'page_last_page,page_total_items'
        ]
        annual_specs = (
            ('3700', years_3700, 1173.9),
            ('3701', years_3701, 1013.9),
            ('3702', years_3702, 160.0),
            ('3703', years_3703, 4500.0),
            ('3704', years_3704, 1000.0),
        )
        for sid, years, base_val in annual_specs:
            # CBS returns observations newest-first.
            for yr in sorted(years, reverse=True):
                lines.append(f'{sid},Year,{yr}-01,{base_val + (yr - 1949)},1,1,'
                             f'{page_total_items}')
        for mid in extra_monthly_ids:
            lines.append(f'{mid},Month,2025-12,100.0,1,1,{page_total_items}')
        return ('\n'.join(lines) + '\n').encode('utf-8')

    def test_fetch_cbs_series_raw_csv_retries_on_truncated_3701_and_recovers_1949_1950(
            self):
        # Regression test for 2026-12-28 incident: attempt 1 returns 3700 for
        # 1949-2025 (77 rows) and 3701 truncated to 1951-2025 (75 rows).
        truncated_csv = self._build_population_2_1_1_1_csv(
            years_3700=range(1949, 2026),
            years_3701=range(1951, 2026),
        )
        complete_csv = self._build_population_2_1_1_1_csv(
            years_3700=range(1949, 2026),
            years_3701=range(1949, 2026),
        )
        resp_trunc = mock.MagicMock(content=truncated_csv)
        resp_full = mock.MagicMock(content=complete_csv)
        mock_session = mock.MagicMock()
        mock_session.get.side_effect = [resp_trunc, resp_full]

        with tempfile.TemporaryDirectory() as tmp_dir:
            dest_csv = os.path.join(tmp_dir, 'cbs_series_2_1_1_1.csv')
            byte_count = download_script.fetch_cbs_series_raw_csv(
                path_id='2,1,1,1',
                dest_path=dest_csv,
                session=mock_session,
            )
            self.assertEqual(mock_session.get.call_count, 2)
            self.assertEqual(byte_count, len(complete_csv))
            with open(dest_csv, 'rb') as fp:
                written = fp.read()
            self.assertEqual(written, complete_csv)
            self.assertIn(b'3701,Year,1949-01,', written)
            self.assertIn(b'3701,Year,1950-01,', written)

        # Future-year regression: even after CBS adds 2026 (so truncated 3701
        # spanning 1950-2026 still meets the 77-row floor), earliest-year anchor
        # ('1949') and paired-series parity against 3700 reject attempt 1.
        future_trunc_csv = self._build_population_2_1_1_1_csv(
            years_3700=range(1949, 2027),
            years_3701=range(1950, 2027),
            years_3703=range(1995, 2027),
            years_3704=range(1995, 2027),
        )
        future_full_csv = self._build_population_2_1_1_1_csv(
            years_3700=range(1949, 2027),
            years_3701=range(1949, 2027),
            years_3703=range(1995, 2027),
            years_3704=range(1995, 2027),
        )
        mock_session_future = mock.MagicMock()
        mock_session_future.get.side_effect = [
            mock.MagicMock(content=future_trunc_csv),
            mock.MagicMock(content=future_full_csv),
        ]
        with tempfile.TemporaryDirectory() as tmp_dir:
            dest_csv = os.path.join(tmp_dir, 'cbs_series_2_1_1_1_future.csv')
            download_script.fetch_cbs_series_raw_csv(
                path_id='2,1,1,1',
                dest_path=dest_csv,
                session=mock_session_future,
            )
            self.assertEqual(mock_session_future.get.call_count, 2)
            with open(dest_csv, 'rb') as fp:
                self.assertIn(b'3701,Year,1949-01,', fp.read())

    def test_fetch_cbs_series_raw_csv_rejects_missing_earliest_year_anchor(
            self):
        hdr = b'id,time_name,obs_time_period,obs_value\n'
        # Meets min_annual_rows=3, but missing required earliest year '1949'.
        resp_missing = mock.MagicMock(content=hdr +
                                      b'3701,Year,1953-01,1483.6\n'
                                      b'3701,Year,1952-01,1450.2\n'
                                      b'3701,Year,1951-01,1404.4\n')
        sess = mock.MagicMock()
        sess.get.return_value = resp_missing
        with tempfile.TemporaryDirectory() as tmp_dir:
            dest = os.path.join(tmp_dir, 'missing_earliest.csv')
            with self.assertRaisesRegex(
                    RuntimeError,
                    r"missing_earliest=\{'3701': \('1951', '1949'\)\}",
            ):
                download_script.fetch_cbs_series_raw_csv(
                    path_id='2,1,1,1',
                    dest_path=dest,
                    session=sess,
                    min_unique_series=1,
                    min_annual_rows={'3701': 3},
                    required_earliest_years={'3701': '1949'},
                    paired_series_year_parity=(),
                )
            self.assertEqual(sess.get.call_count, 3)
            self.assertFalse(os.path.exists(dest))

        # Backfilling an earlier year ('1948') alongside '1949' still passes.
        resp_backfill = mock.MagicMock(content=hdr +
                                       b'3701,Year,1950-01,1203.0\n'
                                       b'3701,Year,1949-01,1013.9\n'
                                       b'3701,Year,1948-01,716.7\n')
        sess_backfill = mock.MagicMock()
        sess_backfill.get.return_value = resp_backfill
        with tempfile.TemporaryDirectory() as tmp_dir:
            dest = os.path.join(tmp_dir, 'backfill_ok.csv')
            download_script.fetch_cbs_series_raw_csv(
                path_id='2,1,1,1',
                dest_path=dest,
                session=sess_backfill,
                min_unique_series=1,
                min_annual_rows={'3701': 3},
                required_earliest_years={'3701': '1949'},
                paired_series_year_parity=(),
            )
            self.assertEqual(sess_backfill.get.call_count, 1)

        # Cross-attempt merge recovers when attempt 2 supplies missing '1949'.
        resp_a1 = mock.MagicMock(content=hdr + b'3701,Year,1951-01,1404.4\n'
                                 b'3701,Year,1950-01,1203.0\n')
        resp_a2 = mock.MagicMock(content=hdr + b'3701,Year,1949-01,1013.9\n')
        sess_merge = mock.MagicMock()
        sess_merge.get.side_effect = [resp_a1, resp_a2]
        with tempfile.TemporaryDirectory() as tmp_dir:
            dest = os.path.join(tmp_dir, 'anchor_merged.csv')
            download_script.fetch_cbs_series_raw_csv(
                path_id='2,1,1,1',
                dest_path=dest,
                session=sess_merge,
                min_unique_series=1,
                min_annual_rows={'3701': 3},
                required_earliest_years={'3701': '1949'},
                paired_series_year_parity=(),
            )
            self.assertEqual(sess_merge.get.call_count, 2)
            with open(dest, 'rb') as fp:
                written = fp.read()
            self.assertIn(b'3701,Year,1949-01,1013.9', written)
            self.assertIn(b'3701,Year,1951-01,1404.4', written)

    def test_fetch_cbs_series_raw_csv_enforces_contiguous_years_and_allowed_gaps(
            self):
        hdr = b'id,time_name,obs_time_period,obs_value\n'

        # Future 2026 interior drop: 3701 has 77 rows (1949, 1951..2026) so it
        # satisfies min_annual_rows=77 and earliest='1949', yet is caught by the
        # contiguous-year check and recovered on retry.
        def _series_rows(sid: str, years: list[int]) -> bytes:
            return ''.join(
                f'{sid},Year,{yr}-01,{1000.0 + yr}\n'
                for yr in sorted(years, reverse=True)).encode('utf-8')

        years_missing_1950 = [1949, *range(1951, 2027)]
        years_full_2026 = list(range(1949, 2027))
        sess_pop = mock.MagicMock()
        sess_pop.get.side_effect = [
            mock.MagicMock(content=hdr +
                           _series_rows('3701', years_missing_1950)),
            mock.MagicMock(content=hdr + _series_rows('3701', years_full_2026)),
        ]
        with tempfile.TemporaryDirectory() as tmp_dir:
            dest = os.path.join(tmp_dir, 'contiguous_pop.csv')
            download_script.fetch_cbs_series_raw_csv(
                path_id='2,1,1,1',
                dest_path=dest,
                session=sess_pop,
                min_unique_series=1,
                min_annual_rows={'3701': 77},
                required_earliest_years={'3701': '1949'},
                paired_series_year_parity=(),
            )
            self.assertEqual(sess_pop.get.call_count, 2)
            with open(dest, 'rb') as fp:
                self.assertIn(b'3701,Year,1950-01,', fp.read())

        # Persistent interior gap on 2,3,1 (3751 drops 2021 while meeting
        # min_annual_rows=28 and earliest='1996') fails with missing_contiguous.
        years_3751_gap = [*range(1996, 2021), *range(2022, 2026)]
        sess_vital = mock.MagicMock()
        sess_vital.get.return_value = mock.MagicMock(
            content=hdr + _series_rows('3751', years_3751_gap))
        with tempfile.TemporaryDirectory() as tmp_dir:
            dest = os.path.join(tmp_dir, 'contiguous_vital.csv')
            with self.assertRaisesRegex(
                    RuntimeError,
                    r"missing_contiguous=\{'3751': \['2021'\]\}",
            ):
                download_script.fetch_cbs_series_raw_csv(
                    path_id='2,3,1',
                    dest_path=dest,
                    session=sess_vital,
                    min_unique_series=1,
                    min_annual_rows={'3751': 28},
                    required_earliest_years={'3751': '1996'},
                    paired_series_year_parity=(),
                )
            self.assertFalse(os.path.exists(dest))

        # 4,2,1 allows known historical CBS gaps (2017 & 2019 for 70001; 2019
        # for 70002), while rejecting any non-allowed gap (e.g. 2018 on 70001
        # or 2017 on 70002) even when static row floors are met via 2023.
        y70001_ok = [y for y in range(1950, 2023) if y not in (2017, 2019)]
        y70002_ok = [y for y in range(1950, 2023) if y != 2019]
        sess_cod_ok = mock.MagicMock()
        sess_cod_ok.get.return_value = mock.MagicMock(
            content=hdr + _series_rows('70001', y70001_ok) +
            _series_rows('70002', y70002_ok))
        with tempfile.TemporaryDirectory() as tmp_dir:
            download_script.fetch_cbs_series_raw_csv(
                path_id='4,2,1',
                dest_path=os.path.join(tmp_dir, 'cod_ok.csv'),
                session=sess_cod_ok,
                min_unique_series=2,
                min_annual_rows={
                    '70001': 71,
                    '70002': 72
                },
                required_earliest_years={
                    '70001': '1950',
                    '70002': '1950'
                },
                paired_series_year_parity=(),
            )
            self.assertEqual(sess_cod_ok.get.call_count, 1)

        y70001_bad = [
            y for y in range(1950, 2024) if y not in (2017, 2018, 2019)
        ]
        y70002_bad = [y for y in range(1950, 2024) if y not in (2017, 2019)]
        sess_cod_bad = mock.MagicMock()
        sess_cod_bad.get.return_value = mock.MagicMock(
            content=hdr + _series_rows('70001', y70001_bad) +
            _series_rows('70002', y70002_bad))
        with tempfile.TemporaryDirectory() as tmp_dir:
            with self.assertRaisesRegex(
                    RuntimeError,
                    r"missing_contiguous=\{'70001': \['2018'\], "
                    r"'70002': \['2017'\]\}",
            ):
                download_script.fetch_cbs_series_raw_csv(
                    path_id='4,2,1',
                    dest_path=os.path.join(tmp_dir, 'cod_bad.csv'),
                    session=sess_cod_bad,
                    min_unique_series=2,
                    min_annual_rows={
                        '70001': 71,
                        '70002': 72
                    },
                    required_earliest_years={
                        '70001': '1950',
                        '70002': '1950'
                    },
                    paired_series_year_parity=(),
                )

    def test_fetch_cbs_series_raw_csv_enforces_paired_series_year_parity(self):
        hdr = b'id,time_name,obs_time_period,obs_value\n'
        # Missing middle year '1950' in 3701 while both have '1949' and '1951'
        # (isolate parity by passing required_earliest_years={}).
        resp_mismatch = mock.MagicMock(content=hdr +
                                       b'3700,Year,1951-01,1577.8\n'
                                       b'3700,Year,1950-01,1370.1\n'
                                       b'3700,Year,1949-01,1173.9\n'
                                       b'3701,Year,1951-01,1404.4\n'
                                       b'3701,Year,1949-01,1013.9\n')
        sess = mock.MagicMock()
        sess.get.return_value = resp_mismatch
        with tempfile.TemporaryDirectory() as tmp_dir:
            dest = os.path.join(tmp_dir, 'parity_fail.csv')
            with self.assertRaisesRegex(
                    RuntimeError,
                    r"parity_mismatches=\{\('3700', '3701'\): "
                    r"\{'only_3700': \['1950'\], 'only_3701': \[\]\}\}",
            ):
                download_script.fetch_cbs_series_raw_csv(
                    path_id='2,1,1,1',
                    dest_path=dest,
                    session=sess,
                    min_unique_series=2,
                    min_annual_rows={
                        '3700': 2,
                        '3701': 2
                    },
                    required_earliest_years={},
                    paired_series_year_parity=(('3700', '3701'),),
                )
            self.assertEqual(sess.get.call_count, 3)
            self.assertFalse(os.path.exists(dest))

        # Staggered annual CBS release: 3700 (and 3703) have 2026 before 3701
        # (and 3704). Shared-range parity through min(max_a, max_b)=2025 passes.
        staggered_csv = self._build_population_2_1_1_1_csv(
            years_3700=range(1949, 2027),
            years_3701=range(1949, 2026),
            years_3703=range(1995, 2027),
            years_3704=range(1995, 2026),
        )
        sess_staggered = mock.MagicMock()
        sess_staggered.get.return_value = mock.MagicMock(content=staggered_csv)
        with tempfile.TemporaryDirectory() as tmp_dir:
            dest = os.path.join(tmp_dir, 'staggered_ok.csv')
            download_script.fetch_cbs_series_raw_csv(
                path_id='2,1,1,1',
                dest_path=dest,
                session=sess_staggered,
            )
            self.assertEqual(sess_staggered.get.call_count, 1)

        # Shared-range parity on ('3703', '3704') catches historical drop and
        # recovers on attempt 2.
        resp_pair_bad = mock.MagicMock(content=hdr +
                                       b'3703,Year,2025-01,7700.0\n'
                                       b'3703,Year,1996-01,4600.0\n'
                                       b'3703,Year,1995-01,4500.0\n'
                                       b'3704,Year,2025-01,2100.0\n'
                                       b'3704,Year,1995-01,1000.0\n')
        resp_pair_ok = mock.MagicMock(content=hdr +
                                      b'3703,Year,2025-01,7700.0\n'
                                      b'3703,Year,1996-01,4600.0\n'
                                      b'3703,Year,1995-01,4500.0\n'
                                      b'3704,Year,2025-01,2100.0\n'
                                      b'3704,Year,1996-01,1050.0\n'
                                      b'3704,Year,1995-01,1000.0\n')
        sess_retry = mock.MagicMock()
        sess_retry.get.side_effect = [resp_pair_bad, resp_pair_ok]
        with tempfile.TemporaryDirectory() as tmp_dir:
            dest = os.path.join(tmp_dir, 'parity_recover.csv')
            download_script.fetch_cbs_series_raw_csv(
                path_id='2,1,1,1',
                dest_path=dest,
                session=sess_retry,
                min_unique_series=2,
                min_annual_rows={},
                required_earliest_years={},
                paired_series_year_parity=(('3703', '3704'),),
            )
            self.assertEqual(sess_retry.get.call_count, 2)

        # Production defaults enforce 3702 (1949-1993) parity against 3700/3701.
        trunc_3702_csv = self._build_population_2_1_1_1_csv(
            years_3700=range(1949, 2026),
            years_3701=range(1949, 2026),
            years_3702=range(1951, 1994),
        )
        sess_3702 = mock.MagicMock()
        sess_3702.get.return_value = mock.MagicMock(content=trunc_3702_csv)
        with tempfile.TemporaryDirectory() as tmp_dir:
            with self.assertRaisesRegex(
                    RuntimeError,
                    r"\('3700', '3702'\): \{'only_3700': \['1949', '1950'\], "
                    r"'only_3702': \[\]\}",
            ):
                download_script.fetch_cbs_series_raw_csv(
                    path_id='2,1,1,1',
                    dest_path=os.path.join(tmp_dir, 'parity_3702.csv'),
                    session=sess_3702,
                )

        # Both paired series absent must NOT vacuously pass parity.
        resp_other_only = mock.MagicMock(content=hdr +
                                         b'3702,Year,1949-01,160.0\n')
        sess_empty = mock.MagicMock()
        sess_empty.get.return_value = resp_other_only
        with tempfile.TemporaryDirectory() as tmp_dir:
            with self.assertRaisesRegex(
                    RuntimeError, r"parity_mismatches=\{\('3700', '3701'\)"):
                download_script.fetch_cbs_series_raw_csv(
                    path_id='2,1,1,1',
                    dest_path=os.path.join(tmp_dir, 'parity_empty.csv'),
                    session=sess_empty,
                    min_unique_series=1,
                    min_annual_rows={},
                    required_earliest_years={},
                    paired_series_year_parity=(('3700', '3701'),),
                )

    def test_fetch_cbs_series_raw_csv_validates_page_total_items(self):
        hdr = (b'id,time_name,obs_time_period,obs_value,page_current_page,'
               b'page_last_page,page_total_items\n')

        # When req_annual_rows is set (production defaults for 2,1,1,1),
        # dropping unused monthly series (11/13) logs a warning but succeeds on
        # attempt 1 because all 5 consumed annual series are complete.
        partial_unused_only = self._build_population_2_1_1_1_csv(
            years_3700=range(1949, 2026),
            years_3701=range(1949, 2026),
            extra_monthly_ids=('3711', '3712', '3763', '3764', '3765', '3771'),
            page_total_items=13,
        )
        sess_unused = mock.MagicMock()
        sess_unused.get.return_value = mock.MagicMock(
            content=partial_unused_only)
        with tempfile.TemporaryDirectory() as tmp_dir:
            dest = os.path.join(tmp_dir, 'unused_omitted_ok.csv')
            with mock.patch.object(download_script.logging,
                                   'warning') as mock_warn:
                download_script.fetch_cbs_series_raw_csv(
                    path_id='2,1,1,1',
                    dest_path=dest,
                    session=sess_unused,
                )
            self.assertEqual(sess_unused.get.call_count, 1)
            self.assertTrue(
                any('page_total_items=13' in (c.args[0] % c.args[1:])
                    for c in mock_warn.call_args_list))

        # When req_annual_rows is set and a consumed series (3701) is dropped
        # alongside an unused series (Live Probe 1: 11/13), it still retries.
        dropped_3701_csv = self._build_population_2_1_1_1_csv(
            years_3700=range(1949, 2026),
            years_3701=range(0),
            extra_monthly_ids=('3711', '3712', '3763', '3764', '3765', '3771',
                               '3772'),
            page_total_items=13,
        )
        full_13 = self._build_population_2_1_1_1_csv(
            years_3700=range(1949, 2026),
            years_3701=range(1949, 2026),
            page_total_items=13,
        )
        sess_consumed_drop = mock.MagicMock()
        sess_consumed_drop.get.side_effect = [
            mock.MagicMock(content=dropped_3701_csv),
            mock.MagicMock(content=full_13),
        ]
        with tempfile.TemporaryDirectory() as tmp_dir:
            dest = os.path.join(tmp_dir, 'consumed_drop_recover.csv')
            download_script.fetch_cbs_series_raw_csv(
                path_id='2,1,1,1',
                dest_path=dest,
                session=sess_consumed_drop,
            )
            self.assertEqual(sess_consumed_drop.get.call_count, 2)
            with open(dest, 'rb') as fp:
                self.assertEqual(fp.read(), full_13)

        # Shrinking page_total_items across attempts (e.g. retired unused
        # series 13 -> 12) does not abort recovery when req_annual_rows is set.
        shrunk_complete_12 = self._build_population_2_1_1_1_csv(
            years_3700=range(1949, 2026),
            years_3701=range(1949, 2026),
            extra_monthly_ids=('3711', '3712', '3763', '3764', '3765', '3771',
                               '3772'),
            page_total_items=12,
        )
        sess_retired_unused = mock.MagicMock()
        sess_retired_unused.get.side_effect = [
            mock.MagicMock(content=dropped_3701_csv),
            mock.MagicMock(content=shrunk_complete_12),
        ]
        with tempfile.TemporaryDirectory() as tmp_dir:
            dest = os.path.join(tmp_dir, 'retired_unused_ok.csv')
            download_script.fetch_cbs_series_raw_csv(
                path_id='2,1,1,1',
                dest_path=dest,
                session=sess_retired_unused,
            )
            self.assertEqual(sess_retired_unused.get.call_count, 2)

        # When req_annual_rows is empty, single-page omission retries and
        # persistent omission fails with 11/13 count in RuntimeError.
        sess_retry = mock.MagicMock()
        sess_retry.get.side_effect = [
            mock.MagicMock(content=partial_unused_only),
            mock.MagicMock(content=full_13),
        ]
        with tempfile.TemporaryDirectory() as tmp_dir:
            dest = os.path.join(tmp_dir, 'total_items_recover.csv')
            download_script.fetch_cbs_series_raw_csv(
                path_id='2,1,1,1',
                dest_path=dest,
                session=sess_retry,
                min_annual_rows={},
                required_earliest_years={},
                paired_series_year_parity=(),
            )
            self.assertEqual(sess_retry.get.call_count, 2)
            with open(dest, 'rb') as fp:
                self.assertEqual(fp.read(), full_13)

        sess_fail = mock.MagicMock()
        sess_fail.get.return_value = mock.MagicMock(content=partial_unused_only)
        with tempfile.TemporaryDirectory() as tmp_dir:
            dest = os.path.join(tmp_dir, 'total_items_fail.csv')
            with self.assertRaisesRegex(RuntimeError,
                                        r'returned only 11/13 series'):
                download_script.fetch_cbs_series_raw_csv(
                    path_id='2,1,1,1',
                    dest_path=dest,
                    session=sess_fail,
                    min_annual_rows={},
                    required_earliest_years={},
                    paired_series_year_parity=(),
                )
            self.assertEqual(sess_fail.get.call_count, 3)
            self.assertFalse(os.path.exists(dest))

        # Invalid, conflicting, ragged, or exceeded page_total_items are rejected.
        bad_payloads = (
            hdr + b'3700,Year,2024-01,100,1,1,0\n',
            hdr + '3700,Year,2024-01,100,1,1,²\n'.encode('utf-8'),
            hdr + b'3700,Year,2024-01,100,1,1,2\n3701,Year,2024-01,90,1,1,3\n',
            hdr + b'3700,Year,2024-01,100,1,1,2\n3701,Year,2024-01,90,1,1,\n',
            hdr + b'3700,Year,2024-01,100,1,1,1\n3701,Year,2024-01,90,1,1,1\n',
        )
        for idx, payload in enumerate(bad_payloads):
            sess_bad = mock.MagicMock()
            sess_bad.get.return_value = mock.MagicMock(content=payload)
            with tempfile.TemporaryDirectory() as tmp_dir:
                with self.assertRaises(RuntimeError, msg=f'case {idx}'):
                    download_script.fetch_cbs_series_raw_csv(
                        path_id='2,1,1,1',
                        dest_path=os.path.join(tmp_dir, f'bad_{idx}.csv'),
                        session=sess_bad,
                        min_unique_series=1,
                        min_annual_rows={},
                        required_earliest_years={},
                        paired_series_year_parity=(),
                    )

        # Shrinking page_total_items across attempts (3 -> 2) is rejected when
        # req_annual_rows is empty.
        a1_3 = mock.MagicMock(content=hdr + b'3700,Year,2024-01,100,1,1,3\n'
                              b'3701,Year,2024-01,90,1,1,3\n')
        a2_2 = mock.MagicMock(content=hdr + b'3700,Year,2024-01,100,1,1,2\n'
                              b'3701,Year,2024-01,90,1,1,2\n')
        sess_shrink = mock.MagicMock()
        sess_shrink.get.side_effect = [a1_3, a2_2, a2_2]
        with tempfile.TemporaryDirectory() as tmp_dir:
            with self.assertRaisesRegex(RuntimeError,
                                        r'returned only 2/3 series'):
                download_script.fetch_cbs_series_raw_csv(
                    path_id='2,1,1,1',
                    dest_path=os.path.join(tmp_dir, 'shrink_total.csv'),
                    session=sess_shrink,
                    min_unique_series=1,
                    min_annual_rows={},
                    required_earliest_years={},
                    paired_series_year_parity=(),
                )

        # Multi-page response where total unique series equals page_total_items succeeds.
        p1 = mock.MagicMock(content=hdr + b'3700,Year,2024-01,100,1,2,3\n'
                            b'3701,Year,2024-01,90,1,2,3\n')
        p2 = mock.MagicMock(content=hdr + b'3702,Year,1993-01,10,2,2,3\n')
        sess_multi = mock.MagicMock()
        sess_multi.get.side_effect = [p1, p2]
        with tempfile.TemporaryDirectory() as tmp_dir:
            dest = os.path.join(tmp_dir, 'multi_total_ok.csv')
            download_script.fetch_cbs_series_raw_csv(
                path_id='2,1,1,1',
                dest_path=dest,
                session=sess_multi,
                min_unique_series=3,
                min_annual_rows={},
                required_earliest_years={},
                paired_series_year_parity=(),
            )
            self.assertEqual(sess_multi.get.call_count, 2)
            self.assertTrue(os.path.exists(dest))

    def _make_response(
        self,
        status_code: int,
        content: bytes,
        url: str = 'https://apis.cbs.gov.il/series/data/path',
    ) -> download_script.requests.Response:
        resp = download_script.requests.Response()
        resp.status_code = status_code
        resp.url = url
        resp._content = content  # pylint: disable=protected-access
        resp.encoding = 'utf-8'
        return resp

    def test_raw_responses_archived_before_checks_for_cbs_series(self):
        # Attempt 1 returns truncated 3701 (75 rows), attempt 2 returns full
        # 77 rows. Both per-attempt responses must be preserved in
        # raw_responses/ while canonical dest_csv holds only the valid result.
        truncated_csv = self._build_population_2_1_1_1_csv(
            years_3700=range(1949, 2026),
            years_3701=range(1951, 2026),
        )
        complete_csv = self._build_population_2_1_1_1_csv(
            years_3700=range(1949, 2026),
            years_3701=range(1949, 2026),
        )
        sess_retry = mock.MagicMock()
        sess_retry.get.side_effect = [
            self._make_response(200, truncated_csv),
            self._make_response(200, complete_csv),
        ]
        with tempfile.TemporaryDirectory() as tmp_dir:
            dest_csv = os.path.join(tmp_dir, 'cbs_series_2_1_1_1.csv')
            download_script.fetch_cbs_series_raw_csv(
                path_id='2,1,1,1',
                dest_path=dest_csv,
                session=sess_retry,
            )
            raw_dir = os.path.join(tmp_dir,
                                   download_script.RAW_RESPONSES_SUBDIR)
            raw_a1 = os.path.join(
                raw_dir, 'cbs_series_2_1_1_1_attempt1_page1_http200.csv')
            raw_a2 = os.path.join(
                raw_dir, 'cbs_series_2_1_1_1_attempt2_page1_http200.csv')
            with open(raw_a1, 'rb') as fp:
                self.assertEqual(fp.read(), truncated_csv)
            with open(raw_a2, 'rb') as fp:
                self.assertEqual(fp.read(), complete_csv)
            with open(dest_csv, 'rb') as fp:
                self.assertEqual(fp.read(), complete_csv)

        # Permanent HTTP 404 body must be saved before HTTPError is raised,
        # without creating canonical dest_csv.
        body_404 = b'<!DOCTYPE html><html><body>Not Found</body></html>'
        sess_404 = mock.MagicMock()
        sess_404.get.return_value = self._make_response(404, body_404)
        with tempfile.TemporaryDirectory() as tmp_dir:
            dest_csv = os.path.join(tmp_dir, 'cbs_series_2_1_1_1.csv')
            with self.assertRaises(download_script.requests.HTTPError):
                download_script.fetch_cbs_series_raw_csv(
                    path_id='2,1,1,1',
                    dest_path=dest_csv,
                    session=sess_404,
                )
            self.assertFalse(os.path.exists(dest_csv))
            raw_404 = os.path.join(
                tmp_dir,
                download_script.RAW_RESPONSES_SUBDIR,
                'cbs_series_2_1_1_1_attempt1_page1_http404.html',
            )
            with open(raw_404, 'rb') as fp:
                self.assertEqual(fp.read(), body_404)

        # Mixed failures across 3 attempts (HTTP 500 error body, HTTP 200 HTML
        # WAF body, HTTP 200 empty body) must all be saved before raising.
        body_500 = b'<html>500 Internal Server Error</html>'
        body_waf = b'<!doctype html><html>WAF Challenge</html>'
        sess_fail = mock.MagicMock()
        sess_fail.get.side_effect = [
            self._make_response(500, body_500),
            self._make_response(200, body_waf),
            self._make_response(200, b''),
        ]
        with tempfile.TemporaryDirectory() as tmp_dir:
            dest_csv = os.path.join(tmp_dir, 'cbs_series_2_1_1_1.csv')
            with self.assertRaises(RuntimeError):
                download_script.fetch_cbs_series_raw_csv(
                    path_id='2,1,1,1',
                    dest_path=dest_csv,
                    session=sess_fail,
                )
            self.assertFalse(os.path.exists(dest_csv))
            raw_dir = os.path.join(tmp_dir,
                                   download_script.RAW_RESPONSES_SUBDIR)
            with open(
                    os.path.join(
                        raw_dir,
                        'cbs_series_2_1_1_1_attempt1_page1_http500.html'),
                    'rb') as fp:
                self.assertEqual(fp.read(), body_500)
            with open(
                    os.path.join(
                        raw_dir,
                        'cbs_series_2_1_1_1_attempt2_page1_http200.html'),
                    'rb') as fp:
                self.assertEqual(fp.read(), body_waf)
            with open(
                    os.path.join(
                        raw_dir,
                        'cbs_series_2_1_1_1_attempt3_page1_http200.csv'),
                    'rb') as fp:
                self.assertEqual(fp.read(), b'')

    def test_raw_responses_archived_before_checks_for_census_json_and_mifkad_xls(
            self):
        # BoardsGenerator JSON: attempt 1 malformed JSON, attempt 2 empty
        # Groups, attempt 3 HTTP 503 HTML body -> all 3 archived before raising.
        bad_json = b'{not valid json'
        empty_groups = b'{"Groups": []}'
        body_503 = b'<html>Service Unavailable</html>'
        sess_json = mock.MagicMock()
        sess_json.get.side_effect = [
            self._make_response(200, bad_json,
                                download_script.CBS_BOARDSGENERATOR_CENSUS_URL),
            self._make_response(200, empty_groups,
                                download_script.CBS_BOARDSGENERATOR_CENSUS_URL),
            self._make_response(503, body_503,
                                download_script.CBS_BOARDSGENERATOR_CENSUS_URL),
        ]
        with tempfile.TemporaryDirectory() as tmp_dir:
            with self.assertRaises(RuntimeError):
                download_script.fetch_cbs_boardsgenerator_census_raw_json(
                    output_dir=tmp_dir,
                    session=sess_json,
                )
            self.assertFalse(
                os.path.exists(
                    os.path.join(tmp_dir,
                                 download_script.CBS_RAW_YISHUV_CENSUS_JSON)))
            raw_dir = os.path.join(tmp_dir,
                                   download_script.RAW_RESPONSES_SUBDIR)
            with open(
                    os.path.join(
                        raw_dir,
                        'cbs_yishuv_census_2008_Machoz_999_attempt1_http200.json'
                    ), 'rb') as fp:
                self.assertEqual(fp.read(), bad_json)
            with open(
                    os.path.join(
                        raw_dir,
                        'cbs_yishuv_census_2008_Machoz_999_attempt2_http200.json'
                    ), 'rb') as fp:
                self.assertEqual(fp.read(), empty_groups)
            with open(
                    os.path.join(
                        raw_dir,
                        'cbs_yishuv_census_2008_Machoz_999_attempt3_http503.html'
                    ), 'rb') as fp:
                self.assertEqual(fp.read(), body_503)

        # Mifkad XLS: attempt 1 HTTP 200 HTML WAF, attempt 2 valid XLS -> both
        # archived in raw_responses/ and canonical dest_xls has valid XLS.
        waf_html = b'<!DOCTYPE html><html>WAF Blocked</html>'
        valid_xls = b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1valid_xls'
        sess_xls = mock.MagicMock()
        sess_xls.get.side_effect = [
            self._make_response(
                200, waf_html,
                f'{download_script.CBS_MIFKAD_BASE_URL}/dem1_2.xls'),
            self._make_response(
                200, valid_xls,
                f'{download_script.CBS_MIFKAD_BASE_URL}/dem1_2.xls'),
        ]
        with tempfile.TemporaryDirectory() as tmp_dir:
            dest_xls = os.path.join(tmp_dir, 'dem1_2.xls')
            byte_count = download_script.fetch_cbs_mifkad_table_raw(
                xls_name='dem1_2.xls',
                dest_path=dest_xls,
                session=sess_xls,
            )
            self.assertEqual(byte_count, len(valid_xls))
            raw_dir = os.path.join(tmp_dir,
                                   download_script.RAW_RESPONSES_SUBDIR)
            with open(
                    os.path.join(raw_dir,
                                 'cbs_mifkad_dem1_2_attempt1_http200.html'),
                    'rb') as fp:
                self.assertEqual(fp.read(), waf_html)
            with open(
                    os.path.join(raw_dir,
                                 'cbs_mifkad_dem1_2_attempt2_http200.xls'),
                    'rb') as fp:
                self.assertEqual(fp.read(), valid_xls)
            with open(dest_xls, 'rb') as fp:
                self.assertEqual(fp.read(), valid_xls)

        # Mifkad XLS: HTTP 404 body saved before raising HTTPError.
        body_404 = b'<html>404 Missing XLS</html>'
        sess_xls_404 = mock.MagicMock()
        sess_xls_404.get.return_value = self._make_response(
            404, body_404, f'{download_script.CBS_MIFKAD_BASE_URL}/dem1_2.xls')
        with tempfile.TemporaryDirectory() as tmp_dir:
            dest_xls = os.path.join(tmp_dir, 'dem1_2.xls')
            with self.assertRaises(download_script.requests.HTTPError):
                download_script.fetch_cbs_mifkad_table_raw(
                    xls_name='dem1_2.xls',
                    dest_path=dest_xls,
                    session=sess_xls_404,
                )
            self.assertFalse(os.path.exists(dest_xls))
            raw_404 = os.path.join(
                tmp_dir,
                download_script.RAW_RESPONSES_SUBDIR,
                'cbs_mifkad_dem1_2_attempt1_http404.html',
            )
            with open(raw_404, 'rb') as fp:
                self.assertEqual(fp.read(), body_404)

    def test_download_all_cleans_stale_raw_responses_and_preserves_on_failure(
            self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            raw_dir = os.path.join(tmp_dir,
                                   download_script.RAW_RESPONSES_SUBDIR)
            os.makedirs(raw_dir)
            stale_raw = os.path.join(raw_dir, 'stale_attempt1_http500.html')
            with open(stale_raw, 'wb') as fp:
                fp.write(b'stale')

            def _fake_series_fail(output_dir, raw_responses_dir=None):
                del output_dir
                with open(
                        os.path.join(raw_responses_dir,
                                     'new_failure_http500.html'), 'wb') as fp:
                    fp.write(b'new_error_body')
                raise RuntimeError('series failed')

            with mock.patch.object(download_script,
                                   'fetch_cbs_series_datasets_raw',
                                   side_effect=_fake_series_fail):
                with self.assertRaises(RuntimeError):
                    download_script.download_all(tmp_dir, max_workers=1)

            self.assertFalse(os.path.exists(stale_raw))
            with open(os.path.join(raw_dir, 'new_failure_http500.html'),
                      'rb') as fp:
                self.assertEqual(fp.read(), b'new_error_body')

    def test_manifest_source_files_includes_raw_responses_glob(self):
        manifest_path = os.path.join(_SCRIPT_DIR, 'manifest.json')
        with open(manifest_path, 'r', encoding='utf-8') as fp:
            manifest = json.load(fp)
        source_files = manifest['import_specifications'][0]['source_files']
        self.assertIn('input_files/raw_responses/*', source_files)

    def test_logged_urls_and_errors_are_redacted_and_main_installs_filter(self):
        secret_key = 'demo_secret_key_12345'
        secret_tok = 'demo_secret_tok_67890'
        url_with_secret = (
            f'https://apis.cbs.gov.il/series/data/path?api_key={secret_key}')
        err_resp = self._make_response(
            404,
            b'<html>Not Found</html>',
            url=f'{url_with_secret}&token={secret_tok}',
        )
        sess = mock.MagicMock()
        sess.get.return_value = err_resp

        logged_messages: list[str] = []

        def _capture(msg, *args):
            logged_messages.append(msg % args if args else str(msg))

        with (tempfile.TemporaryDirectory() as tmp_dir,
              mock.patch.object(download_script, 'CBS_SERIES_API_URL',
                                url_with_secret),
              mock.patch.object(download_script.logging,
                                'info',
                                side_effect=_capture),
              mock.patch.object(download_script.logging,
                                'warning',
                                side_effect=_capture),
              mock.patch.object(download_script.logging,
                                'error',
                                side_effect=_capture)):
            with self.assertRaises(download_script.requests.HTTPError):
                download_script.fetch_cbs_series_raw_csv(
                    path_id='2,1,1,1',
                    dest_path=os.path.join(tmp_dir, 's.csv'),
                    session=sess,
                )

        self.assertTrue(logged_messages)
        for msg in logged_messages:
            self.assertNotIn(secret_key, msg)
            self.assertNotIn(secret_tok, msg)
        self.assertTrue(
            any('api_key=[REDACTED]' in msg for msg in logged_messages))
        self.assertTrue(
            any('token=[REDACTED]' in msg for msg in logged_messages))

        # Verify RuntimeError also redacts sensitive URL parameters.
        sess_mifkad = mock.MagicMock()
        sess_mifkad.get.return_value = self._make_response(
            200,
            b'<!DOCTYPE html><html>WAF</html>',
            url=
            f'https://boardsgenerator.cbs.gov.il/Resources/Mifkad/tables/dem1_2.xls?api_key={secret_key}',
        )
        with (tempfile.TemporaryDirectory() as tmp_dir,
              mock.patch.object(
                  download_script, 'CBS_MIFKAD_BASE_URL',
                  f'https://boardsgenerator.cbs.gov.il/Resources/Mifkad/tables?api_key={secret_key}'
              )):
            with self.assertRaises(RuntimeError) as ctx:
                download_script.fetch_cbs_mifkad_table_raw(
                    xls_name='dem1_2.xls',
                    dest_path=os.path.join(tmp_dir, 'dem1_2.xls'),
                    session=sess_mifkad,
                )
            self.assertNotIn(secret_key, str(ctx.exception))
            self.assertIn('[REDACTED]', str(ctx.exception))

        # Verify main() installs the redacting filter before downloading.
        with (mock.patch.object(download_script, '_install_redacting_filter') as
              mock_install, mock.patch.object(download_script,
                                              'download_all') as mock_dl):
            download_script.main(['--output_dir', '/tmp/fake_israel_dir'])
        mock_install.assert_called_once()
        mock_dl.assert_called_once_with('/tmp/fake_israel_dir', max_workers=3)

        # Verify _install_redacting_filter attaches SecretRedactingFilter even
        # when util.log_util is unavailable.
        with mock.patch.dict(sys.modules, {'util.log_util': None}):
            download_script._install_redacting_filter()
        root_filters = download_script.py_logging.getLogger().filters
        self.assertTrue(
            any(
                isinstance(f, download_script.redaction.SecretRedactingFilter)
                for f in root_filters))


if __name__ == '__main__':
    unittest.main()
