# Copyright 2023 Google LLC

# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at

#      https://www.apache.org/licenses/LICENSE-2.0

# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import json
import os
from pathlib import Path
import shutil
import sys
import time
import zipfile

from absl import app
from absl import flags
from absl import logging
import pandas as pd
import requests

# Setup path for import from data/util
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.append(_SCRIPT_DIR)
_DATA_DIR = os.path.abspath(os.path.join(_SCRIPT_DIR, '../../..'))
sys.path.append(os.path.join(_DATA_DIR, 'util'))
import file_util

_FLAGS = flags.FLAGS


def _define_flags() -> None:
    """Defines command-line flags for this script."""
    flags.DEFINE_string(
        'config_path', 'gs://unresolved_mcf/epa/ejscreen/download_config.json',
        'Path to config file')
    flags.DEFINE_string(
        'mode', '',
        'Mode of operation: "download" to only download, "process" to only process, leave empty for both.'
    )


# Define the path for output files.
OUTPUT_DIR = "input_files"
OUTPUT_DIR_FINAL = "output_files"

USER_AGENT = (
    "DataCommons-Import/1.0 (https://datacommons.org; support@datacommons.org)")
REQUEST_HEADERS = {"User-Agent": USER_AGENT}
_MAX_DOWNLOAD_RETRIES = 3
_RETRY_DELAY_SECS = 10
_RETRYABLE_HTTP_STATUSES = frozenset({408, 429})
_LOGGED_RESPONSE_HEADERS = (
    "content-type",
    "content-length",
    "retry-after",
    "server",
    "x-ratelimit-limit",
    "x-ratelimit-remaining",
    "x-ratelimit-reset",
)
_ERROR_BODY_PREVIEW_BYTES = 300
_UTF8_BOM = b"\xef\xbb\xbf"
_BLOCK_GROUP_FIPS_PATTERN = r"(?!00)\d{12}"


def _is_retryable_http_status(status_code: int) -> bool:
    """Returns True for transient HTTP status codes worth retrying."""
    return status_code >= 500 or status_code in _RETRYABLE_HTTP_STATUSES


def _format_response_diagnostics(response: requests.Response) -> str:
    """Formats status, safe diagnostic headers, and a short body preview."""
    headers = {
        k.lower(): v
        for k, v in response.headers.items()
        if k.lower() in _LOGGED_RESPONSE_HEADERS
    }
    try:
        raw_preview = next(
            response.iter_content(chunk_size=_ERROR_BODY_PREVIEW_BYTES), b"")
    except requests.exceptions.RequestException:
        raw_preview = b""
    if isinstance(raw_preview, bytes):
        preview = raw_preview.decode("utf-8", errors="replace")
    else:
        preview = str(raw_preview)
    preview = " ".join(preview.split())[:_ERROR_BODY_PREVIEW_BYTES]
    return (f"status={response.status_code} headers={headers} "
            f"body_preview={preview!r}")


