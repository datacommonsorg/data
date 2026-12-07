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
import tempfile
import unittest
from unittest import mock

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


if __name__ == "__main__":
    unittest.main()
