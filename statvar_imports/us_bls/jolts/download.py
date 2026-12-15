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
"""Downloads raw BLS JOLTS TSV files into the import run folder."""

import os
import sys
import tempfile

from absl import app
from absl import flags
from absl import logging

_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_MODULE_DIR, '..', '..', '..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from util import download_util

_FLAGS = flags.FLAGS

_HEADERS = {'User-Agent': 'support@datacommons.org'}

_DOWNLOAD_FILES = (
    ('https://download.bls.gov/pub/time.series/jt/jt.series',
     'jolts_input_jt_series.csv'),
    ('https://download.bls.gov/pub/time.series/jt/jt.data.2.JobOpenings',
     'jolts_input_jt_job_openings.csv'),
    ('https://download.bls.gov/pub/time.series/jt/jt.data.3.Hires',
     'jolts_input_jt_job_hires.csv'),
    ('https://download.bls.gov/pub/time.series/jt/jt.data.4.TotalSeparations',
     'jolts_input_jt_total_separations.csv'),
    ('https://download.bls.gov/pub/time.series/jt/jt.data.5.Quits',
     'jolts_input_jt_total_quits.csv'),
    ('https://download.bls.gov/pub/time.series/jt/jt.data.6.LayoffsDischarges',
     'jolts_input_jt_total_layoffs.csv'),
    ('https://download.bls.gov/pub/time.series/jt/jt.data.7.OtherSeparations',
     'jolts_input_jt_total_other_separations.csv'),
)


def _define_flags() -> None:
    """Defines command-line flags for the downloader."""
    flags.DEFINE_string(
        'output_folder',
        os.path.join(_MODULE_DIR, 'artifacts', 'BLS_JOLTS', 'input_files'),
        'Folder where downloaded JOLTS source files are written.',
    )


def download_file(
    url: str,
    output_path: str,
    timeout: int = 60,
    retries: int = 5,
    retry_secs: int = 5,
) -> None:
    """Downloads one BLS JOLTS file with required User-Agent header."""
    logging.info('Requesting GET %s (timeout=%ss, retries=%s)', url, timeout,
                 retries)
    content = download_util.request_url(
        url=url,
        headers=_HEADERS,
        method='GET',
        output='bytes',
        timeout=timeout,
        retries=retries,
        retry_secs=retry_secs,
    )
    if content is None or len(content) == 0:
        raise RuntimeError(
            f'Failed to download {url} (GET): empty or error response')

    parent_dir = os.path.dirname(os.path.abspath(output_path))
    os.makedirs(parent_dir, exist_ok=True)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(mode='wb',
                                         dir=parent_dir,
                                         prefix='.tmp_',
                                         delete=False) as tmp_file:
            tmp_path = tmp_file.name
            tmp_file.write(content)
        os.replace(tmp_path, output_path)
        tmp_path = None
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.remove(tmp_path)

    logging.info('Downloaded GET %s (%d bytes) -> %s', url, len(content),
                 output_path)


def download_all(output_folder: str) -> list[str]:
    """Downloads all BLS JOLTS raw files into output_folder."""
    os.makedirs(output_folder, exist_ok=True)
    written = []
    for url, file_name in _DOWNLOAD_FILES:
        output_path = os.path.join(output_folder, file_name)
        download_file(url, output_path)
        written.append(output_path)
    return written


def main(argv) -> None:
    del argv
    download_all(_FLAGS.output_folder)


if __name__ == '__main__':
    _define_flags()
    app.run(main)
