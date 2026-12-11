# Copyright 2026 Google LLC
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
"""Downloads and normalizes NCES EDGE ACS-ED 5-Year School District tables.

Fetches the 5 ACS-ED 5-Year profile tables (CDP02, CDP03, CDP04 for public
school children population 105; PDP02, PDP03 for parents population 205) across
all US school districts (USSchoolDistrictAll) directly from the NCES EDGE
TableViewer JSON export API.

Why this script uses requests.Session directly instead of util/download_util.py:
NCES EDGE exports require a multi-step JSON POST -> temporary ZIP GET workflow
with long server-side CSV generation read timeouts, strict separation between
transient (429/5xx/ReadTimeout) and permanent (4xx) errors, ZIP integrity
validation against soft-404 HTML pages, and no global sqlite requests_cache
side effects.

Date-range policy:
By default (--start_year=2012, --end_year=0), the script discovers all
available 5-year ACS-ED releases from 2012 through the latest published year
(automatically picking up future annual releases such as 2025, 2026, 2027+).
2012 (2008-2012 5-year release) is the earliest release containing all 31
whitelisted concepts across all 5 tables (2009 lacks parent tables PDP02/PDP03;
2010-2011 lack disability and health insurance coverage variables).
"""

from collections.abc import Sequence
from concurrent import futures
import csv
import dataclasses
import io
import json
import os
import re
import shutil
import tempfile
import threading
import time
from typing import Any
from xml.etree import ElementTree
import zipfile

from absl import app
from absl import flags
from absl import logging
import requests

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

NCES_BASE_URL = 'https://nces.ed.gov'
DATASET_DROPDOWN_URL = (
    f'{NCES_BASE_URL}/programs/edge/TableViewer/DatasetDropdown')
TABLE_EXPORT_URL = (
    f'{NCES_BASE_URL}/programs/edge/TableViewer/TableExportToCSV')

# 5-year ACS-ED profile tables covering public school children (pop 105)
# and parents of children enrolled in public school (pop 205).
TABLE_SPECS: tuple[tuple[str, str], ...] = (
    ('105', 'CDP02'),
    ('105', 'CDP03'),
    ('105', 'CDP04'),
    ('205', 'PDP02'),
    ('205', 'PDP03'),
)

# Earliest 5-year release with full coverage of all 31 concepts (114 StatVars).
DEFAULT_START_YEAR = 2012

# HTTP client timeout and retry configuration.
CONNECT_TIMEOUT_SECS = 30
EXPORT_READ_TIMEOUT_SECS = 180
DOWNLOAD_READ_TIMEOUT_SECS = 180
MAX_RETRIES = 4
BASE_BACKOFF_SECS = 2.0
TRANSIENT_HTTP_STATUS_CODES = frozenset({429, 500, 502, 503, 504})

_XLSX_NS = {'s': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
_XLSX_TEXT_TAG = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}t'
_VAR_CODE_RE = re.compile(r'^((?:CDP0[234]|PDP0[23])_\d+)(est|pct|moe|pctmoe)$')
_OPTION_YEAR_RE = re.compile(r'value=["\']acsProfile/(\d{4})["\']')
_SOFT_404_PATTERNS = (
    'page not found',
    '404 - file or directory not found',
    'server error in',
    'an error occurred while processing your request',
)

# Source variable suffix -> canonical output column suffix mappings matching
# acsed_5yr_pvmap.csv.
_COUNT_AND_PERCENT_SUFFIXES: tuple[tuple[str, str], ...] = (
    ('est', '_count'),
    ('moe', '_count_moe'),
    ('pct', '_percent'),
    ('pctmoe', '_percent_moe'),
)
_DOLLARS_SUFFIXES: tuple[tuple[str, str], ...] = (
    ('est', '_dollars'),
    ('moe', '_dollars_moe'),
)
_PERCENT_ONLY_SUFFIXES: tuple[tuple[str, str], ...] = (
    ('pct', '_percent'),
    ('pctmoe', '_percent_moe'),
)


@dataclasses.dataclass(frozen=True)
class ConceptSpec:
    """Semantic specification for resolving a whitelisted ACS-ED concept.

    Attributes:
        concept_id: Canonical lowercase concept identifier prefix used in
            normalized CSV column names and acsed_5yr_pvmap.csv.
        table: ACS-ED profile table code (e.g., 'CDP02', 'PDP03').
        suffix_to_col_suffix: Ordered pairs mapping NCES variable suffixes
            ('est', 'moe', 'pct', 'pctmoe') to canonical column suffixes.
        section_prefix: Expected lowercase prefix of the third semicolon-
            delimited segment (section title) in RecordLayouts.xlsx.
        parent_segment: Optional exact lowercase match required for the
            second-to-last semicolon-delimited description segment.
        leaf_segments: Accepted lowercase leaf description strings across
            Census release eras.
    """

    concept_id: str
    table: str
    suffix_to_col_suffix: tuple[tuple[str, str], ...]
    section_prefix: str
    parent_segment: str | None
    leaf_segments: frozenset[str]


