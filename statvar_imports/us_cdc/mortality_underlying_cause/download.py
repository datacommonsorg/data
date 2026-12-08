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
"""Semi-automated downloader for CDC WONDER Underlying Cause of Death data.

Supports two execution modes:
1. Default Cloud Run mode (--refresh_live=False):
   Copies staged 2021+ raw D158 CSVs from
   gs://unresolved_mcf/cdc/UnderlyingCause/mortality_underlying_cause/input_files/
   into input_files/ atomically (.tmp + os.replace()). Frozen 1999-2020 D76
   historical data (including discontinued bridged-race series) is ingested
   directly by ImportExecutor from the import's GCS historic/ folder.

2. Operator live refresh mode (--refresh_live=True):
   Downloads all 9 non-race CDC WONDER D158 slices (country, state, and county
   broken down by cause, ten-year age groups, and sex) from
   https://wonder.cdc.gov/ucd-icd10-expanded.html for 2021-present, with
   automatic available-year discovery on F_D158.V1, 31-minute HTTP 429
   cooldown, query partitioning to stay under WONDER's 75,000-row cap,
   summary-row ("Total") stripping, stale-file cleanup, and per-slice/state
   failure isolation.
"""

import csv
from dataclasses import dataclass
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
GCS_STAGING_ROOT = "cdc/UnderlyingCause/mortality_underlying_cause"
GCS_INPUT_PREFIX = f"{GCS_STAGING_ROOT}/input_files"

WONDER_LANDING_URL = "https://wonder.cdc.gov/ucd-icd10-expanded.html"
D158_ACTIVE_START_YEAR = 2021  # Frozen 1999-2020 D76 data lives in historic/.
RATE_LIMIT_COOLDOWN_SECONDS = 1860  # 31-minute CDC WONDER IP block cooldown.

# Mapping of 2-digit FIPS codes to US states and Washington, D.C.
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

# High-population or large-county-count states queried in 2-year chunks for
# county and county_sex slices to avoid WONDER 75k-row caps and 504 timeouts.
LARGE_STATES: frozenset[str] = frozenset({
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

# States with exceptionally large county counts (e.g., Texas with 254 counties)
# queried in 1-year chunks directly.
SINGLE_YEAR_STATES: frozenset[str] = frozenset({"48"})

# Balanced multi-value Ten-Year Age Group buckets (V_D158.V5) used when a
# single-year county_age query exceeds WONDER's 75k-row cap (e.g., Texas) or
# 120s gateway timeout (e.g., Oregon/Washington). Every bucket contains >= 2
# codes because single-value V_D158.V5 queries trigger a >120s gateway timeout
# on 254-county states (Texas). 'NS' (Not Stated) is omitted from fallback
# buckets because CDC WONDER forbids combining 'NS' with other ages (HTTP 500)
# and single-value 'NS' times out on large states; nationwide state_age data
# confirms 0 unsuppressed county-level 'NS' rows.
AGE_GROUP_FALLBACK_BUCKETS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("a1", ("1", "1-4", "5-14", "15-24", "25-34")),
    ("a2", ("35-44", "45-54")),
    ("a3", ("55-64", "65-74")),
    ("a4", ("75-84", "85+")),
)
# State-level age-group buckets (V_D158.V5) queried with F_D158.V9=*All*.
# Includes 'NS' (Not Stated) because state-level 'NS' completes in ~4s and
# preserves unsuppressed state 'Not Stated' observations (e.g., MD 2023).
STATE_AGE_GROUP_BUCKETS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    *AGE_GROUP_FALLBACK_BUCKETS,
    ("ns", ("NS",)),
)
REQUIRED_AGE_BUCKET_LABELS: frozenset[str] = frozenset({"a1", "a2", "a3", "a4"})


@dataclass(frozen=True)
class SliceSpec:
    """Configuration for one CDC WONDER D158 query slice."""

    name: str
    level: str  # "country", "state", or "county"
    group_bys: Tuple[str, ...]
    expected_header: str
    file_prefix: str
    initial_chunk_years: Optional[int] = None  # None = all years at once.
    always_age_split: bool = False  # Query age buckets directly per year.


# The 9 continuous non-race D158 slices matching CDC_Mortality_UnderlyingCause.
# Frozen 1999-2020 D76 data (including bridged-race series) is ingested by
# ImportExecutor from the import's GCS historic/ folder.
SLICE_SPECS: Tuple[SliceSpec, ...] = (
    SliceSpec(
        name="country",
        level="country",
        group_bys=("D158.V1-level1", "D158.V4"),
        expected_header="ICD-10 113 Cause List Code",
        file_prefix="ucd_d158_country",
        initial_chunk_years=None,
    ),
    SliceSpec(
        name="country_age",
        level="country",
        group_bys=("D158.V1-level1", "D158.V4", "D158.V5"),
        expected_header="Ten-Year Age Groups",
        file_prefix="ucd_d158_country_age",
        initial_chunk_years=None,
    ),
    SliceSpec(
        name="country_sex",
        level="country",
        group_bys=("D158.V1-level1", "D158.V4", "D158.V7"),
        expected_header="Sex",
        file_prefix="ucd_d158_country_sex",
        initial_chunk_years=None,
    ),
    SliceSpec(
        name="state",
        level="state",
        group_bys=("D158.V9-level1", "D158.V1-level1", "D158.V4"),
        expected_header="State Code",
        file_prefix="ucd_d158_state",
        initial_chunk_years=1,
    ),
    SliceSpec(
        name="state_sex",
        level="state",
        group_bys=("D158.V9-level1", "D158.V1-level1", "D158.V4", "D158.V7"),
        expected_header="State Code",
        file_prefix="ucd_d158_state_sex",
        initial_chunk_years=1,
    ),
    # Query F_D158.V9=*All* partitioned by V_D158.V5 age buckets (instead of
    # F_D158.V9 state batches): selecting '09' (Connecticut) in F_D158.V9 for
    # 2022+ forces county-population aggregation and marks Population and
    # Crude Rate 'Not Available' for every state in that batch, whereas
    # F_D158.V9=*All* with age buckets stays under WONDER's 75k-row cap and
    # returns state-level denominators for all 51 states (including CT).
    SliceSpec(
        name="state_age",
        level="state",
        group_bys=("D158.V9-level1", "D158.V1-level1", "D158.V4", "D158.V5"),
        expected_header="State Code",
        file_prefix="ucd_d158_state_age",
        initial_chunk_years=1,
        always_age_split=True,
    ),
    SliceSpec(
        name="county",
        level="county",
        group_bys=("D158.V9-level2", "D158.V1-level1", "D158.V4"),
        expected_header="County Code",
        file_prefix="ucd_d158_county",
        initial_chunk_years=None,
    ),
    SliceSpec(
        name="county_sex",
        level="county",
        group_bys=("D158.V9-level2", "D158.V1-level1", "D158.V4", "D158.V7"),
        expected_header="County Code",
        file_prefix="ucd_d158_county_sex",
        initial_chunk_years=None,
    ),
    SliceSpec(
        name="county_age",
        level="county",
        group_bys=("D158.V9-level2", "D158.V1-level1", "D158.V4", "D158.V5"),
        expected_header="County Code",
        file_prefix="ucd_d158_county_age",
        initial_chunk_years=1,
    ),
)

