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
"""Downloads the Eurostat regional employment by sector TSV dataset."""

import os
import sys
import tempfile

from absl import app
from absl import flags

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, '..', '..', '..', '..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from util import download_util
from util import log_util
from util import redaction

# Keep the direct Eurostat SDMX TSV URL instead of switching to sdmx_cli.py so
# the downloaded TSV schema and formatting remain identical to the production
# baseline consumed by StatVar Processor.
_DEFAULT_URL = ('https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/data/'
                'nama_10r_3empers/?format=TSV&compressed=true')
_DEFAULT_OUTPUT_DIR = (
    'artifacts/EurostatData_Employment_Per_Sector/input_files')
_ARCHIVE_FILENAME = 'nama_10r_3empers.tsv.gz'
_EXPECTED_HEADER_PREFIX = 'freq,unit,wstatus,nace_r2,geo'
_DEFAULT_TIMEOUT_SECS = 60
_DEFAULT_RETRIES = 3


def _define_flags() -> None:
    flags.DEFINE_string(
        'url',
        _DEFAULT_URL,
        'Eurostat SDMX compressed TSV URL to download.',
    )
    flags.DEFINE_string(
        'output_dir',
        _DEFAULT_OUTPUT_DIR,
        'Directory (absolute or relative to this script) for downloaded files.',
    )
    flags.DEFINE_integer(
        'timeout_secs',
        _DEFAULT_TIMEOUT_SECS,
        'HTTP request timeout in seconds.',
    )
    flags.DEFINE_integer(
        'retries',
        _DEFAULT_RETRIES,
        'Number of download retry attempts.',
    )


def resolve_output_dir(output_dir: str) -> str:
    """Resolves output_dir relative to this script when not absolute."""
    if os.path.isabs(output_dir):
        return output_dir
    return os.path.abspath(os.path.join(_SCRIPT_DIR, output_dir))


def _validate_extracted_tsv(tsv_path: str, url: str) -> None:
    """Validates that the extracted TSV has the expected header and data."""
    with open(tsv_path, 'r', encoding='utf-8', errors='replace') as fp:
        header = fp.readline().strip()
        first_data_row = ''
        for line in fp:
            stripped = line.strip()
            if stripped:
                first_data_row = stripped
                break

    safe_url = redaction.redact_url(url)
    if '\t' not in header or not header.startswith(_EXPECTED_HEADER_PREFIX):
        preview = redaction.redact_text(header[:160])
        raise RuntimeError(
            f'Unexpected TSV header in {tsv_path} (source: {safe_url}); '
            f'expected tab-delimited "{_EXPECTED_HEADER_PREFIX}...", '
            f'got: {preview!r}')

    if not first_data_row:
        raise RuntimeError(
            f'Downloaded TSV at {tsv_path} (source: {safe_url}) contains a '
            'header but no data rows.')


def download_data(
    output_dir: str,
    url: str = _DEFAULT_URL,
    timeout_secs: int = _DEFAULT_TIMEOUT_SECS,
    retries: int = _DEFAULT_RETRIES,
) -> str:
    """Downloads the compressed Eurostat TSV and extracts it atomically.

    Args:
      output_dir: Destination directory (absolute or relative to this script).
      url: Eurostat SDMX compressed TSV URL.
      timeout_secs: HTTP timeout in seconds per attempt.
      retries: Number of download attempts.

    Returns:
      Path to the extracted TSV file.

    Raises:
      RuntimeError: If the download fails or produces invalid/empty files.
    """
    resolved_dir = resolve_output_dir(output_dir)
    os.makedirs(resolved_dir, exist_ok=True)
    final_archive_path = os.path.join(resolved_dir, _ARCHIVE_FILENAME)
    final_tsv_path = os.path.splitext(final_archive_path)[0]

    log_util.log_struct(
        'INFO',
        'Starting Eurostat employment-per-sector download.',
        {
            'url': url,
            'method': 'GET',
            'archive_path': final_archive_path,
        },
    )

    with tempfile.TemporaryDirectory(dir=resolved_dir,
                                     prefix='.download_') as tmp_dir:
        staged_archive_path = os.path.join(tmp_dir, _ARCHIVE_FILENAME)
        staged_tsv_path = download_util.download_file_from_url(
            url=url,
            output_file=staged_archive_path,
            timeout=timeout_secs,
            retries=retries,
            overwrite=True,
        )

        safe_url = redaction.redact_url(url)
        if not staged_tsv_path:
            log_util.log_struct(
                'ERROR',
                'Eurostat download failed.',
                {
                    'url': url,
                    'method': 'GET',
                    'archive_path': final_archive_path,
                    'status': 'failed',
                },
            )
            raise RuntimeError(
                f'Failed to download Eurostat dataset from {safe_url} to '
                f'{final_archive_path}.')

        for label, path in (
            ('archive', staged_archive_path),
            ('extracted TSV', staged_tsv_path),
        ):
            if not os.path.isfile(path) or os.path.getsize(path) == 0:
                raise RuntimeError(
                    f'Downloaded {label} is missing or empty at {path} '
                    f'(source: {safe_url}).')

        _validate_extracted_tsv(staged_tsv_path, url)

        os.replace(staged_archive_path, final_archive_path)
        os.replace(staged_tsv_path, final_tsv_path)

    log_util.log_struct(
        'INFO',
        'Completed Eurostat employment-per-sector download.',
        {
            'url': url,
            'method': 'GET',
            'status': 'success',
            'archive_bytes': os.path.getsize(final_archive_path),
            'extracted_bytes': os.path.getsize(final_tsv_path),
            'extracted_path': final_tsv_path,
        },
    )
    return final_tsv_path


def main(argv) -> None:
    del argv
    log_util.configure_logging(enable_cloud_logging=True)
    download_data(
        output_dir=flags.FLAGS.output_dir,
        url=flags.FLAGS.url,
        timeout_secs=flags.FLAGS.timeout_secs,
        retries=flags.FLAGS.retries,
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
