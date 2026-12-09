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
"""Hermetic unit tests for process_india_poverty."""

import os
import subprocess
import tempfile
import unittest
from unittest import mock

import requests

from scripts.india_niti.india_poverty import process_india_poverty as proc

_TEST_DIR = os.path.dirname(os.path.abspath(__file__))
_FIXTURE_DIR = os.path.join(_TEST_DIR, "test_data")
_SAMPLE_MPI_TEXT_PATH = os.path.join(_FIXTURE_DIR,
                                     "sample_mpi_2023_pages_36_37.txt")


class ProcessIndiaPovertyTest(unittest.TestCase):

    def _read_text(self, path: str) -> str:
        with open(path, encoding="utf-8") as f:
            return f.read()

    def test_remediate_all_matches_expected_fixtures(self):
        sample_text = self._read_text(_SAMPLE_MPI_TEXT_PATH)
        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = os.path.join(tmpdir, "output")
            with mock.patch.object(proc,
                                   "_extract_pdf_pages_text",
                                   return_value=sample_text):
                c1, c2, c3 = proc.remediate_all(
                    historical_dir=os.path.join(_FIXTURE_DIR,
                                                "sample_historical"),
                    pdf_path="dummy.pdf",
                    output_dir=out_dir,
                    expected_subnational=7,
                    expected_total=8,
                )

            self.assertEqual((c1, c2, c3), (6, 10, 16))
            for fname in ("India_Poverty1.csv", "India_Poverty2.csv",
                          "India_Poverty3.csv"):
                expected = self._read_text(
                    os.path.join(_FIXTURE_DIR, "expected_output", fname))
                actual = self._read_text(os.path.join(out_dir, fname))
                self.assertEqual(actual, expected, msg=f"Mismatch in {fname}")

    def test_page_36_vs_37_mismatch_raises(self):
        sample_text = self._read_text(_SAMPLE_MPI_TEXT_PATH).replace(
            "6.06%      41.12%", "6.99%      41.12%", 1)
        with mock.patch.object(proc,
                               "_extract_pdf_pages_text",
                               return_value=sample_text):
            with self.assertRaisesRegex(ValueError, "Page 36 vs 37 mismatch"):
                proc.parse_2023_mpi_tables("dummy.pdf",
                                           expected_subnational=7,
                                           expected_total=8)

    def test_unmapped_region_raises(self):
        sample_text = self._read_text(_SAMPLE_MPI_TEXT_PATH).replace(
            "Andhra Pradesh", "Unknown Test State")
        with mock.patch.object(proc,
                               "_extract_pdf_pages_text",
                               return_value=sample_text):
            with self.assertRaisesRegex(KeyError, "Unknown Test State"):
                proc.parse_2023_mpi_tables("dummy.pdf",
                                           expected_subnational=7,
                                           expected_total=8)

    def test_download_pdf_rejects_non_pdf_payload(self):
        fake_resp = mock.MagicMock()
        fake_resp.status_code = 200
        fake_resp.headers = {"Content-Type": "text/html"}
        fake_resp.content = b"<html>404 Not Found</html>"
        fake_session = mock.MagicMock()
        fake_session.get.return_value = fake_resp

        with tempfile.TemporaryDirectory() as tmpdir:
            dest = os.path.join(tmpdir, "out.pdf")
            with self.assertRaisesRegex(ValueError, "%PDF magic bytes"):
                proc.download_pdf(proc.MPI_2023_PDF_URL,
                                  dest,
                                  session=fake_session)
            self.assertFalse(os.path.exists(dest))
            fake_session.close.assert_not_called()

    def test_download_pdf_closes_owned_session(self):
        fake_resp = mock.MagicMock()
        fake_resp.status_code = 200
        fake_resp.headers = {"Content-Type": "application/pdf"}
        fake_resp.content = b"%PDF-1.7\n"
        fake_session = mock.MagicMock()
        fake_session.get.return_value = fake_resp

        with tempfile.TemporaryDirectory() as tmpdir:
            dest = os.path.join(tmpdir, "out.pdf")
            with mock.patch.object(proc,
                                   "_create_http_session",
                                   return_value=fake_session):
                proc.download_pdf(proc.MPI_2023_PDF_URL, dest)
            self.assertTrue(os.path.exists(dest))
            fake_session.close.assert_called_once()

    def test_duplicate_page_36_region_raises(self):
        sample_text = self._read_text(_SAMPLE_MPI_TEXT_PATH)
        dup_line = (
            "                         Andhra Pradesh                        "
            "11.77%     43.28%       0.051    6.06%      41.12%       0.025\n")
        sample_text = sample_text.replace("                    36",
                                          f"{dup_line}                    36",
                                          1)
        with mock.patch.object(proc,
                               "_extract_pdf_pages_text",
                               return_value=sample_text):
            with self.assertRaisesRegex(ValueError,
                                        "Duplicate region parsed on page 36"):
                proc.parse_2023_mpi_tables("dummy.pdf",
                                           expected_subnational=7,
                                           expected_total=8)

    def test_remediate_all_writes_no_files_on_table3_failure(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = os.path.join(tmpdir, "output")
            with mock.patch.object(
                    proc,
                    "_extract_pdf_pages_text",
                    side_effect=RuntimeError("pdftotext failed")):
                with self.assertRaisesRegex(RuntimeError, "pdftotext failed"):
                    proc.remediate_all(
                        historical_dir=os.path.join(_FIXTURE_DIR,
                                                    "sample_historical"),
                        pdf_path="dummy.pdf",
                        output_dir=out_dir,
                        expected_subnational=7,
                        expected_total=8,
                    )
            self.assertFalse(os.path.exists(out_dir))

    def test_download_pdf_propagates_http_error(self):
        fake_resp = mock.MagicMock()
        fake_resp.status_code = 503
        fake_resp.headers = {"Content-Type": "text/html"}
        fake_resp.content = b""
        fake_resp.raise_for_status.side_effect = requests.HTTPError(
            "503 Server Error")
        fake_session = mock.MagicMock()
        fake_session.get.return_value = fake_resp

        with tempfile.TemporaryDirectory() as tmpdir:
            dest = os.path.join(tmpdir, "out.pdf")
            with mock.patch.object(proc,
                                   "_create_http_session",
                                   return_value=fake_session):
                with self.assertRaisesRegex(requests.HTTPError,
                                            "503 Server Error"):
                    proc.download_pdf(proc.MPI_2023_PDF_URL, dest)
            self.assertFalse(os.path.exists(dest))
            fake_session.close.assert_called_once()

    def test_extract_pdf_pages_text_missing_binary_raises(self):
        with mock.patch.object(subprocess,
                               "run",
                               side_effect=FileNotFoundError("pdftotext")):
            with self.assertRaisesRegex(RuntimeError, "poppler-utils"):
                proc._extract_pdf_pages_text("dummy.pdf", 64, 65)

    def test_extract_pdf_pages_text_called_process_error_preserves_stderr(self):
        err = subprocess.CalledProcessError(1, ["pdftotext"],
                                            stderr="Syntax Error: corrupt PDF")
        with mock.patch.object(subprocess, "run", side_effect=err):
            with self.assertRaisesRegex(RuntimeError,
                                        "exit 1.*Syntax Error: corrupt PDF"):
                proc._extract_pdf_pages_text("dummy.pdf", 64, 65)

    def test_extract_pdf_pages_text_timeout_raises(self):
        err = subprocess.TimeoutExpired(["pdftotext"], 60)
        with mock.patch.object(subprocess, "run", side_effect=err):
            with self.assertRaisesRegex(RuntimeError, "timed out after 60s"):
                proc._extract_pdf_pages_text("dummy.pdf", 64, 65)

    def test_duplicate_page_37_dcid_raises(self):
        sample_text = self._read_text(_SAMPLE_MPI_TEXT_PATH)
        dup_p37_line = ("                    Andhra Pradesh"
                        "                                3.86%"
                        "                    11.77%        6.06%"
                        "               30,19,718\n")
        sample_text = sample_text.replace(
            "                    India",
            f"{dup_p37_line}                    India",
            1,
        )
        with mock.patch.object(proc,
                               "_extract_pdf_pages_text",
                               return_value=sample_text):
            with self.assertRaisesRegex(ValueError,
                                        "Duplicate region DCID parsed"):
                proc.parse_2023_mpi_tables("dummy.pdf",
                                           expected_subnational=7,
                                           expected_total=8)

    def test_missing_page_36_region_raises(self):
        sample_text = self._read_text(_SAMPLE_MPI_TEXT_PATH).replace(
            "                         Bihar"
            "                                 51.89%     51.01%"
            "       0.265    33.76%     47.40%       0.160\n",
            "",
            1,
        )
        with mock.patch.object(proc,
                               "_extract_pdf_pages_text",
                               return_value=sample_text):
            with self.assertRaisesRegex(
                    ValueError, "missing from printed page 36 cross-check"):
                proc.parse_2023_mpi_tables("dummy.pdf",
                                           expected_subnational=7,
                                           expected_total=8)

    def test_row_count_mismatch_raises(self):
        sample_text = self._read_text(_SAMPLE_MPI_TEXT_PATH)
        with mock.patch.object(proc,
                               "_extract_pdf_pages_text",
                               return_value=sample_text):
            with self.assertRaisesRegex(
                    ValueError,
                    "Expected 9 subnational rows on p36 and 10 total rows on p37"
            ):
                proc.parse_2023_mpi_tables("dummy.pdf",
                                           expected_subnational=9,
                                           expected_total=10)


if __name__ == "__main__":
    unittest.main()
