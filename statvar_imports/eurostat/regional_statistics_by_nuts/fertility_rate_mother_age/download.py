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
"""Downloads raw Eurostat regional fertility TSV data into the run folder."""

import gzip
import os
import sys
import tempfile
import zlib

from absl import app
from absl import flags
from absl import logging

_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_MODULE_DIR, '..', '..', '..', '..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from util import download_util
from util import log_util

_FLAGS = flags.FLAGS

# Eurostat serves this table as a bulk compressed TSV via its SDMX 2.1 endpoint
# (`?format=TSV&compressed=true`). Download it directly via download_util rather
# than tools/sdmx_import/sdmx_cli.py so the raw .tsv.gz and extracted .tsv are
# preserved verbatim without SDMX-ML conversion.
_DATA_URL = ('https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/data/'
             'demo_r_find3/?format=TSV&compressed=true')
_GZ_FILENAME = 'demo_r_find3.tsv.gz'
_TSV_FILENAME = 'demo_r_find3.tsv'
_EXPECTED_HEADER_PREFIX = 'freq,indic_de,unit,geo'


def _define_flags() -> None:
    """Defines command-line flags for the downloader."""
    flags.DEFINE_string(
        'output_folder',
        os.path.join(_MODULE_DIR, 'artifacts', 'EurostatData_Fertility',
                     'input_files'),
        'Folder where downloaded Eurostat source files are written.',
    )
    flags.DEFINE_integer('timeout', 60, 'HTTP request timeout in seconds.')
    flags.DEFINE_integer('retries', 3, 'Maximum download retry attempts.')
    flags.DEFINE_integer('retry_secs', 5, 'Delay in seconds between retries.')


def _validate_tsv_content(tsv_path: str, url: str) -> None:
    """Checks that the extracted file has the expected TSV header and data."""
    with open(tsv_path, 'r', encoding='utf-8', errors='replace') as fp:
        first_line = fp.readline().strip()
        has_data_row = any(line.strip() for line in fp)
    if not first_line.startswith(
            _EXPECTED_HEADER_PREFIX) or '\t' not in first_line:
        log_util.log_struct(
            'ERROR',
            'Unexpected Eurostat fertility TSV header',
            {
                'url': url,
                'method': 'GET',
                'status': 'failed',
                'header_preview': first_line[:200],
            },
        )
        raise RuntimeError(
            f'Unexpected response content from GET {url}: expected TSV header '
            f'starting with {_EXPECTED_HEADER_PREFIX!r}, got {first_line[:200]!r}'
        )
    if not has_data_row:
        log_util.log_struct(
            'ERROR',
            'Eurostat fertility TSV contains no data rows',
            {
                'url': url,
                'method': 'GET',
                'status': 'failed',
            },
        )
        raise RuntimeError(
            f'Unexpected response content from GET {url}: extracted TSV has no '
            'data rows')


def download_data(
    output_folder: str,
    url: str = _DATA_URL,
    timeout: int = 60,
    retries: int = 3,
    retry_secs: int = 5,
) -> tuple[str, str]:
    """Downloads the gzipped Eurostat TSV and extracts it atomically.

    Args:
        output_folder: Directory where the archive and extracted TSV are stored.
        url: Eurostat download URL.
        timeout: HTTP timeout in seconds.
        retries: Maximum HTTP retry attempts.
        retry_secs: Delay in seconds between retries.

    Returns:
        Tuple of (gz_output_path, tsv_output_path).
    """
    os.makedirs(output_folder, exist_ok=True)
    log_util.log_struct(
        'INFO',
        'Starting Eurostat fertility data download',
        {
            'url': url,
            'method': 'GET',
            'output_folder': output_folder,
            'timeout': timeout,
            'retries': retries,
        },
    )

    with tempfile.TemporaryDirectory(dir=output_folder) as tmp_dir:
        tmp_gz = os.path.join(tmp_dir, _GZ_FILENAME)
        try:
            extracted_path = download_util.download_file_from_url(
                url=url,
                method='GET',
                timeout=timeout,
                retries=retries,
                retry_secs=retry_secs,
                output_file=tmp_gz,
                overwrite=True,
            )
        except (gzip.BadGzipFile, EOFError, zlib.error) as exc:
            log_util.log_struct(
                'ERROR',
                'Failed to decompress Eurostat fertility archive',
                {
                    'url': url,
                    'method': 'GET',
                    'status': 'failed',
                    'error': str(exc),
                },
            )
            raise RuntimeError(
                f'Failed to decompress archive downloaded from GET {url}: {exc}'
            ) from exc

        if not extracted_path or not os.path.exists(extracted_path):
            log_util.log_struct(
                'ERROR',
                'Eurostat fertility download failed',
                {
                    'url': url,
                    'method': 'GET',
                    'status': 'failed',
                },
            )
            raise RuntimeError(
                f'Failed to download {_GZ_FILENAME} from GET {url}')

        _validate_tsv_content(extracted_path, url)

        final_gz = os.path.join(output_folder, _GZ_FILENAME)
        final_tsv = os.path.join(output_folder, _TSV_FILENAME)
        os.replace(tmp_gz, final_gz)
        os.replace(extracted_path, final_tsv)

    gz_bytes = os.path.getsize(final_gz)
    tsv_bytes = os.path.getsize(final_tsv)
    log_util.log_struct(
        'INFO',
        'Completed Eurostat fertility data download',
        {
            'url': url,
            'method': 'GET',
            'status': 'success',
            'gz_path': final_gz,
            'gz_bytes': gz_bytes,
            'tsv_path': final_tsv,
            'tsv_bytes': tsv_bytes,
        },
    )
    logging.info('Downloaded %s (%d bytes) and extracted %s (%d bytes)',
                 final_gz, gz_bytes, final_tsv, tsv_bytes)
    return final_gz, final_tsv


def main(argv) -> None:
    del argv
    log_util.configure_logging(enable_cloud_logging=False)
    download_data(
        output_folder=_FLAGS.output_folder,
        timeout=_FLAGS.timeout,
        retries=_FLAGS.retries,
        retry_secs=_FLAGS.retry_secs,
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
