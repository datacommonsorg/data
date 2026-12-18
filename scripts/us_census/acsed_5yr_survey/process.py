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
"""Transforms raw NCES EDGE ACS-ED 5-Year tables into a cleaned wide CSV.

Reads unaltered per-year exports stored under raw_input_files/<year>/ (written
by download.py), dynamically resolves all 31 whitelisted concepts (114 columns)
against each year's RecordLayouts.xlsx to absorb Census variable renumbering
across releases, converts school district GeoIds to Data Commons DCIDs,
outer-joins all 5 pipe-delimited profile tables per year, blanks out
non-numeric Census placeholders ('-', '**', '***', '(X)', '250,000+', etc.),
and writes output/acsed_5yr_output.csv for ingestion with acsed_5yr_output.tmcf.
"""

import collections
from collections.abc import Sequence
import csv
import dataclasses
import io
import os
import re
import tempfile
import time
from xml.etree import ElementTree
import zipfile

from absl import app
from absl import flags
from absl import logging

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

TABLE_CODES: tuple[str, ...] = ('CDP02', 'CDP03', 'CDP04', 'PDP02', 'PDP03')

# Earliest 5-year release with full coverage of all 31 concepts (114 StatVars).
DEFAULT_START_YEAR = 2012

_XLSX_NS = {'s': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
_XLSX_TEXT_TAG = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}t'
_VAR_CODE_RE = re.compile(r'^((?:CDP0[234]|PDP0[23])_\d+)(est|pct|moe|pctmoe)$')
_NUMERIC_RE = re.compile(r'-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?')

# Source variable suffix -> canonical output column suffix mappings matching
# acsed_5yr_output.tmcf.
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
            output CSV column names and acsed_5yr_output.tmcf.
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
        'Earliest ACS-ED 5-year end year to process (inclusive).',
        allow_override=True,
    )
    flags.DEFINE_integer(
        'end_year',
        0,
        'Latest ACS-ED 5-year end year to process (inclusive). 0 = process '
        'all downloaded years >= start_year.',
        allow_override=True,
    )
    flags.DEFINE_list(
        'years',
        [],
        'Optional explicit comma-separated list of years to process '
        '(overrides --start_year and --end_year).',
        allow_override=True,
    )
    flags.DEFINE_string(
        'raw_dir',
        os.path.join(_SCRIPT_DIR, 'raw_input_files'),
        'Directory containing unaltered raw source files per year.',
        allow_override=True,
    )
    flags.DEFINE_string(
        'output_csv',
        os.path.join(_SCRIPT_DIR, 'output', 'acsed_5yr_output.csv'),
        'Destination path for the combined cleaned wide CSV matching '
        'acsed_5yr_output.tmcf.',
        allow_override=True,
    )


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
    table_col_map: dict[str, dict[str, str]] = {tbl: {} for tbl in TABLE_CODES}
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


def clean_numeric_value(raw_value: str) -> str:
    """Returns a comma-free decimal string, or '' for blank/non-numeric cells.

    Census placeholders such as '-', '**', '***', '(X)', 'N', and top-coded
    values like '250,000+' become empty strings so TMCF ingestion skips them.
    """
    stripped = raw_value.strip()
    if not stripped or not _NUMERIC_RE.fullmatch(stripped):
        return ''
    return stripped.replace(',', '')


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
    layout_files = [f for f in xlsx_files if 'recordlayout' in f.lower()]
    xlsx_path = os.path.join(year_dir, (layout_files or xlsx_files)[0])
    table_txt_paths: dict[str, str] = {}
    for table_code in TABLE_CODES:
        matches = [
            f for f in entries
            if f.startswith(table_code + '_') and f.lower().endswith('.txt')
        ]
        if len(matches) != 1:
            raise FileNotFoundError(
                f'Expected 1 {table_code}_*.txt in {year_dir}, found: {matches}'
            )
        table_txt_paths[table_code] = os.path.join(year_dir, matches[0])
    return xlsx_path, table_txt_paths


