# Copyright 2025 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#    https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Preprocesses downloaded CSO PxStat CSVs into staged_inputs/.

Preprocessing is required (and cannot be expressed purely in stat_var_processor
PV maps) for three cross-table deduplication and schema-reconciliation steps:

1. Suicides (VSD30 + VSD31): removes State-level rows for 2008-2021 from VSD30
   because VSD31 already covers national totals for 1950-2021.
2. Employment (CNA22 + FY047A): merges frozen legacy Census 1981-2016 archive
   CNA22 with Census 2022 matrix FY047A, filtering FY047A to All ages and
   Population Aged 15 Years and Over, normalizing CSO's double-spaced
   'Mayo  County Council' typo and council place names to CNA22 place labels,
   and deduplicating across overlapping keys.
3. External causes of death (VSD24 + VSA101 + VSD54 + VSD51): combines frozen
   legacy VSD24 (2007-2019, 6 ICD-10 groups) and VSA101 (2020-latest finalized
   Deaths Occurring by county for V00-Y98) under measurementMethod
   CSO_DeathsOccurring, and combines VSD54 (2022-latest provisional Deaths
   Registered by county for V01-Y89) and VSD51 (2022-latest provisional Deaths
   Registered national 6-cause breakdown) under measurementMethod
   CSO_DeathsRegisteredProvisional, reconciling renamed columns, cause labels,
   and council place names without mixing occurring and registered series.

