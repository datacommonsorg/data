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
"""Offline unit tests for CDCMortality downloader, manifest, and validation."""

import datetime
import json
import logging
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

from absl import app
from google.api_core import exceptions as google_exceptions
import pandas as pd
import requests

_SCRIPT_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _SCRIPT_DIR.parents[2]
_IMPORT_VALIDATION_DIR = _REPO_ROOT / "tools" / "import_validation"
_EXECUTOR_DIR = _REPO_ROOT / "import-automation" / "executor"

for _extra_path in (str(_SCRIPT_DIR), str(_IMPORT_VALIDATION_DIR),
                    str(_EXECUTOR_DIR)):
    if _extra_path not in sys.path:
        sys.path.insert(0, _extra_path)

from app.executor import validation as manifest_validation
from result import ValidationStatus
from validator import Validator

try:
    from statvar_imports.us_cdc.cdc_mortality import download
except ModuleNotFoundError:
    import download


def _make_valid_stats_df(
    max_year: int,
    special_cases_min_year: int = 2018,
    total_svs: int = 474,
) -> pd.DataFrame:
    """Builds a synthetic active 2018+ input0 summary_report DataFrame."""
    headline_svs = [
        "Count_Death",
        "Count_Death_Male",
        "Count_Death_Female",
        "Count_Death_85Years_Neoplasms",
        "Count_Death_Neoplasms",
        "Count_Death_DiseasesOfTheCirculatorySystem",
        "Count_Death_DiseasesOfTheNervousSystem",
        "Count_Death_DiseasesOfTheRespiratorySystem",
        "Count_Death_ExternalCauses",
        "Count_Death_AbnormalNotClassfied",
        "Count_Death_SpecialCases",
    ]
    rows = []
    for sv in headline_svs:
        min_yr = (special_cases_min_year
                  if sv == "Count_Death_SpecialCases" else 2018)
        rows.append({
            "StatVar": sv,
            "NumPlaces": 3100,
            "MinDate": str(min_yr),
            "MaxDate": str(max_year),
        })
    for idx in range(total_svs - len(headline_svs)):
        rows.append({
            "StatVar": f"Count_Death_SyntheticSlice_{idx}",
            "NumPlaces": 1200,
            "MinDate": "2018",
            "MaxDate": str(max_year),
        })
    return pd.DataFrame(rows)


class DownloadParsersAndSlicesTest(unittest.TestCase):

    def test_parse_year_list(self):
        self.assertEqual(
            download.parse_year_list("2018-2024"),
            ["2018", "2019", "2020", "2021", "2022", "2023", "2024"],
        )
        self.assertEqual(download.parse_year_list("2018, 2020, 2024"),
                         ["2018", "2020", "2024"])
        self.assertEqual(download.parse_year_list("2024"), ["2024"])
        with self.assertRaises(ValueError):
            download.parse_year_list("")
        with self.assertRaises(ValueError):
            download.parse_year_list("2024-2018")
        with self.assertRaises(ValueError):
            download.parse_year_list("2024,abc")

    def test_parse_slice_list_and_8_slice_invariants(self):
        all_slices = download.parse_slice_list("all")
        self.assertEqual(len(all_slices), 8)
        self.assertEqual(
            set(all_slices),
            {
                "allcause",
                "allcause_age",
                "allcause_sex",
                "allcause_age_sex",
                "icd",
                "icd_age",
                "icd_sex",
                "icd_age_sex",
            },
        )
        for slice_name, group_bys in download.SLICE_DEFINITIONS.items():
            self.assertLessEqual(len(group_bys), 5, slice_name)
            self.assertEqual(group_bys[0], "D158.V1-level1", slice_name)
            self.assertEqual(group_bys[1], "D158.V9-level2", slice_name)
            # County-only, non-race invariants.
            self.assertNotIn("D158.V9-level1", group_bys)
            for forbidden in ("D158.V42", "D158.V43", "D158.V44", "D158.V17"):
                self.assertNotIn(forbidden, group_bys)

        self.assertEqual(download.parse_slice_list("allcause, icd_age_sex"),
                         ["allcause", "icd_age_sex"])
        with self.assertRaises(ValueError):
            download.parse_slice_list("unknown_slice")

    def test_parse_state_list(self):
        all_states = download.parse_state_list("all")
        self.assertEqual(len(all_states), 51)
        self.assertEqual(download.parse_state_list("1, 10"), ["01", "10"])
        with self.assertRaises(ValueError):
            download.parse_state_list("99")


