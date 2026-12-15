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
"""Unit tests for Census SAIPE download_script.py."""

import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import pandas as pd

_SCRIPT_PATH = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _SCRIPT_PATH)
sys.modules.pop("download_script", None)
import download_script


class DownloadScriptTest(unittest.TestCase):

    def setUp(self):
        self.test_dir = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.test_dir.name)

    def tearDown(self):
        self.test_dir.cleanup()

    def test_process_xls_standard_format(self):
        raw_df = pd.DataFrame([
            [
                "Table with column headers in row 3", None, None, None, None,
                None, None
            ],
            [
                "2025 Poverty Estimates for School districts", None, None, None,
                None, None, None
            ],
            [
                "State Postal Code",
                "State FIPS Code",
                "District ID",
                "Name",
                "Estimated Total Population",
                "Estimated Population 5-17",
                "Estimated number of relevant children 5 to 17 years old in poverty who are related to the householder",
            ],
            [
                "AL", "01", "00190", "Alabaster City School District", 35716,
                6555, 625
            ],
        ])
        xls_path = self.tmp_path / "ussd25.xls"
        xls_path.write_bytes(b"placeholder")

        with patch.object(pd, "read_excel", return_value=raw_df):
            download_script._process_xls(xls_path, 2025)

        xlsx_path = self.tmp_path / "ussd25.xlsx"
        self.assertTrue(xlsx_path.exists())
        self.assertFalse(xls_path.exists())

        out_df = pd.read_excel(xlsx_path, dtype=str)
        self.assertEqual(
            list(out_df.columns),
            download_script._CANONICAL_COLUMNS + ["Year"],
        )
        self.assertEqual(len(out_df), 1)
        self.assertEqual(out_df.loc[0, "State FIPS Code"], "01")
        self.assertEqual(out_df.loc[0, "District ID"], "00190")
        self.assertEqual(out_df.loc[0, "Name"],
                         "Alabaster City School District")
        self.assertEqual(out_df.loc[0, "Estimated Total Population"], "35716")
        self.assertEqual(out_df.loc[0, "Estimated Population 5-17"], "6555")
        self.assertEqual(
            out_df.loc[
                0,
                "Estimated number of relevant children 5 to 17 years old in poverty who are related to the householder",
            ],
            "625",
        )
        self.assertEqual(out_df.loc[0, "Year"], "2025")

    def test_process_xls_raw_sas_format_2024(self):
        raw_df = pd.DataFrame([
            [
                "rpopall_24",
                "state",
                "distid",
                "name",
                "STABREV",
                "saepov5_17rv_24",
                "rpop5_17v_24",
            ],
            [
                35276, "01", "00190", "Alabaster City School District", "AL",
                675, 6592
            ],
        ])
        xls_path = self.tmp_path / "ussd24.xls"
        xls_path.write_bytes(b"placeholder")

        with patch.object(pd, "read_excel", return_value=raw_df):
            download_script._process_xls(xls_path, 2024)

        xlsx_path = self.tmp_path / "ussd24.xlsx"
        self.assertTrue(xlsx_path.exists())
        self.assertFalse(xls_path.exists())

        out_df = pd.read_excel(xlsx_path, dtype=str)
        self.assertEqual(
            list(out_df.columns),
            download_script._CANONICAL_COLUMNS + ["Year"],
        )
        self.assertEqual(len(out_df), 1)
        self.assertEqual(out_df.loc[0, "State Postal Code"], "AL")
        self.assertEqual(out_df.loc[0, "State FIPS Code"], "01")
        self.assertEqual(out_df.loc[0, "District ID"], "00190")
        self.assertEqual(out_df.loc[0, "Name"],
                         "Alabaster City School District")
        self.assertEqual(out_df.loc[0, "Estimated Total Population"], "35276")
        self.assertEqual(out_df.loc[0, "Estimated Population 5-17"], "6592")
        self.assertEqual(
            out_df.loc[
                0,
                "Estimated number of relevant children 5 to 17 years old in poverty who are related to the householder",
            ],
            "675",
        )
        self.assertEqual(out_df.loc[0, "Year"], "2024")

    def test_process_xls_missing_header_raises(self):
        raw_df = pd.DataFrame([
            ["Unrecognized", "Column", "Names"],
            [1, 2, 3],
        ])
        xls_path = self.tmp_path / "ussd99.xls"
        xls_path.write_bytes(b"placeholder")

        with patch.object(pd, "read_excel", return_value=raw_df):
            with self.assertRaises(RuntimeError):
                download_script._process_xls(xls_path, 2099)

        self.assertFalse((self.tmp_path / "ussd99.xlsx").exists())

    def test_process_xls_incomplete_standard_headers_raises(self):
        raw_df = pd.DataFrame([
            [
                "State Postal Code", "State FIPS Code", "District ID", "Name",
                "Estimated Total Population"
            ],
            ["AL", "01", "00190", "Alabaster City School District", 35716],
        ])
        xls_path = self.tmp_path / "ussd25_bad.xls"
        xls_path.write_bytes(b"placeholder")

        with patch.object(pd, "read_excel", return_value=raw_df):
            with self.assertRaises(RuntimeError):
                download_script._process_xls(xls_path, 2025)

        self.assertFalse((self.tmp_path / "ussd25_bad.xlsx").exists())

    def test_process_xls_incomplete_raw_headers_raises(self):
        raw_df = pd.DataFrame([
            ["rpopall_24", "state", "distid", "name", "STABREV"],
            [35276, "01", "00190", "Alabaster City School District", "AL"],
        ])
        xls_path = self.tmp_path / "ussd24_bad.xls"
        xls_path.write_bytes(b"placeholder")

        with patch.object(pd, "read_excel", return_value=raw_df):
            with self.assertRaises(RuntimeError):
                download_script._process_xls(xls_path, 2024)

        self.assertFalse((self.tmp_path / "ussd24_bad.xlsx").exists())


if __name__ == "__main__":
    unittest.main()