# All 31 whitelisted ACS-ED concepts producing the 114 Data Commons StatVars.
# Matched dynamically per year against RecordLayouts.xlsx semicolon-delimited
# descriptions so Census variable renumbering (e.g., 2019 HOUSEHOLDS BY TYPE
# reorganization, 2020 LANGUAGE SPOKEN AT HOME shift) never corrupts mappings.
CONCEPT_SPECS: tuple[ConceptSpec, ...] = (
    ConceptSpec(
        concept_id='household_married_couple',
        table='CDP02',
        suffix_to_col_suffix=_COUNT_AND_PERCENT_SUFFIXES,
        section_prefix='households by type',
        parent_segment=None,
        leaf_segments=frozenset({
            'married-couple family',
            'married-couple household',
        }),
    ),
    ConceptSpec(
        concept_id='household_single_father',
        table='CDP02',
        suffix_to_col_suffix=_COUNT_AND_PERCENT_SUFFIXES,
        section_prefix='households by type',
        parent_segment=None,
        leaf_segments=frozenset({
            'male householder, no wife present, family',
            'male householder, no spouse/partner present',
        }),
    ),
    ConceptSpec(
        concept_id='household_single_mother',
        table='CDP02',
        suffix_to_col_suffix=_COUNT_AND_PERCENT_SUFFIXES,
        section_prefix='households by type',
        parent_segment=None,
        leaf_segments=frozenset({
            'female householder, no husband present, family',
            'female householder, no spouse/partner present',
        }),
    ),
    ConceptSpec(
        concept_id='child_with_disability',
        table='CDP02',
        suffix_to_col_suffix=_COUNT_AND_PERCENT_SUFFIXES,
        section_prefix='disability status',
        parent_segment='total civilian noninstitutionalized population',
        leaf_segments=frozenset({'with a disability'}),
    ),
    ConceptSpec(
        concept_id='child_lang_english_only',
        table='CDP02',
        suffix_to_col_suffix=_COUNT_AND_PERCENT_SUFFIXES,
        section_prefix='language spoken at home',
        parent_segment='population 5 years and over',
        leaf_segments=frozenset({'english only'}),
    ),
    ConceptSpec(
        concept_id='child_lang_other_than_english',
        table='CDP02',
        suffix_to_col_suffix=_COUNT_AND_PERCENT_SUFFIXES,
        section_prefix='language spoken at home',
        parent_segment='population 5 years and over',
        leaf_segments=frozenset({'language other than english'}),
    ),
    ConceptSpec(
        concept_id='child_lang_speak_english_less_than_very_well',
        table='CDP02',
        suffix_to_col_suffix=_COUNT_AND_PERCENT_SUFFIXES,
        section_prefix='language spoken at home',
        parent_segment='language other than english',
        leaf_segments=frozenset({'speak english less than "very well"'}),
    ),
    ConceptSpec(
        concept_id='household_median_income',
        table='CDP03',
        suffix_to_col_suffix=_DOLLARS_SUFFIXES,
        section_prefix='income and benefits',
        parent_segment='total households',
        leaf_segments=frozenset({'median household income (dollars)'}),
    ),
    ConceptSpec(
        concept_id='household_food_stamps',
        table='CDP03',
        suffix_to_col_suffix=_COUNT_AND_PERCENT_SUFFIXES,
        section_prefix='income and benefits',
        parent_segment='total households',
        leaf_segments=frozenset(
            {'with food stamp/snap benefits in the past 12 months'}),
    ),
    ConceptSpec(
        concept_id='family_median_income',
        table='CDP03',
        suffix_to_col_suffix=_DOLLARS_SUFFIXES,
        section_prefix='income and benefits',
        parent_segment='families',
        leaf_segments=frozenset({'median family income (dollars)'}),
    ),
    ConceptSpec(
        concept_id='child_with_health_insurance',
        table='CDP03',
        suffix_to_col_suffix=_COUNT_AND_PERCENT_SUFFIXES,
        section_prefix='health insurance coverage',
        parent_segment='civilian noninstitutionalized population',
        leaf_segments=frozenset({'with health insurance coverage'}),
    ),
    ConceptSpec(
        concept_id='child_no_health_insurance',
        table='CDP03',
        suffix_to_col_suffix=_COUNT_AND_PERCENT_SUFFIXES,
        section_prefix='health insurance coverage',
        parent_segment='civilian noninstitutionalized population',
        leaf_segments=frozenset({'no health insurance coverage'}),
    ),
    ConceptSpec(
        concept_id='family_below_poverty',
        table='CDP03',
        suffix_to_col_suffix=_PERCENT_ONLY_SUFFIXES,
        section_prefix=(
            'percentage of families and people whose income in the past 12 '
            'months is below the poverty level'),
        parent_segment=None,
        leaf_segments=frozenset({'all families'}),
    ),
    ConceptSpec(
        concept_id='housing_owner_occupied',
        table='CDP04',
        suffix_to_col_suffix=_COUNT_AND_PERCENT_SUFFIXES,
        section_prefix='housing tenure',
        parent_segment='occupied housing units',
        leaf_segments=frozenset({'owner-occupied'}),
    ),
    ConceptSpec(
        concept_id='housing_renter_occupied',
        table='CDP04',
        suffix_to_col_suffix=_COUNT_AND_PERCENT_SUFFIXES,
        section_prefix='housing tenure',
        parent_segment='occupied housing units',
        leaf_segments=frozenset({'renter-occupied'}),
    ),
    ConceptSpec(
        concept_id='parent_edu_less_than_9th',
        table='PDP02',
        suffix_to_col_suffix=_COUNT_AND_PERCENT_SUFFIXES,
        section_prefix='educational attainment',
        parent_segment='population 25 years and over',
        leaf_segments=frozenset({'less than 9th grade'}),
    ),
    ConceptSpec(
        concept_id='parent_edu_9th_to_12th_no_diploma',
        table='PDP02',
        suffix_to_col_suffix=_COUNT_AND_PERCENT_SUFFIXES,
        section_prefix='educational attainment',
        parent_segment='population 25 years and over',
        leaf_segments=frozenset({'9th to 12th grade, no diploma'}),
    ),
    ConceptSpec(
        concept_id='parent_edu_high_school_grad',
        table='PDP02',
        suffix_to_col_suffix=_COUNT_AND_PERCENT_SUFFIXES,
        section_prefix='educational attainment',
        parent_segment='population 25 years and over',
        leaf_segments=frozenset({'high school graduate (includes equivalency)'
                                }),
    ),
    ConceptSpec(
        concept_id='parent_edu_some_college_no_degree',
        table='PDP02',
        suffix_to_col_suffix=_COUNT_AND_PERCENT_SUFFIXES,
        section_prefix='educational attainment',
        parent_segment='population 25 years and over',
        leaf_segments=frozenset({'some college, no degree'}),
    ),
    ConceptSpec(
        concept_id='parent_edu_associates_degree',
        table='PDP02',
        suffix_to_col_suffix=_COUNT_AND_PERCENT_SUFFIXES,
        section_prefix='educational attainment',
        parent_segment='population 25 years and over',
        leaf_segments=frozenset({"associate's degree"}),
    ),
    ConceptSpec(
        concept_id='parent_edu_bachelors_degree',
        table='PDP02',
        suffix_to_col_suffix=_COUNT_AND_PERCENT_SUFFIXES,
        section_prefix='educational attainment',
        parent_segment='population 25 years and over',
        leaf_segments=frozenset({"bachelor's degree"}),
    ),
    ConceptSpec(
        concept_id='parent_edu_grad_or_prof_degree',
        table='PDP02',
        suffix_to_col_suffix=_COUNT_AND_PERCENT_SUFFIXES,
        section_prefix='educational attainment',
        parent_segment='population 25 years and over',
        leaf_segments=frozenset({'graduate or professional degree'}),
    ),
    ConceptSpec(
        concept_id='parent_edu_high_school_or_higher',
        table='PDP02',
        suffix_to_col_suffix=_PERCENT_ONLY_SUFFIXES,
        section_prefix='educational attainment',
        parent_segment='population 25 years and over',
        leaf_segments=frozenset({
            'percent high school graduate or higher',
            'high school graduate or higher',
        }),
    ),
    ConceptSpec(
        concept_id='parent_edu_bachelors_or_higher',
        table='PDP02',
        suffix_to_col_suffix=_PERCENT_ONLY_SUFFIXES,
        section_prefix='educational attainment',
        parent_segment='population 25 years and over',
        leaf_segments=frozenset({
            "percent bachelor's degree or higher",
            "bachelor's degree or higher",
        }),
    ),
    ConceptSpec(
        concept_id='parent_in_labor_force',
        table='PDP03',
        suffix_to_col_suffix=_COUNT_AND_PERCENT_SUFFIXES,
        section_prefix='employment status',
        parent_segment='population 16 years and over',
        leaf_segments=frozenset({'in labor force'}),
    ),
    ConceptSpec(
        concept_id='parent_not_in_labor_force',
        table='PDP03',
        suffix_to_col_suffix=_COUNT_AND_PERCENT_SUFFIXES,
        section_prefix='employment status',
        parent_segment='population 16 years and over',
        leaf_segments=frozenset({'not in labor force'}),
    ),
    ConceptSpec(
        concept_id='parent_occ_mgmt_bus_sci_arts',
        table='PDP03',
        suffix_to_col_suffix=_COUNT_AND_PERCENT_SUFFIXES,
        section_prefix='occupation',
        parent_segment='civilian employed population 16 years and over',
        leaf_segments=frozenset(
            {'management, business, science, and arts occupations'}),
    ),
    ConceptSpec(
        concept_id='parent_occ_service',
        table='PDP03',
        suffix_to_col_suffix=_COUNT_AND_PERCENT_SUFFIXES,
        section_prefix='occupation',
        parent_segment='civilian employed population 16 years and over',
        leaf_segments=frozenset({'service occupations'}),
    ),
    ConceptSpec(
        concept_id='parent_occ_sales_office',
        table='PDP03',
        suffix_to_col_suffix=_COUNT_AND_PERCENT_SUFFIXES,
        section_prefix='occupation',
        parent_segment='civilian employed population 16 years and over',
        leaf_segments=frozenset({'sales and office occupations'}),
    ),
    ConceptSpec(
        concept_id='parent_occ_nat_res_const_maint',
        table='PDP03',
        suffix_to_col_suffix=_COUNT_AND_PERCENT_SUFFIXES,
        section_prefix='occupation',
        parent_segment='civilian employed population 16 years and over',
        leaf_segments=frozenset(
            {'natural resources, construction, and maintenance occupations'}),
    ),
    ConceptSpec(
        concept_id='parent_occ_prod_trans_mat_moving',
        table='PDP03',
        suffix_to_col_suffix=_COUNT_AND_PERCENT_SUFFIXES,
        section_prefix='occupation',
        parent_segment='civilian employed population 16 years and over',
        leaf_segments=frozenset(
            {'production, transportation, and material moving occupations'}),
    ),
)

