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

import datetime
import os
import shutil
import sys
from typing import Optional

from absl import app
from absl import flags
from absl import logging
import requests

_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_MODULE_DIR, '../../../..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from scripts.us_census.pep.download_util import TransientDownloadError
from scripts.us_census.pep.download_util import create_retry_session
from scripts.us_census.pep.download_util import download_with_retry
from scripts.us_census.pep.download_util import head_with_html_retry
from scripts.us_census.pep.download_util import is_html_response

# Define command-line flags
FLAGS = flags.FLAGS

_BASELINE_YEAR = 2025


def national_shard_count_for_vintage(vintage_year: int,
                                     url_path_base_year: int = 2020) -> int:
    """Returns the number of 6-month national ASRH shards for base..vintage_year.

    Census publishes two 6-month shards per calendar year starting at
    `url_path_base_year` (e.g. file01..file02 for 2020, ..., file11..file12
    for 2025). Two additional post-vintage projection shards for
    `vintage_year + 1` (e.g. file13..file14 in 2020-2025) are intentionally
    excluded so national estimates stay aligned with official state/county
    vintage years.
    """
    if vintage_year < url_path_base_year:
        raise ValueError(f"vintage_year ({vintage_year}) must be >= "
                         f"url_path_base_year ({url_path_base_year}).")
    return 2 * (vintage_year - url_path_base_year + 1)


def _define_flags() -> None:
    """Defines command-line flags for this script."""
    flags.DEFINE_string(
        "input_path",
        os.path.join(_MODULE_DIR, "gcs_output/input_files"),
        "Directory to store downloaded files.",
    )
    flags.DEFINE_integer(
        "start_year", None,
        "Starting year for data search (inclusive). Defaults to current year + 1."
    )
    flags.DEFINE_integer(
        "url_path_base_year", 2020,
        "Base year for the URL path structure (e.g., '2020' in '.../2020-{YEAR}/...')."
    )


_URLS_TO_SCAN = {
    "national": (
        "https://www2.census.gov/programs-surveys/popest/datasets/{URL_PATH_BASE_YEAR}-{YEAR}/national/asrh/nc-est{YEAR}-alldata-r-file{i}.csv"
    ),
    "county": (
        "https://www2.census.gov/programs-surveys/popest/datasets/{URL_PATH_BASE_YEAR}-{YEAR}/counties/asrh/cc-est{YEAR}-alldata.csv"
    ),
    "state": (
        "https://www2.census.gov/programs-surveys/popest/datasets/{URL_PATH_BASE_YEAR}-{YEAR}/state/asrh/sc-est{YEAR}-alldata6.csv"
    ),
}


def _check_and_add_url(url_to_check: str, key: str, files_to_download: dict,
                       session: requests.Session) -> bool:
    """Checks if a URL serves non-HTML data via polite HEAD probe and adds it."""
    logging.info(f"checking url: {url_to_check}")
    try:
        check_url = head_with_html_retry(session, url_to_check, timeout=30)
        if check_url.status_code == 200 and not is_html_response(check_url):
            files_to_download[key].append(url_to_check)
            logging.info(f"Adding {url_to_check}")
            return True
        logging.warning(
            f"Url not valid: {url_to_check} (status={check_url.status_code}, "
            f"content_type={check_url.headers.get('Content-Type', '')})")
        return False
    except (TransientDownloadError, requests.exceptions.RequestException) as e:
        logging.warning(f"URL probe failed for {url_to_check}: {e}")
        return False


