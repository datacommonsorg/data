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
"""Downloader for CDC WONDER County-Level Mortality Data (CDCMortality).

Supports two operating modes controlled by --refresh_live:
- Default Cloud Batch semi-automated mode (--refresh_live=False):
  Atomically syncs operator-staged 2018+ cleaned CDC WONDER D158 county CSVs
  from GCS (gs://unresolved_mcf/cdc/wonder/cdc_mortality/input_files/) into
  input_files/ with zero live CDC WONDER network calls and stale-file cleanup.
- Operator live refresh mode (--refresh_live=True):
  Queries CDC WONDER Database D158 (Underlying Cause of Death, 2018-present,
  Single Race) across all 8 county-level non-race slices (4 all-cause + 4
  ICD-10 chapter slices) and 51 US jurisdictions (50 states + DC), automatically
  discovering published years on F_D158.V1, partitioning around the 75,000-row
  export limit, handling HTTP 429 cooldowns and session expirations, and
  stripping "---" caveat footers and "Notes == Total" summary rows.

Historical 1999-2017 observations (including discontinued CDC_* bridged-race
StatVars) are stored as frozen resolved MCF shards in GCS historic/ and
ingested automatically by ImportExecutor._ingest_historic_data.
"""

import csv
import datetime
import io
import os
from pathlib import Path
import re
import time
from typing import Dict, List, Optional, Sequence, Set, Tuple
from urllib.parse import urljoin

from absl import app
from absl import flags
from absl import logging
from bs4 import BeautifulSoup
from google.api_core import exceptions as google_exceptions
from google.cloud import storage
import requests
from requests.adapters import HTTPAdapter
from retry import retry
from urllib3.util import Retry

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_INPUT_DIR = os.path.join(_SCRIPT_DIR, "input_files")

GCS_BUCKET_NAME = "unresolved_mcf"
GCS_STAGED_PREFIX = "cdc/wonder/cdc_mortality/input_files"
DEFAULT_LANDING_URL = "https://wonder.cdc.gov/ucd-icd10-expanded.html"
RATE_LIMIT_COOLDOWN_SECONDS = 1860  # 31 minutes (CDC WONDER 30-min IP block).

# Mapping of 2-digit FIPS codes to US state and DC names (51 jurisdictions).
US_STATES: Dict[str, str] = {
    "01": "Alabama",
    "02": "Alaska",
    "04": "Arizona",
    "05": "Arkansas",
    "06": "California",
    "08": "Colorado",
    "09": "Connecticut",
    "10": "Delaware",
    "11": "District of Columbia",
    "12": "Florida",
    "13": "Georgia",
    "15": "Hawaii",
    "16": "Idaho",
    "17": "Illinois",
    "18": "Indiana",
    "19": "Iowa",
    "20": "Kansas",
    "21": "Kentucky",
    "22": "Louisiana",
    "23": "Maine",
    "24": "Maryland",
    "25": "Massachusetts",
    "26": "Michigan",
    "27": "Minnesota",
    "28": "Mississippi",
    "29": "Missouri",
    "30": "Montana",
    "31": "Nebraska",
    "32": "Nevada",
    "33": "New Hampshire",
    "34": "New Jersey",
    "35": "New Mexico",
    "36": "New York",
    "37": "North Carolina",
    "38": "North Dakota",
    "39": "Ohio",
    "40": "Oklahoma",
    "41": "Oregon",
    "42": "Pennsylvania",
    "44": "Rhode Island",
    "45": "South Carolina",
    "46": "South Dakota",
    "47": "Tennessee",
    "48": "Texas",
    "49": "Utah",
    "50": "Vermont",
    "51": "Virginia",
    "53": "Washington",
    "54": "West Virginia",
    "55": "Wisconsin",
    "56": "Wyoming",
}

# Eight active non-race county-level D158 slices (all <= 5 group-bys).
# County-only (D158.V9-level2) preserves CDCMortality_AggState & _AggCountry.
SLICE_DEFINITIONS: Dict[str, Tuple[str, ...]] = {
    "allcause": ("D158.V1-level1", "D158.V9-level2"),
    "allcause_age": ("D158.V1-level1", "D158.V9-level2", "D158.V5"),
    "allcause_sex": ("D158.V1-level1", "D158.V9-level2", "D158.V7"),
    "allcause_age_sex": (
        "D158.V1-level1",
        "D158.V9-level2",
        "D158.V5",
        "D158.V7",
    ),
    "icd": ("D158.V1-level1", "D158.V9-level2", "D158.V2-level1"),
    "icd_age": (
        "D158.V1-level1",
        "D158.V9-level2",
        "D158.V2-level1",
        "D158.V5",
    ),
    "icd_sex": (
        "D158.V1-level1",
        "D158.V9-level2",
        "D158.V2-level1",
        "D158.V7",
    ),
    "icd_age_sex": (
        "D158.V1-level1",
        "D158.V9-level2",
        "D158.V2-level1",
        "D158.V5",
        "D158.V7",
    ),
}

# Slices with high row cardinality that can exceed CDC WONDER's 75k-row cap or
# gateway timeout on large states when queried across all years at once.
HEAVY_SLICES = frozenset({"icd_age", "icd_sex", "icd_age_sex"})

# States with high county count or population that should start with 2-year
# chunks on heavy slices to avoid HTTP 400 buffer overruns or 504 timeouts.
LARGE_STATES = frozenset({
    "01",
    "05",
    "06",
    "08",
    "12",
    "13",
    "16",
    "17",
    "18",
    "19",
    "20",
    "21",
    "22",
    "24",
    "26",
    "27",
    "28",
    "29",
    "30",
    "31",
    "34",
    "36",
    "37",
    "39",
    "40",
    "41",
    "42",
    "45",
    "46",
    "47",
    "48",
    "51",
    "53",
    "54",
    "55",
})

# States with exceptionally large county counts (e.g. TX with 254 counties)
# that should query single years directly on heavy slices.
SINGLE_YEAR_STATES = frozenset({"48"})

# Highest-cardinality 5-group-by slice that starts with 1-year chunks directly
# on LARGE_STATES to avoid predictable 120s gateway timeouts on 2-year queries.
SINGLE_YEAR_SLICES_ON_LARGE_STATES = frozenset({"icd_age_sex"})

# Balanced multi-value Ten-Year Age Group buckets (V_D158.V5) used when a
# single-year age-stratified county query exceeds WONDER's 75k-row cap (e.g.,
# Texas) or 120s gateway timeout (e.g., Oregon/Washington). Every bucket
# contains >= 2 codes because single-value V_D158.V5 queries trigger >120s
# gateway timeouts on 254-county states. 'NS' (Not Stated) is omitted from
# fallback buckets because CDC WONDER forbids combining 'NS' with other ages
# (HTTP 500) and single-value 'NS' times out on large states.
AGE_GROUP_FALLBACK_BUCKETS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("a1", ("1", "1-4", "5-14", "15-24", "25-34")),
    ("a2", ("35-44", "45-54")),
    ("a3", ("55-64", "65-74")),
    ("a4", ("75-84", "85+")),
)
REQUIRED_AGE_BUCKET_LABELS = frozenset({"a1", "a2", "a3", "a4"})

# Transient exceptions eligible for GCS retry; permanent errors (404, 403,
# ValueError) fail immediately.
TRANSIENT_GCS_EXCEPTIONS = (
    google_exceptions.TooManyRequests,
    google_exceptions.InternalServerError,
    google_exceptions.BadGateway,
    google_exceptions.ServiceUnavailable,
    google_exceptions.GatewayTimeout,
    google_exceptions.DeadlineExceeded,
    requests.exceptions.RequestException,
    TimeoutError,
    ConnectionError,
)