CANONICAL_VALUE_COLUMNS: tuple[str, ...] = tuple(
    sorted(spec.concept_id + col_suf
           for spec in CONCEPT_SPECS
           for _, col_suf in spec.suffix_to_col_suffix))

FLAGS = flags.FLAGS


def _define_flags() -> None:
    """Defines CLI flags for script execution without import-time side effects."""
    flags.DEFINE_integer(
        'start_year',
        DEFAULT_START_YEAR,
        'Earliest ACS-ED 5-year end year to download (inclusive).',
        allow_override=True,
    )
    flags.DEFINE_integer(
        'end_year',
        0,
        'Latest ACS-ED 5-year end year to download (inclusive). 0 = '
        'auto-discover all available years >= start_year.',
        allow_override=True,
    )
    flags.DEFINE_list(
        'years',
        [],
        'Optional explicit comma-separated list of years to download '
        '(overrides --start_year and --end_year).',
        allow_override=True,
    )
    flags.DEFINE_string(
        'raw_dir',
        os.path.join(_SCRIPT_DIR, 'raw_input_files'),
        'Directory to store unaltered raw source files per year.',
        allow_override=True,
    )
    flags.DEFINE_string(
        'output_dir',
        os.path.join(_SCRIPT_DIR, 'input_files'),
        'Directory to write normalized per-year CSV files for '
        'stat_var_processor.',
        allow_override=True,
    )
    flags.DEFINE_integer(
        'max_workers',
        2,
        'Maximum number of concurrent table download workers.',
        allow_override=True,
    )
    flags.DEFINE_bool(
        'skip_download',
        False,
        'If True, skip HTTP downloads and normalize existing files in '
        '--raw_dir.',
        allow_override=True,
    )


def build_session() -> requests.Session:
    """Creates a configured requests.Session with a descriptive User-Agent.

    Returns:
        A new requests.Session with standard Data Commons headers set.
    """
    session = requests.Session()
    session.headers.update({
        'User-Agent': 'DataCommons-ACSED5YrSurvey-Importer/1.0',
        'Accept': 'application/json, */*',
    })
    return session


def _check_not_soft_404(content: bytes, url: str) -> None:
    """Validates that an HTTP 200 payload is not a soft-404 HTML error page.

    Args:
        content: Raw response body bytes returned by the remote server.
        url: Request URL included in diagnostic error messages.

    Raises:
        ValueError: If the payload starts with HTML or matches a known
            soft-404 error pattern.
    """
    prefix = content[:2048].lstrip().lower()
    if prefix.startswith((b'<!doctype html', b'<html')):
        decoded = prefix.decode('utf-8', errors='replace')
        for pattern in _SOFT_404_PATTERNS:
            if pattern in decoded:
                raise ValueError(
                    f'Soft-404 HTML error page returned from {url}: '
                    f'matched {pattern!r}')
        raise ValueError(
            f'Unexpected HTML document returned instead of data from {url}')