def add_future_year_urls(start_year: Optional[int], end_year: int,
                         url_path_base_year: int,
                         session: requests.Session) -> dict:
    """Scans from latest plausible year down to baseline for the newest PEP ASRH files."""
    files_to_download = {}
    max_plausible_year = datetime.date.today().year + 1
    effective_start = (max_plausible_year if start_year is None else min(
        start_year, max_plausible_year))
    effective_end = max(end_year, _BASELINE_YEAR - 1)

    for key, value in _URLS_TO_SCAN.items():
        files_to_download[key] = []
        found_url_for_key = False
        # Iterate backward from the newest plausible release year so the first
        # confirmed non-HTML dataset is guaranteed to be the latest vintage.
        for current_year in range(effective_start, effective_end, -1):
            if found_url_for_key:
                break
            if "{i}" in value:
                # Probe shard 01 first as a gatekeeper before enqueuing all
                # remaining shards for this vintage.
                first_url = value.format(YEAR=current_year,
                                         i=f"{1:02}",
                                         URL_PATH_BASE_YEAR=url_path_base_year)
                if not _check_and_add_url(first_url, key, files_to_download,
                                          session):
                    continue
                found_url_for_key = True
                # Once shard 01 confirms this vintage exists, enqueue all
                # remaining shards 02..shard_count directly so
                # download_with_retry fetches every shard and fails loudly if
                # any shard is missing or blocked (preventing silent partial
                # national shard drops).
                shard_count = national_shard_count_for_vintage(
                    current_year, url_path_base_year)
                for i in range(2, shard_count + 1):
                    formatted_i = f"{i:02}"
                    url_to_add = value.format(
                        YEAR=current_year,
                        i=formatted_i,
                        URL_PATH_BASE_YEAR=url_path_base_year)
                    files_to_download[key].append(url_to_add)
            else:
                url_to_check = value.format(
                    YEAR=current_year, URL_PATH_BASE_YEAR=url_path_base_year)
                if _check_and_add_url(url_to_check, key, files_to_download,
                                      session):
                    found_url_for_key = True
                    break

        if not files_to_download[key]:
            logging.warning(
                f"No HEAD probe confirmed for '{key}'; falling back to "
                f"baseline year {_BASELINE_YEAR}.")
            if "{i}" in value:
                shard_count = national_shard_count_for_vintage(
                    _BASELINE_YEAR, url_path_base_year)
                for i in range(1, shard_count + 1):
                    files_to_download[key].append(
                        value.format(YEAR=_BASELINE_YEAR,
                                     i=f"{i:02}",
                                     URL_PATH_BASE_YEAR=url_path_base_year))
            else:
                files_to_download[key].append(
                    value.format(YEAR=_BASELINE_YEAR,
                                 URL_PATH_BASE_YEAR=url_path_base_year))

    return files_to_download


def download_files(files_to_download_dict: dict, download_base_path: str,
                   session: requests.Session) -> None:
    """Downloads identified ASRH files with WAF detection and cache-busting retry."""
    for key, value in files_to_download_dict.items():
        download_folder = os.path.join(download_base_path, key)
        os.makedirs(download_folder, exist_ok=True)
        for url in value:
            output_file_name = url.split("/")[-1]
            output_file_path = os.path.join(download_folder, output_file_name)
            download_with_retry(
                session,
                url,
                output_file_path,
            )
            logging.info(
                f"File downloaded successfully and saved as {output_file_path}")


def main(_):
    """Main function that downloads latest Census PEP ASRH files."""
    end_year = 2022
    try:
        if os.path.exists(FLAGS.input_path):
            logging.info(f"Clearing existing contents in: {FLAGS.input_path}")
            shutil.rmtree(FLAGS.input_path)
    except OSError as e:
        error_message = (
            f"Critical Error: Failed to clear folder {FLAGS.input_path}: {e}. "
            "Please ensure the directory is not in use or has proper permissions."
        )
        logging.fatal(error_message)
        raise RuntimeError(error_message) from e

    os.makedirs(FLAGS.input_path, exist_ok=True)
    logging.info(f"Ensured fresh base download directory: {FLAGS.input_path}")

    with create_retry_session() as session:
        logging.info(
            f"Generating URLs from {FLAGS.start_year or (datetime.date.today().year + 1)} "
            f"down to {end_year + 1}")
        download_urls = add_future_year_urls(FLAGS.start_year,
                                             end_year,
                                             FLAGS.url_path_base_year,
                                             session=session)
        logging.info("Starting download of identified files")
        download_files(download_urls, FLAGS.input_path, session=session)


if __name__ == "__main__":
    _define_flags()
    app.run(main)
