# Copyright 2025 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#        https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Downloads FBI Hate Crime Statistics annual publication Excel tables."""

import datetime
import os
import re
import shutil
import time
from typing import Optional
import urllib.parse
import zipfile

from absl import app
from absl import flags
from absl import logging
import requests

_SCRIPT_PATH = os.path.dirname(os.path.abspath(__file__))
_API_TIMEOUT_SECONDS = 60
_DOWNLOAD_TIMEOUT_SECONDS = 120
_MAX_RETRIES = 3
_RETRY_BACKOFF_SECONDS = 2
_RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}
_EXPECTED_TABLE_NUMS = frozenset(range(1, 15))


def _define_flags() -> None:
    """Defines command-line flags for this script."""
    flags.DEFINE_integer('start_year', 2020,
                         'First publication year to download.')
    flags.DEFINE_integer(
        'end_year', 0,
        'Last publication year to download (defaults to current year when 0).')
    flags.DEFINE_string(
        'output_dir', os.path.join(_SCRIPT_PATH, 'hate_crime_publication_data'),
        'Base directory to store downloaded publication tables.')


_FLAGS = flags.FLAGS


def _redact_url(url: str) -> str:
    """Strips query parameters from signed URLs before logging."""
    parsed = urllib.parse.urlsplit(url)
    if parsed.query and ('signature' in parsed.query.lower() or
                         'x-amz-' in parsed.query.lower()):
        return urllib.parse.urlunsplit(
            (parsed.scheme, parsed.netloc, parsed.path, '<redacted>', ''))
    return url


def _request_with_retry(session: requests.Session,
                        url: str,
                        timeout: int,
                        stream: bool = False) -> requests.Response:
    """Issues a GET request with bounded retries and structured logging."""
    log_url = _redact_url(url)
    last_exc = None
    for attempt in range(1, _MAX_RETRIES + 1):
        try:
            response = session.get(url, timeout=timeout, stream=stream)
        except requests.exceptions.RequestException as exc:
            last_exc = exc
            logging.warning('GET %s failed on attempt %d/%d: %s', log_url,
                            attempt, _MAX_RETRIES, exc)
            if attempt < _MAX_RETRIES:
                time.sleep(_RETRY_BACKOFF_SECONDS * attempt)
            continue

        logging.info('GET %s -> HTTP %d (attempt %d/%d)', log_url,
                     response.status_code, attempt, _MAX_RETRIES)
        if response.status_code in _RETRYABLE_STATUS_CODES:
            try:
                response.raise_for_status()
            except requests.exceptions.HTTPError as exc:
                last_exc = exc
                logging.warning('GET %s failed on attempt %d/%d: %s', log_url,
                                attempt, _MAX_RETRIES, exc)
            finally:
                response.close()
            if attempt < _MAX_RETRIES:
                time.sleep(_RETRY_BACKOFF_SECONDS * attempt)
            continue

        if response.status_code >= 400:
            try:
                response.raise_for_status()
            finally:
                response.close()
        return response
    raise RuntimeError(
        f'Failed to download {log_url} after {_MAX_RETRIES} attempts'
    ) from last_exc


def download_zip_file(extracted_zip_url: str,
                      output_folder: str,
                      session: requests.Session = None) -> str:
    """Downloads a ZIP file from the URL to the specified output folder.

    Args:
        extracted_zip_url: The direct URL of the ZIP file.
        output_folder: The local directory where the ZIP file will be stored.
        session: Optional requests.Session to reuse HTTP connections.

    Returns:
        The full path to the downloaded ZIP file.
    """
    if '?' in extracted_zip_url:
        zip_filename = os.path.basename(extracted_zip_url.split('?')[0])
    else:
        zip_filename = os.path.basename(extracted_zip_url)

    os.makedirs(output_folder, exist_ok=True)
    download_path = os.path.join(output_folder, zip_filename)
    tmp_path = f'{download_path}.part'

    own_session = session is None
    if own_session:
        session = requests.Session()
    try:
        with _request_with_retry(session,
                                 extracted_zip_url,
                                 timeout=_DOWNLOAD_TIMEOUT_SECONDS,
                                 stream=True) as r:
            with open(tmp_path, 'wb') as f:
                for chunk in r.iter_content(chunk_size=1024 * 1024):
                    if chunk:
                        f.write(chunk)
        os.replace(tmp_path, download_path)
        logging.info('Successfully downloaded: %s', zip_filename)
        return download_path
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        if os.path.exists(download_path):
            os.remove(download_path)
        raise
    finally:
        if own_session:
            session.close()