def post_json_with_retry(
    session: requests.Session,
    url: str,
    payload: dict[str, Any],
    timeout: tuple[int, int] = (CONNECT_TIMEOUT_SECS, EXPORT_READ_TIMEOUT_SECS),
    max_retries: int = MAX_RETRIES,
    backoff_secs: float = BASE_BACKOFF_SECS,
) -> dict[str, Any]:
    """Sends a JSON POST request with bounded retries on transient errors.

    Args:
        session: Reusable requests.Session for HTTP connection pooling.
        url: Destination endpoint URL.
        payload: JSON-serializable request body dictionary.
        timeout: (connect_timeout_secs, read_timeout_secs) tuple.
        max_retries: Maximum number of attempts (must be >= 1).
        backoff_secs: Base delay in seconds for exponential retry backoff.

    Returns:
        Parsed JSON object dictionary returned by the endpoint.

    Raises:
        ValueError: If max_retries < 1, response body is invalid JSON or not a
            JSON object, or the server returns a soft-404 HTML error page.
        RuntimeError: On permanent non-retryable HTTP errors or after all
            retry attempts are exhausted.
    """
    if max_retries < 1:
        raise ValueError(f'max_retries must be >= 1, got {max_retries}')
    payload_json = json.dumps(payload, sort_keys=True)
    last_error: Exception | None = None
    for attempt in range(max_retries):
        logging.info(
            'HTTP POST %s payload=%s (attempt %d/%d)',
            url,
            payload_json,
            attempt + 1,
            max_retries,
        )
        try:
            response = session.post(url, json=payload, timeout=timeout)
            status = response.status_code
            if status in TRANSIENT_HTTP_STATUS_CODES:
                raise requests.HTTPError(
                    f'Transient HTTP {status} from POST {url}',
                    response=response,
                )
            response.raise_for_status()
            _check_not_soft_404(response.content, url)
            try:
                data = response.json()
            except ValueError as err:
                raise ValueError(
                    f'Invalid JSON response from POST {url} '
                    f'(payload={payload}): {response.text[:300]!r}') from err
            if not isinstance(data, dict):
                raise ValueError(
                    f'Expected JSON object from POST {url}, got {type(data)}')
            logging.info(
                'HTTP POST %s succeeded (status=%d, bytes=%d)',
                url,
                status,
                len(response.content),
            )
            return data
        except (
                requests.exceptions.Timeout,
                requests.exceptions.ConnectionError,
                requests.exceptions.ChunkedEncodingError,
                requests.HTTPError,
        ) as err:
            resp = getattr(err, 'response', None)
            if (resp is not None and
                    resp.status_code not in TRANSIENT_HTTP_STATUS_CODES):
                logging.error(
                    'Permanent HTTP %d from POST %s payload=%s',
                    resp.status_code,
                    url,
                    payload_json,
                )
                raise RuntimeError(
                    f'Permanent HTTP {resp.status_code} from POST {url} '
                    f'(payload={payload})') from err
            last_error = err
            if attempt + 1 < max_retries:
                sleep_s = backoff_secs * (2**attempt)
                logging.warning(
                    'Transient failure on POST %s (attempt %d/%d): %s; '
                    'retrying in %.1fs',
                    url,
                    attempt + 1,
                    max_retries,
                    err,
                    sleep_s,
                )
                time.sleep(sleep_s)
    logging.error(
        'POST %s failed after %d attempts (payload=%s): %s',
        url,
        max_retries,
        payload_json,
        last_error,
    )
    raise RuntimeError(
        f'POST {url} failed after {max_retries} attempts (payload={payload})'
    ) from last_error


def download_bytes_with_retry(
    session: requests.Session,
    url: str,
    timeout: tuple[int,
                   int] = (CONNECT_TIMEOUT_SECS, DOWNLOAD_READ_TIMEOUT_SECS),
    max_retries: int = MAX_RETRIES,
    backoff_secs: float = BASE_BACKOFF_SECS,
) -> bytes:
    """Downloads binary content with bounded retries and soft-404 checks.

    Args:
        session: Reusable requests.Session for HTTP connection pooling.
        url: Resource URL to fetch via HTTP GET.
        timeout: (connect_timeout_secs, read_timeout_secs) tuple.
        max_retries: Maximum number of attempts (must be >= 1).
        backoff_secs: Base delay in seconds for exponential retry backoff.

    Returns:
        Non-empty raw bytes returned by the remote server.

    Raises:
        ValueError: If max_retries < 1, response body is empty, or the server
            returns a soft-404 HTML error page.
        RuntimeError: On permanent non-retryable HTTP errors or after all
            retry attempts are exhausted.
    """
    if max_retries < 1:
        raise ValueError(f'max_retries must be >= 1, got {max_retries}')
    last_error: Exception | None = None
    for attempt in range(max_retries):
        logging.info(
            'HTTP GET %s (attempt %d/%d)',
            url,
            attempt + 1,
            max_retries,
        )
        try:
            response = session.get(url, timeout=timeout)
            status = response.status_code
            if status in TRANSIENT_HTTP_STATUS_CODES:
                raise requests.HTTPError(
                    f'Transient HTTP {status} from GET {url}',
                    response=response,
                )
            response.raise_for_status()
            content = response.content
            if not content:
                raise ValueError(f'Empty response body from GET {url}')
            _check_not_soft_404(content, url)
            logging.info(
                'HTTP GET %s succeeded (status=%d, bytes=%d)',
                url,
                status,
                len(content),
            )
            return content
        except (
                requests.exceptions.Timeout,
                requests.exceptions.ConnectionError,
                requests.exceptions.ChunkedEncodingError,
                requests.HTTPError,
        ) as err:
            resp = getattr(err, 'response', None)
            if (resp is not None and
                    resp.status_code not in TRANSIENT_HTTP_STATUS_CODES):
                logging.error(
                    'Permanent HTTP %d from GET %s',
                    resp.status_code,
                    url,
                )
                raise RuntimeError(
                    f'Permanent HTTP {resp.status_code} from GET {url}'
                ) from err
            last_error = err
            if attempt + 1 < max_retries:
                sleep_s = backoff_secs * (2**attempt)
                logging.warning(
                    'Transient failure on GET %s (attempt %d/%d): %s; '
                    'retrying in %.1fs',
                    url,
                    attempt + 1,
                    max_retries,
                    err,
                    sleep_s,
                )
                time.sleep(sleep_s)
    logging.error(
        'GET %s failed after %d attempts: %s',
        url,
        max_retries,
        last_error,
    )
    raise RuntimeError(
        f'GET {url} failed after {max_retries} attempts') from last_error


