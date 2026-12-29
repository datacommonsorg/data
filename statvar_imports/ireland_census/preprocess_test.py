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

import pandas as pd

from statvar_imports.ireland_census import preprocess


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
                    "C02704V03272": "201",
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
                    "C02704V03272": "201",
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
                    "C02704V03272": "201",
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
                    "C02704V03272": "201",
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
                    "C02704V03272": "201",
                    "Principal Economic Status": "Persons at work",
                    "C02076V03371": "-",
                    "Age Group": "All ages",
                    "UNIT": "Number",
                    "VALUE": "103249",
                },
            ]).to_csv(os.path.join(in_dir,
                                   "population_by_employment_fy047a.csv"),
                      index=False)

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

    def test_preprocess_external_causes_prioritizes_and_deduplicates(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            in_dir = os.path.join(tmpdir, "input_files")
            staged_dir = os.path.join(tmpdir, "staged_inputs")
            os.makedirs(in_dir)

            pd.DataFrame([
                {
                    "STATISTIC":
                        "VSD24",
                    "STATISTIC Label":
                        "Deaths from External Causes",
                    "TLIST(A1)":
                        "2019",
                    "Year":
                        "2019",
                    "C03171V03833":
                        "-",
                    "Area of Residence":
                        "State",
                    "C02478V03901":
                        "V01Y98",
                    "ICD 10 Diagnostic Group":
                        "V01-Y98 External causes of death",
                    "UNIT":
                        "Number",
                    "VALUE":
                        "1324",
                },
            ]).to_csv(os.path.join(in_dir,
                                   "deaths_from_external_causes_vsd24.csv"),
                      index=False)

            pd.DataFrame([
                {
                    "STATISTIC":
                        "VSA101C01",
                    "Statistic Label":
                        "Deaths occuring",
                    "TLIST(A1)":
                        "2024",
                    "Year":
                        "2024",
                    "C03789V04537":
                        "IE0",
                    "Area of Residence":
                        "Ireland",
                    "C02199V02655":
                        "-",
                    "Sex":
                        "Both sexes",
                    "C02478V04618":
                        "V00Y98",
                    "Cause of Death":
                        "V00-Y98 External causes of injury and poisoning",
                    "UNIT":
                        "Number",
                    "VALUE":
                        "1875",
                },
                {
                    "STATISTIC":
                        "VSA101C01",
                    "Statistic Label":
                        "Deaths occuring",
                    "TLIST(A1)":
                        "2024",
                    "Year":
                        "2024",
                    "C03789V04537":
                        "IE0",
                    "Area of Residence":
                        "Ireland",
                    "C02199V02655":
                        "1",
                    "Sex":
                        "Male",
                    "C02478V04618":
                        "V00Y98",
                    "Cause of Death":
                        "V00-Y98 External causes of injury and poisoning",
                    "UNIT":
                        "Number",
                    "VALUE":
                        "1200",
                },
            ]).to_csv(os.path.join(in_dir,
                                   "deaths_from_external_causes_vsa101.csv"),
                      index=False)

            pd.DataFrame([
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
            ]).to_csv(os.path.join(in_dir,
                                   "deaths_from_external_causes_vsd54.csv"),
                      index=False)

            pd.DataFrame([
                {
                    "STATISTIC":
                        "VSD51C01",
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
                    "C02199V02655":
                        "-",
                    "Sex":
                        "Both sexes",
                    "C02076V02508":
                        "-",
                    "Age Group":
                        "All ages",
                    "UNIT":
                        "Number",
                    "VALUE":
                        "1515",
                },
                {
                    "STATISTIC": "VSD51C01",
                    "Statistic Label": "Deaths Registered",
                    "TLIST(A1)": "2025",
                    "Year": "2025",
                    "C02478V03001": "80043",
                    "Cause of Death": "Accidents (V01-X59)",
                    "C02199V02655": "-",
                    "Sex": "Both sexes",
                    "C02076V02508": "-",
                    "Age Group": "All ages",
                    "UNIT": "Number",
                    "VALUE": "1070",
                },
                {
                    "STATISTIC": "VSD51C01",
                    "Statistic Label": "Deaths Registered",
                    "TLIST(A1)": "2022",
                    "Year": "2022",
                    "C02478V03001": "80046",
                    "Cause of Death": "Events of undetermined intent (Y10-Y34)",
                    "C02199V02655": "-",
                    "Sex": "Both sexes",
                    "C02076V02508": "-",
                    "Age Group": "All ages",
                    "UNIT": "Number",
                    "VALUE": "",
                },
            ]).to_csv(os.path.join(in_dir,
                                   "deaths_from_external_causes_vsd51.csv"),
                      index=False)

            out = preprocess.preprocess_external_causes(input_dir=in_dir,
                                                        staged_dir=staged_dir)
            result = pd.read_csv(out, dtype=str, keep_default_na=False)
            rows = {
                (r["Year"], r["Area of Residence"], r["ICD 10 Diagnostic Group"]):
                    r["VALUE"] for _, r in result.iterrows()
            }
            # VSA101 (1875) wins over VSD54 (1563) for 2024; VSD54 fills 2025;
            # VSD51 adds detailed sub-causes and preserves blank VALUE as "".
            self.assertEqual(
                rows,
                {
                    ("2019", "State", "V01-Y98 External causes of death"):
                        "1324",
                    ("2024", "State", "V01-Y98 External causes of death"):
                        "1875",
                    ("2025", "State", "V01-Y98 External causes of death"):
                        "1515",
                    ("2025", "Dún Laoghaire-Rathdown", "V01-Y98 External causes of death"):
                        "50",
                    ("2025", "State", "V01-X59 Accidents"):
                        "1070",
                    ("2022", "State", "Y10-Y34 Events of undetermined intent"):
                        "",
                },
            )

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
                    "C02704V03272": "201",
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
            pd.DataFrame(columns=preprocess._EXTERNAL_CAUSES_COLUMNS).to_csv(
                os.path.join(in_dir, "deaths_from_external_causes_vsd24.csv"),
                index=False)
            pd.DataFrame([
                {
                    "STATISTIC":
                        "VSA101C01",
                    "Statistic Label":
                        "Deaths occuring",
                    "TLIST(A1)":
                        "2024",
                    "Year":
                        "2024",
                    "C03789V04537":
                        "IE0",
                    "Area of Residence":
                        "Ireland",
                    "C02199V02655":
                        "-",
                    "Sex":
                        "Both sexes",
                    "C02478V04618":
                        "V00Y98",
                    "Cause of Death":
                        "V00-Y98 External causes of injury and poisoning",
                    "UNIT":
                        "Number",
                    "VALUE":
                        "1875",
                },
            ]).to_csv(os.path.join(in_dir,
                                   "deaths_from_external_causes_vsa101.csv"),
                      index=False)
            pd.DataFrame([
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
            ]).to_csv(os.path.join(in_dir,
                                   "deaths_from_external_causes_vsd54.csv"),
                      index=False)
            pd.DataFrame([
                {
                    "STATISTIC": "VSD51C01",
                    "Statistic Label": "Deaths Registered",
                    "TLIST(A1)": "2025",
                    "Year": "2025",
                    "C02478V03001": "80042",
                    "Cause of Death": "Accidents (V01-X59)",
                    "C02199V02655": "-",
                    "Sex": "Both sexes",
                    "C02076V02508": "-",
                    "Age Group": "All ages",
                    "UNIT": "Number",
                    "VALUE": "1070",
                },
            ]).to_csv(os.path.join(in_dir,
                                   "deaths_from_external_causes_vsd51.csv"),
                      index=False)
            with self.assertRaisesRegex(ValueError, "VSD24=0"):
                preprocess.preprocess_external_causes(input_dir=in_dir,
                                                      staged_dir=staged_dir)


if __name__ == "__main__":
    unittest.main()
