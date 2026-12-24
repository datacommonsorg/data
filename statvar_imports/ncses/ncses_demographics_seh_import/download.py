# Copyright 2025 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the 'License');
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#           https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an 'AS IS' BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

# How to run the script to download the files:
# python3 download.py
import io
import os
import zipfile

from absl import app
from absl import logging
from bs4 import BeautifulSoup
import openpyxl
import requests
from retry import retry

TARGET_TABLE_TITLE = (
    'demographic characteristics of graduate students, postdoctoral appointees,'
    ' and doctorate-holding nonfaculty researchers in science, engineering, and'
    ' health:')


def _find_demographics_table_member(zip_ref: zipfile.ZipFile):
    """Finds the XLSX member containing the SEH demographics table by title.

    NSF renumbered this table across survey years (e.g., Table 2-1 in 2021-2023
    and Table 2-5 in 2024), so matching by sheet title avoids selecting the
    wrong table.
    """
    xlsx_members = sorted(
        (m for m in zip_ref.infolist()
         if not m.is_dir() and m.filename.lower().endswith('.xlsx') and
         not os.path.basename(m.filename).startswith('._') and
         '__MACOSX' not in m.filename),
        key=lambda m: os.path.basename(m.filename).lower(),
    )
    for member in xlsx_members:
        wb = None
        try:
            wb = openpyxl.load_workbook(io.BytesIO(zip_ref.read(member)),
                                        read_only=True,
                                        data_only=True)
            ws = wb.active
            for idx, row in enumerate(ws.iter_rows(values_only=True)):
                if idx >= 4:
                    break
                for cell in row[:2]:
                    if cell:
                        normalized_cell = ' '.join(str(cell).split()).lower()
                        if TARGET_TABLE_TITLE in normalized_cell:
                            return member
        except Exception as e:
            logging.warning(
                f"Failed to inspect '{member.filename}' in archive: {e}")
        finally:
            if wb is not None:
                wb.close()
    return None


@retry(tries=3, delay=2)
def download_retry(url):
    response = requests.get(url, stream=True, timeout=30)
    return response


def download_xlsx_from_ncses_table(url, current_year):
    """
    Downloads a specific ZIP file from a given URL, identified by its filename.
    The ZIP file is stored uniquely in 'source_files'.
    The target demographics XLSX file is extracted to 'input_files'.

    Args:
        url (str): The URL of the web page to scrape.

    Returns:
        bool: True if the URL was fetched successfully, False otherwise.
    """

    logging.info(f"Fetching URL: {url}")
    try:
        response = download_retry(url)
        response.raise_for_status()
    except requests.exceptions.RequestException as e:
        #used loggings.warning to prevent its overall execution
        logging.warning(f"Error fetching the page: {e}")
        return False

    soup = BeautifulSoup(response.text, 'html.parser')
    desired_zip_filename = 'data-tables-tables-excels.zip'
    download_link = None
    all_zip_links_found_on_page = []

    # Iterate over all a tags to find the required static ZIP link
    for link in soup.find_all('a', href=True):
        href = link.get('href')
        # check the required filename
        if href and desired_zip_filename.lower() in href.lower():
            if href.lower().endswith('.zip'):
                all_zip_links_found_on_page.append(link)
                if os.path.basename(
                        href).lower() == desired_zip_filename.lower():
                    download_link = link
                    break

    if not download_link and len(all_zip_links_found_on_page) == 1:
        download_link = all_zip_links_found_on_page[0]
        logging.info(
            f"Found a single ZIP link containing '{desired_zip_filename}' in its href: {download_link.get('href')}"
        )
    elif not download_link:
        logging.warning(
            f"No suitable download link found for {desired_zip_filename} on {url}"
        )
        return False

    xlsx_url = download_link.get('href')
    # If the URL is relative, make it absolute
    if not xlsx_url.startswith('http'):
        xlsx_url = requests.compat.urljoin(url, xlsx_url)

    logging.info(f"Found target ZIP file URL: {xlsx_url}")

    logging.info(f"Downloading ZIP file from: {xlsx_url}")
    zip_filepath = None

    try:
        download_response = download_retry(xlsx_url)
        download_response.raise_for_status()
        source_files_zip_base_dir = "source_files"
        os.makedirs(source_files_zip_base_dir, exist_ok=True)
        unique_zip_filename = f"{current_year}_{desired_zip_filename}"
        zip_filepath = os.path.join(source_files_zip_base_dir,
                                    unique_zip_filename)
        with open(zip_filepath, 'wb') as f:
            for chunk in download_response.iter_content(chunk_size=8192):
                f.write(chunk)
        logging.info(f"Successfully downloaded: {zip_filepath}")

        # unzipping the zip file
        if zipfile.is_zipfile(zip_filepath):
            logging.info(f"Unzipping {zip_filepath}...")
            extract_path = os.path.join("input_files")
            os.makedirs(extract_path, exist_ok=True)
            with zipfile.ZipFile(zip_filepath, 'r') as zip_ref:
                member = _find_demographics_table_member(zip_ref)
                if member is None:
                    logging.warning(
                        f"Table matching '{TARGET_TABLE_TITLE}' not found in "
                        f"{zip_filepath}")
                    return False
                out_filename = os.path.basename(member.filename)
                out_path = os.path.join(extract_path, out_filename)
                tmp_path = f"{out_path}.tmp"
                try:
                    with open(tmp_path, 'wb') as out_f:
                        out_f.write(zip_ref.read(member))
                    os.replace(tmp_path, out_path)
                except Exception:
                    if os.path.exists(tmp_path):
                        os.remove(tmp_path)
                    raise
                logging.info(f"Extracted '{out_filename}' to '{extract_path}'")
        else:
            logging.fatal(
                "Downloaded file is not a valid ZIP archive (or could not be identified as such)."
            )

    except (requests.exceptions.RequestException, zipfile.BadZipFile,
            OSError) as e:
        logging.fatal(
            f"An unexpected error occurred during file processing: {e}")
        raise RuntimeError("Failed to process ZIP file.") from e

    return True


def main(argv):
    # In the UI data is available from 2021 only.
    start_year = 2021

    base_url = "https://ncses.nsf.gov/surveys/graduate-students-postdoctorates-s-e/{year}#data"
    # checks the url for next 3 years.
    failure = 0
    failure_threshold = 3

    while True:
        target_url = base_url.format(year=start_year)
        logging.info(f"Attempting to process data for year: {start_year}")

        if download_xlsx_from_ncses_table(target_url, start_year):
            logging.info(f"Successfully processed data for year: {start_year}")
            failure = 0
        else:
            logging.warning(
                f"No data available or error fetching URL for year {start_year}."
            )
            failure += 1

        if failure >= failure_threshold:
            logging.info(
                f"Reached {failure_threshold} consecutive years with no data.Exiting."
            )
            break
        #getting data on every year
        start_year += 1


if __name__ == "__main__":
    app.run(main)
