# Copyright 2026 Google LLC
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
"""Download script for Commerce EDA Persistent Poverty Counties (PPC) dataset.

This script fetches the official Persistent Poverty Counties dataset from the
U.S. Economic Development Administration (EDA) / Department of Commerce:
  https://www.eda.gov/performance/resources/persistent-poverty-counties (EDA_FY23_PPCs.xlsx)
It downloads the official Excel workbook (with automatic mirror failover),
supports ingesting directly from an existing input file, extracts the underlying
county-level poverty data table (3,232 places across 1990, 2000, and 2020/2021),
and stages the workbook and extracted CSV under input_files/ for processing by
stat_var_processor.py (and optionally writes a raw CSV copy when --raw_csv_path
is explicitly provided).
"""

import csv
import io
import os
import shutil
import tempfile
import time
from xml.etree import ElementTree as ET
import zipfile
import zlib

from absl import app
from absl import flags
from absl import logging
import openpyxl
from openpyxl.utils.exceptions import InvalidFileException
import requests

MODULE_DIR = os.path.dirname(os.path.abspath(__file__))

EDA_PPC_XLSX_URL = (
    "https://www.eda.gov/sites/default/files/2023-03/EDA_FY23_PPCs.xlsx")
EDA_PPC_MIRROR_URL = (
    "https://web.archive.org/web/20250308204521if_/"
    "https://www.eda.gov/sites/default/files/2023-03/EDA_FY23_PPCs.xlsx")

DEFAULT_OUTPUT_DIR = os.path.join(MODULE_DIR, "input_files")
DEFAULT_OUTPUT_XLSX = os.path.join(DEFAULT_OUTPUT_DIR, "EDA_FY23_PPCs.xlsx")
DEFAULT_INPUT_CSV = os.path.join(DEFAULT_OUTPUT_DIR, "Poverty.csv")
DEFAULT_RAW_CSV_FILE = None

RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})

HTTP_HEADERS = {
    "User-Agent": "DataCommons-Import/1.0 (+https://datacommons.org)",
    "Accept": "*/*",
}

FLAGS = flags.FLAGS


def _define_flags():
    """Defines CLI flags for download_poverty.py."""
    flags.DEFINE_string(
        "source_url",
        EDA_PPC_XLSX_URL,
        "Primary URL to download the Persistent Poverty Counties Excel "
        "workbook.",
    )
    flags.DEFINE_string(
        "mirror_url",
        EDA_PPC_MIRROR_URL,
        "Fallback mirror URL to download the Persistent Poverty Counties "
        "Excel workbook.",
    )
    flags.DEFINE_string(
        "input_file",
        None,
        "Optional path to a local input file (.xlsx or .csv) to use instead "
        "of downloading.",
    )
    flags.DEFINE_string(
        "output_xlsx_path",
        DEFAULT_OUTPUT_XLSX,
        "Destination path to save the downloaded source Excel workbook.",
    )
    flags.DEFINE_string(
        "output_csv_path",
        DEFAULT_INPUT_CSV,
        "Destination path to save the extracted input CSV file.",
    )
    flags.DEFINE_string(
        "raw_csv_path",
        DEFAULT_RAW_CSV_FILE,
        "Optional path to save an extracted raw CSV copy of the workbook.",
    )
    flags.DEFINE_integer(
        "max_retries",
        3,
        "Maximum number of download retry attempts per URL.",
    )
    flags.DEFINE_integer(
        "timeout",
        60,
        "HTTP request timeout in seconds.",
    )


