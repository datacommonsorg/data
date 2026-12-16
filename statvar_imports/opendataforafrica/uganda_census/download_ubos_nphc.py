#!/usr/bin/env python3
# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#         https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Downloader and preprocessor for Uganda UBOS NPHC 2024 census data.

Fetches official Uganda Bureau of Statistics (UBOS) National Population and
Housing Census (NPHC) 2024 datasets directly from statistics.ubos.org:
1. Subcounty Profiles Excel Tables workbook (`Table1`, `Table2`, `Table3`,
   `Table11`) for National, 146 Districts/Cities, and Apaa (2024).
2. Projections API (`api/get_projections.php`) to aggregate official 2024
   census population totals by Sex across Uganda's 4 Regions (Central, Eastern,
   Northern, Western).
3. Uganda National Profile JSON (`pesdash/json/UGANDAS PROFILE.json`) for
   National census trends (1969-2024), growth rates, literacy, school
   enrollment, fertility, and life expectancy.
"""

import csv
import json
import os
import tempfile
from typing import Any, Dict, List, Optional, Tuple

from absl import app
from absl import flags
from absl import logging
import openpyxl
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

NPHC_XLSX_URL = ("https://statistics.ubos.org/nphc/resources/"
                 "NPHC-2024-Subcounty-Profiles-Excel-Tables.xlsx")
PROJECTIONS_API_URL = (
    "https://statistics.ubos.org/nphc/api/get_projections.php")
NATIONAL_PROFILE_URL = (
    "https://statistics.ubos.org/pesdash/json/UGANDAS%20PROFILE.json")

MIN_NATIONAL_POPULATION_2024 = 45_000_000
EXPECTED_DISTRICT_COUNT = 146
REQUEST_TIMEOUT_SECONDS = 60

TABLE3_VAR_MAP: List[Tuple[int, str]] = [
    (0, "AGE_0_4"),
    (1, "AGE_0_17"),
    (2, "AGE_6_12"),
    (3, "AGE_13_18"),
    (5, "AGE_15_PLUS"),
    (7, "AGE_15_24"),
    (8, "AGE_18_PLUS"),
    (9, "AGE_60_PLUS"),
    (10, "AGE_65_PLUS"),
    (11, "AGE_80_PLUS"),
]

PROFILE_SINGLE_YEAR_METRICS: List[Tuple[str, str]] = [
    ("Literate population aged 10+", "LITERATE_10_PLUS"),
    ("Learners aged 3-5 in Pre-primary school", "STUDENTS_PREPRIMARY"),
    ("Learners in Primary school", "STUDENTS_PRIMARY"),
    ("Learners in Secondary school", "STUDENTS_SECONDARY"),
    ("Total Fertility Rate (15-49years)", "TOTAL_FERTILITY_RATE"),
    ("Life Expectancy at birth-Total", "LIFE_EXPECTANCY_TOTAL"),
    ("Life Expectancy at birth-Male", "LIFE_EXPECTANCY_MALE"),
    ("Life Expectancy at birth-Female", "LIFE_EXPECTANCY_FEMALE"),
]

FLAGS = flags.FLAGS


def _define_flags() -> None:
    """Defines CLI flags when executed as a standalone script."""
    flags.DEFINE_string(
        "output_csv",
        os.path.join(SCRIPT_DIR, "input_files", "ubos_nphc_2024.csv"),
        "Output CSV path for normalized UBOS NPHC 2024 observations.",
    )
    flags.DEFINE_string(
        "raw_dir",
        os.path.join(SCRIPT_DIR, "input_files", "raw"),
        "Directory to store downloaded raw UBOS source artifacts.",
    )
    flags.DEFINE_string(
        "xlsx_path",
        "",
        "Optional local NPHC 2024 Excel path (skips downloading workbook when set).",
    )
    flags.DEFINE_string(
        "profile_json_path",
        "",
        "Optional local UGANDAS PROFILE JSON path (skips download when set).",
    )


def _create_retry_session() -> requests.Session:
    """Creates a requests.Session with retries on transient HTTP errors."""
    session = requests.Session()
    retries = Retry(
        total=4,
        backoff_factor=1.5,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=("GET",),
    )
    adapter = HTTPAdapter(max_retries=retries)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    session.headers.update(
        {"User-Agent": "DataCommonsUgandaCensusImporter/1.0"})
    return session


def _download_file(session: requests.Session, url: str, dest_path: str) -> None:
    """Downloads URL to dest_path atomically."""
    os.makedirs(os.path.dirname(dest_path), exist_ok=True)
    logging.info("Downloading %s -> %s", url, dest_path)
    resp = session.get(url, timeout=REQUEST_TIMEOUT_SECONDS, stream=True)
    resp.raise_for_status()
    fd, tmp_path = tempfile.mkstemp(dir=os.path.dirname(dest_path),
                                    suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            for chunk in resp.iter_content(chunk_size=65536):
                if chunk:
                    f.write(chunk)
        os.replace(tmp_path, dest_path)
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


def _fetch_json(session: requests.Session, url: str) -> Dict[str, Any]:
    """Fetches and parses JSON from URL."""
    resp = session.get(url, timeout=REQUEST_TIMEOUT_SECONDS)
    resp.raise_for_status()
    return resp.json()


def _normalize_place_name(raw_name: Any) -> str:
    """Normalizes UBOS Excel place labels consistently."""
    name = str(raw_name or "").strip()
    if name.upper() == "NATIONAL":
        return "National"
    return name


def _parse_numeric(value: Any) -> Optional[float]:
    """Parses numeric values cleanly from int, float, or formatted strings."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(",", "")
    for suffix in ("years", "year", "Per Sq km", "deaths", "%"):
        if text.lower().endswith(suffix.lower()):
            text = text[:len(text) - len(suffix)].strip()
    if not text or text == "-":
        return None
    return float(text)


