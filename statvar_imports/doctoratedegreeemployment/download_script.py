# Copyright 2025 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Downloads raw NCSES WMPD Doctorate Degree Employment Excel tables.

Downloads the two frozen historical Women, Minorities, and Persons with
Disabilities in Science and Engineering (WMPD) Excel workbooks:
  - 2017 (WMPD 2019, Table 9-26):
    https://ncses.nsf.gov/pubs/nsf19304/assets/data/tables/wmpd19-sr-tab09-026.xlsx
  - 2019 (WMPD 2021, Table 9-29):
    https://ncses.nsf.gov/pubs/nsf21321/assets/data-tables/tables/nsf21321-tab009-029.xlsx

Hardcoded URLs are intentional because the WMPD series was discontinued after
the 2021 edition (2019 data) and this import is being refreshed to its final
2019 release. Raw .xlsx files are preserved untouched in source_files/ for
direct ingestion by stat_var_processor.py.
"""

import os
import sys

from absl import app
from absl import logging
import openpyxl

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, '..', '..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from util.download_util import download_file_from_url
from util.log_util import configure_logging

_XLSX_MAGIC = b'PK\x03\x04'
_OLE2_MAGIC = b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1'

SOURCE_TABLES = (
    {
        'year': 2017,
        'expected_table_label': 'Table 9-26',
        'url': 'https://ncses.nsf.gov/pubs/nsf19304/assets/data/tables/'
               'wmpd19-sr-tab09-026.xlsx',
        'filename': 'wmpd19-sr-tab09-026.xlsx',
    },
    {
        'year': 2019,
        'expected_table_label': 'Table 9-29',
        'url': 'https://ncses.nsf.gov/pubs/nsf21321/assets/data-tables/tables/'
               'nsf21321-tab009-029.xlsx',
        'filename': 'nsf21321-tab009-029.xlsx',
    },
)


def validate_xlsx_workbook(file_path: str, expected_table_label: str,
                           expected_year: int) -> None:
    """Validates that a downloaded file is a genuine .xlsx matching table/year.

    Args:
        file_path: Local path to the downloaded Excel file.
        expected_table_label: Expected cell A1 table identifier (e.g.
            'Table 9-26').
        expected_year: Expected four-digit data year in row 2.

    Raises:
        ValueError: If the file is legacy .xls or does not match expected
            table metadata.
        RuntimeError: If the file is not a valid PKZIP-based .xlsx archive.
    """
    with open(file_path, 'rb') as fp:
        magic = fp.read(8)
        if magic.startswith(_OLE2_MAGIC):
            raise ValueError(
                f"Legacy .xls format is not supported by openpyxl: '{file_path}'."
            )
        if not magic.startswith(_XLSX_MAGIC):
            raise RuntimeError(
                f"Downloaded file '{file_path}' is not a valid .xlsx archive "
                f"(magic={magic[:4]!r}).")
        fp.seek(0)
        wb = openpyxl.load_workbook(fp, read_only=True, data_only=True)
        try:
            ws = wb.active
            rows = []
            for idx, row in enumerate(ws.iter_rows(values_only=True)):
                rows.append(row)
                if idx >= 2:
                    break
        finally:
            wb.close()

    if len(rows) < 2:
        raise ValueError(
            f"Workbook '{file_path}' has fewer than 2 rows; expected "
            f"'{expected_table_label}' metadata.")

    table_cell = str((rows[0][0] if rows[0] else '') or '').strip()
    title_cell = str((rows[1][0] if rows[1] else '') or '').strip()
    if table_cell != expected_table_label:
        raise ValueError(f"Unexpected table label in '{file_path}': expected "
                         f"'{expected_table_label}', got '{table_cell}'.")
    if (str(expected_year) not in title_cell or
            'doctorate holders' not in title_cell.lower()):
        raise ValueError(
            f"Unexpected table title in '{file_path}' for year {expected_year}: "
            f"{title_cell!r}.")


def download_raw_xlsx(url: str,
                      dest_path: str,
                      expected_table_label: str,
                      expected_year: int,
                      retries: int = 3,
                      retry_secs: int = 5) -> str:
    """Downloads, validates, and atomically publishes a raw .xlsx file.

    Args:
        url: Remote HTTPS URL for the .xlsx workbook.
        dest_path: Final local path inside source_files/.
        expected_table_label: Expected table label in cell A1.
        expected_year: Expected four-digit data year in cell A2.
        retries: Maximum HTTP retry attempts.
        retry_secs: Delay in seconds between HTTP retries.

    Returns:
        The final published local file path.

    Raises:
        RuntimeError: If the download fails or produces a non-XLSX payload.
        ValueError: If the workbook fails table/year validation.
    """
    os.makedirs(os.path.dirname(os.path.abspath(dest_path)), exist_ok=True)
    stem, ext = os.path.splitext(dest_path)
    tmp_path = f'{stem}.tmp{ext}'
    try:
        logging.info('Downloading XLSX (GET) %s -> %s', url, dest_path)
        result = download_file_from_url(url=url,
                                        output_file=tmp_path,
                                        overwrite=True,
                                        retries=retries,
                                        retry_secs=retry_secs)
        if not result or not os.path.exists(tmp_path):
            raise RuntimeError(f"Failed to download '{url}' to '{dest_path}'.")
        validate_xlsx_workbook(tmp_path, expected_table_label, expected_year)
        os.replace(tmp_path, dest_path)
        logging.info('Validated and saved %s (%s, year=%d)', dest_path,
                     expected_table_label, expected_year)
        return dest_path
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise


def run(source_dir: str) -> list[str]:
    """Downloads all configured WMPD Excel files into source_dir."""
    os.makedirs(source_dir, exist_ok=True)
    downloaded_paths = []
    for spec in SOURCE_TABLES:
        dest_path = os.path.join(source_dir, spec['filename'])
        published = download_raw_xlsx(
            url=spec['url'],
            dest_path=dest_path,
            expected_table_label=spec['expected_table_label'],
            expected_year=spec['year'],
        )
        downloaded_paths.append(published)
    return downloaded_paths


def main(_argv) -> None:
    configure_logging(enable_cloud_logging=True)
    source_dir = os.path.join(_SCRIPT_DIR, 'source_files')
    downloaded = run(source_dir=source_dir)
    logging.info('Completed download of %d files: %s', len(downloaded),
                 downloaded)


if __name__ == '__main__':
    app.run(main)