def download_and_extract_ejdata(year,
                                config,
                                output_dir=OUTPUT_DIR,
                                temp_dir="/tmp"):
    """Downloads a yearly EJScreen ZIP archive and extracts the configured CSV.

    Streams the archive to a temporary file to avoid loading multi-GB ZIPs into
    memory or hitting IncompleteRead errors, and requires an exact match for
    ``internal_zip_name`` so ``*_DoNotUse`` archive subdirectories cannot be
    selected based on ZIP entry order.
    """
    output_path = f"{output_dir}/{year}.csv"

    if file_util.file_get_matching(output_path):
        logging.info(
            "Final CSV file for year %s already exists at %s. Skipping download.",
            year, output_path)
        return

    logging.info("Starting download for Year %s", year)

    files_to_process = config["FILES_TO_PROCESS"]
    source_info = files_to_process.get(year)
    if not source_info:
        raise KeyError(f"No file information found in config for year {year}.")

    base_url = config["BASE_ZENODO_URL"]
    url_suffix = source_info["url_suffix"]
    internal_zip_name = source_info["internal_zip_name"]
    main_url = base_url + url_suffix

    temp_main_zip = Path(temp_dir) / f"main_zip_{year}.zip"
    temp_internal_zip = Path(temp_dir) / f"internal_zip_{year}.zip"

    for attempt in range(_MAX_DOWNLOAD_RETRIES):
        logging.info("GET %s for year %s (attempt %d/%d)", main_url, year,
                     attempt + 1, _MAX_DOWNLOAD_RETRIES)
        try:
            # util/download_util.py buffers full responses in memory via
            # response.content; stream directly to disk because yearly EJScreen
            # archives are up to ~6 GB.
            with requests.get(main_url,
                              headers=REQUEST_HEADERS,
                              stream=True,
                              timeout=300) as response:
                if not response.ok:
                    logging.error(
                        "GET %s failed for year %s (attempt %d/%d): "
                        "%s", main_url, year, attempt + 1,
                        _MAX_DOWNLOAD_RETRIES,
                        _format_response_diagnostics(response))
                    response.raise_for_status()

                logging.info(
                    "GET %s succeeded for year %s: status=%d content_length=%s",
                    main_url, year, response.status_code,
                    response.headers.get("content-length"))
                with temp_main_zip.open("wb") as f_out:
                    for chunk in response.iter_content(chunk_size=1024 * 1024):
                        if chunk:
                            f_out.write(chunk)

            logging.info(
                "Successfully downloaded main ZIP to temporary file for %s.",
                year)

            with zipfile.ZipFile(temp_main_zip, 'r') as main_zip:
                logging.info("Successfully opened main ZIP for %s.", year)
                namelist = main_zip.namelist()
                if internal_zip_name not in namelist:
                    basename = os.path.basename(internal_zip_name)
                    candidates = [name for name in namelist if basename in name]
                    raise ValueError(
                        f"Exact internal file '{internal_zip_name}' not found "
                        f"in {year} ZIP from {main_url}. Matching candidates: "
                        f"{candidates}. Pin the full path in "
                        "download_config.json.")

                logging.info("Found internal ZIP: '%s'. Reading content...",
                             internal_zip_name)

                if internal_zip_name.lower().endswith(".zip"):
                    logging.info("Found nested ZIP file. Extracting from '%s'.",
                                 internal_zip_name)
                    with main_zip.open(internal_zip_name,
                                       'r') as inner_zip_file:
                        with temp_internal_zip.open("wb") as f_out:
                            shutil.copyfileobj(inner_zip_file, f_out)

                    with zipfile.ZipFile(temp_internal_zip,
                                         'r') as internal_zip:
                        csv_files = [
                            name for name in internal_zip.namelist()
                            if name.lower().endswith(".csv") and
                            not name.startswith("__MACOSX/") and
                            not os.path.basename(name).startswith("._")
                        ]
                        if len(csv_files) != 1:
                            raise ValueError(
                                f"Expected exactly 1 CSV file inside inner ZIP "
                                f"'{internal_zip_name}' for year {year}, found "
                                f"{len(csv_files)}: {csv_files}. "
                                f"Entries: {internal_zip.namelist()}")
                        source_file_content = internal_zip.read(csv_files[0])
                elif internal_zip_name.lower().endswith(".csv"):
                    logging.info(
                        "Internal file is a CSV. Reading directly from '%s'.",
                        internal_zip_name)
                    source_file_content = main_zip.read(internal_zip_name)
                else:
                    raise ValueError(
                        f"Internal file '{internal_zip_name}' for year {year} "
                        "is not a .zip or .csv.")

            # file_util.FileIO creates parent directories and writes via a temp
            # file that is moved/uploaded to output_path only on clean exit.
            with file_util.FileIO(output_path, "wb") as target:
                target.write(source_file_content)
            logging.info("Extracted and saved year %s CSV to %s", year,
                         output_path)
            return

        except requests.exceptions.HTTPError as e:
            status = e.response.status_code if e.response is not None else None
            retryable = status is not None and _is_retryable_http_status(status)
            if not retryable or attempt == _MAX_DOWNLOAD_RETRIES - 1:
                raise RuntimeError(
                    f"Failed to download year {year} from {main_url} "
                    f"(status={status}, attempt "
                    f"{attempt + 1}/{_MAX_DOWNLOAD_RETRIES}): {e}") from e
            delay = _RETRY_DELAY_SECS * (2**attempt)
            logging.warning("Retrying GET %s for year %s in %d seconds...",
                            main_url, year, delay)
            time.sleep(delay)

        except (requests.exceptions.RequestException, zipfile.BadZipFile,
                OSError) as e:
            logging.error(
                "Error during download/extraction for year %s from %s "
                "(attempt %d/%d): %s", year, main_url, attempt + 1,
                _MAX_DOWNLOAD_RETRIES, e)
            if attempt == _MAX_DOWNLOAD_RETRIES - 1:
                raise RuntimeError(
                    f"Max retries ({_MAX_DOWNLOAD_RETRIES}) exceeded "
                    f"downloading/extracting year {year} from {main_url}: "
                    f"{e}") from e
            delay = _RETRY_DELAY_SECS * (2**attempt)
            logging.info("Retrying in %d seconds...", delay)
            time.sleep(delay)

        finally:
            temp_main_zip.unlink(missing_ok=True)
            temp_internal_zip.unlink(missing_ok=True)