def parse_available_years_html(dropdown_html: str) -> list[int]:
    """Extracts sorted available ACS-ED 5-year end years from dropdown HTML.

    Args:
        dropdown_html: HTML snippet returned by NCES DatasetDropdown.

    Returns:
        Sorted unique list of 4-digit release end years.

    Raises:
        ValueError: If no acsProfile/<year> options are found in the HTML.
    """
    years = sorted({int(m) for m in _OPTION_YEAR_RE.findall(dropdown_html)})
    if not years:
        raise ValueError('Failed to parse any acsProfile/<year> options from '
                         f'DatasetDropdown HTML: {dropdown_html[:300]!r}')
    return years


def discover_available_years(
    session: requests.Session,
    start_year: int = DEFAULT_START_YEAR,
    end_year: int = 0,
) -> list[int]:
    """Queries NCES EDGE DatasetDropdown for published ACS-ED 5-year releases.

    Args:
        session: Reusable requests.Session.
        start_year: Earliest release end year to include (inclusive).
        end_year: Latest release end year to include (inclusive), or <= 0 to
            include all published years through the latest available.

    Returns:
        Sorted list of matching 4-digit release end years.

    Raises:
        ValueError: If the dropdown payload is malformed or no years fall
            within [start_year, end_year].
    """
    data = post_json_with_retry(
        session,
        DATASET_DROPDOWN_URL,
        payload={'sListType': 'tables'},
    )
    dropdown_html = data.get('dropdownHtml', '')
    if not dropdown_html:
        raise ValueError(
            f'DatasetDropdown response missing dropdownHtml: {data}')
    all_years = parse_available_years_html(dropdown_html)
    selected = [
        yr for yr in all_years
        if yr >= start_year and (end_year <= 0 or yr <= end_year)
    ]
    if not selected:
        raise ValueError(
            f'No available ACS-ED years found in range '
            f'[{start_year}, {end_year or "latest"}]; available={all_years}')
    logging.info('Discovered ACS-ED years: %s (all available: %s)', selected,
                 all_years)
    return selected


def atomic_write_bytes(path: str, content: bytes) -> None:
    """Atomically writes bytes to path via a temp file in the same directory.

    Args:
        path: Destination file path.
        content: Raw bytes to write.
    """
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=parent, prefix='.tmp_')
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(content)
        os.replace(tmp_path, path)
    except Exception:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        raise


def atomic_write_text(path: str, content: str, encoding: str = 'utf-8') -> None:
    """Atomically writes encoded text to path.

    Args:
        path: Destination file path.
        content: Text string to encode and write.
        encoding: Text encoding name (defaults to 'utf-8').
    """
    atomic_write_bytes(path, content.encode(encoding))


def request_and_download_table_zip(
    session: requests.Session,
    year: int,
    pop_code: str,
    table_code: str,
) -> bytes:
    """Requests a full-US school district table export ZIP and downloads it.

    Args:
        session: Reusable requests.Session.
        year: 4-digit ACS-ED 5-year release end year.
        pop_code: NCES iteration/population code ('105' or '205').
        table_code: ACS-ED table code (e.g., 'CDP02', 'PDP03').

    Returns:
        Validated ZIP archive bytes containing the table .txt,
        RecordLayouts.xlsx, and ReadMe .pdf.

    Raises:
        ValueError: If NCES returns an empty path/filename or non-ZIP bytes.
        RuntimeError: On permanent HTTP failures or exhausted retries.
    """
    payload = {
        'iYear':
            year,
        'sDataset':
            'acsprofile',
        'sTableAttrSets': (
            f'{table_code}---{pop_code}-USSchoolDistrictAll-USSchoolDistrictAll'
        ),
    }
    meta = post_json_with_retry(session, TABLE_EXPORT_URL, payload=payload)
    filename = (meta.get('filename') or '').strip()
    raw_path = (meta.get('path') or '').strip()
    if not filename or not raw_path:
        raise ValueError(
            f'NCES export returned empty path/filename for year={year}, '
            f'table={table_code}, pop={pop_code}: {meta}')
    web_path = raw_path.replace('\\', '/').strip('/')
    download_url = f'{NCES_BASE_URL}/{web_path}/{filename}'
    zip_bytes = download_bytes_with_retry(session, download_url)
    if not zipfile.is_zipfile(io.BytesIO(zip_bytes)):
        raise ValueError(
            f'Downloaded payload from {download_url} for year={year}, '
            f'table={table_code} is not a valid ZIP archive')
    return zip_bytes


def read_record_layout_xlsx(xlsx_bytes: bytes) -> dict[str, dict[str, str]]:
    """Reads all sheets from an ACS-ED RecordLayouts.xlsx workbook.

    Uses pure Python stdlib (zipfile + xml.etree.ElementTree) so parsing works
    across both older per-table sheet layouts (2012-2018) and newer combined
    sheet layouts (2019-2024+) without extra binary dependencies.

    Args:
        xlsx_bytes: Raw bytes of the RecordLayouts.xlsx file.

    Returns:
        Mapping from base variable code (e.g., 'CDP02_3') to a dictionary of
        {suffix: description} where suffix is one of 'est', 'pct', 'moe', or
        'pctmoe'.

    Raises:
        ValueError: If the workbook has no worksheet XMLs or zero recognized
            ACS-ED variable definitions.
    """
    by_base: dict[str, dict[str, str]] = {}
    with zipfile.ZipFile(io.BytesIO(xlsx_bytes)) as xf:
        shared_strings: list[str] = []
        if 'xl/sharedStrings.xml' in xf.namelist():
            ss_root = ElementTree.fromstring(xf.read('xl/sharedStrings.xml'))
            for si in ss_root.findall('s:si', _XLSX_NS):
                text = ''.join(t.text or '' for t in si.iter(_XLSX_TEXT_TAG))
                shared_strings.append(text)

        sheet_names = sorted(n for n in xf.namelist()
                             if re.match(r'^xl/worksheets/sheet\d+\.xml$', n))
        if not sheet_names:
            raise ValueError('RecordLayouts.xlsx contains no worksheet XMLs')

        for sheet_name in sheet_names:
            root = ElementTree.fromstring(xf.read(sheet_name))
            for row in root.findall('.//s:sheetData/s:row', _XLSX_NS):
                cells: list[str] = []
                for cell in row.findall('s:c', _XLSX_NS):
                    cell_type = cell.attrib.get('t')
                    val_el = cell.find('s:v', _XLSX_NS)
                    if val_el is None:
                        is_el = cell.find('s:is', _XLSX_NS)
                        text = (''.join(
                            x.text or '' for x in is_el.iter(_XLSX_TEXT_TAG))
                                if is_el is not None else '')
                    elif cell_type == 's':
                        text = shared_strings[int(val_el.text)]
                    else:
                        text = val_el.text or ''
                    cells.append(text.strip())
                if len(cells) >= 2:
                    match = _VAR_CODE_RE.match(cells[0])
                    if match:
                        base_var, suffix = match.group(1), match.group(2)
                        by_base.setdefault(base_var, {})[suffix] = cells[1]

    if not by_base:
        raise ValueError(
            'Parsed 0 ACS-ED variable definitions from RecordLayouts.xlsx')
    return by_base