def download_file(
    download_url,
    output_path,
    session=None,
    max_retries=3,
    timeout=60,
    require_zip_signature=False,
    backoff_base_seconds=1.0,
):
    """Downloads a file via HTTP GET and saves it atomically to output_path.

    Uses requests.Session directly instead of util.download_util.request_url
    because request_url logs HTTP status codes only at DEBUG level, retries
    permanent HTTP 403 Cloudflare responses, and returns None without surfacing
    the failing status code for diagnostics.
    """
    dst_dir = os.path.dirname(os.path.abspath(output_path))
    os.makedirs(dst_dir, exist_ok=True)

    attempts = max(1, int(max_retries))
    owns_session = session is None
    active_session = requests.Session() if owns_session else session

    tmp_path = None
    try:
        content = None
        last_error = None
        for attempt in range(1, attempts + 1):
            logging.info(
                "HTTP GET %s (params={}, body=None, attempt=%d/%d, timeout=%ds)",
                download_url,
                attempt,
                attempts,
                timeout,
            )
            try:
                response = active_session.get(
                    download_url,
                    headers=HTTP_HEADERS,
                    timeout=timeout,
                )
            except (requests.exceptions.Timeout,
                    requests.exceptions.ConnectionError) as e:
                last_error = e
                logging.warning(
                    "HTTP GET %s failed with transient error on attempt %d/%d: "
                    "%s",
                    download_url,
                    attempt,
                    attempts,
                    e,
                )
                if attempt < attempts:
                    sleep_secs = backoff_base_seconds * (2**(attempt - 1))
                    if sleep_secs > 0:
                        time.sleep(sleep_secs)
                    continue
                raise RuntimeError(
                    f"HTTP GET {download_url} failed after {attempts} "
                    f"attempt(s): {e}") from e
            except requests.exceptions.RequestException as e:
                logging.error("HTTP GET %s failed with permanent error: %s",
                              download_url, e)
                raise RuntimeError(
                    f"HTTP GET {download_url} failed: {e}") from e

            status_code = getattr(response, "status_code", None)
            if status_code is not None and status_code >= 400:
                if status_code in RETRYABLE_STATUS_CODES and attempt < attempts:
                    logging.warning(
                        "HTTP GET %s -> status=%s (transient failure, "
                        "attempt %d/%d); retrying.",
                        download_url,
                        status_code,
                        attempt,
                        attempts,
                    )
                    sleep_secs = backoff_base_seconds * (2**(attempt - 1))
                    if sleep_secs > 0:
                        time.sleep(sleep_secs)
                    continue
                logging.error(
                    "HTTP GET %s -> status=%s (FAILED, non-retryable or "
                    "retries exhausted after %d/%d attempts).",
                    download_url,
                    status_code,
                    attempt,
                    attempts,
                )
                raise RuntimeError(
                    f"HTTP GET {download_url} failed with status {status_code}")

            if hasattr(response, "raise_for_status"):
                try:
                    response.raise_for_status()
                except requests.exceptions.HTTPError as e:
                    logging.error("HTTP GET %s -> status=%s (FAILED): %s",
                                  download_url, status_code, e)
                    raise RuntimeError(
                        f"HTTP GET {download_url} failed with status "
                        f"{status_code}: {e}") from e

            content = getattr(response, "content", None)
            if not content:
                logging.error(
                    "HTTP GET %s -> status=%s returned an empty body (FAILED).",
                    download_url,
                    status_code,
                )
                raise RuntimeError(
                    f"Empty response body received from {download_url} "
                    f"(status={status_code})")

            if require_zip_signature and not content.startswith(b"PK\x03\x04"):
                headers = getattr(response, "headers", None)
                content_type = (headers.get("Content-Type", "unknown")
                                if hasattr(headers, "get") else "unknown")
                logging.error(
                    "HTTP GET %s -> status=%s, content_type=%s, bytes=%d is "
                    "not a valid ZIP/XLSX archive (possible soft-404 or HTML "
                    "challenge page).",
                    download_url,
                    status_code,
                    content_type,
                    len(content),
                )
                raise ValueError(
                    f"Downloaded content from {download_url} "
                    f"(status={status_code}, content_type={content_type}) is "
                    "not a valid ZIP/XLSX archive.")

            logging.info(
                "HTTP GET %s -> status=%s, bytes=%d (SUCCESS)",
                download_url,
                status_code,
                len(content),
            )
            break

        if content is None:
            raise RuntimeError(
                f"HTTP GET {download_url} failed: {last_error}") from last_error

        with tempfile.NamedTemporaryFile("wb",
                                         dir=dst_dir,
                                         delete=False,
                                         suffix=".tmp") as tmp:
            tmp_path = tmp.name
            tmp.write(content)

        if not os.path.exists(tmp_path) or os.path.getsize(tmp_path) == 0:
            logging.error("Temporary download file is missing or empty: %s",
                          tmp_path)
            raise RuntimeError(
                f"Temporary download file is missing or empty: {tmp_path}")

        os.replace(tmp_path, output_path)
        tmp_path = None
        logging.info("Saved %d bytes from %s to %s", len(content), download_url,
                     output_path)
        return content
    finally:
        if owns_session:
            active_session.close()
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def extract_sheet_to_csv(
    excel_source,
    csv_output_path,
    target_sheet_name="Underlying_Data",
):
    """Extracts the underlying data worksheet from Excel workbook to a raw CSV."""
    source_desc = ("in-memory bytes"
                   if isinstance(excel_source, bytes) else str(excel_source))
    try:
        if isinstance(excel_source, bytes):
            wb = openpyxl.load_workbook(io.BytesIO(excel_source),
                                        data_only=True)
        else:
            wb = openpyxl.load_workbook(excel_source, data_only=True)
    except (
            zipfile.BadZipFile,
            KeyError,
            InvalidFileException,
            ET.ParseError,
            zlib.error,
    ) as e:
        raise ValueError(
            f"Invalid or corrupted XLSX workbook ({source_desc}): {e}") from e

    try:
        sheet_names = wb.sheetnames
        selected_sheet = None
        if target_sheet_name in sheet_names:
            selected_sheet = target_sheet_name
        else:
            for name in sheet_names:
                if any(k in name.lower()
                       for k in ["underlying", "poverty", "data", "ppc"]):
                    selected_sheet = name
                    break
            if not selected_sheet:
                raise ValueError(
                    f"Expected worksheet '{target_sheet_name}' not found in "
                    f"{source_desc}; available sheets: {sheet_names}")
            logging.warning(
                "Worksheet '%s' not found in %s; falling back to '%s'.",
                target_sheet_name,
                sheet_names,
                selected_sheet,
            )

        logging.info("Extracting sheet '%s' from Excel workbook...",
                     selected_sheet)
        ws = wb[selected_sheet]

        dst_dir = os.path.dirname(os.path.abspath(csv_output_path))
        os.makedirs(dst_dir, exist_ok=True)

        row_count = 0
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                    "w",
                    dir=dst_dir,
                    delete=False,
                    suffix=".tmp",
                    encoding="utf-8",
                    newline="",
            ) as tmp:
                tmp_path = tmp.name
                writer = csv.writer(tmp)
                for row in ws.iter_rows(values_only=True):
                    if all(c is None or c == "" for c in row):
                        continue
                    writer.writerow([("" if c is None else str(c)) for c in row
                                    ])
                    row_count += 1

            os.replace(tmp_path, csv_output_path)
            tmp_path = None
        except (
                zipfile.BadZipFile,
                KeyError,
                InvalidFileException,
                ET.ParseError,
                zlib.error,
        ) as e:
            raise ValueError(
                f"Failed to parse worksheet '{selected_sheet}' from "
                f"{source_desc}: {e}") from e
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

        logging.info(
            "Extracted %d rows from sheet '%s' to %s",
            row_count,
            selected_sheet,
            csv_output_path,
        )
        return csv_output_path
    finally:
        wb.close()