class GcsSyncTest(unittest.TestCase):

    @mock.patch.object(download.storage, "Client")
    def test_sync_staged_inputs_atomic_and_cleans_stale(self, mock_client_cls):
        with tempfile.TemporaryDirectory() as temp_dir:
            stale = Path(temp_dir) / "stale_old_file.tsv"
            stale.write_text(
                "Notes\tYear Code\tCounty Code\tDeaths\n\t2018\t01001\t10\n",
                encoding="utf-8")

            mock_client = mock.MagicMock()
            mock_client_cls.return_value = mock_client
            mock_bucket = mock.MagicMock()
            mock_client.bucket.return_value = mock_bucket

            dir_blob = mock.MagicMock()
            dir_blob.name = "cdc/wonder/cdc_mortality/input_files/"
            txt_blob = mock.MagicMock()
            txt_blob.name = ("cdc/wonder/cdc_mortality/input_files/"
                             "README.txt")

            tsv_blob = mock.MagicMock()
            tsv_blob.name = ("cdc/wonder/cdc_mortality/input_files/"
                             "cdc_mortality_allcause_01.tsv")

            def fake_download(dest_filename, timeout=300):
                self.assertTrue(dest_filename.endswith(".tmp"))
                Path(dest_filename).write_text(
                    "Notes\tYear Code\tCounty Code\tDeaths\n\t2024\t01001\t532\n",
                    encoding="utf-8",
                )

            tsv_blob.download_to_filename.side_effect = fake_download
            mock_bucket.list_blobs.return_value = [dir_blob, txt_blob, tsv_blob]

            synced = download.sync_staged_inputs_from_gcs(output_dir=temp_dir,
                                                          timeout=180)
            mock_bucket.list_blobs.assert_called_once_with(
                prefix="cdc/wonder/cdc_mortality/input_files/",
                delimiter="/",
                timeout=180,
            )
            expected_path = Path(temp_dir) / "cdc_mortality_allcause_01.tsv"
            self.assertEqual(synced, [str(expected_path)])
            self.assertTrue(expected_path.exists())
            self.assertFalse(stale.exists())
            self.assertFalse(Path(f"{expected_path}.tmp").exists())

    @mock.patch.object(download.storage, "Client")
    def test_sync_duplicate_basename_raises(self, mock_client_cls):
        with tempfile.TemporaryDirectory() as temp_dir:
            mock_client = mock.MagicMock()
            mock_client_cls.return_value = mock_client
            mock_bucket = mock.MagicMock()
            mock_client.bucket.return_value = mock_bucket

            blob_a = mock.MagicMock()
            blob_a.name = "prefix/cdc_mortality_allcause_01.tsv"
            blob_b = mock.MagicMock()
            blob_b.name = "prefix/sub/cdc_mortality_allcause_01.tsv"

            def fake_download(dest_filename, timeout=300):
                del timeout
                Path(dest_filename).write_text(
                    "Notes\tYear Code\tCounty Code\tDeaths\n\t2024\t01001\t532\n",
                    encoding="utf-8",
                )

            blob_a.download_to_filename.side_effect = fake_download
            blob_b.download_to_filename.side_effect = fake_download
            mock_bucket.list_blobs.return_value = [blob_a, blob_b]

            with self.assertRaises(ValueError):
                download.sync_staged_inputs_from_gcs(output_dir=temp_dir)

    @mock.patch.object(download.storage, "Client")
    def test_sync_empty_prefix_raises_file_not_found(self, mock_client_cls):
        with tempfile.TemporaryDirectory() as temp_dir:
            mock_client = mock.MagicMock()
            mock_client_cls.return_value = mock_client
            mock_bucket = mock.MagicMock()
            mock_client.bucket.return_value = mock_bucket
            mock_bucket.list_blobs.return_value = []

            with self.assertRaises(FileNotFoundError):
                download.sync_staged_inputs_from_gcs(output_dir=temp_dir)

    @mock.patch.object(download.storage, "Client")
    def test_sync_permanent_error_does_not_retry(self, mock_client_cls):
        with tempfile.TemporaryDirectory() as temp_dir:
            mock_client = mock.MagicMock()
            mock_client_cls.return_value = mock_client
            mock_bucket = mock.MagicMock()
            mock_client.bucket.return_value = mock_bucket
            mock_bucket.list_blobs.side_effect = google_exceptions.Forbidden(
                "Permission denied")

            with self.assertRaises(google_exceptions.Forbidden):
                download.sync_staged_inputs_from_gcs(output_dir=temp_dir)
            self.assertEqual(mock_bucket.list_blobs.call_count, 1)

    @mock.patch("retry.api.time.sleep")
    @mock.patch.object(download.storage, "Client")
    def test_sync_retries_transient_error_and_succeeds(self, mock_client_cls,
                                                       mock_sleep):
        del mock_sleep  # Prevents real sleep during retry backoff.
        with tempfile.TemporaryDirectory() as temp_dir:
            mock_client = mock.MagicMock()
            mock_client_cls.return_value = mock_client
            mock_bucket = mock.MagicMock()
            mock_client.bucket.return_value = mock_bucket

            tsv_blob = mock.MagicMock()
            tsv_blob.name = ("cdc/wonder/cdc_mortality/input_files/"
                             "cdc_mortality_allcause_10.tsv")

            attempts = {"count": 0}

            def flaky_download(dest_filename, timeout=300):
                del timeout
                attempts["count"] += 1
                if attempts["count"] == 1:
                    raise google_exceptions.ServiceUnavailable("503 transient")
                Path(dest_filename).write_text(
                    "Notes\tYear Code\tCounty Code\tDeaths\n\t2024\t10001\t2074\n",
                    encoding="utf-8",
                )

            tsv_blob.download_to_filename.side_effect = flaky_download
            mock_bucket.list_blobs.return_value = [tsv_blob]

            synced = download.sync_staged_inputs_from_gcs(output_dir=temp_dir)
            self.assertEqual(len(synced), 1)
            self.assertEqual(attempts["count"], 2)

    @mock.patch.object(download.storage, "Client")
    def test_sync_rejects_empty_tsv_blob_without_retry(self, mock_client_cls):
        with tempfile.TemporaryDirectory() as temp_dir:
            mock_client = mock.MagicMock()
            mock_client_cls.return_value = mock_client
            mock_bucket = mock.MagicMock()
            mock_client.bucket.return_value = mock_bucket

            tsv_blob = mock.MagicMock()
            tsv_blob.name = ("cdc/wonder/cdc_mortality/input_files/"
                             "cdc_mortality_allcause_10.tsv")

            def empty_download(dest_filename, timeout=300):
                del timeout
                Path(dest_filename).write_text(
                    "Notes\tYear Code\tCounty Code\tDeaths\nTotal\t2024\t\t100\n",
                    encoding="utf-8",
                )

            tsv_blob.download_to_filename.side_effect = empty_download
            mock_bucket.list_blobs.return_value = [tsv_blob]

            with self.assertRaises(ValueError):
                download.sync_staged_inputs_from_gcs(output_dir=temp_dir)
            self.assertEqual(tsv_blob.download_to_filename.call_count, 1)
            self.assertFalse(
                (Path(temp_dir) / "cdc_mortality_allcause_10.tsv").exists())
            self.assertFalse(
                (Path(temp_dir) / "cdc_mortality_allcause_10.tsv.tmp").exists())


