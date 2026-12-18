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
"""Downloads raw NYC DOE historical archives and live NYCPS InfoHub workbooks.

Preserves all unmodified upstream files in raw_source_files/ and metadata/, and
stages extracted borough/school files in source_folder/ for preprocess.py.
"""

import json
import logging
import os
import shutil
import sys
import tempfile
from urllib.parse import parse_qs
from urllib.parse import urlparse
import zipfile

import requests

_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_MODULE_DIR, '../../../'))
sys.path.append(os.path.join(_REPO_ROOT, 'util'))
import file_util
import log_util

if _REPO_ROOT not in sys.path:
    sys.path.insert(1, _REPO_ROOT)

from util.download_util_script import download_file

_EXTRACT_KEYWORDS = ('boro', 'borough', 'school')


def setup_logging():
    """Configures structured Cloud Logging on Cloud Batch, basic locally."""
    if log_util.running_on_cloud():
        log_util.configure_logging(enable_cloud_logging=True)
    else:
        logging.basicConfig(level=logging.INFO,
                            format='%(asctime)s - %(levelname)s - %(message)s',
                            datefmt='%Y-%m-%d %H:%M:%S')


def clean_directory(directory_path):
    """Deletes all files and subdirectories within a given directory."""
    if not os.path.isdir(directory_path):
        logging.warning('Directory not found, skipping cleanup: %s',
                        directory_path)
        return
    logging.info('Cleaning directory: %s', directory_path)
    for item_name in os.listdir(directory_path):
        item_path = os.path.join(directory_path, item_name)
        if os.path.isfile(item_path) or os.path.islink(item_path):
            os.unlink(item_path)
        elif os.path.isdir(item_path):
            shutil.rmtree(item_path)


def create_directories(dirs):
    """Creates a list of directories if they don't exist."""
    for directory in dirs:
        os.makedirs(directory, exist_ok=True)
        logging.info('Ensured directory exists: %s', directory)


def load_config(config_path):
    """Loads a JSON configuration file."""
    with file_util.FileIO(config_path, 'r') as f:
        return json.load(f)


def _create_http_session():
    """Creates a requests.Session that logs HTTP method, URL, and status."""
    session = requests.Session()

    def _log_response(response, *args, **kwargs):
        del args, kwargs
        url = response.url
        if 'X-Amz-Signature=' in url:
            url = url.split('?', 1)[0] + '?<redacted>'
        log_util.log_struct(
            'INFO',
            f'HTTP {response.request.method} {url} -> status {response.status_code}',
            {
                'event': 'http_response',
                'method': response.request.method,
                'url': url,
                'status_code': response.status_code,
            },
        )

    session.hooks['response'].append(_log_response)
    return session


def _resolve_filename(url, fallback_name):
    """Resolves target filename from ?filename= query parameter or URL path."""
    parsed = urlparse(url)
    query_name = parse_qs(parsed.query).get('filename', [None])[0]
    return query_name or os.path.basename(parsed.path) or fallback_name


def _validate_zip(file_path, url):
    """Validates that file_path is a non-empty ZIP archive."""
    if not zipfile.is_zipfile(file_path):
        raise RuntimeError(
            f"Downloaded ZIP from '{url}' ('{file_path}') is not a valid ZIP "
            f'archive (possible HTML soft 404).')
    with zipfile.ZipFile(file_path, 'r') as zf:
        if not zf.namelist():
            raise RuntimeError(
                f"Downloaded ZIP archive from '{url}' ('{file_path}') is empty."
            )


def _validate_xlsx(file_path, url):
    """Validates that an .xlsx file is a real OOXML workbook (not soft 404)."""
    if not zipfile.is_zipfile(file_path):
        raise RuntimeError(
            f"Downloaded XLSX from '{url}' ('{file_path}') is not a valid "
            f'OOXML/ZIP archive (possible HTML soft 404).')
    with zipfile.ZipFile(file_path, 'r') as zf:
        if 'xl/workbook.xml' not in zf.namelist():
            raise RuntimeError(
                f"Downloaded XLSX from '{url}' ('{file_path}') is missing "
                f'xl/workbook.xml.')


