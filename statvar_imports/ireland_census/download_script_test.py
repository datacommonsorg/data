# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#    https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Unit tests for download_script.py."""

import os
import tempfile
import unittest
from unittest import mock

from statvar_imports.ireland_census import download_script


class DownloadScriptTest(unittest.TestCase):

    def test_data_config_contains_updated_cso_matrices(self):
        matrices = set(download_script.DATA_CONFIG.values())
        self.assertTrue(
            {"CNA22", "FY047A", "VSD24", "VSA101", "VSD54",
             "VSD51"}.issubset(matrices))

    def test_download_csv_writes_valid_files_atomically(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            sample_csv = "STATISTIC,Year,VALUE\nFY047AC01,2022,2320297\n"

            def fake_download(url, output_file, **kwargs):
                del url, kwargs
                with open(output_file, "w", encoding="utf-8") as f:
                    f.write(sample_csv)
                return output_file

            with mock.patch.object(
                    download_script.download_util,
                    "download_file_from_url",
                    side_effect=fake_download) as mock_dl, mock.patch.object(
                        download_script.log_util,
                        "log_struct") as mock_log_struct:
                paths = download_script.download_csv(
                    output_dir=tmpdir,
                    data_config={"test_emp.csv": "FY047A"},
                    url_template="https://example.org/{}/CSV",
                )

            mock_dl.assert_called_once()
            self.assertEqual(mock_log_struct.call_count, 3)
            self.assertEqual(paths, [os.path.join(tmpdir, "test_emp.csv")])
            with open(paths[0], "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), sample_csv)
            self.assertFalse(os.path.exists(f"{paths[0]}.tmp"))

    def test_download_csv_raises_on_failed_download(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            with mock.patch.object(download_script.download_util,
                                   "download_file_from_url",
                                   return_value=None), mock.patch.object(
                                       download_script.log_util, "log_struct"):
                with self.assertRaisesRegex(RuntimeError,
                                            "Failed to download CSO table"):
                    download_script.download_csv(
                        output_dir=tmpdir,
                        data_config={"bad.csv": "VSD54"},
                        url_template="https://example.org/{}/CSV",
                    )

    def test_download_csv_rejects_multiline_html_soft_404(self):
        with tempfile.TemporaryDirectory() as tmpdir:

            def fake_html(url, output_file, **kwargs):
                del url, kwargs
                with open(output_file, "w", encoding="utf-8") as f:
                    f.write(
                        "<!DOCTYPE html>\n<html>\n<body>Not Found</body>\n</html>\n"
                    )
                return output_file

            with mock.patch.object(download_script.download_util,
                                   "download_file_from_url",
                                   side_effect=fake_html), mock.patch.object(
                                       download_script.log_util, "log_struct"):
                with self.assertRaisesRegex(RuntimeError, "HTML error page"):
                    download_script.download_csv(
                        output_dir=tmpdir,
                        data_config={"soft404.csv": "VSD54"},
                        url_template="https://example.org/{}/CSV",
                    )
            self.assertFalse(os.path.exists(os.path.join(tmpdir,
                                                         "soft404.csv")))
            self.assertFalse(
                os.path.exists(os.path.join(tmpdir, "soft404.csv.tmp")))

    def test_download_csv_rejects_non_csv_header(self):
        with tempfile.TemporaryDirectory() as tmpdir:

            def fake_text(url, output_file, **kwargs):
                del url, kwargs
                with open(output_file, "w", encoding="utf-8") as f:
                    f.write("Internal Server Error\n")
                return output_file

            with mock.patch.object(download_script.download_util,
                                   "download_file_from_url",
                                   side_effect=fake_text), mock.patch.object(
                                       download_script.log_util, "log_struct"):
                with self.assertRaisesRegex(RuntimeError, "valid CSV header"):
                    download_script.download_csv(
                        output_dir=tmpdir,
                        data_config={"badheader.csv": "VSD54"},
                        url_template="https://example.org/{}/CSV",
                    )
            self.assertFalse(
                os.path.exists(os.path.join(tmpdir, "badheader.csv")))
            self.assertFalse(
                os.path.exists(os.path.join(tmpdir, "badheader.csv.tmp")))


if __name__ == "__main__":
    unittest.main()
