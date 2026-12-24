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
"""Unit tests for preprocess.py."""

import csv
import os
import tempfile
import unittest

import openpyxl

from statvar_imports.statistics_new_zealand.new_zealand_census import config
from statvar_imports.statistics_new_zealand.new_zealand_census import preprocess


def _write_national_xlsx(path: str) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Table 1"
    rows = [
        ["Population summary figures"],
        ["New Zealand"],
        ["1991–2025"],
        ["Year ended 31 December", 1991, 2022, 2023, 2024, 2025],
        ["Population(1)"],
        [
            "Estimated resident population, as at 31 December",
            3516000,
            5120700,
            5263100,
            5307700,
            5344500,
        ],
        ["Males ", 1730000, 2543500, 2621900, 2639800, 2652800],
        ["Births and deaths"],
        ["Infant deaths(4)", 495, 207, 201, 342, 276],
        ["Life expectancy at birth (years)(7)"],
        ["Males", 72.9, "..", 80.099999999999994, 80.400000000000006, ".."],
        ["1. Population estimates based on 2023 Census."],
        ["Notes:"],
        ["Source: Stats NZ"],
    ]
    for row in rows:
        ws.append(row)
    wb.save(path)


def _write_subnational_xlsx(
    path: str,
    years: list[str],
    chg_years: list[str],
    t1_rows: list[list],
    t2_rows: list[list],
) -> None:
    wb = openpyxl.Workbook()
    ws1 = wb.active
    ws1.title = "Table 1"
    ws1.append(["Table 1"])
    ws1.append(["Estimated resident population(1)"])
    ws1.append(["Regional council areas"])
    ws1.append(["At 30 June 2024–2026"])
    super1 = ["Regional council area(2)", "At 30 June"
             ] + [None] * (len(years) - 1)
    for cy in chg_years:
        super1.extend([f"Population change,\nyear ended 30 June {cy}", None])
    ws1.append(super1)
    sub1 = [None] + years
    for _ in chg_years:
        sub1.extend(["Number", "Percent"])
    ws1.append(sub1)
    for row in t1_rows:
        ws1.append(row)
    ws1.append(["New Zealand(3)", 5300000, 5350000, 5400000, 50000, 0.9])
    ws1.append(["1. Footnote text"])

    ws2 = wb.create_sheet("Table 2")
    ws2.append(["Table 2"])
    ws2.append(["Estimated resident population(1)"])
    ws2.append(["Territorial authority and Auckland local board areas"])
    ws2.append(["At 30 June 2024–2026"])
    super2 = [
        "Territorial authority and Auckland local board area(2)",
        None,
        "At 30 June",
    ] + [None] * (len(years) - 1)
    for cy in chg_years:
        super2.extend([f"Population change, year ended 30 June {cy}", None])
    ws2.append(super2)
    ws2.append([None, None] + years)
    sub2 = [None, None] + [None] * len(years)
    for _ in chg_years:
        sub2.extend(["Number", "Percent"])
    ws2.append(sub2)
    for row in t2_rows:
        ws2.append(row)
    ws2.append(["1. Footnote text"])
    wb.save(path)