def _format_number(val: float) -> str:
    """Formats whole numbers without trailing .0 and preserves decimals."""
    if abs(val - round(val)) < 1e-9:
        return str(int(round(val)))
    return f"{val:.6f}".rstrip("0").rstrip(".")


def extract_level0_rows(ws: openpyxl.worksheet.worksheet.Worksheet,
                        num_cols: int) -> Dict[str, List[float]]:
    """Extracts level-0 (District / Apaa / National) rows from a sheet."""
    rows: Dict[str, List[float]] = {}
    for r in range(7, ws.max_row + 1):
        cell = ws.cell(r, 1)
        indent = cell.alignment.indent if cell.alignment else None
        bold = bool(cell.font and cell.font.bold)
        if indent != 0.0 or not bold:
            continue
        place_name = _normalize_place_name(cell.value)
        if not place_name:
            continue
        vals: List[float] = []
        for col in range(2, num_cols + 1):
            parsed = _parse_numeric(ws.cell(r, col).value)
            if parsed is None:
                raise ValueError(
                    f"Missing numeric value in sheet {ws.title} row {r} col {col}"
                )
            vals.append(parsed)
        rows[place_name] = vals
    return rows


def parse_nphc_workbook(xlsx_path: str) -> Dict[str, Dict[str, Any]]:
    """Parses Table1, Table2, Table3, and Table11 and validates arithmetic."""
    wb = openpyxl.load_workbook(xlsx_path, data_only=True)
    for required in ("Table1", "Table2", "Table3", "Table11"):
        if required not in wb.sheetnames:
            raise ValueError(
                f"Expected sheet {required} in {xlsx_path}, got {wb.sheetnames}"
            )

    t1 = extract_level0_rows(wb["Table1"], 4)
    t2 = extract_level0_rows(wb["Table2"], 4)
    t3 = extract_level0_rows(wb["Table3"], 13)
    t11 = extract_level0_rows(wb["Table11"], 9)

    if "National" not in t1:
        raise ValueError("Missing 'National' summary row in Table1")

    subnational_keys = [k for k in t1 if k != "National"]
    if len(subnational_keys) < EXPECTED_DISTRICT_COUNT:
        raise ValueError(
            f"Expected at least {EXPECTED_DISTRICT_COUNT} subnational entries "
            f"in Table1, got {len(subnational_keys)}")

    for table_name, table in (("Table2", t2), ("Table3", t3), ("Table11", t11)):
        if set(table.keys()) != set(t1.keys()):
            raise ValueError(
                f"Place key mismatch between Table1 and {table_name}: "
                f"extra={set(table.keys()) - set(t1.keys())}, "
                f"missing={set(t1.keys()) - set(table.keys())}")

    nat_male, nat_female, nat_total = t1["National"]
    if nat_total < MIN_NATIONAL_POPULATION_2024:
        raise ValueError(
            f"National 2024 population ({nat_total}) is unexpectedly low")

    # Cross-validate Male + Female == Total and 0 <= HouseholdPop <= Total.
    for place, (male, female, total) in t1.items():
        if abs((male + female) - total) > 1e-6:
            raise ValueError(
                f"{place}: Male ({male}) + Female ({female}) != Total ({total})"
            )
        hh_pop = t2[place][0]
        if hh_pop < 0 or hh_pop > total:
            raise ValueError(
                f"{place}: invalid household population {hh_pop} vs total {total}"
            )

    # Reconcile sum of sub-national entities against National totals.
    sum_sub_male = sum(t1[k][0] for k in subnational_keys)
    sum_sub_female = sum(t1[k][1] for k in subnational_keys)
    sum_sub_total = sum(t1[k][2] for k in subnational_keys)
    sum_sub_hhp = sum(t2[k][0] for k in subnational_keys)
    sum_sub_hh = sum(t2[k][1] for k in subnational_keys)

    if abs(sum_sub_male - nat_male) > 1e-6:
        raise ValueError(
            f"Subnational Male sum ({sum_sub_male}) != National ({nat_male})")
    if abs(sum_sub_female - nat_female) > 1e-6:
        raise ValueError(
            f"Subnational Female sum ({sum_sub_female}) != National ({nat_female})"
        )
    if abs(sum_sub_total - nat_total) > 1e-6:
        raise ValueError(
            f"Subnational Total sum ({sum_sub_total}) != National ({nat_total})"
        )
    if abs(sum_sub_hhp - t2["National"][0]) > 1e-6:
        raise ValueError(
            f"Subnational HouseholdPop sum ({sum_sub_hhp}) != National ({t2['National'][0]})"
        )
    if abs(sum_sub_hh - t2["National"][1]) > 1e-6:
        raise ValueError(
            f"Subnational Households sum ({sum_sub_hh}) != National ({t2['National'][1]})"
        )

    return {"Table1": t1, "Table2": t2, "Table3": t3, "Table11": t11}


