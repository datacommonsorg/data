# Copyright 2026 Google LLC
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
"""Unit tests for preprocess.py."""

import os
import tempfile
import unittest
from unittest import mock

import pandas as pd

from statvar_imports.ireland_census import preprocess


def _make_vsd24_rows(year: str = "2019") -> list[dict[str, str]]:
    """Builds a minimal 6-cause VSD24 fixture with authentic CSO codes."""
    causes = [
        ("V01Y98", "V01-Y98 External causes of death", "1324"),
        ("V01X59", "V01-X59 Accidents", "890"),
        ("X60X84", "X60-X84 Intentional self-harm", "390"),
        ("X85Y09", "X85-Y09 Assault", "13"),
        ("Y10Y34", "Y10-Y34 Events of undetermined intent", "18"),
        ("Y35Y98", "Y35-Y98 Other external causes", "13"),
    ]
    return [{
        "STATISTIC": "VSD24",
        "STATISTIC Label": "Deaths from External Causes",
        "TLIST(A1)": year,
        "Year": year,
        "C03171V03833": "-",
        "Area of Residence": "State",
        "C02478V03901": code,
        "ICD 10 Diagnostic Group": label,
        "UNIT": "Number",
        "VALUE": value,
    } for code, label, value in causes]


def _make_vsd51_rows(
    year: str = "2025",
    exclude_label: str | None = None,
) -> list[dict[str, str]]:
    """Builds a minimal 6-cause VSD51 fixture with authentic CSO codes."""
    causes = [
        ("80042", "External causes of injury and poisoning (V01-Y89)", "1515"),
        ("80043", "Accidents (V01-X59)", "1070"),
        ("80047", "Suicide and intentional self harm (X60-X84)", "370"),
        ("80048", "Homicide/assault (X85-Y09)", "24"),
        ("80049", "Events of undetermined intent (Y10-Y34)", "3"),
        ("90006", "All other external causes", "48"),
    ]
    return [{
        "STATISTIC": "VSD51C01",
        "Statistic Label": "Deaths Registered",
        "TLIST(A1)": year,
        "Year": year,
        "C02478V03001": code,
        "Cause of Death": label,
        "C02199V02655": "-",
        "Sex": "Both sexes",
        "C02076V02508": "-",
        "Age Group": "All ages",
        "UNIT": "Number",
        "VALUE": value,
    } for code, label, value in causes if label != exclude_label]


def _make_vsa101_rows() -> list[dict[str, str]]:
    """Builds a minimal VSA101 fixture."""
    return [
        {
            "STATISTIC": "VSA101C01",
            "Statistic Label": "Deaths occuring",
            "TLIST(A1)": "2024",
            "Year": "2024",
            "C03789V04537": "IE0",
            "Area of Residence": "Ireland",
            "C02199V02655": "-",
            "Sex": "Both sexes",
            "C02478V04618": "V00Y98",
            "Cause of Death": "V00-Y98 External causes of injury and poisoning",
            "UNIT": "Number",
            "VALUE": "1875",
        },
        {
            "STATISTIC": "VSA101C01",
            "Statistic Label": "Deaths occuring",
            "TLIST(A1)": "2024",
            "Year": "2024",
            "C03789V04537": "IE0",
            "Area of Residence": "Ireland",
            "C02199V02655": "1",
            "Sex": "Male",
            "C02478V04618": "V00Y98",
            "Cause of Death": "V00-Y98 External causes of injury and poisoning",
            "UNIT": "Number",
            "VALUE": "1200",
        },
    ]


def _make_vsd54_rows() -> list[dict[str, str]]:
    """Builds a minimal VSD54 fixture."""
    return [
        {
            "STATISTIC":
                "VSD54C01",
            "Statistic Label":
                "Deaths Registered",
            "TLIST(A1)":
                "2024",
            "Year":
                "2024",
            "C02478V03001":
                "80042",
            "Cause of Death":
                "External causes of injury and poisoning (V01-Y89)",
            "C03789V04537":
                "IE0",
            "County of Residence of Deceased":
                "Ireland",
            "UNIT":
                "Number",
            "VALUE":
                "1563",
        },
        {
            "STATISTIC":
                "VSD54C01",
            "Statistic Label":
                "Deaths Registered",
            "TLIST(A1)":
                "2025",
            "Year":
                "2025",
            "C02478V03001":
                "80042",
            "Cause of Death":
                "External causes of injury and poisoning (V01-Y89)",
            "C03789V04537":
                "IE0",
            "County of Residence of Deceased":
                "Ireland",
            "UNIT":
                "Number",
            "VALUE":
                "1515",
        },
        {
            "STATISTIC":
                "VSD54C01",
            "Statistic Label":
                "Deaths Registered",
            "TLIST(A1)":
                "2025",
            "Year":
                "2025",
            "C02478V03001":
                "80042",
            "Cause of Death":
                "External causes of injury and poisoning (V01-Y89)",
            "C03789V04537":
                "2ae19629",
            "County of Residence of Deceased":
                "Dún Laoghaire Rathdown County Council",
            "UNIT":
                "Number",
            "VALUE":
                "50",
        },
    ]


