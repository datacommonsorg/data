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
"""Unit tests for download_preprocess.py."""

import csv
import io
import os
import shutil
import sys
import tempfile
import unittest
from unittest.mock import MagicMock
from unittest.mock import patch
import zipfile

import openpyxl
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import download_preprocess


class DownloadPreprocessTest(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.output_dir = os.path.join(self.temp_dir, "input_files")
        self.county_output_dir = os.path.join(self.output_dir,
                                              "county_input_file")

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_check_and_create_dir(self):
        target_dir = os.path.join(self.temp_dir, "new_folder")
        self.assertFalse(os.path.exists(target_dir))
        download_preprocess.check_and_create_dir(target_dir)
        self.assertTrue(os.path.isdir(target_dir))

    @patch.object(download_preprocess, "_START_YEAR", 2008)
    @patch.object(download_preprocess, "_CYCLE_YEARS", 3)
    @patch.object(download_preprocess, "_CURRENT_YEAR", 2020)
    def test_get_target_years(self):
        years = download_preprocess.get_target_years()
        self.assertEqual(years, [2008, 2011, 2014, 2017, 2020])

    def test_create_http_session_configures_retry(self):
        with download_preprocess.create_http_session() as session:
            for scheme in ("https://", "http://"):
                adapter = session.get_adapter(scheme)
                self.assertIsInstance(adapter, HTTPAdapter)
                self.assertIsInstance(adapter.max_retries, Retry)
                for code in (429, 500, 502, 503, 504):
                    self.assertIn(code, adapter.max_retries.status_forcelist)

    def test_resolve_file_url_selects_highest_ranked(self):
        html = """
        <html><body>
            <a href="2014neiv1_tier1_summary.zip">v1</a>
            <a href="2014neiv2_tier1_summary.zip">v2</a>
            <a href="2014neiv1_final_tier1_summary.zip">final v1</a>
            <a href="other_file.csv">other</a>
        </body></html>
        """
        mock_session = MagicMock(spec=requests.Session)
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = html
        mock_session.get.return_value = mock_resp

        url, fname = download_preprocess.resolve_file_url(2014,
                                                          session=mock_session)
        self.assertEqual(fname, "2014neiv1_final_tier1_summary.zip")
        self.assertEqual(
            url,
            f"{download_preprocess._BASE_URL}/2014/tier_summaries/2014neiv1_final_tier1_summary.zip",
        )

    def test_resolve_file_url_404_raises_for_historical_cycle(self):
        mock_session = MagicMock(spec=requests.Session)
        for year in (2008, 2014, 2020, 2023):
            mock_session.get.reset_mock()
            mock_resp = MagicMock()
            mock_resp.status_code = 404
            mock_resp.raise_for_status.side_effect = requests.HTTPError(
                "404 Not Found")
            mock_session.get.return_value = mock_resp

            with self.assertRaises(requests.HTTPError):
                download_preprocess.resolve_file_url(year, session=mock_session)
            expected_calls = 2 if year == 2023 else 1
            self.assertEqual(mock_session.get.call_count, expected_calls)

    def test_resolve_file_url_falls_back_to_data_summaries(self):
        resp_404 = MagicMock()
        resp_404.status_code = 404
        resp_200 = MagicMock()
        resp_200.status_code = 200
        resp_200.text = """
        <html><body>
            <a href="2023NEI_Biogenics_State_totals.xlsx">biogenics</a>
            <a href="2023NEI_Tiers_CAPs_EC_OC.zip">tiers</a>
            <a href="2023NEI_tribal_tier1_31aug2026.xlsx">tribal</a>
            <a href="2023nei_onroad_byregion_21jul2026.zip">onroad</a>
        </body></html>
        """
        mock_session = MagicMock(spec=requests.Session)
        mock_session.get.side_effect = [resp_404, resp_200]

        url, fname = download_preprocess.resolve_file_url(2023,
                                                          session=mock_session)
        self.assertEqual(fname, "2023NEI_Tiers_CAPs_EC_OC.zip")
        self.assertEqual(
            url,
            f"{download_preprocess._BASE_URL}/2023/data_summaries/2023NEI_Tiers_CAPs_EC_OC.zip",
        )
        self.assertEqual(mock_session.get.call_count, 2)

    def test_resolve_file_url_data_summaries_non_200_raises(self):
        for year in (2023, 2026):
            resp_404 = MagicMock()
            resp_404.status_code = 404
            resp_500 = MagicMock()
            resp_500.status_code = 500
            resp_500.raise_for_status.side_effect = requests.HTTPError(
                "500 Server Error")
            mock_session = MagicMock(spec=requests.Session)
            mock_session.get.side_effect = [resp_404, resp_500]

            with self.assertRaises(requests.HTTPError):
                download_preprocess.resolve_file_url(year, session=mock_session)

    def test_resolve_file_url_404_allowed_for_future_cycle(self):
        mock_session = MagicMock(spec=requests.Session)
        mock_resp = MagicMock()
        mock_resp.status_code = 404
        mock_session.get.return_value = mock_resp

        url, fname = download_preprocess.resolve_file_url(2026,
                                                          session=mock_session)
        self.assertIsNone(url)
        self.assertIsNone(fname)
        self.assertEqual(mock_session.get.call_count, 2)

    def test_resolve_file_url_non_200_raises(self):
        mock_session = MagicMock(spec=requests.Session)
        for year in (2014, 2023, 2026):
            for status_code in (204, 403, 429, 500, 503):
                mock_session.get.reset_mock()
                mock_resp = MagicMock()
                mock_resp.status_code = status_code
                mock_resp.raise_for_status.return_value = None
                mock_session.get.return_value = mock_resp

                with self.assertRaises(requests.HTTPError):
                    download_preprocess.resolve_file_url(year,
                                                         session=mock_session)
                self.assertEqual(mock_session.get.call_count, 1)

    def test_resolve_file_url_request_exception(self):
        mock_session = MagicMock(spec=requests.Session)
        mock_session.get.side_effect = requests.RequestException(
            "Network failure")

        for year in (2014, 2023, 2026):
            with self.assertRaises(requests.RequestException):
                download_preprocess.resolve_file_url(year, session=mock_session)

    def test_download_file(self):
        mock_session = MagicMock(spec=requests.Session)
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.__enter__.return_value = mock_resp
        mock_resp.iter_content.return_value = [b"chunk1_", b"chunk2"]
        mock_session.get.return_value = mock_resp

        dest_path = os.path.join(self.temp_dir, "test.zip")
        download_preprocess.download_file("https://example.com/test.zip",
                                          dest_path,
                                          session=mock_session)

        self.assertTrue(os.path.exists(dest_path))
        with open(dest_path, "rb") as f:
            self.assertEqual(f.read(), b"chunk1_chunk2")

    def test_download_file_non_200_raises(self):
        mock_session = MagicMock(spec=requests.Session)
        mock_resp = MagicMock()
        mock_resp.status_code = 502
        mock_resp.__enter__.return_value = mock_resp
        mock_resp.raise_for_status.side_effect = requests.HTTPError(
            "502 Bad Gateway")
        mock_session.get.return_value = mock_resp

        dest_path = os.path.join(self.temp_dir, "test.zip")
        with self.assertRaises(requests.HTTPError):
            download_preprocess.download_file("https://example.com/test.zip",
                                              dest_path,
                                              session=mock_session)
        self.assertFalse(os.path.exists(dest_path))
        self.assertFalse(os.path.exists(dest_path + ".tmp"))

    def test_extract_databases_from_zip(self):
        os.makedirs(self.output_dir, exist_ok=True)
        zip_path = os.path.join(self.temp_dir, "sample.zip")
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("nested/test_db.accdb", b"dummy_db_content")
            zf.writestr("readme.txt", b"ignore_me")

        with patch.object(download_preprocess, "OUTPUT_DIR", self.output_dir):
            extracted = download_preprocess.extract_databases_from_zip(zip_path)

        expected_db = os.path.join(self.output_dir, "test_db.accdb")
        self.assertEqual(extracted, [expected_db])
        self.assertTrue(os.path.exists(expected_db))
        self.assertFalse(os.path.exists(expected_db + ".tmp"))
        with open(expected_db, "rb") as f:
            self.assertEqual(f.read(), b"dummy_db_content")

    @patch("download_preprocess.shutil.copyfileobj")
    def test_extract_databases_from_zip_cleans_tmp_on_error(self, mock_copy):
        os.makedirs(self.output_dir, exist_ok=True)
        zip_path = os.path.join(self.temp_dir, "sample.zip")
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("nested/test_db.accdb", b"dummy_db_content")

        def fail_mid_copy(src, dst):
            del src
            dst.write(b"partial")
            raise OSError("disk full")

        mock_copy.side_effect = fail_mid_copy

        with patch.object(download_preprocess, "OUTPUT_DIR", self.output_dir):
            with self.assertRaises(OSError):
                download_preprocess.extract_databases_from_zip(zip_path)

        expected_db = os.path.join(self.output_dir, "test_db.accdb")
        self.assertFalse(os.path.exists(expected_db))
        self.assertFalse(os.path.exists(expected_db + ".tmp"))

    @patch("download_preprocess.subprocess.Popen")
    @patch("download_preprocess.subprocess.run")
    def test_export_db_to_csv_and_2014_tribal_fix(self, mock_run, mock_popen):
        mock_run_res = MagicMock()
        mock_run_res.stdout = "county_tier1\n"
        mock_run.return_value = mock_run_res

        mock_proc = MagicMock()
        mock_proc.stdout = [
            "stfips,state,pollutant,emissions\n",
            "01,Alabama,CO,100\n",
            ",Tribal,NOx,50\n",
        ]
        mock_proc.wait.return_value = 0
        mock_popen.return_value = mock_proc

        db_path = os.path.join(self.temp_dir, "2014_summary.accdb")
        with patch.object(download_preprocess, "COUNTY_OUTPUT_DIR",
                          self.county_output_dir):
            download_preprocess.export_db_to_csv(db_path, 2014)

        out_csv = os.path.join(self.temp_dir, "2014_summary_county_tier1.csv")
        self.assertTrue(os.path.exists(out_csv))
        self.assertFalse(os.path.exists(out_csv + ".tmp"))

        with open(out_csv, "r", encoding="utf-8") as f:
            lines = [line.strip() for line in f.readlines()]

        self.assertEqual(
            lines,
            [
                "year,stfips,state,pollutant,emissions",
                "2014,01,Alabama,CO,100",
                "2014,88,Tribal,NOx,50",
            ],
        )

    @patch("download_preprocess.subprocess.Popen")
    @patch("download_preprocess.subprocess.run")
    def test_export_db_to_csv_cleans_tmp_on_failure(self, mock_run, mock_popen):
        mock_run_res = MagicMock()
        mock_run_res.stdout = "county_tier1\n"
        mock_run.return_value = mock_run_res

        mock_proc = MagicMock()
        mock_proc.stdout = ["stfips,state\n", "01,Alabama\n"]
        mock_proc.wait.return_value = 1
        mock_proc.returncode = 1
        mock_popen.return_value = mock_proc

        db_path = os.path.join(self.temp_dir, "2014_summary.accdb")
        with patch.object(download_preprocess, "COUNTY_OUTPUT_DIR",
                          self.county_output_dir):
            with self.assertRaises(RuntimeError):
                download_preprocess.export_db_to_csv(db_path, 2014)

        out_csv = os.path.join(self.temp_dir, "2014_summary_county_tier1.csv")
        self.assertFalse(os.path.exists(out_csv))
        self.assertFalse(os.path.exists(out_csv + ".tmp"))

    @patch("download_preprocess.subprocess.Popen")
    @patch("download_preprocess.subprocess.run")
    def test_export_db_to_csv_skips_existing_in_county_output_dir(
        self,
        mock_run,
        mock_popen,
    ):
        os.makedirs(self.county_output_dir, exist_ok=True)
        existing_county = os.path.join(self.county_output_dir,
                                       "2014_summary_county_tier1.csv")
        with open(existing_county, "w", encoding="utf-8") as f:
            f.write("year,col\n2014,1\n")

        mock_run_res = MagicMock()
        mock_run_res.stdout = "county_tier1\nstate_tier1\n"
        mock_run.return_value = mock_run_res

        mock_proc = MagicMock()
        mock_proc.stdout = ["col\n", "2\n"]
        mock_proc.wait.return_value = 0
        mock_popen.return_value = mock_proc

        db_path = os.path.join(self.temp_dir, "2014_summary.accdb")
        with patch.object(download_preprocess, "COUNTY_OUTPUT_DIR",
                          self.county_output_dir):
            download_preprocess.export_db_to_csv(db_path, 2014)

        mock_popen.assert_called_once_with(
            ["mdb-export", db_path, "state_tier1"],
            stdout=download_preprocess.subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        self.assertFalse(
            os.path.exists(
                os.path.join(self.temp_dir, "2014_summary_county_tier1.csv")))
        self.assertTrue(
            os.path.exists(
                os.path.join(self.temp_dir, "2014_summary_state_tier1.csv")))

    @staticmethod
    def _build_xlsx_bytes(sheets: dict[str, list[list[object]]]) -> bytes:
        wb = openpyxl.Workbook()
        default_ws = wb.active
        wb.remove(default_ws)
        for title, rows in sheets.items():
            ws = wb.create_sheet(title=title)
            for row in rows:
                ws.append(row)
        buf = io.BytesIO()
        wb.save(buf)
        wb.close()
        return buf.getvalue()

    def test_export_tiers_zip_to_csv(self):
        header = [
            "EPA Region",
            "FIPS Code",
            "County",
            "State",
            "State FIPS code",
            "Tribal Name",
            "Tier 1",
            "Tier 1 Description",
            "Pollutant",
            "Pollutant Description",
            "Pollutant Type",
            "2023 NEI Emissions",
            "Unit of Measure",
        ]
        region_01 = self._build_xlsx_bytes({
            "CTY_TIER1": [
                header,
                [
                    "01", "09110", "Capitol", "09", "CT", None, "01",
                    "Fuel Comb. Elec. Util.", "7439921", "Lead", "CAP/HAP",
                    0.01, "LB"
                ],
                [
                    "01", 9110, "Capitol", "09", "CT", None, "01",
                    "Fuel Comb. Elec. Util.", "CO", "Carbon Monoxide", "CAP",
                    38.5, "TON"
                ],
                [
                    "01", "09110", "Capitol", "09", "CT", None, "01",
                    "Fuel Comb. Elec. Util.", "EC", "Elemental Carbon", "Other",
                    1.2, "TON"
                ],
                [
                    "01", "09110", "Capitol", "09", "CT", None, "01",
                    "Fuel Comb. Elec. Util.", "SO2", "Sulfur Dioxide", "CAP",
                    5.0, "LB"
                ],
                [
                    "01", "09110", "Capitol", "09", "CT", None, "01",
                    "Fuel Comb. Elec. Util.", "NH3", "Ammonia", "CAP", 0, "TON"
                ],
                [
                    "01", "09110", "Capitol", "09", "CT", None, "01",
                    "Fuel Comb. Elec. Util.", "NOX", "Nitrogen Oxides", "CAP",
                    None, "TON"
                ],
            ],
            "CTY_TIER2": [
                header,
                [
                    "01", "09110", "Capitol", "09", "CT", None, "01",
                    "Fuel Comb. Elec. Util.", "VOC", "VOC", "CAP", 99.0, "TON"
                ],
            ],
        })
        region_09 = self._build_xlsx_bytes({
            "CTY_TIER1": [
                header,
                [
                    "09", "88610", None, "88", None,
                    "Tohono OOdham Nation of Arizona", "02",
                    "Fuel Comb. Industrial", "VOC", "Volatile Organic Compound",
                    "CAP", 3.2, "TON"
                ],
            ],
        })
        us_national = self._build_xlsx_bytes({
            "CTY_TIER1": [
                header,
                [
                    "00", "00000", "US", "00", "US", None, "01",
                    "Fuel Comb. Elec. Util.", "CO", "Carbon Monoxide", "CAP",
                    9999.0, "TON"
                ],
            ],
        })
        os.makedirs(self.output_dir, exist_ok=True)
        zip_path = os.path.join(self.output_dir, "2023NEI_Tiers_CAPs_EC_OC.zip")
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("2023NEI_US_Tiers_CAPs_EC_OC.xlsx", us_national)
            zf.writestr("2023NEI_StCty_Tiers_CAPs_EC_OC_Region_09.xlsx",
                        region_09)
            zf.writestr("2023NEI_StCty_Tiers_CAPs_EC_OC_Region_01.xlsx",
                        region_01)

        with patch.object(download_preprocess, "COUNTY_OUTPUT_DIR",
                          self.county_output_dir):
            download_preprocess.export_tiers_zip_to_csv(zip_path, 2023)

        out_csv = os.path.join(self.output_dir,
                               "2023NEI_Tiers_CAPs_EC_OC_county_tier1.csv")
        self.assertTrue(os.path.exists(out_csv))
        self.assertFalse(os.path.exists(out_csv + ".tmp"))
        self.assertFalse(os.path.exists(out_csv + ".tmp.xlsx"))
        with open(out_csv, "r", encoding="utf-8", newline="") as f:
            rows = list(csv.reader(f))
        self.assertEqual(
            rows,
            [
                download_preprocess._NORMALIZED_CSV_HEADER,
                [
                    "2023", "09110", "", "Capitol", "01",
                    "Fuel Comb. Elec. Util.", "CO", "Carbon Monoxide", "38.5"
                ],
                [
                    "2023", "09110", "", "Capitol", "01",
                    "Fuel Comb. Elec. Util.", "NH3", "Ammonia", "0"
                ],
                [
                    "2023", "88610", "Tohono OOdham Nation of Arizona", "",
                    "02", "Fuel Comb. Industrial", "VOC",
                    "Volatile Organic Compound", "3.2"
                ],
            ],
        )

    def test_export_tiers_zip_to_csv_skips_existing_in_county_output_dir(self):
        os.makedirs(self.output_dir, exist_ok=True)
        os.makedirs(self.county_output_dir, exist_ok=True)
        existing = os.path.join(self.county_output_dir,
                                "2023NEI_Tiers_CAPs_EC_OC_county_tier1.csv")
        with open(existing, "w", encoding="utf-8") as f:
            f.write("year,col\n2023,1\n")
        zip_path = os.path.join(self.output_dir, "2023NEI_Tiers_CAPs_EC_OC.zip")

        with patch.object(download_preprocess, "COUNTY_OUTPUT_DIR",
                          self.county_output_dir):
            download_preprocess.export_tiers_zip_to_csv(zip_path, 2023)

        self.assertFalse(
            os.path.exists(
                os.path.join(self.output_dir,
                             "2023NEI_Tiers_CAPs_EC_OC_county_tier1.csv")))

    def test_export_tiers_zip_to_csv_raises_and_cleans_tmp_on_missing_sheet(
            self):
        os.makedirs(self.output_dir, exist_ok=True)
        bad_wb = self._build_xlsx_bytes({"ST_TIER1": [["FIPS Code"]]})
        zip_path = os.path.join(self.output_dir, "2023NEI_Tiers_CAPs_EC_OC.zip")
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("2023NEI_StCty_Tiers_CAPs_EC_OC_Region_01.xlsx", bad_wb)

        with patch.object(download_preprocess, "COUNTY_OUTPUT_DIR",
                          self.county_output_dir):
            with self.assertRaisesRegex(RuntimeError, "CTY_TIER1"):
                download_preprocess.export_tiers_zip_to_csv(zip_path, 2023)

        out_csv = os.path.join(self.output_dir,
                               "2023NEI_Tiers_CAPs_EC_OC_county_tier1.csv")
        self.assertFalse(os.path.exists(out_csv))
        self.assertFalse(os.path.exists(out_csv + ".tmp"))
        self.assertFalse(os.path.exists(out_csv + ".tmp.xlsx"))

    def test_export_tiers_zip_to_csv_raises_on_missing_required_column(self):
        os.makedirs(self.output_dir, exist_ok=True)
        bad_wb = self._build_xlsx_bytes({
            "CTY_TIER1": [
                [
                    "FIPS Code", "Tier 1 Description", "Pollutant",
                    "Unit of Measure"
                ],
                ["09110", "Fuel Comb. Elec. Util.", "CO", "TON"],
            ],
        })
        zip_path = os.path.join(self.output_dir, "2023NEI_Tiers_CAPs_EC_OC.zip")
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("2023NEI_StCty_Tiers_CAPs_EC_OC_Region_01.xlsx", bad_wb)

        with patch.object(download_preprocess, "COUNTY_OUTPUT_DIR",
                          self.county_output_dir):
            with self.assertRaisesRegex(RuntimeError, "emissions_col_matches"):
                download_preprocess.export_tiers_zip_to_csv(zip_path, 2023)

    def test_export_tiers_zip_to_csv_raises_without_stcty_workbooks(self):
        os.makedirs(self.output_dir, exist_ok=True)
        us_wb = self._build_xlsx_bytes({"CTY_TIER1": [["FIPS Code"]]})
        zip_path = os.path.join(self.output_dir, "2023NEI_Tiers_CAPs_EC_OC.zip")
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("2023NEI_US_Tiers_CAPs_EC_OC.xlsx", us_wb)

        with patch.object(download_preprocess, "COUNTY_OUTPUT_DIR",
                          self.county_output_dir):
            with self.assertRaisesRegex(RuntimeError, "No regional StCty"):
                download_preprocess.export_tiers_zip_to_csv(zip_path, 2023)

    @patch("download_preprocess.export_tiers_zip_to_csv")
    @patch("download_preprocess.extract_databases_from_zip", return_value=[])
    @patch("download_preprocess.export_db_to_csv")
    @patch("download_preprocess.download_file")
    @patch("download_preprocess.resolve_file_url")
    @patch("download_preprocess.get_target_years")
    def test_main_moves_county_csv_files(
        self,
        mock_get_years,
        mock_resolve_url,
        mock_download,
        mock_export,
        mock_extract_dbs,
        mock_export_tiers_zip,
    ):
        del mock_extract_dbs
        historical_years = [2008, 2011, 2014, 2017, 2020, 2023]
        mock_get_years.return_value = historical_years + [2026]

        def fake_resolve(year, session=None):
            del session
            if year > 2023:
                return None, None
            if year == 2023:
                return (
                    "https://example.com/2023NEI_Tiers_CAPs_EC_OC.zip",
                    "2023NEI_Tiers_CAPs_EC_OC.zip",
                )
            return (
                f"https://example.com/{year}_summary.mdb",
                f"{year}_summary.mdb",
            )

        def fake_download(url, dest_path, session=None):
            del url, session
            with open(dest_path, "wb") as f:
                f.write(b"data")

        def fake_export(db_path, year):
            del db_path
            county_csv = os.path.join(self.output_dir,
                                      f"{year}_county_summary.csv")
            state_csv = os.path.join(self.output_dir,
                                     f"{year}_state_summary.csv")
            with open(county_csv, "w", encoding="utf-8") as f:
                f.write(f"year,col\n{year},1\n")
            with open(state_csv, "w", encoding="utf-8") as f:
                f.write(f"year,col\n{year},2\n")

        def fake_export_tiers(zip_path, year):
            del zip_path
            county_csv = os.path.join(self.output_dir,
                                      f"{year}_county_summary.csv")
            with open(county_csv, "w", encoding="utf-8") as f:
                f.write(f"year,col\n{year},1\n")

        mock_resolve_url.side_effect = fake_resolve
        mock_download.side_effect = fake_download
        mock_export.side_effect = fake_export
        mock_export_tiers_zip.side_effect = fake_export_tiers

        with patch.object(download_preprocess, "OUTPUT_DIR", self.output_dir), \
             patch.object(download_preprocess, "COUNTY_OUTPUT_DIR", self.county_output_dir):
            download_preprocess.main()

        mock_export_tiers_zip.assert_called_once_with(
            os.path.join(self.output_dir, "2023NEI_Tiers_CAPs_EC_OC.zip"), 2023)
        for year in historical_years:
            self.assertTrue(
                os.path.exists(
                    os.path.join(self.county_output_dir,
                                 f"{year}_county_summary.csv")))
            self.assertFalse(
                os.path.exists(
                    os.path.join(self.output_dir,
                                 f"{year}_county_summary.csv")))
            if year <= 2020:
                self.assertTrue(
                    os.path.exists(
                        os.path.join(self.output_dir,
                                     f"{year}_state_summary.csv")))

    @patch("download_preprocess.resolve_file_url")
    @patch("download_preprocess.get_target_years")
    def test_main_raises_when_historical_cycle_missing_summary(
        self,
        mock_get_years,
        mock_resolve_url,
    ):
        for year in (2008, 2023):
            mock_get_years.return_value = [year]
            mock_resolve_url.return_value = (None, None)

            with patch.object(download_preprocess, "OUTPUT_DIR", self.output_dir), \
                 patch.object(download_preprocess, "COUNTY_OUTPUT_DIR", self.county_output_dir):
                with self.assertRaisesRegex(RuntimeError, str(year)):
                    download_preprocess.main()

    @patch("download_preprocess.export_db_to_csv")
    @patch("download_preprocess.download_file")
    @patch("download_preprocess.resolve_file_url")
    @patch("download_preprocess.get_target_years")
    def test_main_raises_when_historical_county_csv_missing_or_empty(
        self,
        mock_get_years,
        mock_resolve_url,
        mock_download,
        mock_export,
    ):
        mock_get_years.return_value = [2008, 2011, 2014, 2017, 2020, 2023]
        mock_resolve_url.side_effect = lambda year, session=None: (
            f"https://example.com/{year}_summary.mdb",
            f"{year}_summary.mdb",
        )

        def fake_download(url, dest_path, session=None):
            del url, session
            with open(dest_path, "wb") as f:
                f.write(b"mdb")

        def fake_export(db_path, year):
            del db_path
            if year in (2014, 2023):
                return  # Missing county CSV
            county_csv = os.path.join(self.output_dir,
                                      f"{year}_county_summary.csv")
            with open(county_csv, "w", encoding="utf-8") as f:
                if year == 2017:
                    f.write("year,col\n")  # Header-only (empty) CSV
                else:
                    f.write(f"year,col\n{year},1\n")

        mock_download.side_effect = fake_download
        mock_export.side_effect = fake_export

        with patch.object(download_preprocess, "OUTPUT_DIR", self.output_dir), \
             patch.object(download_preprocess, "COUNTY_OUTPUT_DIR", self.county_output_dir):
            with self.assertRaisesRegex(RuntimeError, r"\[2014, 2017, 2023\]"):
                download_preprocess.main()


if __name__ == "__main__":
    unittest.main()
