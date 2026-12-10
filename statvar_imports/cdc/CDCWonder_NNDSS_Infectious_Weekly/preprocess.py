# Copyright 2025 Google LLC
# Licensed under the Apache License, Version 2.0 (the "License");

import datetime
import functools
import importlib.util
import os
from pathlib import Path

from absl import app
from absl import logging
import pandas as pd

script_dir = os.path.dirname(os.path.abspath(__file__))
util_script_path = os.path.abspath(
    os.path.join(script_dir, '../../../util/download_util_script.py'))
spec = importlib.util.spec_from_file_location('download_util_script',
                                              util_script_path)
if spec is None or spec.loader is None:
    raise ImportError(
        f'Could not load download_util_script from {util_script_path}')
download_util_script = importlib.util.module_from_spec(spec)
spec.loader.exec_module(download_util_script)
download_file = download_util_script.download_file
INPUT_DIR = os.path.join(script_dir, "input_files")
INPUT_FILE = os.path.join(INPUT_DIR, "export.csv")
NEW_FILE = os.path.join(INPUT_DIR, "NNDSS_Weekly_Data.csv")
SOURCE_URL = "https://data.cdc.gov/api/v3/views/x9gk-5huc/export.csv"
MIN_CSV_SIZE_MB = 0.1
_NON_CSV_PREFIXES = ('<!doctype', '<html', '<?xml', '{')


@functools.lru_cache(maxsize=None)
def _start_date_of_year(year: int) -> datetime.date:
    """Return the first day of the first MMWR week for a given year.

    The first MMWR week starts on the Sunday of the week containing Jan 4.
    """
    jan_one = datetime.date(year, 1, 1)
    diff = 7 * (jan_one.isoweekday() > 3) - jan_one.isoweekday()
    return jan_one + datetime.timedelta(days=diff)


def get_mmwr_week_start_date(year, week) -> datetime.date | None:
    """Compute the start date for a given MMWR year and week.

    Args:
        year: The MMWR year value from the CDC dataset.
        week: The MMWR week value from the CDC dataset.

    Returns:
        A datetime.date object for the first day of the specified week, or None
        if invalid.
    """
    try:
        year = int(year)
        week = int(week)
    except (ValueError, TypeError):
        return None

    if not (1 <= week <= 53):
        logging.warning(
            f"Invalid MMWR WEEK found: {week}. Skipping date calculation.")
        return None

    try:
        day_one = _start_date_of_year(year)
        diff = 7 * (week - 1)
        return day_one + datetime.timedelta(days=diff)
    except (ValueError, OverflowError):
        logging.warning(
            f"Invalid MMWR Year found: {year}. Skipping date calculation.")
        return None


def _validate_downloaded_csv(filepath: str, url: str) -> None:
    """Validate downloaded file size and reject HTML/JSON error pages.

    This pre-parse HTTP soft-404 guard runs before pandas reads the file and
    cannot be expressed in validation_config.json (which evaluates post-genmcf
    outputs).

    Args:
        filepath: Path to the downloaded file.
        url: Source URL for diagnostic error messages.

    Raises:
        ValueError: If the file is unexpectedly small or starts with an
            HTML/XML/JSON error payload instead of CSV data.
    """
    file_size_mb = os.path.getsize(filepath) / (1024 * 1024)
    logging.info(f"Downloaded file '{filepath}' size is {file_size_mb:.2f} MB.")

    with open(filepath, 'r', encoding='utf-8-sig', errors='replace') as f:
        preview = f.read(512)

    stripped_preview = preview.lstrip().lower()
    if stripped_preview.startswith(_NON_CSV_PREFIXES):
        logging.error(
            f"Downloaded file '{filepath}' from {url} appears to be a non-CSV "
            f"error page. Preview:\n{preview[:500]}")
        raise ValueError(
            f"Downloaded file '{filepath}' from {url} is not valid CSV "
            f"(size={file_size_mb:.4f} MB, preview={preview[:200]!r}).")

    if file_size_mb < MIN_CSV_SIZE_MB:
        logging.error(
            f"Downloaded file '{filepath}' from {url} is suspiciously small "
            f"({file_size_mb:.4f} MB < {MIN_CSV_SIZE_MB} MB). Preview:\n"
            f"{preview[:500]}")
        raise ValueError(
            f"Downloaded file '{filepath}' from {url} is suspiciously small "
            f"({file_size_mb:.4f} MB < {MIN_CSV_SIZE_MB} MB).")