SLICE_SPECS_BY_NAME: Dict[str, SliceSpec] = {
    spec.name: spec for spec in SLICE_SPECS
}

FLAGS = flags.FLAGS
CURRENT_YEAR = datetime.date.today().year


def _define_flags() -> None:
    """Defines command-line flags for this script."""
    flags.DEFINE_boolean(
        "refresh_live",
        False,
        "If False (default, Cloud Run semi-auto mode), copies staged 2021+ "
        "input CSVs from GCS. If True, queries CDC WONDER D158 live.",
    )
    flags.DEFINE_string(
        "gcs_bucket",
        GCS_BUCKET_NAME,
        "GCS bucket containing staged 2021+ D158 input_files.",
    )
    flags.DEFINE_string(
        "gcs_input_prefix",
        GCS_INPUT_PREFIX,
        "GCS prefix containing staged 2021+ raw CDC WONDER D158 CSVs.",
    )
    flags.DEFINE_string(
        "output_dir",
        DEFAULT_INPUT_DIR,
        "Local directory where 2021+ raw D158 CSVs are saved.",
    )
    flags.DEFINE_string(
        "slices",
        "all",
        "Comma-separated D158 slice names to download when --refresh_live=True "
        "(e.g. 'country,state,county_age'), or 'all'.",
    )
    flags.DEFINE_string(
        "states",
        "all",
        "Comma-separated 2-digit FIPS codes for county-level live downloads "
        "(e.g. '10,48'), or 'all'.",
    )
    flags.DEFINE_string(
        "years",
        f"2021-{CURRENT_YEAR}",
        f"Year range (e.g. '2021-{CURRENT_YEAR}') or comma-separated years "
        "('2021,2022,2023,2024') for --refresh_live=True.",
    )
    flags.DEFINE_float(
        "delay",
        3.0,
        "Politeness delay in seconds between successive CDC WONDER queries.",
    )
    flags.DEFINE_integer(
        "timeout",
        120,
        "HTTP request timeout in seconds.",
    )
    flags.DEFINE_boolean(
        "skip_existing",
        True,
        "When --refresh_live=True, skip downloading slices/states that already "
        "have valid CSV files.",
    )
    flags.DEFINE_integer(
        "batch_size",
        10,
        "Number of county state tasks per session before refreshing session.",
    )
    flags.DEFINE_float(
        "batch_cooldown",
        20.0,
        "Cooldown delay in seconds between session batches.",
    )


def parse_year_list(year_str: str) -> List[str]:
    """Parses a year range ('2021-2024') or comma-separated list of years."""
    cleaned = year_str.strip()
    if not cleaned:
        raise ValueError("Year specification cannot be empty.")
    if "-" in cleaned and not cleaned.startswith("-"):
        parts = cleaned.split("-")
        if len(parts) != 2:
            raise ValueError(f"Invalid year range: {year_str!r}")
        start, end = int(parts[0]), int(parts[1])
        if start > end:
            raise ValueError(
                f"Start year {start} exceeds end year {end} in {year_str!r}.")
        return [str(y) for y in range(start, end + 1)]
    years = [y.strip() for y in cleaned.split(",") if y.strip()]
    for y in years:
        if not y.isdigit():
            raise ValueError(f"Invalid year token {y!r} in {year_str!r}.")
    return sorted(set(years), key=int)


def _has_data_rows(file_path: Path) -> bool:
    """Returns True if file_path is a non-empty CSV with >= 1 data row."""
    if not file_path.exists() or file_path.stat().st_size == 0:
        return False
    try:
        with open(file_path, "r", encoding="utf-8", errors="replace") as f:
            reader = csv.reader(f)
            header = next(reader, None)
            if not header:
                return False
            for row in reader:
                if not row:
                    continue
                first = row[0].strip()
                if first.startswith("---") or first.lower() == "total":
                    continue
                return True
        return False
    except OSError:
        return False