class TsvCleaningAndDownloaderTest(unittest.TestCase):

    def test_write_raw_tsv_temp_preserves_raw_content_and_counts_rows(self):
        raw_tsv = (
            "Notes\tYear\tYear Code\tCounty\tCounty Code\tDeaths\n"
            "\t2024 \t2024\tAutauga County, AL\t01001\t532\n"
            "Total\t2024 \t2024\t\t\t532\n"
            "\t2024 \t2024\tKent County, DE\t10001\t2074\n"
            "Total\t\t\t\t\t2606\n"
            "---\n"
            "Dataset: Underlying Cause of Death, 2018-2024, Single Race\n")
        with tempfile.TemporaryDirectory() as temp_dir:
            output_tsv = os.path.join(temp_dir, "raw.tsv.tmp")
            data_rows = download._write_raw_tsv_temp(raw_tsv, output_tsv,
                                                     "raw.tsv")

            self.assertEqual(data_rows, 2)
            self.assertEqual(
                Path(output_tsv).read_text(encoding="utf-8"), raw_tsv)

    def test_write_raw_tsv_temp_rejects_total_only_or_soft_404(self):
        total_only_tsv = ("Notes\tYear Code\tCounty Code\tDeaths\n"
                          "Total\t2024\t\t100\n"
                          "---\n")
        soft_404_html = "<html><body><h1>404 Not Found</h1></body></html>"
        with tempfile.TemporaryDirectory() as temp_dir:
            for payload in (total_only_tsv, soft_404_html):
                output_tsv = os.path.join(temp_dir, "bad.tsv.tmp")
                with self.assertRaises(ValueError):
                    download._write_raw_tsv_temp(payload, output_tsv, "bad.tsv")
                self.assertFalse(os.path.exists(output_tsv))

    @mock.patch.object(download.requests, "Session")
    def test_init_session_discovers_years(self, mock_session_cls):
        mock_session = mock.MagicMock()
        mock_session_cls.return_value = mock_session

        res1 = mock.MagicMock()
        res1.status_code = 200
        res1.text = (
            '<form id="wonderform" action="/controller/datarequest/D158">'
            '<input type="hidden" name="stage" value="about" /></form>')
        res2 = mock.MagicMock()
        res2.status_code = 200
        res2.text = """
        <form id="wonderform" action="/controller/datarequest/D158;jsessionid=ABC">
          <input type="hidden" name="B_1" value="default" />
          <select name="F_D158.V1">
            <option value="*All*">All</option>
            <option value="2018">2018</option>
            <option value="2024">2024</option>
            <option value="2025">2025</option>
          </select>
        </form>
        """
        mock_session.get.return_value = res1
        mock_session.post.return_value = res2

        dl = download.CdcWonderMortalityDownloader()
        dl.init_session()
        self.assertIn("jsessionid=ABC", dl.action_url)
        self.assertEqual(dl.available_years, ["2018", "2024", "2025"])
        self.assertEqual(
            dl.filter_available_years(["2018", "2024", "2025", "2026"]),
            ["2018", "2024", "2025"],
        )

    def test_build_post_data_all_8_slices(self):
        dl = download.CdcWonderMortalityDownloader()
        dl.base_post_data = [
            ("B_1", "x"),
            ("B_2", "x"),
            ("B_3", "x"),
            ("B_4", "x"),
            ("B_5", "x"),
            ("F_D158.V9", "*All*"),
            ("F_D158.V1", "*All*"),
        ]
        for slice_name, expected_group_bys in download.SLICE_DEFINITIONS.items(
        ):
            payload = dl._build_post_data(slice_name, "10", ["2018", "2024"])
            pdict = dict(payload)
            for idx in range(5):
                expected = (expected_group_bys[idx]
                            if idx < len(expected_group_bys) else "*None*")
                self.assertEqual(pdict[f"B_{idx + 1}"], expected)
            self.assertEqual(pdict["F_D158.V9"], "10")
            self.assertEqual([v for k, v in payload if k == "F_D158.V1"],
                             ["2018", "2024"])
            self.assertEqual(pdict["action-Export Results"], "Export Results")

    @mock.patch.object(download.time, "sleep")
    @mock.patch.object(download.CdcWonderMortalityDownloader, "init_session")
    def test_execute_query_429_default_1860s_and_403_renewal(
            self, mock_init, mock_sleep):
        dl = download.CdcWonderMortalityDownloader()
        dl.action_url = "https://wonder.cdc.gov/controller/datarequest/D158"
        dl.base_post_data = [("B_1", "x")]

        res_429 = mock.MagicMock(status_code=429, headers={}, text="Too many")
        res_403 = mock.MagicMock(status_code=403, headers={}, text="Forbidden")
        res_200 = mock.MagicMock(
            status_code=200,
            headers={},
            text="Notes\tCounty Code\tDeaths\n\t10001\t9\n")
        dl.session.post = mock.MagicMock(
            side_effect=[res_429, res_403, res_200])

        text = dl.execute_query("allcause", "10", ["2024"], max_retries=3)
        self.assertIn("County Code", text)
        mock_sleep.assert_called_once_with(download.RATE_LIMIT_COOLDOWN_SECONDS)
        self.assertEqual(mock_init.call_count, 2)

    @mock.patch.object(download.time, "sleep")
    @mock.patch.object(download.CdcWonderMortalityDownloader, "execute_query")
    def test_download_state_slice_chunk_fallback_to_single_years(
            self, mock_query, mock_sleep):
        del mock_sleep

        def side_effect(slice_name, state_fips, years, **kwargs):
            del slice_name, state_fips, kwargs
            if len(years) > 2:
                return "<html>Error: too much data (>75,000 rows)</html>"
            if len(years) == 2:
                raise requests.exceptions.HTTPError("504 Gateway Timeout")
            return f"Notes\tYear Code\tCounty Code\tDeaths\n\t{years[0]}\t01001\t20\n"

        mock_query.side_effect = side_effect
        dl = download.CdcWonderMortalityDownloader(delay=0.0)
        results = dl.download_state_slice("allcause", "01",
                                          ["2018", "2019", "2020"])
        self.assertEqual([label for label, _ in results],
                         ["2018", "2019", "2020"])

    def test_slice_filenames_do_not_collide(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            (Path(temp_dir) / "cdc_mortality_allcause_age_01.tsv").write_text(
                "Notes\tYear Code\tCounty Code\tDeaths\n\t2024\t01001\t10\n",
                encoding="utf-8",
            )
            self.assertFalse(
                download.is_state_slice_downloaded(temp_dir,
                                                   "allcause",
                                                   "01",
                                                   years=["2024"]))
            self.assertTrue(
                download.is_state_slice_downloaded(temp_dir,
                                                   "allcause_age",
                                                   "01",
                                                   years=["2024"]))

    @mock.patch.object(download.CdcWonderMortalityDownloader, "init_session")
    @mock.patch.object(download.CdcWonderMortalityDownloader,
                       "download_state_slice")
    def test_download_live_isolates_failure_and_raises_runtime_error(
            self, mock_dl_slice, mock_init):
        del mock_init
        with tempfile.TemporaryDirectory() as temp_dir:

            def side_effect(slice_name, state_fips, years):
                del years
                if state_fips == "10":
                    raise requests.exceptions.ConnectionError("dropped")
                return [(
                    "all",
                    f"Notes\tYear Code\tCounty Code\tDeaths\n\t2024\t{state_fips}001\t40\n",
                )]

            mock_dl_slice.side_effect = side_effect
            with self.assertRaises(RuntimeError) as ctx:
                download.download_live_mortality_data(
                    states=["10", "11"],
                    slices=["allcause"],
                    years=["2024"],
                    output_dir=temp_dir,
                    delay=0.0,
                    skip_existing=False,
                )
            self.assertIn("Delaware", str(ctx.exception))
            self.assertTrue(
                (Path(temp_dir) / "cdc_mortality_allcause_11.tsv").exists())

    @mock.patch.object(download.CdcWonderMortalityDownloader, "init_session")
    def test_execute_query_session_expired_body_and_400_too_much_data(
            self, mock_init):
        dl = download.CdcWonderMortalityDownloader()
        dl.action_url = "https://wonder.cdc.gov/controller/datarequest/D158"
        dl.base_post_data = [("B_1", "x")]

        res_expired = mock.MagicMock(
            status_code=200,
            headers={},
            text="<html>Your session has expired.</html>",
        )
        res_400 = mock.MagicMock(
            status_code=400,
            headers={},
            text="<html>Your request returned too much data.</html>",
        )
        dl.session.post = mock.MagicMock(side_effect=[res_expired, res_400])

        body = dl.execute_query("icd_age_sex",
                                "48", ["2018", "2019"],
                                max_retries=2)
        self.assertIn("too much data", body)
        # Renewed once on session-expired body and once after HTTP 400.
        self.assertEqual(mock_init.call_count, 2)

    @mock.patch.object(download.time, "sleep")
    @mock.patch.object(download.CdcWonderMortalityDownloader, "execute_query")
    def test_download_state_slice_tx_heavy_uses_single_years(
            self, mock_query, mock_sleep):
        del mock_sleep
        mock_query.side_effect = lambda sl, st, yrs, **kw: (
            f"Notes\tYear Code\tCounty Code\tDeaths\n\t{yrs[0]}\t48001\t15\n")
        dl = download.CdcWonderMortalityDownloader(delay=0.0)
        results = dl.download_state_slice("icd_age_sex", "48",
                                          ["2018", "2019", "2020"])
        self.assertEqual([label for label, _ in results],
                         ["2018", "2019", "2020"])
        for call_args in mock_query.call_args_list:
            self.assertEqual(len(call_args.args[2]), 1)

    @mock.patch.object(download.CdcWonderMortalityDownloader, "init_session")
    @mock.patch.object(download.CdcWonderMortalityDownloader,
                       "download_state_slice")
    def test_download_live_lazy_session_skips_and_purges_stale(
            self, mock_dl_slice, mock_init):
        with tempfile.TemporaryDirectory() as temp_dir:
            existing = Path(temp_dir) / "cdc_mortality_allcause_10.tsv"
            existing.write_text(
                "Notes\tYear Code\tCounty Code\tDeaths\n\t2024\t10001\t20\n",
                encoding="utf-8",
            )
            download.download_live_mortality_data(
                states=["10"],
                slices=["allcause"],
                years=["2024"],
                output_dir=temp_dir,
                delay=0.0,
                skip_existing=True,
            )
            mock_init.assert_not_called()
            mock_dl_slice.assert_not_called()

            # Re-downloading with skip_existing=False purges stale chunk files.
            existing.unlink()
            stale_chunk = (Path(temp_dir) /
                           "cdc_mortality_allcause_10_2018_2019.tsv")
            stale_chunk.write_text(
                "Notes\tYear Code\tCounty Code\tDeaths\n\t2018\t10001\t15\n",
                encoding="utf-8",
            )
            mock_dl_slice.return_value = [(
                "all",
                "Notes\tYear Code\tCounty Code\tDeaths\n\t2024\t10001\t20\n",
            )]
            download.download_live_mortality_data(
                states=["10"],
                slices=["allcause"],
                years=["2024"],
                output_dir=temp_dir,
                delay=0.0,
                skip_existing=False,
            )
            self.assertFalse(stale_chunk.exists())
            self.assertTrue(existing.exists())

    @mock.patch.object(download.time, "sleep")
    @mock.patch.object(download.requests, "Session")
    def test_init_session_429_cooldown_and_permanent_404_fail_fast(
            self, mock_session_cls, mock_sleep):
        mock_session = mock.MagicMock()
        mock_session_cls.return_value = mock_session

        # 1. HTTP 429 sleeps full 1860s cooldown, then succeeds on attempt 2.
        res_429 = mock.MagicMock(status_code=429, headers={})
        res_429.raise_for_status.side_effect = requests.HTTPError(
            "429 Too Many Requests", response=res_429)
        res_ok1 = mock.MagicMock(
            status_code=200,
            headers={},
            text=('<form id="wonderform" action="/d158">'
                  '<input name="stage" value="about"/></form>'),
        )
        res_ok2 = mock.MagicMock(
            status_code=200,
            headers={},
            text=('<form id="wonderform" action="/d158;jsessionid=OK">'
                  '<select name="F_D158.V1">'
                  '<option value="2024">2024</option></select></form>'),
        )
        mock_session.get.side_effect = [res_429, res_ok1]
        mock_session.post.return_value = res_ok2

        dl = download.CdcWonderMortalityDownloader()
        dl.init_session(max_attempts=2)
        mock_sleep.assert_called_once_with(download.RATE_LIMIT_COOLDOWN_SECONDS)
        self.assertIn("jsessionid=OK", dl.action_url)

        # 2. Final attempt 429 raises immediately without another sleep.
        mock_sleep.reset_mock()
        mock_session.get.side_effect = [res_429]
        with self.assertRaises(requests.HTTPError):
            dl.init_session(max_attempts=1)
        mock_sleep.assert_not_called()

        # 3. Permanent HTTP 404 fails fast on attempt 1 with zero retries.
        mock_sleep.reset_mock()
        res_404 = mock.MagicMock(status_code=404, headers={})
        res_404.raise_for_status.side_effect = requests.HTTPError(
            "404 Not Found", response=res_404)
        mock_session.get.reset_mock()
        mock_session.get.side_effect = [res_404]
        with self.assertRaises(requests.HTTPError):
            dl.init_session(max_attempts=3)
        self.assertEqual(mock_session.get.call_count, 1)
        mock_sleep.assert_not_called()

    @mock.patch.object(download.time, "sleep")
    @mock.patch.object(download.CdcWonderMortalityDownloader, "init_session")
    def test_execute_query_exhausted_429_403_and_permanent_404_fail_fast(
            self, mock_init, mock_sleep):
        dl = download.CdcWonderMortalityDownloader()
        dl.action_url = "https://wonder.cdc.gov/controller/datarequest/D158"
        dl.base_post_data = [("B_1", "x")]

        # Exhausted 429: sleeps once on recovery 1, raises immediately on 2nd 429.
        res_429 = mock.MagicMock(status_code=429, headers={}, text="Too many")
        res_429.raise_for_status.side_effect = requests.HTTPError(
            "429 Too Many Requests", response=res_429)
        dl.session.post = mock.MagicMock(side_effect=[res_429, res_429])
        with self.assertRaises(requests.HTTPError):
            dl.execute_query("allcause",
                             "10", ["2024"],
                             max_retries=3,
                             max_recovery_attempts=1)
        mock_sleep.assert_called_once_with(download.RATE_LIMIT_COOLDOWN_SECONDS)
        mock_init.assert_called_once()

        # Exhausted 403: renews once on recovery 1, raises immediately on 2nd.
        mock_sleep.reset_mock()
        mock_init.reset_mock()
        res_403 = mock.MagicMock(status_code=403, headers={}, text="Forbidden")
        res_403.raise_for_status.side_effect = requests.HTTPError(
            "403 Forbidden", response=res_403)
        dl.session.post = mock.MagicMock(side_effect=[res_403, res_403])
        with self.assertRaises(requests.HTTPError):
            dl.execute_query("allcause",
                             "10", ["2024"],
                             max_retries=3,
                             max_recovery_attempts=1)
        mock_sleep.assert_not_called()
        mock_init.assert_called_once()

        # Permanent 404: fails immediately on attempt 1 without sleep/renewal.
        mock_sleep.reset_mock()
        mock_init.reset_mock()
        res_404 = mock.MagicMock(status_code=404, headers={}, text="Not found")
        res_404.raise_for_status.side_effect = requests.HTTPError(
            "404 Not Found", response=res_404)
        dl.session.post = mock.MagicMock(side_effect=[res_404])
        with self.assertRaises(requests.HTTPError):
            dl.execute_query("allcause", "10", ["2024"], max_retries=3)
        self.assertEqual(dl.session.post.call_count, 1)
        mock_sleep.assert_not_called()
        mock_init.assert_not_called()

    @mock.patch.object(download.time, "sleep")
    @mock.patch.object(download.CdcWonderMortalityDownloader, "init_session")
    def test_download_state_slice_recovers_403_without_chunking(
            self, mock_init, mock_sleep):
        del mock_sleep
        dl = download.CdcWonderMortalityDownloader(delay=0.0)
        dl.action_url = "https://wonder.cdc.gov/controller/datarequest/D158"
        dl.base_post_data = [("B_1", "x")]
        dl.available_years = ["2018", "2019", "2020", "2024"]

        res_403 = mock.MagicMock(status_code=403, headers={}, text="Expired")
        res_200 = mock.MagicMock(
            status_code=200,
            headers={},
            text="Notes\tYear Code\tCounty Code\tDeaths\n\t2024\t10001\t20\n",
        )
        dl.session.post = mock.MagicMock(side_effect=[res_403, res_200])

        # Full-range query uses max_retries=1 but still recovers session expiry
        # and returns ("all", ...) without falling back to chunks.
        results = dl.download_state_slice("allcause", "10",
                                          ["2018", "2019", "2020", "2024"])
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0][0], "all")
        mock_init.assert_called_once()

    @mock.patch.object(download.CdcWonderMortalityDownloader, "init_session")
    @mock.patch.object(download.CdcWonderMortalityDownloader,
                       "download_state_slice")
    def test_download_live_preserves_existing_on_partial_chunk_failure(
            self, mock_dl_slice, mock_init):
        del mock_init
        with tempfile.TemporaryDirectory() as temp_dir:
            existing = Path(temp_dir) / "cdc_mortality_allcause_10.tsv"
            original_content = (
                "Notes\tYear Code\tCounty Code\tDeaths\n\t2023\t10001\t99\n")
            existing.write_text(original_content, encoding="utf-8")

            # Chunk 1 is valid, chunk 2 is invalid (no data rows). Existing
            # valid CSV must remain untouched and no partial/tmp files left.
            mock_dl_slice.return_value = [
                ("2018_2019",
                 "Notes\tYear Code\tCounty Code\tDeaths\n\t2018\t10001\t15\n"),
                ("2020_2021", "Notes\tYear Code\tCounty Code\tDeaths\n---\n"),
            ]
            with self.assertRaises(RuntimeError):
                download.download_live_mortality_data(
                    states=["10"],
                    slices=["allcause"],
                    years=["2018", "2019", "2020", "2021"],
                    output_dir=temp_dir,
                    delay=0.0,
                    skip_existing=False,
                )

            self.assertEqual(existing.read_text(encoding="utf-8"),
                             original_content)
            self.assertFalse(
                (Path(temp_dir) /
                 "cdc_mortality_allcause_10_2018_2019.tsv").exists())
            self.assertEqual(list(Path(temp_dir).glob("*.tmp")), [])

    def test_build_post_data_age_groups_and_soft_html_detection(self):
        dl = download.CdcWonderMortalityDownloader()
        dl.base_post_data = [
            ("B_1", "x"),
            ("B_2", "x"),
            ("B_3", "x"),
            ("B_4", "x"),
            ("B_5", "x"),
            ("F_D158.V9", "*All*"),
            ("F_D158.V1", "*All*"),
            ("V_D158.V5", "*All*"),
        ]
        payload = dl._build_post_data("icd_age_sex",
                                      "48", ["2024"],
                                      age_groups=("75-84", "85+"))
        age_vals = [v for k, v in payload if k == "V_D158.V5"]
        self.assertEqual(age_vals, ["75-84", "85+"])

        # HTML error echoing "County Code" must be rejected by _is_valid_county_tsv.
        self.assertFalse(
            download._is_valid_county_tsv(
                "<html><title>County Code error</title></html>"))
        self.assertTrue(
            download._is_valid_county_tsv(
                "Notes\tYear Code\tCounty Code\tDeaths\n\t2024\t48001\t15\n"))

    @mock.patch.object(download.time, "sleep")
    @mock.patch.object(download.CdcWonderMortalityDownloader, "init_session")
    def test_execute_query_renews_session_before_transient_retry(
            self, mock_init, mock_sleep):
        del mock_sleep
        dl = download.CdcWonderMortalityDownloader(delay=0.0)
        dl.action_url = "https://wonder.cdc.gov/controller/datarequest/D158"
        dl.base_post_data = [("B_1", "x")]

        res_200 = mock.MagicMock(
            status_code=200,
            headers={},
            text="Notes\tYear Code\tCounty Code\tDeaths\n\t2024\t48001\t20\n",
        )
        dl.session.post = mock.MagicMock(side_effect=[
            requests.exceptions.ReadTimeout("120s gateway timeout"),
            res_200,
        ])
        text = dl.execute_query("icd_age_sex", "48", ["2024"], max_retries=2)
        self.assertIn("48001", text)
        mock_init.assert_called_once()

    @mock.patch.object(download.time, "sleep")
    @mock.patch.object(download.CdcWonderMortalityDownloader, "init_session")
    @mock.patch.object(download.CdcWonderMortalityDownloader, "execute_query")
    def test_download_state_slice_falls_back_to_age_buckets_and_skips_empty(
            self, mock_query, mock_init, mock_sleep):
        del mock_sleep

        def side_effect(slice_name,
                        state_fips,
                        years,
                        age_groups=None,
                        **kwargs):
            del slice_name, state_fips, kwargs
            if age_groups is None:
                raise requests.exceptions.ReadTimeout("120s timeout")
            if age_groups == ("1", "1-4", "5-14", "15-24", "25-34"):
                # Empty bucket (header + Total only) must be skipped cleanly.
                return "Notes\tYear Code\tCounty Code\tDeaths\nTotal\t2024\t\t0\n---\n"
            return (f"Notes\tYear Code\tCounty Code\tDeaths\n"
                    f"\t{years[0]}\t48001\t15\n")

        mock_query.side_effect = side_effect
        dl = download.CdcWonderMortalityDownloader(delay=0.0)
        results = dl.download_state_slice("icd_age_sex", "48", ["2024"])
        self.assertEqual([label for label, _ in results],
                         ["2024_a1", "2024_a2", "2024_a3", "2024_a4"])
        self.assertEqual(results[0], ("2024_a1", ""))
        self.assertTrue(all(tsv for _, tsv in results[1:]))
        mock_init.assert_called_once()

    def test_is_state_slice_downloaded_requires_all_age_buckets(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            for label in ("a1", "a2", "a3"):
                (Path(temp_dir) /
                 f"cdc_mortality_icd_age_sex_48_2024_{label}.tsv"
                ).write_text(
                    "Notes\tYear Code\tCounty Code\tDeaths\n\t2024\t48001\t15\n",
                    encoding="utf-8",
                )
            # Missing a4 -> must NOT be considered downloaded.
            self.assertFalse(
                download.is_state_slice_downloaded(temp_dir,
                                                   "icd_age_sex",
                                                   "48",
                                                   years=["2024"]))
            (Path(temp_dir) /
             "cdc_mortality_icd_age_sex_48_2024_a4.tsv").write_text(
                 "Notes\tYear Code\tCounty Code\tDeaths\n\t2024\t48001\t25\n",
                 encoding="utf-8",
             )
            self.assertTrue(
                download.is_state_slice_downloaded(temp_dir,
                                                   "icd_age_sex",
                                                   "48",
                                                   years=["2024"]))

    @mock.patch.object(download.time, "sleep")
    @mock.patch.object(download.CdcWonderMortalityDownloader, "init_session")
    @mock.patch.object(download.CdcWonderMortalityDownloader,
                       "download_state_slice")
    def test_empty_age_bucket_marker_satisfies_skip_existing_and_purges(
            self, mock_dl_slice, mock_init, mock_sleep):
        del mock_sleep
        mock_init.side_effect = lambda *a, **kw: None
        with tempfile.TemporaryDirectory() as temp_dir:
            mock_dl_slice.return_value = [
                ("2024_a1", ""),
                ("2024_a2",
                 "Notes\tYear Code\tCounty Code\tDeaths\n\t2024\t48001\t10\n"),
                ("2024_a3",
                 "Notes\tYear Code\tCounty Code\tDeaths\n\t2024\t48001\t20\n"),
                ("2024_a4",
                 "Notes\tYear Code\tCounty Code\tDeaths\n\t2024\t48001\t30\n"),
            ]
            download.download_live_mortality_data(
                states=["48"],
                slices=["icd_age_sex"],
                years=["2024"],
                output_dir=temp_dir,
                delay=0.0,
                skip_existing=True,
            )
            a1_marker = (Path(temp_dir) /
                         "cdc_mortality_icd_age_sex_48_2024_a1.empty")
            a1_tsv = (Path(temp_dir) /
                      "cdc_mortality_icd_age_sex_48_2024_a1.tsv")
            self.assertTrue(a1_marker.exists())
            self.assertFalse(a1_tsv.exists())
            self.assertTrue(
                download.is_state_slice_downloaded(temp_dir,
                                                   "icd_age_sex",
                                                   "48",
                                                   years=["2024"]))

            # Resumed run skips without re-querying WONDER.
            mock_dl_slice.reset_mock()
            download.download_live_mortality_data(
                states=["48"],
                slices=["icd_age_sex"],
                years=["2024"],
                output_dir=temp_dir,
                delay=0.0,
                skip_existing=True,
            )
            mock_dl_slice.assert_not_called()

            # Refreshing 2024 with a full single-year CSV purges stale .empty.
            mock_dl_slice.return_value = [(
                "2024",
                "Notes\tYear Code\tCounty Code\tDeaths\n\t2024\t48001\t60\n",
            )]
            download.download_live_mortality_data(
                states=["48"],
                slices=["icd_age_sex"],
                years=["2024"],
                output_dir=temp_dir,
                delay=0.0,
                skip_existing=False,
            )
            self.assertFalse(a1_marker.exists())
            self.assertTrue((Path(temp_dir) /
                             "cdc_mortality_icd_age_sex_48_2024.tsv").exists())

    @mock.patch.object(download.time, "sleep")
    @mock.patch.object(download.requests, "Session")
    def test_init_session_raises_when_available_years_missing(
            self, mock_session_cls, mock_sleep):
        mock_session = mock.MagicMock()
        mock_session_cls.return_value = mock_session
        res1 = mock.MagicMock(
            status_code=200,
            headers={},
            text=('<form id="wonderform" action="/d158">'
                  '<input name="stage" value="about"/></form>'),
        )
        res2 = mock.MagicMock(
            status_code=200,
            headers={},
            text='<form id="wonderform" action="/d158;jsessionid=NOYRS"></form>',
        )
        mock_session.get.return_value = res1
        mock_session.post.return_value = res2

        dl = download.CdcWonderMortalityDownloader()
        with self.assertRaises(ValueError):
            dl.init_session(max_attempts=3)
        self.assertEqual(mock_session.get.call_count, 1)
        mock_sleep.assert_not_called()

    @mock.patch.object(download.time, "sleep")
    @mock.patch.object(download.CdcWonderMortalityDownloader, "init_session")
    @mock.patch.object(download.CdcWonderMortalityDownloader, "execute_query")
    def test_empty_available_years_does_not_mislabel_or_purge_prior(
            self, mock_query, mock_init, mock_sleep):
        del mock_init, mock_sleep
        mock_query.side_effect = lambda sl, st, yrs, **kw: (
            "Notes\tYear Code\tCounty Code\tDeaths\n" + "".join(
                f"\t{y}\t10001\t20\n" for y in yrs))
        dl = download.CdcWonderMortalityDownloader(delay=0.0)
        # available_years intentionally empty: partial range must NOT be "all".
        res_partial = dl.download_state_slice("allcause", "10",
                                              ["2023", "2024"])
        self.assertEqual([lbl for lbl, _ in res_partial], ["2023_2024"])

        with tempfile.TemporaryDirectory() as temp_dir:
            prior = Path(temp_dir) / "cdc_mortality_allcause_10_2018_2022.tsv"
            prior_content = (
                "Notes\tYear Code\tCounty Code\tDeaths\n\t2018\t10001\t11\n")
            prior.write_text(prior_content, encoding="utf-8")
            download.download_live_mortality_data(
                states=["10"],
                slices=["allcause"],
                years=["2023", "2024"],
                output_dir=temp_dir,
                delay=0.0,
                skip_existing=False,
            )
            # Prior 2018-2022 TSV must remain intact (purge_all must be False).
            self.assertTrue(prior.exists())
            self.assertEqual(prior.read_text(encoding="utf-8"), prior_content)
            self.assertTrue(
                (Path(temp_dir) /
                 "cdc_mortality_allcause_10_2023_2024.tsv").exists())

    @mock.patch.object(download.time, "sleep")
    @mock.patch.object(download.requests, "Session")
    def test_init_session_fails_fast_on_value_error(self, mock_session_cls,
                                                    mock_sleep):
        mock_session = mock.MagicMock()
        mock_session_cls.return_value = mock_session
        res_bad_html = mock.MagicMock(
            status_code=200,
            headers={},
            text="<html><body>No wonderform here</body></html>",
        )
        mock_session.get.return_value = res_bad_html

        dl = download.CdcWonderMortalityDownloader()
        with self.assertRaises(ValueError):
            dl.init_session(max_attempts=3)
        self.assertEqual(mock_session.get.call_count, 1)
        mock_sleep.assert_not_called()

    def test_filter_available_years_raises_when_no_year_exists(self):
        dl = download.CdcWonderMortalityDownloader()
        dl.available_years = ["2018", "2019", "2020", "2024"]
        with self.assertRaises(ValueError):
            dl.filter_available_years(["2025", "2026"])

    @mock.patch.object(download.time, "sleep")
    @mock.patch.object(download.CdcWonderMortalityDownloader, "execute_query")
    def test_partial_single_and_non_contiguous_years_do_not_mislabel(
            self, mock_query, mock_sleep):
        del mock_sleep
        mock_query.side_effect = lambda sl, st, yrs, **kw: (
            "Notes\tYear Code\tCounty Code\tDeaths\n" + "".join(
                f"\t{y}\t10001\t20\n" for y in yrs))
        dl = download.CdcWonderMortalityDownloader(delay=0.0)
        dl.available_years = [
            "2018", "2019", "2020", "2021", "2022", "2023", "2024", "2025"
        ]

        # 1. Single-year refresh emits year-tagged chunk, never "all".
        res_single = dl.download_state_slice("allcause", "10", ["2025"])
        self.assertEqual([lbl for lbl, _ in res_single], ["2025"])

        # 2. Partial contiguous multi-year refresh emits "2024_2025", not "all".
        res_partial = dl.download_state_slice("allcause", "10",
                                              ["2024", "2025"])
        self.assertEqual([lbl for lbl, _ in res_partial], ["2024_2025"])

        # 3. Non-contiguous partial years never pair into "2018_2020".
        res_non_contig = dl.download_state_slice("allcause", "10",
                                                 ["2018", "2020"])
        self.assertEqual([lbl for lbl, _ in res_non_contig], ["2018", "2020"])

        # 4. Full available year range emits "all".
        res_full = dl.download_state_slice("allcause", "10",
                                           list(dl.available_years))
        self.assertEqual([lbl for lbl, _ in res_full], ["all"])

    @mock.patch.object(download.time, "sleep")
    @mock.patch.object(download.CdcWonderMortalityDownloader, "init_session")
    @mock.patch.object(download.CdcWonderMortalityDownloader, "execute_query")
    def test_single_year_refresh_preserves_combined_and_prunes_refreshed_year(
            self, mock_query, mock_init, mock_sleep):
        del mock_init, mock_sleep
        with tempfile.TemporaryDirectory() as temp_dir:
            base = Path(temp_dir)
            combined = base / "cdc_mortality_allcause_10.tsv"
            combined.write_text(
                "Notes\tYear Code\tCounty Code\tDeaths\n"
                "\t2021\t10001\t100\n"
                "\t2022\t10001\t110\n"
                "\t2023\t10001\t120\n"
                "\t2024\t10001\t130\n",
                encoding="utf-8",
            )

            # 1. Adding a new year (2025) writes _2025.tsv and keeps combined.
            mock_query.return_value = (
                "Notes\tYear Code\tCounty Code\tDeaths\n\t2025\t10001\t140\n")
            download.download_live_mortality_data(
                states=["10"],
                slices=["allcause"],
                years=["2025"],
                output_dir=temp_dir,
                delay=0.0,
                skip_existing=False,
            )
            self.assertTrue(combined.exists())
            self.assertEqual(
                download._get_tsv_years(combined),
                {"2021", "2022", "2023", "2024"},
            )
            new_2025 = base / "cdc_mortality_allcause_10_2025.tsv"
            self.assertTrue(new_2025.exists())
            self.assertEqual(download._get_tsv_years(new_2025), {"2025"})
            self.assertTrue(
                download.is_state_slice_downloaded(
                    temp_dir,
                    "allcause",
                    "10",
                    years=["2021", "2022", "2023", "2024", "2025"],
                ))

            # 2. Refreshing an existing year (2024) strips 2024 from combined
            #    (preserving 2021-2023) and writes refreshed _2024.tsv.
            mock_query.return_value = (
                "Notes\tYear Code\tCounty Code\tDeaths\n\t2024\t10001\t135\n")
            download.download_live_mortality_data(
                states=["10"],
                slices=["allcause"],
                years=["2024"],
                output_dir=temp_dir,
                delay=0.0,
                skip_existing=False,
            )
            self.assertTrue(combined.exists())
            self.assertEqual(
                download._get_tsv_years(combined),
                {"2021", "2022", "2023"},
            )
            refreshed_2024 = base / "cdc_mortality_allcause_10_2024.tsv"
            self.assertTrue(refreshed_2024.exists())
            self.assertIn("\t2024\t10001\t135",
                          refreshed_2024.read_text(encoding="utf-8"))
            self.assertTrue(new_2025.exists())
            self.assertTrue(
                download.is_state_slice_downloaded(
                    temp_dir,
                    "allcause",
                    "10",
                    years=["2021", "2022", "2023", "2024", "2025"],
                ))

            # 3. Overlapping combined + chunk year must fail resume check.
            overlap_chunk = base / "cdc_mortality_allcause_10_2023.tsv"
            overlap_chunk.write_text(
                "Notes\tYear Code\tCounty Code\tDeaths\n\t2023\t10001\t120\n",
                encoding="utf-8",
            )
            self.assertFalse(
                download.is_state_slice_downloaded(
                    temp_dir,
                    "allcause",
                    "10",
                    years=["2021", "2022", "2023", "2024", "2025"],
                ))

    @mock.patch.object(download.time, "sleep")
    @mock.patch.object(download.CdcWonderMortalityDownloader, "init_session")
    @mock.patch.object(download.CdcWonderMortalityDownloader, "execute_query")
    def test_single_year_refresh_splits_overlapping_two_year_chunk(
            self, mock_query, mock_init, mock_sleep):
        del mock_init, mock_sleep
        with tempfile.TemporaryDirectory() as temp_dir:
            base = Path(temp_dir)
            chunk_21_22 = base / "cdc_mortality_allcause_01_2021_2022.tsv"
            chunk_21_22.write_text(
                "Notes\tYear Code\tCounty Code\tDeaths\n"
                "\t2021\t01001\t10\n"
                "\t2022\t01001\t12\n",
                encoding="utf-8",
            )
            chunk_23_24 = base / "cdc_mortality_allcause_01_2023_2024.tsv"
            chunk_23_24.write_text(
                "Notes\tYear Code\tCounty Code\tDeaths\n"
                "\t2023\t01001\t14\n"
                "\t2024\t01001\t16\n",
                encoding="utf-8",
            )
            mock_query.return_value = (
                "Notes\tYear Code\tCounty Code\tDeaths\n\t2024\t01001\t19\n")

            download.download_live_mortality_data(
                states=["01"],
                slices=["allcause"],
                years=["2024"],
                output_dir=temp_dir,
                delay=0.0,
                skip_existing=False,
            )
            self.assertTrue(chunk_21_22.exists())
            self.assertFalse(chunk_23_24.exists())
            kept_2023 = base / "cdc_mortality_allcause_01_2023.tsv"
            self.assertTrue(kept_2023.exists())
            self.assertEqual(download._get_tsv_years(kept_2023), {"2023"})
            refreshed_2024 = base / "cdc_mortality_allcause_01_2024.tsv"
            self.assertTrue(refreshed_2024.exists())
            self.assertIn("\t2024\t01001\t19",
                          refreshed_2024.read_text(encoding="utf-8"))
            self.assertTrue(
                download.is_state_slice_downloaded(
                    temp_dir,
                    "allcause",
                    "01",
                    years=["2021", "2022", "2023", "2024"],
                ))

    @mock.patch.object(download.time, "sleep")
    @mock.patch.object(download.CdcWonderMortalityDownloader, "init_session")
    @mock.patch.object(download.CdcWonderMortalityDownloader, "execute_query")
    def test_age_bucket_fallback_not_sticky_across_years(
            self, mock_query, mock_init, mock_sleep):
        del mock_init, mock_sleep
        calls = []

        def side_effect(slice_name, state_fips, yrs, age_groups=None, **kw):
            del slice_name, state_fips, kw
            calls.append((list(yrs), age_groups))
            if yrs == ["2018"] and age_groups is None:
                raise requests.exceptions.ReadTimeout("transient timeout")
            if age_groups is not None:
                return ("Notes\tYear Code\tCounty Code\tDeaths\n"
                        f"\t{yrs[0]}\t48001\t10\n")
            return ("Notes\tYear Code\tCounty Code\tDeaths\n"
                    f"\t{yrs[0]}\t48001\t25\n")

        mock_query.side_effect = side_effect
        dl = download.CdcWonderMortalityDownloader(delay=0.0)
        results = dl.download_state_slice("icd_age_sex", "48", ["2018", "2019"])
        # 2018 fell back to a1..a4, but 2019 must still try single-year first.
        self.assertEqual(
            [lbl for lbl, _ in results],
            ["2018_a1", "2018_a2", "2018_a3", "2018_a4", "2019"],
        )
        self.assertIn((["2019"], None), calls)

    def test_prune_tsv_years_unlinks_total_only_combined_tsv(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            tsv_path = Path(temp_dir) / "cdc_mortality_allcause_01.tsv"
            tsv_path.write_text(
                "Notes\tYear Code\tCounty Code\tDeaths\n"
                "\t2024\t01001\t532\n"
                "Total\t\t\t532\n"
                "---\n"
                "Dataset: Underlying Cause of Death\n",
                encoding="utf-8",
            )
            download._prune_tsv_years(
                tsv_path,
                years_to_remove={"2024"},
                prefix="cdc_mortality_allcause_01",
                rename_by_remaining=False,
            )
            self.assertFalse(tsv_path.exists())


class ManifestAndValidationConfigTest(unittest.TestCase):

    def test_manifest_is_valid(self):
        manifest_path = _SCRIPT_DIR / "manifest.json"
        with open(manifest_path, encoding="utf-8") as f:
            manifest = json.load(f)
        manifest_validation.is_manifest_valid(
            manifest,
            str(_REPO_ROOT),
            "statvar_imports/us_cdc/cdc_mortality",
        )
        spec = manifest["import_specifications"][0]
        self.assertEqual(spec["import_name"], "CDCMortality")
        self.assertEqual(spec["cron_schedule"], "0 6 * * 6")
        self.assertEqual(spec["validation_config_file"],
                         "validation_config.json")
        self.assertNotIn("disable_import_workflow",
                         spec.get("config_override", {}))
        self.assertEqual(spec["import_inputs"][0]["node_mcf"],
                         ["provenance.mcf", "output/*.mcf"])
        provenance_path = _SCRIPT_DIR / "provenance.mcf"
        self.assertTrue(provenance_path.is_file())
        provenance_text = provenance_path.read_text(encoding="utf-8")
        self.assertIn("Node: dcid:dc/base/CDCMortality", provenance_text)
        self.assertIn("typeOf: dcid:Provenance", provenance_text)
        self.assertNotIn("lastDataRefreshDate:", provenance_text)
        self.assertNotIn("latestObservationDate:", provenance_text)
        self.assertEqual(spec["scripts"][0], "download.py")
        self.assertEqual(spec["scripts"][1], "preprocess.py")
        self.assertIn("input_files/*.tsv", spec["source_files"])
        self.assertIn("staged_input_files/*.csv", spec["source_files"])
        self.assertNotIn("user_script_timeout", spec)
        self.assertEqual(spec["resource_limits"], {
            "cpu": 8,
            "memory": 64,
            "disk": 100,
        })

    def test_validation_config_no_duplicate_global_rules_and_fail_closed_sql(
            self):
        config_path = _SCRIPT_DIR / "validation_config.json"
        with open(config_path, encoding="utf-8") as f:
            config = json.load(f)

        rules = {r["rule_id"]: r for r in config["rules"]}
        validators_used = {r["validator"] for r in config["rules"]}
        for global_default in ("DELETED_RECORDS_PERCENT", "EMPTY_IMPORT_CHECK",
                               "MISSING_REFS_COUNT", "LINT_ERROR_COUNT"):
            self.assertNotIn(global_default, validators_used)

        validator = Validator()
        empty_differ = pd.DataFrame()
        current_year = datetime.date.today().year
        fresh_year = current_year - 2

        # 1. Valid active 2018+ summary report passes all rules (2018, 2019,
        #    and 2020 start years for Count_Death_SpecialCases).
        for special_start in (2018, 2019, 2020):
            valid_df = _make_valid_stats_df(
                max_year=fresh_year, special_cases_min_year=special_start)
            for rule_id, rule in rules.items():
                res = validator.validate_sql(valid_df, empty_differ,
                                             rule["params"])
                self.assertEqual(res.status, ValidationStatus.PASSED,
                                 f"{rule_id} failed: {res.message}")

        # 2. Empty stats DataFrame MUST fail closed on EVERY rule.
        empty_stats = pd.DataFrame(
            columns=["StatVar", "NumPlaces", "MinDate", "MaxDate"])
        for rule_id, rule in rules.items():
            res = validator.validate_sql(empty_stats, empty_differ,
                                         rule["params"])
            self.assertEqual(res.status, ValidationStatus.FAILED,
                             f"{rule_id} failed open on empty stats")

        # 3. Rule 1 rejects <450 SVs, Count_Person*, bridged-race SVs, pre-2018
        #    MinDate, and stale or future MaxDate.
        rule1 = rules["check_active_coverage_and_boundary"]["params"]

        too_few_df = _make_valid_stats_df(max_year=fresh_year, total_svs=449)
        self.assertEqual(
            validator.validate_sql(too_few_df, empty_differ, rule1).status,
            ValidationStatus.FAILED,
        )

        with_person = pd.concat([
            _make_valid_stats_df(max_year=fresh_year),
            pd.DataFrame([{
                "StatVar": "Count_Person",
                "NumPlaces": 3100,
                "MinDate": "2018",
                "MaxDate": str(fresh_year),
            }]),
        ],
                                ignore_index=True)
        self.assertEqual(
            validator.validate_sql(with_person, empty_differ, rule1).status,
            ValidationStatus.FAILED,
        )

        for race_sv in ("Count_Death_White", "Count_Death_CDC_White",
                        "dc/6kfg5spbz8ee"):
            with_race = pd.concat([
                _make_valid_stats_df(max_year=fresh_year),
                pd.DataFrame([{
                    "StatVar": race_sv,
                    "NumPlaces": 1000,
                    "MinDate": "2018",
                    "MaxDate": str(fresh_year),
                }]),
            ],
                                  ignore_index=True)
            self.assertEqual(
                validator.validate_sql(with_race, empty_differ, rule1).status,
                ValidationStatus.FAILED,
                race_sv,
            )

        pre_2018 = _make_valid_stats_df(max_year=fresh_year)
        pre_2018.loc[0, "MinDate"] = "1999"
        self.assertEqual(
            validator.validate_sql(pre_2018, empty_differ, rule1).status,
            ValidationStatus.FAILED,
        )

        stale_df = _make_valid_stats_df(max_year=current_year - 4)
        self.assertEqual(
            validator.validate_sql(stale_df, empty_differ, rule1).status,
            ValidationStatus.FAILED,
        )

        future_df = _make_valid_stats_df(max_year=current_year + 2)
        self.assertEqual(
            validator.validate_sql(future_df, empty_differ, rule1).status,
            ValidationStatus.FAILED,
        )

        # 4. Rule 2 rejects missing headline StatVar or stale headline MaxDate.
        rule2 = rules["check_headline_statvars_freshness"]["params"]
        missing_headline = _make_valid_stats_df(max_year=fresh_year)
        missing_headline = missing_headline[missing_headline["StatVar"] !=
                                            "Count_Death_ExternalCauses"]
        self.assertEqual(
            validator.validate_sql(missing_headline, empty_differ,
                                   rule2).status,
            ValidationStatus.FAILED,
        )

        stale_headline = _make_valid_stats_df(max_year=fresh_year)
        stale_headline.loc[stale_headline["StatVar"] ==
                           "Count_Death_85Years_Neoplasms",
                           "MaxDate"] = str(current_year - 4)
        self.assertEqual(
            validator.validate_sql(stale_headline, empty_differ, rule2).status,
            ValidationStatus.FAILED,
        )

        # 5. Rule 3 rejects county coverage < 2500 on headline StatVars.
        rule3 = rules["check_headline_county_coverage"]["params"]
        low_places = _make_valid_stats_df(max_year=fresh_year)
        low_places.loc[low_places["StatVar"] == "Count_Death_Neoplasms",
                       "NumPlaces"] = 500
        self.assertEqual(
            validator.validate_sql(low_places, empty_differ, rule3).status,
            ValidationStatus.FAILED,
        )


class MainEntrypointTest(unittest.TestCase):

    def test_main_installs_redacting_filter_and_dispatches_gcs_sync(self):
        root_logger = logging.getLogger()
        original_filters = list(root_logger.filters)
        root_logger.filters = [
            f for f in original_filters if f.__class__.__name__ !=
            download.log_util.redaction.SecretRedactingFilter.__name__
        ]
        fake_flags = mock.Mock(
            refresh_live=False,
            output_dir="/tmp/raw_dir",
            gcs_bucket="unresolved_mcf",
            gcs_prefix="cdc/wonder/cdc_mortality/input_files",
            timeout=60,
        )
        try:
            with (
                    mock.patch.object(download, "FLAGS", fake_flags),
                    mock.patch.object(
                        download.log_util,
                        "install_redacting_filter",
                        wraps=download.log_util.install_redacting_filter,
                    ) as mock_install,
                    mock.patch.object(download, "sync_staged_inputs_from_gcs")
                    as mock_sync,
            ):
                download.main(["download.py"])
            mock_install.assert_called_once_with()
            self.assertTrue(
                any(
                    isinstance(
                        f, download.log_util.redaction.SecretRedactingFilter)
                    for f in root_logger.filters))
            mock_sync.assert_called_once_with(
                output_dir="/tmp/raw_dir",
                gcs_bucket="unresolved_mcf",
                gcs_prefix="cdc/wonder/cdc_mortality/input_files",
                timeout=60,
            )
            with self.assertRaises(app.UsageError):
                download.main(["download.py", "unexpected_arg"])
        finally:
            root_logger.filters = original_filters


if __name__ == "__main__":
    unittest.main()