All raw source CSVs in input_files/ are preserved unmodified; transformed files
are written atomically to staged_inputs/.
"""

import os
import re
import sys

from absl import app
import pandas as pd

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, "..", ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from util import log_util

_IMPORT_NAME = "Ireland_Census"
INPUT_DIR = os.path.join(_SCRIPT_DIR, "input_files")
STAGED_DIR = os.path.join(_SCRIPT_DIR, "staged_inputs")

# Maps CSO Administrative County / Council place names (used in FY047A, VSA101,
# and VSD54) to the place names expected by places_resolver.csv (matching CNA22
# and VSD24). Note: Limerick and Waterford merged city/county councils in 2014
# and map to their county DCIDs, matching places_resolver_gender.csv for FY003B.
_COUNCIL_TO_PLACE_NAME = {
    "Ireland": "State",
    "Carlow County Council": "Carlow",
    "Cavan County Council": "Cavan",
    "Clare County Council": "Clare",
    "Cork City Council": "Cork City",
    "Cork County Council": "Cork County",
    "Donegal County Council": "Donegal",
    "Dublin City Council": "Dublin City",
    "Dún Laoghaire Rathdown County Council": "Dún Laoghaire-Rathdown",
    "Dún Laoghaire-Rathdown County Council": "Dún Laoghaire-Rathdown",
    "Fingal County Council": "Fingal",
    "Galway City Council": "Galway City",
    "Galway County Council": "Galway County",
    "Kerry County Council": "Kerry",
    "Kildare County Council": "Kildare",
    "Kilkenny County Council": "Kilkenny",
    "Laois County Council": "Laois",
    "Leitrim County Council": "Leitrim",
    "Limerick City & County Council": "Limerick County",
    "Limerick City and County Council": "Limerick County",
    "Longford County Council": "Longford",
    "Louth County Council": "Louth",
    "Mayo County Council": "Mayo",
    "Meath County Council": "Meath",
    "Monaghan County Council": "Monaghan",
    "Offaly County Council": "Offaly",
    "Roscommon County Council": "Roscommon",
    "Sligo County Council": "Sligo",
    "South Dublin County Council": "South Dublin",
    "Tipperary County Council": "Tipperary",
    "Waterford City & County Council": "Waterford County",
    "Waterford City and County Council": "Waterford County",
    "Westmeath County Council": "Westmeath",
    "Wexford County Council": "Wexford",
    "Wicklow County Council": "Wicklow",
}

_EMPLOYMENT_COLUMNS = [
    "STATISTIC",
    "Statistic Label",
    "C02704V03272",
    "Principal Economic Status",
    "C02199V02655",
    "Sex",
    "C02779V03348",
    "Province County or City",
    "TLIST(A1)",
    "CensusYear",
    "UNIT",
    "VALUE",
]

_MEASUREMENT_METHOD_OCCURRING = "CSO_DeathsOccurring"
_MEASUREMENT_METHOD_REGISTERED_PROVISIONAL = "CSO_DeathsRegisteredProvisional"

_EXTERNAL_CAUSES_BASE_COLUMNS = [
    "STATISTIC",
    "STATISTIC Label",
    "TLIST(A1)",
    "Year",
    "C03171V03833",
    "Area of Residence",
    "C02478V03901",
    "ICD 10 Diagnostic Group",
    "UNIT",
    "VALUE",
]

_EXTERNAL_CAUSES_COLUMNS = _EXTERNAL_CAUSES_BASE_COLUMNS + [
    "Measurement Method",
]

_EXTERNAL_CAUSE_TOTAL_LABEL = "V01-Y98 External causes of death"
_EXPECTED_ALL_EXTERNAL_CAUSE_LABELS = frozenset({
    "V01-Y98 External causes of death",
    "V01-X59 Accidents",
    "X60-X84 Intentional self-harm",
    "X85-Y09 Assault",
    "Y10-Y34 Events of undetermined intent",
    "Y35-Y98 Other external causes",
})

# Maps cause labels from VSA101, VSD54, and VSD51 to canonical VSD24
# ICD 10 Diagnostic Group labels expected by irl_causeofdeath_pvmap.csv.
_EXTERNAL_CAUSE_LABEL_MAP = {
    "V00-Y98 External causes of injury and poisoning":
        ("V01Y98", "V01-Y98 External causes of death"),
    "External causes of injury and poisoning (V01-Y89)":
        ("V01Y98", "V01-Y98 External causes of death"),
    "Accidents (V01-X59)": ("V01X59", "V01-X59 Accidents"),
    "Suicide and intentional self harm (X60-X84)":
        ("X60X84", "X60-X84 Intentional self-harm"),
    "Homicide/assault (X85-Y09)": ("X85Y09", "X85-Y09 Assault"),
    "Events of undetermined intent (Y10-Y34)":
        ("Y10Y34", "Y10-Y34 Events of undetermined intent"),
    "All other external causes": ("Y35Y98", "Y35-Y98 Other external causes"),
}


def _write_csv_atomic(df: pd.DataFrame, output_path: str) -> None:
    """Writes a DataFrame to output_path atomically via a temporary file."""
    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    tmp_path = f"{output_path}.tmp"
    try:
        df.to_csv(tmp_path, index=False)
        os.replace(tmp_path, output_path)
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


def _normalize_council_place_name(raw_name: str) -> str:
    """Normalizes CSO council place names (including multi-space typos)."""
    if not isinstance(raw_name, str) or not raw_name.strip():
        raise ValueError(
            f"Invalid or empty CSO council place name: {raw_name!r}")
    cleaned = re.sub(r"\s+", " ", raw_name.strip())
    if cleaned not in _COUNCIL_TO_PLACE_NAME:
        raise ValueError(f"Unmapped CSO council place name: {raw_name!r} "
                         f"(normalized: {cleaned!r})")
    return _COUNCIL_TO_PLACE_NAME[cleaned]


def preprocess_suicides(input_dir: str = INPUT_DIR,
                        staged_dir: str = STAGED_DIR) -> str:
    """Drops overlapping 2008-2021 State rows from VSD30 suicides CSV."""
    src_path = os.path.join(input_dir, "suicides_with_aa1_aa2.csv")
    dst_path = os.path.join(staged_dir, "suicides_with_aa1_aa2.csv")
    df = pd.read_csv(src_path, dtype=str, keep_default_na=False)
    if "Area of Residence" in df.columns and "Year" in df.columns:
        years_to_drop = {str(y) for y in range(2008, 2022)}
        mask = (df["Area of Residence"]
                == "State") & (df["Year"].isin(years_to_drop))
        df = df[~mask]
    _write_csv_atomic(df, dst_path)
    log_util.log_struct(
        "INFO",
        "Wrote deduplicated suicides CSV",
        {
            "import_name": _IMPORT_NAME,
            "step": "suicides",
            "output_path": dst_path,
            "row_count": len(df),
            "status": "success",
        },
    )
    return dst_path


def preprocess_employment(input_dir: str = INPUT_DIR,
                          staged_dir: str = STAGED_DIR) -> str:
    """Merges historical CNA22 (1981-2016) with Census 2022 FY047A."""
    cna22_path = os.path.join(input_dir, "population_by_employment_cna22.csv")
    fy047a_path = os.path.join(input_dir, "population_by_employment_fy047a.csv")
    dst_path = os.path.join(staged_dir, "population_by_employment.csv")

    cna22 = pd.read_csv(cna22_path, dtype=str, keep_default_na=False)
    if cna22.empty:
        raise ValueError(
            f"Historical employment archive {cna22_path} is empty.")
    fy047a = pd.read_csv(fy047a_path, dtype=str, keep_default_na=False)

    fy047a_filtered = fy047a[
        (fy047a["Statistic Label"] == "Population Aged 15 Years and Over") &
        (fy047a["Age Group"] == "All ages")].copy()
    if fy047a_filtered.empty:
        raise ValueError(f"No matching rows found in {fy047a_path} for "
                         "'Population Aged 15 Years and Over' and 'All ages'.")

    fy047a_norm = pd.DataFrame({
        "STATISTIC":
            fy047a_filtered["STATISTIC"],
        "Statistic Label":
            "Population aged 15 years and over",
        "C02704V03272":
            fy047a_filtered["C02704V03272"],
        "Principal Economic Status":
            fy047a_filtered["Principal Economic Status"],
        "C02199V02655":
            fy047a_filtered["C02199V02655"],
        "Sex":
            fy047a_filtered["Sex"],
        "C02779V03348":
            fy047a_filtered["C03789V04537"],
        "Province County or City":
            fy047a_filtered["Administrative Counties"].map(
                _normalize_council_place_name),
        "TLIST(A1)":
            fy047a_filtered["TLIST(A1)"],
        "CensusYear":
            fy047a_filtered["Census Year"],
        "UNIT":
            fy047a_filtered["UNIT"],
        "VALUE":
            fy047a_filtered["VALUE"],
    })

    # Prefer FY047A over CNA22 on any overlapping key while retaining all
    # historical CNA22 rows (1981-2016).
    cna22_norm = cna22[_EMPLOYMENT_COLUMNS].copy()
    cna22_norm["_priority"] = 2
    fy047a_norm["_priority"] = 1

    merged = pd.concat([fy047a_norm, cna22_norm], ignore_index=True)
    merged = merged.sort_values("_priority").drop_duplicates(
        subset=[
            "Principal Economic Status",
            "Sex",
            "Province County or City",
            "CensusYear",
        ],
        keep="first",
    )
    merged = merged[_EMPLOYMENT_COLUMNS].sort_values(
        by=[
            "CensusYear", "Province County or City", "Sex",
            "Principal Economic Status"
        ],
        kind="mergesort",
    )

    _write_csv_atomic(merged, dst_path)
    log_util.log_struct(
        "INFO",
        "Wrote merged employment CSV",
        {
            "import_name": _IMPORT_NAME,
            "step": "employment",
            "output_path": dst_path,
            "row_count": len(merged),
            "status": "success",
        },
    )
    return dst_path


def _normalize_cause_table(
    df: pd.DataFrame,
    cause_col: str,
    place_col: str | None,
    place_code_col: str | None,
    measurement_method: str,
    priority: int,
) -> pd.DataFrame:
    """Normalizes a CSO cause-of-death table into VSD24's column schema."""
    mapped = df[df[cause_col].isin(_EXTERNAL_CAUSE_LABEL_MAP)].copy()
    if mapped.empty:
        return pd.DataFrame(columns=_EXTERNAL_CAUSES_COLUMNS + ["_priority"])

    cause_pairs = mapped[cause_col].map(_EXTERNAL_CAUSE_LABEL_MAP)
    if place_col is None:
        places = "State"
        place_codes = "-"
    else:
        places = mapped[place_col].map(_normalize_council_place_name)
        place_codes = mapped[place_code_col]

    out = pd.DataFrame({
        "STATISTIC": mapped["STATISTIC"],
        "STATISTIC Label": "Deaths from External Causes",
        "TLIST(A1)": mapped["TLIST(A1)"],
        "Year": mapped["Year"],
        "C03171V03833": place_codes,
        "Area of Residence": places,
        "C02478V03901": cause_pairs.map(lambda p: p[0]),
        "ICD 10 Diagnostic Group": cause_pairs.map(lambda p: p[1]),
        "UNIT": mapped["UNIT"],
        "VALUE": mapped["VALUE"],
        "Measurement Method": measurement_method,
        "_priority": priority,
    })
    return out


