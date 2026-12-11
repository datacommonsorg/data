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
"""Unit tests for Commerce EDA Persistent Poverty Counties download script."""

import io
import os
import sys
import tempfile
import unittest
from unittest import mock
from urllib import parse
from xml.etree import ElementTree as ET
import zipfile
import zlib

import openpyxl
from openpyxl.utils.exceptions import InvalidFileException
import pandas as pd

MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.abspath(os.path.join(MODULE_DIR, "..", ".."))
sys.path.insert(0, PROJECT_ROOT)

from statvar_imports.commerce_eda_poverty import download_poverty
from statvar_imports.commerce_eda_poverty.download_poverty import EDA_PPC_MIRROR_URL
from statvar_imports.commerce_eda_poverty.download_poverty import EDA_PPC_XLSX_URL
from statvar_imports.commerce_eda_poverty.download_poverty import HTTP_HEADERS
from statvar_imports.commerce_eda_poverty.download_poverty import download_file
from statvar_imports.commerce_eda_poverty.download_poverty import download_poverty_dataset
from statvar_imports.commerce_eda_poverty.download_poverty import extract_sheet_to_csv


def _make_response(content=b"",
                   status_code=200,
                   content_type="application/octet-stream"):
    """Creates a mock HTTP response object."""
    resp = mock.MagicMock()
    resp.status_code = status_code
    resp.content = content
    resp.headers = {"Content-Type": content_type}
    resp.raise_for_status.return_value = None
    return resp


def _create_mock_eda_workbook(filepath=None):
    """Creates a mock Excel workbook containing the Underlying_Data worksheet."""
    wb = openpyxl.Workbook()
    try:
        # Sheet 1: Readme
        ws_readme = wb.active
        ws_readme.title = "EDA Read Me"
        ws_readme.append(["FY2023 PERSISTENT POVERTY COUNTIES (PPCs)", ""])

        # Sheet 2: Underlying_Data
        ws_data = wb.create_sheet(title="Underlying_Data")
        ws_data.append([
            "Table. FY2023 Persistent Poverty County Status - as of Data Year 2021",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
        ])
        ws_data.append([
            "Identifing Information",
            "",
            "Census Bureau Data",
            "",
            "",
            "",
            "FY23 Persistent Poverty",
            "Census GEO PPC Code",
        ])
        ws_data.append([
            "Name",
            "GEOID",
            "1990 Decennial Census, % in Poverty",
            "2000 Decennial Census, % in Poverty",
            "Most Recent Estimate, % in Poverty* ",
            "Data Source―Most Recent Estimate",
            "",
            "",
        ])
        ws_data.append([
            "Autauga County, AL",
            "01001",
            15.7,
            10.9,
            13.3,
            "SAIPE, 2021",
            "No",
            1,
        ])
        ws_data.append([
            "Barbour County, AL",
            "01005",
            25.2,
            26.8,
            29.0,
            "SAIPE, 2021",
            "Yes",
            2,
        ])
        ws_data.append([
            "Eastern District, AS",
            "60010",
            56.0,
            58.6,
            52.2,
            "Decennial Census, 2020",
            "Yes",
            2,
        ])

        if filepath:
            wb.save(filepath)
            return filepath

        bio = io.BytesIO()
        wb.save(bio)
        return bio.getvalue()
    finally:
        wb.close()


