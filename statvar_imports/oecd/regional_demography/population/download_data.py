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
"""Downloads the raw OECD regional population CSV."""

import os
import sys

from absl import app
from absl import flags
from absl import logging

_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_MODULE_DIR, '..', '..', '..', '..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from util import download_util

_FLAGS = flags.FLAGS

# TODO: Switch to tools/sdmx_import/sdmx_cli.py once it supports dataflow
# versioning (2.0) and saving raw SDMX-CSV (`csvfilewithlabels`) without
# `sdmx.to_pandas()` reshaping, which alters the columns expected by the PV map.
_DATA_URL = ('https://sdmx.oecd.org/public/rest/data/'
             'OECD.CFE.EDS,DSD_REG_DEMO@DF_POP_5Y,2.0/all'
             '?dimensionAtObservation=AllDimensions&format=csvfilewithlabels')
_OUTPUT_FILENAME = 'REGION_DEMOGR_population.csv'
_DEFAULT_OUTPUT_DIR = os.path.join('artifacts',
                                   'OECDRegionalDemography_Population',
                                   'input_files')
_DOWNLOAD_TIMEOUT_SECS = 300
_DOWNLOAD_RETRIES = 5
_DOWNLOAD_RETRY_SECS = 10


def _define_flags() -> None:
    """Defines command-line flags for this script."""
    flags.DEFINE_string(
        'output_dir',
        _DEFAULT_OUTPUT_DIR,
        'Directory where the downloaded CSV is written.',
    )


def download_population(output_dir: str, url: str = _DATA_URL) -> str:
    """Downloads the OECD regional population CSV into output_dir.

    Args:
        output_dir: Destination directory (relative paths resolve from this
            script's directory).
        url: OECD SDMX CSV endpoint URL.

    Returns:
        Path to the downloaded CSV file.

    Raises:
        RuntimeError: If downloading the source CSV fails.
    """
    resolved_dir = (output_dir if os.path.isabs(output_dir) else os.path.join(
        _MODULE_DIR, output_dir))
    os.makedirs(resolved_dir, exist_ok=True)
    output_path = os.path.join(resolved_dir, _OUTPUT_FILENAME)
    logging.info(
        'Downloading OECD regional population data via GET %s to %s',
        url,
        output_path,
    )
    downloaded_path = download_util.download_file_from_url(
        url,
        timeout=_DOWNLOAD_TIMEOUT_SECS,
        retries=_DOWNLOAD_RETRIES,
        retry_secs=_DOWNLOAD_RETRY_SECS,
        output_file=output_path,
        overwrite=True,
    )
    if not downloaded_path:
        raise RuntimeError(
            f'Failed to download OECD regional population data from {url} to '
            f'{output_path}')
    logging.info(
        'Successfully downloaded OECD regional population data to %s',
        downloaded_path,
    )
    return downloaded_path


def main(_):
    download_population(_FLAGS.output_dir)


if __name__ == '__main__':
    _define_flags()
    app.run(main)
