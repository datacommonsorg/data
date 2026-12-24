# Copyright 2023 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
'''Generates cleaned CSVs for HUD Income Limits data.

Produces: 
* csv/output_[YEAR].csv

Usage:
python3 process.py
'''
import csv
import datetime
import io
import os
from typing import IO, Iterator
import zipfile

from absl import app
from absl import flags
from absl import logging
import openpyxl
import pandas as pd
import python_calamine
import requests
from retry import retry

FLAGS = flags.FLAGS


def _define_flags() -> None:
    """Defines command-line flags for this script."""
    flags.DEFINE_string('income_output_dir', 'output',
                        'Path to write cleaned CSVs.')
    flags.DEFINE_string('input_files', 'input', 'Path to download input CSVs.')
    flags.DEFINE_string(
        'mode', '', 'Mode: "download", "process", or both (default: both).')


URL_PREFIX = 'https://www.huduser.gov/portal/datasets/il/il'
_XLSX_MAGIC = b'PK\x03\x04'
_XLS_MAGIC = b'\xd0\xcf\x11\xe0'


def get_url(year):
    '''Returns xls url for year.'''
    if year < 2006:
        return ''
    suffix = str(year)[-2:]
    if year >= 2016:
        return f'{URL_PREFIX}{suffix}/Section8-FY{suffix}.xlsx'
    elif year == 2015:
        return f'{URL_PREFIX}15/Section8_Rev.xlsx'
    elif year == 2014:
        return f'{URL_PREFIX}14/Poverty.xls'
    elif year == 2011:
        return f'{URL_PREFIX}11/Section8_v3.xls'
    elif year >= 2009:
        return f'{URL_PREFIX}{suffix}/Section8.xls'
    elif year == 2008:
        return f'{URL_PREFIX}08/Section8_FY08.xls'
    elif year == 2007:
        return f'{URL_PREFIX}07/Section8-rev.xls'
    elif year == 2006:
        return f'{URL_PREFIX}06/Section8FY2006.xls'
    return ''


def _format_response_meta(response: requests.Response) -> str:
    '''Formats HTTP response metadata for diagnostics.'''
    content = response.content
    return (f'status={response.status_code}, '
            f'content_type={response.headers.get("Content-Type")}, '
            f'content_length={response.headers.get("Content-Length")}, '
            f'actual_bytes={len(content)}, '
            f'head={content[:16].hex()}')


def _validate_excel_payload(url: str, response: requests.Response) -> None:
    '''Validates Excel magic bytes and ZIP structure for a downloaded file.'''
    path = url.split('?', 1)[0].lower()
    if path.endswith('.xlsx'):
        expected_magic = _XLSX_MAGIC
    elif path.endswith('.xls'):
        expected_magic = _XLS_MAGIC
    else:
        return
    content = response.content
    is_valid = content.startswith(expected_magic)
    if is_valid and expected_magic == _XLSX_MAGIC:
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as zf:
                is_valid = bool(zf.namelist())
        except zipfile.BadZipFile:
            is_valid = False
    if not is_valid:
        raise ValueError(f'Invalid Excel payload from {url} '
                         f'({_format_response_meta(response)})')


@retry(exceptions=(requests.RequestException, ValueError),
       tries=5,
       delay=5,
       backoff=2)
def download_with_retry(url):
    '''Retries downloading a file up to 5 times with exponential backoff.'''
    logging.info(f"Downloading URL: {url}")
    headers = {
        'User-Agent':
            'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
    }
    response = requests.get(url, headers=headers, timeout=60)
    response.raise_for_status()
    if response.status_code != 200:
        raise ValueError(f'Unexpected HTTP status from {url} '
                         f'({_format_response_meta(response)})')
    _validate_excel_payload(url, response)
    return response


def download_file(url: str, filename: str, input_folder: str):
    '''Download file and save it locally.'''
    try:
        os.makedirs(input_folder, exist_ok=True)
        file_path = os.path.join(input_folder, filename)
        response = download_with_retry(url)
        tmp_path = f'{file_path}.tmp'
        try:
            with open(tmp_path, 'wb') as file:
                file.write(response.content)
            os.replace(tmp_path, file_path)
        except Exception:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            raise
        logging.info(f"Downloaded file: {file_path}")
    except Exception as e:
        msg = f'Failed to download {url}: {e}'
        logging.exception(msg)
        raise RuntimeError(msg) from e


def iter_excel_calamine(file: IO[bytes]) -> Iterator[dict[str, object]]:
    '''Reads Excel file using python_calamine.'''
    workbook = python_calamine.CalamineWorkbook.from_filelike(file)
    rows = iter(workbook.get_sheet_by_index(0).to_python())
    headers = list(map(str, next(rows)))
    for row in rows:
        yield dict(zip(headers, row))


def _strip_xlsx_metadata(file: IO[bytes]) -> io.BytesIO:
    '''Returns an in-memory .xlsx copy without docProps or [trash] entries.'''
    file.seek(0)
    cleaned = io.BytesIO()
    with zipfile.ZipFile(file, 'r') as zin, zipfile.ZipFile(
            cleaned, 'w', compression=zipfile.ZIP_STORED) as zout:
        for name in zin.namelist():
            if name.lower().startswith(('docprops/', '[trash]/')):
                continue
            zout.writestr(name, zin.read(name))
    cleaned.seek(0)
    return cleaned


