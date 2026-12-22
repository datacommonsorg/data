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
"""Offline unit tests for CDC WONDER preprocessing (preprocess.py)."""

import logging
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from absl import app

from statvar_imports.us_cdc.cdc_mortality import preprocess


class PreprocessTest(unittest.TestCase):

    def test_convert_tsv_file_to_csv_strips_total_and_caveat_footer(self):
        raw_tsv = (
            "Notes\tYear\tYear Code\tCounty\tCounty Code\tDeaths\n"
            "\t2024 \t2024\tAutauga County, AL\t01001\t532\n"
            "Total\t2024 \t2024\t\t\t532\n"
            "\t2024 \t2024\tKent County, DE\t10001\t2074\n"
            "Total\t\t\t\t\t2606\n"
            "---\n"
            "Dataset: Underlying Cause of Death, 2018-2024, Single Race\n")
        with tempfile.TemporaryDirectory() as temp_dir:
            raw_path = Path(temp_dir) / "raw.tsv"
            raw_path.write_text(raw_tsv, encoding="utf-8")
            output_csv = Path(temp_dir) / "cleaned.csv"

            data_rows = preprocess.convert_tsv_file_to_csv(raw_path, output_csv)

            self.assertEqual(data_rows, 2)
            lines = output_csv.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 3)
            self.assertEqual(lines[0],
                             "Notes,Year,Year Code,County,County Code,Deaths")
            self.assertEqual(lines[1],
                             ',2024 ,2024,"Autauga County, AL",01001,532')
            self.assertEqual(lines[2],
                             ',2024 ,2024,"Kent County, DE",10001,2074')

    def test_convert_tsv_file_to_csv_rejects_total_only_or_soft_404(self):
        total_only_tsv = ("Notes\tYear Code\tCounty Code\tDeaths\n"
                          "Total\t2024\t\t100\n"
                          "---\n")
        soft_404_html = "<html><body><h1>404 Not Found</h1></body></html>"
        with tempfile.TemporaryDirectory() as temp_dir:
            for idx, payload in enumerate((total_only_tsv, soft_404_html)):
                raw_path = Path(temp_dir) / f"bad_{idx}.tsv"
                raw_path.write_text(payload, encoding="utf-8")
                output_csv = Path(temp_dir) / f"bad_{idx}.csv"
                with self.assertRaises(ValueError):
                    preprocess.convert_tsv_file_to_csv(raw_path, output_csv)
                self.assertFalse(output_csv.exists())
                self.assertFalse(os.path.exists(f"{output_csv}.tmp"))

    def test_preprocess_raw_tsvs_cleans_stale_csvs_and_requires_tsvs(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            raw_dir = Path(temp_dir) / "input_files"
            out_dir = Path(temp_dir) / "staged_input_files"
            raw_dir.mkdir()
            out_dir.mkdir()

            with self.assertRaises(FileNotFoundError):
                preprocess.preprocess_raw_tsvs(str(raw_dir), str(out_dir))

            (raw_dir / "cdc_mortality_allcause_01.tsv").write_text(
                "Notes\tYear Code\tCounty Code\tDeaths\n\t2024\t01001\t532\n",
                encoding="utf-8",
            )
            stale_csv = out_dir / "stale_removed.csv"
            stale_csv.write_text("old\n", encoding="utf-8")

            outputs = preprocess.preprocess_raw_tsvs(str(raw_dir), str(out_dir))
            expected_csv = out_dir / "cdc_mortality_allcause_01.csv"
            self.assertEqual(outputs, [str(expected_csv)])
            self.assertTrue(expected_csv.exists())
            self.assertFalse(stale_csv.exists())

    def test_main_installs_redacting_filter_and_calls_preprocess(self):
        root_logger = logging.getLogger()
        original_filters = list(root_logger.filters)
        root_logger.filters = [
            f for f in original_filters if f.__class__.__name__ !=
            preprocess.log_util.redaction.SecretRedactingFilter.__name__
        ]
        fake_flags = mock.Mock(raw_dir="/tmp/raw", output_dir="/tmp/out")
        try:
            with (
                    mock.patch.object(preprocess, "FLAGS", fake_flags),
                    mock.patch.object(
                        preprocess.log_util,
                        "install_redacting_filter",
                        wraps=preprocess.log_util.install_redacting_filter,
                    ) as mock_install,
                    mock.patch.object(preprocess, "preprocess_raw_tsvs") as
                    mock_preprocess,
            ):
                preprocess.main(["preprocess.py"])
            mock_install.assert_called_once_with()
            self.assertTrue(
                any(
                    isinstance(
                        f, preprocess.log_util.redaction.SecretRedactingFilter)
                    for f in root_logger.filters))
            mock_preprocess.assert_called_once_with(
                raw_dir="/tmp/raw",
                output_dir="/tmp/out",
            )
            with self.assertRaises(app.UsageError):
                preprocess.main(["preprocess.py", "unexpected_arg"])
        finally:
            root_logger.filters = original_filters


if __name__ == "__main__":
    unittest.main()
