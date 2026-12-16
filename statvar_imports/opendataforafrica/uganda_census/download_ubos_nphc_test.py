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
"""Unit tests for download_ubos_nphc.py."""

import csv
import os
import tempfile
import unittest
from unittest import mock

import openpyxl
from openpyxl.styles import Alignment
from openpyxl.styles import Font

from statvar_imports.opendataforafrica.uganda_census import download_ubos_nphc


def _make_workbook(
    path: str,
    nat_total: int = 45_905_417,
    mismatch_subnational: bool = False,
) -> None:
    """Creates a minimal synthetic NPHC 2024 Excel workbook for tests."""
    wb = openpyxl.Workbook()
    ws1 = wb.active
    ws1.title = "Table1"
    ws2 = wb.create_sheet("Table2")
    ws3 = wb.create_sheet("Table3")
    ws11 = wb.create_sheet("Table11")

    for ws in (ws1, ws2, ws3, ws11):
        for r in range(1, 7):
            ws.cell(r, 1, f"Header {r}")

    # Build 146 synthetic districts + National row summing cleanly.
    n_dist = 146
    base_male = 150_000
    base_female = 160_000
    rem_male = (nat_total // 2 - 500_000) - (n_dist - 1) * base_male
    rem_female = (nat_total -
                  (nat_total // 2 - 500_000)) - (n_dist - 1) * base_female
    if mismatch_subnational:
        rem_female += 100

    bold_font = Font(bold=True)
    lvl0_align = Alignment(indent=0)
    county_align = Alignment(indent=1)

    row_idx = 7
    tot_male = 0
    tot_female = 0
    tot_hhp = 0
    tot_hh = 0

    for i in range(n_dist):
        name = f"DISTRICT_{i+1}"
        m = base_male if i < n_dist - 1 else rem_male
        f_cnt = base_female if i < n_dist - 1 else rem_female
        tot = m + f_cnt
        hhp = tot - 1000
        hh = hhp // 4
        tot_male += m
        tot_female += f_cnt
        tot_hhp += hhp
        tot_hh += hh

        for ws, vals in (
            (ws1, [m, f_cnt, tot]),
            (ws2, [hhp, hh, round(hhp / hh, 2)]),
            (ws3, [1000 * (j + 1) for j in range(12)]),
            (ws11, [500, 10.0, 600, 12.5, 800, 40.0, 700, 35.0]),
        ):
            c = ws.cell(row_idx, 1, name)
            c.font = bold_font
            c.alignment = lvl0_align
            for col_off, v in enumerate(vals, start=2):
                ws.cell(row_idx, col_off, v)

        # Insert a County row (indent=1) after district 0 to verify filtering.
        if i == 0:
            row_idx += 1
            for ws, vals in (
                (ws1, [m, f_cnt, tot]),
                (ws2, [hhp, hh, 4.0]),
                (ws3, [100 for _ in range(12)]),
                (ws11, [10, 1.0, 10, 1.0, 10, 1.0, 10, 1.0]),
            ):
                cc = ws.cell(row_idx, 1, "IGNORED COUNTY")
                cc.font = bold_font
                cc.alignment = county_align
                for col_off, v in enumerate(vals, start=2):
                    ws.cell(row_idx, col_off, v)

        row_idx += 1

    nat_male = tot_male - (100 if mismatch_subnational else 0)
    nat_female = tot_female - (100 if mismatch_subnational else 0)
    nat_label_map = {
        ws1: ("National", [nat_male, nat_female, nat_male + nat_female]),
        ws2: ("National", [tot_hhp, tot_hh, 4.2]),
        ws3: ("National", [1000 * n_dist * (j + 1) for j in range(12)]),
        ws11:
            ("NATIONAL", [73000, 12.0, 87600, 12.3, 116800, 50.0, 102200,
                          42.5]),
    }
    for ws, (lbl, vals) in nat_label_map.items():
        c = ws.cell(row_idx, 1, lbl)
        c.font = bold_font
        c.alignment = lvl0_align
        for col_off, v in enumerate(vals, start=2):
            ws.cell(row_idx, col_off, v)

    wb.save(path)


class DownloadUbosNphcTest(unittest.TestCase):
    """Tests UBOS NPHC 2024 parsing, reconciliation, and CSV generation."""

    def test_parse_nphc_workbook_valid(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            xlsx = os.path.join(tmpdir, "nphc.xlsx")
            _make_workbook(xlsx)
            tables = download_ubos_nphc.parse_nphc_workbook(xlsx)
            self.assertEqual(len(tables["Table1"]), 147)
            self.assertIn("National", tables["Table1"])
            self.assertNotIn("IGNORED COUNTY", tables["Table1"])
            self.assertEqual(tables["Table1"]["National"][2], 45_905_417.0)

    def test_parse_nphc_workbook_rejects_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            xlsx = os.path.join(tmpdir, "bad_sum.xlsx")
            _make_workbook(xlsx, mismatch_subnational=True)
            with self.assertRaises(ValueError):
                download_ubos_nphc.parse_nphc_workbook(xlsx)

    def test_parse_nphc_workbook_rejects_low_national_pop(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            xlsx = os.path.join(tmpdir, "low_pop.xlsx")
            _make_workbook(xlsx, nat_total=10_000_000)
            with self.assertRaises(ValueError):
                download_ubos_nphc.parse_nphc_workbook(xlsx)

    def test_fetch_regional_totals_and_reconciliation(self) -> None:
        meta_payload = {
            "success":
                True,
            "areas": [
                {
                    "code": "11",
                    "level": "subregion"
                },
                {
                    "code": "21",
                    "level": "subregion"
                },
            ],
        }
        scope11 = {
            "success":
                True,
            "districts": [{
                "code": "102",
                "region_name": "Central",
                "census_male": 100,
                "census_female": 120,
                "census_2024": 220,
            }],
        }
        scope21 = {
            "success":
                True,
            "districts": [{
                "code": "204",
                "region_name": "Eastern",
                "census_male": 80,
                "census_female": 100,
                "census_2024": 180,
            }],
        }
        session = mock.MagicMock()
        with mock.patch.object(
                download_ubos_nphc,
                "_fetch_json",
                side_effect=[meta_payload, scope11, scope21],
        ):
            regs = download_ubos_nphc.fetch_regional_totals(session, 400.0)
            self.assertEqual(regs["Central"], (100.0, 120.0, 220.0))
            self.assertEqual(regs["Eastern"], (80.0, 100.0, 180.0))

        with mock.patch.object(
                download_ubos_nphc,
                "_fetch_json",
                side_effect=[meta_payload, scope11, scope21],
        ):
            with self.assertRaises(ValueError):
                download_ubos_nphc.fetch_regional_totals(session, 999.0)

    def test_parse_national_profile_and_write_csv(self) -> None:
        profile = {
            "data": [
                ["Census year", "Male", "Female", "National"],
                ["2014", "17,060,832", "17,573,818", "34,634,650"],
                ["2024", "22,314,289", "23,591,128", "45,905,417"],
                [
                    "Census Year Average Annual Growth Rate",
                    "Sex Ratio",
                ],
                ["2024", "2.9", "94.6"],
                ["Population Type", "Number of Persons/rate"],
                ["Literate population aged 10+", "23,181,629"],
                ["Learners in Primary school", "8,926,219"],
                ["Life Expectancy at birth-Total", "68.2 years"],
            ]
        }
        profile_obs = download_ubos_nphc.parse_national_profile(
            profile, 45_905_417.0)
        self.assertIn(("National", "2014", "TOTAL_POPULATION", "34634650"),
                      profile_obs)
        self.assertIn(("National", "2024", "POPULATION_GROWTH_RATE", "2.9"),
                      profile_obs)
        self.assertIn(("National", "2024", "LIFE_EXPECTANCY_TOTAL", "68.2"),
                      profile_obs)
        self.assertFalse(
            any(y == "2024" and var == "TOTAL_POPULATION"
                for _, y, var, _ in profile_obs))

        with tempfile.TemporaryDirectory() as tmpdir:
            xlsx = os.path.join(tmpdir, "nphc.xlsx")
            _make_workbook(xlsx)
            tables = download_ubos_nphc.parse_nphc_workbook(xlsx)
            rows = download_ubos_nphc.build_output_rows(
                tables,
                {"Central": (10_000_000.0, 10_000_000.0, 20_000_000.0)},
                profile_obs,
            )
            out_csv = os.path.join(tmpdir, "out.csv")
            download_ubos_nphc.write_observations_csv(rows, out_csv)
            with open(out_csv, encoding="utf-8") as f:
                csv_rows = list(csv.DictReader(f))
            self.assertGreater(len(csv_rows), 2000)
            self.assertEqual(
                list(csv_rows[0].keys()),
                ["PLACE", "TIME_PERIOD", "FREQ", "VARIABLE", "OBS_VALUE"],
            )


if __name__ == "__main__":
    unittest.main()