class PreprocessTest(unittest.TestCase):

    def test_preprocess_suicides_drops_overlapping_state_years_only(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            in_dir = os.path.join(tmpdir, "input_files")
            staged_dir = os.path.join(tmpdir, "staged_inputs")
            os.makedirs(in_dir)
            src = os.path.join(in_dir, "suicides_with_aa1_aa2.csv")
            pd.DataFrame([
                {
                    "Year": "2021",
                    "Area of Residence": "State",
                    "VALUE": "449"
                },
                {
                    "Year": "2022",
                    "Area of Residence": "State",
                    "VALUE": "436"
                },
                {
                    "Year": "2021",
                    "Area of Residence": "Carlow",
                    "VALUE": "6"
                },
            ]).to_csv(src, index=False)

            with mock.patch.object(preprocess.log_util, "log_struct"):
                out = preprocess.preprocess_suicides(input_dir=in_dir,
                                                     staged_dir=staged_dir)
            result = pd.read_csv(out, dtype=str)
            self.assertEqual(len(result), 2)
            self.assertEqual(
                set(zip(result["Year"], result["Area of Residence"])),
                {("2022", "State"), ("2021", "Carlow")},
            )
            # Raw download must remain unmodified.
            self.assertEqual(len(pd.read_csv(src, dtype=str)), 3)

    def test_preprocess_employment_merges_cna22_and_fy047a(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            in_dir = os.path.join(tmpdir, "input_files")
            staged_dir = os.path.join(tmpdir, "staged_inputs")
            os.makedirs(in_dir)

            pd.DataFrame([
                {
                    "STATISTIC": "CNA22",
                    "Statistic Label": "Population aged 15 years and over",
                    "C02704V03272": "501",
                    "Principal Economic Status": "Persons at work",
                    "C02199V02655": "-",
                    "Sex": "Both sexes",
                    "C02779V03348": "-",
                    "Province County or City": "State",
                    "TLIST(A1)": "2016",
                    "CensusYear": "2016",
                    "UNIT": "Number",
                    "VALUE": "2006641",
                },
            ]).to_csv(os.path.join(in_dir,
                                   "population_by_employment_cna22.csv"),
                      index=False)

            pd.DataFrame([
                {
                    "STATISTIC": "FY047AC01",
                    "Statistic Label": "Population Aged 15 Years and Over",
                    "TLIST(A1)": "2022",
                    "Census Year": "2022",
                    "C03789V04537": "IE0",
                    "Administrative Counties": "Ireland",
                    "C02199V02655": "-",
                    "Sex": "Both sexes",
                    "C02704V03272": "501",
                    "Principal Economic Status": "Persons at work",
                    "C02076V03371": "-",
                    "Age Group": "All ages",
                    "UNIT": "Number",
                    "VALUE": "2320297",
                },
                {
                    "STATISTIC": "FY047AC01",
                    "Statistic Label": "Population Aged 15 Years and Over",
                    "TLIST(A1)": "2022",
                    "Census Year": "2022",
                    "C03789V04537": "IE0",
                    "Administrative Counties": "Ireland",
                    "C02199V02655": "-",
                    "Sex": "Both sexes",
                    "C02704V03272": "501",
                    "Principal Economic Status": "Persons at work",
                    "C02076V03371": "300",
                    "Age Group": "15 - 19 years",
                    "UNIT": "Number",
                    "VALUE": "50000",
                },
                {
                    "STATISTIC": "FY047AC01",
                    "Statistic Label": "Population Aged 15 Years and Over",
                    "TLIST(A1)": "2022",
                    "Census Year": "2022",
                    "C03789V04537": "2ae19629",
                    "Administrative Counties": "Mayo  County Council",
                    "C02199V02655": "-",
                    "Sex": "Both sexes",
                    "C02704V03272": "501",
                    "Principal Economic Status": "Persons at work",
                    "C02076V03371": "-",
                    "Age Group": "All ages",
                    "UNIT": "Number",
                    "VALUE": "57644",
                },
                {
                    "STATISTIC": "FY047AC01",
                    "Statistic Label": "Population Aged 15 Years and Over",
                    "TLIST(A1)": "2022",
                    "Census Year": "2022",
                    "C03789V04537": "2ae19629-cork",
                    "Administrative Counties": "Cork City Council",
                    "C02199V02655": "-",
                    "Sex": "Both sexes",
                    "C02704V03272": "501",
                    "Principal Economic Status": "Persons at work",
                    "C02076V03371": "-",
                    "Age Group": "All ages",
                    "UNIT": "Number",
                    "VALUE": "103249",
                },
            ]).to_csv(os.path.join(in_dir,
                                   "population_by_employment_fy047a.csv"),
                      index=False)

            with mock.patch.object(preprocess.log_util, "log_struct"):
                out = preprocess.preprocess_employment(input_dir=in_dir,
                                                       staged_dir=staged_dir)
            result = pd.read_csv(out, dtype=str)
            self.assertEqual(len(result), 4)
            rows = {
                (r["CensusYear"], r["Province County or City"]): r["VALUE"]
                for _, r in result.iterrows()
            }
            self.assertEqual(
                rows,
                {
                    ("2016", "State"): "2006641",
                    ("2022", "State"): "2320297",
                    ("2022", "Mayo"): "57644",
                    ("2022", "Cork City"): "103249",
                },
            )

    def test_preprocess_external_causes_separates_occurring_and_registered(
            self):
        with tempfile.TemporaryDirectory() as tmpdir:
            in_dir = os.path.join(tmpdir, "input_files")
            staged_dir = os.path.join(tmpdir, "staged_inputs")
            os.makedirs(in_dir)

            pd.DataFrame(_make_vsd24_rows()).to_csv(os.path.join(
                in_dir, "deaths_from_external_causes_vsd24.csv"),
                                                    index=False)
            pd.DataFrame(_make_vsa101_rows()).to_csv(os.path.join(
                in_dir, "deaths_from_external_causes_vsa101.csv"),
                                                     index=False)
            pd.DataFrame(_make_vsd54_rows()).to_csv(os.path.join(
                in_dir, "deaths_from_external_causes_vsd54.csv"),
                                                    index=False)
            vsd51_rows = _make_vsd51_rows("2025") + [
                {
                    "STATISTIC": "VSD51C01",
                    "Statistic Label": "Deaths Registered",
                    "TLIST(A1)": "2022",
                    "Year": "2022",
                    "C02478V03001": "80049",
                    "Cause of Death": "Events of undetermined intent (Y10-Y34)",
                    "C02199V02655": "-",
                    "Sex": "Both sexes",
                    "C02076V02508": "-",
                    "Age Group": "All ages",
                    "UNIT": "Number",
                    "VALUE": "",
                },
            ]
            pd.DataFrame(vsd51_rows).to_csv(os.path.join(
                in_dir, "deaths_from_external_causes_vsd51.csv"),
                                            index=False)

            with mock.patch.object(preprocess.log_util, "log_struct"):
                out = preprocess.preprocess_external_causes(
                    input_dir=in_dir, staged_dir=staged_dir)
            result = pd.read_csv(out, dtype=str, keep_default_na=False)
            rows = {
                (
                    r["Year"],
                    r["Area of Residence"],
                    r["Measurement Method"],
                    r["ICD 10 Diagnostic Group"],
                ):
                    r["VALUE"] for _, r in result.iterrows()
            }
            # Finalized occurring (VSA101=1875) and provisional registered
            # (VSD54=1563) remain separated for 2024 under distinct
            # Measurement Method values; VSD54 deduplicates over VSD51 on
            # 2025 State V01-Y98; blank VSD51 values remain "".
            self.assertEqual(
                rows[("2019", "State", "CSO_DeathsOccurring",
                      "V01-Y98 External causes of death")],
                "1324",
            )
            self.assertEqual(
                rows[("2024", "State", "CSO_DeathsOccurring",
                      "V01-Y98 External causes of death")],
                "1875",
            )
            self.assertEqual(
                rows[("2024", "State", "CSO_DeathsRegisteredProvisional",
                      "V01-Y98 External causes of death")],
                "1563",
            )
            self.assertEqual(
                rows[("2025", "State", "CSO_DeathsRegisteredProvisional",
                      "V01-Y98 External causes of death")],
                "1515",
            )
            self.assertEqual(
                rows[("2025", "Dún Laoghaire-Rathdown",
                      "CSO_DeathsRegisteredProvisional",
                      "V01-Y98 External causes of death")],
                "50",
            )
            self.assertEqual(
                rows[("2025", "State", "CSO_DeathsRegisteredProvisional",
                      "V01-X59 Accidents")],
                "1070",
            )
            self.assertEqual(
                rows[("2022", "State", "CSO_DeathsRegisteredProvisional",
                      "Y10-Y34 Events of undetermined intent")],
                "",
            )
            # 6 VSD24 + 1 VSA101 + 2 VSD54 (2024 State, 2025 DLR) +
            # 6 VSD51/VSD54 2025 State (deduplicated) + 1 VSD51 2022 blank = 16.
            self.assertEqual(len(result), 16)

    def test_missing_vsd51_subcause_raises(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            in_dir = os.path.join(tmpdir, "input_files")
            staged_dir = os.path.join(tmpdir, "staged_inputs")
            os.makedirs(in_dir)

            pd.DataFrame(_make_vsd24_rows()).to_csv(os.path.join(
                in_dir, "deaths_from_external_causes_vsd24.csv"),
                                                    index=False)
            pd.DataFrame(_make_vsa101_rows()).to_csv(os.path.join(
                in_dir, "deaths_from_external_causes_vsa101.csv"),
                                                     index=False)
            pd.DataFrame(_make_vsd54_rows()).to_csv(os.path.join(
                in_dir, "deaths_from_external_causes_vsd54.csv"),
                                                    index=False)
            pd.DataFrame(
                _make_vsd51_rows(
                    "2025",
                    exclude_label="Suicide and intentional self harm (X60-X84)",
                )).to_csv(os.path.join(in_dir,
                                       "deaths_from_external_causes_vsd51.csv"),
                          index=False)

            with self.assertRaisesRegex(
                    ValueError,
                    r"Missing expected external cause labels in VSD51.*"
                    r"X60-X84 Intentional self-harm",
            ):
                preprocess.preprocess_external_causes(input_dir=in_dir,
                                                      staged_dir=staged_dir)

    def test_unmapped_council_name_raises(self):
        with self.assertRaisesRegex(ValueError, "Unmapped CSO council"):
            preprocess._normalize_council_place_name("Atlantis County Council")

    def test_invalid_or_empty_council_name_raises(self):
        for bad_value in (None, "", "   ", float("nan")):
            with self.assertRaisesRegex(ValueError,
                                        "Invalid or empty CSO council"):
                preprocess._normalize_council_place_name(bad_value)

    def test_empty_cna22_archive_raises(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            in_dir = os.path.join(tmpdir, "input_files")
            staged_dir = os.path.join(tmpdir, "staged_inputs")
            os.makedirs(in_dir)
            pd.DataFrame(columns=preprocess._EMPLOYMENT_COLUMNS).to_csv(
                os.path.join(in_dir, "population_by_employment_cna22.csv"),
                index=False)
            pd.DataFrame([
                {
                    "STATISTIC": "FY047AC01",
                    "Statistic Label": "Population Aged 15 Years and Over",
                    "TLIST(A1)": "2022",
                    "Census Year": "2022",
                    "C03789V04537": "IE0",
                    "Administrative Counties": "Ireland",
                    "C02199V02655": "-",
                    "Sex": "Both sexes",
                    "C02704V03272": "501",
                    "Principal Economic Status": "Persons at work",
                    "C02076V03371": "-",
                    "Age Group": "All ages",
                    "UNIT": "Number",
                    "VALUE": "2320297",
                },
            ]).to_csv(os.path.join(in_dir,
                                   "population_by_employment_fy047a.csv"),
                      index=False)
            with self.assertRaisesRegex(ValueError,
                                        "Historical employment archive"):
                preprocess.preprocess_employment(input_dir=in_dir,
                                                 staged_dir=staged_dir)

    def test_empty_vsd24_archive_raises(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            in_dir = os.path.join(tmpdir, "input_files")
            staged_dir = os.path.join(tmpdir, "staged_inputs")
            os.makedirs(in_dir)
            pd.DataFrame(
                columns=preprocess._EXTERNAL_CAUSES_BASE_COLUMNS).to_csv(
                    os.path.join(in_dir,
                                 "deaths_from_external_causes_vsd24.csv"),
                    index=False)
            pd.DataFrame(_make_vsa101_rows()).to_csv(os.path.join(
                in_dir, "deaths_from_external_causes_vsa101.csv"),
                                                     index=False)
            pd.DataFrame(_make_vsd54_rows()).to_csv(os.path.join(
                in_dir, "deaths_from_external_causes_vsd54.csv"),
                                                    index=False)
            pd.DataFrame(_make_vsd51_rows()).to_csv(os.path.join(
                in_dir, "deaths_from_external_causes_vsd51.csv"),
                                                    index=False)
            with self.assertRaisesRegex(ValueError, "VSD24=0"):
                preprocess.preprocess_external_causes(input_dir=in_dir,
                                                      staged_dir=staged_dir)


if __name__ == "__main__":
    unittest.main()