def load_year_rows(
    year: int,
    xlsx_path: str,
    table_txt_paths: dict[str, str],
) -> tuple[dict[str, dict[str, str]], collections.Counter[str]]:
    """Outer-joins and cleans one year's 5 pipe-delimited ACS-ED tables.

    Args:
        year: 4-digit ACS-ED 5-year release end year.
        xlsx_path: Path to the year's RecordLayouts.xlsx workbook.
        table_txt_paths: Mapping from table code to raw pipe-delimited .txt
            file path.

    Returns:
        Tuple of (merged_rows keyed by geo_dcid, counter of cleared non-numeric
        raw placeholder tokens).

    Raises:
        ValueError: If any source table is empty, misses required columns,
            or contains malformed GeoId values.
    """
    with open(xlsx_path, 'rb') as f:
        layout_by_base = read_record_layout_xlsx(f.read())
    table_col_map = resolve_year_column_map(layout_by_base, year)

    merged_rows: dict[str, dict[str, str]] = {}
    dropped_tokens: collections.Counter[str] = collections.Counter()
    year_str = str(year)

    for table_code in TABLE_CODES:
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
                    'year': year_str,
                })
                for src_col, canonical_col in col_map.items():
                    raw_val = (raw_row.get(src_col) or '').strip()
                    cleaned = clean_numeric_value(raw_val)
                    if raw_val and not cleaned:
                        dropped_tokens[raw_val] += 1
                    dest[canonical_col] = cleaned
            if row_count == 0:
                raise ValueError(f'No data rows found in {txt_path}')

    if not merged_rows:
        raise ValueError(f'Merged 0 school district rows for year {year}')
    return merged_rows, dropped_tokens


def run_processing(
    raw_dir: str,
    output_csv: str,
    start_year: int = DEFAULT_START_YEAR,
    end_year: int = 0,
    explicit_years: Sequence[int] | None = None,
) -> dict[int, int]:
    """Processes raw per-year ACS-ED exports into one combined cleaned wide CSV.

    Rows are emitted sorted deterministically by (year, geo_dcid) via a
    temporary file swapped atomically into output_csv.

    Args:
        raw_dir: Directory storing unaltered raw per-year source files.
        output_csv: Destination path for the combined cleaned wide CSV.
        start_year: Earliest release end year to include when explicit_years is
            not provided.
        end_year: Latest release end year to include (<= 0 means all available
            years >= start_year) when explicit_years is not provided.
        explicit_years: Optional explicit sequence of years overriding
            start_year and end_year.

    Returns:
        Mapping from year to the number of school district rows written.

    Raises:
        FileNotFoundError: If raw_dir or any expected raw year file is missing.
        ValueError: If no target years match or input validation fails.
    """
    start_time = time.monotonic()
    if explicit_years:
        target_years = sorted({int(y) for y in explicit_years})
    else:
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

    logging.info(
        'Starting ACSED5YrSurvey processing: years=%s, raw_dir=%s, '
        'output_csv=%s',
        target_years,
        raw_dir,
        output_csv,
    )

    header = ['geo_dcid', 'year'] + list(CANONICAL_VALUE_COLUMNS)
    parent = os.path.dirname(os.path.abspath(output_csv))
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=parent, prefix='.tmp_')
    row_counts: dict[int, int] = {}
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='') as f:
            writer = csv.DictWriter(
                f,
                fieldnames=header,
                restval='',
                lineterminator='\n',
            )
            writer.writeheader()
            for year in target_years:
                xlsx_path, table_txt_paths = find_existing_year_raw_files(
                    year, raw_dir)
                merged_rows, dropped_tokens = load_year_rows(
                    year, xlsx_path, table_txt_paths)
                for geo_dcid in sorted(merged_rows):
                    writer.writerow(merged_rows[geo_dcid])
                row_counts[year] = len(merged_rows)
                logging.info(
                    'Year %d: wrote %d school districts (cleared %d '
                    'non-numeric cells; top tokens=%s)',
                    year,
                    len(merged_rows),
                    sum(dropped_tokens.values()),
                    dropped_tokens.most_common(10),
                )
        os.replace(tmp_path, output_csv)
    except Exception:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        raise

    logging.info(
        'Completed ACSED5YrSurvey processing: %d total rows across %d years '
        'written to %s in %.1fs',
        sum(row_counts.values()),
        len(row_counts),
        output_csv,
        time.monotonic() - start_time,
    )
    return row_counts


def main(argv: Sequence[str]) -> None:
    """Entry point for CLI execution via absl.app."""
    if len(argv) > 1:
        raise app.UsageError(f'Unexpected positional arguments: {argv[1:]}')
    explicit_years = [int(y.strip()) for y in FLAGS.years if y.strip()]
    run_processing(
        raw_dir=FLAGS.raw_dir,
        output_csv=FLAGS.output_csv,
        start_year=FLAGS.start_year,
        end_year=FLAGS.end_year,
        explicit_years=explicit_years or None,
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