def read_year_csv(file_path: str, columns: list[str]) -> pd.DataFrame:
    """Reads selected columns from a yearly EJScreen CSV.

    Uses utf-8-sig first so a UTF-8 BOM on the first column (such as
    ``\\ufeffID`` in EJSCREEN_2024_BG_with_AS_CNMI_GU_VI.csv) is stripped, and
    falls back to latin1 (after skipping any leading UTF-8 BOM) if an older
    release contains non-UTF-8 bytes. Reads the ID column as a string to
    preserve leading zeros and prevent float coercion.
    """
    id_col = columns[0]
    # file_util.FileIO handles both local and gs:// paths and treats any mode
    # starting with 'r' as read-only (using BlobReader + a local temp copy for
    # GCS), so 'rb' gives a seekable byte stream for BOM stripping and fallback.
    with file_util.FileIO(file_path, 'rb') as f:
        try:
            return pd.read_csv(f,
                               sep=',',
                               usecols=columns,
                               dtype={id_col: str},
                               encoding='utf-8-sig')
        except UnicodeDecodeError:
            logging.warning(
                "Non-UTF-8 bytes in %s; retrying read with latin1 encoding.",
                file_path)
            f.seek(0)
            if f.read(len(_UTF8_BOM)) != _UTF8_BOM:
                f.seek(0)
            return pd.read_csv(f,
                               sep=',',
                               usecols=columns,
                               dtype={id_col: str},
                               encoding='latin1')


def _has_pollutant_value(df: pd.DataFrame, id_col: str) -> pd.Series:
    """Returns a boolean mask for rows with at least one pollutant value."""
    value_cols = [col for col in df.columns if col not in (id_col, 'year')]
    mask = pd.Series(False, index=df.index)
    for col in value_cols:
        series = df[col]
        non_empty = series.notna() & ~series.astype(str).str.strip().isin(
            ('', 'None'))
        mask = mask | non_empty
    return mask


def validate_block_group_fips(df: pd.DataFrame,
                              year: str,
                              id_col: str = 'ID') -> None:
    """Raises ValueError if any non-empty pollutant row lacks a 12-digit BG FIPS.

    Enforced here rather than in validation_config.json so 11-digit Census
    Tract or otherwise malformed FIPS codes fail fast during processing, and
    because existing ProvisionalNode stubs in dc/base/Schema prevent
    check_missing_refs_count from flagging malformed geoIds.
    """
    has_value = _has_pollutant_value(df, id_col)
    if not has_value.any():
        return
    fips = df.loc[has_value, id_col].fillna('').astype(str).str.strip()
    invalid = fips[~fips.str.fullmatch(_BLOCK_GROUP_FIPS_PATTERN)]
    if not invalid.empty:
        raise ValueError(
            f"Year {year} has {len(invalid)} non-empty pollutant rows with "
            "invalid Census Block Group FIPS (expected 12 digits not starting "
            f"with '00'). Samples: {invalid.head(5).tolist()}")


def write_csv(data, outfilename, id_col: str = 'ID'):
    """Concatenates yearly dataframes and writes the final CSV."""
    if not data:
        raise ValueError("No yearly dataframes provided to write_csv.")
    frames = []
    for curr_year, one_year_df in data.items():
        frame = one_year_df.copy()
        frame['year'] = curr_year
        frames.append(frame)
    full_df = pd.concat(frames, ignore_index=True)

    if id_col not in full_df.columns:
        raise KeyError(f"Expected ID column {id_col!r} not found in columns "
                       f"{list(full_df.columns)}.")
    if id_col != 'FIPS':
        full_df = full_df.rename(columns={id_col: 'FIPS'})

    has_value = _has_pollutant_value(full_df, 'FIPS')
    dropped_rows = int((~has_value).sum())
    if dropped_rows:
        logging.info(
            "Dropping %d rows with no pollutant values before writing CSV.",
            dropped_rows)
    full_df = full_df.loc[has_value].copy()

    full_df['FIPS'] = full_df['FIPS'].fillna('').astype(str).str.strip()
    validate_block_group_fips(full_df, year='combined', id_col='FIPS')
    full_df = full_df.sort_values(by=['FIPS'], ignore_index=True)
    full_df['FIPS'] = 'dcid:geoId/' + full_df['FIPS']
    full_df = full_df.replace('None', '')

    with file_util.FileIO(outfilename, 'w') as f_out:
        full_df.to_csv(f_out, index=False, na_rep='')