def resolve_year_column_map(
    layout_by_base: dict[str, dict[str, str]],
    year: int,
) -> dict[str, dict[str, str]]:
    """Resolves canonical output column names to exact source columns per table.

    Args:
        layout_by_base: Parsed RecordLayouts.xlsx dictionary from
            read_record_layout_xlsx().
        year: 4-digit release end year (used in diagnostic error messages).

    Returns:
        Mapping of table_code -> {source_column_name: canonical_column_name}.

    Raises:
        ValueError: If any of the 31 concepts matches 0 or >1 source variables,
            or if the resolved column count does not match
            CANONICAL_VALUE_COLUMNS.
    """
    table_col_map: dict[str, dict[str, str]] = {
        tbl: {} for _, tbl in TABLE_SPECS
    }
    errors: list[str] = []

    for spec in CONCEPT_SPECS:
        matches: list[str] = []
        required_suffixes = tuple(s for s, _ in spec.suffix_to_col_suffix)
        for base_var, suffix_descs in layout_by_base.items():
            if not base_var.startswith(spec.table + '_'):
                continue
            desc = suffix_descs.get('est') or suffix_descs.get('pct')
            if not desc:
                continue
            parts = [p.strip().lower() for p in desc.split(';')]
            if len(parts) < 4:
                continue
            if not parts[2].startswith(spec.section_prefix):
                continue
            if parts[-1] not in spec.leaf_segments:
                continue
            if (spec.parent_segment is not None and
                    parts[-2] != spec.parent_segment):
                continue
            if all(suf in suffix_descs for suf in required_suffixes):
                matches.append(base_var)

        if len(matches) != 1:
            errors.append(
                f'year={year} concept={spec.concept_id} table={spec.table}: '
                f'expected 1 match, got {len(matches)} ({matches})')
            continue

        matched_base = matches[0]
        for src_suffix, col_suffix in spec.suffix_to_col_suffix:
            src_col = matched_base + src_suffix
            canonical_col = spec.concept_id + col_suffix
            table_col_map[spec.table][src_col] = canonical_col

    if errors:
        raise ValueError(
            f'Failed to resolve all {len(CONCEPT_SPECS)} ACS-ED concepts for '
            f'year {year}:\n' + '\n'.join(errors))

    total_cols = sum(len(m) for m in table_col_map.values())
    if total_cols != len(CANONICAL_VALUE_COLUMNS):
        raise ValueError(f'Year {year} resolved {total_cols} columns, expected '
                         f'{len(CANONICAL_VALUE_COLUMNS)}')
    logging.debug(
        'Year %d: resolved %d concepts to %d canonical columns',
        year,
        len(CONCEPT_SPECS),
        total_cols,
    )
    return table_col_map


def parse_geo_dcid(raw_geoid: str) -> str:
    """Converts an NCES school district GeoId to a Data Commons place DCID.

    Args:
        raw_geoid: Raw GeoId string from NCES (e.g., '9700000US0622710').

    Returns:
        Prefixed Data Commons DCID (e.g., 'dcid:geoId/sch0622710').

    Raises:
        ValueError: If raw_geoid lacks the 'US' separator or a numeric LEAID
            suffix.
    """
    geoid = raw_geoid.strip()
    if 'US' not in geoid:
        raise ValueError(f'Unexpected GeoId without US prefix: {raw_geoid!r}')
    leaid = geoid.split('US')[-1].strip()
    if not leaid or not leaid.isdigit():
        raise ValueError(
            f'Unexpected non-numeric LEAID suffix in GeoId: {raw_geoid!r}')
    return f'dcid:geoId/sch{leaid}'


def extract_zip_to_year_dir(
    zip_bytes: bytes,
    year_raw_dir: str,
    table_code: str,
) -> dict[str, str]:
    """Extracts unaltered source files from an NCES export ZIP atomically.

    Preserves original .txt, .xlsx, and .pdf bytes unchanged.

    Args:
        zip_bytes: Raw ZIP archive bytes downloaded from NCES EDGE.
        year_raw_dir: Destination directory for the extracted files.
        table_code: ACS-ED table code included in validation error messages.

    Returns:
        Mapping from file extension ('txt', 'xlsx', and optionally 'pdf') to
        extracted file paths.

    Raises:
        ValueError: If the archive does not contain exactly one .txt file or
            lacks RecordLayouts.xlsx.
    """
    os.makedirs(year_raw_dir, exist_ok=True)
    extracted: dict[str, str] = {}
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        members = zf.namelist()
        txt_members = [m for m in members if m.lower().endswith('.txt')]
        xlsx_members = [m for m in members if m.lower().endswith('.xlsx')]
        pdf_members = [m for m in members if m.lower().endswith('.pdf')]
        if len(txt_members) != 1:
            raise ValueError(
                f'Expected 1 .txt table in {table_code} ZIP, found: {members}')
        if not xlsx_members:
            raise ValueError(
                f'Missing RecordLayouts.xlsx in {table_code} ZIP: {members}')

        for ext, member_list in (
            ('txt', txt_members),
            ('xlsx', xlsx_members[:1]),
            ('pdf', pdf_members[:1]),
        ):
            if not member_list:
                continue
            member = member_list[0]
            base_name = os.path.basename(member)
            out_path = os.path.join(year_raw_dir, base_name)
            atomic_write_bytes(out_path, zf.read(member))
            extracted[ext] = out_path
    return extracted