def save_tsv_as_csv(raw_tsv: str, output_csv_path: str) -> int:
    """Converts a CDC WONDER TSV export into clean CSV atomically.

    Strips CDC WONDER footer caveats (starting with '---') and summary rows
    where Notes == 'Total' so national files with default
    observationAbout=country/USA never emit spurious all-cause rows.

    Args:
      raw_tsv: Raw tab-separated response body from CDC WONDER.
      output_csv_path: Destination CSV path.

    Returns:
      Number of CSV rows written (including the header row).

    Raises:
      ValueError: If no observation data rows remain after filtering.
    """
    parent_dir = os.path.dirname(output_csv_path)
    if parent_dir:
        Path(parent_dir).mkdir(parents=True, exist_ok=True)
    tsv_reader = csv.reader(io.StringIO(raw_tsv), delimiter="\t")

    temp_csv_path = f"{output_csv_path}.tmp"
    row_count = 0
    try:
        with open(temp_csv_path, "w", newline="", encoding="utf-8") as f:
            csv_writer = csv.writer(f)
            for row in tsv_reader:
                if not row:
                    continue
                first_cell = row[0].strip()
                second_cell = row[1].strip() if len(row) > 1 else ""
                if first_cell.startswith("---") or second_cell.startswith(
                        "---"):
                    break
                if row_count > 0 and first_cell.lower() == "total":
                    continue
                csv_writer.writerow(row)
                row_count += 1

        if row_count <= 1:
            raise ValueError(
                f"Extracted TSV for {output_csv_path} contains no observation "
                f"data (row_count={row_count}).")
        os.replace(temp_csv_path, output_csv_path)
    except Exception:
        if os.path.exists(temp_csv_path):
            os.unlink(temp_csv_path)
        raise
    return row_count


def _is_soft_error_body(text: str) -> bool:
    """Returns True if an HTTP 200 body looks like an HTML error or soft 404."""
    snippet = text[:2048].lower()
    if "<html" in snippet or "<!doctype html" in snippet:
        return True
    return "404 not found" in snippet or "page not found" in snippet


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


