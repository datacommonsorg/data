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
"""Downloads raw US Census PEP monthly population Excel files unchanged."""

from datetime import datetime as dt
import json
import os
import sys

from absl import app
from absl import flags
from absl import logging
import requests

_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_MODULE_DIR, '../../../..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from statvar_imports.us_census.pep.download_util import TransientDownloadError
from statvar_imports.us_census.pep.download_util import create_retry_session
from statvar_imports.us_census.pep.download_util import download_with_retry
from statvar_imports.us_census.pep.download_util import head_with_html_retry
from statvar_imports.us_census.pep.download_util import is_historic_census_url

FLAGS = flags.FLAGS

_BASELINE_YEAR = 2025
_FUTURE_YEAR_URL_TEMPLATE = (
    'https://www2.census.gov/programs-surveys/popest/tables/'
    '2020-{YEAR}/national/totals/NA-EST{YEAR}-POP.xlsx')


def _define_flags() -> None:
    """Defines command-line flags for this script."""
    flags.DEFINE_string(
        'output_dir',
        os.path.join(_MODULE_DIR, 'artifacts', 'USCensusPEP_MonthlyPopulation',
                     'input_files'),
        'Directory where raw downloaded Excel files are saved unchanged.',
    )
    flags.DEFINE_string(
        'input_url_file',
        os.path.join(_MODULE_DIR, 'input_url.json'),
        'Path to JSON file listing static download URLs.',
    )
    flags.DEFINE_integer(
        'historic_before',
        2010,
        'Skip downloading frozen Census URLs with start_year < historic_before '
        '(already frozen in GCS historic/).',
    )


def build_download_list(
    session: requests.Session,
    input_url_file: str,
    max_future_year: int | None = None,
) -> list[dict]:
    """Loads static URLs and probes for the latest 2020+ monthly Excel URL."""
    with open(input_url_file, 'r', encoding='utf-8') as f:
        files_to_download = json.load(f)

    if max_future_year is None:
        max_future_year = dt.today().year + 1

    found_url = None
    for future_year in range(max_future_year, _BASELINE_YEAR - 1, -1):
        url_to_check = _FUTURE_YEAR_URL_TEMPLATE.format(YEAR=future_year)
        try:
            resp = head_with_html_retry(session, url_to_check, timeout=10)
            if resp.status_code == 200:
                found_url = url_to_check
                break
        except (TransientDownloadError, requests.exceptions.RequestException,
                OSError, ValueError) as exc:
            logging.debug('URL is not accessible %s: %s', url_to_check, exc)

    if found_url:
        files_to_download.append({'download_path': found_url})
    else:
        baseline_url = _FUTURE_YEAR_URL_TEMPLATE.format(YEAR=_BASELINE_YEAR)
        logging.info('No future year URL found; falling back to baseline: %s',
                     baseline_url)
        files_to_download.append({'download_path': baseline_url})

    return files_to_download


def download_files(
    output_dir: str,
    input_url_file: str,
    historic_before: int = 2010,
) -> list[str]:
    """Downloads all non-historic source files unchanged into output_dir."""
    os.makedirs(output_dir, exist_ok=True)
    session = create_retry_session()
    downloaded_paths: list[str] = []
    try:
        files_to_download = build_download_list(session, input_url_file)
        for entry in files_to_download:
            url = entry['download_path']
            if is_historic_census_url(url, historic_before=historic_before):
                logging.info(
                    'Skipping frozen pre-%d URL (served from historic/): %s',
                    historic_before, url)
                continue
            file_name = (entry.get('file_name') or
                         '').strip() or url.split('/')[-1]
            dest_path = os.path.join(output_dir, file_name)
            try:
                download_with_retry(session, url, dest_path)
            except (requests.exceptions.RequestException,
                    TransientDownloadError) as exc:
                raise RuntimeError(
                    f'Error downloading file {url}: {exc}') from exc
            downloaded_paths.append(dest_path)
            logging.info('Downloaded raw source file: %s -> %s', url, dest_path)
        return downloaded_paths
    finally:
        session.close()


def main(_) -> None:
    download_files(
        output_dir=FLAGS.output_dir,
        input_url_file=FLAGS.input_url_file,
        historic_before=FLAGS.historic_before,
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