class TestDownloadPoverty(unittest.TestCase):

    def test_download_file_success(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            out_file = os.path.join(tmpdir, "test.xlsx")
            test_content = b"PK\x03\x04test_content"
            mock_session = mock.MagicMock()
            mock_session.get.return_value = _make_response(content=test_content,
                                                           status_code=200)

            content = download_file(
                "https://example.gov/EDA_FY23_PPCs.xlsx",
                out_file,
                session=mock_session,
                max_retries=1,
            )

            self.assertEqual(content, test_content)
            mock_session.get.assert_called_once_with(
                "https://example.gov/EDA_FY23_PPCs.xlsx",
                headers=HTTP_HEADERS,
                timeout=60,
            )
            self.assertTrue(os.path.exists(out_file))
            with open(out_file, "rb") as f:
                self.assertEqual(f.read(), test_content)

    def test_download_file_passes_headers_and_timeout(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            out_file = os.path.join(tmpdir, "params.xlsx")
            test_content = b"PK\x03\x04param_test"
            mock_session = mock.MagicMock()
            mock_session.get.return_value = _make_response(content=test_content,
                                                           status_code=200)

            content = download_file(
                "https://example.gov/EDA_FY23_PPCs.xlsx",
                out_file,
                session=mock_session,
                max_retries=5,
                timeout=45,
                require_zip_signature=True,
            )

            self.assertEqual(content, test_content)
            mock_session.get.assert_called_once_with(
                "https://example.gov/EDA_FY23_PPCs.xlsx",
                headers=HTTP_HEADERS,
                timeout=45,
            )

    def test_download_file_permanent_403_fails_fast_without_retry(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            out_file = os.path.join(tmpdir, "forbidden.xlsx")
            mock_session = mock.MagicMock()
            mock_session.get.return_value = _make_response(
                content=b"<html>Just a moment...</html>",
                status_code=403,
                content_type="text/html",
            )

            with self.assertRaises(RuntimeError) as ctx:
                download_file(
                    "https://example.gov/EDA_FY23_PPCs.xlsx",
                    out_file,
                    session=mock_session,
                    max_retries=3,
                    backoff_base_seconds=0,
                )

            self.assertIn("403", str(ctx.exception))
            mock_session.get.assert_called_once()
            self.assertFalse(os.path.exists(out_file))

    def test_download_file_transient_503_retries_then_succeeds(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            out_file = os.path.join(tmpdir, "retry.xlsx")
            test_content = b"PK\x03\x04recovered"
            mock_session = mock.MagicMock()
            mock_session.get.side_effect = [
                _make_response(content=b"Service Unavailable", status_code=503),
                _make_response(content=test_content, status_code=200),
            ]

            content = download_file(
                "https://example.gov/EDA_FY23_PPCs.xlsx",
                out_file,
                session=mock_session,
                max_retries=3,
                require_zip_signature=True,
                backoff_base_seconds=0,
            )

            self.assertEqual(content, test_content)
            self.assertEqual(mock_session.get.call_count, 2)
            self.assertTrue(os.path.exists(out_file))

    def test_download_file_empty_body_raises(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            out_file = os.path.join(tmpdir, "empty.xlsx")
            mock_session = mock.MagicMock()
            mock_session.get.return_value = _make_response(content=b"",
                                                           status_code=200)

            with self.assertRaises(RuntimeError):
                download_file(
                    "https://example.gov/EDA_FY23_PPCs.xlsx",
                    out_file,
                    session=mock_session,
                    max_retries=1,
                )

            mock_session.get.assert_called_once()
            self.assertFalse(os.path.exists(out_file))

    def test_download_file_session_without_mount_supported(self):

        class DuckSession:

            def __init__(self):
                self.call_count = 0

            def get(self, url, headers=None, timeout=None, **kwargs):
                self.call_count += 1
                resp = mock.MagicMock()
                resp.status_code = 200
                resp.content = b"duck_data"
                resp.headers = {"Content-Type": "application/octet-stream"}
                resp.raise_for_status.return_value = None
                return resp

        with tempfile.TemporaryDirectory() as tmpdir:
            out_file = os.path.join(tmpdir, "duck.xlsx")
            duck_session = DuckSession()
            content = download_file(
                "https://example.gov/duck.xlsx",
                out_file,
                session=duck_session,
            )

            self.assertEqual(content, b"duck_data")
            self.assertEqual(duck_session.call_count, 1)
            self.assertTrue(os.path.exists(out_file))
            with open(out_file, "rb") as f:
                self.assertEqual(f.read(), b"duck_data")

    def test_extract_sheet_to_csv_from_bytes(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            csv_path = os.path.join(tmpdir, "extracted.csv")
            excel_bytes = _create_mock_eda_workbook()

            extract_sheet_to_csv(excel_bytes,
                                 csv_path,
                                 target_sheet_name="Underlying_Data")
            self.assertTrue(os.path.exists(csv_path))

            df = pd.read_csv(csv_path, skiprows=2, dtype=str)
            self.assertEqual(len(df), 3)
            self.assertIn("GEOID", df.columns)
            self.assertEqual(list(df["GEOID"]), ["01001", "01005", "60010"])

    def test_extract_sheet_to_csv_from_file_path(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            xlsx_path = os.path.join(tmpdir, "EDA_FY23_PPCs.xlsx")
            csv_path = os.path.join(tmpdir, "Poverty.csv")
            _create_mock_eda_workbook(xlsx_path)

            extract_sheet_to_csv(xlsx_path, csv_path)
            self.assertTrue(os.path.exists(csv_path))

            df = pd.read_csv(csv_path, skiprows=2, dtype=str)
            self.assertEqual(len(df), 3)
            self.assertIn("GEOID", df.columns)

    def test_download_poverty_dataset_with_input_file_csv(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            src_csv = os.path.join(tmpdir, "source_input.csv")
            dst_xlsx = os.path.join(tmpdir, "out.xlsx")
            dst_csv = os.path.join(tmpdir, "out.csv")
            raw_csv = os.path.join(tmpdir, "raw.csv")

            with open(src_csv, "w", encoding="utf-8") as f:
                f.write("Line 1\nLine 2\nName,GEOID\nCounty A,01001\n")

            res = download_poverty_dataset(
                input_file=src_csv,
                output_xlsx_path=dst_xlsx,
                output_csv_path=dst_csv,
                raw_csv_path=raw_csv,
            )

            self.assertEqual(res, dst_csv)
            self.assertTrue(os.path.exists(dst_csv))
            self.assertTrue(os.path.exists(raw_csv))
            with open(dst_csv, "r", encoding="utf-8") as f:
                content = f.read()
            self.assertIn("County A,01001", content)

    def test_download_poverty_dataset_with_input_file_xlsx(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            src_xlsx = os.path.join(tmpdir, "source_input.xlsx")
            dst_xlsx = os.path.join(tmpdir, "EDA_FY23_PPCs.xlsx")
            dst_csv = os.path.join(tmpdir, "Poverty.csv")
            raw_csv = os.path.join(tmpdir, "Poverty_original.csv")

            _create_mock_eda_workbook(src_xlsx)

            res = download_poverty_dataset(
                input_file=src_xlsx,
                output_xlsx_path=dst_xlsx,
                output_csv_path=dst_csv,
                raw_csv_path=raw_csv,
            )

            self.assertEqual(res, dst_csv)
            self.assertTrue(os.path.exists(dst_xlsx))
            self.assertTrue(os.path.exists(dst_csv))
            self.assertTrue(os.path.exists(raw_csv))

            df = pd.read_csv(dst_csv, skiprows=2, dtype=str)
            self.assertEqual(len(df), 3)

    def test_download_poverty_dataset_primary_fail_mirror_succeed(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            dst_xlsx = os.path.join(tmpdir, "EDA_FY23_PPCs.xlsx")
            dst_csv = os.path.join(tmpdir, "Poverty.csv")
            raw_csv = os.path.join(tmpdir, "Poverty_original.csv")

            excel_bytes = _create_mock_eda_workbook()

            def mock_get(url, **kwargs):
                if parse.urlparse(url).netloc == "www.eda.gov":
                    return _make_response(content=b"Forbidden", status_code=403)
                return _make_response(content=excel_bytes, status_code=200)

            with mock.patch("requests.Session.get", side_effect=mock_get):
                res = download_poverty_dataset(
                    source_url=EDA_PPC_XLSX_URL,
                    mirror_url=EDA_PPC_MIRROR_URL,
                    output_xlsx_path=dst_xlsx,
                    output_csv_path=dst_csv,
                    raw_csv_path=raw_csv,
                    max_retries=1,
                )

            self.assertEqual(res, dst_csv)
            self.assertTrue(os.path.exists(dst_xlsx))
            self.assertTrue(os.path.exists(dst_csv))
            df = pd.read_csv(dst_csv, skiprows=2, dtype=str)
            self.assertEqual(len(df), 3)

    def test_download_poverty_dataset_missing_input_file_raises(self):
        with self.assertRaises(FileNotFoundError):
            download_poverty_dataset(input_file="/nonexistent/path/Poverty.csv")

    def test_download_poverty_dataset_all_urls_fail_raises_and_cleans_stale_files(
        self,):
        with tempfile.TemporaryDirectory() as tmpdir:
            dst_xlsx = os.path.join(tmpdir, "EDA_FY23_PPCs.xlsx")
            dst_csv = os.path.join(tmpdir, "Poverty.csv")
            dst_raw_csv = os.path.join(tmpdir, "Poverty_original.csv")
            for p in [dst_xlsx, dst_csv, dst_raw_csv]:
                with open(p, "w", encoding="utf-8") as f:
                    f.write("stale_data")

            with mock.patch(
                    "requests.Session.get",
                    return_value=_make_response(content=b"Unavailable",
                                                status_code=503),
            ), self.assertRaises(RuntimeError) as ctx:
                download_poverty_dataset(
                    source_url="https://example.gov/p1.xlsx",
                    mirror_url="https://example.gov/m1.xlsx",
                    output_xlsx_path=dst_xlsx,
                    output_csv_path=dst_csv,
                    raw_csv_path=dst_raw_csv,
                    max_retries=1,
                )

            self.assertIn("Failed to acquire dataset from all URLs",
                          str(ctx.exception))
            self.assertFalse(os.path.exists(dst_xlsx))
            self.assertFalse(os.path.exists(dst_csv))
            self.assertFalse(os.path.exists(dst_raw_csv))

    def test_download_poverty_dataset_primary_html_challenge_mirror_succeed(
        self,):
        with tempfile.TemporaryDirectory() as tmpdir:
            dst_xlsx = os.path.join(tmpdir, "EDA_FY23_PPCs.xlsx")
            dst_csv = os.path.join(tmpdir, "Poverty.csv")
            raw_csv = os.path.join(tmpdir, "Poverty_original.csv")

            excel_bytes = _create_mock_eda_workbook()

            def mock_get(url, **kwargs):
                if parse.urlparse(url).netloc == "www.eda.gov":
                    return _make_response(
                        content=(b"<!DOCTYPE html><html><title>Just a moment..."
                                 b"</title></html>"),
                        status_code=200,
                        content_type="text/html",
                    )
                return _make_response(content=excel_bytes, status_code=200)

            with mock.patch("requests.Session.get", side_effect=mock_get):
                res = download_poverty_dataset(
                    source_url=EDA_PPC_XLSX_URL,
                    mirror_url=EDA_PPC_MIRROR_URL,
                    output_xlsx_path=dst_xlsx,
                    output_csv_path=dst_csv,
                    raw_csv_path=raw_csv,
                    max_retries=1,
                )

            self.assertEqual(res, dst_csv)
            self.assertTrue(os.path.exists(dst_xlsx))
            self.assertTrue(os.path.exists(dst_csv))
            df = pd.read_csv(dst_csv, skiprows=2, dtype=str)
            self.assertEqual(len(df), 3)

    def test_download_poverty_dataset_corrupt_zip_triggers_mirror_failover(
        self,):
        with tempfile.TemporaryDirectory() as tmpdir:
            dst_xlsx = os.path.join(tmpdir, "EDA_FY23_PPCs.xlsx")
            dst_csv = os.path.join(tmpdir, "Poverty.csv")
            excel_bytes = _create_mock_eda_workbook()

            def mock_get(url, **kwargs):
                if parse.urlparse(url).netloc == "www.eda.gov":
                    return _make_response(
                        content=b"PK\x03\x04truncated_corrupt_zip",
                        status_code=200,
                    )
                return _make_response(content=excel_bytes, status_code=200)

            with mock.patch("requests.Session.get", side_effect=mock_get):
                res = download_poverty_dataset(
                    source_url=EDA_PPC_XLSX_URL,
                    mirror_url=EDA_PPC_MIRROR_URL,
                    output_xlsx_path=dst_xlsx,
                    output_csv_path=dst_csv,
                    max_retries=1,
                )

            self.assertEqual(res, dst_csv)
            df = pd.read_csv(dst_csv, skiprows=2, dtype=str)
            self.assertEqual(len(df), 3)

    def test_main_propagates_exceptions(self):
        fake_flags = mock.MagicMock(
            source_url=EDA_PPC_XLSX_URL,
            mirror_url=EDA_PPC_MIRROR_URL,
            input_file=None,
            output_xlsx_path="/tmp/x.xlsx",
            output_csv_path="/tmp/x.csv",
            raw_csv_path=None,
            max_retries=1,
            timeout=10,
        )
        with mock.patch.object(download_poverty, "FLAGS", fake_flags), \
             mock.patch.object(
                 download_poverty,
                 "download_poverty_dataset",
                 side_effect=RuntimeError("boom"),
             ), self.assertRaises(RuntimeError):
            download_poverty.main(["download_poverty.py"])

    def test_extract_sheet_to_csv_preserves_falsy_values_and_skips_empty_rows(
        self,):
        with tempfile.TemporaryDirectory() as tmpdir:
            xlsx_path = os.path.join(tmpdir, "falsy_rows.xlsx")
            csv_path = os.path.join(tmpdir, "falsy_rows.csv")
            wb = openpyxl.Workbook()
            try:
                ws = wb.active
                ws.title = "Underlying_Data"
                ws.append(["ColA", "ColB", "ColC"])
                ws.append([None, None, None])
                ws.append(["", None, ""])
                ws.append([0, 0.0, False])
                wb.save(xlsx_path)
            finally:
                wb.close()

            extract_sheet_to_csv(xlsx_path, csv_path)
            with open(csv_path, "r", encoding="utf-8") as f:
                lines = [line.strip() for line in f.readlines()]
            self.assertEqual(lines, ["ColA,ColB,ColC", "0,0,False"])

    def test_download_poverty_dataset_legacy_xls_raises(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            src_xls = os.path.join(tmpdir, "legacy.xls")
            dst_xlsx = os.path.join(tmpdir, "out.xlsx")
            dst_csv = os.path.join(tmpdir, "out.csv")
            with open(src_xls, "wb") as f:
                f.write(b"\xd0\xcf\x11\xe0dummy_xls")

            with self.assertRaises(ValueError) as ctx:
                download_poverty_dataset(
                    input_file=src_xls,
                    output_xlsx_path=dst_xlsx,
                    output_csv_path=dst_csv,
                )

            self.assertIn(".xls", str(ctx.exception))
            self.assertFalse(os.path.exists(dst_xlsx))
            self.assertFalse(os.path.exists(dst_csv))

    def test_download_poverty_dataset_non_xlsx_zip_triggers_mirror_failover(
        self,):
        with tempfile.TemporaryDirectory() as tmpdir:
            dst_xlsx = os.path.join(tmpdir, "EDA_FY23_PPCs.xlsx")
            dst_csv = os.path.join(tmpdir, "Poverty.csv")
            excel_bytes = _create_mock_eda_workbook()

            non_xlsx_buf = io.BytesIO()
            with zipfile.ZipFile(non_xlsx_buf, "w") as zf:
                zf.writestr("not_a_workbook.txt", "hello")
            non_xlsx_zip = non_xlsx_buf.getvalue()
            self.assertTrue(non_xlsx_zip.startswith(b"PK\x03\x04"))

            def mock_get(url, **kwargs):
                if parse.urlparse(url).netloc == "www.eda.gov":
                    return _make_response(content=non_xlsx_zip, status_code=200)
                return _make_response(content=excel_bytes, status_code=200)

            with mock.patch("requests.Session.get", side_effect=mock_get):
                res = download_poverty_dataset(
                    source_url=EDA_PPC_XLSX_URL,
                    mirror_url=EDA_PPC_MIRROR_URL,
                    output_xlsx_path=dst_xlsx,
                    output_csv_path=dst_csv,
                    max_retries=1,
                )

            self.assertEqual(res, dst_csv)
            df = pd.read_csv(dst_csv, skiprows=2, dtype=str)
            self.assertEqual(len(df), 3)

    def test_extract_sheet_to_csv_parse_errors_raise_value_error(self):
        parse_errors = [
            InvalidFileException("unsupported format"),
            ET.ParseError("malformed xml"),
            zlib.error("corrupt deflate stream"),
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            for idx, err in enumerate(parse_errors):
                csv_path = os.path.join(tmpdir, f"out_{idx}.csv")
                with mock.patch(
                        "openpyxl.load_workbook",
                        side_effect=err,
                ), self.assertRaises(ValueError) as ctx:
                    extract_sheet_to_csv(b"PK\x03\x04dummy", csv_path)
                self.assertIn("in-memory bytes", str(ctx.exception))
                self.assertFalse(os.path.exists(csv_path))

    def test_extract_sheet_to_csv_missing_expected_worksheet_raises(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            xlsx_path = os.path.join(tmpdir, "readme_only.xlsx")
            csv_path = os.path.join(tmpdir, "out.csv")
            wb = openpyxl.Workbook()
            try:
                ws = wb.active
                ws.title = "EDA Read Me"
                ws.append(["Notes only"])
                wb.create_sheet(title="Appendix")
                wb.save(xlsx_path)
            finally:
                wb.close()

            with self.assertRaises(ValueError) as ctx:
                extract_sheet_to_csv(xlsx_path, csv_path)

            self.assertIn("Underlying_Data", str(ctx.exception))
            self.assertIn("EDA Read Me", str(ctx.exception))
            self.assertIn("Appendix", str(ctx.exception))
            self.assertFalse(os.path.exists(csv_path))

    def test_download_poverty_dataset_malformed_xml_zip_triggers_mirror_failover(
        self,):
        with tempfile.TemporaryDirectory() as tmpdir:
            dst_xlsx = os.path.join(tmpdir, "EDA_FY23_PPCs.xlsx")
            dst_csv = os.path.join(tmpdir, "Poverty.csv")
            direct_csv = os.path.join(tmpdir, "direct.csv")
            excel_bytes = _create_mock_eda_workbook()

            malformed_buf = io.BytesIO()
            with zipfile.ZipFile(malformed_buf, "w") as zf:
                zf.writestr("[Content_Types].xml", "<broken><xml")
            malformed_zip = malformed_buf.getvalue()
            self.assertTrue(malformed_zip.startswith(b"PK\x03\x04"))

            with self.assertRaises(ValueError) as ctx:
                extract_sheet_to_csv(malformed_zip, direct_csv)
            self.assertIn("in-memory bytes", str(ctx.exception))
            self.assertFalse(os.path.exists(direct_csv))

            def mock_get(url, **kwargs):
                if parse.urlparse(url).netloc == "www.eda.gov":
                    return _make_response(content=malformed_zip,
                                          status_code=200)
                return _make_response(content=excel_bytes, status_code=200)

            with mock.patch("requests.Session.get", side_effect=mock_get):
                res = download_poverty_dataset(
                    source_url=EDA_PPC_XLSX_URL,
                    mirror_url=EDA_PPC_MIRROR_URL,
                    output_xlsx_path=dst_xlsx,
                    output_csv_path=dst_csv,
                    max_retries=1,
                )

            self.assertEqual(res, dst_csv)
            df = pd.read_csv(dst_csv, skiprows=2, dtype=str)
            self.assertEqual(len(df), 3)


if __name__ == "__main__":
    unittest.main()