def fetch_regional_totals(
        session: requests.Session,
        expected_nat_total: float) -> Dict[str, Tuple[float, float, float]]:
    """Aggregates 2024 census Male/Female/Total by Region from projections API."""
    meta = _fetch_json(session, f"{PROJECTIONS_API_URL}?meta=1")
    if not meta.get("success"):
        raise ValueError(f"UBOS projections meta=1 call failed: {meta}")

    subregions = [
        a["code"]
        for a in meta.get("areas", [])
        if a.get("level") == "subregion"
    ]
    if not subregions:
        raise ValueError("No subregions returned by UBOS projections meta API")

    region_totals: Dict[str, List[float]] = {}
    seen_districts = set()
    for code in subregions:
        payload = _fetch_json(
            session, f"{PROJECTIONS_API_URL}?scope={code}&year=2025&series=1")
        if not payload.get("success"):
            raise ValueError(
                f"UBOS projections scope={code} call failed: {payload}")
        for dist in payload.get("districts", []):
            dcode = dist["code"]
            if dcode in seen_districts:
                continue
            seen_districts.add(dcode)
            rname = str(dist["region_name"]).strip()
            totals = region_totals.setdefault(rname, [0.0, 0.0, 0.0])
            totals[0] += float(dist["census_male"])
            totals[1] += float(dist["census_female"])
            totals[2] += float(dist["census_2024"])

    grand_total = sum(v[2] for v in region_totals.values())
    if abs(grand_total - expected_nat_total) > 1e-6:
        raise ValueError(
            f"Regional census_2024 sum ({grand_total}) != National ({expected_nat_total})"
        )

    return {k: (v[0], v[1], v[2]) for k, v in region_totals.items()}


def parse_national_profile(
        profile_data: Dict[str, Any],
        expected_2024_total: float) -> List[Tuple[str, str, str, str]]:
    """Extracts historical national census series and 2024 indicators."""
    rows = profile_data.get("data", [])
    obs: List[Tuple[str, str, str, str]] = []

    in_pop_table = False
    in_growth_table = False
    profile_2024_total: Optional[float] = None
    metric_lookup = dict(PROFILE_SINGLE_YEAR_METRICS)

    for row in rows:
        if not row:
            continue
        col0 = str(row[0]).strip()

        if col0 == "Census year":
            in_pop_table = True
            in_growth_table = False
            continue
        if col0.startswith("Census Year") and "Growth Rate" in col0:
            in_pop_table = False
            in_growth_table = True
            continue
        if col0 == "Population Type":
            in_pop_table = False
            in_growth_table = False
            continue

        if in_pop_table and len(row) >= 4 and col0.isdigit() and len(col0) == 4:
            year = col0
            male = _parse_numeric(row[1])
            female = _parse_numeric(row[2])
            total = _parse_numeric(row[3])
            if year == "2024":
                profile_2024_total = total
                continue  # 2024 National pop is emitted from Table1.
            if male is not None:
                obs.append(
                    ("National", year, "MALE_POPULATION", _format_number(male)))
            if female is not None:
                obs.append(("National", year, "FEMALE_POPULATION",
                            _format_number(female)))
            if total is not None:
                obs.append(("National", year, "TOTAL_POPULATION",
                            _format_number(total)))
            continue

        if (in_growth_table and len(row) >= 2 and col0.isdigit() and
                len(col0) == 4):
            growth = _parse_numeric(row[1])
            if growth is not None:
                obs.append(("National", col0, "POPULATION_GROWTH_RATE",
                            _format_number(growth)))
            continue

        if col0 in metric_lookup and len(row) >= 2:
            val = _parse_numeric(row[1])
            if val is not None:
                obs.append(("National", "2024", metric_lookup[col0],
                            _format_number(val)))

    if profile_2024_total is not None and abs(profile_2024_total -
                                              expected_2024_total) > 1e-6:
        raise ValueError(
            f"UGANDAS PROFILE 2024 population ({profile_2024_total}) != "
            f"Table1 National ({expected_2024_total})")

    return obs


