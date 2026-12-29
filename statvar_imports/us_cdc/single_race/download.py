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
"""Automated live downloader for CDC WONDER Single Race Mortality Data (D158).

This script automates downloading county-level mortality statistics from CDC
WONDER (Database D158: Underlying Cause of Death, Single Race).

Data is broken down by:
- Year (2018 to 2024, or specified range)
- County
- Sex (Male, Female)
- Single Race 6 (6 categories)
- ICD-10 113 Cause List

CDC WONDER imposes a hard limit of 75,000 rows per export query. This script
queries state by state, automatically detects when a state query exceeds the
75,000 row cap, and splits into smaller year chunks to download complete data.
"""

import csv
import datetime
import io
import os
from pathlib import Path
import re
import time
from typing import Dict, List, Optional, Tuple
from urllib.parse import urljoin

from absl import app
from absl import flags
from absl import logging
from bs4 import BeautifulSoup
import requests
from requests.adapters import HTTPAdapter
from retry import retry
from urllib3.util import Retry

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_INPUT_DIR = os.path.join(_SCRIPT_DIR, "input_files")
SOURCE_LANDING_URL = "https://wonder.cdc.gov/ucd-icd10-expanded.html"
_HTTP_400_MARKER = "CDC WONDER 400 Bad Request (query too large)"
_ROW_LIMIT_MARKERS = (
    "maximum allowed",
    "75,000",
    "too much data",
)
_SESSION_EXPIRED_MARKERS = (
    "session has expired",
    "session timeout",
    "session timed out",
    "session has timed out",
    "action-i agree",
)

# 50 States + District of Columbia FIPS codes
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

# Populous states that exceed CDC WONDER's 75,000 row cap across 6 years.
# Querying directly in 2-year chunks prevents query buffer overruns and HTTP 400 errors.
LARGE_STATES: set[str] = {
    "01",
    "05",
    "06",
    "12",
    "13",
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
    "34",
    "36",
    "37",
    "39",
    "40",
    "42",
    "45",
    "47",
    "48",
    "51",
    "53",
    "55",
}

FLAGS = flags.FLAGS
_CURRENT_YEAR = datetime.date.today().year
_DEFAULT_YEARS = f"2018-{_CURRENT_YEAR}"


def _define_flags() -> None:
    """Defines command-line flags for this script."""
    flags.DEFINE_string(
        "states",
        "all",
        "Comma-separated 2-digit FIPS codes of states to download (e.g. '02,48'), or 'all'.",
    )
    flags.DEFINE_string(
        "years",
        _DEFAULT_YEARS,
        f"Year range (e.g. '2018-{_CURRENT_YEAR}') or comma-separated years.",
    )
    flags.DEFINE_string(
        "output_dir",
        DEFAULT_INPUT_DIR,
        "Directory where downloaded CSV files will be saved.",
    )
    flags.DEFINE_float(
        "delay",
        5.0,
        "Politeness delay in seconds between successive HTTP queries.",
    )
    flags.DEFINE_integer(
        "timeout",
        120,
        "HTTP request timeout in seconds.",
    )
    flags.DEFINE_bool(
        "skip_existing",
        True,
        "Skip downloading states that already have existing non-empty CSV files in output_dir.",
    )
    flags.DEFINE_integer(
        "batch_size",
        8,
        "Number of states to process per session before automatically refreshing session.",
    )
    flags.DEFINE_float(
        "batch_cooldown",
        60.0,
        "Cooldown delay in seconds between session batches to prevent rate limits.",
    )


def parse_year_list(year_str: str) -> List[str]:
    """Parses a year string like '2018-2024' or '2018,2019' into a list of year strings."""
    year_str = year_str.strip()
    if "-" in year_str and not year_str.startswith("-"):
        parts = year_str.split("-")
        start, end = int(parts[0]), int(parts[1])
        return [str(y) for y in range(start, end + 1)]
    return [y.strip() for y in year_str.split(",") if y.strip()]


def _response_snippet(text: str, max_len: int = 200) -> str:
    """Returns a single-line truncated snippet of a response body."""
    if not text:
        return ""
    match = re.search(r"\S", text)
    if not match:
        return ""
    start = match.start()
    return " ".join(text[start:start + max_len].split())


