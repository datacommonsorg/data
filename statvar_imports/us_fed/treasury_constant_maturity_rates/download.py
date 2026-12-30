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
"""Downloads raw Federal Reserve H.15 daily constant maturity rates CSV."""

import csv
import os
import sys
import tempfile

from absl import app
from absl import flags
from absl import logging

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, '..', '..', '..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from util import download_util
from util import log_util

FLAGS = flags.FLAGS

CSV_URL = ('https://www.federalreserve.gov/datadownload/Output.aspx?rel=H15&'
           'series=bf17364827e38702b42a58cf8eaa3f78&lastobs=&from=&to='
           '&filetype=csv&label=include&layout=seriescolumn&type=package')
OUTPUT_FILENAME = 'FRB_H15.csv'
HEADER_ROWS = 6
DEFAULT_MIN_ROWS = 1000
DEFAULT_TIMEOUT_SECS = 60
DEFAULT_RETRIES = 3
DEFAULT_RETRY_SECS = 5
DEFAULT_HEADERS = {'User-Agent': 'Python-Pandas'}
EXPECTED_SERIES_IDS = frozenset({
    'RIFLGFCM01_N.B',
    'RIFLGFCM03_N.B',
    'RIFLGFCM06_N.B',
    'RIFLGFCY01_N.B',
    'RIFLGFCY02_N.B',
    'RIFLGFCY03_N.B',
    'RIFLGFCY05_N.B',
    'RIFLGFCY07_N.B',
    'RIFLGFCY10_N.B',
    'RIFLGFCY20_N.B',
    'RIFLGFCY30_N.B',
})


def _define_flags() -> None:
    """Defines command-line flags for this script."""
    flags.DEFINE_string(
        'output_dir',
        'artifacts/USFed_ConstantMaturityRates/input_files',
        'Directory (absolute or relative to this script) to save FRB_H15.csv.',
    )
    flags.DEFINE_string('url', CSV_URL, 'Source URL for Federal Reserve H.15.')
    flags.DEFINE_integer(
        'min_rows',
        DEFAULT_MIN_ROWS,
        'Minimum expected number of data rows in the downloaded CSV.',
    )
    flags.DEFINE_integer(
        'timeout',
        DEFAULT_TIMEOUT_SECS,
        'HTTP request timeout in seconds.',
    )
    flags.DEFINE_integer(
        'retries',
        DEFAULT_RETRIES,
        'Number of HTTP download attempts.',
    )


def _resolve_output_dir(output_dir: str) -> str:
    """Resolves output_dir relative to this script when not absolute."""
    if os.path.isabs(output_dir):
        return output_dir
    return os.path.join(_SCRIPT_DIR, output_dir)


def _validate_csv_file(file_path: str, min_rows: int, url: str) -> int:
    """Validates that file_path is a non-empty H.15 CSV, returning data rows."""
    if not os.path.exists(file_path) or os.path.getsize(file_path) == 0:
        raise RuntimeError(f'Downloaded empty file from {url} to {file_path}.')

    with open(file_path, 'r', encoding='utf-8-sig', newline='') as f:
        reader = csv.reader(f)
        rows = list(reader)

    if len(rows) <= HEADER_ROWS:
        raise RuntimeError(
            f'Invalid or soft-404 response from {url}: expected more than '
            f'{HEADER_ROWS} rows, got {len(rows)}.')

    header_cell = rows[HEADER_ROWS - 1][0].strip() if rows[HEADER_ROWS -
                                                           1] else ''
    if header_cell.lower() != 'time period':
        raise RuntimeError(
            f'Unexpected CSV header (possible soft-404) from {url}: '
            f'row{HEADER_ROWS}[0]={header_cell!r}.')

    header_cols = {c.strip().upper() for c in rows[HEADER_ROWS - 1]}
    missing_cols = sorted(EXPECTED_SERIES_IDS - header_cols)
    if missing_cols:
        raise RuntimeError(
            f'Missing expected H.15 series columns from {url}: {missing_cols}.')

    # Fail fast before atomic publish and stat_var_processor so a truncated
    # download never overwrites FRB_H15.csv; downstream data checks live in
    # validation_config.json.
    data_rows = len(rows) - HEADER_ROWS
    if data_rows < min_rows:
        raise RuntimeError(
            f'Insufficient data rows from {url}: got {data_rows}, '
            f'expected at least {min_rows}.')

    return data_rows


def download_h15_csv(
    output_dir: str,
    url: str = CSV_URL,
    min_rows: int = DEFAULT_MIN_ROWS,
    timeout: int = DEFAULT_TIMEOUT_SECS,
    retries: int = DEFAULT_RETRIES,
    retry_secs: int = DEFAULT_RETRY_SECS,
) -> str:
    """Downloads FRB_H15.csv atomically into output_dir and returns its path."""
    resolved_dir = _resolve_output_dir(output_dir)
    os.makedirs(resolved_dir, exist_ok=True)
    final_path = os.path.join(resolved_dir, OUTPUT_FILENAME)

    fd, tmp_path = tempfile.mkstemp(dir=resolved_dir,
                                    prefix=f'.{OUTPUT_FILENAME}.',
                                    suffix='.tmp')
    os.close(fd)

    try:
        downloaded = download_util.download_file_from_url(
            url=url,
            method='GET',
            headers=DEFAULT_HEADERS,
            timeout=timeout,
            retries=retries,
            retry_secs=retry_secs,
            output_file=tmp_path,
            overwrite=True,
        )
        if not downloaded:
            raise RuntimeError(
                f'Failed to download {OUTPUT_FILENAME} from {url}.')

        data_rows = _validate_csv_file(tmp_path, min_rows=min_rows, url=url)
        byte_size = os.path.getsize(tmp_path)
        os.replace(tmp_path, final_path)
        tmp_path = None
        log_util.log_struct(
            'INFO',
            'Downloaded Federal Reserve H.15 CSV successfully.',
            {
                'url': url,
                'method': 'GET',
                'status': 'success',
                'output_path': final_path,
                'bytes': byte_size,
                'data_rows': data_rows,
            },
        )
        return final_path
    except Exception as exc:
        log_util.log_struct(
            'ERROR',
            'Failed to download Federal Reserve H.15 CSV.',
            {
                'url': url,
                'method': 'GET',
                'status': 'failure',
                'error': str(exc),
            },
        )
        raise
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.remove(tmp_path)


def main(_) -> None:
    """Runs the Federal Reserve H.15 download."""
    log_util.configure_logging(enable_cloud_logging=True)
    logging.info('Starting download for USFed_ConstantMaturityRates.')
    download_h15_csv(
        output_dir=FLAGS.output_dir,
        url=FLAGS.url,
        min_rows=FLAGS.min_rows,
        timeout=FLAGS.timeout,
        retries=FLAGS.retries,
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