FLAGS = flags.FLAGS
CURRENT_YEAR = datetime.date.today().year


def _define_flags() -> None:
    """Defines command-line flags for this script."""
    flags.DEFINE_boolean(
        "refresh_live",
        False,
        "If False (default Cloud Batch mode), syncs staged 2018+ D158 CSVs "
        "from GCS. If True (operator refresh mode), scrapes live 8-slice "
        "county CSVs from CDC WONDER D158.",
    )
    flags.DEFINE_string(
        "gcs_bucket",
        GCS_BUCKET_NAME,
        "GCS bucket containing staged 2018+ cleaned D158 CSV files.",
    )
    flags.DEFINE_string(
        "gcs_prefix",
        GCS_STAGED_PREFIX,
        "GCS prefix containing staged 2018+ cleaned D158 CSV files.",
    )
    flags.DEFINE_string(
        "output_dir",
        DEFAULT_INPUT_DIR,
        "Directory where synced or downloaded CSV files will be saved.",
    )
    flags.DEFINE_string(
        "states",
        "all",
        "Comma-separated 2-digit FIPS codes of states to download in live "
        "mode (e.g. '01,10'), or 'all'.",
    )
    flags.DEFINE_string(
        "slices",
        "all",
        "Comma-separated D158 slice names to download in live mode "
        "(e.g. 'allcause,icd'), or 'all'.",
    )
    flags.DEFINE_string(
        "years",
        f"2018-{CURRENT_YEAR}",
        f"Year range (e.g. '2018-{CURRENT_YEAR}') or comma-separated years "
        "('2018,2019,2020') for live mode.",
    )
    flags.DEFINE_float(
        "delay",
        3.0,
        "Politeness delay in seconds between successive live HTTP queries.",
    )
    flags.DEFINE_integer(
        "timeout",
        120,
        "HTTP and GCS request timeout in seconds.",
    )
    flags.DEFINE_boolean(
        "skip_existing",
        True,
        "In live mode, skip (slice, state) pairs that already have valid CSV "
        "files covering all requested years in output_dir.",
    )
    flags.DEFINE_integer(
        "batch_size",
        10,
        "Number of live (slice, state) jobs per session before proactively "
        "rotating the CDC WONDER session.",
    )
    flags.DEFINE_float(
        "batch_cooldown",
        20.0,
        "Cooldown delay in seconds between live session batches.",
    )


def parse_year_list(year_str: str) -> List[str]:
    """Parses a year range ('2018-2024') or comma-separated list of years."""
    cleaned = year_str.strip()
    if not cleaned:
        raise ValueError("Year specification must not be empty.")
    if "-" in cleaned and not cleaned.startswith("-"):
        parts = [p.strip() for p in cleaned.split("-")]
        if len(parts) != 2 or not (parts[0].isdigit() and parts[1].isdigit()):
            raise ValueError(f"Invalid year range: {year_str!r}")
        start, end = int(parts[0]), int(parts[1])
        if start > end:
            raise ValueError(
                f"Start year {start} must not exceed end year {end}.")
        return [str(y) for y in range(start, end + 1)]
    years = [y.strip() for y in cleaned.split(",") if y.strip()]
    if not years or any(not y.isdigit() for y in years):
        raise ValueError(f"Invalid year list: {year_str!r}")
    return sorted(set(years), key=int)


def parse_slice_list(slice_str: str) -> List[str]:
    """Parses --slices into an ordered list of validated D158 slice names."""
    cleaned = slice_str.strip()
    if cleaned.lower() == "all":
        return list(SLICE_DEFINITIONS.keys())
    slices = [s.strip() for s in cleaned.split(",") if s.strip()]
    if not slices:
        raise ValueError("Slice specification must not be empty.")
    unknown = [s for s in slices if s not in SLICE_DEFINITIONS]
    if unknown:
        raise ValueError(f"Unknown slice(s): {unknown}. Valid slices: "
                         f"{sorted(SLICE_DEFINITIONS.keys())}")
    return slices


def parse_state_list(state_str: str) -> List[str]:
    """Parses --states into a list of validated 2-digit state FIPS codes."""
    cleaned = state_str.strip()
    if cleaned.lower() == "all":
        return sorted(US_STATES.keys())
    states = [s.strip().zfill(2) for s in cleaned.split(",") if s.strip()]
    if not states:
        raise ValueError("State specification must not be empty.")
    unknown = [s for s in states if s not in US_STATES]
    if unknown:
        raise ValueError(f"Unknown state FIPS code(s): {unknown}")
    return states


def _has_data_rows(file_path: Path) -> bool:
    """Checks whether a CSV file has a valid header and >= 1 data row."""
    if not file_path.exists() or file_path.stat().st_size == 0:
        return False
    try:
        with open(file_path, "r", encoding="utf-8", errors="replace") as f:
            reader = csv.reader(f)
            header = next(reader, None)
            if not header or "County Code" not in header:
                return False
            notes_idx = header.index("Notes") if "Notes" in header else 0
            for row in reader:
                if not row:
                    continue
                if row[0].startswith("---") or (len(row) > 1 and
                                                row[1].startswith("---")):
                    break
                if (len(row) > notes_idx and
                        row[notes_idx].strip().lower() == "total"):
                    continue
                return True
        return False
    except OSError:
        return False


def _is_non_retryable_4xx(exc: Exception) -> bool:
    """Returns True for HTTP 4xx client errors (except 408 Request Timeout)."""
    if not isinstance(exc, requests.HTTPError):
        return False
    response = exc.response
    if response is None:
        return False
    return 400 <= response.status_code < 500 and response.status_code != 408


def _get_rate_limit_wait_seconds(res: requests.Response) -> int:
    """Returns Retry-After seconds if numeric, else CDC WONDER 31-min wait."""
    retry_after = res.headers.get("Retry-After")
    if retry_after and retry_after.isdigit():
        return int(retry_after)
    return RATE_LIMIT_COOLDOWN_SECONDS


def _is_soft_error_body(text: str) -> bool:
    """Returns True if an HTTP 200 body looks like an HTML error or soft 404."""
    snippet = text[:2048].lower()
    if "<html" in snippet or "<!doctype html" in snippet:
        return True
    return "404 not found" in snippet or "page not found" in snippet


def _is_valid_county_tsv(text: str) -> bool:
    """Returns True if text is non-HTML TSV with a 'County Code' header."""
    if not text or _is_soft_error_body(text):
        return False
    first_line = text.splitlines()[0]
    return "County Code" in first_line


def _tsv_has_data_rows(raw_tsv: str) -> bool:
    """Returns True if a CDC WONDER TSV export has >= 1 non-Total data row."""
    reader = csv.reader(io.StringIO(raw_tsv), delimiter="\t")
    header = next(reader, None)
    if not header or "County Code" not in header:
        return False
    notes_idx = header.index("Notes") if "Notes" in header else 0
    for row in reader:
        if not row:
            continue
        first_cell = row[0].strip()
        second_cell = row[1].strip() if len(row) > 1 else ""
        if first_cell.startswith("---") or second_cell.startswith("---"):
            break
        if (len(row) > notes_idx and row[notes_idx].strip().lower() == "total"):
            continue
        return True
    return False


