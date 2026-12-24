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
"""Downloads raw CRDC School Finance archives across survey years (2009-2017)."""

import glob
import os
import re
import shutil
import sys
import tempfile

from absl import app
from absl import logging
import requests

_SCRIPT_PATH = os.path.dirname(os.path.abspath(__file__))
_UTIL_PATH = os.path.join(_SCRIPT_PATH, '../../util/')
if _UTIL_PATH not in sys.path:
    sys.path.append(_UTIL_PATH)

from download_util_script import download_file
import log_util

_BASE_URL = (
    'https://civilrightsdata.ed.gov/assets/ocr/docs/{year_range}-crdc-data.zip')
_OUTPUT_DIRECTORY = os.path.join(_SCRIPT_PATH, 'input_files')
# CRDC discontinued school finance collection after the 2017-18 cycle.
_SURVEY_YEARS = (2009, 2011, 2013, 2015, 2017)
_EXPECTED_FILE_COUNT_BY_YEAR = {
    2009: 2,
    2011: 2,
    2013: 1,
    2015: 1,
    2017: 1,
}
_VALID_EXTENSIONS = frozenset({'.csv', '.xlsx'})
_LEA_BASENAME_RE = re.compile(r'(^|[_\W])lea([_\W]|$)', re.IGNORECASE)
_PERMANENT_HTTP_ERRORS = frozenset({400, 401, 403, 404, 410})
_HEAD_TIMEOUT_SECONDS = 30


def _format_year_range(year: int) -> str:
    """Formats a CRDC start year into a YYYY-YY cycle string."""
    return f'{year}-{str(year + 1)[-2:]}'


def _is_target_finance_file(year: int, rel_path: str) -> bool:
    """Returns True if an extracted archive member is a target school finance file."""
    norm_path = rel_path.replace('\\', '/').lower()
    path_parts = [part for part in norm_path.split('/') if part]
    if not path_parts:
        return False

    dir_parts = path_parts[:-1]
    filename = path_parts[-1]
    base, extension = os.path.splitext(filename)

    if '__macosx' in dir_parts or 'lea' in dir_parts:
        return False
    if '~$' in norm_path or 'layout' in base:
        return False
    if _LEA_BASENAME_RE.search(base):
        return False

    normalized_base = re.sub(r'[^a-z0-9]+', ' ', base).strip()
    if year in (2009, 2011):
        return extension == '.xlsx' and 'school finance' in normalized_base
    if year == 2013:
        return extension == '.xlsx' and 'school expenditures' in normalized_base
    if year == 2015:
        return (extension == '.csv' and
                'crdc 2015 16 school data' in normalized_base)
    if year == 2017:
        return extension == '.csv' and 'school expenditures' in normalized_base
    return False


def _build_output_filename(year_range: str, filename: str) -> str:
    """Normalizes an extracted CRDC filename into crdc_<cycle>_<clean><ext>."""
    base, extension = os.path.splitext(filename)
    clean_base = re.sub(r'[^a-zA-Z0-9]+', '_', base).strip('_').lower()
    return f'crdc_{year_range}_{clean_base}{extension.lower()}'


def _collect_target_files(temp_output_dir: str, year: int, year_range: str,
                          output_dir: str) -> list[tuple[str, str]]:
    """Collects matching raw finance files from an extracted archive directory."""
    staged_moves = []
    seen_targets = set()

    for root, _, filenames in os.walk(temp_output_dir):
        for filename in sorted(filenames):
            item_path = os.path.join(root, filename)
            rel_path = os.path.relpath(item_path, temp_output_dir)
            if not _is_target_finance_file(year, rel_path):
                continue

            new_filename = _build_output_filename(year_range, filename)
            new_filepath = os.path.join(output_dir, new_filename)
            if new_filepath in seen_targets:
                raise RuntimeError(
                    f'Duplicate target filename {new_filename!r} matched in '
                    f'{year_range} archive (member: {rel_path}).')
            seen_targets.add(new_filepath)
            staged_moves.append((item_path, new_filepath))

    return staged_moves


def _stage_and_commit_files(staged_moves: list[tuple[str, str]],
                            output_dir: str, year_range: str) -> list[str]:
    """Moves matched raw files into output_dir atomically and prunes stale files."""
    staged_tmps = []
    committed = []
    try:
        for src_path, dst_path in staged_moves:
            tmp_dst = f'{dst_path}.tmp'
            logging.info(f"Staging raw file '{src_path}' to '{dst_path}'")
            shutil.move(src_path, tmp_dst)
            staged_tmps.append((tmp_dst, dst_path))

        for tmp_dst, dst_path in staged_tmps:
            os.replace(tmp_dst, dst_path)
            committed.append(dst_path)
    except Exception:
        for tmp_dst, _ in staged_tmps:
            if os.path.exists(tmp_dst):
                os.remove(tmp_dst)
        for dst_path in committed:
            if os.path.exists(dst_path):
                os.remove(dst_path)
        raise

    committed_set = set(committed)
    for existing in glob.glob(os.path.join(output_dir, f'crdc_{year_range}_*')):
        if (existing not in committed_set and
                os.path.splitext(existing)[1].lower() in _VALID_EXTENSIONS):
            os.remove(existing)
    return committed