def download_and_organize_zip_files(urls,
                                    output_folder,
                                    raw_folder=None,
                                    session=None):
    """Downloads ZIP archives, saves raw copies, and extracts matching files."""
    if not urls:
        logging.warning('No ZIP URLs configured; skipping ZIP downloads.')
        return

    for url in urls:
        logging.info('Starting ZIP download (GET): %s', url)
        with tempfile.TemporaryDirectory() as temp_dir:
            download_success = download_file(url=url,
                                             output_folder=temp_dir,
                                             unzip=False,
                                             headers=None,
                                             tries=3,
                                             delay=5,
                                             backoff=2,
                                             session=session)
            if not download_success:
                raise RuntimeError(f'Failed to download ZIP from {url}.')

            downloaded_files = os.listdir(temp_dir)
            if not downloaded_files:
                raise RuntimeError(
                    f'Download reported success, but no file found for {url}.')

            downloaded_path = os.path.join(temp_dir, downloaded_files[0])
            _validate_zip(downloaded_path, url)

            raw_name = _resolve_filename(url, downloaded_files[0])
            if raw_folder:
                os.makedirs(raw_folder, exist_ok=True)
                shutil.copy2(downloaded_path,
                             os.path.join(raw_folder, raw_name))

            extract_dir = os.path.join(temp_dir, 'extracted')
            os.makedirs(extract_dir, exist_ok=True)
            with zipfile.ZipFile(downloaded_path, 'r') as zip_ref:
                zip_ref.extractall(extract_dir)

            extracted_count = 0
            for root, _, files in os.walk(extract_dir):
                for filename in files:
                    if any(kw in filename.lower() for kw in _EXTRACT_KEYWORDS):
                        shutil.copy2(os.path.join(root, filename),
                                     os.path.join(output_folder, filename))
                        extracted_count += 1
            if extracted_count == 0:
                raise RuntimeError(
                    f'ZIP archive from {url} contained no files matching '
                    f'{_EXTRACT_KEYWORDS}.')
            log_util.log_struct(
                'INFO',
                f'Extracted {extracted_count} matching file(s) from {raw_name}.',
                {
                    'event': 'zip_extracted',
                    'archive': raw_name,
                    'extracted_count': extracted_count,
                },
            )


def download_files(urls, output_folder, copy_to_folder=None, session=None):
    """Downloads files, validates .xlsx workbooks, and saves raw copies."""
    if not urls:
        logging.warning('No URLs configured; skipping download.')
        return

    os.makedirs(output_folder, exist_ok=True)
    if copy_to_folder:
        os.makedirs(copy_to_folder, exist_ok=True)

    for url in urls:
        logging.info('Starting file download (GET): %s', url)
        with tempfile.TemporaryDirectory() as temp_dir:
            download_success = download_file(url=url,
                                             output_folder=temp_dir,
                                             unzip=False,
                                             headers=None,
                                             tries=3,
                                             delay=5,
                                             backoff=2,
                                             session=session)
            if not download_success:
                raise RuntimeError(f'Failed to download file from {url}.')

            downloaded_files = os.listdir(temp_dir)
            if not downloaded_files:
                raise RuntimeError(
                    f'Download reported success, but no file found for {url}.')

            source_path = os.path.join(temp_dir, downloaded_files[0])
            correct_filename = _resolve_filename(url, downloaded_files[0])
            if correct_filename.lower().endswith('.xlsx'):
                _validate_xlsx(source_path, url)

            dest_path = os.path.join(output_folder, correct_filename)
            shutil.move(source_path, dest_path)
            if copy_to_folder:
                shutil.copy2(dest_path,
                             os.path.join(copy_to_folder, correct_filename))
            log_util.log_struct(
                'INFO',
                f'Saved raw file to {dest_path}',
                {
                    'event': 'file_saved',
                    'filename': correct_filename,
                    'dest_path': dest_path,
                },
            )


def main():
    setup_logging()
    config_file_path = os.path.join(_MODULE_DIR, 'config.json')
    config = load_config(config_file_path)

    raw_files_path = os.path.join(_MODULE_DIR, 'raw_source_files')
    source_files_path = os.path.join(_MODULE_DIR, 'source_folder')
    metadata_path = os.path.join(_MODULE_DIR, 'metadata')
    counters_path = os.path.join(_MODULE_DIR, 'counters')

    create_directories(
        [raw_files_path, source_files_path, metadata_path, counters_path])
    clean_directory(raw_files_path)
    clean_directory(source_files_path)
    clean_directory(metadata_path)
    clean_directory(counters_path)

    with _create_http_session() as session:
        download_and_organize_zip_files(config.get('zip_urls', []),
                                        source_files_path,
                                        raw_folder=raw_files_path,
                                        session=session)
        download_files(config.get('infohub_xlsx_urls', []),
                       raw_files_path,
                       copy_to_folder=source_files_path,
                       session=session)
        download_files(config.get('xlsx_urls', []),
                       metadata_path,
                       session=session)

    log_util.log_struct(
        'INFO',
        'Download script finished.',
        {
            'event': 'download_complete',
            'raw_files_dir': raw_files_path,
            'metadata_dir': metadata_path,
        },
    )


if __name__ == '__main__':
    main()