def _summarize_payload(payload: Sequence[Tuple[str, str]]) -> str:
    """Returns a concise, log-safe summary of CDC WONDER POST parameters."""
    interesting_keys = {
        "B_1",
        "B_2",
        "B_3",
        "B_4",
        "B_5",
        "F_D158.V9",
        "F_D158.V1",
        "action-Export Results",
    }
    grouped: Dict[str, List[str]] = {}
    for k, v in payload:
        if k in interesting_keys or (k == "V_D158.V5" and v != "*All*"):
            grouped.setdefault(k, []).append(v)
    return ", ".join(f"{k}={vals if len(vals) > 1 else vals[0]}"
                     for k, vals in sorted(grouped.items()))


def _write_tsv_to_temp_csv(raw_tsv: str, temp_csv_path: str,
                           target_label: str) -> int:
    """Writes a cleaned CDC WONDER TSV export to a temporary CSV file.

    Strips "---" caveat footers and "Notes == Total" summary rows, verifies that
    the header contains "County Code" and at least one county data row exists,
    and cleans up temp_csv_path on any validation or I/O error.

    Args:
        raw_tsv: Raw tab-separated response body from CDC WONDER.
        temp_csv_path: Temporary destination CSV path.
        target_label: Target path label used in error messages.

    Returns:
        Number of county observation data rows written (excluding header).

    Raises:
        ValueError: If the TSV lacks a valid header or contains no data rows.
    """
    parent_dir = os.path.dirname(temp_csv_path)
    if parent_dir:
        Path(parent_dir).mkdir(parents=True, exist_ok=True)
    tsv_reader = csv.reader(io.StringIO(raw_tsv), delimiter="\t")

    header: Optional[List[str]] = None
    notes_idx = 0
    data_row_count = 0

    try:
        with open(temp_csv_path, "w", newline="", encoding="utf-8") as f:
            csv_writer = csv.writer(f)
            for row in tsv_reader:
                if not row:
                    continue
                if row[0].startswith("---") or (len(row) > 1 and
                                                row[1].startswith("---")):
                    break
                if header is None:
                    header = row
                    if "County Code" not in header:
                        raise ValueError(
                            f"TSV header for {target_label} missing "
                            f"'County Code': {header[:5]}")
                    notes_idx = (header.index("Notes")
                                 if "Notes" in header else 0)
                    csv_writer.writerow(header)
                    continue
                if (len(row) > notes_idx and
                        row[notes_idx].strip().lower() == "total"):
                    continue
                csv_writer.writerow(row)
                data_row_count += 1

        if header is None or data_row_count == 0:
            raise ValueError(
                f"Extracted TSV for {target_label} contains no observation "
                f"data rows (data_row_count={data_row_count}).")

        return data_row_count
    except Exception:
        if os.path.exists(temp_csv_path):
            os.unlink(temp_csv_path)
        raise


def save_tsv_as_csv(raw_tsv: str, output_csv_path: str) -> int:
    """Converts a CDC WONDER TSV export to a cleaned CSV atomically.

    Strips "---" caveat footers and "Notes == Total" summary rows, verifies that
    the header contains "County Code" and at least one county data row exists,
    and publishes atomically via a .tmp file and os.replace().

    Args:
        raw_tsv: Raw tab-separated response body from CDC WONDER.
        output_csv_path: Destination CSV path.

    Returns:
        Number of county observation data rows written (excluding header).

    Raises:
        ValueError: If the TSV lacks a valid header or contains no data rows.
    """
    temp_csv_path = f"{output_csv_path}.tmp"
    data_row_count = _write_tsv_to_temp_csv(raw_tsv, temp_csv_path,
                                            output_csv_path)
    try:
        os.replace(temp_csv_path, output_csv_path)
    except Exception:
        if os.path.exists(temp_csv_path):
            os.unlink(temp_csv_path)
        raise
    return data_row_count


@retry(
    tries=3,
    delay=5,
    backoff=2,
    exceptions=TRANSIENT_GCS_EXCEPTIONS,
)
def _list_gcs_csv_blobs(
    bucket: storage.Bucket,
    prefix: str,
    timeout: int = 300,
) -> List[object]:
    """Lists direct-child CSV blobs under a GCS prefix with transient retries."""
    normalized_prefix = f"{prefix.rstrip('/')}/" if prefix.strip("/") else ""
    blobs = []
    for blob in bucket.list_blobs(
            prefix=normalized_prefix,
            delimiter="/",
            timeout=timeout,
    ):
        if blob.name.endswith("/"):
            continue
        if not blob.name.lower().endswith(".csv"):
            continue
        blobs.append(blob)
    return sorted(blobs, key=lambda b: b.name)


@retry(
    tries=3,
    delay=5,
    backoff=2,
    exceptions=TRANSIENT_GCS_EXCEPTIONS,
)
def _download_gcs_blob_atomic(
    blob: object,
    dest_path: Path,
    timeout: int = 300,
) -> None:
    """Downloads a single GCS blob atomically and validates its CSV rows."""
    temp_path = Path(f"{dest_path}.tmp")
    try:
        blob.download_to_filename(str(temp_path), timeout=timeout)
        if not _has_data_rows(temp_path):
            raise ValueError(
                f"Downloaded GCS blob {blob.name} contains no valid county "
                f"observation rows.")
        os.replace(temp_path, dest_path)
    except Exception:
        if temp_path.exists():
            temp_path.unlink()
        raise