class PreprocessTest(unittest.TestCase):

    def test_preprocess_national_unpivots_strips_footnotes_and_cleans_floats(
        self,):
        with tempfile.TemporaryDirectory() as tmpdir:
            xlsx_path = os.path.join(tmpdir, "national_1991_2025.xlsx")
            out_csv = os.path.join(tmpdir, "nz_national_summary.csv")
            _write_national_xlsx(xlsx_path)

            count = preprocess.preprocess_national(xlsx_path, out_csv)
            self.assertGreater(count, 0)

            with open(out_csv, "r", encoding="utf-8") as handle:
                rows = list(csv.DictReader(handle))

            lookup = {(r["indicator"], r["year"]): r["value"] for r in rows}
            # Disambiguated Males under Population vs Life Expectancy.
            self.assertEqual(lookup[("population__males", "2025")], "2652800")
            self.assertEqual(
                lookup[("life expectancy at birth years__males", "2023")],
                "80.1",
            )
            self.assertEqual(
                lookup[("life expectancy at birth years__males", "2024")],
                "80.4",
            )
            # Missing ".." values are dropped.
            self.assertNotIn(("life expectancy at birth years__males", "2022"),
                             lookup)
            self.assertNotIn(("life expectancy at birth years__males", "2025"),
                             lookup)
            # Footnote "(4)" stripped from Infant deaths(4).
            self.assertEqual(
                lookup[("births and deaths__infant deaths", "2024")], "342")
            self.assertEqual(
                lookup[("births and deaths__infant deaths", "2025")], "276")

    def test_preprocess_subnational_stitches_and_reconciles_macrons(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            legacy_csv = os.path.join(tmpdir,
                                      config.SUBNATIONAL_LEGACY_CSV_FILENAME)
            with open(legacy_csv, "w", encoding="utf-8", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(
                    ["name", "erp18", "erp19", "erp20", "erp21", "chg2021num"])
                writer.writerow([
                    "Auckland region", 1654800, 1681300, 1716900, 1715600, -1280
                ])
                writer.writerow(
                    ["Whangārei district", 94100, 95600, 97700, 99400, 1600])
                writer.writerow(
                    ["Waiheke local board area", 9400, 9500, 9600, 9700, 100])
                writer.writerow(
                    ["New Zealand", 4900600, 4979200, 5090200, 5122600, 32400])

            # 2025 workbook has 2023-2025 with macron on Whangārei.
            _write_subnational_xlsx(
                os.path.join(tmpdir, "subnational_2025_est.xlsx"),
                years=["2023", "2024 P", "2025 P"],
                chg_years=["2024 P", "2025 P"],
                t1_rows=[[
                    "Auckland region", 1755200, 1798300, 1816000, 43100, 2.5,
                    17700, 1.0
                ]],
                t2_rows=[
                    [
                        "Whangārei district", None, 99200, 100300, 100600, 1100,
                        1.1, 320, 0.3
                    ],
                    [
                        None, "Waiheke local board area", 9700, 9650, 9580, -50,
                        -0.5, -70, -0.7
                    ],
                ],
            )

            # 2026 workbook revises 2024-2025, adds 2026, and drops macron on Whangarei.
            _write_subnational_xlsx(
                os.path.join(tmpdir, "subnational_2026_est.xlsx"),
                years=["2024", "2025 P", "2026 P"],
                chg_years=["2025 P", "2026 P"],
                t1_rows=[[
                    "Auckland region", 1802700, 1818500, 1841200, 15800, 0.9,
                    22700, 1.2
                ]],
                t2_rows=[
                    [
                        "Whangarei district", None, 100200, 100600, 100600, 360,
                        0.4, 10, 0.0
                    ],
                    [
                        None, "Waiheke local board area", 9650, 9580, 9450, -70,
                        -0.7, -130, -1.4
                    ],
                ],
            )

            out_csv = os.path.join(tmpdir, "nz_subnational_population.csv")
            preprocess.preprocess_subnational(tmpdir, out_csv)

            with open(out_csv, "r", encoding="utf-8") as handle:
                rows = list(csv.DictReader(handle))

            lookup = {
                (r["name"], r["year"], r["metric"]): r["value"] for r in rows
            }
            # New Zealand aggregate excluded.
            self.assertFalse(any("New Zealand" in r["name"] for r in rows))
            # 2018-2021 preserved from legacy CSV.
            self.assertEqual(lookup[("Auckland region", "2018", "population")],
                             "1654800")
            self.assertEqual(
                lookup[("Auckland region", "2021", "population_change")],
                "-1280")
            # 2023 preserved from 2025 XLSX.
            self.assertEqual(lookup[("Auckland region", "2023", "population")],
                             "1755200")
            # 2024-2025 overridden by 2026 XLSX, and 2026 added.
            self.assertEqual(lookup[("Auckland region", "2024", "population")],
                             "1802700")
            self.assertEqual(
                lookup[("Auckland region", "2025", "population_change")],
                "15800")
            self.assertEqual(lookup[("Auckland region", "2026", "population")],
                             "1841200")
            # Macron drift reconciled under canonical macron-bearing name.
            self.assertEqual(
                lookup[("Whangārei district", "2026", "population")], "100600")
            self.assertNotIn(("Whangarei district", "2026", "population"),
                             lookup)
            # Indented Col B Auckland local board parsed properly.
            self.assertEqual(
                lookup[("Waiheke local board area", "2026", "population")],
                "9450",
            )
            self.assertEqual(
                lookup[("Waiheke local board area", "2026",
                        "population_change")],
                "-130",
            )

    def test_parse_raw_legacy_sample_fixture(self):
        fixture_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "test_data",
            "raw_subnational_legacy_sample.csv",
        )
        records = preprocess._parse_legacy_subnational_csv(fixture_path)
        places = {r[0] for r in records}
        self.assertIn("Auckland region", places)
        self.assertIn("Whangārei district", places)
        self.assertIn("Christchurch city", places)
        self.assertIn("Waiheke local board area", places)
        self.assertNotIn("New Zealand", places)

    def test_table1_blank_label_with_dots_in_col1_does_not_truncate(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            xlsx_path = os.path.join(tmpdir, "subnational_2026_est.xlsx")
            _write_subnational_xlsx(
                xlsx_path,
                years=["2024", "2025 R", "2026(1) P"],
                chg_years=["2025", "2026"],
                t1_rows=[
                    [
                        "Auckland region", 1802700, 1818500, 1841200, 15800,
                        0.9, 22700, 1.2
                    ],
                    [None, "..", "..", "..", "..", "..", "..", ".."],
                    [None, 999999, 999999, 999999, 0, 0.0, 0, 0.0],
                    [
                        "Waikato region", 527900, 533400, 538100, 5500, 1.0,
                        4700, 0.9
                    ],
                ],
                t2_rows=[
                    [
                        "Hamilton city", None, 189700, 192100, 194500, 2400,
                        1.3, 2400, 1.2
                    ],
                ],
            )
            records = preprocess._parse_subnational_xlsx(xlsx_path)
            lookup = {(p, y, m): v for p, y, m, v in records}
            self.assertEqual(lookup[("Auckland region", 2025, "population")],
                             "1818500")
            self.assertEqual(lookup[("Auckland region", 2026, "population")],
                             "1841200")
            self.assertEqual(lookup[("Waikato region", 2026, "population")],
                             "538100")
            self.assertNotIn("999999", {p for p, _, _, _ in records})

    def test_parse_year_header_handles_revised_footnotes_and_floats(self):
        self.assertEqual(preprocess._parse_year_header(2025), "2025")
        self.assertEqual(preprocess._parse_year_header(2025.0), "2025")
        self.assertEqual(preprocess._parse_year_header("2025.0"), "2025")
        self.assertEqual(preprocess._parse_year_header("2025 P"), "2025")
        self.assertEqual(preprocess._parse_year_header("2025 R"), "2025")
        self.assertEqual(preprocess._parse_year_header("2025(1)"), "2025")
        self.assertEqual(preprocess._parse_year_header("2025(1) R"), "2025")
        self.assertEqual(preprocess._parse_year_header("2025 P(2)"), "2025")
        self.assertIsNone(preprocess._parse_year_header(2025.5))
        self.assertIsNone(preprocess._parse_year_header(True))
        self.assertIsNone(preprocess._parse_year_header("Notes"))

    def test_config_import_is_package_scoped(self):
        self.assertIs(preprocess.config, config)

    def test_rejects_legacy_xls_format(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            out_csv = os.path.join(tmpdir, "out.csv")
            with self.assertRaisesRegex(ValueError, r"Legacy \.xls"):
                preprocess.preprocess_national(
                    os.path.join(tmpdir, "national.xls"), out_csv)
            with self.assertRaisesRegex(ValueError, r"Legacy \.xls"):
                preprocess._parse_subnational_xlsx(
                    os.path.join(tmpdir, "subnational.XLS"))


if __name__ == "__main__":
    unittest.main()
