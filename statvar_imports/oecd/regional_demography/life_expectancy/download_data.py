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
"""Downloads and validates the raw OECD regional life expectancy CSV."""

import csv
import os
import sys
import tempfile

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

_IMPORT_NAME = 'OECDRegionalDemography_LifeExpectancy'
# TODO: Switch to tools/sdmx_import/sdmx_cli.py once it supports saving raw
# SDMX-CSV (`csvfilewithlabels`) without `sdmx.to_pandas()` reshaping, which
# alters the columns expected by the PV map.
# Omit the dataflow version so the OECD SDMX endpoint always resolves to the
# latest final release (e.g., 2.4+) instead of pinning an older version.
_DATA_URL = ('https://sdmx.oecd.org/public/rest/data/'
             'OECD.CFE.EDS,DSD_REG_DEMO@DF_LIFE_EXP/all'
             '?dimensionAtObservation=AllDimensions&format=csvfilewithlabels')
_OUTPUT_FILENAME = 'REGION_DEMOGR_life_expectancy.csv'
_DEFAULT_OUTPUT_DIR = os.path.join('artifacts', _IMPORT_NAME, 'input_files')
_DOWNLOAD_TIMEOUT_SECS = 300
_DOWNLOAD_RETRIES = 5
_DOWNLOAD_RETRY_SECS = 10

# Expected 1-based column indices matching
# oecd_life_expectancy_statvar_processor_config.csv (`input_columns,29` and
# `mapped_columns,"5,9,13,15,17,19,29"`).
_EXPECTED_HEADER_COLUMNS = {
    1: 'STRUCTURE',
    5: 'FREQ',
    9: 'REF_AREA',
    13: 'MEASURE',
    15: 'AGE',
    17: 'SEX',
    19: 'UNIT_MEASURE',
    21: 'TIME_PERIOD',
    23: 'OBS_VALUE',
    29: 'UNIT_MULT',
}
_HTML_ERROR_PREFIXES = (
    '<!doctype',
    '<html',
    '<head',
    '<body',
    '<script',
    '<?xml',
)


def _define_flags() -> None:
    """Defines command-line flags for this script."""
    flags.DEFINE_string(
        'output_dir',
        _DEFAULT_OUTPUT_DIR,
        'Directory where the downloaded CSV is written.',
    )


def validate_downloaded_csv(file_path: str) -> int:
    """Validates that the downloaded file is a non-empty OECD SDMX CSV.

    Rejects empty payloads, HTML/XML soft-404 error responses, header-only
    payloads with no data rows, invalid CSV syntax, and schema shifts that
    would invalidate positional columns in the StatVar Processor config.

    Args:
        file_path: Path to the downloaded CSV file.

    Returns:
        File size in bytes.

    Raises:
        RuntimeError: If the file is missing, empty, HTML/XML, invalid CSV,
            contains no data rows, or lacks expected SDMX columns at their
            configured positions.
    """
    if not os.path.isfile(file_path):
        raise RuntimeError(f'Downloaded file does not exist: {file_path}')
    size_bytes = os.path.getsize(file_path)
    if size_bytes <= 0:
        raise RuntimeError(f'Downloaded file is empty (0 bytes): {file_path}')

    with open(file_path, 'r', encoding='utf-8-sig', errors='replace') as fp:
        first_line = fp.readline()
        has_data_row = any(line.strip() for line in fp)

    stripped = first_line.strip()
    if not stripped:
        raise RuntimeError(f'Downloaded CSV has an empty header: {file_path}')
    lowered = stripped.lower()
    if lowered.startswith(_HTML_ERROR_PREFIXES):
        snippet = stripped[:160]
        raise RuntimeError(
            f'Downloaded file {file_path} appears to be HTML/XML instead of '
            f'SDMX CSV (soft-404 or error page): {snippet!r}')

    try:
        header = next(csv.reader([first_line]), [])
    except csv.Error as exc:
        raise RuntimeError(
            f'Downloaded file {file_path} has an invalid CSV header: {exc}'
        ) from exc

    mismatches = []
    for col_idx, expected_name in _EXPECTED_HEADER_COLUMNS.items():
        actual_name = (header[col_idx - 1].strip()
                       if len(header) >= col_idx else '<missing>')
        if actual_name != expected_name:
            mismatches.append(
                f'col {col_idx}: expected {expected_name!r}, got {actual_name!r}'
            )
    if mismatches:
        raise RuntimeError(
            f'Downloaded CSV header in {file_path} does not match expected '
            f'OECD SDMX column positions ({"; ".join(mismatches)})')
    if not has_data_row:
        raise RuntimeError(
            f'Downloaded CSV has no data rows (header only): {file_path}')
    return size_bytes