class CdcWonderMortalityDownloader:
    """Automates CDC WONDER D158 sessions and queries across all 9 slices."""

    def __init__(
        self,
        landing_url: str = WONDER_LANDING_URL,
        timeout: int = 120,
        delay: float = 3.0,
    ):
        self.landing_url = landing_url
        self.timeout = timeout
        self._request_timeout = (min(30, timeout), timeout)
        self.delay = delay
        self.session = self._create_session()
        self.action_url: Optional[str] = None
        self.base_post_data: List[Tuple[str, str]] = []
        self.available_years: List[str] = []

    def _create_session(self) -> requests.Session:
        """Creates a requests.Session with connection pooling and retries."""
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

    @retry(
        tries=3,
        delay=5,
        backoff=2,
        exceptions=(requests.RequestException,),
    )
    def init_session(self) -> None:
        """Agrees to CDC WONDER terms and captures pre-populated form state."""
        if getattr(self, "session", None):
            try:
                self.session.close()
            except Exception as e:
                logging.debug("Ignoring error closing prior HTTP session: %s",
                              e)
        self.session = self._create_session()
        self.action_url = None
        self.base_post_data = []

        logging.info("HTTP GET %s (initializing CDC WONDER session)",
                     self.landing_url)
        res = self.session.get(self.landing_url, timeout=self._request_timeout)
        logging.info("HTTP GET %s -> status=%d", self.landing_url,
                     res.status_code)
        res.raise_for_status()

        soup = BeautifulSoup(res.text, "lxml")
        form = soup.find("form", id="wonderform")
        if not form or not form.get("action"):
            raise ValueError(
                f"Could not find initial wonderform with action on "
                f"{self.landing_url}.")

        action = urljoin(self.landing_url, form.get("action"))
        agree_inputs = [(inp.get("name"), inp.get("value", ""))
                        for inp in form.find_all("input")
                        if inp.get("name")]
        agree_inputs.append(("action-I Agree", "I Agree"))

        logging.info("HTTP POST %s (body: action-I Agree)", action)
        res_agree = self.session.post(action,
                                      data=agree_inputs,
                                      timeout=self._request_timeout)
        logging.info("HTTP POST %s -> status=%d", action, res_agree.status_code)
        res_agree.raise_for_status()

        soup_req = BeautifulSoup(res_agree.text, "lxml")
        form_req = soup_req.find("form", id="wonderform")
        if not form_req or not form_req.get("action"):
            raise ValueError(
                f"Could not find request form with action after agreeing to "
                f"terms at {action}.")

        self.action_url = urljoin(self.landing_url, form_req.get("action"))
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
                elif not el.has_attr("multiple"):
                    first_opt = el.find("option")
                    if first_opt:
                        self.base_post_data.append(
                            (name, first_opt.get("value", "")))
            elif el.name == "textarea":
                self.base_post_data.append((name, el.text or ""))

        self.available_years = []
        year_select = form_req.find("select", attrs={"name": "F_D158.V1"})
        if year_select:
            for opt in year_select.find_all("option"):
                val = opt.get("value", "").strip()
                if val.isdigit():
                    self.available_years.append(val)
            if self.available_years:
                logging.info("Discovered available years on CDC WONDER: %s",
                             self.available_years)

        logging.info("Established CDC WONDER session with action URL: %s",
                     self.action_url)

    def filter_available_years(self, years: List[str]) -> List[str]:
        """Filters requested years against available years on CDC WONDER.

        Raises:
          ValueError: If none of the requested years exist on CDC WONDER.
        """
        if not self.available_years:
            return years
        valid_years = [y for y in years if y in self.available_years]
        if not valid_years:
            raise ValueError(
                f"None of requested years {years} exist on CDC WONDER "
                f"(available: {self.available_years}).")
        if len(valid_years) < len(years):
            dropped = [y for y in years if y not in self.available_years]
            logging.info(
                "Filtered out unreleased years %s (not yet on CDC WONDER). "
                "Querying: %s",
                dropped,
                valid_years,
            )
        return valid_years

    def _build_post_data(
        self,
        group_bys: Sequence[str],
        years: Optional[Sequence[str]] = None,
        state_fips: Optional[Sequence[str]] = None,
        age_groups: Optional[Sequence[str]] = None,
    ) -> List[Tuple[str, str]]:
        """Builds a CDC WONDER D158 POST payload for a given slice."""
        if not group_bys or len(group_bys) > 5:
            raise ValueError(
                f"group_bys must have 1 to 5 variables, got {group_bys!r}.")

        b_map = {
            f"B_{idx + 1}":
                (group_bys[idx] if idx < len(group_bys) else "*None*")
            for idx in range(5)
        }
        query_data: List[Tuple[str, str]] = []
        for k, v in self.base_post_data:
            if k in b_map:
                query_data.append((k, b_map[k]))
            elif k == "F_D158.V9":
                continue
            elif k == "F_D158.V1":
                if not years:
                    query_data.append((k, v))
            elif k == "V_D158.V5":
                if not age_groups:
                    query_data.append((k, v))
            else:
                query_data.append((k, v))

        if state_fips:
            for fips in state_fips:
                query_data.append(("F_D158.V9", fips))
        else:
            query_data.append(("F_D158.V9", "*All*"))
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
        group_bys: Sequence[str],
        years: Optional[Sequence[str]] = None,
        state_fips: Optional[Sequence[str]] = None,
        age_groups: Optional[Sequence[str]] = None,
        max_retries: int = 5,
    ) -> str:
        """Executes a CDC WONDER POST query with 429 cooldown and retries."""
        if not self.action_url or not self.base_post_data:
            self.init_session()

        payload = self._build_post_data(group_bys=group_bys,
                                        years=years,
                                        state_fips=state_fips,
                                        age_groups=age_groups)
        payload_summary = _summarize_payload(payload)

        for attempt in range(1, max_retries + 1):
            try:
                logging.info(
                    "HTTP POST %s (body: %s; attempt %d/%d)",
                    self.action_url,
                    payload_summary,
                    attempt,
                    max_retries,
                )
                res = self.session.post(self.action_url,
                                        data=payload,
                                        timeout=self._request_timeout)
                logging.info(
                    "HTTP POST %s -> status=%d (bytes=%d)",
                    self.action_url,
                    res.status_code,
                    len(res.text),
                )

                if res.status_code == 429:
                    retry_after = res.headers.get("Retry-After")
                    wait_seconds = (int(retry_after)
                                    if retry_after and retry_after.isdigit()
                                    else RATE_LIMIT_COOLDOWN_SECONDS)
                    logging.warning(
                        "HTTP 429 from %s. Sleeping %d seconds (%d min) before "
                        "re-initializing CDC WONDER session (attempt %d/%d).",
                        self.action_url,
                        wait_seconds,
                        wait_seconds // 60,
                        attempt,
                        max_retries,
                    )
                    time.sleep(wait_seconds)
                    self.init_session()
                    payload = self._build_post_data(group_bys=group_bys,
                                                    years=years,
                                                    state_fips=state_fips,
                                                    age_groups=age_groups)
                    continue

                if res.status_code in (401, 403) or (
                        res.text and
                    ("session has expired" in res.text.lower() or
                     "session timeout" in res.text.lower())):
                    logging.warning(
                        "Session expired/rejected (status=%d) for %s. "
                        "Re-initializing session (attempt %d/%d).",
                        res.status_code,
                        payload_summary,
                        attempt,
                        max_retries,
                    )
                    self.init_session()
                    payload = self._build_post_data(group_bys=group_bys,
                                                    years=years,
                                                    state_fips=state_fips,
                                                    age_groups=age_groups)
                    continue

                if res.status_code == 400 and (
                        "too much data" in res.text.lower() or
                        "simplify your filters" in res.text.lower()):
                    logging.warning(
                        "HTTP 400 'too much data' for %s; renewing session and "
                        "returning response for caller partitioning.",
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
                    "HTTP POST failed for %s (attempt %d/%d): %s",
                    payload_summary,
                    attempt,
                    max_retries,
                    e,
                )
                if attempt == max_retries:
                    raise RuntimeError(
                        f"CDC WONDER query failed after {max_retries} attempts "
                        f"({payload_summary}): {e}") from e
                time.sleep(self.delay * attempt)
                try:
                    self.init_session()
                    payload = self._build_post_data(group_bys=group_bys,
                                                    years=years,
                                                    state_fips=state_fips,
                                                    age_groups=age_groups)
                except Exception as init_err:
                    logging.warning(
                        "Session renewal after request error failed: %s",
                        init_err,
                    )

        raise RuntimeError(f"CDC WONDER query exhausted {max_retries} retries "
                           f"({payload_summary}).")

    def _is_valid_tsv(self, response_text: str, expected_header: str) -> bool:
        """Returns True if response_text is a valid TSV with expected_header."""
        if not response_text or _is_soft_error_body(response_text):
            return False
        first_line = response_text.splitlines()[0]
        return expected_header in first_line

    def download_slice_chunks(
        self,
        slice_spec: SliceSpec,
        years: List[str],
        state_fips: Optional[Sequence[str]] = None,
        initial_chunk_years: Optional[int] = None,
    ) -> List[Tuple[str, str]]:
        """Downloads a slice with automatic multi-year -> 2-yr -> 1-yr fallback.

        Args:
          slice_spec: SliceSpec describing D158 grouping variables.
          years: Ordered list of 4-digit year strings to download.
          state_fips: Optional list of 2-digit FIPS codes to filter F_D158.V9.
          initial_chunk_years: Override initial year chunk size (None = all).

        Returns:
          List of (chunk_label, raw_tsv_text) tuples.

        Raises:
          ValueError: If even a single-year query fails to return valid TSV.
        """
        if self.available_years:
            years = self.filter_available_years(years)
        if not years:
            raise ValueError(
                f"No valid years available to download for {slice_spec.name}.")
        if all(y.isdigit() for y in years):
            years = sorted(set(years), key=int)

        chunk_size = (initial_chunk_years if initial_chunk_years is not None
                      else slice_spec.initial_chunk_years)
        results: List[Tuple[str, str]] = []

        active_available_years = {
            y for y in self.available_years
            if y.isdigit() and int(y) >= D158_ACTIVE_START_YEAR
        }
        is_full_year_range = (len(years) > 1 and
                              bool(active_available_years) and
                              active_available_years.issubset(set(years)))
        is_contiguous = (len(years) > 1 and all(y.isdigit() for y in years) and
                         int(years[-1]) - int(years[0]) + 1 == len(years))

        if chunk_size is None:
            if len(years) == 1:
                chunk_size = 1
            elif is_full_year_range or is_contiguous:
                full_label = ("all" if is_full_year_range else
                              f"{years[0]}_{years[-1]}")
                try:
                    tsv_text = self.execute_query(
                        group_bys=slice_spec.group_bys,
                        years=years,
                        state_fips=state_fips,
                        max_retries=2,
                    )
                    if self._is_valid_tsv(tsv_text, slice_spec.expected_header):
                        results.append((full_label, tsv_text))
                        time.sleep(self.delay)
                        return results
                    logging.warning(
                        "Slice %s (states=%s, years=%s) did not return valid "
                        "TSV; partitioning into year chunks.",
                        slice_spec.name,
                        state_fips or "all",
                        years,
                    )
                except Exception as e:
                    logging.warning(
                        "Full-range query for slice %s (states=%s) failed "
                        "(%s); partitioning into year chunks.",
                        slice_spec.name,
                        state_fips or "all",
                        e,
                    )
                chunk_size = 2 if len(years) > 2 else 1
            else:
                chunk_size = 1

        use_single_years = (chunk_size <= 1) or (len(years) <= 1)
        use_age_buckets = slice_spec.always_age_split
        age_buckets = (STATE_AGE_GROUP_BUCKETS if slice_spec.level == "state"
                       else AGE_GROUP_FALLBACK_BUCKETS)
        idx = 0
        while idx < len(years):
            can_pair_next = (not use_single_years and (idx + 1 < len(years)) and
                             years[idx].isdigit() and
                             years[idx + 1].isdigit() and
                             int(years[idx + 1]) == int(years[idx]) + 1)
            if can_pair_next:
                year_chunk = years[idx:idx + 2]
                chunk_label = f"{year_chunk[0]}_{year_chunk[-1]}"
                time.sleep(self.delay)
                try:
                    chunk_tsv = self.execute_query(
                        group_bys=slice_spec.group_bys,
                        years=year_chunk,
                        state_fips=state_fips,
                        max_retries=2,
                    )
                    if self._is_valid_tsv(chunk_tsv,
                                          slice_spec.expected_header):
                        results.append((chunk_label, chunk_tsv))
                        idx += 2
                        continue
                    logging.warning(
                        "2-year chunk %s for slice %s (states=%s) was not "
                        "valid TSV; falling back to single-year chunks.",
                        chunk_label,
                        slice_spec.name,
                        state_fips or "all",
                    )
                except Exception as e:
                    logging.warning(
                        "2-year chunk %s for slice %s (states=%s) failed (%s); "
                        "falling back to single-year chunks.",
                        chunk_label,
                        slice_spec.name,
                        state_fips or "all",
                        e,
                    )
                use_single_years = True

            single_year = years[idx]
            can_age_split = "D158.V5" in slice_spec.group_bys

            if not use_age_buckets:
                time.sleep(self.delay)
                try:
                    sy_text = self.execute_query(
                        group_bys=slice_spec.group_bys,
                        years=[single_year],
                        state_fips=state_fips,
                        max_retries=2 if can_age_split else 5,
                    )
                    if self._is_valid_tsv(sy_text, slice_spec.expected_header):
                        results.append((single_year, sy_text))
                        idx += 1
                        continue
                    if not can_age_split:
                        raise ValueError(
                            f"CDC WONDER returned invalid TSV for slice "
                            f"{slice_spec.name} (states={state_fips or 'all'}, "
                            f"year={single_year}; expected header "
                            f"{slice_spec.expected_header!r}).")
                    logging.warning(
                        "Single-year query %s for slice %s (states=%s) was not "
                        "valid TSV; falling back to age-group buckets.",
                        single_year,
                        slice_spec.name,
                        state_fips or "all",
                    )
                except Exception as e:
                    if not can_age_split:
                        raise
                    logging.warning(
                        "Single-year query %s for slice %s (states=%s) failed "
                        "(%s); falling back to age-group buckets.",
                        single_year,
                        slice_spec.name,
                        state_fips or "all",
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

            for bucket_label, age_codes in age_buckets:
                time.sleep(self.delay)
                bucket_tsv = self.execute_query(
                    group_bys=slice_spec.group_bys,
                    years=[single_year],
                    state_fips=state_fips,
                    age_groups=age_codes,
                )
                if not self._is_valid_tsv(bucket_tsv,
                                          slice_spec.expected_header):
                    raise ValueError(
                        f"CDC WONDER returned invalid TSV for slice "
                        f"{slice_spec.name} (states={state_fips or 'all'}, "
                        f"year={single_year}, ages={age_codes}; expected "
                        f"header {slice_spec.expected_header!r}).")
                if not _tsv_has_data_rows(bucket_tsv):
                    logging.info(
                        "Age bucket %s (%s) for %s (states=%s, year=%s) "
                        "returned 0 observation rows; skipping empty chunk.",
                        bucket_label,
                        age_codes,
                        slice_spec.name,
                        state_fips or "all",
                        single_year,
                    )
                    continue
                results.append((f"{single_year}_{bucket_label}", bucket_tsv))
            idx += 1

        return results


def _tsv_has_data_rows(raw_tsv: str) -> bool:
    """Returns True if a CDC WONDER TSV export contains >= 1 non-Total row."""
    reader = csv.reader(io.StringIO(raw_tsv), delimiter="\t")
    header = next(reader, None)
    if not header:
        return False
    for row in reader:
        if not row:
            continue
        first_cell = row[0].strip()
        second_cell = row[1].strip() if len(row) > 1 else ""
        if first_cell.startswith("---") or second_cell.startswith("---"):
            break
        if first_cell.lower() == "total":
            continue
        return True
    return False


def _get_target_csv_files(output_dir: str, prefix: str) -> List[Path]:
    """Returns existing CSV files matching `<prefix>.csv` or year chunks."""
    base_dir = Path(output_dir)
    if not base_dir.exists():
        return []
    pattern = re.compile(
        rf"^{re.escape(prefix)}(?:_\d{{4}}(?:_\d{{4}}|_(?:a\d+|ns))?)?\.csv$")
    return sorted(
        p for p in base_dir.glob(f"{prefix}*.csv") if pattern.match(p.name))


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
            if not header:
                return None
            year_col_idx = _find_year_col_idx(header)
            for row in reader:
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
    try:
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
                year_val = (row[year_col_idx].strip()
                            if len(row) > year_col_idx else "")
                if year_val in years_to_remove:
                    removed_any = True
                    continue
                kept_rows.append(row)
                if year_val:
                    kept_by_year.setdefault(year_val, []).append(row)
    except OSError as e:
        logging.warning("Could not prune stale years from %s: %s", csv_path, e)
        return

    if not kept_rows:
        try:
            csv_path.unlink()
        except OSError as e:
            logging.warning("Could not remove emptied file %s: %s", csv_path, e)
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


def is_target_downloaded(
    output_dir: str,
    prefix: str,
    years: Optional[Sequence[str]] = None,
) -> bool:
    """Checks whether valid CSV files already exist covering requested years."""
    matches = _get_target_csv_files(output_dir, prefix)
    if not matches:
        return False

    single_file = Path(output_dir) / f"{prefix}.csv"
    single_file_years: Set[str] = set()
    if single_file.exists():
        parsed_years = _get_csv_years(single_file)
        if not parsed_years:
            return False
        single_file_years = parsed_years

    chunk_files = [f for f in matches if f.name != single_file.name]
    if not years:
        return bool(single_file_years) or any(
            _has_data_rows(f) for f in chunk_files)

    # Detect duplicate overlap between combined <prefix>.csv and year chunks.
    if single_file_years and chunk_files:
        for f in chunk_files:
            range_match = re.search(r"_(\d{4})_(\d{4})\.csv$", f.name)
            yr_match = re.search(r"_(\d{4})(?:_(?:a\d+|ns))?\.csv$", f.name)
            if range_match:
                s_yr = int(range_match.group(1))
                e_yr = int(range_match.group(2))
                if any(
                        str(yr) in single_file_years
                        for yr in range(s_yr, e_yr + 1)):
                    return False
            elif yr_match and yr_match.group(1) in single_file_years:
                return False

    for y in years:
        if y in single_file_years:
            continue
        year_covered = False
        age_buckets_found = set()
        for f in chunk_files:
            if not _has_data_rows(f):
                continue
            age_match = re.search(rf"_{re.escape(y)}_(a\d+|ns)\.csv$", f.name)
            if age_match:
                age_buckets_found.add(age_match.group(1))
                continue
            if f.name.endswith(f"_{y}.csv"):
                year_covered = True
                break
            range_match = re.search(r"_(\d{4})_(\d{4})\.csv$", f.name)
            if range_match and y.isdigit():
                start_yr = int(range_match.group(1))
                end_yr = int(range_match.group(2))
                if start_yr <= int(y) <= end_yr:
                    year_covered = True
                    break
        if not year_covered and REQUIRED_AGE_BUCKET_LABELS.issubset(
                age_buckets_found):
            year_covered = True
        if not year_covered:
            return False
    return True


def _purge_stale_files(
    output_dir: str,
    prefix: str,
    years: Optional[Sequence[str]] = None,
    purge_all: bool = True,
) -> None:
    """Removes or prunes stale CSV files for a slice before saving chunks."""
    base_dir = Path(output_dir)
    if not base_dir.exists():
        return
    year_set = set(years or ())
    candidates = list(_get_target_csv_files(output_dir, prefix))
    legacy_batch_re = re.compile(
        rf"^{re.escape(prefix)}_b\d+_(\d{{4}}).*\.csv$")
    for p in sorted(base_dir.glob(f"{prefix}_b*.csv")):
        if legacy_batch_re.match(p.name):
            candidates.append(p)

    for stale_file in candidates:
        if not purge_all and year_set:
            if stale_file.name == f"{prefix}.csv":
                _prune_csv_years(
                    stale_file,
                    prefix,
                    year_set,
                    rename_by_remaining=False,
                )
                continue
            legacy_match = legacy_batch_re.match(stale_file.name)
            if legacy_match:
                if legacy_match.group(1) not in year_set:
                    continue
            else:
                range_match = re.search(r"_(\d{4})_(\d{4})\.csv$",
                                        stale_file.name)
                yr_match = re.search(r"_(\d{4})(?:_(?:a\d+|ns))?\.csv$",
                                     stale_file.name)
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
        try:
            stale_file.unlink()
        except OSError as e:
            logging.warning("Could not remove stale file %s: %s", stale_file, e)


@retry(
    tries=3,
    delay=5,
    backoff=2,
    exceptions=(
        google_exceptions.GoogleAPIError,
        requests.RequestException,
        ConnectionError,
        TimeoutError,
    ),
)
def sync_gcs_csv_prefix(
    gcs_bucket: str,
    gcs_prefix: str,
    dest_dir: str,
    skip_existing: bool = False,
) -> List[str]:
    """Downloads all CSV blobs from a GCS prefix into dest_dir atomically.

    Args:
      gcs_bucket: GCS bucket name.
      gcs_prefix: Prefix path inside the bucket.
      dest_dir: Local destination directory.
      skip_existing: If True, skip downloading blobs already present and valid.

    Returns:
      Sorted list of downloaded/verified local CSV file paths.

    Raises:
      FileNotFoundError: If no CSV blobs exist under gs://gcs_bucket/gcs_prefix.
      ValueError: If any downloaded CSV has no observation rows.
    """
    os.makedirs(dest_dir, exist_ok=True)
    normalized_prefix = gcs_prefix.strip("/")
    list_prefix = f"{normalized_prefix}/" if normalized_prefix else ""

    client = storage.Client()
    blobs = sorted(
        (b for b in client.list_blobs(gcs_bucket, prefix=list_prefix)
         if b.name.endswith(".csv") and not b.name.endswith("/")),
        key=lambda b: b.name,
    )
    if not blobs:
        raise FileNotFoundError(
            f"No CSV files found under gs://{gcs_bucket}/{list_prefix}.")

    expected_filenames = {os.path.basename(b.name) for b in blobs}
    synced_paths: List[str] = []
    for blob in blobs:
        filename = os.path.basename(blob.name)
        dest_path = Path(dest_dir) / filename
        gcs_uri = f"gs://{gcs_bucket}/{blob.name}"

        if skip_existing and _has_data_rows(dest_path):
            logging.info("Skipping existing valid file %s (source: %s)",
                         dest_path, gcs_uri)
            synced_paths.append(str(dest_path))
            continue

        temp_path = Path(f"{dest_path}.tmp")
        logging.info("Downloading %s -> %s", gcs_uri, dest_path)
        try:
            blob.download_to_filename(str(temp_path), timeout=300)
            if not _has_data_rows(temp_path):
                raise ValueError(
                    f"Downloaded GCS file {gcs_uri} contains no observation "
                    f"data.")
            os.replace(temp_path, dest_path)
        except Exception:
            if temp_path.exists():
                temp_path.unlink()
            raise

        logging.info("Downloaded %s -> %s (%d bytes)", gcs_uri, dest_path,
                     dest_path.stat().st_size)
        synced_paths.append(str(dest_path))

    for existing in Path(dest_dir).glob("*.csv"):
        if existing.name not in expected_filenames:
            logging.info("Removing stale local file not in GCS: %s", existing)
            existing.unlink()

    logging.info("Synced %d CSV files from gs://%s/%s to %s.",
                 len(synced_paths), gcs_bucket, list_prefix, dest_dir)
    return synced_paths


def _county_initial_chunk_years(slice_spec: SliceSpec,
                                state_fips: str) -> Optional[int]:
    """Determines initial year-chunk size for a county slice and state FIPS."""
    if slice_spec.initial_chunk_years is not None:
        return slice_spec.initial_chunk_years
    if state_fips in SINGLE_YEAR_STATES:
        return 1
    if state_fips in LARGE_STATES:
        return 2
    return None


def download_live_d158_slices(
    output_dir: str,
    years: List[str],
    slices: Optional[Sequence[str]] = None,
    states: Optional[Sequence[str]] = None,
    delay: float = 3.0,
    timeout: int = 120,
    skip_existing: bool = True,
    batch_size: int = 10,
    batch_cooldown: float = 20.0,
) -> Tuple[int, int]:
    """Downloads selected D158 non-race slices live from CDC WONDER.

    Args:
      output_dir: Destination directory for raw D158 CSVs.
      years: Requested year strings (filtered against F_D158.V1 options).
      slices: Slice names to download (defaults to all 9 SLICE_SPECS).
      states: 2-digit state FIPS codes for county-level slices (partial lists
        are rejected when state-level slices are selected).
      delay: Delay in seconds between queries.
      timeout: HTTP timeout in seconds.
      skip_existing: Skip targets with complete valid CSVs already on disk.
      batch_size: Rotate session after this many county state downloads.
      batch_cooldown: Cooldown seconds before rotating session.

    Returns:
      Tuple of (total_files_saved, total_rows_saved).

    Raises:
      ValueError: If an unknown slice name, invalid state FIPS, or partial
        state filter on state-level slices is specified.
      RuntimeError: If one or more slices/states fail to download.
    """
    if slices:
        unknown_slices = [s for s in slices if s not in SLICE_SPECS_BY_NAME]
        if unknown_slices:
            raise ValueError(
                f"Unknown slice name(s): {unknown_slices}. Valid slices: "
                f"{sorted(SLICE_SPECS_BY_NAME)}")
        selected_specs = [SLICE_SPECS_BY_NAME[s] for s in slices]
    else:
        selected_specs = list(SLICE_SPECS)

    if states:
        state_list = [s.strip().zfill(2) for s in states]
        unknown_states = [s for s in state_list if s not in US_STATES]
        if unknown_states:
            raise ValueError(
                f"Unknown state FIPS code(s): {unknown_states}. Expected "
                f"2-digit US state/DC FIPS codes.")
    else:
        state_list = sorted(US_STATES.keys())

    is_all_states = set(state_list) == set(US_STATES.keys())
    if not is_all_states:
        state_slices = [
            spec.name for spec in selected_specs if spec.level == "state"
        ]
        if state_slices:
            raise ValueError(
                f"Partial --states filter ({state_list}) cannot be used with "
                f"shared state-level slice(s) {state_slices}, which write all "
                f"states into shared CSVs. Pass --states=all or select only "
                f"county-level slices.")

    os.makedirs(output_dir, exist_ok=True)

    downloader = CdcWonderMortalityDownloader(timeout=timeout, delay=delay)
    total_files = 0
    total_rows = 0
    failed_targets: List[str] = []

    def _ensure_session() -> List[str]:
        nonlocal years
        if downloader.action_url is None:
            downloader.init_session()
            years = downloader.filter_available_years(years)
        return years

    def _save_chunks(prefix: str, chunks: List[Tuple[str, str]]) -> None:
        nonlocal total_files, total_rows
        for chunk_label, tsv_data in chunks:
            filename = (f"{prefix}.csv" if chunk_label == "all" else
                        f"{prefix}_{chunk_label}.csv")
            filepath = os.path.join(output_dir, filename)
            rows = save_tsv_as_csv(tsv_data, filepath)
            total_files += 1
            total_rows += rows
            logging.info("Saved %s with %d rows.", filename, rows)

    for spec in selected_specs:
        if spec.level in ("country", "state"):
            # Shared country/state CSVs always query F_D158.V9=*All*
            # (state_fips=None) so all 50 states + DC are included and
            # Connecticut's 2022+ state denominators are preserved.
            target_prefix = spec.file_prefix
            target_label = spec.name

            if skip_existing and is_target_downloaded(
                    output_dir, target_prefix, years=years):
                logging.info(
                    "Skipping slice %s: valid CSV(s) already exist.",
                    target_label,
                )
                continue

            _ensure_session()
            if skip_existing and is_target_downloaded(
                    output_dir, target_prefix, years=years):
                logging.info(
                    "Skipping slice %s after year discovery (%s): valid "
                    "CSV(s) already exist.",
                    target_label,
                    years,
                )
                continue

            try:
                chunks = downloader.download_slice_chunks(
                    slice_spec=spec,
                    years=years,
                    state_fips=None,
                )
                purge_all = any(lbl == "all" for lbl, _ in chunks)
                _purge_stale_files(
                    output_dir,
                    target_prefix,
                    years=years,
                    purge_all=purge_all,
                )
                _save_chunks(target_prefix, chunks)
            except Exception as e:
                logging.error(
                    "Failed downloading slice %s: %s",
                    target_label,
                    e,
                    exc_info=True,
                )
                failed_targets.append(target_label)
                try:
                    downloader.init_session()
                except Exception as init_err:
                    logging.warning(
                        "Session renewal after failure failed: %s",
                        init_err,
                    )
                    downloader.action_url = None
            continue

        # County-level slices loop over states to stay under WONDER's 75k cap.
        states_in_batch = 0
        for idx, state_fips in enumerate(state_list, start=1):
            state_name = US_STATES.get(state_fips, f"FIPS-{state_fips}")
            target_prefix = f"{spec.file_prefix}_{state_fips}"

            if skip_existing and is_target_downloaded(
                    output_dir, target_prefix, years=years):
                logging.info("[%s %d/%d] Skipping %s (FIPS %s).", spec.name,
                             idx, len(state_list), state_name, state_fips)
                continue

            _ensure_session()
            if skip_existing and is_target_downloaded(
                    output_dir, target_prefix, years=years):
                logging.info(
                    "[%s %d/%d] Skipping %s (FIPS %s) after year discovery.",
                    spec.name, idx, len(state_list), state_name, state_fips)
                continue

            state_succeeded = False
            try:
                init_chunk = _county_initial_chunk_years(spec, state_fips)
                chunks = downloader.download_slice_chunks(
                    slice_spec=spec,
                    years=years,
                    state_fips=[state_fips],
                    initial_chunk_years=init_chunk,
                )
                purge_all = any(lbl == "all" for lbl, _ in chunks)
                _purge_stale_files(
                    output_dir,
                    target_prefix,
                    years=years,
                    purge_all=purge_all,
                )
                _save_chunks(target_prefix, chunks)
                states_in_batch += 1
                state_succeeded = True
            except Exception as e:
                logging.error(
                    "Failed downloading slice %s for %s (FIPS %s): %s",
                    spec.name,
                    state_name,
                    state_fips,
                    e,
                    exc_info=True,
                )
                failed_targets.append(f"{spec.name}:{state_name}")
                try:
                    downloader.init_session()
                except Exception as init_err:
                    logging.warning("Session renewal after failure failed: %s",
                                    init_err)
                    downloader.action_url = None

            if (state_succeeded and states_in_batch >= batch_size and
                    idx < len(state_list)):
                logging.info(
                    "Processed batch of %d states for %s. Cooling down %.1fs "
                    "and refreshing session.",
                    states_in_batch,
                    spec.name,
                    batch_cooldown,
                )
                time.sleep(batch_cooldown)
                states_in_batch = 0
                try:
                    downloader.init_session()
                except Exception as init_err:
                    logging.warning(
                        "Proactive session refresh after batch failed: %s",
                        init_err)
                    downloader.action_url = None

    logging.info(
        "Live D158 download complete: saved %d file(s) with %d total rows in "
        "%s.",
        total_files,
        total_rows,
        output_dir,
    )
    if failed_targets:
        raise RuntimeError(f"Failed to download CDC WONDER D158 targets: "
                           f"{', '.join(failed_targets)}")
    return total_files, total_rows


def main(argv: Sequence[str]) -> None:
    if len(argv) > 1:
        raise app.UsageError("Too many command-line arguments.")

    if not FLAGS.refresh_live:
        logging.info(
            "Running in semi-automated GCS staging mode (--refresh_live=False)."
        )
        sync_gcs_csv_prefix(
            gcs_bucket=FLAGS.gcs_bucket,
            gcs_prefix=FLAGS.gcs_input_prefix,
            dest_dir=FLAGS.output_dir,
            skip_existing=False,
        )
        return

    years = parse_year_list(FLAGS.years)
    if FLAGS.slices.lower() == "all":
        slices = [spec.name for spec in SLICE_SPECS]
    else:
        slices = [s.strip() for s in FLAGS.slices.split(",") if s.strip()]
        unknown = [s for s in slices if s not in SLICE_SPECS_BY_NAME]
        if unknown:
            raise ValueError(f"Unknown slice name(s): {unknown}. Valid slices: "
                             f"{sorted(SLICE_SPECS_BY_NAME)}")

    if FLAGS.states.lower() == "all":
        states = sorted(US_STATES.keys())
    else:
        states = [
            s.strip().zfill(2) for s in FLAGS.states.split(",") if s.strip()
        ]

    logging.info(
        "Running in live CDC WONDER D158 refresh mode for slices=%s, "
        "%d states, years=%s.",
        slices,
        len(states),
        years,
    )
    download_live_d158_slices(
        output_dir=FLAGS.output_dir,
        years=years,
        slices=slices,
        states=states,
        delay=FLAGS.delay,
        timeout=FLAGS.timeout,
        skip_existing=FLAGS.skip_existing,
        batch_size=FLAGS.batch_size,
        batch_cooldown=FLAGS.batch_cooldown,
    )


if __name__ == "__main__":
    _define_flags()
    app.run(main)