def _extract_target_table_num(member_path: str,
                              extracted_year: str) -> Optional[int]:
    """Returns table number (1-14) if ZIP member is a national table, else None."""
    # Normalize slashes and ignore macOS metadata or State Cuts subdirectories.
    norm_path = member_path.replace('\\', '/')
    if norm_path.endswith('/'):
        return None
    parts = [p for p in norm_path.split('/') if p]
    if not parts:
        return None
    dir_parts = [p.lower() for p in parts[:-1]]
    if any('state cuts' in d or '__macosx' in d for d in dir_parts):
        return None

    basename = parts[-1]
    if basename.startswith('._'):
        return None
    table_year_pattern = re.compile(
        rf'^(?:Hate_Crime_)?Table_(\d+)_.*?{re.escape(str(extracted_year))}\.xlsx?$',
        re.IGNORECASE,
    )
    match = table_year_pattern.match(basename)
    if not match:
        return None
    table_num = int(match.group(1))
    if table_num not in _EXPECTED_TABLE_NUMS:
        return None
    return table_num


def _is_target_table_member(member_path: str, extracted_year: str) -> bool:
    """Returns True if a ZIP member is a national publication Table 1-14 file."""
    return _extract_target_table_num(member_path, extracted_year) is not None


def process_zip_file(download_path: str, output_folder: str,
                     extracted_year: str) -> int:
    """Unzips the downloaded ZIP file and keeps national Tables 1-14 Excel files.

    Args:
        download_path: The full path to the downloaded ZIP file.
        output_folder: The local directory where table files will be stored.
        extracted_year: The year used for file filtering.

    Returns:
        The number of matching table files extracted.

    Raises:
        FileNotFoundError: If ``download_path`` does not exist.
        ValueError: If any of Tables 1-14 is missing from the archive.
    """
    if not download_path or not os.path.exists(download_path):
        raise FileNotFoundError(
            f'Cannot process ZIP: {download_path} does not exist.')

    logging.info('Unzipping %s to %s', download_path, output_folder)
    temp_extract_folder = os.path.join(output_folder, 'temp_zip_extract')
    extracted_count = 0
    extracted_tables = set()
    try:
        if os.path.exists(temp_extract_folder):
            shutil.rmtree(temp_extract_folder)
        os.makedirs(temp_extract_folder, exist_ok=True)

        with zipfile.ZipFile(download_path, 'r') as zip_ref:
            for member in zip_ref.namelist():
                table_num = _extract_target_table_num(member, extracted_year)
                if table_num is None:
                    continue
                basename = os.path.basename(member.replace('\\', '/'))
                tmp_target = os.path.join(temp_extract_folder, basename)
                with zip_ref.open(member) as src, open(tmp_target, 'wb') as dst:
                    shutil.copyfileobj(src, dst)
                target_file_path = os.path.join(output_folder, basename)
                os.replace(tmp_target, target_file_path)
                logging.info('Extracted matching file: %s to %s', basename,
                             output_folder)
                extracted_count += 1
                extracted_tables.add(table_num)

        missing_tables = sorted(_EXPECTED_TABLE_NUMS - extracted_tables)
        if missing_tables:
            raise ValueError(
                f'Missing FBI Hate Crime publication table(s) {missing_tables} '
                f'for year {extracted_year} in '
                f'{os.path.basename(download_path)} '
                f'(found tables {sorted(extracted_tables)}).')
        return extracted_count
    finally:
        if os.path.exists(temp_extract_folder):
            shutil.rmtree(temp_extract_folder)
        if os.path.exists(download_path):
            os.remove(download_path)


def main(argv):
    del argv
    start_year = _FLAGS.start_year
    end_year = _FLAGS.end_year or datetime.datetime.now().year
    base_output_dir = _FLAGS.output_dir

    os.makedirs(base_output_dir, exist_ok=True)
    logging.info('Ensured base output directory exists: %s', base_output_dir)

    years_downloaded = 0
    with requests.Session() as session:
        for year in range(start_year, end_year + 1):
            api_url = (
                'https://cde.ucr.cjis.gov/LATEST/s3/signedurl?'
                f'key=additional-datasets/hate-crime/hate_crime_{year}.zip')
            output_folder_for_year = os.path.join(
                base_output_dir, f'hate_crime_publication_{year}_data')

            logging.info('Processing dataset for year %d from %s', year,
                         api_url)
            api_response = _request_with_retry(session,
                                               api_url,
                                               timeout=_API_TIMEOUT_SECONDS)
            data_dict_from_api = api_response.json()
            if not data_dict_from_api:
                logging.info(
                    'Signed URL response for year %d is empty (not yet '
                    'published). Skipping.', year)
                continue

            extracted_zip_url = list(data_dict_from_api.values())[0]
            download_path = download_zip_file(extracted_zip_url,
                                              output_folder_for_year,
                                              session=session)
            count = process_zip_file(download_path, output_folder_for_year,
                                     str(year))
            logging.info('Extracted %d table files for year %d', count, year)
            years_downloaded += 1

    if years_downloaded == 0:
        raise RuntimeError(
            f'No FBI Hate Crime publication years were downloaded for '
            f'{start_year}-{end_year}.')


if __name__ == '__main__':
    _define_flags()
    app.run(main)