def download_year_raw_files(
    year: int,
    raw_dir: str,
    max_workers: int = 2,
) -> tuple[str, dict[str, str]]:
    """Downloads all 5 ACS-ED tables for one year and publishes atomically.

    Downloads into a temporary staging directory under raw_dir before replacing
    <raw_dir>/<year>/ so failed or interrupted downloads never leave partial
    outputs or stale timestamped .txt files behind.

    Args:
        year: 4-digit ACS-ED 5-year release end year.
        raw_dir: Root directory where per-year raw files are stored.
        max_workers: Maximum number of concurrent table download workers.

    Returns:
        Tuple of (xlsx_path, {table_code: txt_path}).

    Raises:
        ValueError: If RecordLayouts.xlsx is missing or an archive is invalid.
        RuntimeError: If any table download fails permanently.
    """
    start_time = time.monotonic()
    year_dir = os.path.join(raw_dir, str(year))
    os.makedirs(raw_dir, exist_ok=True)
    staging_dir = tempfile.mkdtemp(dir=raw_dir, prefix=f'.tmp_{year}_')
    workers = max(1, min(max_workers, len(TABLE_SPECS)))
    logging.info(
        'Year %d: downloading %d tables into %s (max_workers=%d)',
        year,
        len(TABLE_SPECS),
        year_dir,
        workers,
    )

    thread_local = threading.local()
    sessions_lock = threading.Lock()
    created_sessions: list[requests.Session] = []

    def _get_thread_session() -> requests.Session:
        if not hasattr(thread_local, 'session'):
            session = build_session()
            thread_local.session = session
            with sessions_lock:
                created_sessions.append(session)
        return thread_local.session

    def _fetch_one(pop_table: tuple[str, str]) -> tuple[str, dict[str, str]]:
        pop_code, table_code = pop_table
        session = _get_thread_session()
        zip_bytes = request_and_download_table_zip(session, year, pop_code,
                                                   table_code)
        extracted = extract_zip_to_year_dir(zip_bytes, staging_dir, table_code)
        return table_code, extracted

    try:
        table_txt_rel: dict[str, str] = {}
        xlsx_rel: str | None = None
        with futures.ThreadPoolExecutor(max_workers=workers) as executor:
            future_map = {
                executor.submit(_fetch_one, spec): spec for spec in TABLE_SPECS
            }
            for fut in futures.as_completed(future_map):
                table_code, extracted = fut.result()
                table_txt_rel[table_code] = os.path.basename(extracted['txt'])
                if xlsx_rel is None and 'xlsx' in extracted:
                    xlsx_rel = os.path.basename(extracted['xlsx'])

        if not xlsx_rel:
            raise ValueError(f'No RecordLayouts.xlsx found for year {year}')

        # Atomically replace the year directory contents so repeated runs are
        # clean and never leave stale timestamped .txt files behind.
        if os.path.exists(year_dir):
            backup_dir = f'{year_dir}.old_{os.getpid()}'
            if os.path.exists(backup_dir):
                shutil.rmtree(backup_dir)
            os.replace(year_dir, backup_dir)
            try:
                os.replace(staging_dir, year_dir)
            except Exception:
                os.replace(backup_dir, year_dir)
                raise
            shutil.rmtree(backup_dir)
        else:
            os.replace(staging_dir, year_dir)

        xlsx_path = os.path.join(year_dir, xlsx_rel)
        table_txt_paths = {
            tbl: os.path.join(year_dir, fname)
            for tbl, fname in table_txt_rel.items()
        }
        logging.info(
            'Year %d: downloaded and published %d tables to %s in %.1fs',
            year,
            len(table_txt_paths),
            year_dir,
            time.monotonic() - start_time,
        )
        return xlsx_path, table_txt_paths
    except Exception:
        if os.path.exists(staging_dir):
            shutil.rmtree(staging_dir)
        raise
    finally:
        for session in created_sessions:
            session.close()


def find_existing_year_raw_files(
    year: int,
    raw_dir: str,
) -> tuple[str, dict[str, str]]:
    """Locates previously downloaded raw files under <raw_dir>/<year>/.

    Args:
        year: 4-digit ACS-ED 5-year release end year.
        raw_dir: Root directory containing per-year raw subdirectories.

    Returns:
        Tuple of (xlsx_path, {table_code: txt_path}).

    Raises:
        FileNotFoundError: If the year directory, RecordLayouts.xlsx, or any
            expected table .txt file is missing or duplicated.
    """
    year_dir = os.path.join(raw_dir, str(year))
    if not os.path.isdir(year_dir):
        raise FileNotFoundError(
            f'Raw year directory does not exist: {year_dir}')
    entries = sorted(os.listdir(year_dir))
    xlsx_files = [f for f in entries if f.lower().endswith('.xlsx')]
    if not xlsx_files:
        raise FileNotFoundError(f'No RecordLayouts.xlsx found in {year_dir}')
    xlsx_path = os.path.join(year_dir, xlsx_files[0])
    table_txt_paths: dict[str, str] = {}
    for _, table_code in TABLE_SPECS:
        matches = [
            f for f in entries
            if f.startswith(table_code + '_') and f.lower().endswith('.txt')
        ]
        if len(matches) != 1:
            raise FileNotFoundError(
                f'Expected 1 {table_code}_*.txt in {year_dir}, found: {matches}'
            )
        table_txt_paths[table_code] = os.path.join(year_dir, matches[0])
    logging.info(
        'Year %d: using existing raw files from %s (%d tables)',
        year,
        year_dir,
        len(table_txt_paths),
    )
    return xlsx_path, table_txt_paths