def write_tmcf(outfilename, TEMPLATE_MCF):
    """
    Writes a list of dictionaries (representing MCF nodes) to a file in GCS.
    """
    mcf_content = []
    if isinstance(TEMPLATE_MCF, list):
        for node in TEMPLATE_MCF:
            if isinstance(node, dict):
                lines = []
                for key, value in node.items():
                    if isinstance(value, list):
                        value_str = "\n".join(f"  {v}" for v in value)
                        lines.append(f"{key}:\n{value_str}")
                    else:
                        lines.append(f"{key}: {value}")
                mcf_content.append("\n".join(lines))
    else:
        if isinstance(TEMPLATE_MCF, dict):
            lines = [f"{key}: {value}" for key, value in TEMPLATE_MCF.items()]
            mcf_content.append("\n".join(lines))
        else:
            mcf_content.append(str(TEMPLATE_MCF))

    template_content = "\n\n".join(mcf_content)

    with file_util.FileIO(outfilename, 'w') as f_out:
        f_out.write(template_content)


def main(_):
    logging.set_verbosity(logging.INFO)
    with file_util.FileIO(_FLAGS.config_path, 'r') as f:
        config = json.load(f)

    years = config.get("YEARS", [])
    norm_csv_columns = config.get("NORM_CSV_COLUMNS", [])
    norm_csv_columns1 = config.get("NORM_CSV_COLUMNS1", [])
    csv_columns_by_year = config.get("CSV_COLUMNS_BY_YEAR", {})
    template_mcf = config.get("TEMPLATE_MCF", [])
    rename_columns_years = config.get("RENAME_COLUMNS_YEARS", [])
    files_to_process = config.get("FILES_TO_PROCESS", {})

    if "BASE_ZENODO_URL" not in config or not files_to_process:
        raise KeyError(
            "Mandatory configuration keys (BASE_ZENODO_URL or "
            f"FILES_TO_PROCESS) are missing from {_FLAGS.config_path}.")

    if _FLAGS.mode not in ("", "download", "process"):
        raise ValueError(
            f"Unsupported --mode={_FLAGS.mode!r}; expected '', 'download', "
            "or 'process'.")

    if _FLAGS.mode in ("", "download"):
        for year in years:
            download_and_extract_ejdata(year, config)

    if _FLAGS.mode in ("", "process"):
        dfs = {}
        output_id_col = None
        for year in years:
            logging.info("Processing data for year %s", year)
            columns = csv_columns_by_year.get(year)
            if not columns:
                raise KeyError(
                    f"No column mapping found in CSV_COLUMNS_BY_YEAR for "
                    f"year {year}.")

            file_path = f"{OUTPUT_DIR}/{year}.csv"
            if not file_util.file_get_matching(file_path):
                raise FileNotFoundError(
                    f"Required file for year {year} not found at {file_path}.")

            try:
                df = read_year_csv(file_path, columns)
                target_cols = (norm_csv_columns1 if year in rename_columns_years
                               else norm_csv_columns)
                if not target_cols:
                    raise ValueError(
                        f"Empty target column list for year {year}.")
                if output_id_col is None:
                    output_id_col = target_cols[0]
                elif target_cols[0] != output_id_col:
                    raise ValueError(
                        f"Inconsistent ID column across years: year {year} "
                        f"uses {target_cols[0]!r}, expected {output_id_col!r}.")
                df = df.rename(
                    columns=dict(zip(columns, target_cols, strict=True)))
                validate_block_group_fips(df, year=year, id_col=output_id_col)
                dfs[year] = df
            except Exception as e:
                raise RuntimeError(
                    f"Error processing data for year {year} ({file_path}): "
                    f"{e}") from e
            logging.info("Processed %d rows for year %s successfully",
                         len(dfs[year]), year)

        logging.info("Writing data to CSV")
        write_csv(dfs,
                  f"{OUTPUT_DIR_FINAL}/ejscreen_airpollutants.csv",
                  id_col=output_id_col or 'ID')

        logging.info("Writing template to TMCF")
        write_tmcf(f"{OUTPUT_DIR_FINAL}/ejscreen.tmcf", template_mcf)

        logging.info("Process completed successfully")


if __name__ == '__main__':
    _define_flags()
    app.run(main)