def _preflight_archive_url(url: str, year_range: str,
                           session: requests.Session) -> int | None:
    """Checks archive availability via HEAD to log status and reject soft 404s."""
    try:
        response = session.head(url,
                                allow_redirects=True,
                                timeout=_HEAD_TIMEOUT_SECONDS)
    except requests.RequestException as exc:
        log_util.log_struct(
            'WARNING',
            'CRDC archive HEAD check failed; proceeding to GET with retries.',
            {
                'year_range': year_range,
                'url': url,
                'method': 'HEAD',
                'error': str(exc),
            },
        )
        return None

    status_code = response.status_code
    content_type = response.headers.get('Content-Type', '').lower()
    log_util.log_struct(
        'INFO',
        'CRDC archive HEAD check completed.',
        {
            'year_range': year_range,
            'url': url,
            'method': 'HEAD',
            'status_code': status_code,
            'content_type': content_type,
        },
    )
    if status_code == 200 and 'text/html' in content_type:
        raise RuntimeError(
            f'Soft 404 detected for CRDC {year_range} archive at {url}: '
            f'HTTP {status_code} returned Content-Type {content_type!r}.')
    if status_code in _PERMANENT_HTTP_ERRORS:
        raise RuntimeError(f'CRDC {year_range} archive unavailable at {url} '
                           f'(HTTP {status_code}).')
    return status_code


def download_crdc_files(output_dir: str = _OUTPUT_DIRECTORY,
                        survey_years: tuple[int, ...] = _SURVEY_YEARS,
                        session: requests.Session | None = None) -> list[str]:
    """Downloads and extracts fresh raw CRDC school finance files."""
    os.makedirs(output_dir, exist_ok=True)
    logging.info(f"Base output directory '{output_dir}' ensured to exist.")

    owns_session = session is None
    active_session = requests.Session() if owns_session else session

    try:
        for year in survey_years:
            year_range = _format_year_range(year)
            expected_count = _EXPECTED_FILE_COUNT_BY_YEAR.get(year, 1)
            url = _BASE_URL.format(year_range=year_range)

            head_status = _preflight_archive_url(url, year_range,
                                                 active_session)

            temp_output_dir = tempfile.mkdtemp(prefix=f'temp_{year_range}_',
                                               dir=output_dir)
            try:
                log_util.log_struct(
                    'INFO',
                    'Starting CRDC archive download.',
                    {
                        'year_range': year_range,
                        'url': url,
                        'method': 'GET',
                        'head_status_code': head_status,
                    },
                )
                success = download_file(url=url,
                                        output_folder=temp_output_dir,
                                        unzip=True,
                                        session=active_session)
                if not success:
                    log_util.log_struct(
                        'ERROR',
                        'CRDC archive download failed.',
                        {
                            'year_range': year_range,
                            'url': url,
                            'method': 'GET',
                            'status': 'failed',
                        },
                    )
                    raise RuntimeError(
                        f'Failed to download or extract CRDC archive for '
                        f'{year_range} from {url}.')

                staged_moves = _collect_target_files(temp_output_dir, year,
                                                     year_range, output_dir)
                if len(staged_moves) < expected_count:
                    raise RuntimeError(
                        f'Expected at least {expected_count} school finance '
                        f'file(s) for {year_range}, found {len(staged_moves)}.')

                committed = _stage_and_commit_files(staged_moves, output_dir,
                                                    year_range)
                log_util.log_struct(
                    'INFO',
                    'CRDC archive download and extraction succeeded.',
                    {
                        'year_range': year_range,
                        'url': url,
                        'method': 'GET',
                        'head_status_code': head_status,
                        'status_code': 200,
                        'status': 'success',
                        'files_extracted': len(committed),
                    },
                )
            finally:
                logging.info(f'Removing temporary directory: {temp_output_dir}')
                shutil.rmtree(temp_output_dir, ignore_errors=True)
    finally:
        if owns_session:
            active_session.close()

    downloaded_files = sorted(
        glob.glob(os.path.join(output_dir, 'crdc_*.csv')) +
        glob.glob(os.path.join(output_dir, 'crdc_*.xlsx')))
    expected_total = sum(
        _EXPECTED_FILE_COUNT_BY_YEAR.get(year, 1) for year in survey_years)
    if len(downloaded_files) < expected_total:
        raise RuntimeError(
            f'Expected at least {expected_total} CRDC school finance files in '
            f'{output_dir}, found {len(downloaded_files)}.')

    log_util.log_struct(
        'INFO',
        'CRDC school finance download finished.',
        {
            'output_dir': output_dir,
            'total_files': len(downloaded_files),
        },
    )
    return downloaded_files


def main(argv):
    """Main entry point for downloading CRDC school finance files."""
    if len(argv) > 1:
        raise app.UsageError('Too many command-line arguments.')
    log_util.configure_logging(enable_cloud_logging=log_util.running_on_cloud())
    logging.set_verbosity(logging.INFO)
    download_crdc_files()


if __name__ == '__main__':
    app.run(main)