def build_output_rows(
    tables: Dict[str, Dict[str, List[float]]],
    region_totals: Dict[str, Tuple[float, float, float]],
    profile_obs: List[Tuple[str, str, str, str]],
) -> List[Tuple[str, str, str, str]]:
    """Combines parsed tables, regional aggregates, and national profile."""
    obs: List[Tuple[str, str, str, str]] = []
    t1 = tables["Table1"]
    t2 = tables["Table2"]
    t3 = tables["Table3"]
    t11 = tables["Table11"]

    for place in sorted(t1.keys()):
        male, female, total = t1[place]
        hh_pop, households, _ = t2[place]
        non_hh_pop = total - hh_pop

        obs.append((place, "2024", "MALE_POPULATION", _format_number(male)))
        obs.append((place, "2024", "FEMALE_POPULATION", _format_number(female)))
        obs.append((place, "2024", "TOTAL_POPULATION", _format_number(total)))
        obs.append(
            (place, "2024", "HOUSEHOLD_POPULATION", _format_number(hh_pop)))
        obs.append((place, "2024", "NON_HOUSEHOLD_POPULATION",
                    _format_number(non_hh_pop)))
        obs.append((place, "2024", "HOUSEHOLDS", _format_number(households)))

        age_row = t3[place]
        for idx, var_name in TABLE3_VAR_MAP:
            obs.append((place, "2024", var_name, _format_number(age_row[idx])))

        unemp_15_plus_pct = t11[place][3]
        obs.append((place, "2024", "UNEMPLOYMENT_RATE_15_PLUS",
                    _format_number(unemp_15_plus_pct)))

    for region in sorted(region_totals.keys()):
        male, female, total = region_totals[region]
        obs.append((region, "2024", "MALE_POPULATION", _format_number(male)))
        obs.append(
            (region, "2024", "FEMALE_POPULATION", _format_number(female)))
        obs.append((region, "2024", "TOTAL_POPULATION", _format_number(total)))

    obs.extend(profile_obs)
    return obs


def write_observations_csv(rows: List[Tuple[str, str, str, str]],
                           output_csv: str) -> None:
    """Writes long-format normalized CSV expected by stat_var_processor."""
    os.makedirs(os.path.dirname(output_csv), exist_ok=True)
    with open(output_csv, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(
            ["PLACE", "TIME_PERIOD", "FREQ", "VARIABLE", "OBS_VALUE"])
        for place, year, var_name, val in rows:
            writer.writerow([place, year, "A", var_name, val])
    logging.info("Wrote %d observations to %s", len(rows), output_csv)


def main(argv: List[str]) -> None:
    del argv
    session = _create_retry_session()

    xlsx_path = FLAGS.xlsx_path
    if not xlsx_path:
        xlsx_path = os.path.join(
            FLAGS.raw_dir, "NPHC-2024-Subcounty-Profiles-Excel-Tables.xlsx")
        _download_file(session, NPHC_XLSX_URL, xlsx_path)

    tables = parse_nphc_workbook(xlsx_path)
    nat_total = tables["Table1"]["National"][2]

    region_totals = fetch_regional_totals(session, nat_total)

    profile_json_path = FLAGS.profile_json_path
    if not profile_json_path:
        profile_json_path = os.path.join(FLAGS.raw_dir, "ugandas_profile.json")
        _download_file(session, NATIONAL_PROFILE_URL, profile_json_path)

    with open(profile_json_path, encoding="utf-8") as f:
        profile_data = json.load(f)
    profile_obs = parse_national_profile(profile_data, nat_total)

    output_rows = build_output_rows(tables, region_totals, profile_obs)
    write_observations_csv(output_rows, FLAGS.output_csv)


if __name__ == "__main__":
    _define_flags()
    app.run(main)
