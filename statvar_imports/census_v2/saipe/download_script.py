# Copyright 2025 Google LLC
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
"""
This script downloads SAIPE School District Estimates for 2003 to current year.
URL: https://www.census.gov/programs-surveys/saipe/data/datasets.html
"""
import datetime
from pathlib import Path
import re
import sys
from typing import List

from absl import app
from absl import logging
import pandas as pd

# Allows the following module imports to work when running as a script
_SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.append(str(_SCRIPT_DIR.joinpath('../../../util/').resolve()))
from download_util_script import download_file

URL_TEMPLATE = "https://www2.census.gov/programs-surveys/saipe/datasets/{year}/{year}-school-districts/ussd{yy}.xls"
_OUTPUT_DIR = _SCRIPT_DIR.joinpath("input_files")

_STANDARD_HEADER_MARKER = "State FIPS Code"
_RAW_HEADER_MARKERS = {"state", "distid", "name"}

# Exact and regex-based mappings from raw Census SAS export headers (e.g.
# ussd24.xls) to the canonical headers expected by saipe_pvmap.csv.
_RAW_EXACT_COLUMN_MAP = {
    "state": "State FIPS Code",
    "distid": "District ID",
    "name": "Name",
    "stabrev": "State Postal Code",
}
_RAW_REGEX_COLUMN_MAP = (
    (re.compile(r"^rpopall_\d+$"), "Estimated Total Population"),
    (re.compile(r"^rpop5_17v_\d+$"), "Estimated Population 5-17"),
    (
        re.compile(r"^saepov5_17rv_\d+$"),
        "Estimated number of relevant children 5 to 17 years old in poverty "
        "who are related to the householder",
    ),
)
_CANONICAL_COLUMNS = [
    "State Postal Code",
    "State FIPS Code",
    "District ID",
    "Name",
    "Estimated Total Population",
    "Estimated Population 5-17",
    "Estimated number of relevant children 5 to 17 years old in poverty "
    "who are related to the householder",
]
_REQUIRED_CANONICAL_COLUMNS = set(_CANONICAL_COLUMNS) - {"State Postal Code"}


def _find_header_row(df: pd.DataFrame) -> int:
    """Finds the header row index in a DataFrame (standard or raw SAS format)."""
    for i, row in df.iterrows():
        values = [str(v).strip() for v in row.values]
        if _STANDARD_HEADER_MARKER in values:
            return i
        lower_values = {v.lower() for v in values}
        if _RAW_HEADER_MARKERS.issubset(lower_values):
            return i
    return -1


def _normalize_columns(columns: List[object]) -> List[str]:
    """Normalizes raw SAS column names to canonical SAIPE column names."""
    col_names = [str(c).strip() for c in columns]
    if _STANDARD_HEADER_MARKER in col_names:
        return col_names

    normalized = []
    for col in col_names:
        col_lower = col.lower()
        if col_lower in _RAW_EXACT_COLUMN_MAP:
            normalized.append(_RAW_EXACT_COLUMN_MAP[col_lower])
            continue
        matched = None
        for pattern, canonical in _RAW_REGEX_COLUMN_MAP:
            if pattern.match(col_lower):
                matched = canonical
                break
        normalized.append(matched if matched is not None else col)

    missing = _REQUIRED_CANONICAL_COLUMNS - set(normalized)
    if missing:
        raise ValueError(
            f"Missing expected columns after normalization: {sorted(missing)} "
            f"(raw headers: {col_names})")
    return normalized


def _process_xls(filepath: Path, year: int) -> None:
    """Processes a downloaded XLS file and atomically saves it as XLSX.

    Preprocessing is required here rather than in stat_var_processor because:
    1. The observation Year is only encoded in the filename (ussd{yy}.xls).
    2. Standard releases have a 2-row title preamble before the header row,
       whereas the 2024 release (ussd24.xls) uses raw SAS column names in row 0
       in a different column order.
    """
    new_filepath = filepath.with_suffix(".xlsx")
    temp_filepath = filepath.with_suffix(".tmp.xlsx")
    try:
        df = pd.read_excel(filepath, header=None)
        header_row_index = _find_header_row(df)

        if header_row_index == -1:
            raise ValueError(f"Header not found in {filepath}")

        # Set the found row as header and get data from the next row onwards
        raw_headers = list(df.iloc[header_row_index])
        df.columns = _normalize_columns(raw_headers)
        df = df.iloc[header_row_index + 1:].copy()
        if _STANDARD_HEADER_MARKER not in [str(c).strip() for c in raw_headers]:
            ordered_cols = [c for c in _CANONICAL_COLUMNS if c in df.columns]
            extra_cols = [c for c in df.columns if c not in ordered_cols]
            df = df[ordered_cols + extra_cols]
        df['Year'] = year

        df.to_excel(temp_filepath, index=False)
        temp_filepath.replace(new_filepath)
        filepath.unlink()  # Remove the original .xls file
        logging.info(f"Processed {filepath} and saved as {new_filepath}")
    except Exception as e:
        if temp_filepath.exists():
            temp_filepath.unlink()
        logging.error(f"Error processing file {filepath}: {e}")
        raise RuntimeError(f"Error processing file {filepath}: {e}") from e


def main(_: List[str]) -> None:
    """Main function to download and process data for all years."""
    _OUTPUT_DIR.mkdir(exist_ok=True)

    current_year = datetime.datetime.now().year
    # Data is usually not available for the current year immediately.
    # We iterate up to the current year, and the download failure for an
    # unavailable year will gracefully stop the script.
    for year in range(2003, current_year + 1):
        yy = str(year)[-2:]
        url = URL_TEMPLATE.format(year=year, yy=yy)
        logging.info(f"Downloading data for year {year} from {url}")

        success = download_file(url=url,
                                output_folder=str(_OUTPUT_DIR),
                                unzip=False)

        if success:
            file_path = _OUTPUT_DIR.joinpath(f"ussd{yy}.xls")
            _process_xls(file_path, year)
        else:
            logging.warning(
                f"Failed to download data for year {year}. This may be because "
                "the data is not yet available. Stopping.")
            break

    logging.info("Script processing completed.")


if __name__ == "__main__":
    app.run(main)