def _validate_expected_causes(
    df: pd.DataFrame,
    source_name: str,
    expected_causes: frozenset[str],
) -> None:
    """Ensures a source contributes every expected canonical cause label."""
    populated = set(df.loc[df["VALUE"].astype(str).str.strip() != "",
                           "ICD 10 Diagnostic Group"].unique())
    missing = sorted(expected_causes - populated)
    if missing:
        raise ValueError(
            f"Missing expected external cause labels in {source_name}: "
            f"{missing}")


def preprocess_external_causes(input_dir: str = INPUT_DIR,
                               staged_dir: str = STAGED_DIR) -> str:
    """Combines finalized occurring and provisional registered external-cause tables."""
    vsd24_path = os.path.join(input_dir,
                              "deaths_from_external_causes_vsd24.csv")
    vsa101_path = os.path.join(input_dir,
                               "deaths_from_external_causes_vsa101.csv")
    vsd54_path = os.path.join(input_dir,
                              "deaths_from_external_causes_vsd54.csv")
    vsd51_path = os.path.join(input_dir,
                              "deaths_from_external_causes_vsd51.csv")
    dst_path = os.path.join(staged_dir, "deaths_from_external_causes.csv")

    vsd24 = pd.read_csv(vsd24_path, dtype=str, keep_default_na=False)
    vsa101 = pd.read_csv(vsa101_path, dtype=str, keep_default_na=False)
    vsd54 = pd.read_csv(vsd54_path, dtype=str, keep_default_na=False)
    vsd51 = pd.read_csv(vsd51_path, dtype=str, keep_default_na=False)

    # Finalized Deaths Occurring series (CSO_DeathsOccurring):
    # Priority 1: VSD24 (2007-2019 historical archive, all 6 causes, county +
    # State).
    vsd24_norm = vsd24[_EXTERNAL_CAUSES_BASE_COLUMNS].copy()
    vsd24_norm["Measurement Method"] = _MEASUREMENT_METHOD_OCCURRING
    vsd24_norm["_priority"] = 1

    # Priority 2: VSA101 (2020-latest finalized Deaths Occurring, county +
    # State, external causes total V00-Y98; filtered to Both sexes).
    vsa101_filtered = vsa101[vsa101["Sex"] == "Both sexes"]
    vsa101_norm = _normalize_cause_table(
        vsa101_filtered,
        cause_col="Cause of Death",
        place_col="Area of Residence",
        place_code_col="C03789V04537",
        measurement_method=_MEASUREMENT_METHOD_OCCURRING,
        priority=2,
    )

    # Provisional Deaths Registered series (CSO_DeathsRegisteredProvisional):
    # Priority 3: VSD54 (2022-latest provisional Deaths Registered, county +
    # State, external causes total V01-Y89).
    vsd54_norm = _normalize_cause_table(
        vsd54,
        cause_col="Cause of Death",
        place_col="County of Residence of Deceased",
        place_code_col="C03789V04537",
        measurement_method=_MEASUREMENT_METHOD_REGISTERED_PROVISIONAL,
        priority=3,
    )

    # Priority 4: VSD51 (2022-latest provisional Deaths Registered, national
    # State only, all 6 external-cause breakdowns; filtered to Both sexes and
    # All ages). VSD54 takes precedence on the shared V01-Y98 national total
    # within CSO_DeathsRegisteredProvisional while VSD51 provides all 5
    # sub-causes.
    vsd51_filtered = vsd51[(vsd51["Sex"] == "Both sexes") &
                           (vsd51["Age Group"] == "All ages")]
    vsd51_norm = _normalize_cause_table(
        vsd51_filtered,
        cause_col="Cause of Death",
        place_col=None,
        place_code_col=None,
        measurement_method=_MEASUREMENT_METHOD_REGISTERED_PROVISIONAL,
        priority=4,
    )

    if (vsd24_norm.empty or vsa101_norm.empty or vsd54_norm.empty or
            vsd51_norm.empty):
        raise ValueError(
            "Expected non-empty external cause rows from VSD24, VSA101, VSD54, "
            f"and VSD51; got counts VSD24={len(vsd24_norm)}, "
            f"VSA101={len(vsa101_norm)}, VSD54={len(vsd54_norm)}, "
            f"VSD51={len(vsd51_norm)}.")

    _validate_expected_causes(vsd24_norm, "VSD24",
                              _EXPECTED_ALL_EXTERNAL_CAUSE_LABELS)
    _validate_expected_causes(vsa101_norm, "VSA101",
                              frozenset({_EXTERNAL_CAUSE_TOTAL_LABEL}))
    _validate_expected_causes(vsd54_norm, "VSD54",
                              frozenset({_EXTERNAL_CAUSE_TOTAL_LABEL}))
    _validate_expected_causes(vsd51_norm, "VSD51",
                              _EXPECTED_ALL_EXTERNAL_CAUSE_LABELS)

    merged = pd.concat([vsd24_norm, vsa101_norm, vsd54_norm, vsd51_norm],
                       ignore_index=True)
    merged = merged.sort_values("_priority", kind="mergesort").drop_duplicates(
        subset=[
            "Year",
            "Area of Residence",
            "ICD 10 Diagnostic Group",
            "Measurement Method",
        ],
        keep="first",
    )
    merged = merged[_EXTERNAL_CAUSES_COLUMNS].sort_values(
        by=[
            "Year",
            "Area of Residence",
            "Measurement Method",
            "ICD 10 Diagnostic Group",
        ],
        kind="mergesort",
    )

    _write_csv_atomic(merged, dst_path)
    log_util.log_struct(
        "INFO",
        "Wrote merged external-causes CSV",
        {
            "import_name": _IMPORT_NAME,
            "step": "external_causes",
            "output_path": dst_path,
            "row_count": len(merged),
            "status": "success",
        },
    )
    return dst_path


def preprocess(input_dir: str = INPUT_DIR,
               staged_dir: str = STAGED_DIR) -> None:
    """Runs all preprocessing steps into staged_dir."""
    os.makedirs(staged_dir, exist_ok=True)
    preprocess_suicides(input_dir=input_dir, staged_dir=staged_dir)
    preprocess_employment(input_dir=input_dir, staged_dir=staged_dir)
    preprocess_external_causes(input_dir=input_dir, staged_dir=staged_dir)


def main(argv):
    del argv
    log_util.configure_logging(enable_cloud_logging=True)
    preprocess()


if __name__ == "__main__":
    app.run(main)
