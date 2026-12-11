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
"""Unit tests for CDC WONDER Underlying Cause of Death downloader."""

import datetime
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

import duckdb
import pandas as pd
import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    from statvar_imports.us_cdc.mortality_underlying_cause import download
except ModuleNotFoundError:
    import download


class DownloadTest(unittest.TestCase):

    def test_parse_year_list_range(self):
        self.assertEqual(download.parse_year_list("2021-2024"),
                         ["2021", "2022", "2023", "2024"])

    def test_parse_year_list_comma(self):
        self.assertEqual(download.parse_year_list("2024, 2021, 2023, 2021"),
                         ["2021", "2023", "2024"])

    def test_parse_year_list_invalid_raises(self):
        with self.assertRaises(ValueError):
            download.parse_year_list("")
        with self.assertRaises(ValueError):
            download.parse_year_list("2025-2021")
        with self.assertRaises(ValueError):
            download.parse_year_list("2021,abc")

    def test_save_tsv_as_csv_strips_total_and_footers(self):
        raw_tsv = (
            "Notes\tYear\tYear Code\tICD-10 113 Cause List Code\tDeaths\n"
            "\t2024\t2024\tGR113-010\t40057\n"
            "Total\t\t\t\t3072666\n"
            "---\n"
            "Query Parameters:\n"
            "Caveats:\n")
        with tempfile.TemporaryDirectory() as temp_dir:
            output_csv = os.path.join(temp_dir, "country.csv")
            rows = download.save_tsv_as_csv(raw_tsv, output_csv)

            self.assertEqual(rows, 2)
            lines = Path(output_csv).read_text(encoding="utf-8").splitlines()
            self.assertEqual(
                lines,
                [
                    "Notes,Year,Year Code,ICD-10 113 Cause List Code,Deaths",
                    ",2024,2024,GR113-010,40057",
                ],
            )

    def test_save_tsv_as_csv_total_only_raises_and_cleans_tmp(self):
        raw_tsv = ("Notes\tYear\tDeaths\n"
                   "Total\t\t100\n"
                   "---\n"
                   "Caveats:\n")
        with tempfile.TemporaryDirectory() as temp_dir:
            output_csv = os.path.join(temp_dir, "empty.csv")
            with self.assertRaises(ValueError):
                download.save_tsv_as_csv(raw_tsv, output_csv)
            self.assertFalse(os.path.exists(output_csv))
            self.assertFalse(os.path.exists(f"{output_csv}.tmp"))

    def test_build_post_data_all_nine_slices(self):
        downloader = download.CdcWonderMortalityDownloader()
        downloader.base_post_data = [
            ("B_1", "old"),
            ("B_2", "old"),
            ("B_3", "old"),
            ("B_4", "old"),
            ("B_5", "old"),
            ("F_D158.V9", "*All*"),
            ("F_D158.V1", "*All*"),
            ("O_rate_per", "100000"),
        ]

        self.assertEqual(len(download.SLICE_SPECS), 9)
        for spec in download.SLICE_SPECS:
            fips = ["10"] if spec.level == "county" else None
            payload = downloader._build_post_data(
                group_bys=spec.group_bys,
                years=["2021", "2024"],
                state_fips=fips,
            )
            payload_dict = dict(payload)
            for idx in range(5):
                expected = (spec.group_bys[idx]
                            if idx < len(spec.group_bys) else "*None*")
                self.assertEqual(payload_dict[f"B_{idx + 1}"], expected,
                                 spec.name)
            self.assertEqual(payload_dict["action-Export Results"],
                             "Export Results")
            self.assertEqual([v for k, v in payload if k == "F_D158.V1"],
                             ["2021", "2024"])
            if fips:
                self.assertEqual([v for k, v in payload if k == "F_D158.V9"],
                                 ["10"])
            else:
                self.assertEqual([v for k, v in payload if k == "F_D158.V9"],
                                 ["*All*"])

    def test_build_post_data_injects_all_states_when_missing_from_base(self):
        downloader = download.CdcWonderMortalityDownloader()
        downloader.base_post_data = [
            ("B_1", "old"),
            ("O_rate_per", "100000"),
        ]
        payload = downloader._build_post_data(
            group_bys=["D158.V1"],
            years=["2024"],
            state_fips=None,
        )
        self.assertEqual([v for k, v in payload if k == "F_D158.V9"], ["*All*"])

    @mock.patch.object(download.requests, "Session")
    def test_init_session_discovers_available_years(self, mock_session_cls):
        mock_session = mock.MagicMock()
        mock_session_cls.return_value = mock_session

        mock_res1 = mock.MagicMock()
        mock_res1.status_code = 200
        mock_res1.text = (
            '<form id="wonderform" action="/controller/datarequest/D158">'
            '<input type="hidden" name="stage" value="about"/></form>')
        mock_res1.raise_for_status.return_value = None

        mock_res2 = mock.MagicMock()
        mock_res2.status_code = 200
        mock_res2.text = """
        <form id="wonderform" action="/controller/datarequest/D158;jsessionid=ABC">
            <input type="hidden" name="B_1" value="D158.V10-level1"/>
            <select name="F_D158.V1">
                <option value="*All*">All</option>
                <option value="2021">2021</option>
                <option value="2022">2022</option>
                <option value="2023">2023</option>
                <option value="2024">2024</option>
                <option value="2025">2025</option>
            </select>
        </form>
        """
        mock_res2.raise_for_status.return_value = None
        mock_session.get.return_value = mock_res1
        mock_session.post.return_value = mock_res2

        downloader = download.CdcWonderMortalityDownloader()
        downloader.init_session()

        self.assertIn("jsessionid=ABC", downloader.action_url)
        self.assertEqual(downloader.available_years,
                         ["2021", "2022", "2023", "2024", "2025"])
        self.assertEqual(
            downloader.filter_available_years(
                ["2021", "2024", "2025", "2026", "2027"]),
            ["2021", "2024", "2025"],
        )

    def test_filter_available_years_raises_on_unmatched_years(self):
        downloader = download.CdcWonderMortalityDownloader()
        downloader.available_years = ["2021", "2022", "2023", "2024"]
        with self.assertRaises(ValueError):
            downloader.filter_available_years(["2028"])
        with self.assertRaises(ValueError):
            downloader.filter_available_years(["2027", "2028"])

    @mock.patch.object(download.requests, "Session")
    def test_init_session_fails_fast_on_value_error(self, mock_session_cls):
        mock_session = mock.MagicMock()
        mock_session_cls.return_value = mock_session

        mock_res = mock.MagicMock()
        mock_res.status_code = 200
        mock_res.text = "<html><body>Unexpected layout</body></html>"
        mock_res.raise_for_status.return_value = None
        mock_session.get.return_value = mock_res

        downloader = download.CdcWonderMortalityDownloader()
        with self.assertRaises(ValueError):
            downloader.init_session()
        self.assertEqual(mock_session.get.call_count, 1)

    @mock.patch.object(download.time, "sleep")
    @mock.patch.object(download.CdcWonderMortalityDownloader, "init_session")
    def test_execute_query_429_default_cooldown(self, mock_init, mock_sleep):
        downloader = download.CdcWonderMortalityDownloader()
        downloader.action_url = "https://wonder.cdc.gov/test"
        downloader.base_post_data = [("B_1", "D158.V1-level1")]

        mock_res_429 = mock.MagicMock()
        mock_res_429.status_code = 429
        mock_res_429.headers = {}
        mock_res_429.text = "Too Many Requests"

        mock_res_200 = mock.MagicMock()
        mock_res_200.status_code = 200
        mock_res_200.text = "Notes\tYear\tICD-10 113 Cause List Code\n"
        mock_res_200.raise_for_status.return_value = None

        downloader.session.post = mock.MagicMock(
            side_effect=[mock_res_429, mock_res_200])

        result = downloader.execute_query(
            group_bys=("D158.V1-level1", "D158.V4"),
            years=["2024"],
            max_retries=2,
        )
        self.assertIn("ICD-10 113 Cause List Code", result)
        mock_sleep.assert_called_once_with(download.RATE_LIMIT_COOLDOWN_SECONDS)
        mock_init.assert_called_once()

    @mock.patch.object(download.time, "sleep")
    @mock.patch.object(download.CdcWonderMortalityDownloader, "init_session")
    def test_execute_query_403_renews_session(self, mock_init, mock_sleep):
        downloader = download.CdcWonderMortalityDownloader()
        downloader.action_url = "https://wonder.cdc.gov/test"
        downloader.base_post_data = [("B_1", "D158.V1-level1")]

        mock_res_403 = mock.MagicMock()
        mock_res_403.status_code = 403
        mock_res_403.text = "Session expired"

        mock_res_200 = mock.MagicMock()
        mock_res_200.status_code = 200
        mock_res_200.text = "Notes\tState Code\tDeaths\n"
        mock_res_200.raise_for_status.return_value = None

        downloader.session.post = mock.MagicMock(
            side_effect=[mock_res_403, mock_res_200])

        result = downloader.execute_query(
            group_bys=("D158.V9-level1", "D158.V1-level1", "D158.V4"),
            years=["2024"],
            max_retries=2,
        )
        self.assertIn("State Code", result)
        mock_init.assert_called_once()
        mock_sleep.assert_not_called()

    @mock.patch.object(download.time, "sleep")
    @mock.patch.object(download.CdcWonderMortalityDownloader, "execute_query")
    def test_download_slice_chunks_fallback_to_single_years(
            self, mock_query, mock_sleep):
        spec = download.SLICE_SPECS_BY_NAME["county"]

        def query_side_effect(group_bys, years, state_fips=None, **kwargs):
            if len(years) > 1:
                return "<html>Too much data. Simplify your filters.</html>"
            return f"Notes\tCounty Code\tYear\n\t01001\t{years[0]}\n"

        mock_query.side_effect = query_side_effect
        downloader = download.CdcWonderMortalityDownloader(delay=0.0)
        results = downloader.download_slice_chunks(
            slice_spec=spec,
            years=["2021", "2022", "2023"],
            state_fips=["01"],
            initial_chunk_years=None,
        )
        self.assertEqual([label for label, _ in results],
                         ["2021", "2022", "2023"])

    @mock.patch.object(download.storage, "Client")
    def test_sync_gcs_csv_prefix_atomic_copy_and_stale_cleanup(
            self, mock_client_cls):
        with tempfile.TemporaryDirectory() as temp_dir:
            input_dir = os.path.join(temp_dir, "input_files")
            os.makedirs(input_dir)
            stale_file = Path(input_dir) / "stale_old.csv"
            stale_file.write_text("stale,data\n1,2\n", encoding="utf-8")

            mock_client = mock.MagicMock()
            mock_client_cls.return_value = mock_client

            i_blob = mock.MagicMock()
            i_blob.name = f"{download.GCS_INPUT_PREFIX}/ucd_d158_country.csv"

            def fake_download(dest_filename, timeout=300):
                Path(dest_filename).write_text(
                    "col1,col2\nval1,val2\n",
                    encoding="utf-8",
                )

            i_blob.download_to_filename.side_effect = fake_download
            mock_client.list_blobs.return_value = [i_blob]

            i_paths = download.sync_gcs_csv_prefix(
                gcs_bucket=download.GCS_BUCKET_NAME,
                gcs_prefix=download.GCS_INPUT_PREFIX,
                dest_dir=input_dir,
            )
            self.assertEqual(len(i_paths), 1)
            self.assertFalse(stale_file.exists())
            self.assertTrue((Path(input_dir) / "ucd_d158_country.csv").exists())

    @mock.patch.object(download.storage, "Client")
    def test_sync_gcs_csv_prefix_empty_raises(self, mock_client_cls):
        mock_client = mock.MagicMock()
        mock_client_cls.return_value = mock_client
        mock_client.list_blobs.return_value = []

        with tempfile.TemporaryDirectory() as temp_dir:
            with self.assertRaises(FileNotFoundError):
                download.sync_gcs_csv_prefix(
                    gcs_bucket="unresolved_mcf",
                    gcs_prefix="empty/prefix",
                    dest_dir=temp_dir,
                )

    @mock.patch.object(download.storage, "Client")
    def test_sync_gcs_csv_prefix_empty_csv_raises_and_cleans_tmp(
            self, mock_client_cls):
        mock_client = mock.MagicMock()
        mock_client_cls.return_value = mock_client

        bad_blob = mock.MagicMock()
        bad_blob.name = "prefix/bad.csv"

        def write_header_only(dest_filename, timeout=300):
            Path(dest_filename).write_text("Notes,Year,Deaths\n",
                                           encoding="utf-8")

        bad_blob.download_to_filename.side_effect = write_header_only
        mock_client.list_blobs.return_value = [bad_blob]

        with tempfile.TemporaryDirectory() as temp_dir:
            with self.assertRaises(ValueError):
                download.sync_gcs_csv_prefix(
                    gcs_bucket="unresolved_mcf",
                    gcs_prefix="prefix",
                    dest_dir=temp_dir,
                )
            self.assertFalse((Path(temp_dir) / "bad.csv").exists())
            self.assertFalse((Path(temp_dir) / "bad.csv.tmp").exists())

    @mock.patch.object(download.CdcWonderMortalityDownloader, "init_session")
    @mock.patch.object(download.CdcWonderMortalityDownloader,
                       "download_slice_chunks")
    def test_download_live_failure_isolation_raises_runtime_error(
            self, mock_chunks, mock_init):
        with tempfile.TemporaryDirectory() as temp_dir:

            def side_effect(slice_spec,
                            years,
                            state_fips=None,
                            initial_chunk_years=None):
                if state_fips == ["10"]:
                    raise requests.exceptions.ConnectionError("dropped")
                return [("all", "Notes\tCounty Code\tDeaths\n\t11001\t25\n")]

            mock_chunks.side_effect = side_effect

            with self.assertRaises(RuntimeError) as ctx:
                download.download_live_d158_slices(
                    output_dir=temp_dir,
                    years=["2024"],
                    slices=["county"],
                    states=["10", "11"],
                    delay=0.0,
                    skip_existing=False,
                )

            self.assertIn("county:Delaware", str(ctx.exception))
            self.assertTrue(
                (Path(temp_dir) / "ucd_d158_county_11.csv").exists())

    @mock.patch.object(download.CdcWonderMortalityDownloader, "init_session")
    @mock.patch.object(download.CdcWonderMortalityDownloader,
                       "download_slice_chunks")
    def test_download_live_purges_stale_chunks_and_lazy_skips(
            self, mock_chunks, mock_init):
        with tempfile.TemporaryDirectory() as temp_dir:
            stale = Path(temp_dir) / "ucd_d158_country_2021.csv"
            stale.write_text("Notes,Year Code,Deaths\n,2021,100\n",
                             encoding="utf-8")

            mock_chunks.return_value = [
                ("all", "Notes\tYear Code\tDeaths\n\t2021\t100\n\t2024\t110\n")
            ]

            download.download_live_d158_slices(
                output_dir=temp_dir,
                years=["2021", "2024"],
                slices=["country"],
                delay=0.0,
                skip_existing=False,
            )
            self.assertFalse(stale.exists())
            combined = Path(temp_dir) / "ucd_d158_country.csv"
            self.assertTrue(combined.exists())

            # Second run with skip_existing=True should not call init_session.
            mock_init.reset_mock()
            mock_chunks.reset_mock()
            download.download_live_d158_slices(
                output_dir=temp_dir,
                years=["2021", "2024"],
                slices=["country"],
                delay=0.0,
                skip_existing=True,
            )
            mock_init.assert_not_called()
            mock_chunks.assert_not_called()

    def test_county_age_uses_single_year_chunks(self):
        county_age = download.SLICE_SPECS_BY_NAME["county_age"]
        county_sex = download.SLICE_SPECS_BY_NAME["county_sex"]
        self.assertEqual(download._county_initial_chunk_years(county_age, "10"),
                         1)
        self.assertEqual(download._county_initial_chunk_years(county_sex, "06"),
                         2)
        self.assertEqual(download._county_initial_chunk_years(county_sex, "48"),
                         1)
        self.assertIsNone(download._county_initial_chunk_years(
            county_sex, "10"))

    def test_get_target_csv_files_does_not_match_sibling_slices(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            base = Path(temp_dir)
            (base / "ucd_d158_country.csv").write_text(
                "Notes,Year Code,Deaths\n,2024,10\n", encoding="utf-8")
            (base / "ucd_d158_country_age.csv").write_text(
                "Notes,Year Code,Deaths\n,2024,10\n", encoding="utf-8")
            (base / "ucd_d158_country_sex.csv").write_text(
                "Notes,Year Code,Deaths\n,2024,10\n", encoding="utf-8")
            (base / "ucd_d158_state_2021_2022.csv").write_text(
                "Notes,Year Code,Deaths\n,2021,10\n", encoding="utf-8")
            (base / "ucd_d158_state_sex_2021_2022.csv").write_text(
                "Notes,Year Code,Deaths\n,2021,10\n", encoding="utf-8")

            country_matches = [
                p.name for p in download._get_target_csv_files(
                    temp_dir, "ucd_d158_country")
            ]
            self.assertEqual(country_matches, ["ucd_d158_country.csv"])
            self.assertTrue(
                download.is_target_downloaded(temp_dir,
                                              "ucd_d158_country",
                                              years=["2024"]))

            state_matches = [
                p.name for p in download._get_target_csv_files(
                    temp_dir, "ucd_d158_state")
            ]
            self.assertEqual(state_matches, ["ucd_d158_state_2021_2022.csv"])

            download._purge_stale_files(temp_dir, "ucd_d158_country")
            self.assertFalse((base / "ucd_d158_country.csv").exists())
            self.assertTrue((base / "ucd_d158_country_age.csv").exists())
            self.assertTrue((base / "ucd_d158_country_sex.csv").exists())

    @mock.patch.object(download.CdcWonderMortalityDownloader, "init_session")
    @mock.patch.object(download.CdcWonderMortalityDownloader, "execute_query")
    def test_state_age_queries_all_states_via_age_buckets_and_purges_legacy_b(
            self, mock_exec, mock_init):
        seen_calls = []

        def fake_exec(group_bys,
                      years=None,
                      state_fips=None,
                      age_groups=None,
                      max_retries=5):
            seen_calls.append((state_fips, tuple(years or ()), age_groups))
            if age_groups == ("NS",) and years == ["2024"]:
                return "Notes\tState Code\tYear Code\tDeaths\nTotal\t\t\t10\n"
            return ("Notes\tState Code\tYear Code\tDeaths\tCrude Rate\n"
                    f"\t09\t{years[0]}\t25\t8.9\n")

        mock_exec.side_effect = fake_exec
        with tempfile.TemporaryDirectory() as temp_dir:
            legacy_b1 = Path(temp_dir) / "ucd_d158_state_age_b1_2024.csv"
            legacy_b1.write_text("Notes,State Code,Deaths\n,01,15\n",
                                 encoding="utf-8")
            keep_2021 = Path(temp_dir) / "ucd_d158_state_age_2021_a1.csv"
            keep_2021.write_text("Notes,State Code,Deaths\n,01,15\n",
                                 encoding="utf-8")

            files, _ = download.download_live_d158_slices(
                output_dir=temp_dir,
                years=["2023", "2024"],
                slices=["state_age"],
                delay=0.0,
                skip_existing=False,
            )
            # 2023 writes a1..a4 + ns (5 files); 2024 skips empty ns (4 files).
            self.assertEqual(files, 9)
            self.assertTrue(all(sf is None for sf, _, _ in seen_calls))
            self.assertEqual(len(seen_calls), 10)
            self.assertFalse(legacy_b1.exists())
            self.assertTrue(keep_2021.exists())
            self.assertTrue(
                (Path(temp_dir) / "ucd_d158_state_age_2023_ns.csv").exists())
            self.assertFalse(
                (Path(temp_dir) / "ucd_d158_state_age_2024_ns.csv").exists())
            self.assertTrue(
                download.is_target_downloaded(temp_dir,
                                              "ucd_d158_state_age",
                                              years=["2023", "2024"]))

    @mock.patch.object(download.CdcWonderMortalityDownloader, "init_session")
    @mock.patch.object(download.CdcWonderMortalityDownloader, "execute_query")
    def test_county_age_fallback_to_age_buckets_and_completeness_check(
            self, mock_exec, mock_init):
        spec = download.SLICE_SPECS_BY_NAME["county_age"]
        valid_tsv = (
            "Notes\tCounty Code\tYear Code\tTen-Year Age Groups\tDeaths\n"
            "\t48001\t2021\t65-74 years\t25\n")

        # Every fallback bucket must contain >= 2 age codes to avoid WONDER's
        # single-value V_D158.V5 gateway timeout on large states (e.g., Texas).
        seen_codes = []
        for _, codes in download.AGE_GROUP_FALLBACK_BUCKETS:
            self.assertGreaterEqual(len(codes), 2)
            seen_codes.extend(codes)
        self.assertEqual(len(seen_codes), len(set(seen_codes)))
        self.assertEqual(
            set(seen_codes),
            {
                "1",
                "1-4",
                "5-14",
                "15-24",
                "25-34",
                "35-44",
                "45-54",
                "55-64",
                "65-74",
                "75-84",
                "85+",
            },
        )

        def fake_exec(group_bys,
                      years=None,
                      state_fips=None,
                      age_groups=None,
                      max_retries=5):
            if age_groups is None:
                return "<html>This request produces 76,108 rows</html>"
            return valid_tsv

        mock_exec.side_effect = fake_exec
        downloader = download.CdcWonderMortalityDownloader(delay=0.0)
        results = downloader.download_slice_chunks(
            slice_spec=spec,
            years=["2021"],
            state_fips=["48"],
            initial_chunk_years=1,
        )
        self.assertEqual(
            [label for label, _ in results],
            ["2021_a1", "2021_a2", "2021_a3", "2021_a4"],
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            base = Path(temp_dir)
            for label in ("a1", "a2", "a3"):
                (base / f"ucd_d158_county_age_48_2021_{label}.csv").write_text(
                    "Notes,County Code,Year Code,Deaths\n,48001,2021,25\n",
                    encoding="utf-8",
                )
            # Missing a4 must be treated as incomplete.
            self.assertFalse(
                download.is_target_downloaded(temp_dir,
                                              "ucd_d158_county_age_48",
                                              years=["2021"]))
            (base / "ucd_d158_county_age_48_2021_a4.csv").write_text(
                "Notes,County Code,Year Code,Deaths\n,48001,2021,25\n",
                encoding="utf-8",
            )
            self.assertTrue(
                download.is_target_downloaded(temp_dir,
                                              "ucd_d158_county_age_48",
                                              years=["2021"]))

    def test_download_live_invalid_slice_or_state_raises_value_error(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            with self.assertRaises(ValueError):
                download.download_live_d158_slices(
                    output_dir=temp_dir,
                    years=["2024"],
                    slices=["nonexistent_slice"],
                    delay=0.0,
                )
            with self.assertRaises(ValueError):
                download.download_live_d158_slices(
                    output_dir=temp_dir,
                    years=["2024"],
                    slices=["county"],
                    states=["99"],
                    delay=0.0,
                )

    def test_download_live_partial_states_rejected_for_state_slices(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            existing = Path(temp_dir) / "ucd_d158_state_2024.csv"
            original_content = "Notes,State Code,Year Code,Deaths\n,01,2024,10\n"
            existing.write_text(original_content, encoding="utf-8")
            with self.assertRaises(ValueError):
                download.download_live_d158_slices(
                    output_dir=temp_dir,
                    years=["2024"],
                    slices=["state"],
                    states=["48"],
                    delay=0.0,
                )
            with self.assertRaises(ValueError):
                download.download_live_d158_slices(
                    output_dir=temp_dir,
                    years=["2024"],
                    slices=None,
                    states=["48"],
                    delay=0.0,
                )
            self.assertEqual(existing.read_text(encoding="utf-8"),
                             original_content)

    @mock.patch.object(download.CdcWonderMortalityDownloader, "init_session")
    @mock.patch.object(download.CdcWonderMortalityDownloader, "execute_query")
    def test_single_year_refresh_preserves_combined_and_range_csvs(
            self, mock_exec, mock_init):
        with tempfile.TemporaryDirectory() as temp_dir:
            base = Path(temp_dir)
            combined = base / "ucd_d158_country.csv"
            combined.write_text(
                "Notes,Year,Year Code,ICD-10 113 Cause List Code,Deaths\n"
                ",2021,2021,GR113-010,100\n"
                ",2022,2022,GR113-010,110\n"
                ",2023,2023,GR113-010,120\n"
                ",2024,2024,GR113-010,130\n",
                encoding="utf-8",
            )

            # 1. Adding a new year (2025) writes _2025.csv and keeps combined.
            mock_exec.return_value = (
                "Notes\tYear\tYear Code\tICD-10 113 Cause List Code\tDeaths\n"
                "\t2025\t2025\tGR113-010\t140\n")
            download.download_live_d158_slices(
                output_dir=temp_dir,
                years=["2025"],
                slices=["country"],
                delay=0.0,
                skip_existing=False,
            )
            self.assertTrue(combined.exists())
            self.assertEqual(
                download._get_csv_years(combined),
                {"2021", "2022", "2023", "2024"},
            )
            new_2025 = base / "ucd_d158_country_2025.csv"
            self.assertTrue(new_2025.exists())
            self.assertEqual(download._get_csv_years(new_2025), {"2025"})
            self.assertTrue(
                download.is_target_downloaded(
                    temp_dir,
                    "ucd_d158_country",
                    years=["2021", "2022", "2023", "2024", "2025"],
                ))

            # 2. Refreshing an existing year (2024) strips 2024 from combined
            #    (preserving 2021-2023) and writes refreshed _2024.csv.
            mock_exec.return_value = (
                "Notes\tYear\tYear Code\tICD-10 113 Cause List Code\tDeaths\n"
                "\t2024\t2024\tGR113-010\t135\n")
            download.download_live_d158_slices(
                output_dir=temp_dir,
                years=["2024"],
                slices=["country"],
                delay=0.0,
                skip_existing=False,
            )
            self.assertTrue(combined.exists())
            self.assertEqual(
                download._get_csv_years(combined),
                {"2021", "2022", "2023"},
            )
            refreshed_2024 = base / "ucd_d158_country_2024.csv"
            self.assertTrue(refreshed_2024.exists())
            self.assertIn(",2024,2024,GR113-010,135",
                          refreshed_2024.read_text(encoding="utf-8"))
            self.assertTrue(new_2025.exists())
            self.assertTrue(
                download.is_target_downloaded(
                    temp_dir,
                    "ucd_d158_country",
                    years=["2021", "2022", "2023", "2024", "2025"],
                ))

    @mock.patch.object(download.CdcWonderMortalityDownloader, "init_session")
    @mock.patch.object(download.CdcWonderMortalityDownloader, "execute_query")
    def test_single_year_refresh_splits_overlapping_two_year_chunk(
            self, mock_exec, mock_init):
        with tempfile.TemporaryDirectory() as temp_dir:
            base = Path(temp_dir)
            chunk_21_22 = base / "ucd_d158_county_01_2021_2022.csv"
            chunk_21_22.write_text(
                "Notes,County Code,Year Code,Deaths\n"
                ",01001,2021,10\n"
                ",01001,2022,12\n",
                encoding="utf-8",
            )
            chunk_23_24 = base / "ucd_d158_county_01_2023_2024.csv"
            chunk_23_24.write_text(
                "Notes,County Code,Year Code,Deaths\n"
                ",01001,2023,14\n"
                ",01001,2024,16\n",
                encoding="utf-8",
            )
            mock_exec.return_value = (
                "Notes\tCounty Code\tYear Code\tDeaths\n\t01001\t2024\t19\n")

            download.download_live_d158_slices(
                output_dir=temp_dir,
                years=["2024"],
                slices=["county"],
                states=["01"],
                delay=0.0,
                skip_existing=False,
            )
            self.assertTrue(chunk_21_22.exists())
            self.assertFalse(chunk_23_24.exists())
            kept_2023 = base / "ucd_d158_county_01_2023.csv"
            self.assertTrue(kept_2023.exists())
            self.assertEqual(download._get_csv_years(kept_2023), {"2023"})
            refreshed_2024 = base / "ucd_d158_county_01_2024.csv"
            self.assertTrue(refreshed_2024.exists())
            self.assertIn(",01001,2024,19",
                          refreshed_2024.read_text(encoding="utf-8"))
            self.assertTrue(
                download.is_target_downloaded(
                    temp_dir,
                    "ucd_d158_county_01",
                    years=["2021", "2022", "2023", "2024"],
                ))

    @mock.patch.object(download.time, "sleep")
    @mock.patch.object(download.CdcWonderMortalityDownloader, "execute_query")
    def test_partial_multi_year_refresh_does_not_emit_all_label(
            self, mock_exec, mock_sleep):
        spec = download.SLICE_SPECS_BY_NAME["country"]
        mock_exec.return_value = (
            "Notes\tYear\tYear Code\tICD-10 113 Cause List Code\tDeaths\n"
            "\t2024\t2024\tGR113-010\t130\n"
            "\t2025\t2025\tGR113-010\t140\n")
        downloader = download.CdcWonderMortalityDownloader(delay=0.0)
        downloader.available_years = [
            "2018", "2019", "2020", "2021", "2022", "2023", "2024", "2025"
        ]
        results = downloader.download_slice_chunks(
            slice_spec=spec,
            years=["2025", "2024"],
        )
        self.assertEqual([lbl for lbl, _ in results], ["2024_2025"])

        # Full active 2021+ range still emits "all" despite 2018-2020 on D158.
        full_results = downloader.download_slice_chunks(
            slice_spec=spec,
            years=["2021", "2022", "2023", "2024", "2025"],
        )
        self.assertEqual([lbl for lbl, _ in full_results], ["all"])

    @mock.patch.object(download.time, "sleep")
    @mock.patch.object(download.CdcWonderMortalityDownloader, "execute_query")
    def test_empty_available_years_does_not_emit_all_label(
            self, mock_exec, mock_sleep):
        spec = download.SLICE_SPECS_BY_NAME["country"]
        mock_exec.return_value = (
            "Notes\tYear\tYear Code\tICD-10 113 Cause List Code\tDeaths\n"
            "\t2024\t2024\tGR113-010\t130\n"
            "\t2025\t2025\tGR113-010\t140\n")
        downloader = download.CdcWonderMortalityDownloader(delay=0.0)
        downloader.available_years = []
        results = downloader.download_slice_chunks(
            slice_spec=spec,
            years=["2024", "2025"],
        )
        self.assertEqual([lbl for lbl, _ in results], ["2024_2025"])

    @mock.patch.object(download.storage, "Client")
    def test_sync_gcs_preserves_existing_files_if_download_fails(
            self, mock_client_cls):
        mock_client = mock.MagicMock()
        mock_client_cls.return_value = mock_client

        bad_blob = mock.MagicMock()
        bad_blob.name = "prefix/new_bad.csv"

        def write_empty(dest_filename, timeout=300):
            Path(dest_filename).write_text("Notes,Year,Deaths\n",
                                           encoding="utf-8")

        bad_blob.download_to_filename.side_effect = write_empty
        mock_client.list_blobs.return_value = [bad_blob]

        with tempfile.TemporaryDirectory() as temp_dir:
            existing = Path(temp_dir) / "existing_valid.csv"
            existing.write_text("Notes,Year,Deaths\n,2024,50\n",
                                encoding="utf-8")
            with self.assertRaises(ValueError):
                download.sync_gcs_csv_prefix(
                    gcs_bucket="unresolved_mcf",
                    gcs_prefix="prefix",
                    dest_dir=temp_dir,
                )
            # Existing valid file must not be deleted if new sync fails.
            self.assertTrue(existing.exists())


class ValidationConfigSqlTest(unittest.TestCase):
    """Verifies validation_config.json SQL_VALIDATOR queries in DuckDB."""

    CORE_27_STATVARS = (
        "Count_Death_CertainInfectiousParasiticDiseases",
        "Count_Death_Neoplasms",
        "Count_Death_DiseasesOfBloodAndBloodFormingOrgansAndImmuneDisorders",
        "Count_Death_DiseasesOfTheCirculatorySystem",
        "Count_Death_CertainConditionsOriginatingInThePerinatalPeriod",
        "Count_Death_CongenitalMalformationsDeformationsChromosomalAbnormalities",
        "Count_Death_AbnormalNotClassfied",
        "Count_MortalityEvent_AIDS",
        "Count_MortalityEvent_AlzheimersDisease",
        "Count_MortalityEvent_CerebrovascularDiseases",
        "Count_MortalityEvent_ChronicLowerRespiratoryDiseases",
        "Count_MortalityEvent_COVID19",
        "Count_MortalityEvent_DiabetesMellitus",
        "Count_MortalityEvent_DiseasesOfHeart",
        "Count_MortalityEvent_InfluenzaAndPneumonia",
        "Count_MortalityEvent_Septicemia",
        "Count_MortalityEvent_Suicide",
        "Count_MortalityEvent_DiseasesOfHeart_Female",
        "Count_MortalityEvent_DiseasesOfHeart_Male",
        "Count_MortalityEvent_ICD10/C00-D48_AsAFractionOf_Count_Person",
        "Count_MortalityEvent_ICD10/I00-I99_AsAFractionOf_Count_Person",
        "Count_MortalityEvent_DiseasesOfHeart_AsAFractionOf_Count_Person",
        "Count_MortalityEvent_DiabetesMellitus_AsAFractionOf_Count_Person",
        "Count_MortalityEvent_AlzheimersDisease_AsAFractionOf_Count_Person",
        "Count_MortalityEvent_CerebrovascularDiseases_AsAFractionOf_Count_Person",
        "Count_MortalityEvent_ChronicLowerRespiratoryDiseases_AsAFractionOf_Count_Person",
        "Count_MortalityEvent_Suicide_AsAFractionOf_Count_Person",
    )

    STATE_AGE_CRUDE_RATE_STATVARS = (
        "Count_MortalityEvent_Years65To74_DiseasesOfHeart_AsAFractionOf_Count_Person_65To74Years",
        "Count_MortalityEvent_Years75To84_DiseasesOfHeart_AsAFractionOf_Count_Person_75To84Years",
        "Count_MortalityEvent_85OrMoreYears_DiseasesOfHeart_AsAFractionOf_Count_Person_85OrMoreYears",
    )

    def _run_rule(self, stats_df: pd.DataFrame, rule: dict) -> pd.DataFrame:
        con = duckdb.connect(database=":memory:")
        con.register("stats", stats_df)
        sql = (f"WITH data_to_validate AS ({rule['params']['query']}) "
               f"SELECT * FROM data_to_validate "
               f"WHERE NOT ({rule['params']['condition']})")
        return con.execute(sql).fetchdf()

    def _build_valid_stats(self) -> pd.DataFrame:
        latest_year = str(max(2024, datetime.date.today().year - 2))
        num_years = int(latest_year) - 2021 + 1
        rows = [{
            "StatVar": sv,
            "NumPlaces": 2800,
            "NumObservations": 2800 * num_years,
            "MinDate": "2021",
            "MaxDate": latest_year,
        } for sv in self.CORE_27_STATVARS]
        for sv in self.STATE_AGE_CRUDE_RATE_STATVARS:
            rows.append({
                "StatVar": sv,
                "NumPlaces": 52,
                "NumObservations": 52 * num_years,
                "MinDate": "2021",
                "MaxDate": latest_year,
            })
        for idx in range(2800):
            rows.append({
                "StatVar": f"Count_MortalityEvent_SyntheticCause_{idx}",
                "NumPlaces": 52,
                "NumObservations": 52 * num_years,
                "MinDate": "2021",
                "MaxDate": latest_year,
            })
        return pd.DataFrame(rows)

    def test_validation_config_passes_valid_and_fails_closed(self):
        cfg_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "validation_config.json",
        )
        with open(cfg_path, "r", encoding="utf-8") as f:
            config = json.load(f)

        rules = {r["rule_id"]: r for r in config["rules"]}
        self.assertEqual(
            set(rules.keys()),
            {
                "check_active_statvar_coverage_and_freshness",
                "check_core_active_statvars_freshness",
                "check_major_causes_county_place_coverage",
                "check_state_age_crude_rate_completeness",
            },
        )

        valid_df = self._build_valid_stats()
        for rule_id, rule in rules.items():
            failing = self._run_rule(valid_df, rule)
            self.assertTrue(
                failing.empty,
                f"Rule {rule_id} unexpectedly failed: {failing.to_dict('records')}",
            )

        empty_df = pd.DataFrame(columns=[
            "StatVar",
            "NumPlaces",
            "NumObservations",
            "MinDate",
            "MaxDate",
        ])
        for rule_id, rule in rules.items():
            failing = self._run_rule(empty_df, rule)
            self.assertFalse(
                failing.empty,
                f"Rule {rule_id} must fail closed on empty stats.",
            )

        with_person = pd.concat(
            [
                valid_df,
                pd.DataFrame([{
                    "StatVar": "Count_Person",
                    "NumPlaces": 3000,
                    "NumObservations": 12000,
                    "MinDate": "2021",
                    "MaxDate": valid_df["MaxDate"].iloc[0],
                }]),
            ],
            ignore_index=True,
        )
        self.assertFalse(
            self._run_rule(
                with_person,
                rules["check_active_statvar_coverage_and_freshness"],
            ).empty)

        stale_df = valid_df.copy()
        stale_df.loc[stale_df["StatVar"] == "Count_MortalityEvent_COVID19",
                     "MaxDate"] = "2022"
        self.assertFalse(
            self._run_rule(
                stale_df,
                rules["check_core_active_statvars_freshness"],
            ).empty)

        no_county_df = valid_df.copy()
        no_county_df.loc[no_county_df["StatVar"] == "Count_Death_Neoplasms",
                         "NumPlaces"] = 52
        self.assertFalse(
            self._run_rule(
                no_county_df,
                rules["check_major_causes_county_place_coverage"],
            ).empty)

        batch_poisoned_df = valid_df.copy()
        batch_poisoned_df.loc[batch_poisoned_df["StatVar"] ==
                              self.STATE_AGE_CRUDE_RATE_STATVARS[0],
                              "NumObservations"] = 157
        self.assertFalse(
            self._run_rule(
                batch_poisoned_df,
                rules["check_state_age_crude_rate_completeness"],
            ).empty)


if __name__ == "__main__":
    unittest.main()