def _open_xlsx_workbook(file: IO[bytes]) -> openpyxl.Workbook:
    '''Opens an .xlsx workbook, retrying without docProps if properties fail.'''
    try:
        return openpyxl.load_workbook(file, read_only=True, data_only=True)
    except ValueError as e:
        msg = str(e)
        if ('could not read properties' not in msg and
                'could not read custom properties' not in msg):
            raise
        logging.warning(
            'Retrying .xlsx without docProps metadata after error: %s', e)
        return openpyxl.load_workbook(_strip_xlsx_metadata(file),
                                      read_only=True,
                                      data_only=True)


def iter_excel_openpyxl(file: IO[bytes]) -> Iterator[dict[str, object]]:
    '''Reads an .xlsx file using openpyxl.'''
    workbook = _open_xlsx_workbook(file)
    try:
        sheet = workbook.worksheets[0]
        sheet.reset_dimensions()
        rows = (row for row in sheet.iter_rows(values_only=True)
                if not all(cell is None or cell == '' for cell in row))
        headers_row = next(rows, None)
        if headers_row is None:
            return
        headers = [
            str(cell) if cell is not None else '' for cell in headers_row
        ]
        for row in rows:
            yield dict(
                zip(headers, ('' if cell is None else cell for cell in row)))
    finally:
        workbook.close()


def iter_excel(file: IO[bytes]) -> Iterator[dict[str, object]]:
    '''Reads an Excel file using openpyxl for .xlsx and calamine for .xls.'''
    header = file.read(4)
    file.seek(0)
    if header.startswith(_XLSX_MAGIC):
        return iter_excel_openpyxl(file)
    if header.startswith(_XLS_MAGIC):
        return iter_excel_calamine(file)
    raise ValueError(
        f'Unsupported Excel file header: {header.hex() or "<empty>"}')


def process(year, matches, input_folder):
    '''Generate cleaned CSV.'''
    url = get_url(year)
    filename = f"Section8-FY{year}.xlsx" if year > 2016 else f"Section8-FY{year}.xls"
    file_path = os.path.join(input_folder, filename)
    try:
        with open(file_path, 'rb') as f:
            rows = iter_excel(f)
            data = list(rows)
        df = pd.DataFrame(data)
    except Exception as e:
        size = -1
        prefix = b''
        try:
            if os.path.isfile(file_path):
                size = os.path.getsize(file_path)
                with open(file_path, 'rb') as f:
                    prefix = f.read(16)
        except OSError:
            pass
        msg = (f'Error in processing {year}: {url} '
               f'(path={file_path}, size={size}, head={prefix.hex()}): {e}')
        logging.exception(msg)
        raise RuntimeError(msg) from e

    if 'fips2010' in df:
        df = df.rename(columns={'fips2010': 'fips'})
    df = df.loc[:, ['fips'] + [f'l80_{i}' for i in range(1, 9)]]
    df['fips'] = df['fips'].apply(lambda x: f'dcs:geoId/{str(x).zfill(5)}')
    df['fips'] = df['fips'].apply(lambda x: x[:-5] if x[-5:] == '99999' else x)
    for i in range(1, 9):
        df[f'l80_{i}'] = df[f'l80_{i}'].astype(float)
        df[f'l150_{i}'] = df[f'l80_{i}'] * 1.875
    df['year'] = year
    df_match = df[df['fips'].isin(matches)].copy()
    if not df_match.empty:
        df_match['fips'] = df_match['fips'].map(matches)
        df = pd.concat([df, df_match])
    return df


def process_all(input_files: str, mode: str, income_output_dir: str):
    '''Processes all years based on mode.'''
    with open('match_bq.csv') as f:
        reader = csv.DictReader(f)
        matches = {'dcs:' + row['fips']: 'dcs:' + row['city'] for row in reader}

    today = datetime.date.today()
    input_folder = input_files
    output_data = []

    if mode == "" or mode == "download":
        logging.info("Starting download phase...")
        for year in range(2006, today.year + 1):
            url = get_url(year)
            if url:
                filename = f"Section8-FY{year}.xlsx" if year > 2016 else f"Section8-FY{year}.xls"
                if year == today.year:
                    try:
                        headers = {
                            'User-Agent':
                                'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
                        }
                        with requests.get(url,
                                          headers=headers,
                                          timeout=10,
                                          stream=True) as resp:
                            if resp.status_code != 200:
                                logging.warning(
                                    f"HUD income limits for {year} are not yet available. Skipping."
                                )
                                continue
                    except Exception as e:
                        logging.warning(
                            f"Could not check availability for {year}: {e}. Skipping."
                        )
                        continue
                download_file(url, filename, input_folder)

    if mode == "" or mode == "process":
        logging.info("Starting processing phase...")
        for year in range(2006, today.year + 1):
            if not os.path.exists(
                    os.path.join(
                        input_folder, f"Section8-FY{year}.xlsx"
                        if year > 2016 else f"Section8-FY{year}.xls")):
                logging.warning(f"File not found for year {year}")
                continue
            df = process(year, matches, input_folder)
            if df is not None:
                output_data.append(df)

        if output_data:
            final_df = pd.concat(output_data, ignore_index=True)
            os.makedirs(income_output_dir, exist_ok=True)
            final_df.to_csv(os.path.join(income_output_dir,
                                         'output_all_years.csv'),
                            index=False)
            logging.info(
                f'Merged data saved to {income_output_dir}/output_all_years.csv'
            )


def main(argv):
    process_all(FLAGS.input_files, FLAGS.mode, FLAGS.income_output_dir)


if __name__ == '__main__':
    _define_flags()
    app.run(main)
