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
"""Preprocesses raw CDC WONDER D158 TSV exports into cleaned CSVs.

Reads raw tab-separated files from input_files/*.tsv, strips "---" caveat
footers and "Notes == Total" summary rows, validates that each file has a
"County Code" header and at least one county observation row, and atomically
writes cleaned CSVs into staged_input_files/*.csv.
"""

import csv
import logging
import os
from pathlib import Path
import sys
from typing import List, Optional

from absl import app
from absl import flags

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, "..", "..", ".."))
if _REPO_ROOT not in sys.path:
    sys.path.append(_REPO_ROOT)

from util import log_util

DEFAULT_RAW_DIR = os.path.join(_SCRIPT_DIR, "input_files")
DEFAULT_OUTPUT_DIR = os.path.join(_SCRIPT_DIR, "staged_input_files")


def _define_flags() -> None:
    """Defines command-line flags for this script."""
    flags.DEFINE_string(
        "raw_dir",
        DEFAULT_RAW_DIR,
        "Directory containing raw unmodified CDC WONDER D158 .tsv files.",
    )
    flags.DEFINE_string(
        "output_dir",
        DEFAULT_OUTPUT_DIR,
        "Directory where cleaned .csv files will be written.",
    )


def convert_tsv_file_to_csv(raw_tsv_path: Path, output_csv_path: Path) -> int:
    """Converts one raw CDC WONDER TSV file to a cleaned CSV atomically.

    Strips "---" caveat footers and "Notes == Total" summary rows, verifies that
    the header contains "County Code" and at least one county data row exists,
    and publishes atomically via a .tmp file and os.replace().

    Args:
        raw_tsv_path: Source raw .tsv file path.
        output_csv_path: Destination cleaned .csv file path.

    Returns:
        Number of county observation data rows written (excluding header).

    Raises:
        ValueError: If the TSV lacks a valid header or contains no data rows.
    """
    output_csv_path.parent.mkdir(parents=True, exist_ok=True)
    temp_csv_path = Path(f"{output_csv_path}.tmp")

    header: Optional[List[str]] = None
    notes_idx = 0
    data_row_count = 0

    try:
        with open(raw_tsv_path, "r", encoding="utf-8",
                  errors="replace") as fin, open(temp_csv_path,
                                                 "w",
                                                 newline="",
                                                 encoding="utf-8") as fout:
            # [rule-svp-no-preprocess] TSV-to-CSV conversion: normalize raw
            # CDC WONDER tab-delimited exports to standard comma-separated CSV
            # while stripping the multi-line caveat footer below so staged
            # inputs match the committed test_data/*.csv fixtures and avoid
            # delimiter ambiguity with comma-containing county/chapter names.
            tsv_reader = csv.reader(fin, delimiter="\t")
            csv_writer = csv.writer(fout)
            for row in tsv_reader:
                if not row:
                    continue
                # [rule-svp-no-preprocess] "---" caveat footer stripping:
                # CDC WONDER appends ~60+ lines of free-text citation/caveat
                # prose after a "---" sentinel row. stat_var_processor cannot
                # stop reading at a mid-file sentinel and would parse footer
                # prose containing years, state names, and age phrases as rows.
                if row[0].startswith("---") or (len(row) > 1 and
                                                row[1].startswith("---")):
                    break
                if header is None:
                    header = row
                    if "County Code" not in header:
                        raise ValueError(
                            f"TSV header for {raw_tsv_path} missing "
                            f"'County Code': {header[:5]}")
                    notes_idx = (header.index("Notes")
                                 if "Notes" in header else 0)
                    csv_writer.writerow(header)
                    continue
                # [rule-svp-no-preprocess] "Notes == Total" filtering:
                # Required before data_row_count validation below so a
                # Total-only/suppressed WONDER export (0 county rows) fails
                # fast here instead of producing a silent empty CSV; Notes:Total
                # is also defensively #ignore'd in cdc_mortality_pvmap.csv.
                if (len(row) > notes_idx and
                        row[notes_idx].strip().lower() == "total"):
                    continue
                csv_writer.writerow(row)
                data_row_count += 1

        if header is None or data_row_count == 0:
            raise ValueError(
                f"Extracted TSV {raw_tsv_path} contains no observation "
                f"data rows (data_row_count={data_row_count}).")

        os.replace(temp_csv_path, output_csv_path)
        return data_row_count
    except Exception:
        if temp_csv_path.exists():
            temp_csv_path.unlink()
        raise


def preprocess_raw_tsvs(raw_dir: str, output_dir: str) -> List[str]:
    """Converts all raw .tsv files in raw_dir into cleaned .csv files.

    Removes stale .csv files in output_dir that have no matching .tsv file in
    raw_dir.

    Args:
        raw_dir: Directory containing raw .tsv files.
        output_dir: Destination directory for cleaned .csv files.

    Returns:
        Sorted list of written cleaned .csv file paths.

    Raises:
        FileNotFoundError: If raw_dir does not exist or contains no .tsv files.
        ValueError: If any .tsv file is invalid or has no data rows.
    """
    src_dir = Path(raw_dir)
    dest_dir = Path(output_dir)
    if not src_dir.exists():
        raise FileNotFoundError(f"Raw TSV directory does not exist: {src_dir}. "
                                f"Run download.py before preprocess.py.")

    raw_tsvs = sorted(src_dir.glob("*.tsv"))
    if not raw_tsvs:
        raise FileNotFoundError(f"No raw .tsv files found in {src_dir}. "
                                f"Run download.py before preprocess.py.")

    dest_dir.mkdir(parents=True, exist_ok=True)
    expected_csv_names = set()
    output_paths: List[str] = []
    total_rows = 0

    for tsv_path in raw_tsvs:
        csv_name = f"{tsv_path.stem}.csv"
        csv_path = dest_dir / csv_name
        rows = convert_tsv_file_to_csv(tsv_path, csv_path)
        expected_csv_names.add(csv_name)
        output_paths.append(str(csv_path))
        total_rows += rows

    removed_stale = 0
    for existing_csv in sorted(dest_dir.glob("*.csv")):
        if existing_csv.name not in expected_csv_names:
            logging.info("Removing stale preprocessed CSV: %s", existing_csv)
            existing_csv.unlink()
            removed_stale += 1

    logging.info(
        "Preprocessed %d raw TSV file(s) into %s (%d data rows, removed %d "
        "stale CSV file(s)).",
        len(output_paths),
        dest_dir,
        total_rows,
        removed_stale,
    )
    return sorted(output_paths)


def main(argv: List[str]) -> None:
    if len(argv) > 1:
        raise app.UsageError("Too many command-line arguments.")
    log_util.configure_logging(enable_cloud_logging=True)
    preprocess_raw_tsvs(raw_dir=FLAGS.raw_dir, output_dir=FLAGS.output_dir)


FLAGS = flags.FLAGS

if __name__ == "__main__":
    _define_flags()
    app.run(main)
