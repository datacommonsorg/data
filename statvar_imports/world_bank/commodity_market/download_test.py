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
"""Unit tests for download.py."""

import os
import sys
import tempfile
import unittest
from unittest import mock

import pandas as pd
import requests

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import download


class DownloadTest(unittest.TestCase):

    def setUp(self):
        super().setUp()
        self.orig_cwd = os.getcwd()
        self.temp_dir = tempfile.TemporaryDirectory()
        os.chdir(self.temp_dir.name)
        os.makedirs("input", exist_ok=True)

    def tearDown(self):
        os.chdir(self.orig_cwd)
        self.temp_dir.cleanup()
        super().tearDown()

    def _build_monthly_prices_sheet(self):
        rows = [
            [None, None, None],
            [None, None, None],
            [None, None, None],
            [None, None, None],
            [None, "Crude oil, average", "Coal, Australian"],
            [None, "($/bbl)", "($/mt)"],
            ["1960M01", 1.63, "..."],
            ["1960M02", 1.63, 12.5],
        ]
        return pd.DataFrame(rows)

    def _build_monthly_indices_sheet(self):
        rows = [
            [None, None, None],
            [None, None, None],
            [None, None, None],
            [None, None, None],
            [None, None, None],
            [None, "Energy", None],
            [None, "Index", "Non-Energy"],
            [None, "(2010=100)", "Index"],
            [None, None, "(2010=100)"],
            ["1960M01", 2.05, ".."],
            ["1960M02", 2.10, 15.3],
        ]
        return pd.DataFrame(rows)

    def _build_annual_indices_sheet(self):
        rows = [
            [None, None, None],
            [None, None, None],
            [None, None, None],
            [None, None, None],
            [None, None, None],
            [None, "Energy", None],
            [None, "Index", "Agriculture"],
            [None, "(2010=100)", "Index"],
            [None, None, "(2010=100)"],
            [1960, 2.05, "…"],
            [1961, 2.10, 18.4],
        ]
        return pd.DataFrame(rows)

    def _build_annual_prices_sheet(self):
        # Column 0 contains only floats/NaNs so pandas infers float64 dtype,
        # verifying that process_xlsx casts to object before assigning "Year".
        rows = [
            [float("nan"), None, None],
            [float("nan"), None, None],
            [float("nan"), None, None],
            [float("nan"), None, None],
            [float("nan"), "Nominal US Dollars", None],
            [float("nan"), "($/bbl)", "($/mt)"],
            [float("nan"), "Crude oil, average", "Coal, Australian"],
            [1960.0, 1.63, "..."],
            [1961.0, 1.57, 14.2],
        ]
        return pd.DataFrame(rows)

    def test_process_xlsx_all_six_sheets(self):
        xlsx_path = os.path.join(self.temp_dir.name, "test_commodity.xlsx")
        with pd.ExcelWriter(xlsx_path, engine="openpyxl") as writer:
            self._build_monthly_prices_sheet().to_excel(
                writer, sheet_name="Monthly Prices", index=False, header=False)
            self._build_monthly_indices_sheet().to_excel(
                writer, sheet_name="Monthly Indices", index=False, header=False)
            self._build_annual_indices_sheet().to_excel(
                writer,
                sheet_name="Annual Indices (Nominal)",
                index=False,
                header=False)
            self._build_annual_indices_sheet().to_excel(
                writer,
                sheet_name="Annual Indices (Real)",
                index=False,
                header=False)
            self._build_annual_prices_sheet().to_excel(
                writer,
                sheet_name="Annual Prices (Nominal)",
                index=False,
                header=False)
            self._build_annual_prices_sheet().to_excel(
                writer,
                sheet_name="Annual Prices (Real)",
                index=False,
                header=False)

        download.process_xlsx(xlsx_path)

        # 1. Monthly Prices
        mp_df = pd.read_csv(os.path.join("input", "monthly_prices_data.csv"))
        self.assertEqual(
            list(mp_df.columns),
            ["Year", "Month", "Crude oil, average", "Coal, Australian"])
        self.assertEqual(mp_df.iloc[0]["Crude oil, average"], "($/bbl)")
        self.assertEqual(
            str(mp_df.iloc[1]["Year"]),
            "1960.0" if "." in str(mp_df.iloc[1]["Year"]) else "1960")
        self.assertEqual(mp_df.iloc[1]["Month"], "M01")
        self.assertTrue(pd.isna(mp_df.iloc[1]["Coal, Australian"]))

        # 2. Monthly Indices
        mi_df = pd.read_csv(os.path.join("input", "monthly_indices_data.csv"))
        self.assertEqual(list(mi_df.columns), [
            "Year", "Month", "Energy Index (2010=100)",
            "Non-Energy Index (2010=100)"
        ])
        self.assertEqual(int(mi_df.iloc[0]["Year"]), 1960)
        self.assertEqual(mi_df.iloc[0]["Month"], "M01")
        self.assertTrue(pd.isna(mi_df.iloc[0]["Non-Energy Index (2010=100)"]))
        self.assertAlmostEqual(
            float(mi_df.iloc[1]["Non-Energy Index (2010=100)"]), 15.3)

        # 3 & 4. Annual Indices (Nominal & Real)
        for csv_name in [
                "annual_indices_nominal_data.csv",
                "annual_indices_real_data.csv"
        ]:
            ai_df = pd.read_csv(os.path.join("input", csv_name))
            self.assertEqual(list(ai_df.columns), [
                "Year", "Energy Index (2010=100)",
                "Agriculture Index (2010=100)"
            ])
            self.assertEqual(int(ai_df.iloc[0]["Year"]), 1960)
            self.assertTrue(
                pd.isna(ai_df.iloc[0]["Agriculture Index (2010=100)"]))
            self.assertAlmostEqual(
                float(ai_df.iloc[1]["Agriculture Index (2010=100)"]), 18.4)

        # 5 & 6. Annual Prices (Nominal & Real)
        for csv_name in [
                "annual_prices_nominal_data.csv", "annual_prices_real_data.csv"
        ]:
            ap_df = pd.read_csv(os.path.join("input", csv_name), header=None)
            self.assertEqual(ap_df.iloc[6, 0], "Year")
            self.assertEqual(ap_df.iloc[6, 1], "Crude oil, average")
            self.assertTrue(pd.isna(ap_df.iloc[7, 2]))
            self.assertAlmostEqual(float(ap_df.iloc[8, 2]), 14.2)

    @mock.patch.object(download.requests, "get")
    def test_get_latest_cmo_urls_success(self, mock_get):
        mock_resp = mock.Mock()
        mock_resp.status_code = 200
        mock_resp.text = ('<a href="https://thedocs.worldbank.org/en/doc/'
                          '18675f1d1639c7a34d463f59263ba0a2-0050012025/related/'
                          'CMO-Historical-Data-Monthly.xlsx">Old Monthly</a>'
                          '<a href="https://thedocs.worldbank.org/en/doc/'
                          '74e8be41ceb20fa0da750cda2f6b9e4e-0050012026/related/'
                          'CMO-Historical-Data-Monthly.xlsx">Monthly</a>'
                          '<a href="https://thedocs.worldbank.org/en/doc/'
                          '74e8be41ceb20fa0da750cda2f6b9e4e-0050012026/related/'
                          'CMO-Historical-Data-Annual.xlsx">Annual</a>')
        mock_resp.raise_for_status.return_value = None
        mock_get.return_value = mock_resp

        monthly_url, annual_url = download.get_latest_cmo_urls()
        self.assertEqual(
            monthly_url,
            "https://thedocs.worldbank.org/en/doc/"
            "74e8be41ceb20fa0da750cda2f6b9e4e-0050012026/related/"
            "CMO-Historical-Data-Monthly.xlsx",
        )
        self.assertEqual(
            annual_url,
            "https://thedocs.worldbank.org/en/doc/"
            "74e8be41ceb20fa0da750cda2f6b9e4e-0050012026/related/"
            "CMO-Historical-Data-Annual.xlsx",
        )

    @mock.patch.object(download.requests, "get")
    def test_get_latest_cmo_urls_missing_raises(self, mock_get):
        mock_resp = mock.Mock()
        mock_resp.status_code = 200
        mock_resp.text = "<html>No Excel links here</html>"
        mock_resp.raise_for_status.return_value = None
        mock_get.return_value = mock_resp

        with self.assertRaises(RuntimeError):
            download.get_latest_cmo_urls()

    @mock.patch.object(download.requests, "get")
    def test_get_latest_cmo_urls_partial_missing_raises(self, mock_get):
        only_monthly_html = (
            '<a href="https://thedocs.worldbank.org/en/doc/'
            '74e8be41ceb20fa0da750cda2f6b9e4e-0050012026/related/'
            'CMO-Historical-Data-Monthly.xlsx">Monthly</a>')
        only_annual_html = (
            '<a href="https://thedocs.worldbank.org/en/doc/'
            '74e8be41ceb20fa0da750cda2f6b9e4e-0050012026/related/'
            'CMO-Historical-Data-Annual.xlsx">Annual</a>')

        for html in (only_monthly_html, only_annual_html):
            mock_resp = mock.Mock()
            mock_resp.status_code = 200
            mock_resp.text = html
            mock_resp.raise_for_status.return_value = None
            mock_get.return_value = mock_resp

            with self.assertRaises(RuntimeError):
                download.get_latest_cmo_urls()

    @mock.patch("time.sleep", return_value=None)
    @mock.patch.object(download.requests, "get")
    def test_download_file_retries_transient_timeout(self, mock_get, _):
        mock_resp = mock.Mock()
        mock_resp.status_code = 200
        mock_resp.headers = {
            "Content-Type":
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        }
        mock_resp.content = b"PK\x03\x04excel-bytes"
        mock_resp.raise_for_status.return_value = None
        mock_get.side_effect = [requests.Timeout("timed out"), mock_resp]

        dest = os.path.join("input", "downloaded_files", "monthly.xlsx")
        download.download_file("https://example.com/monthly.xlsx", dest)

        self.assertEqual(mock_get.call_count, 2)
        with open(dest, "rb") as f:
            self.assertEqual(f.read(), b"PK\x03\x04excel-bytes")

    @mock.patch("time.sleep", return_value=None)
    @mock.patch.object(download.requests, "get")
    def test_download_file_retries_transient_http_5xx(self, mock_get, _):
        transient_resp = mock.Mock()
        transient_resp.status_code = 503

        ok_resp = mock.Mock()
        ok_resp.status_code = 200
        ok_resp.headers = {
            "Content-Type":
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        }
        ok_resp.content = b"PK\x03\x04recovered-bytes"
        ok_resp.raise_for_status.return_value = None

        mock_get.side_effect = [transient_resp, ok_resp]

        dest = os.path.join("input", "downloaded_files", "annual.xlsx")
        download.download_file("https://example.com/annual.xlsx", dest)

        self.assertEqual(mock_get.call_count, 2)
        with open(dest, "rb") as f:
            self.assertEqual(f.read(), b"PK\x03\x04recovered-bytes")

    @mock.patch("time.sleep", return_value=None)
    @mock.patch.object(download.requests, "get")
    def test_download_file_does_not_retry_http_4xx(self, mock_get, _):
        not_found_resp = mock.Mock()
        not_found_resp.status_code = 404
        not_found_resp.raise_for_status.side_effect = requests.HTTPError(
            "404 Client Error", response=not_found_resp)
        mock_get.return_value = not_found_resp

        dest = os.path.join("input", "downloaded_files", "missing.xlsx")
        with self.assertRaises(requests.HTTPError):
            download.download_file("https://example.com/missing.xlsx", dest)

        self.assertEqual(mock_get.call_count, 1)

    @mock.patch.object(download.requests, "get")
    def test_download_file_rejects_html_soft_404(self, mock_get):
        html_resp = mock.Mock()
        html_resp.status_code = 200
        html_resp.headers = {"Content-Type": "text/html; charset=utf-8"}
        html_resp.content = b"<html><body>404 Not Found</body></html>"
        html_resp.raise_for_status.return_value = None
        mock_get.return_value = html_resp

        dest = os.path.join("input", "downloaded_files", "soft404.xlsx")
        with self.assertRaises(ValueError):
            download.download_file("https://example.com/soft404.xlsx", dest)

        self.assertFalse(os.path.exists(dest))

    @mock.patch.object(download.requests, "get")
    def test_download_file_rejects_non_zip_content(self, mock_get):
        bad_resp = mock.Mock()
        bad_resp.status_code = 200
        bad_resp.headers = {"Content-Type": "application/octet-stream"}
        bad_resp.content = b"not-a-zip-file"
        bad_resp.raise_for_status.return_value = None
        mock_get.return_value = bad_resp

        dest = os.path.join("input", "downloaded_files", "bad.xlsx")
        with self.assertRaises(ValueError):
            download.download_file("https://example.com/bad.xlsx", dest)

        self.assertFalse(os.path.exists(dest))

    @mock.patch.object(download.os, "replace", side_effect=OSError("disk full"))
    @mock.patch.object(download.requests, "get")
    def test_download_file_atomic_write_cleans_up_temp_file(self, mock_get, _):
        ok_resp = mock.Mock()
        ok_resp.status_code = 200
        ok_resp.headers = {"Content-Type": "application/octet-stream"}
        ok_resp.content = b"PK\x03\x04valid-zip"
        ok_resp.raise_for_status.return_value = None
        mock_get.return_value = ok_resp

        dest_dir = os.path.join("input", "downloaded_files")
        dest = os.path.join(dest_dir, "atomic.xlsx")
        with self.assertRaises(OSError):
            download.download_file("https://example.com/atomic.xlsx", dest)

        self.assertFalse(os.path.exists(dest))
        self.assertEqual(os.listdir(dest_dir), [])


if __name__ == "__main__":
    unittest.main()
