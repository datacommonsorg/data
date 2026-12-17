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
"""
This Python Script downloads the EPA files, into the input_files folder to be
made available for further processing.
"""
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import as_completed
import json
import os
import subprocess
import threading
from urllib.parse import urlparse

from absl import logging
from download_config import DOWNLOAD_CONFIG
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# --- Configuration ---
MAX_WORKERS = 5  # Number of concurrent downloads
REQUEST_TIMEOUT = (30, 300)  # (connect_timeout_s, read_timeout_s)
MAX_RETRIES = 3
RETRY_BACKOFF_FACTOR = 2.0
RETRY_STATUS_CODES = (429, 500, 502, 503, 504)
_PROGRESS_LOCK = threading.Lock()
PROGRESS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             'gcs_output', 'in_progress.json')
DOWNLOAD_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             'gcs_output', 'input_files')


def _create_session():
    """Creates a requests.Session with bounded retries and exponential backoff."""
    session = requests.Session()
    retry = Retry(
        total=MAX_RETRIES,
        connect=MAX_RETRIES,
        read=MAX_RETRIES,
        status=MAX_RETRIES,
        backoff_factor=RETRY_BACKOFF_FACTOR,
        status_forcelist=RETRY_STATUS_CODES,
        allowed_methods=frozenset(['GET']),
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount('https://', adapter)
    session.mount('http://', adapter)
    return session


def load_progress():
    """Loads the set of downloaded URLs from the progress file."""
    if not os.path.exists(PROGRESS_FILE):
        return set()
    try:
        with open(PROGRESS_FILE, 'r') as f:
            return set(json.load(f))
    except (IOError, json.JSONDecodeError) as e:
        logging.error(f"Error loading progress file: {e}")
        return set()


def save_progress(url):
    """Saves a completed URL to the progress file."""
    with _PROGRESS_LOCK:
        downloaded_urls = load_progress()
        downloaded_urls.add(url)
        try:
            with open(PROGRESS_FILE, 'w') as f:
                json.dump(sorted(downloaded_urls), f, indent=4)
        except IOError as e:
            logging.error(f"Error saving progress for URL {url}: {e}")
            raise


def extract_nested_zips(extract_dir):
    """Extracts any nested .zip archives flat into extract_dir and removes them."""
    while True:
        nested_zips = []
        for root, _, files in os.walk(extract_dir):
            for file_name in sorted(files):
                if file_name.lower().endswith('.zip'):
                    nested_zips.append(os.path.join(root, file_name))

        if not nested_zips:
            break

        for nested_zip in nested_zips:
            logging.info(
                f"Extracting nested zip {nested_zip} to {extract_dir} using 7z..."
            )
            subprocess.run(["7z", "x", nested_zip, f"-o{extract_dir}", "-y"],
                           check=True)
            os.remove(nested_zip)
            logging.info(f"Removed nested zip file: {nested_zip}")


def download_and_unzip(config):
    """
    Downloads and unzips a single file as defined in the config.
    """
    url = config.get("url")
    folder = config.get("folder")

    if not url or not folder:
        raise ValueError(f"Invalid config item missing url or folder: {config}")

    logging.info(f"Processing URL: {url} for folder: {folder}")
    file_name = os.path.basename(urlparse(url).path)
    zip_path = os.path.join(DOWNLOAD_PATH, file_name)
    extract_dir = os.path.join(DOWNLOAD_PATH, folder)

    os.makedirs(extract_dir, exist_ok=True)

    try:
        # Download the file with TLS verification, explicit timeout, and retries
        with _create_session() as session:
            with session.get(url, timeout=REQUEST_TIMEOUT,
                             stream=True) as response:
                logging.info(f"HTTP GET {url} -> status {response.status_code}")
                response.raise_for_status()
                with open(zip_path, 'wb') as f:
                    for chunk in response.iter_content(chunk_size=8192):
                        if chunk:
                            f.write(chunk)

        logging.info(f"Successfully downloaded {url} to {zip_path}")

        # Unzip the file
        logging.info(f"Extracting {zip_path} to {extract_dir} using 7z...")
        subprocess.run(["7z", "x", zip_path, f"-o{extract_dir}", "-y"],
                       check=True)
        logging.info(f"Extraction of {zip_path} complete.")

        # Remove the outer zip file
        os.remove(zip_path)
        logging.info(f"Removed zip file: {zip_path}")

        # Extract any nested zip archives (e.g. 2023 NEI regional archives)
        extract_nested_zips(extract_dir)

        # Save progress
        save_progress(url)
        return f"Successfully processed {url}"

    except requests.exceptions.RequestException as e:
        logging.error(f"Failed to download {url}: {e}")
        raise
    except subprocess.CalledProcessError as e:
        logging.error(f"Failed to extract {zip_path}: {e}")
        raise
    except Exception as e:
        logging.error(f"An unexpected error occurred with {url}: {e}")
        raise


def main():
    """
    Main function to orchestrate the file download process.
    """
    logging.info("Script execution started.")
    os.makedirs(DOWNLOAD_PATH, exist_ok=True)

    downloaded_urls = load_progress()
    urls_to_download = [
        item for item in DOWNLOAD_CONFIG
        if item.get("url") not in downloaded_urls
    ]

    if not urls_to_download:
        logging.info("All files have been downloaded. Nothing to do.")
        return

    logging.info(f"Found {len(urls_to_download)} files to download.")

    errors = []
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = {
            executor.submit(download_and_unzip, item): item
            for item in urls_to_download
        }

        for future in as_completed(futures):
            url = futures[future].get('url')
            try:
                result = future.result()
                logging.info(result)
            except Exception as e:
                logging.error(f"An error occurred for URL {url}: {e}")
                errors.append((url, e))

    if errors:
        failed_urls = ", ".join(str(url) for url, _ in errors)
        raise RuntimeError(
            f"Download/extraction failed for {len(errors)} file(s): {failed_urls}"
        )

    logging.info("Script execution finished.")


if __name__ == "__main__":
    main()