def normalize_year_tables(
    year: int,
    xlsx_path: str,
    table_txt_paths: dict[str, str],
    output_csv_path: str,
) -> int:
    """Normalizes one year's 5 pipe-delimited ACS-ED tables into a single CSV.

    Outer-joins all 5 tables by school district GeoId, maps source columns to
    canonical lowercase column names using RecordLayouts.xlsx, and retains
    non-numeric source placeholders (such as '-', '**', '***', '250,000+') so
    stat_var_processor drops them consistently.

    Args:
        year: 4-digit ACS-ED 5-year release end year.
        xlsx_path: Path to the year's RecordLayouts.xlsx workbook.
        table_txt_paths: Mapping from table code to raw pipe-delimited .txt
            file path.
        output_csv_path: Destination path for the normalized per-year CSV.

    Returns:
        Number of school district rows written to output_csv_path.

    Raises:
        ValueError: If any source table is empty, misses expected columns,
            or contains malformed GeoId values.
    """
    with open(xlsx_path, 'rb') as f:
        layout_by_base = read_record_layout_xlsx(f.read())
    table_col_map = resolve_year_column_map(layout_by_base, year)

    merged_rows: dict[str, dict[str, str]] = {}
    for _, table_code in TABLE_SPECS:
        txt_path = table_txt_paths[table_code]
        col_map = table_col_map[table_code]
        with open(txt_path, encoding='utf-8-sig', newline='') as f:
            reader = csv.DictReader(f, delimiter='|')
            if not reader.fieldnames:
                raise ValueError(f'Empty header in {txt_path}')
            if 'GeoId' not in reader.fieldnames:
                raise ValueError(
                    f'Missing required "GeoId" column in {txt_path} for year '
                    f'{year}')
            missing_cols = [c for c in col_map if c not in reader.fieldnames]
            if missing_cols:
                raise ValueError(
                    f'Missing expected columns in {txt_path} for year {year}: '
                    f'{missing_cols}')
            row_count = 0
            for raw_row in reader:
                row_count += 1
                geo_dcid = parse_geo_dcid(raw_row.get('GeoId') or '')
                dest = merged_rows.setdefault(geo_dcid, {
                    'geo_dcid': geo_dcid,
                    'year': str(year),
                })
                for src_col, canonical_col in col_map.items():
                    dest[canonical_col] = (raw_row.get(src_col) or '').strip()
            if row_count == 0:
                raise ValueError(f'No data rows found in {txt_path}')

    if not merged_rows:
        raise ValueError(f'Merged 0 school district rows for year {year}')

    header = ['geo_dcid', 'year'] + list(CANONICAL_VALUE_COLUMNS)
    buf = io.StringIO()
    writer = csv.DictWriter(
        buf,
        fieldnames=header,
        restval='',
        lineterminator='\n',
    )
    writer.writeheader()
    for geo_dcid in sorted(merged_rows.keys()):
        writer.writerow(merged_rows[geo_dcid])
    atomic_write_text(output_csv_path, buf.getvalue())
    logging.info(
        'Year %d: wrote %d school districts (%d columns) to %s',
        year,
        len(merged_rows),
        len(header),
        output_csv_path,
    )
    return len(merged_rows)


def run_pipeline(
    raw_dir: str,
    output_dir: str,
    start_year: int = DEFAULT_START_YEAR,
    end_year: int = 0,
    explicit_years: Sequence[int] | None = None,
    max_workers: int = 2,
    skip_download: bool = False,
) -> dict[int, int]:
    """Downloads (unless skip_download=True) and normalizes all target years.

    Args:
        raw_dir: Directory storing unaltered raw per-year source files.
        output_dir: Directory where normalized acsed_5yr_<year>.csv files are
            written.
        start_year: Earliest release end year to include when explicit_years is
            not provided.
        end_year: Latest release end year to include (<= 0 means latest
            published year) when explicit_years is not provided.
        explicit_years: Optional explicit sequence of years overriding
            start_year and end_year.
        max_workers: Maximum number of concurrent table download workers.
        skip_download: If True, skip HTTP downloads and read existing files
            from raw_dir.

    Returns:
        Mapping from year to the number of normalized school district rows
        written.

    Raises:
        FileNotFoundError: If skip_download=True and raw_dir or expected raw
            files are missing.
        ValueError: If no target years match or normalization validation fails.
    """
    start_time = time.monotonic()
    if explicit_years:
        target_years = sorted({int(y) for y in explicit_years})
    elif skip_download:
        if not os.path.isdir(raw_dir):
            raise FileNotFoundError(f'Raw directory not found: {raw_dir}')
        target_years = sorted(
            int(d)
            for d in os.listdir(raw_dir)
            if d.isdigit() and int(d) >= start_year and
            (end_year <= 0 or int(d) <= end_year))
        if not target_years:
            raise ValueError(
                f'No raw year subdirectories found in {raw_dir} matching '
                f'[{start_year}, {end_year or "latest"}]')
    else:
        with build_session() as session:
            target_years = discover_available_years(session,
                                                    start_year=start_year,
                                                    end_year=end_year)

    logging.info(
        'Starting ACSED5YrSurvey pipeline: years=%s, raw_dir=%s, '
        'output_dir=%s, skip_download=%s',
        target_years,
        raw_dir,
        output_dir,
        skip_download,
    )

    os.makedirs(output_dir, exist_ok=True)
    # Remove any stale normalized CSVs from previous runs that are not in
    # target_years so downstream wildcards only pick up current outputs.
    expected_filenames = {f'acsed_5yr_{yr}.csv' for yr in target_years}
    for existing in os.listdir(output_dir):
        if (existing.startswith('acsed_5yr_') and existing.endswith('.csv') and
                existing not in expected_filenames):
            stale_path = os.path.join(output_dir, existing)
            os.unlink(stale_path)
            logging.info('Removed stale normalized CSV: %s', stale_path)

    row_counts: dict[int, int] = {}
    for year in target_years:
        if skip_download:
            xlsx_path, table_txt_paths = find_existing_year_raw_files(
                year, raw_dir)
        else:
            xlsx_path, table_txt_paths = download_year_raw_files(
                year, raw_dir, max_workers=max_workers)
        out_csv = os.path.join(output_dir, f'acsed_5yr_{year}.csv')
        row_counts[year] = normalize_year_tables(year, xlsx_path,
                                                 table_txt_paths, out_csv)

    logging.info(
        'Completed ACSED5YrSurvey pipeline for %d years in %.1fs: %s',
        len(row_counts),
        time.monotonic() - start_time,
        row_counts,
    )
    return row_counts


def main(argv: Sequence[str]) -> None:
    """Entry point for CLI execution via absl.app.

    Args:
        argv: Unparsed positional command-line arguments.

    Raises:
        app.UsageError: If unexpected positional arguments are passed.
    """
    if len(argv) > 1:
        raise app.UsageError(f'Unexpected positional arguments: {argv[1:]}')
    explicit_years = [int(y.strip()) for y in FLAGS.years if y.strip()]
    run_pipeline(
        raw_dir=FLAGS.raw_dir,
        output_dir=FLAGS.output_dir,
        start_year=FLAGS.start_year,
        end_year=FLAGS.end_year,
        explicit_years=explicit_years or None,
        max_workers=FLAGS.max_workers,
        skip_download=FLAGS.skip_download,
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