def _remove_file_if_exists(file_path: str) -> None:
    """Removes a file if it exists, ignoring FileNotFoundError."""
    try:
        os.remove(file_path)
    except FileNotFoundError:
        pass


def download_life_expectancy(output_dir: str, url: str = _DATA_URL) -> str:
    """Downloads and validates the OECD regional life expectancy CSV.

    Downloads to a temporary file in the destination directory and atomically
    moves it into place with `os.replace` only after validation succeeds, so
    failed or interrupted downloads never overwrite an existing CSV.

    Args:
        output_dir: Destination directory (relative paths resolve from this
            script's directory).
        url: OECD SDMX CSV endpoint URL.

    Returns:
        Path to the downloaded CSV file.

    Raises:
        RuntimeError: If downloading or validating the source CSV fails.
    """
    resolved_dir = (output_dir if os.path.isabs(output_dir) else os.path.join(
        _MODULE_DIR, output_dir))
    os.makedirs(resolved_dir, exist_ok=True)
    output_path = os.path.join(resolved_dir, _OUTPUT_FILENAME)
    log_util.log_struct(
        'INFO',
        'Starting OECD regional life expectancy download',
        {
            'import_name': _IMPORT_NAME,
            'http_method': 'GET',
            'url': url,
            'output_path': output_path,
            'status': 'started',
        },
    )

    tmp_fd, tmp_path = tempfile.mkstemp(
        dir=resolved_dir,
        prefix=f'.{_OUTPUT_FILENAME}.',
        suffix='.tmp',
    )
    os.close(tmp_fd)
    try:
        downloaded_path = download_util.download_file_from_url(
            url,
            timeout=_DOWNLOAD_TIMEOUT_SECS,
            retries=_DOWNLOAD_RETRIES,
            retry_secs=_DOWNLOAD_RETRY_SECS,
            output_file=tmp_path,
            overwrite=True,
        )
        if not downloaded_path:
            log_util.log_struct(
                'ERROR',
                'Failed to download OECD regional life expectancy data',
                {
                    'import_name': _IMPORT_NAME,
                    'http_method': 'GET',
                    'url': url,
                    'output_path': output_path,
                    'status': 'download_failed',
                },
            )
            raise RuntimeError(
                f'Failed to download OECD regional life expectancy data from '
                f'{url} to {output_path}')

        try:
            size_bytes = validate_downloaded_csv(downloaded_path)
        except Exception as exc:
            log_util.log_struct(
                'ERROR',
                'Downloaded OECD regional life expectancy file failed '
                'validation',
                {
                    'import_name': _IMPORT_NAME,
                    'http_method': 'GET',
                    'url': url,
                    'output_path': output_path,
                    'status': 'validation_failed',
                    'error': str(exc),
                },
            )
            raise

        os.replace(downloaded_path, output_path)
    finally:
        _remove_file_if_exists(tmp_path)

    log_util.log_struct(
        'INFO',
        'Successfully downloaded and validated OECD regional life expectancy '
        'data',
        {
            'import_name': _IMPORT_NAME,
            'http_method': 'GET',
            'url': url,
            'output_path': output_path,
            'size_bytes': size_bytes,
            'status': 'success',
        },
    )
    logging.info(
        'Successfully downloaded OECD regional life expectancy data (%d bytes) '
        'to %s',
        size_bytes,
        output_path,
    )
    return output_path


def main(_):
    log_util.configure_logging(enable_cloud_logging=True)
    download_life_expectancy(_FLAGS.output_dir)


if __name__ == '__main__':
    _define_flags()
    app.run(main)