def preprocess_data(input_filepath: str, output_filepath: str) -> None:
    """Read raw CDC CSV in chunks, add observationDate, and publish atomically.

    Leaves `input_filepath` unmodified so raw source data is preserved.

    Args:
        input_filepath: Path to the raw downloaded CDC CSV file.
        output_filepath: Path to write the transformed CSV file.
    """
    temp_filepath = output_filepath + ".tmp"
    chunk_size = 100000
    first_chunk = True
    chunk_count = 0
    total_rows = 0

    try:
        logging.info(f"Opening pandas reader on {input_filepath}...")

        # Added safety flags: low_memory=False and on_bad_lines='skip'
        # to prevent C-level SIGABRT crashes on bad rows.
        with pd.read_csv(input_filepath,
                         chunksize=chunk_size,
                         low_memory=False,
                         on_bad_lines='skip') as reader:
            for chunk in reader:
                if first_chunk:
                    required_cols = ['Current MMWR Year', 'MMWR WEEK']
                    if not all(col in chunk.columns for col in required_cols):
                        raise KeyError(
                            f"The file must contain the columns: {required_cols}."
                        )

                if chunk.empty:
                    continue

                chunk_count += 1
                total_rows += len(chunk)
                logging.info(f"Processing chunk {chunk_count}...")

                chunk['observationDate'] = [
                    get_mmwr_week_start_date(year, week) for year, week in zip(
                        chunk['Current MMWR Year'], chunk['MMWR WEEK'])
                ]

                cols = list(chunk.columns)
                cols.remove('observationDate')
                mmwr_week_index = cols.index('MMWR WEEK')
                cols.insert(mmwr_week_index + 1, 'observationDate')
                chunk = chunk[cols]

                chunk.to_csv(temp_filepath,
                             mode='a' if not first_chunk else 'w',
                             header=first_chunk,
                             index=False)
                first_chunk = False

        if total_rows == 0:
            raise ValueError(f"No data rows found in '{input_filepath}'.")

        logging.info(
            f"Processed {total_rows} rows across {chunk_count} chunk(s). "
            f"Publishing '{output_filepath}' atomically...")
        os.replace(temp_filepath, output_filepath)
        logging.info(f"Success: File '{output_filepath}' written safely.")

    except Exception as e:
        if os.path.exists(temp_filepath):
            os.remove(temp_filepath)
        logging.error(f"Error during Pandas processing of '{input_filepath}' "
                      f"into '{output_filepath}': {e}")
        raise RuntimeError(
            f"Failed to preprocess '{input_filepath}' into "
            f"'{output_filepath}' after {total_rows} rows: {e}") from e


def main(argv):
    """Download CDC data, validate it, and write the preprocessed CSV."""
    del argv  # Unused.
    Path(INPUT_DIR).mkdir(parents=True, exist_ok=True)
    if os.path.exists(INPUT_FILE):
        os.remove(INPUT_FILE)

    logging.info(f"Starting download: GET {SOURCE_URL}")
    try:
        download_succeeded = download_file(url=SOURCE_URL,
                                           output_folder=INPUT_DIR,
                                           unzip=False,
                                           headers=None,
                                           tries=3,
                                           delay=5,
                                           backoff=2)
    except Exception as e:
        logging.error(f"Download failed for GET {SOURCE_URL}: {e}")
        raise RuntimeError(
            f"Failed to download NNDSS weekly data from {SOURCE_URL}: {e}"
        ) from e

    logging.info(
        f"Download completed for GET {SOURCE_URL}: succeeded={download_succeeded}"
    )

    if not download_succeeded or not os.path.exists(INPUT_FILE):
        raise FileNotFoundError(
            f"Download failed for GET {SOURCE_URL}: expected file "
            f"'{INPUT_FILE}' was not created "
            f"(download_succeeded={download_succeeded}).")

    _validate_downloaded_csv(INPUT_FILE, SOURCE_URL)

    logging.info(f"Handing off '{INPUT_FILE}' to Pandas chunker -> "
                 f"'{NEW_FILE}' (raw source file preserved unchanged)...")
    preprocess_data(INPUT_FILE, NEW_FILE)


if __name__ == "__main__":
    app.run(main)
