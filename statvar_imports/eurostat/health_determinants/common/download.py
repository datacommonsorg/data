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
"""Downloads and decompresses Eurostat EHIS Health Determinants SDMX-CSV files."""

import gzip
import os
import sys
import urllib.request

from absl import app
from absl import flags
from absl import logging

_COMMON_DIR = os.path.dirname(os.path.abspath(__file__))
_IMPORT_DIR = os.path.dirname(_COMMON_DIR)
_REPO_ROOT = os.path.abspath(os.path.join(_IMPORT_DIR, '..', '..', '..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

# pylint: disable=wrong-import-position
from statvar_imports.eurostat.health_determinants.common import import_download_details

# pylint: enable=wrong-import-position

_FLAGS = flags.FLAGS
_DEFAULT_TIMEOUT_SECS = 120


def _define_flags() -> None:
    """Defines CLI flags for standalone Stage 1 download execution."""
    flags.DEFINE_string(
        'import_name',
        '',
        'Dataset group key from import_download_details.download_details '
        '(e.g., alcohol_consumption, bmi, fruits_vegetables, '
        'physical_activity, social_environment, tobacco_consumption).',
    )
    flags.DEFINE_string(
        'output_folder',
        '',
        'Output folder for downloaded SDMX-CSV files (relative paths resolve '
        'against the eurostat/health_determinants import directory).',
    )


def _output_filename(download_file_url: str) -> str:
    """Extracts the dataset code from a Eurostat SDMX 2.1 URL and adds .csv."""
    base_name = download_file_url.split('/')[-1].split('?')[0]
    if not base_name:
        raise ValueError(
            f'Unable to determine output filename from URL: {download_file_url}'
        )
    if 'SDMX-CSV' in download_file_url and not base_name.endswith('.csv'):
        return f'{base_name}.csv'
    return base_name


def download_gz_file(
    download_file_url: str,
    download_path: str,
    timeout: int = _DEFAULT_TIMEOUT_SECS,
) -> str:
    """Downloads a gzipped Eurostat dataset and writes the decompressed file.

    Args:
        download_file_url: Full Eurostat SDMX 2.1 download URL.
        download_path: Local directory where the extracted file is written.
        timeout: Socket timeout in seconds for the HTTP request.

    Returns:
        Full path of the written decompressed file.
    """
    os.makedirs(download_path, exist_ok=True)
    file_name = _output_filename(download_file_url)
    output_file = os.path.join(download_path, file_name)

    with urllib.request.urlopen(download_file_url, timeout=timeout) as response:
        status = getattr(response, 'status', 200)
        if status != 200:
            raise RuntimeError(f'HTTP {status} downloading {download_file_url}')
        with gzip.GzipFile(fileobj=response) as uncompressed:
            file_content = uncompressed.read()

    if not file_content:
        raise RuntimeError(f'Empty response body from {download_file_url}')

    with open(output_file, 'wb') as f:
        f.write(file_content)

    logging.info(
        'GET %s -> HTTP %s (%d bytes written to %s)',
        download_file_url,
        status,
        len(file_content),
        output_file,
    )
    return output_file


def download_files(download_files_url: list, download_path: str) -> list:
    """Downloads all URLs in download_files_url into download_path."""
    written_files = []
    for download_file_url in download_files_url:
        try:
            written_files.append(
                download_gz_file(download_file_url, download_path))
        except Exception as exc:
            raise RuntimeError(
                f'Download failed for URL {download_file_url} -> '
                f'{download_path}: {exc}') from exc
    return written_files


def build_urls_for_import(import_key: str) -> list:
    """Builds the ordered list of Eurostat download URLs for import_key."""
    details = import_download_details.download_details.get(import_key)
    if not details:
        valid_keys = ', '.join(
            sorted(import_download_details.download_details.keys()))
        raise ValueError(
            f'Unknown import_name {import_key!r}. Valid keys: {valid_keys}')
    base_url = details['input_url']
    extension = details['file_extension']
    return [f'{base_url}{code}{extension}' for code in details['filenames']]


def resolve_output_folder(output_folder: str) -> str:
    """Resolves relative output folders against the import directory."""
    if not output_folder:
        raise ValueError('--output_folder must be non-empty.')
    if os.path.isabs(output_folder):
        return output_folder
    return os.path.join(_IMPORT_DIR, output_folder)


def main(argv) -> None:
    del argv
    urls = build_urls_for_import(_FLAGS.import_name)
    output_dir = resolve_output_folder(_FLAGS.output_folder)
    logging.info(
        'Downloading %d Eurostat files for %s into %s',
        len(urls),
        _FLAGS.import_name,
        output_dir,
    )
    download_files(urls, output_dir)


if __name__ == '__main__':
    _define_flags()
    app.run(main)
