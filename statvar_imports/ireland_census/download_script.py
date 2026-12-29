# Copyright 2025 Google LLC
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
"""Downloads Ireland Census and Vital Statistics CSVs from CSO PxStat."""

import os
import sys

from absl import app
from absl import logging

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, "..", ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from util import download_util
from util import log_util

if __package__:
    from . import config
else:
    import config

base_url = config.base_url

# Raw CSO PxStat matrices downloaded unmodified into input_files/.
# Historical archive matrices (CNA22 for 1981-2016 employment; VSD24 for
# 2007-2019 external causes; VSD31 for 1950-2021 national suicides) are
# retained alongside active Census 2022 (FY047A) and Vital Statistics
# (VSA101, VSD54, VSD51, VSD30) matrices so historical series are preserved.
DATA_CONFIG = {
    "suicides_with_aa1_aa2.csv": "VSD30",
    "suicides.csv": "VSD31",
    "life_expectancy.csv": "VSA30",
    "deaths.csv": "VSA09",
    "deaths_from_external_causes_vsd24.csv": "VSD24",
    "deaths_from_external_causes_vsa101.csv": "VSA101",
    "deaths_from_external_causes_vsd54.csv": "VSD54",
    "deaths_from_external_causes_vsd51.csv": "VSD51",
    "births.csv": "VSA03",
    "population_by_gender.csv": "FY003B",
    "population_at_each_census.csv": "FY001",
    "population_by_religion.csv": "FY031",
    "population_by_age_gender.csv": "FY002",
    "population_by_employment_cna22.csv": "CNA22",
    "population_by_employment_fy047a.csv": "FY047A",
}

_IMPORT_NAME = "Ireland_Census"
INPUT_DIR = os.path.join(_SCRIPT_DIR, "input_files")
_DOWNLOAD_TIMEOUT_SECS = 60
_DOWNLOAD_RETRIES = 3
_DOWNLOAD_RETRY_SECS = 5


def _validate_csv_file(filepath: str, url: str) -> None:
    """Validates that a downloaded file is non-empty CSV rather than an error page."""
    if not os.path.exists(filepath) or os.path.getsize(filepath) == 0:
        raise RuntimeError(
            f"Downloaded file {filepath} from {url} is missing or empty.")
    with open(filepath, "r", encoding="utf-8-sig", errors="replace") as f:
        header = f.readline().strip()
    if not header:
        raise RuntimeError(
            f"Downloaded file {filepath} from {url} has an empty header.")
    lower_header = header.lower()
    if lower_header.startswith(("<!doctype", "<html")):
        raise RuntimeError(
            f"Downloaded file {filepath} from {url} appears to be an HTML "
            f"error page (soft 404): {header[:120]!r}")
    if "," not in header:
        raise RuntimeError(
            f"Downloaded file {filepath} from {url} does not have a valid CSV "
            f"header: {header[:120]!r}")


def download_csv(output_dir: str = INPUT_DIR,
                 data_config: dict[str, str] | None = None,
                 url_template: str = base_url) -> list[str]:
    """Downloads all configured CSO PxStat tables into output_dir atomically.

    Args:
        output_dir: Directory where raw source CSVs are saved unmodified.
        data_config: Mapping of output CSV filename to CSO PxStat table ID.
        url_template: Format string taking a CSO table ID.

    Returns:
        List of downloaded output file paths.

    Raises:
        RuntimeError: If any download fails or returns invalid/empty content.
    """
    tables = DATA_CONFIG if data_config is None else data_config
    os.makedirs(output_dir, exist_ok=True)
    downloaded_paths = []

    logging.info("Starting download of %d CSO PxStat tables to %s", len(tables),
                 output_dir)
    log_util.log_struct(
        "INFO",
        "Starting Ireland Census CSO PxStat downloads",
        {
            "import_name": _IMPORT_NAME,
            "table_count": len(tables),
            "output_dir": output_dir,
            "status": "started",
        },
    )
    for filename, table in tables.items():
        url = url_template.format(table)
        output_path = os.path.join(output_dir, filename)
        tmp_path = f"{output_path}.tmp"
        logging.info("Downloading %s from CSO table %s (%s)", filename, table,
                     url)
        try:
            downloaded = download_util.download_file_from_url(
                url=url,
                timeout=_DOWNLOAD_TIMEOUT_SECS,
                retries=_DOWNLOAD_RETRIES,
                retry_secs=_DOWNLOAD_RETRY_SECS,
                output_file=tmp_path,
                overwrite=True,
            )
            if not downloaded:
                raise RuntimeError(
                    f"Failed to download CSO table {table} from {url} to "
                    f"{output_path}")
            _validate_csv_file(tmp_path, url)
            os.replace(tmp_path, output_path)
            size_bytes = os.path.getsize(output_path)
            downloaded_paths.append(output_path)
            log_util.log_struct(
                "INFO",
                "Downloaded CSO PxStat table",
                {
                    "import_name": _IMPORT_NAME,
                    "table": table,
                    "url": url,
                    "output_path": output_path,
                    "size_bytes": size_bytes,
                    "status": "success",
                },
            )
            logging.info("Successfully downloaded %s (%d bytes)", output_path,
                         size_bytes)
        except Exception as exc:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            log_util.log_struct(
                "ERROR",
                "Failed to download or validate CSO PxStat table",
                {
                    "import_name": _IMPORT_NAME,
                    "table": table,
                    "url": url,
                    "output_path": output_path,
                    "status": "failed",
                    "error": str(exc),
                },
            )
            raise

    log_util.log_struct(
        "INFO",
        "Completed Ireland Census CSO PxStat downloads",
        {
            "import_name": _IMPORT_NAME,
            "file_count": len(downloaded_paths),
            "output_dir": output_dir,
            "status": "completed",
        },
    )
    logging.info("All %d files downloaded to %s", len(downloaded_paths),
                 output_dir)
    return downloaded_paths


def main(argv):
    del argv
    log_util.configure_logging(enable_cloud_logging=True)
    download_csv()


if __name__ == "__main__":
    app.run(main)