def copy_file_atomically(src_path, dst_path):
    """Copies src_path to dst_path atomically."""
    dst_dir = os.path.dirname(os.path.abspath(dst_path))
    os.makedirs(dst_dir, exist_ok=True)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile("wb",
                                         dir=dst_dir,
                                         delete=False,
                                         suffix=".tmp") as tmp:
            tmp_path = tmp.name
            with open(src_path, "rb") as fsrc:
                shutil.copyfileobj(fsrc, tmp)
        os.replace(tmp_path, dst_path)
        tmp_path = None
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    logging.info("Copied %s to %s", src_path, dst_path)


def download_poverty_dataset(
    source_url=EDA_PPC_XLSX_URL,
    mirror_url=EDA_PPC_MIRROR_URL,
    input_file=None,
    output_xlsx_path=DEFAULT_OUTPUT_XLSX,
    output_csv_path=DEFAULT_INPUT_CSV,
    raw_csv_path=DEFAULT_RAW_CSV_FILE,
    max_retries=3,
    timeout=60,
):
    """Main workflow to download official EDA PPC workbook or ingest input file."""
    # Case 1: Local input file specified
    if input_file:
        if not os.path.exists(input_file) or os.path.getsize(input_file) == 0:
            raise FileNotFoundError(
                f"Input file not found or empty: {input_file}")
        logging.info("Using provided local input file: %s", input_file)
        if input_file.lower().endswith(".xlsx"):
            copy_file_atomically(input_file, output_xlsx_path)
            extract_sheet_to_csv(input_file, output_csv_path)
        elif input_file.lower().endswith(".xls"):
            raise ValueError(
                f"Unsupported legacy .xls input file: {input_file}. "
                "Please convert to .xlsx or .csv.")
        else:
            copy_file_atomically(input_file, output_csv_path)
        if raw_csv_path:
            copy_file_atomically(output_csv_path, raw_csv_path)
        return output_csv_path

    # Clean up existing target files before a fresh download to avoid stale files
    for path_to_clean in [output_xlsx_path, output_csv_path, raw_csv_path]:
        if path_to_clean and os.path.exists(path_to_clean):
            try:
                os.remove(path_to_clean)
                logging.info(
                    "Cleaned up existing target file before fresh download: %s",
                    path_to_clean,
                )
            except OSError as e:
                logging.warning("Could not remove existing file %s: %s",
                                path_to_clean, e)

    # Case 2: Download from web with primary and mirror fallback
    content = None
    urls_to_try = []
    if source_url:
        urls_to_try.append(source_url)
    if mirror_url and mirror_url != source_url:
        urls_to_try.append(mirror_url)

    last_err = None
    with requests.Session() as session:
        for url in urls_to_try:
            try:
                content = download_file(
                    download_url=url,
                    output_path=output_xlsx_path,
                    session=session,
                    max_retries=max_retries,
                    timeout=timeout,
                    require_zip_signature=True,
                )
                # Extract Underlying_Data sheet to output_csv_path
                extract_sheet_to_csv(content, output_csv_path)
                logging.info(
                    "Successfully downloaded workbook and extracted sheet "
                    "from %s",
                    url,
                )
                break
            except (
                    RuntimeError,
                    ValueError,
                    OSError,
                    zipfile.BadZipFile,
                    KeyError,
                    InvalidFileException,
                    ET.ParseError,
                    zlib.error,
            ) as e:
                last_err = e
                logging.warning("Failed to download or process from %s: %s",
                                url, e)
                if os.path.exists(output_xlsx_path):
                    try:
                        os.remove(output_xlsx_path)
                    except OSError:
                        pass
                if os.path.exists(output_csv_path):
                    try:
                        os.remove(output_csv_path)
                    except OSError:
                        pass
                content = None

    if not content:
        logging.error(
            "Failed to acquire dataset from all URLs: %s. Last error: %s",
            urls_to_try,
            last_err,
        )
        raise RuntimeError(
            f"Failed to acquire dataset from all URLs: {urls_to_try}. "
            f"Last error: {last_err}") from last_err

    if raw_csv_path:
        copy_file_atomically(output_csv_path, raw_csv_path)

    return output_csv_path


def main(argv):
    """Main entrypoint for downloading the poverty dataset."""
    del argv  # Unused
    download_poverty_dataset(
        source_url=FLAGS.source_url,
        mirror_url=FLAGS.mirror_url,
        input_file=FLAGS.input_file,
        output_xlsx_path=FLAGS.output_xlsx_path,
        output_csv_path=FLAGS.output_csv_path,
        raw_csv_path=FLAGS.raw_csv_path,
        max_retries=FLAGS.max_retries,
        timeout=FLAGS.timeout,
    )


if __name__ == "__main__":
    _define_flags()
    app.run(main)
