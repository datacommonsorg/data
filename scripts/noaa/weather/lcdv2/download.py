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
"""Downloads NOAA LCDv2 station list and annual tar archives via S3 discovery."""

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

BASE_URL = 'https://www.ncei.noaa.gov/oa/local-climatological-data'
ARCHIVE_PREFIX = 'v2/archive/'
STATION_LIST_PATH = 'v2/doc/lcdv2-station-list.txt'
ARCHIVE_KEY_PATTERN = re.compile(
    r'lcd_v\d+\.\d+\.\d+_d(\d{4})_c(\d{8})\.tar\.gz$')
LOCAL_FILE_PATTERN = re.compile(r'^lcd_(\d{4})\.tar\.gz$')

MIN_LCD_YEAR = 1750
_DEFAULT_START_YEAR = 2024

_FLAGS = flags.FLAGS


def _define_flags() -> None:
    flags.DEFINE_string(
        'output_dir',
        os.path.join(_MODULE_DIR, 'input_files'),
        'Directory where downloaded LCDv2 files will be stored.',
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
        'Maximum number of HTTP retries per request.',
    )
    flags.DEFINE_boolean(
        'reuse_if_unchanged',
        True,
        'Reuse an existing local file when HTTP HEAD URL/ETag/Last-Modified match.',
    )
    flags.DEFINE_boolean(
        'cleanup_stale',
        True,
        'Remove stale lcd_YYYY.tar.gz files outside [start_year, end_year].',
    )


def download_lcdv2(
    output_dir: str,
    start_year: int,
    end_year: int = 0,
    timeout_secs: int = download_common.DEFAULT_TIMEOUT_SECS,
    max_retries: int = 5,
    reuse_if_unchanged: bool = True,
    cleanup_stale: bool = True,
    session: requests.Session | None = None,
) -> dict:
    """Downloads lcdv2-station-list.txt and latest LCDv2 yearly tar archives."""
    resolved_start, resolved_end = download_common.resolve_year_range(
        start_year, end_year, min_year=MIN_LCD_YEAR)
    os.makedirs(output_dir, exist_ok=True)
    years = list(range(resolved_start, resolved_end + 1))

    if cleanup_stale:
        download_common.cleanup_stale_files(output_dir, LOCAL_FILE_PATTERN,
                                            set(years))

    own_session = session is None
    active_session = session or download_common.build_session(
        max_retries=max_retries)
    results: list[dict] = []

    try:
        station_url = f'{BASE_URL.rstrip("/")}/{STATION_LIST_PATH}'
        results.append(
            download_common.download_file_atomic(
                active_session,
                [station_url],
                os.path.join(output_dir, 'lcdv2-station-list.txt'),
                timeout_secs=timeout_secs,
                reuse_if_unchanged=reuse_if_unchanged,
            ))

        discovered = download_common.discover_ncei_year_archives(
            session=active_session,
            base_url=BASE_URL,
            prefix=ARCHIVE_PREFIX,
            key_pattern=ARCHIVE_KEY_PATTERN,
            timeout_secs=timeout_secs,
        )
        for year in years:
            key = discovered.get(year)
            if not key:
                raise download_common.DownloadError(
                    f'No LCDv2 archive found for year {year} at {BASE_URL}/{ARCHIVE_PREFIX}'
                )
            url = f'{BASE_URL.rstrip("/")}/{key.lstrip("/")}'
            dest = os.path.join(output_dir, f'lcd_{year}.tar.gz')
            results.append(
                download_common.download_file_atomic(
                    active_session,
                    [url],
                    dest,
                    timeout_secs=timeout_secs,
                    validate_tar_gz=True,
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
    summary = download_lcdv2(
        output_dir=_FLAGS.output_dir,
        start_year=_FLAGS.start_year,
        end_year=_FLAGS.end_year,
        timeout_secs=_FLAGS.timeout_secs,
        max_retries=_FLAGS.max_retries,
        reuse_if_unchanged=_FLAGS.reuse_if_unchanged,
        cleanup_stale=_FLAGS.cleanup_stale,
    )
    logging.info(
        'Completed LCDv2 download for %d..%d (%d file(s)).',
        summary['start_year'],
        summary['end_year'],
        len(summary['files']),
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