def sync_staged_inputs_from_gcs(
    output_dir: str,
    gcs_bucket: str = GCS_BUCKET_NAME,
    gcs_prefix: str = GCS_STAGED_PREFIX,
    timeout: int = 300,
) -> List[str]:
    """Atomically syncs staged 2018+ cleaned D158 CSVs from GCS to output_dir.

    Lists direct child CSV blobs under gs://<gcs_bucket>/<gcs_prefix>/ using
    delimiter="/", downloads each atomically via .tmp + os.replace(), verifies
    each file has valid county rows, and removes stale local CSV files in
    output_dir that are not present in GCS.

    Args:
        output_dir: Local destination directory (typically input_files/).
        gcs_bucket: Source GCS bucket name.
        gcs_prefix: Source GCS prefix containing staged cleaned CSVs.
        timeout: Per-request GCS timeout in seconds.

    Returns:
        Sorted list of synced local CSV file paths.

    Raises:
        FileNotFoundError: If no staged CSV blobs exist under the GCS prefix.
        ValueError: If a GCS blob filename is unsafe/duplicate or empty CSV.
        google.api_core.exceptions.GoogleAPIError: If GCS access fails.
    """
    dest_dir = Path(output_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    normalized_prefix = gcs_prefix.strip("/")
    source_uri = f"gs://{gcs_bucket}/{normalized_prefix}/"
    logging.info("Syncing staged 2018+ D158 CSVs from %s to %s", source_uri,
                 dest_dir)

    client = storage.Client()
    bucket = client.bucket(gcs_bucket)
    blobs = _list_gcs_csv_blobs(bucket, normalized_prefix, timeout=timeout)
    if not blobs:
        raise FileNotFoundError(
            f"No staged CSV files found under {source_uri}. "
            f"Run download.py --refresh_live=True and stage outputs to GCS "
            f"before running semi-automated sync.")

    synced_filenames = set()
    synced_paths: List[str] = []
    for blob in blobs:
        filename = os.path.basename(blob.name)
        if not filename or filename in (".", ".."):
            raise ValueError(f"Unsafe GCS blob filename: {blob.name!r}")
        if filename in synced_filenames:
            raise ValueError(
                f"Duplicate basename {filename!r} encountered under "
                f"{source_uri} (blob: {blob.name}).")
        dest_path = dest_dir / filename
        blob_uri = f"gs://{gcs_bucket}/{blob.name}"
        logging.info("GET %s -> %s", blob_uri, dest_path)
        _download_gcs_blob_atomic(blob, dest_path, timeout=timeout)
        synced_filenames.add(filename)
        synced_paths.append(str(dest_path))

    # Remove stale local CSV files that are no longer in GCS.
    removed_stale = 0
    for local_csv in sorted(dest_dir.glob("*.csv")):
        if local_csv.name not in synced_filenames:
            logging.info("Removing stale local CSV file: %s", local_csv)
            local_csv.unlink()
            removed_stale += 1

    logging.info(
        "GCS sync complete from %s: synced %d CSV file(s), removed %d stale "
        "local file(s).",
        source_uri,
        len(synced_paths),
        removed_stale,
    )
    return sorted(synced_paths)


class CdcWonderMortalityDownloader:
    """Automates CDC WONDER D158 sessions and county-level slice queries."""

    def __init__(
        self,
        landing_url: str = DEFAULT_LANDING_URL,
        timeout: int = 120,
        delay: float = 3.0,
    ):
        self.landing_url = landing_url
        self.timeout = timeout
        self.delay = delay
        self.session = self._create_session()
        self.action_url: Optional[str] = None
        self.base_post_data: List[Tuple[str, str]] = []
        self.available_years: List[str] = []

    def _create_session(self) -> requests.Session:
        """Creates a requests.Session with pooling and 5xx HTTP retries."""
        session = requests.Session()
        session.headers.update({
            "User-Agent": ("Mozilla/5.0 (DataCommons CDC Importer; contact:"
                           " support@datacommons.org)")
        })
        retries = Retry(
            total=3,
            backoff_factor=1,
            status_forcelist=[500, 502, 503, 504],
            raise_on_status=False,
        )
        adapter = HTTPAdapter(max_retries=retries)
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        return session

    def init_session(self, max_attempts: int = 3) -> None:
        """Agrees to WONDER terms, caches form defaults, and discovers years."""
        for attempt in range(1, max_attempts + 1):
            if hasattr(self, "session") and self.session:
                try:
                    self.session.close()
                except OSError:
                    pass
            self.session = self._create_session()
            self.action_url = None
            self.base_post_data = []

            try:
                logging.info(
                    "GET %s (initializing CDC WONDER D158 session, "
                    "attempt %d/%d)",
                    self.landing_url,
                    attempt,
                    max_attempts,
                )
                res = self.session.get(self.landing_url, timeout=self.timeout)
                logging.info("GET %s -> HTTP %d", self.landing_url,
                             res.status_code)
                if res.status_code == 429:
                    if attempt == max_attempts:
                        res.raise_for_status()
                    wait_seconds = _get_rate_limit_wait_seconds(res)
                    logging.warning(
                        "HTTP 429 on landing page %s. Sleeping %d seconds "
                        "(%d min) before retrying session init (%d/%d)...",
                        self.landing_url,
                        wait_seconds,
                        wait_seconds // 60,
                        attempt,
                        max_attempts,
                    )
                    time.sleep(wait_seconds)
                    continue
                res.raise_for_status()

                soup = BeautifulSoup(res.text, "html.parser")
                form = soup.find("form", id="wonderform")
                if not form or not form.get("action"):
                    raise ValueError(f"Could not find initial wonderform on "
                                     f"{self.landing_url}.")

                action = urljoin(self.landing_url, form.get("action"))
                agree_inputs = [(inp.get("name"), inp.get("value", ""))
                                for inp in form.find_all("input")
                                if inp.get("name")]
                agree_inputs.append(("action-I Agree", "I Agree"))

                logging.info("POST %s (submitting Data Use Agreement)", action)
                res_agree = self.session.post(action,
                                              data=agree_inputs,
                                              timeout=self.timeout)
                logging.info("POST %s -> HTTP %d", action,
                             res_agree.status_code)
                if res_agree.status_code == 429:
                    if attempt == max_attempts:
                        res_agree.raise_for_status()
                    wait_seconds = _get_rate_limit_wait_seconds(res_agree)
                    logging.warning(
                        "HTTP 429 submitting agreement to %s. Sleeping %d "
                        "seconds (%d min) before retrying session init "
                        "(%d/%d)...",
                        action,
                        wait_seconds,
                        wait_seconds // 60,
                        attempt,
                        max_attempts,
                    )
                    time.sleep(wait_seconds)
                    continue
                res_agree.raise_for_status()

                soup_req = BeautifulSoup(res_agree.text, "html.parser")
                form_req = soup_req.find("form", id="wonderform")
                if not form_req or not form_req.get("action"):
                    raise ValueError(
                        f"Could not find request wonderform after agreement at "
                        f"{action}.")

                self.action_url = urljoin(self.landing_url,
                                          form_req.get("action"))

                # Extract pre-populated form defaults.
                self.base_post_data = []
                for el in form_req.find_all(["input", "select", "textarea"]):
                    name = el.get("name")
                    if not name:
                        continue
                    if el.name == "input":
                        itype = el.get("type", "text").lower()
                        if itype in ("submit", "button", "reset", "image"):
                            continue
                        if itype in ("checkbox", "radio"):
                            if el.has_attr("checked"):
                                self.base_post_data.append(
                                    (name, el.get("value", "on")))
                        else:
                            self.base_post_data.append(
                                (name, el.get("value", "")))
                    elif el.name == "select":
                        selected_opts = [
                            opt for opt in el.find_all("option")
                            if opt.has_attr("selected")
                        ]
                        if selected_opts:
                            for opt in selected_opts:
                                self.base_post_data.append(
                                    (name, opt.get("value", "")))
                        elif not el.has_attr("multiple"):
                            first_opt = el.find("option")
                            if first_opt:
                                self.base_post_data.append(
                                    (name, first_opt.get("value", "")))
                    elif el.name == "textarea":
                        self.base_post_data.append((name, el.text or ""))

                # Auto-discover published years from F_D158.V1 dropdown.
                self.available_years = []
                year_select = form_req.find("select",
                                            attrs={"name": "F_D158.V1"})
                if year_select:
                    for opt in year_select.find_all("option"):
                        val = opt.get("value", "").strip()
                        if val.isdigit():
                            self.available_years.append(val)
                if not self.available_years:
                    raise ValueError(
                        f"Could not discover published D158 years from "
                        f"F_D158.V1 at {self.action_url}.")
                logging.info("Discovered available D158 years on WONDER: %s",
                             self.available_years)

                logging.info("Established CDC WONDER D158 session: %s",
                             self.action_url)
                return

            except requests.RequestException as e:
                if _is_non_retryable_4xx(e):
                    raise
                logging.warning(
                    "CDC WONDER session init failed (attempt %d/%d): %s",
                    attempt,
                    max_attempts,
                    e,
                )
                if attempt == max_attempts:
                    raise
                time.sleep(5 * (2**(attempt - 1)))

    def filter_available_years(self, years: List[str]) -> List[str]:
        """Filters requested years against years published on F_D158.V1.

        Raises:
            ValueError: If none of the requested years exist on CDC WONDER.
        """
        if not self.available_years:
            return years
        valid_years = [y for y in years if y in self.available_years]
        if not valid_years:
            raise ValueError(
                f"None of the requested years {years} exist on CDC WONDER "
                f"(available: {self.available_years}).")
        if len(valid_years) < len(years):
            dropped = [y for y in years if y not in self.available_years]
            logging.info(
                "Filtered out unpublished years %s; querying available "
                "years: %s",
                dropped,
                valid_years,
            )
        return valid_years

    def _build_post_data(
        self,
        slice_name: str,
        state_fips: str,
        years: Optional[List[str]] = None,
        age_groups: Optional[Sequence[str]] = None,
    ) -> List[Tuple[str, str]]:
        """Constructs D158 export POST payload for one county slice."""
        if slice_name not in SLICE_DEFINITIONS:
            raise ValueError(f"Unknown D158 slice: {slice_name!r}")

        group_bys = list(SLICE_DEFINITIONS[slice_name])
        padded_group_bys = group_bys + ["*None*"] * (5 - len(group_bys))
        group_map = {f"B_{idx + 1}": padded_group_bys[idx] for idx in range(5)}

        query_data: List[Tuple[str, str]] = []
        for k, v in self.base_post_data:
            if k in group_map:
                query_data.append((k, group_map[k]))
            elif k == "F_D158.V9":
                query_data.append((k, state_fips))
            elif k == "F_D158.V1":
                if not years:
                    query_data.append((k, v))
            elif k == "V_D158.V5":
                if not age_groups:
                    query_data.append((k, v))
            else:
                query_data.append((k, v))

        if years:
            for y in years:
                query_data.append(("F_D158.V1", y))
        if age_groups:
            for code in age_groups:
                query_data.append(("V_D158.V5", code))

        query_data.append(("action-Export Results", "Export Results"))
        return query_data

    def execute_query(
        self,
        slice_name: str,
        state_fips: str,
        years: Optional[List[str]] = None,
        age_groups: Optional[Sequence[str]] = None,
        max_retries: int = 5,
        max_recovery_attempts: int = 2,
    ) -> str:
        """Executes a D158 export POST with 429 cooldown and session renewal.

        Uses separate budgets for transient network/5xx retries (max_retries)
        and HTTP 429 / session-expiry renewals (max_recovery_attempts). Renews
        the stateful CDC WONDER session after HTTP 400 "too much data" and
        before transient RequestException retries while failing fast on
        permanent 4xx errors and exhausted recovery/retry attempts.
        """
        payload: List[Tuple[str, str]] = []
        payload_summary = ""
        attempt = 0
        recovery_count = 0

        while attempt < max_retries:
            attempt += 1
            try:
                if not self.action_url or not self.base_post_data:
                    self.init_session()
                    payload = []
                if not payload:
                    payload = self._build_post_data(slice_name,
                                                    state_fips,
                                                    years,
                                                    age_groups=age_groups)
                    payload_summary = _summarize_payload(payload)
                logging.info(
                    "POST %s | slice=%s (%s; attempt %d/%d, recovery %d/%d)",
                    self.action_url,
                    slice_name,
                    payload_summary,
                    attempt,
                    max_retries,
                    recovery_count,
                    max_recovery_attempts,
                )
                res = self.session.post(self.action_url,
                                        data=payload,
                                        timeout=self.timeout)
                logging.info(
                    "POST %s -> HTTP %d (bytes=%d) | slice=%s state=%s "
                    "years=%s",
                    self.action_url,
                    res.status_code,
                    len(res.text or ""),
                    slice_name,
                    state_fips,
                    years,
                )

                if res.status_code == 429:
                    if recovery_count >= max_recovery_attempts:
                        res.raise_for_status()
                    recovery_count += 1
                    attempt -= 1
                    wait_seconds = _get_rate_limit_wait_seconds(res)
                    logging.warning(
                        "HTTP 429 (Too Many Requests) for slice=%s state=%s. "
                        "Sleeping %d seconds (%d min) for CDC WONDER block to "
                        "clear (recovery %d/%d)...",
                        slice_name,
                        state_fips,
                        wait_seconds,
                        wait_seconds // 60,
                        recovery_count,
                        max_recovery_attempts,
                    )
                    time.sleep(wait_seconds)
                    self.init_session()
                    payload = self._build_post_data(slice_name,
                                                    state_fips,
                                                    years,
                                                    age_groups=age_groups)
                    continue

                body_lower = (res.text or "").lower()
                if res.status_code in (
                        401, 403) or ("session has expired" in body_lower or
                                      "session timeout" in body_lower):
                    if recovery_count >= max_recovery_attempts:
                        if res.status_code in (401, 403):
                            res.raise_for_status()
                        raise RuntimeError(
                            f"CDC WONDER session expired after "
                            f"{max_recovery_attempts} renewal(s) for "
                            f"slice={slice_name} state={state_fips} "
                            f"years={years}.")
                    recovery_count += 1
                    attempt -= 1
                    logging.warning(
                        "Session rejected/expired (HTTP %d) for slice=%s "
                        "state=%s. Renewing CDC WONDER session "
                        "(recovery %d/%d)...",
                        res.status_code,
                        slice_name,
                        state_fips,
                        recovery_count,
                        max_recovery_attempts,
                    )
                    self.init_session()
                    payload = self._build_post_data(slice_name,
                                                    state_fips,
                                                    years,
                                                    age_groups=age_groups)
                    continue

                if res.status_code == 400 and ("too much data" in body_lower or
                                               "simplify your filters"
                                               in body_lower):
                    logging.warning(
                        "HTTP 400 'too much data' for slice=%s (%s); renewing "
                        "session and returning body for caller partitioning.",
                        slice_name,
                        payload_summary,
                    )
                    try:
                        self.init_session()
                    except Exception as init_err:
                        logging.warning(
                            "Session renewal after HTTP 400 failed: %s",
                            init_err,
                        )
                        self.action_url = None
                    return res.text

                res.raise_for_status()
                return res.text

            except requests.RequestException as e:
                logging.warning(
                    "POST failed for slice=%s (%s; attempt %d/%d): %s",
                    slice_name,
                    payload_summary,
                    attempt,
                    max_retries,
                    e,
                )
                if _is_non_retryable_4xx(e) or attempt >= max_retries:
                    raise
                time.sleep(self.delay * attempt)
                try:
                    self.init_session()
                    payload = self._build_post_data(slice_name,
                                                    state_fips,
                                                    years,
                                                    age_groups=age_groups)
                except Exception as init_err:
                    logging.warning(
                        "Session renewal after request error failed: %s",
                        init_err,
                    )
                    self.action_url = None

        raise RuntimeError(
            f"Failed to fetch D158 slice={slice_name} state={state_fips} "
            f"years={years} after {max_retries} attempts.")

    def download_state_slice(
        self,
        slice_name: str,
        state_fips: str,
        years: List[str],
    ) -> List[Tuple[str, str]]:
        """Downloads one (slice, state) across years with multi-tier fallback.

        Automatically falls back from full year range -> 2-year chunks ->
        1-year chunks -> multi-value Ten-Year Age Group buckets (V_D158.V5)
        for slices grouping by D158.V5 whenever CDC WONDER returns a 75k-row
        cap error, HTML error page, or gateway timeout.
        """
        state_name = US_STATES.get(state_fips, f"FIPS-{state_fips}")
        if self.available_years:
            years = self.filter_available_years(years)
        if years and all(y.isdigit() for y in years):
            years = sorted(set(years), key=int)
        results: List[Tuple[str, str]] = []
        need_partitioning = (slice_name in HEAVY_SLICES and
                             state_fips in LARGE_STATES)

        is_full_year_range = (len(years) > 1 and bool(self.available_years) and
                              set(self.available_years).issubset(set(years)))
        is_contiguous = (len(years) > 1 and all(y.isdigit() for y in years) and
                         int(years[-1]) - int(years[0]) + 1 == len(years))

        if not need_partitioning:
            if len(years) == 1:
                need_partitioning = True
            elif is_full_year_range or is_contiguous:
                full_label = ("all" if is_full_year_range else
                              f"{years[0]}_{years[-1]}")
                logging.info(
                    "Querying year range %s (label=%s) for slice=%s state=%s "
                    "(%s)...",
                    years,
                    full_label,
                    slice_name,
                    state_fips,
                    state_name,
                )
                try:
                    tsv_text = self.execute_query(slice_name,
                                                  state_fips,
                                                  years,
                                                  max_retries=1)
                    if _is_valid_county_tsv(tsv_text):
                        results.append((full_label, tsv_text))
                        time.sleep(self.delay)
                        return results
                    logging.warning(
                        "Non-TSV response for slice=%s state=%s (likely >75k "
                        "rows or error page). Falling back to year chunks.",
                        slice_name,
                        state_name,
                    )
                    need_partitioning = True
                except (requests.RequestException, ValueError,
                        RuntimeError) as e:
                    if _is_non_retryable_4xx(e):
                        raise
                    logging.warning(
                        "Full-range query failed for slice=%s state=%s (%s). "
                        "Falling back to year chunks.",
                        slice_name,
                        state_name,
                        e,
                    )
                    need_partitioning = True
            else:
                need_partitioning = True

        use_single_years = (
            (len(years) <= 2) or
            (slice_name in HEAVY_SLICES and state_fips in SINGLE_YEAR_STATES) or
            (slice_name in SINGLE_YEAR_SLICES_ON_LARGE_STATES and
             state_fips in LARGE_STATES))
        can_age_split = "D158.V5" in SLICE_DEFINITIONS[slice_name]
        use_age_buckets = False
        idx = 0
        while idx < len(years):
            can_pair_next = (not use_single_years and (idx + 1 < len(years)) and
                             years[idx].isdigit() and
                             years[idx + 1].isdigit() and
                             int(years[idx + 1]) == int(years[idx]) + 1)
            if can_pair_next:
                year_chunk = years[idx:idx + 2]
                chunk_label = f"{year_chunk[0]}_{year_chunk[-1]}"
                logging.info("Querying chunk %s for slice=%s state=%s...",
                             chunk_label, slice_name, state_name)
                time.sleep(self.delay)
                chunk_tsv = ""
                chunk_ok = False
                try:
                    chunk_tsv = self.execute_query(slice_name,
                                                   state_fips,
                                                   year_chunk,
                                                   max_retries=2)
                    if _is_valid_county_tsv(chunk_tsv):
                        chunk_ok = True
                    else:
                        logging.warning(
                            "Chunk %s for slice=%s state=%s was not TSV. "
                            "Splitting into single years.",
                            chunk_label,
                            slice_name,
                            state_name,
                        )
                except (requests.RequestException, ValueError,
                        RuntimeError) as e:
                    if _is_non_retryable_4xx(e):
                        raise
                    logging.warning(
                        "Chunk %s for slice=%s state=%s failed (%s). "
                        "Splitting into single years.",
                        chunk_label,
                        slice_name,
                        state_name,
                        e,
                    )

                if chunk_ok:
                    results.append((chunk_label, chunk_tsv))
                    idx += 2
                    continue
                use_single_years = True

            single_year = years[idx]
            if not use_age_buckets:
                logging.info("Querying single year %s for slice=%s state=%s...",
                             single_year, slice_name, state_name)
                time.sleep(self.delay)
                try:
                    sy_text = self.execute_query(
                        slice_name,
                        state_fips,
                        [single_year],
                        max_retries=2 if can_age_split else 5,
                    )
                    if _is_valid_county_tsv(sy_text):
                        results.append((single_year, sy_text))
                        idx += 1
                        continue
                    if not can_age_split:
                        raise ValueError(
                            f"Failed to query TSV for slice={slice_name} "
                            f"state={state_name} ({state_fips}) single year "
                            f"{single_year}.")
                    logging.warning(
                        "Single-year query %s for slice=%s state=%s was not "
                        "valid TSV; falling back to age-group buckets.",
                        single_year,
                        slice_name,
                        state_name,
                    )
                except (requests.RequestException, ValueError,
                        RuntimeError) as e:
                    if _is_non_retryable_4xx(e) or not can_age_split:
                        raise
                    logging.warning(
                        "Single-year query %s for slice=%s state=%s failed "
                        "(%s); falling back to age-group buckets.",
                        single_year,
                        slice_name,
                        state_name,
                        e,
                    )

                use_age_buckets = True
                try:
                    self.init_session()
                except Exception as init_err:
                    logging.warning(
                        "Session renewal before age-bucket fallback failed: %s",
                        init_err,
                    )
                    self.action_url = None

            for bucket_label, age_codes in AGE_GROUP_FALLBACK_BUCKETS:
                logging.info(
                    "Querying single year %s bucket=%s (%s) for slice=%s "
                    "state=%s...",
                    single_year,
                    bucket_label,
                    age_codes,
                    slice_name,
                    state_name,
                )
                time.sleep(self.delay)
                bucket_tsv = self.execute_query(
                    slice_name,
                    state_fips,
                    [single_year],
                    age_groups=age_codes,
                )
                if not _is_valid_county_tsv(bucket_tsv):
                    raise ValueError(
                        f"Failed to query TSV for slice={slice_name} "
                        f"state={state_name} ({state_fips}) single year "
                        f"{single_year} bucket={bucket_label} "
                        f"(ages={age_codes}).")
                if not _tsv_has_data_rows(bucket_tsv):
                    logging.info(
                        "Age bucket %s (%s) for slice=%s state=%s year=%s "
                        "returned 0 county observation rows; recording "
                        "empty-bucket marker.",
                        bucket_label,
                        age_codes,
                        slice_name,
                        state_name,
                        single_year,
                    )
                    results.append((f"{single_year}_{bucket_label}", ""))
                    continue
                results.append((f"{single_year}_{bucket_label}", bucket_tsv))
            idx += 1

        return results


def _get_state_slice_csv_files(
    output_dir: str,
    slice_name: str,
    state_fips: str,
) -> List[Path]:
    """Returns CSV files in output_dir for an exact (slice_name, state_fips)."""
    base_dir = Path(output_dir)
    if not base_dir.exists():
        return []
    prefix = f"cdc_mortality_{slice_name}_{state_fips}"
    pattern = re.compile(
        rf"^{re.escape(prefix)}(?:_\d{{4}}(?:_\d{{4}}|_a\d+)?)?\.csv$")
    return sorted(
        p for p in base_dir.glob(f"{prefix}*.csv") if pattern.match(p.name))


def _get_state_slice_empty_marker_files(
    output_dir: str,
    slice_name: str,
    state_fips: str,
) -> List[Path]:
    """Returns verified empty age-bucket markers for (slice_name, state_fips)."""
    base_dir = Path(output_dir)
    if not base_dir.exists():
        return []
    prefix = f"cdc_mortality_{slice_name}_{state_fips}"
    pattern = re.compile(rf"^{re.escape(prefix)}_\d{{4}}_a\d+\.empty$")
    return sorted(
        p for p in base_dir.glob(f"{prefix}*.empty") if pattern.match(p.name))


def _find_year_col_idx(header: Sequence[str]) -> int:
    """Returns the column index for Year Code / Year in a WONDER CSV header."""
    if "Year Code" in header:
        return header.index("Year Code")
    if "Year" in header:
        return header.index("Year")
    return 1


def _get_csv_years(csv_path: Path) -> Optional[Set[str]]:
    """Returns the set of non-empty year values present in a WONDER CSV."""
    found_years: Set[str] = set()
    try:
        with open(csv_path, "r", encoding="utf-8", errors="replace") as f:
            reader = csv.reader(f)
            header = next(reader, None)
            if not header or "County Code" not in header:
                return None
            notes_idx = header.index("Notes") if "Notes" in header else 0
            year_col_idx = _find_year_col_idx(header)
            for row in reader:
                if not row:
                    continue
                if row[0].startswith("---") or (len(row) > 1 and
                                                row[1].startswith("---")):
                    break
                if (len(row) > notes_idx and
                        row[notes_idx].strip().lower() == "total"):
                    continue
                if len(row) > year_col_idx:
                    year_val = row[year_col_idx].strip()
                    if year_val:
                        found_years.add(year_val)
    except OSError:
        return None
    return found_years


def _write_csv_rows_atomic(
    dest_path: Path,
    header: Sequence[str],
    rows: Sequence[Sequence[str]],
) -> None:
    """Atomically writes CSV header and rows to dest_path via a .tmp file."""
    tmp_path = Path(f"{dest_path}.tmp")
    try:
        with open(tmp_path, "w", encoding="utf-8", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(header)
            writer.writerows(rows)
        os.replace(tmp_path, dest_path)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


def _prune_csv_years(
    csv_path: Path,
    prefix: str,
    years_to_remove: Set[str],
    rename_by_remaining: bool,
) -> None:
    """Removes rows for years_to_remove from csv_path, preserving other years."""
    with open(csv_path, "r", encoding="utf-8", errors="replace") as f:
        reader = csv.reader(f)
        header = next(reader, None)
        if not header:
            csv_path.unlink()
            return
        year_col_idx = _find_year_col_idx(header)
        kept_rows: List[List[str]] = []
        kept_by_year: Dict[str, List[List[str]]] = {}
        removed_any = False
        for row in reader:
            if not row:
                continue
            year_val = (row[year_col_idx].strip()
                        if len(row) > year_col_idx else "")
            if year_val in years_to_remove:
                removed_any = True
                continue
            kept_rows.append(row)
            if year_val:
                kept_by_year.setdefault(year_val, []).append(row)

    if not kept_rows:
        csv_path.unlink()
        return

    if not rename_by_remaining:
        if removed_any:
            _write_csv_rows_atomic(csv_path, header, kept_rows)
        return

    rem_years = sorted(kept_by_year.keys())
    if len(rem_years) == 1:
        target = csv_path.parent / f"{prefix}_{rem_years[0]}.csv"
        _write_csv_rows_atomic(target, header, kept_rows)
        if target != csv_path:
            csv_path.unlink()
    elif (rem_years and all(y.isdigit() for y in rem_years) and
          int(rem_years[-1]) - int(rem_years[0]) + 1 == len(rem_years)):
        target = (csv_path.parent /
                  f"{prefix}_{rem_years[0]}_{rem_years[-1]}.csv")
        _write_csv_rows_atomic(target, header, kept_rows)
        if target != csv_path:
            csv_path.unlink()
    else:
        written_targets: Set[Path] = set()
        for yr in rem_years:
            target = csv_path.parent / f"{prefix}_{yr}.csv"
            _write_csv_rows_atomic(target, header, kept_by_year[yr])
            written_targets.add(target)
        if csv_path not in written_targets:
            csv_path.unlink()


def _purge_stale_state_slice_files(
    output_dir: str,
    slice_name: str,
    state_fips: str,
    years: Optional[Sequence[str]] = None,
    purge_all: bool = True,
    keep_names: Optional[Set[str]] = None,
) -> None:
    """Removes or prunes superseded CSV files for one (slice_name, state_fips).

    When purge_all is True (e.g. a full-range combined CSV was published), all
    other CSV files for this (slice, state) are unlinked. When purge_all is
    False and years is provided (partial or single-year refresh), only rows and
    chunks covering the refreshed years are pruned/removed while prior years
    remain intact. Propagates OSError so stale and fresh chunks never silently
    coexist.
    """
    prefix = f"cdc_mortality_{slice_name}_{state_fips}"
    year_set = set(years or ())
    protected = keep_names or set()
    for stale_file in _get_state_slice_csv_files(output_dir, slice_name,
                                                 state_fips):
        if stale_file.name in protected:
            continue
        if not purge_all and year_set:
            if stale_file.name == f"{prefix}.csv":
                _prune_csv_years(
                    stale_file,
                    prefix,
                    year_set,
                    rename_by_remaining=False,
                )
                continue
            range_match = re.search(r"_(\d{4})_(\d{4})\.csv$", stale_file.name)
            yr_match = re.search(r"_(\d{4})(?:_a\d+)?\.csv$", stale_file.name)
            if range_match:
                s_yr = int(range_match.group(1))
                e_yr = int(range_match.group(2))
                range_years = {str(yr) for yr in range(s_yr, e_yr + 1)}
                if not (range_years & year_set):
                    continue
                if not range_years.issubset(year_set):
                    _prune_csv_years(
                        stale_file,
                        prefix,
                        year_set,
                        rename_by_remaining=True,
                    )
                    continue
            elif yr_match and yr_match.group(1) not in year_set:
                continue
        stale_file.unlink()

    for stale_marker in _get_state_slice_empty_marker_files(
            output_dir, slice_name, state_fips):
        if stale_marker.name in protected:
            continue
        if not purge_all and year_set:
            yr_match = re.search(r"_(\d{4})_a\d+\.empty$", stale_marker.name)
            if yr_match and yr_match.group(1) not in year_set:
                continue
        stale_marker.unlink()


def is_state_slice_downloaded(
    output_dir: str,
    slice_name: str,
    state_fips: str,
    years: Optional[List[str]] = None,
) -> bool:
    """Checks if valid CSV files exist covering all requested years."""
    matches = _get_state_slice_csv_files(output_dir, slice_name, state_fips)
    empty_markers = _get_state_slice_empty_marker_files(output_dir, slice_name,
                                                        state_fips)
    if not matches and not empty_markers:
        return False

    single_file = Path(
        output_dir) / f"cdc_mortality_{slice_name}_{state_fips}.csv"
    single_file_years: Set[str] = set()
    if single_file.exists():
        if not _has_data_rows(single_file):
            return False
        parsed_years = _get_csv_years(single_file)
        if not parsed_years:
            return False
        single_file_years = parsed_years

    chunk_files = [f for f in matches if f.name != single_file.name]
    if not years:
        return (bool(single_file_years) or
                any(_has_data_rows(f) for f in chunk_files) or
                bool(empty_markers))

    # Detect duplicate overlap between combined <prefix>.csv and year chunks.
    if single_file_years and (chunk_files or empty_markers):
        for path in chunk_files:
            range_match = re.search(r"_(\d{4})_(\d{4})\.csv$", path.name)
            yr_match = re.search(r"_(\d{4})(?:_a\d+)?\.csv$", path.name)
            if range_match:
                s_yr = int(range_match.group(1))
                e_yr = int(range_match.group(2))
                if any(
                        str(yr) in single_file_years
                        for yr in range(s_yr, e_yr + 1)):
                    return False
            elif yr_match and yr_match.group(1) in single_file_years:
                return False
        for marker in empty_markers:
            yr_match = re.search(r"_(\d{4})_a\d+\.empty$", marker.name)
            if yr_match and yr_match.group(1) in single_file_years:
                return False

    for year in years:
        if year in single_file_years:
            continue
        year_covered = False
        age_buckets_found = set()
        for path in chunk_files:
            if not _has_data_rows(path):
                continue
            age_match = re.search(rf"_{re.escape(year)}_(a\d+)\.csv$",
                                  path.name)
            if age_match:
                age_buckets_found.add(age_match.group(1))
                continue
            if path.name.endswith(f"_{year}.csv"):
                year_covered = True
                break
            range_match = re.search(r"_(\d{4})_(\d{4})\.csv$", path.name)
            if range_match and year.isdigit():
                start_yr = int(range_match.group(1))
                end_yr = int(range_match.group(2))
                if start_yr <= int(year) <= end_yr:
                    year_covered = True
                    break
        if not year_covered:
            for marker in empty_markers:
                age_match = re.search(rf"_{re.escape(year)}_(a\d+)\.empty$",
                                      marker.name)
                if age_match:
                    age_buckets_found.add(age_match.group(1))
        if not year_covered and REQUIRED_AGE_BUCKET_LABELS.issubset(
                age_buckets_found):
            year_covered = True
        if not year_covered:
            return False
    return True


def download_live_mortality_data(
    states: List[str],
    slices: List[str],
    years: List[str],
    output_dir: str,
    delay: float = 3.0,
    timeout: int = 120,
    skip_existing: bool = True,
    batch_size: int = 10,
    batch_cooldown: float = 20.0,
) -> None:
    """Scrapes all requested D158 county slices across states into output_dir."""
    os.makedirs(output_dir, exist_ok=True)
    downloader = CdcWonderMortalityDownloader(timeout=timeout, delay=delay)

    jobs = [(slice_name, state_fips)
            for slice_name in slices
            for state_fips in states]
    total_jobs = len(jobs)
    total_files = 0
    total_rows = 0
    jobs_in_batch = 0
    failed_items: List[str] = []

    for idx, (slice_name, state_fips) in enumerate(jobs, start=1):
        state_name = US_STATES.get(state_fips, f"FIPS-{state_fips}")

        if skip_existing and is_state_slice_downloaded(
                output_dir, slice_name, state_fips, years=years):
            logging.info(
                "[%d/%d] Skipping slice=%s state=%s (%s): valid CSVs exist.",
                idx,
                total_jobs,
                slice_name,
                state_name,
                state_fips,
            )
            continue

        if downloader.action_url is None:
            downloader.init_session()
            years = downloader.filter_available_years(years)
            if skip_existing and is_state_slice_downloaded(
                    output_dir, slice_name, state_fips, years=years):
                logging.info(
                    "[%d/%d] Skipping slice=%s state=%s (%s) after year "
                    "discovery (%s).",
                    idx,
                    total_jobs,
                    slice_name,
                    state_name,
                    state_fips,
                    years,
                )
                continue

        logging.info(
            "[%d/%d] Downloading slice=%s state=%s (FIPS %s) "
            "(session batch %d/%d)...",
            idx,
            total_jobs,
            slice_name,
            state_name,
            state_fips,
            jobs_in_batch + 1,
            batch_size,
        )

        job_succeeded = False
        staged_chunks: List[Tuple[Path, Path, int]] = []
        try:
            results = downloader.download_state_slice(slice_name, state_fips,
                                                      years)
            if not results:
                raise ValueError(f"No results returned for slice={slice_name} "
                                 f"state={state_name} ({state_fips}).")

            # Stage and validate every chunk to .tmp before publishing any file
            # or removing previously valid CSVs for this (slice, state).
            for chunk_label, tsv_data in results:
                is_empty_age_bucket = (tsv_data == "" and bool(
                    re.match(r"^\d{4}_a\d+$", chunk_label)))
                if is_empty_age_bucket:
                    filename = (f"cdc_mortality_{slice_name}_{state_fips}_"
                                f"{chunk_label}.empty")
                    final_path = Path(output_dir) / filename
                    temp_path = Path(f"{final_path}.tmp")
                    temp_path.write_text("verified_empty_age_bucket\n",
                                         encoding="utf-8")
                    staged_chunks.append((temp_path, final_path, 0))
                    continue
                if chunk_label == "all":
                    filename = f"cdc_mortality_{slice_name}_{state_fips}.csv"
                else:
                    filename = (f"cdc_mortality_{slice_name}_{state_fips}_"
                                f"{chunk_label}.csv")
                final_path = Path(output_dir) / filename
                temp_path = Path(f"{final_path}.tmp")
                rows = _write_tsv_to_temp_csv(tsv_data, str(temp_path),
                                              str(final_path))
                staged_chunks.append((temp_path, final_path, rows))

            published_names = set()
            for temp_path, final_path, rows in staged_chunks:
                os.replace(temp_path, final_path)
                published_names.add(final_path.name)
                if final_path.suffix == ".empty":
                    logging.info(
                        "Recorded verified empty age-bucket marker %s.",
                        final_path.name)
                else:
                    total_files += 1
                    total_rows += rows
                    logging.info("Saved %s (%d data rows).", final_path.name,
                                 rows)

            # Remove or prune superseded files for this exact (slice, state)
            # only after all new chunks have been published; propagate OSError
            # so stale and fresh chunks never silently coexist.
            purge_all = any(lbl == "all" for lbl, _ in results)
            _purge_stale_state_slice_files(
                output_dir,
                slice_name,
                state_fips,
                years=years,
                purge_all=purge_all,
                keep_names=published_names,
            )

            jobs_in_batch += 1
            job_succeeded = True

        except Exception as e:
            for temp_path, _, _ in staged_chunks:
                if temp_path.exists():
                    try:
                        temp_path.unlink()
                    except OSError:
                        pass
            logging.error(
                "Failed downloading slice=%s state=%s (FIPS %s): %s",
                slice_name,
                state_name,
                state_fips,
                e,
            )
            failed_items.append(f"{slice_name}:{state_name}({state_fips})")
            is_rate_limit = (isinstance(e, requests.HTTPError) and
                             e.response is not None and
                             e.response.status_code == 429)
            if is_rate_limit:
                downloader.action_url = None
            else:
                try:
                    downloader.init_session()
                except Exception as init_err:
                    logging.warning("Session renewal after failure failed: %s",
                                    init_err)
                    downloader.action_url = None

        if job_succeeded and jobs_in_batch >= batch_size and idx < total_jobs:
            logging.info(
                "Completed %d live jobs in batch. Sleeping %.1fs and rotating "
                "session...",
                jobs_in_batch,
                batch_cooldown,
            )
            time.sleep(batch_cooldown)
            jobs_in_batch = 0
            try:
                downloader.init_session()
            except Exception as init_err:
                logging.warning("Proactive session rotation failed: %s",
                                init_err)
                downloader.action_url = None

    logging.info(
        "Live download complete: saved %d file(s) with %d data rows in %s.",
        total_files,
        total_rows,
        output_dir,
    )
    if failed_items:
        raise RuntimeError(
            f"Failed to download {len(failed_items)} D158 slice/state job(s): "
            f"{', '.join(failed_items)}")


def main(argv: List[str]) -> None:
    if len(argv) > 1:
        raise app.UsageError("Too many command-line arguments.")

    if not FLAGS.refresh_live:
        sync_staged_inputs_from_gcs(
            output_dir=FLAGS.output_dir,
            gcs_bucket=FLAGS.gcs_bucket,
            gcs_prefix=FLAGS.gcs_prefix,
            timeout=FLAGS.timeout,
        )
        return

    years = parse_year_list(FLAGS.years)
    slices = parse_slice_list(FLAGS.slices)
    states = parse_state_list(FLAGS.states)

    logging.info(
        "Starting live CDC WONDER D158 download: %d slice(s) x %d state(s), "
        "years=%s",
        len(slices),
        len(states),
        years,
    )
    download_live_mortality_data(
        states=states,
        slices=slices,
        years=years,
        output_dir=FLAGS.output_dir,
        delay=FLAGS.delay,
        timeout=FLAGS.timeout,
        skip_existing=FLAGS.skip_existing,
        batch_size=FLAGS.batch_size,
        batch_cooldown=FLAGS.batch_cooldown,
    )


if __name__ == "__main__":
    _define_flags()
    app.run(main)