def _is_valid_tsv(text: str) -> bool:
    """Returns True if text starts with the expected CDC WONDER TSV header."""
    if not text:
        return False
    first_newline = text.find("\n")
    first_line = text if first_newline == -1 else text[:first_newline]
    return "County Code" in first_line


def _is_row_limit_response(text: str) -> bool:
    """Returns True if non-TSV text contains CDC WONDER row-cap markers."""
    if not text or _is_valid_tsv(text):
        return False
    body_lower = text.lower()
    return any(marker in body_lower for marker in _ROW_LIMIT_MARKERS)


def _is_session_expired_response(text: str) -> bool:
    """Returns True if non-TSV text indicates an expired or reset session."""
    if not text or _is_valid_tsv(text):
        return False
    body_lower = text.lower()
    if any(marker in body_lower for marker in _ROW_LIMIT_MARKERS):
        return False
    return any(marker in body_lower for marker in _SESSION_EXPIRED_MARKERS)


class CdcWonderSingleRaceDownloader:
    """Automates CDC WONDER sessions and queries for Single Race mortality data."""

    def _create_session(self) -> requests.Session:
        """Creates a requests.Session with connection pooling and unified SSL."""
        session = requests.Session()
        session.verify = True
        session.headers.update({
            "User-Agent":
                "Mozilla/5.0 (DataCommons CDC Importer; contact: support@datacommons.org)"
        })
        adapter = HTTPAdapter(
            pool_connections=10,
            pool_maxsize=10,
            max_retries=Retry(
                total=3,
                backoff_factor=1,
                status_forcelist=[500, 502, 503, 504],
                raise_on_status=False,
            ),
        )
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        return session

    def __init__(
        self,
        landing_url: str = SOURCE_LANDING_URL,
        timeout: int = 120,
        delay: float = 5.0,
    ):
        self.landing_url = landing_url
        self.timeout = timeout
        self.delay = delay
        self.session = self._create_session()
        self.action_url: Optional[str] = None
        self.base_post_data: List[Tuple[str, str]] = []
        self.available_years: List[str] = []

    @retry(tries=3,
           delay=5,
           backoff=2,
           exceptions=(requests.RequestException, ValueError))
    def init_session(self):
        """Accesses landing page, submits agreement, and extracts base query form parameters."""
        if hasattr(self, "session") and self.session:
            try:
                self.session.close()
            except Exception:
                pass
        self.session = self._create_session()
        self.action_url = None
        self.base_post_data = []
        self.available_years = []

        logging.info("Connecting to CDC WONDER landing page: %s",
                     self.landing_url)
        res = self.session.get(self.landing_url, timeout=self.timeout)
        res.raise_for_status()

        soup = BeautifulSoup(res.text, "lxml")
        form = soup.find("form", id="wonderform")
        if not form:
            raise ValueError(
                "Could not find initial wonderform on CDC WONDER page.")

        action = urljoin(self.landing_url, form.get("action"))
        agree_inputs = [(inp.get("name"), inp.get("value", ""))
                        for inp in form.find_all("input")
                        if inp.get("name")]
        agree_inputs.append(("action-I Agree", "I Agree"))

        logging.info("Submitting Data Use Agreement (I Agree)...")
        res_agree = self.session.post(action,
                                      data=agree_inputs,
                                      timeout=self.timeout)
        res_agree.raise_for_status()

        soup_req = BeautifulSoup(res_agree.text, "lxml")
        form_req = soup_req.find("form", id="wonderform")
        if not form_req:
            raise ValueError(
                "Could not find request form after agreeing to terms.")

        self.action_url = urljoin(self.landing_url, form_req.get("action"))

        # Extract available years published in the CDC WONDER form
        year_select = form_req.find("select", {"name": "F_D158.V1"})
        if year_select:
            self.available_years = [
                opt.get("value")
                for opt in year_select.find_all("option")
                if opt.get("value") and opt.get("value") != "*All*"
            ]
            logging.info("Detected available years on CDC WONDER: %s",
                         self.available_years)
        else:
            logging.warning(
                "Year select element 'F_D158.V1' not found in CDC WONDER form. "
                "Dynamic year filtering disabled.")
            self.available_years = []

        # Extract pre-populated query parameters
        self.base_post_data = []
        for el in form_req.find_all(["input", "select", "textarea"]):
            name = el.get("name")
            if not name:
                continue
            if el.name == "input":
                itype = el.get("type", "text").lower()
                if itype in ["submit", "button", "reset", "image"]:
                    continue
                if itype in ["checkbox", "radio"]:
                    if el.has_attr("checked"):
                        self.base_post_data.append((name, el.get("value",
                                                                 "on")))
                else:
                    self.base_post_data.append((name, el.get("value", "")))
            elif el.name == "select":
                selected_opts = [
                    opt for opt in el.find_all("option")
                    if opt.has_attr("selected")
                ]
                if selected_opts:
                    for opt in selected_opts:
                        self.base_post_data.append((name, opt.get("value", "")))
                else:
                    if not el.has_attr("multiple"):
                        first_opt = el.find("option")
                        if first_opt:
                            self.base_post_data.append(
                                (name, first_opt.get("value", "")))
            elif el.name == "textarea":
                self.base_post_data.append((name, el.text or ""))

        logging.info(
            "Successfully established CDC WONDER session with action: %s",
            self.action_url)

    def _build_post_data(
            self,
            state_fips: str,
            years: Optional[List[str]] = None) -> List[Tuple[str, str]]:
        """Constructs query payload for single race mortality with groupings and filters."""
        query_data: List[Tuple[str, str]] = []
        for k, v in self.base_post_data:
            # Grouping fields:
            # B_1: Year
            # B_2: County
            # B_3: Sex
            # B_4: Single Race 6
            # B_5: ICD-10 113 Cause List
            if k == "B_1":
                query_data.append((k, "D158.V1-level1"))
            elif k == "B_2":
                query_data.append((k, "D158.V9-level2"))
            elif k == "B_3":
                query_data.append((k, "D158.V7"))
            elif k == "B_4":
                query_data.append((k, "D158.V42"))
            elif k == "B_5":
                query_data.append((k, "D158.V4"))
            elif k == "F_D158.V9":
                # Filter by state FIPS code
                query_data.append((k, state_fips))
            elif k == "F_D158.V1":
                # Year filter - handle separately below if specific years requested
                if not years:
                    query_data.append((k, v))
            else:
                query_data.append((k, v))

        if years:
            for y in years:
                if not self.available_years or y in self.available_years:
                    query_data.append(("F_D158.V1", y))

        query_data.append(("action-Export Results", "Export Results"))
        return query_data

    def execute_query(
        self,
        state_fips: str,
        years: Optional[List[str]] = None,
        max_retries: int = 5,
    ) -> str:
        """Executes query with automatic 429 rate-limit backoff and session renewal."""
        if not self.action_url or not self.base_post_data:
            self.init_session()

        payload = self._build_post_data(state_fips, years)

        for attempt in range(1, max_retries + 1):
            try:
                logging.info(
                    "Dispatching POST %s for state %s, years %s (attempt %d/%d)...",
                    self.action_url,
                    state_fips,
                    years or "all",
                    attempt,
                    max_retries,
                )
                res = self.session.post(self.action_url,
                                        data=payload,
                                        timeout=self.timeout)
                if res.status_code == 429:
                    if attempt == max_retries:
                        res.raise_for_status()
                    retry_after = res.headers.get("Retry-After")
                    # CDC WONDER WAF explicitly states:
                    # "Your IP address has been temporarily blocked... Please wait 30 minutes"
                    # " before trying again."
                    # Any probe before 30 minutes resets the firewall penalty timer.
                    # Therefore, on 429 we must pause for the full 30 minutes (+ 1 min buffer)
                    # in complete silence.
                    wait_time = int(
                        retry_after) if retry_after and retry_after.isdigit(
                        ) else 1860  # 31 minutes
                    logging.warning(
                        "Encountered HTTP 429 (Too Many Requests). CDC WONDER enforces a "
                        "30-minute IP block. Waiting %d seconds (%d min) in complete silence "
                        "for block to clear (attempt %d/%d)...",
                        wait_time,
                        wait_time // 60,
                        attempt,
                        max_retries,
                    )
                    time.sleep(wait_time)
                    # Re-initialize session to renew cookies and session ID
                    self.init_session()
                    payload = self._build_post_data(state_fips, years)
                    continue

                if res.status_code == 400:
                    logging.warning(
                        "CDC WONDER returned HTTP 400 for state %s (likely "
                        "query buffer overrun for large state; response: %s). "
                        "Renewing session and returning for partitioning.",
                        state_fips,
                        _response_snippet(res.text),
                    )
                    try:
                        self.init_session()
                    except Exception as init_err:
                        logging.warning(
                            "Session renewal after HTTP 400 failed: %s",
                            init_err,
                        )
                        self.action_url = None
                    return _HTTP_400_MARKER

                is_session_expired = (res.status_code == 200 and
                                      _is_session_expired_response(res.text))
                if res.status_code in (401, 403) or is_session_expired:
                    logging.warning(
                        "CDC WONDER session expired or rejected (HTTP %d) for "
                        "state %s (response: %s; attempt %d/%d).",
                        res.status_code,
                        state_fips,
                        _response_snippet(res.text),
                        attempt,
                        max_retries,
                    )
                    if attempt == max_retries:
                        break
                    self.init_session()
                    payload = self._build_post_data(state_fips, years)
                    continue

                res.raise_for_status()
                logging.info(
                    "Successfully received HTTP %d for state %s (%d bytes)",
                    res.status_code,
                    state_fips,
                    len(res.content),
                )
                return res.text
            except (requests.RequestException, ValueError) as e:
                if attempt == max_retries:
                    raise
                wait_time = 15 * attempt
                logging.warning(
                    "Request error: %s. Renewing session and retrying in %d seconds "
                    "(attempt %d/%d)...",
                    e,
                    wait_time,
                    attempt,
                    max_retries,
                )
                time.sleep(wait_time)
                self.init_session()
                payload = self._build_post_data(state_fips, years)

        raise RuntimeError(
            f"Failed to query {state_fips} after {max_retries} attempts.")

    def _retry_single_year_if_needed(self, state_fips: str, state_name: str,
                                     year: str, response_text: str) -> str:
        """Renews session and retries once for unexpected single-year non-TSV."""
        if (_is_valid_tsv(response_text) or
                _is_row_limit_response(response_text)):
            return response_text
        logging.warning(
            "Single-year query for %s (%s) returned non-TSV (%s). "
            "Retrying once with a fresh session...",
            state_name,
            year,
            _response_snippet(response_text),
        )
        if response_text != _HTTP_400_MARKER:
            self.init_session()
        time.sleep(self.delay)
        return self.execute_query(state_fips, [year])

    def download_state(self, state_fips: str,
                       years: List[str]) -> List[Tuple[str, str]]:
        """Downloads data for a given state.

        Automatically detects if the state exceeds the 75,000 row limit, times out,
        or encounters server errors across all years, and partitions into smaller chunks.

        Returns:
            List of tuples: (chunk_label, tsv_content)
        """
        state_name = US_STATES.get(state_fips, f"FIPS-{state_fips}")
        logging.info("Querying data for %s (FIPS %s) for years %s...",
                     state_name, state_fips, years)

        if state_fips in LARGE_STATES and len(years) > 2:
            logging.info(
                "%s is a high-volume state (>75k rows). Querying directly in 2-year chunks...",
                state_name)
        else:
            # Try querying all years first
            response_text = self.execute_query(state_fips, years)
            first_line = response_text.split("\n", 1)[0]
            if "County Code" in first_line:
                logging.info(
                    "Successfully fetched %s (all requested years in 1 query).",
                    state_name)
                return [("all", response_text)]
            logging.warning(
                "%s response not TSV (likely exceeded 75k rows: %s). "
                "Partitioning into chunks...",
                state_name,
                response_text[:120].strip().replace("\n", " "),
            )

        # Partition years into 2-year chunks
        chunk_results = []
        chunk_size = 2 if len(years) > 2 else 1
        for i in range(0, len(years), chunk_size):
            year_chunk = years[i:i + chunk_size]
            chunk_label = f"{year_chunk[0]}_{year_chunk[-1]}" if len(
                year_chunk) > 1 else year_chunk[0]
            logging.info(
                "Querying %s for chunk %s (%s)...",
                state_name,
                chunk_label,
                year_chunk,
            )
            time.sleep(self.delay)
            chunk_text = self.execute_query(state_fips, year_chunk)

            if not _is_valid_tsv(chunk_text):
                # If 2-year chunk is still too big, try 1-year chunks
                if len(year_chunk) > 1:
                    logging.warning(
                        "Chunk %s response not TSV for %s (%s). Splitting into "
                        "1-year chunks...",
                        chunk_label,
                        state_name,
                        _response_snippet(chunk_text),
                    )
                    for single_year in year_chunk:
                        time.sleep(self.delay)
                        sy_text = self.execute_query(state_fips, [single_year])
                        sy_text = self._retry_single_year_if_needed(
                            state_fips, state_name, single_year, sy_text)
                        if not _is_valid_tsv(sy_text):
                            raise ValueError(
                                f"Failed to query {state_name} even for single year "
                                f"{single_year}: "
                                f"{_response_snippet(sy_text, 300)}")
                        chunk_results.append((single_year, sy_text))
                else:
                    chunk_text = self._retry_single_year_if_needed(
                        state_fips, state_name, year_chunk[0], chunk_text)
                    if not _is_valid_tsv(chunk_text):
                        raise ValueError(
                            f"Failed to query {state_name} for chunk {chunk_label}: "
                            f"{_response_snippet(chunk_text, 300)}")
                    chunk_results.append((chunk_label, chunk_text))
            else:
                chunk_results.append((chunk_label, chunk_text))

        return chunk_results


