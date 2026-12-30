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
"""Downloads NOAA GHCN-Daily station metadata and annual observation archives."""

import os
import re
import sys

from absl import app
from absl import flags
from absl import logging
import requests

_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_DIR = os.path.abspath(os.path.join(_MODULE_DIR, '..', '..', '..', '..'))
if _REPO_DIR not in sys.path:
    sys.path.insert(0, _REPO_DIR)

from scripts.noaa.weather import download_common
from util import log_util

PRIMARY_BASE_URL = 'https://noaa-ghcn-pds.s3.amazonaws.com'
FALLBACK_BASE_URL = 'https://www.ncei.noaa.gov/pub/data/ghcn/daily'

MIN_GHCN_YEAR = 1763
_DEFAULT_START_YEAR = 2024
_YEAR_FILE_PATTERN = re.compile(r'^(\d{4})\.csv\.gz$')

_FLAGS = flags.FLAGS


def _define_flags() -> None:
    flags.DEFINE_string(
        'output_dir',
        os.path.join(_MODULE_DIR, 'input_files'),
        'Directory where downloaded GHCN-Daily files will be stored.',
    )
    flags.DEFINE_integer(
        'start_year',
        _DEFAULT_START_YEAR,
        'First calendar year (inclusive) to download.',
    )
    flags.DEFINE_integer(
        'end_year',
        0,
        'Last calendar year (inclusive) to download. 0 uses the current UTC year.',
    )
    flags.DEFINE_integer(
        'timeout_secs',
        download_common.DEFAULT_TIMEOUT_SECS,
        'Per-request HTTP timeout in seconds.',
    )
    flags.DEFINE_integer(
        'max_retries',
        5,
        'Maximum number of HTTP retries per mirror URL.',
    )
    flags.DEFINE_boolean(
        'reuse_if_unchanged',
        True,
        'Reuse an existing local file when HTTP HEAD URL/ETag/Last-Modified match.',
    )
    flags.DEFINE_boolean(
        'cleanup_stale',
        True,
        'Remove stale YYYY.csv.gz files outside [start_year, end_year].',
    )


def download_ghcn_daily(
    output_dir: str,
    start_year: int,
    end_year: int = 0,
    timeout_secs: int = download_common.DEFAULT_TIMEOUT_SECS,
    max_retries: int = 5,
    reuse_if_unchanged: bool = True,
    cleanup_stale: bool = True,
    session: requests.Session | None = None,
) -> dict:
    """Downloads GHCN-Daily metadata and annual .csv.gz files."""
    resolved_start, resolved_end = download_common.resolve_year_range(
        start_year, end_year, min_year=MIN_GHCN_YEAR)
    os.makedirs(output_dir, exist_ok=True)
    years = list(range(resolved_start, resolved_end + 1))

    if cleanup_stale:
        download_common.cleanup_stale_files(output_dir, _YEAR_FILE_PATTERN,
                                            set(years))

    own_session = session is None
    active_session = session or download_common.build_session(
        max_retries=max_retries)
    results: list[dict] = []

    try:
        metadata_files = [
            (
                'ghcnd-stations.txt',
                [
                    f'{PRIMARY_BASE_URL}/ghcnd-stations.txt',
                    f'{FALLBACK_BASE_URL}/ghcnd-stations.txt',
                ],
                False,
            ),
            (
                'ghcnd-version.txt',
                [
                    f'{PRIMARY_BASE_URL}/ghcnd-version.txt',
                    f'{FALLBACK_BASE_URL}/ghcnd-version.txt',
                ],
                False,
            ),
        ]
        for filename, urls, is_gz in metadata_files:
            results.append(
                download_common.download_file_atomic(
                    active_session,
                    urls,
                    os.path.join(output_dir, filename),
                    timeout_secs=timeout_secs,
                    validate_gzip=is_gz,
                    reuse_if_unchanged=reuse_if_unchanged,
                ))

        for year in years:
            filename = f'{year}.csv.gz'
            urls = [
                f'{PRIMARY_BASE_URL}/csv.gz/by_year/{filename}',
                f'{FALLBACK_BASE_URL}/by_year/{filename}',
            ]
            results.append(
                download_common.download_file_atomic(
                    active_session,
                    urls,
                    os.path.join(output_dir, filename),
                    timeout_secs=timeout_secs,
                    validate_gzip=True,
                    reuse_if_unchanged=reuse_if_unchanged,
                ))
    finally:
        if own_session:
            active_session.close()

    return {
        'start_year': resolved_start,
        'end_year': resolved_end,
        'files': results,
    }


def main(_) -> None:
    log_util.configure_logging(enable_cloud_logging=True)
    summary = download_ghcn_daily(
        output_dir=_FLAGS.output_dir,
        start_year=_FLAGS.start_year,
        end_year=_FLAGS.end_year,
        timeout_secs=_FLAGS.timeout_secs,
        max_retries=_FLAGS.max_retries,
        reuse_if_unchanged=_FLAGS.reuse_if_unchanged,
        cleanup_stale=_FLAGS.cleanup_stale,
    )
    logging.info(
        'Completed GHCN-Daily download for %d..%d (%d files).',
        summary['start_year'],
        summary['end_year'],
        len(summary['files']),
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
