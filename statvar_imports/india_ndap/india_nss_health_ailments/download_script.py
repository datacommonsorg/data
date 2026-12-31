# Copyright 2025 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""This script downloads data for India NSS Health Ailments from NSS Report No. 556."""

import os
import sys
from typing import List, Tuple

from absl import app
from absl import logging
import google.auth
from google.cloud import secretmanager
import pandas as pd

_NDAP_URL = 'https://loadqa.ndapapi.com/v1/openapi'
_DATASET_ID = '7300'
_QUERY_PARAMS = {
    'ind': 'I7300_6,I7300_7,I7300_8',
    'dim': 'Country,StateName,StateCode,Year,TRU,D7300_3,D7300_4,D7300_5',
}

# --- ROBUST PATH RESOLUTION START ---
_SCRIPT_PATH = os.path.dirname(os.path.abspath(__file__))


def _add_util_to_path():
    """Adds the repo 'util' directory to sys.path dynamically."""
    path_3_up = os.path.abspath(os.path.join(_SCRIPT_PATH, '../../../util/'))
    path_2_up = os.path.abspath(os.path.join(_SCRIPT_PATH, '../../util/'))

    if os.path.exists(os.path.join(path_3_up, 'file_util.py')):
        sys.path.append(path_3_up)
    elif os.path.exists(os.path.join(path_2_up, 'file_util.py')):
        sys.path.append(path_2_up)
    else:
        curr = _SCRIPT_PATH
        for _ in range(5):
            potential = os.path.join(curr, 'util')
            if os.path.exists(os.path.join(potential, 'file_util.py')):
                sys.path.append(potential)
                return
            curr = os.path.dirname(curr)
        logging.error("Could not find 'util' directory containing file_util.py")


_add_util_to_path()

try:
    import download_util
    import log_util
    import redaction
except ImportError as e:
    logging.fatal(f"Import Error: Could not find utility scripts. {e}")
# --- ROBUST PATH RESOLUTION END ---

_OUTPUT_COLUMNS = [
    'srcStateName',
    'TRU',
    'GENDER',
    'Broad ailment category',
    'Age group',
    ('Ailments reported for each Broad ailment category per 100000 persons'
     ' during last 15 days by different age groups'),
    'Estimated number of ailments under broad ailment category',
    'Sample number of ailments under broad ailment category',
    'srcYear',
    'futureYear',
    'YearCode',
    'Year',
]


def _get_api_key(dataset_id: str) -> str:
    """Returns the NDAP API key for one dataset.

    NDAP issues a separate key per dataset. Jobs read it from Secret Manager in
    their own GCP project. Local runs can set NDAP_API_KEY_<dataset_id> instead.
    """
    api_key = os.environ.get(f'NDAP_API_KEY_{dataset_id}', '').strip()
    if not api_key:
        _, project = google.auth.default()
        if not project:
            raise ValueError('No GCP project found. Set GOOGLE_CLOUD_PROJECT '
                             f'or NDAP_API_KEY_{dataset_id}.')
        name = (f'projects/{project}/secrets/ndap-api-key-{dataset_id}'
                '/versions/latest')
        logging.info('Reading NDAP API key from %s', name)
        client = secretmanager.SecretManagerServiceClient()
        response = client.access_secret_version(name=name)
        api_key = response.payload.data.decode('utf-8').strip()
    if not api_key:
        raise ValueError(f'NDAP API key for dataset {dataset_id} is empty.')
    redaction.register_secrets(api_key)
    return api_key


def download_data(api_key: str) -> List[Tuple]:
    """Downloads every page of the dataset."""
    all_data = []
    page_num = 1
    while True:
        response_data = download_util.request_url(
            _NDAP_URL,
            params={
                'API_Key': api_key,
                **_QUERY_PARAMS,
                'pageno': page_num,
            },
            output='json')
        # NDAP reports errors such as an invalid key with HTTP 200, which must
        # fail the job rather than look like the last page.
        if (not response_data or response_data.get('IsError') or
                'Data' not in response_data):
            message = (response_data or {}).get('Message') or 'request failed'
            raise RuntimeError(f'NDAP dataset {_DATASET_ID} page {page_num}: '
                               f'{redaction.redact_text(str(message))}')

        if response_data['Data']:
            for item in response_data['Data']:
                year = item['Year'].split(',')[-1].strip()
                row = (
                    item['StateName'],
                    item['TRU'],
                    item['D7300_3'],
                    item['D7300_4'],
                    item['D7300_5'],
                    item['I7300_6']['TotalPopulationWeight'],
                    item['I7300_7']['avg'],
                    item['I7300_8']['avg'],
                    year,
                    str(int(year) + 1),
                    year,
                    item['Year'],
                )
                all_data.append(row)
            page_num += 1
        else:
            logging.info('No more data found on page %d.', page_num)
            break

    return all_data


def preprocess_and_save(data: List[Tuple]) -> None:
    """Saves data to CSV directly in the script directory."""
    if not data:
        logging.info('No data was retrieved from the API.')
        return

    df = pd.DataFrame(data, columns=_OUTPUT_COLUMNS)

    # Save directly in _SCRIPT_PATH (statvar_imports/india_ndap/india_nss_health_ailments)
    output_path = os.path.join(_SCRIPT_PATH, 'india_nss_health_ailments.csv')
    df.to_csv(output_path, index=False)
    logging.info('Data saved to %s', output_path)


def run() -> None:
    """Downloads the dataset and saves it."""
    raw_data = download_data(_get_api_key(_DATASET_ID))
    if not raw_data:
        raise RuntimeError(f'NDAP dataset {_DATASET_ID} returned no rows.')
    preprocess_and_save(raw_data)


def main(_) -> None:
    log_util.install_redacting_filter()
    run()


if __name__ == '__main__':
    app.run(main)