def save_tsv_as_csv(raw_tsv: str, output_filepath: str) -> int:
    """Converts TSV text from CDC WONDER into CSV format, writing atomically."""
    Path(os.path.dirname(output_filepath)).mkdir(parents=True, exist_ok=True)
    tsv_reader = csv.reader(io.StringIO(raw_tsv), delimiter="\t")

    temp_filepath = f"{output_filepath}.tmp"
    row_count = 0
    with open(temp_filepath, "w", newline="", encoding="utf-8") as f:
        csv_writer = csv.writer(f)
        for row in tsv_reader:
            if not row:
                continue
            # Stop at metadata notes footer
            if row[0].startswith("---") or (len(row) > 1 and
                                            row[1].startswith("---")):
                break
            csv_writer.writerow(row)
            row_count += 1

    if row_count <= 1:
        if os.path.exists(temp_filepath):
            os.remove(temp_filepath)
        raise ValueError(
            f"No data rows found in TSV response for {output_filepath} "
            f"(row_count={row_count}).")

    os.replace(temp_filepath, output_filepath)
    logging.info("Saved %d rows to %s", row_count, output_filepath)
    return row_count


def is_state_downloaded(output_dir: str,
                        state_fips: str,
                        years: Optional[List[str]] = None) -> bool:
    """Checks if valid non-empty CSV files for this state already exist in output_dir."""
    pattern = f"UnderlyingCauseofDeath_SingleRace_{state_fips}*.csv"
    matches = list(Path(output_dir).glob(pattern))
    if not matches:
        return False
    # Verify that all found files are non-empty (> 100 bytes)
    if not all(f.stat().st_size > 100 for f in matches):
        return False
    if years:
        covered_years = set()
        for f in matches:
            name = f.stem
            parts = name.split("_")
            if len(parts) == 3:
                try:
                    with open(f, mode="r", encoding="utf-8",
                              errors="replace") as fh:
                        reader = csv.reader(fh)
                        header = next(reader, None)
                        if header:
                            year_idx = header.index(
                                "Year") if "Year" in header else 1
                            for row in reader:
                                if len(row
                                      ) > year_idx and row[year_idx] in years:
                                    covered_years.add(row[year_idx])
                                    if all(y in covered_years for y in years):
                                        break
                except Exception:
                    pass
            elif len(parts) == 4:
                covered_years.add(parts[3])
            elif len(parts) == 5:
                try:
                    start, end = int(parts[3]), int(parts[4])
                    for y in range(start, end + 1):
                        covered_years.add(str(y))
                except ValueError:
                    pass
        return all(y in covered_years for y in years)
    return True


def download_single_race_data(
    states: List[str],
    years: List[str],
    output_dir: str,
    delay: float = 5.0,
    timeout: int = 120,
    skip_existing: bool = True,
    batch_size: int = 8,
    batch_cooldown: float = 60.0,
):
    """Downloads CDC Single Race mortality data for specified states and years."""
    os.makedirs(output_dir, exist_ok=True)
    downloader = CdcWonderSingleRaceDownloader(timeout=timeout, delay=delay)
    downloader.init_session()

    # Intersect requested years with published years on CDC WONDER to prevent HTTP 500
    if downloader.available_years:
        valid_years = [y for y in years if y in downloader.available_years]
        if valid_years:
            if len(valid_years) < len(years):
                skipped = [
                    y for y in years if y not in downloader.available_years
                ]
                logging.info(
                    "Skipping years not yet published in CDC WONDER: %s (querying: %s)",
                    skipped, valid_years)
            years = valid_years
        else:
            logging.warning(
                "None of requested years %s found in CDC WONDER available years %s. "
                "Defaulting to available years: %s", years,
                downloader.available_years, downloader.available_years)
            years = downloader.available_years

    total_files = 0
    total_rows = 0
    states_in_batch = 0

    for idx, state_fips in enumerate(states, start=1):
        state_name = US_STATES.get(state_fips, f"FIPS-{state_fips}")

        if skip_existing and is_state_downloaded(
                output_dir, state_fips, years=years):
            existing_files = list(
                Path(output_dir).glob(
                    f"UnderlyingCauseofDeath_SingleRace_{state_fips}*.csv"))
            logging.info(
                "[%d/%d] Skipping %s (FIPS %s): %d existing file(s) found.",
                idx,
                len(states),
                state_name,
                state_fips,
                len(existing_files),
            )
            continue

        logging.info(
            "[%d/%d] Processing %s (FIPS %s) (Session batch item %d/%d)...",
            idx,
            len(states),
            state_name,
            state_fips,
            states_in_batch + 1,
            batch_size,
        )

        # Purge preexisting files for this state to prevent duplicate data ingestion
        # if earlier runs created monolithic vs chunked files (CHK-5.2).
        for old_file in Path(output_dir).glob(
                f"UnderlyingCauseofDeath_SingleRace_{state_fips}*.csv"):
            if old_file.is_file():
                logging.info("Purging preexisting state file: %s", old_file)
                old_file.unlink()

        chunks = downloader.download_state(state_fips, years)

        for chunk_label, tsv_data in chunks:
            if chunk_label == "all":
                filename = f"UnderlyingCauseofDeath_SingleRace_{state_fips}.csv"
            else:
                filename = f"UnderlyingCauseofDeath_SingleRace_{state_fips}_{chunk_label}.csv"

            output_file = os.path.join(output_dir, filename)
            rows = save_tsv_as_csv(tsv_data, output_file)
            total_files += 1
            total_rows += rows

        states_in_batch += 1

        # Automatically refresh session after each batch of states
        if states_in_batch >= batch_size and idx < len(states):
            logging.info(
                "Completed session batch of %d states. Cooling down for %.1fs and renewing "
                "CDC session...",
                states_in_batch,
                batch_cooldown,
            )
            time.sleep(batch_cooldown)
            downloader.init_session()
            states_in_batch = 0
        elif idx < len(states):
            time.sleep(delay)

    logging.info("Download complete: Saved %d files with %d total rows in %s.",
                 total_files, total_rows, output_dir)


def main(_):
    """Main entry point to execute the CDC WONDER downloader."""
    years = parse_year_list(FLAGS.years)

    if FLAGS.states.lower() == "all":
        states = sorted(list(US_STATES.keys()))
    else:
        states = [
            s.strip().zfill(2) for s in FLAGS.states.split(",") if s.strip()
        ]

    logging.info(
        "Starting CDC Single Race live download for %d states, years: %s",
        len(states), years)
    download_single_race_data(
        states=states,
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
