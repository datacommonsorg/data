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
"""Unit tests for Dartmouth Atlas Medicare download, staging, and reconciliation."""

import csv
import gzip
import io
import json
from pathlib import Path
import re
import shlex
import struct
import tempfile
import unittest
from unittest import mock
import zipfile

import requests

from statvar_imports.dartmouth_atlas_medicare import consolidate_historical
from statvar_imports.dartmouth_atlas_medicare import download
from statvar_imports.dartmouth_atlas_medicare import reconcile_historical


def _build_zip_bytes(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _build_xlsx_bytes(sheets: list[tuple[str, list[list[str]]]]) -> bytes:
    """Builds a minimal valid .xlsx ZIP with inline-string cells for testing."""
    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    entries: dict[str, bytes] = {}
    sheet_tags: list[str] = []
    for idx, (sname, rows) in enumerate(sheets, start=1):
        sheet_tags.append(
            f'<sheet name="{sname}" sheetId="{idx}" r:id="rId{idx}"/>')
        row_xml_parts: list[str] = []
        for r_idx, row in enumerate(rows, start=1):
            cell_parts: list[str] = []
            for c_idx, val in enumerate(row):
                col_letter = chr(ord("A") + c_idx)
                cell_parts.append(f'<c r="{col_letter}{r_idx}" t="inlineStr">'
                                  f"<is><t>{val}</t></is></c>")
            row_xml_parts.append(
                f'<row r="{r_idx}">{"".join(cell_parts)}</row>')
        ws_xml = (f'<?xml version="1.0" encoding="UTF-8"?>'
                  f'<worksheet xmlns="{ns}"><sheetData>'
                  f'{"".join(row_xml_parts)}</sheetData></worksheet>')
        entries[f"xl/worksheets/sheet{idx}.xml"] = ws_xml.encode("utf-8")

    wb_xml = (
        f'<?xml version="1.0" encoding="UTF-8"?>'
        f'<workbook xmlns="{ns}" '
        f'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<sheets>{"".join(sheet_tags)}</sheets></workbook>')
    entries["xl/workbook.xml"] = wb_xml.encode("utf-8")
    return _build_zip_bytes(entries)


class DownloadTest(unittest.TestCase):
    """Tests raw download, HTTP logging, staging, and config alignment."""

    def test_download_file_logs_status_and_redirect(self):
        mock_session = mock.MagicMock()
        mock_resp = mock.MagicMock()
        mock_resp.status_code = 200
        mock_resp.url = "https://cdn.dartmouthatlas.org/file.zip"
        mock_resp.content = b"PK\x03\x04payload"
        mock_session.get.return_value = mock_resp

        with (
                tempfile.TemporaryDirectory() as tmpdir,
                mock.patch.object(download.logging, "info") as mock_log_info,
        ):
            dest = Path(tmpdir) / "raw" / "file.zip"
            download.download_file(mock_session,
                                   "https://data.dartmouthatlas.org/file.zip",
                                   dest)
            self.assertEqual(dest.read_bytes(), b"PK\x03\x04payload")
            logged = " ".join(
                call.args[0] %
                call.args[1:] if len(call.args) > 1 else str(call.args[0])
                for call in mock_log_info.call_args_list)
            self.assertIn("HTTP 200", logged)
            self.assertIn(
                "redirected to https://cdn.dartmouthatlas.org/file.zip", logged)

    def test_download_file_raises_and_logs_on_http_error(self):
        mock_session = mock.MagicMock()
        mock_resp = mock.MagicMock()
        mock_resp.status_code = 404
        mock_resp.url = "https://example.com/missing.zip"
        http_err = requests.HTTPError("404 Not Found", response=mock_resp)
        mock_resp.raise_for_status.side_effect = http_err
        mock_session.get.return_value = mock_resp

        with (
                tempfile.TemporaryDirectory() as tmpdir,
                mock.patch.object(download.logging, "error") as mock_log_err,
        ):
            dest = Path(tmpdir) / "raw" / "missing.zip"
            with self.assertRaisesRegex(RuntimeError, "HTTP 404"):
                download.download_file(mock_session,
                                       "https://example.com/missing.zip", dest)
            self.assertFalse(dest.exists())
            mock_log_err.assert_called_once()
            err_msg = mock_log_err.call_args.args[
                0] % mock_log_err.call_args.args[1:]
            self.assertIn("HTTP 404", err_msg)

    def test_download_file_raises_on_request_exception(self):
        mock_session = mock.MagicMock()
        mock_session.get.side_effect = requests.Timeout("timed out")

        with tempfile.TemporaryDirectory() as tmpdir:
            dest = Path(tmpdir) / "raw" / "timeout.zip"
            with self.assertRaises(RuntimeError):
                download.download_file(mock_session,
                                       "https://example.com/timeout.zip", dest)
            self.assertFalse(dest.exists())

    def test_download_file_raises_on_empty_body(self):
        mock_session = mock.MagicMock()
        mock_resp = mock.MagicMock()
        mock_resp.status_code = 200
        mock_resp.url = "https://example.com/empty.zip"
        mock_resp.content = b""
        mock_session.get.return_value = mock_resp

        with tempfile.TemporaryDirectory() as tmpdir:
            dest = Path(tmpdir) / "raw" / "empty.zip"
            with self.assertRaisesRegex(RuntimeError, "empty response"):
                download.download_file(mock_session,
                                       "https://example.com/empty.zip", dest)
            self.assertFalse(dest.exists())

    def test_stage_zip_archive_preserves_raw_rows_and_skips_macosx(self):
        csv_text = (
            "\ufeffGeo_code,Geo_label,Population,Year,Cohort,Eventname,"
            "Adjusted_Rate\n"
            '1001,COUNTY,"4,675",2019,StdPrice,stdprice_total,"11,377.40"\n'
            "1001,COUNTY,4675,2019,Payment,pmt_dme,218.83\n"
            "4617620,COUNTY,NaN,2019,StdPrice,stdprice_total,suppressed\n")
        zip_bytes = _build_zip_bytes({
            "__MACOSX/._county_stdprices_ffs.csv": b"\x00\x05\x16",
            "county_stdprices_ffs.csv": csv_text.encode("utf-8"),
        })
        with tempfile.TemporaryDirectory() as tmpdir:
            archive = Path(tmpdir) / "county_stdprices_ffs.csv.zip"
            archive.write_bytes(zip_bytes)
            staged_dir = Path(tmpdir) / "staged"
            staged = download.stage_archive(
                archive,
                kind="stdprices",
                is_state=False,
                staged_dir=staged_dir,
                order_index=2,
            )
            self.assertEqual(
                staged,
                [
                    staged_dir / "county_stdprices" /
                    "02_county_stdprices_ffs.csv"
                ],
            )
            with staged[0].open("r", encoding="utf-8", newline="") as handle:
                rows = list(csv.reader(handle))
            self.assertEqual(
                rows[0],
                [
                    "geo_code", "geo_label", "population", "year", "cohort",
                    "eventname", "adjusted_rate"
                ],
            )
            # Raw rows (including non-target pmt_dme, commas, NaN, suppressed,
            # and invalid county code) remain intact for stat_var_processor.
            self.assertEqual(len(rows), 4)
            self.assertEqual(rows[1][2], "4,675")
            self.assertEqual(rows[1][6], "11,377.40")
            self.assertEqual(rows[2][5], "pmt_dme")
            self.assertEqual(rows[3][0], "4617620")
            self.assertEqual(rows[3][6], "suppressed")

    def test_stage_xlsx_archive_handles_banner_note_sheet_and_float_ints(self):
        xlsx_bytes = _build_xlsx_bytes([
            (
                "Note about Measures",
                [[
                    "Values of -88888 indicate numbers were too small to "
                    "ensure statistical precision"
                ]],
            ),
            (
                "hsa_mortality_dead6599ffs_2016",
                [
                    ["Dartmouth Atlas HSA Mortality 2016"],
                    ["Year", "HSA #", "HSA Name", "Medicare Enrollees"],
                    ["2016.0", "1001.0", "AL- ALABASTER", "15,166"],
                    ["2016", "10073", "FL- MELBOURNE", "68397"],
                    ["2016", "1099", "AL- TINY", "-88888"],
                    ["2016", "99999", "US- UNITED STATES", "46608380"],
                    ["Source: Dartmouth Atlas", "", "", ""],
                ],
            ),
        ])
        with tempfile.TemporaryDirectory() as tmpdir:
            wb_path = Path(tmpdir) / "hsa_mortality_dead6599ffs_2016.xlsx"
            wb_path.write_bytes(xlsx_bytes)
            staged_dir = Path(tmpdir) / "staged"
            staged = download.stage_archive(
                wb_path,
                kind="hsa_mortality",
                is_state=False,
                staged_dir=staged_dir,
                order_index=1,
            )
            self.assertEqual(
                staged,
                [
                    staged_dir / "hsa_mortality" /
                    "01_hsa_mortality_dead6599ffs_2016.csv"
                ],
            )
            with staged[0].open("r", encoding="utf-8", newline="") as handle:
                rows = list(csv.reader(handle))
            self.assertEqual(
                rows,
                [
                    ["year", "hsa #", "hsa name", "medicare enrollees"],
                    ["2016", "1001", "AL- ALABASTER", "15,166"],
                    ["2016", "10073", "FL- MELBOURNE", "68397"],
                    ["2016", "1099", "AL- TINY", "-88888"],
                    ["2016", "99999", "US- UNITED STATES", "46608380"],
                ],
            )

    def test_stage_xlsx_stdprices_table_with_banner_rows(self):
        xlsx_bytes = _build_xlsx_bytes([
            (
                "Data_With_Banner",
                [
                    ["Dartmouth Atlas Medicare Reimbursements 2020"],
                    ["Note: Values of -88888 are suppressed."],
                    [
                        "Year",
                        "County #",
                        "Medicare Enrollees",
                        "Price-adjusted Total Medicare Reimbursements per "
                        "Enrollee (Parts A and B)",
                    ],
                    ["2020.0", "1001.0", "5,120", "$11,240.50"],
                ],
            ),
        ])
        with tempfile.TemporaryDirectory() as tmpdir:
            wb_path = Path(tmpdir) / "county_stdprices_ffs_2020.xlsx"
            wb_path.write_bytes(xlsx_bytes)
            staged_dir = Path(tmpdir) / "staged"
            staged = download.stage_archive(
                wb_path,
                kind="stdprices_table",
                is_state=False,
                staged_dir=staged_dir,
                order_index=3,
            )
            with staged[0].open("r", encoding="utf-8", newline="") as handle:
                rows = list(csv.reader(handle))
            self.assertEqual(
                rows,
                [
                    [
                        "year",
                        "county #",
                        "medicare enrollees",
                        download.STDPRICES_TABLE_PRICE_COL,
                    ],
                    ["2020", "1001", "5,120", "$11,240.50"],
                ],
            )

    def test_discover_source_archives_logs_status_and_fallback(self):
        mock_session = mock.MagicMock()
        reim_resp = mock.MagicMock()
        reim_resp.status_code = 200
        reim_resp.url = download.TOPIC_DISCOVERY_PAGES[0]
        reim_resp.text = (
            '<a href="https://data.dartmouthatlas.org/downloads/tables/'
            'county_stdprices_ffs_2020.csv.zip">County 2020</a>'
            '<a href="/downloads/tables/state_stdprices_ffs_2020.xlsx">'
            "State 2020 Relative</a>"
            '<a href="https://data.dartmouthatlas.org/downloads/tables/'
            'hrr_mortality_2019.csv.zip">HRR</a>')
        pc_resp = mock.MagicMock()
        pc_resp.status_code = 200
        pc_resp.url = download.TOPIC_DISCOVERY_PAGES[1]
        pc_resp.text = ""
        mort_resp = mock.MagicMock()
        mort_resp.status_code = 200
        mort_resp.url = "https://data.dartmouthatlas.org/mortality/index.html"
        mort_resp.text = (
            '<a href="/downloads/tables/hsa_mortality_2020.csv.zip">HSA 2020</a>'
            '<a href="https://data.dartmouthatlas.org/downloads/tables/'
            'state_mortality_2020.csv.zip">State 2020</a>')
        mock_session.get.side_effect = [reim_resp, pc_resp, mort_resp]

        with mock.patch.object(download.logging, "info") as mock_log_info:
            discovered = download.discover_source_archives(mock_session)
            logged = " ".join(
                call.args[0] %
                call.args[1:] if len(call.args) > 1 else str(call.args[0])
                for call in mock_log_info.call_args_list)
            self.assertIn("HTTP 200", logged)
            self.assertIn(
                "redirected to https://data.dartmouthatlas.org/mortality/index.html",
                logged)

        filenames = [str(s["filename"]) for s in discovered]
        self.assertIn("county_stdprices_ffs_2020.csv.zip", filenames)
        self.assertIn("state_stdprices_ffs_2020.xlsx", filenames)
        self.assertIn("hsa_mortality_2020.csv.zip", filenames)
        self.assertNotIn("hrr_mortality_2019.csv.zip", filenames)
        self.assertNotIn("state_mortality_2020.csv.zip", filenames)

        # Network errors fall back cleanly to baseline SOURCE_ARCHIVES.
        fail_session = mock.MagicMock()
        fail_session.get.side_effect = requests.Timeout("portal timeout")
        fallback = download.discover_source_archives(fail_session)
        self.assertEqual(len(fallback), len(download.SOURCE_ARCHIVES))

        # Unexpected non-request exceptions propagate instead of being swallowed.
        bug_session = mock.MagicMock()
        bug_session.get.side_effect = ValueError("unexpected bug")
        with self.assertRaisesRegex(ValueError, "unexpected bug"):
            download.discover_source_archives(bug_session)

    def test_stage_archive_raises_on_schema_drift(self):
        drifted_xlsx = _build_xlsx_bytes([
            (
                "Sheet1",
                [
                    ["Year", "County #", "Medicare Enrollees", "Renamed Price"],
                    ["2020", "01001", "5120", "11240.50"],
                ],
            ),
        ])
        drifted_hedis = _build_zip_bytes({
            "county_hedis.csv": (
                "Geo_code,Geo_Label,Population,Year,Race,Cohort,Eventname\n"
                "6083,COUNTY,3162,2019,Overall,Ambulatory care,ptbjune_amcare2\n"
            ).encode("utf-8"),
        })
        drifted_std = _build_zip_bytes({
            "county_std.csv":
                ("Geo_code,Population,Year,Eventname,Adjusted_Rate\n"
                 "1001,4675,2019,pmt_dme,218.83\n").encode("utf-8"),
        })
        with tempfile.TemporaryDirectory() as tmpdir:
            staged_dir = Path(tmpdir) / "staged"
            wb_path = Path(tmpdir) / "drifted.xlsx"
            wb_path.write_bytes(drifted_xlsx)
            with self.assertRaisesRegex(RuntimeError,
                                        "missing required columns"):
                download.stage_archive(
                    wb_path,
                    kind="stdprices_table",
                    is_state=False,
                    staged_dir=staged_dir,
                    order_index=1,
                )

            hedis_path = Path(tmpdir) / "drifted_hedis.csv.zip"
            hedis_path.write_bytes(drifted_hedis)
            with self.assertRaisesRegex(RuntimeError, "has_diabetic=False"):
                download.stage_archive(
                    hedis_path,
                    kind="hedis",
                    is_state=False,
                    staged_dir=staged_dir,
                    order_index=1,
                )

            std_path = Path(tmpdir) / "drifted_std.csv.zip"
            std_path.write_bytes(drifted_std)
            with self.assertRaisesRegex(RuntimeError,
                                        "has_stdprice_total_pop=False"):
                download.stage_archive(
                    std_path,
                    kind="stdprices",
                    is_state=False,
                    staged_dir=staged_dir,
                    order_index=1,
                )

    def test_classify_download_url_strict_host_validation(self):
        spec = download.classify_download_url(
            "http://DATA.DARTMOUTHATLAS.ORG/downloads/tables/"
            "hsa_mortality_2020.csv.zip")
        self.assertEqual(
            spec,
            {
                "filename": "hsa_mortality_2020.csv.zip",
                "url": "https://data.dartmouthatlas.org/downloads/tables/"
                       "hsa_mortality_2020.csv.zip",
                "kind": "hsa_mortality",
                "is_state": False,
            },
        )

        rejected_urls = (
            "http://data.dartmouthatlas.org.evil.com/downloads/tables/"
            "hsa_mortality_2020.csv.zip",
            "https://data.dartmouthatlas.org@evil.com/downloads/tables/"
            "hsa_mortality_2020.csv.zip",
            "https://evil.com/redirect?url=http://data.dartmouthatlas.org/"
            "downloads/tables/hsa_mortality_2020.csv.zip",
            "ftp://data.dartmouthatlas.org/downloads/tables/"
            "hsa_mortality_2020.csv.zip",
            "https://data.dartmouthatlas.org:8443/downloads/tables/"
            "hsa_mortality_2020.csv.zip",
            "https://data.dartmouthatlas.org/downloads/tables/"
            "hsa_mortality_2020.csv.zip?token=1",
            "http://[invalid/downloads/tables/hsa_mortality_2020.csv.zip",
        )
        for bad_url in rejected_urls:
            self.assertIsNone(download.classify_download_url(bad_url), bad_url)

    def test_run_download_and_stage_clears_stale_and_orders_chronologically(
            self):
        payloads = {
            "county_stdprices_2003_2010.csv.zip":
                _build_zip_bytes({
                    "c1.csv": (
                        "Geo_code,Population,Year,Eventname,Adjusted_Rate\n"
                        "1001,4000,2010,stdprice_total,9000\n").encode("utf-8"),
                }),
            "county_stdprices_ffs.csv.zip":
                _build_zip_bytes({
                    "c2.csv":
                        ("Geo_code,Population,Year,Eventname,Adjusted_Rate\n"
                         "1001,4675,2010,stdprice_total,10123.45\n"
                        ).encode("utf-8"),
                }),
            "state_stdprices_2003_2010.csv.zip":
                _build_zip_bytes({
                    "s1.csv":
                        ("Geo_code,Population,Year,Eventname,Adjusted_Rate\n"
                         "05,2200000,2010,stdprice_total,9000\n"
                        ).encode("utf-8"),
                }),
            "state_stdprices_ffs.csv.zip":
                _build_zip_bytes({
                    "s2.csv":
                        ("Geo_code,Population,Year,Eventname,Adjusted_Rate\n"
                         "05,2313885,2019,stdprice_total,9500.5\n"
                        ).encode("utf-8"),
                }),
            "county_hedis_6575ffs.csv.zip":
                _build_zip_bytes({
                    "ch.csv":
                        ("Geo_code,Population,Year,Race,Eventname\n"
                         "6083,3162,2019,Overall,ptbjune_amcare2\n"
                         "6083,450,2019,Black,diab_hgb\n").encode("utf-8"),
                }),
            "state_hedis_6575ffs.csv.zip":
                _build_zip_bytes({
                    "sh.csv":
                        ("Geo_code,Population,Year,Race,Eventname\n"
                         "05,1800000,2019,Overall,ptbjune_amcare2\n"
                         "05,120000,2019,Black,diab_hgb\n").encode("utf-8"),
                }),
            "hsa_mortality_dead6599ffs_2016.xlsx":
                _build_xlsx_bytes([
                    (
                        "Sheet1",
                        [
                            ["Year", "HSA #", "HSA Name", "Medicare Enrollees"],
                            ["2016", "1001", "AL- ALABASTER", "15,166"],
                        ],
                    ),
                ]),
            "hsa_mortality_dead6599ffs_2017.xlsx":
                _build_xlsx_bytes([
                    (
                        "Sheet1",
                        [
                            ["Year", "HSA #", "HSA Name", "Medicare Enrollees"],
                            ["2017", "1001", "AL- ALABASTER", "15,500"],
                        ],
                    ),
                ]),
        }

        def fake_download(_session, url, dest_path):
            fname = url.rsplit("/", 1)[-1]
            download.atomic_write_bytes(dest_path, payloads[fname])

        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = Path(tmpdir) / "input_files"
            stale = out_dir / "staged" / "county_stdprices" / "99_stale.csv"
            stale.parent.mkdir(parents=True, exist_ok=True)
            stale.write_text("stale\n", encoding="utf-8")

            with (
                    mock.patch.object(
                        download,
                        "discover_source_archives",
                        return_value=[
                            dict(s) for s in download.SOURCE_ARCHIVES
                        ],
                    ),
                    mock.patch.object(download,
                                      "download_file",
                                      side_effect=fake_download),
            ):
                staged = download.run_download_and_stage(out_dir)

            self.assertFalse(stale.exists())
            self.assertEqual(
                [p.name for p in staged["county_stdprices"]],
                [
                    "01_county_stdprices_2003_2010.csv",
                    "02_county_stdprices_ffs.csv",
                ],
            )
            self.assertEqual(
                [p.name for p in staged["hsa_mortality"]],
                [
                    "01_hsa_mortality_dead6599ffs_2016.csv",
                    "02_hsa_mortality_dead6599ffs_2017.csv",
                ],
            )

    def test_pvmaps_remap_manifest_and_test_data_fixtures(self):
        """Verifies PVMap/remap headers, manifest, and test_data fixtures without running SVP ([rule-svp-unit-tests])."""
        pkg_dir = Path(download.__file__).resolve().parent

        # 1. Every *_pvmap.csv must comment out its header line with '#'.
        pvmap_files = sorted(pkg_dir.glob("*_pvmap.csv"))
        self.assertGreaterEqual(len(pvmap_files), 8)
        for pv_file in pvmap_files:
            first_line = pv_file.read_text(encoding="utf-8").splitlines()[0]
            self.assertTrue(
                first_line.startswith("#"),
                f"PVMap header must start with '#': {pv_file.name}: {first_line}",
            )

        # 2. StatVar remap CSV header must be key,dcid ([rule-statvar-remap]).
        remap_lines = (pkg_dir / "dartmouth_statvar_remap.csv").read_text(
            encoding="utf-8").splitlines()
        self.assertEqual(remap_lines[0], "key,dcid")

        # 3. Metadata omits mapped_columns and enables observationAbout fanout + last aggregation.
        with (pkg_dir / "dartmouth_atlas_medicare_metadata.csv").open(
                "r", encoding="utf-8", newline="") as handle:
            meta = {r["parameter"]: r["value"] for r in csv.DictReader(handle)}
        self.assertNotIn("mapped_columns", meta)
        self.assertEqual(meta["header_rows"], "1")
        self.assertEqual(meta["mapped_rows"], "1")
        self.assertEqual(meta["aggregate_duplicate_svobs"], "last")
        self.assertIn("observationAbout", meta["multi_value_properties"])

        # 4. HSA place PVMap preserves multi-DCID fanouts and US ignore rows.
        hsa_pv_text = (pkg_dir / "dartmouth_hsa_places_pvmap.csv").read_text(
            encoding="utf-8")
        self.assertIn("dcid:geoId/1243975,dcid:geoId/1244075", hsa_pv_text)
        self.assertIn("dcid:geoId/4815160,dcid:geoId/4815172", hsa_pv_text)
        self.assertIn("99999,#IgnoreRow,True", hsa_pv_text)

        # 4b. stdprices annual table price regex requires at least one digit.
        std_pv_text = (pkg_dir / "dartmouth_stdprices_pvmap.csv").read_text(
            encoding="utf-8")
        regex_match = re.search(r"re\.match\('([^']+)', Data\)", std_pv_text)
        self.assertIsNotNone(regex_match)
        price_re = re.compile(regex_match.group(1))
        for valid_price in ("11240", "$11,240.50", " 12,000.00 ", "9500.5"):
            self.assertIsNotNone(price_re.match(valid_price), valid_price)
        for bad_price in ("", ",", ",,", "$,", ".", "suppressed", "-88888"):
            self.assertIsNone(price_re.match(bad_price), bad_price)

        # 5. manifest.json uses SVP-generated TMCF (no common_tmcf.tmcf) and valid scripts.
        manifest = json.loads(
            (pkg_dir / "manifest.json").read_text(encoding="utf-8"))
        spec = manifest["import_specifications"][0]
        self.assertEqual(
            spec["import_inputs"][0]["template_mcf"],
            "output_files/dartmouth_county_stdprices.tmcf",
        )
        self.assertNotIn("common_tmcf.tmcf", json.dumps(manifest))
        for script_cmd in spec["scripts"]:
            tokens = shlex.split(script_cmd)
            self.assertGreaterEqual(len(tokens), 1)
        for src_entry in spec["source_files"]:
            if "*" not in src_entry:
                self.assertTrue(
                    (pkg_dir / src_entry).exists(),
                    f"Missing source_file listed in manifest.json: {src_entry}",
                )

        # 6. test_data/ raw source fixtures cover all 4 place types & all 7 live StatVars.
        test_data_dir = pkg_dir / "test_data"
        fixture_prefixes = (
            "sample_county_stdprices",
            "sample_state_stdprices",
            "sample_county_hedis",
            "sample_hsa_mortality",
        )
        all_places: set[str] = set()
        all_statvars: set[str] = set()
        for prefix in fixture_prefixes:
            in_csv = test_data_dir / f"{prefix}_input.csv"
            out_csv = test_data_dir / f"{prefix}_output.csv"
            out_tmcf = test_data_dir / f"{prefix}_output.tmcf"
            self.assertTrue(in_csv.exists(), in_csv)
            self.assertTrue(out_csv.exists(), out_csv)
            self.assertTrue(out_tmcf.exists(), out_tmcf)
            self.assertLess(in_csv.stat().st_size, 100 * 1024)
            in_lines = in_csv.read_text(encoding="utf-8").splitlines()
            self.assertLess(len(in_lines), 100)
            with out_csv.open("r", encoding="utf-8", newline="") as handle:
                out_rows = list(csv.DictReader(handle))
            self.assertGreater(len(out_rows), 0)
            for row in out_rows:
                all_places.add(row["observationAbout"])
                all_statvars.add(row["variableMeasured"])
                self.assertEqual(row["observationPeriod"], "P1Y")

        # All 4 place types: country/USA, 2-digit states, 5-digit counties, 7-digit HSAs.
        self.assertIn("dcid:country/USA", all_places)
        self.assertTrue(
            any(
                p.startswith("dcid:geoId/") and len(p) == 13
                for p in all_places),
            f"Missing 2-digit state place in fixtures: {all_places}",
        )
        self.assertTrue(
            any(
                p.startswith("dcid:geoId/") and len(p) == 16
                for p in all_places),
            f"Missing 5-digit county place in fixtures: {all_places}",
        )
        self.assertTrue(
            any(
                p.startswith("dcid:geoId/") and len(p) == 18
                for p in all_places),
            f"Missing 7-digit HSA place in fixtures: {all_places}",
        )
        # Multi-DCID HSA fanout verified in expected output.
        self.assertIn("dcid:geoId/1243975", all_places)
        self.assertIn("dcid:geoId/1244075", all_places)

        expected_live_statvars = {
            "dcid:Count_MedicareEnrollee",
            "dcid:dc/rn90czcrqcv06",
            "dcid:Count_MedicareEnrollee_MedicareB",
            "dcid:Count_MedicareEnrollee_MedicareB_Black",
            "dcid:Count_MedicareEnrollee_MedicareB_NonBlack",
            "dcid:Count_MedicareEnrollee_ConditionDiabetic_Black",
            "dcid:Count_MedicareEnrollee_ConditionDiabetic_NonBlack",
        }
        self.assertEqual(all_statvars, expected_live_statvars)


class ReconcileHistoricalTest(unittest.TestCase):
    """Tests post-SVP historical baseline staging, pruning, and deduplication."""

    def test_copy_historical_files_from_gcs(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = Path(tmpdir) / "output_files"
            with mock.patch.object(reconcile_historical.file_util,
                                   "file_copy") as mock_copy:
                # Empty historical_gcs_dir is a no-op.
                self.assertEqual(
                    reconcile_historical.copy_historical_files_from_gcs(
                        "", out_dir), [])
                mock_copy.assert_not_called()
                self.assertFalse((out_dir / "common_tmcf.tmcf").exists())

                gcs_dir = ("gs://unresolved_mcf/dartmouth_atlas_medicare/"
                           "historical/")
                copied = reconcile_historical.copy_historical_files_from_gcs(
                    gcs_dir, out_dir)
                self.assertEqual(copied, [
                    out_dir / fname
                    for fname in reconcile_historical.HISTORICAL_CSVS
                ])
                # Never creates a hand-written common_tmcf.tmcf.
                self.assertFalse((out_dir / "common_tmcf.tmcf").exists())
                expected_calls = [
                    mock.call(
                        "gs://unresolved_mcf/dartmouth_atlas_medicare/"
                        f"historical/{fname}",
                        str(out_dir / fname),
                    ) for fname in reconcile_historical.HISTORICAL_CSVS
                ]
                mock_copy.assert_has_calls(expected_calls)

            # Local self-copy skips file_copy cleanly.
            local_hist = out_dir / reconcile_historical.HISTORICAL_CSVS[0]
            local_hist.write_text(
                "observationDate,observationAbout,variableMeasured,value,"
                "observationPeriod\n",
                encoding="utf-8",
            )
            with mock.patch.object(reconcile_historical.file_util,
                                   "file_copy") as mock_copy:
                copied_self = reconcile_historical.copy_historical_files_from_gcs(
                    str(out_dir), out_dir)
                self.assertEqual(copied_self, [local_hist])
                mock_copy.assert_not_called()

            # GCS copy errors propagate cleanly.
            with (
                    mock.patch.object(
                        reconcile_historical.file_util,
                        "file_copy",
                        side_effect=RuntimeError("GCS copy failed"),
                    ),
                    self.assertRaisesRegex(RuntimeError, "GCS copy failed"),
            ):
                reconcile_historical.copy_historical_files_from_gcs(
                    "gs://unresolved_mcf/dartmouth_atlas_medicare/historical",
                    out_dir,
                )

    def test_reconcile_prunes_and_deduplicates_across_historical_and_svp_csvs(
            self):
        with tempfile.TemporaryDirectory() as tmpdir:
            hist_dir = Path(tmpdir) / "historical_src"
            hist_dir.mkdir()
            out_dir = Path(tmpdir) / "output_files"
            out_dir.mkdir()

            hist_src = hist_dir / reconcile_historical.HISTORICAL_CSVS[0]
            hist_src.write_text(
                "observationDate,observationAbout,variableMeasured,value,"
                "observationPeriod\n"
                # Corrupted < $1,000 CNS TFRecord sub-slice: must be pruned.
                "2016,dcid:geoId/01001,dcid:dc/rn90czcrqcv06,218.5,P1Y\n"
                # 2003-2009 20%-sample county overlapped by live: pruned.
                "2005,dcid:geoId/01001,dcid:Count_MedicareEnrollee,935,P1Y\n"
                # Retired county absent from live ZIPs: preserved!
                "2008,dcid:geoId/02201,dcid:Count_MedicareEnrollee,520,P1Y\n"
                # 7-digit HSA city in 2005: preserved!
                "2005,dcid:geoId/0100820,dcid:Count_MedicareEnrollee,10385,P1Y\n"
                # 2010 100%-scale county: preserved and deduplicated from live!
                "2010,dcid:geoId/01001,dcid:Count_MedicareEnrollee,4700,P1Y\n",
                encoding="utf-8",
            )

            # County SVP CSV has 2005 (supersedes historical), 2010 (dup of
            # historical), 2016 reim (replaces pruned < $1,000), and 2019 USA
            # (overlapped by state SVP CSV which must win).
            (out_dir / "dartmouth_county_stdprices.csv").write_text(
                "observationDate,observationAbout,variableMeasured,value,"
                "observationPeriod\n"
                "2005,dcid:geoId/01001,dcid:Count_MedicareEnrollee,4675,P1Y\n"
                "2010,dcid:geoId/01001,dcid:Count_MedicareEnrollee,4701,P1Y\n"
                "2016,dcid:geoId/01001,dcid:dc/rn90czcrqcv06,10450,P1Y\n"
                "2019,dcid:country/USA,dcid:Count_MedicareEnrollee,26700000,P1Y\n",
                encoding="utf-8",
            )
            (out_dir / "dartmouth_state_stdprices.csv").write_text(
                "observationDate,observationAbout,variableMeasured,value,"
                "observationPeriod\n"
                "2019,dcid:country/USA,dcid:Count_MedicareEnrollee,26707061,P1Y\n"
                "2019,dcid:geoId/06,dcid:Count_MedicareEnrollee,2313885,P1Y\n",
                encoding="utf-8",
            )

            reconcile_historical.reconcile_outputs(
                output_dir=out_dir,
                historical_gcs_dir=str(hist_dir),
            )

            all_rows: dict[tuple[str, str, str], str] = {}
            total_row_count = 0
            for fname in (
                    reconcile_historical.HISTORICAL_CSVS[0],
                    "dartmouth_state_stdprices.csv",
                    "dartmouth_county_stdprices.csv",
            ):
                with (out_dir / fname).open("r", encoding="utf-8",
                                            newline="") as handle:
                    for row in csv.DictReader(handle):
                        key = (
                            row["observationDate"],
                            row["observationAbout"],
                            row["variableMeasured"],
                        )
                        self.assertNotIn(
                            key, all_rows,
                            f"Duplicate key across outputs: {key}")
                        all_rows[key] = row["value"]
                        total_row_count += 1

            self.assertEqual(total_row_count, 7)
            # Pruned historical rows replaced by live unified counts & Total reim.
            self.assertEqual(
                all_rows[("2005", "dcid:geoId/01001",
                          "dcid:Count_MedicareEnrollee")],
                "4675",
            )
            self.assertEqual(
                all_rows[("2016", "dcid:geoId/01001", "dcid:dc/rn90czcrqcv06")],
                "10450",
            )
            # Retained historical 2010 county, retired county, and 7-digit HSA preserved.
            self.assertEqual(
                all_rows[("2010", "dcid:geoId/01001",
                          "dcid:Count_MedicareEnrollee")],
                "4700",
            )
            self.assertEqual(
                all_rows[("2008", "dcid:geoId/02201",
                          "dcid:Count_MedicareEnrollee")],
                "520",
            )
            self.assertEqual(
                all_rows[("2005", "dcid:geoId/0100820",
                          "dcid:Count_MedicareEnrollee")],
                "10385",
            )
            # State SVP CSV wins over county SVP CSV for country/USA.
            self.assertEqual(
                all_rows[("2019", "dcid:country/USA",
                          "dcid:Count_MedicareEnrollee")],
                "26707061",
            )
            self.assertEqual(
                all_rows[("2019", "dcid:geoId/06",
                          "dcid:Count_MedicareEnrollee")],
                "2313885",
            )

    def test_reconcile_raises_when_no_svp_outputs_exist(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            with self.assertRaisesRegex(RuntimeError,
                                        "No stat_var_processor output CSVs"):
                reconcile_historical.reconcile_outputs(
                    output_dir=Path(tmpdir),
                    historical_gcs_dir="",
                )


class ConsolidateHistoricalTest(unittest.TestCase):
    """Tests legacy CNS MCF consolidation in consolidate_historical.py."""

    def _write_subtable_mcf(self, root: Path, subtable: str,
                            content: str) -> None:
        sub_dir = root / subtable
        sub_dir.mkdir(parents=True, exist_ok=True)
        (sub_dir / "nodes.mcf-00000-of-00001").write_text(content,
                                                          encoding="utf-8")

    def test_consolidate_baseline_all_10_statvars_and_dedup(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cns_root = Path(tmpdir) / "stat_pop"
            out_dir = Path(tmpdir) / "historical"

            self._write_subtable_mcf(
                cns_root,
                "dartmouth_reim_count",
                ("Node: E:Obs0\n"
                 "typeOf: dcs:StatVarObservation\n"
                 'observationDate: "2016"\n'
                 "observationAbout: dcid:geoId/01001\n"
                 "variableMeasured: dcid:Count_MedicareEnrollee\n"
                 "value: 4100\n"
                 'observationPeriod: "P1Y"\n\n'
                 "Node: E:Obs1\n"
                 "typeOf: dcs:StatVarObservation\n"
                 'observationDate: "2008"\n'
                 "observationAbout: dcid:geoId/02201\n"
                 "variableMeasured: dcid:Count_MedicareEnrollee\n"
                 "value: 520\n"
                 'observationPeriod: "P1Y"\n\n'
                 "Node: E:ObsBadNaN\n"
                 "typeOf: dcs:StatVarObservation\n"
                 'observationDate: "2016"\n'
                 "observationAbout: dcid:geoId/4617620\n"
                 "variableMeasured: dcid:Count_MedicareEnrollee\n"
                 "value: NaN\n"
                 'observationPeriod: "P1Y"\n\n'
                 "Node: E:ObsLegacyBogus99999\n"
                 "typeOf: dcs:StatVarObservation\n"
                 'observationDate: "2010"\n'
                 "observationAbout: dcid:geoId/99999\n"
                 "variableMeasured: dcid:Count_MedicareEnrollee\n"
                 "value: 25450227\n"
                 'observationPeriod: "P1Y"\n\n'
                 "Node: E:ObsLegacyBogus999999\n"
                 "typeOf: dcs:StatVarObservation\n"
                 'observationDate: "2011"\n'
                 "observationAbout: dcid:geoId/999999\n"
                 "variableMeasured: dcid:Count_MedicareEnrollee_MedicareA\n"
                 "value: 28423229\n"
                 'observationPeriod: "P1Y"\n\n'
                 "Node: E:ObsLegacyBogus99003\n"
                 "typeOf: dcs:StatVarObservation\n"
                 'observationDate: "2009"\n'
                 "observationAbout: dcid:geoId/99003\n"
                 "variableMeasured: dcid:Count_MedicareEnrollee\n"
                 "value: 835\n"
                 'observationPeriod: "P1Y"\n\n'
                 "Node: E:ObsLegacyBogus33929\n"
                 "typeOf: dcs:StatVarObservation\n"
                 'observationDate: "2010"\n'
                 "observationAbout: dcid:geoId/33929\n"
                 "variableMeasured: dcid:Count_MedicareEnrollee\n"
                 "value: 79\n"
                 'observationPeriod: "P1Y"\n'),
            )
            # dartmouth_reim has multiple collapsed slices (DME vs Total);
            # consolidation must pick the largest value (Total).
            self._write_subtable_mcf(
                cns_root,
                "dartmouth_reim",
                ("Node: E:ReimDme\n"
                 "typeOf: dcs:StatVarObservation\n"
                 'observationDate: "2016"\n'
                 "observationAbout: dcid:geoId/01001\n"
                 "variableMeasured: dcid:dc/rn90czcrqcv06\n"
                 'value: " 218.50 "\n'
                 'observationPeriod: "P1Y"\n\n'
                 "Node: E:ReimTotal\n"
                 "typeOf: dcs:StatVarObservation\n"
                 'observationDate: "2016"\n'
                 "observationAbout: dcid:geoId/01001\n"
                 "variableMeasured: dcid:dc/rn90czcrqcv06\n"
                 'value: " 10,450.25 "\n'
                 'observationPeriod: "P1Y"\n'),
            )
            self._write_subtable_mcf(
                cns_root,
                "dartmouth_num_overall",
                ("Node: E:PartA\n"
                 "typeOf: dcs:StatVarObservation\n"
                 'observationDate: "2014"\n'
                 "observationAbout: dcid:geoId/06083\n"
                 "variableMeasured: dcid:Count_MedicareEnrollee_MedicareA\n"
                 "value: 3500\n"
                 'observationPeriod: "P1Y"\n\n'
                 "Node: E:PartB\n"
                 "typeOf: dcs:StatVarObservation\n"
                 'observationDate: "2007"\n'
                 "observationAbout: dcid:geoId/06083\n"
                 "variableMeasured: dcid:Count_MedicareEnrollee_MedicareB\n"
                 "value: 3000\n"
                 'observationPeriod: "P1Y"\n'),
            )
            self._write_subtable_mcf(
                cns_root,
                "dartmouth_num_enrollees",
                ("Node: E:PartABlack\n"
                 "typeOf: dcs:StatVarObservation\n"
                 'observationDate: "2014"\n'
                 "observationAbout: dcid:geoId/06083\n"
                 "variableMeasured: "
                 "dcid:Count_MedicareEnrollee_MedicareA_Black\n"
                 "value: 130\n"
                 'observationPeriod: "P1Y"\n\n'
                 "Node: E:PartANonBlack\n"
                 "typeOf: dcs:StatVarObservation\n"
                 'observationDate: "2014"\n'
                 "observationAbout: dcid:geoId/06083\n"
                 "variableMeasured: "
                 "dcid:Count_MedicareEnrollee_MedicareA_NonBlack\n"
                 "value: 3370\n"
                 'observationPeriod: "P1Y"\n\n'
                 "Node: E:PartBBlack\n"
                 "typeOf: dcs:StatVarObservation\n"
                 'observationDate: "2007"\n'
                 "observationAbout: dcid:geoId/06083\n"
                 "variableMeasured: "
                 "dcid:Count_MedicareEnrollee_MedicareB_Black\n"
                 "value: 110\n"
                 'observationPeriod: "P1Y"\n\n'
                 "Node: E:PartBNonBlack\n"
                 "typeOf: dcs:StatVarObservation\n"
                 'observationDate: "2007"\n'
                 "observationAbout: dcid:geoId/06083\n"
                 "variableMeasured: "
                 "dcid:Count_MedicareEnrollee_MedicareB_NonBlack\n"
                 "value: 2890\n"
                 'observationPeriod: "P1Y"\n'),
            )
            self._write_subtable_mcf(
                cns_root,
                "dartmouth_num_diabetics",
                ("Node: E:DiabBlack\n"
                 "typeOf: dcs:StatVarObservation\n"
                 'observationDate: "2007"\n'
                 "observationAbout: dcid:geoId/06083\n"
                 "variableMeasured: "
                 "dcid:Count_MedicareEnrollee_ConditionDiabetic_Black\n"
                 "value: 45\n"
                 'observationPeriod: "P1Y"\n\n'
                 "Node: E:DiabNonBlack\n"
                 "typeOf: dcs:StatVarObservation\n"
                 'observationDate: "2007"\n'
                 "observationAbout: dcid:geoId/06083\n"
                 "variableMeasured: "
                 "dcid:Count_MedicareEnrollee_ConditionDiabetic_NonBlack\n"
                 "value: 410\n"
                 'observationPeriod: "P1Y"\n'),
            )
            # dartmouth_mortality_count adds 1999 HRR/HSA city AND attempts to
            # overwrite 2016 geoId/01001 (which dartmouth_reim_count wins).
            self._write_subtable_mcf(
                cns_root,
                "dartmouth_mortality_count",
                ("Node: E:City1999\n"
                 "typeOf: dcs:StatVarObservation\n"
                 'observationDate: "1999"\n'
                 "observationAbout: dcid:geoId/0203000\n"
                 "variableMeasured: dcid:Count_MedicareEnrollee\n"
                 "value: 15200\n"
                 'observationPeriod: "P1Y"\n\n'
                 "Node: E:OverlapIgnored\n"
                 "typeOf: dcs:StatVarObservation\n"
                 'observationDate: "2016"\n'
                 "observationAbout: dcid:geoId/01001\n"
                 "variableMeasured: dcid:Count_MedicareEnrollee\n"
                 "value: 99999\n"
                 'observationPeriod: "P1Y"\n'),
            )

            csv_path, tmcf_path, mcf_path = (
                consolidate_historical.consolidate_baseline(
                    source_dir=str(cns_root),
                    output_dir=out_dir,
                ))

            with csv_path.open("r", encoding="utf-8") as handle:
                rows = list(csv.reader(handle))
            self.assertEqual(rows[0], consolidate_historical.OUTPUT_COLUMNS)
            by_key = {(r[0], r[1], r[2]): (r[3], r[4]) for r in rows[1:]}
            self.assertEqual(len(by_key), 12)
            # Total reimbursement selected over DME slice.
            self.assertEqual(
                by_key[("2016", "dcid:geoId/01001", "dcid:dc/rn90czcrqcv06")],
                ("10450.25", "P1Y"),
            )
            # dartmouth_reim_count takes precedence over mortality overlap.
            self.assertEqual(
                by_key[("2016", "dcid:geoId/01001",
                        "dcid:Count_MedicareEnrollee")],
                ("4100", "P1Y"),
            )
            # 1999 HRR/HSA City and retired Alaska FIPS preserved.
            self.assertEqual(
                by_key[("1999", "dcid:geoId/0203000",
                        "dcid:Count_MedicareEnrollee")],
                ("15200", "P1Y"),
            )
            self.assertEqual(
                by_key[("2008", "dcid:geoId/02201",
                        "dcid:Count_MedicareEnrollee")],
                ("520", "P1Y"),
            )
            # All 10 production StatVars present.
            unique_svs = {r[2].removeprefix("dcid:") for r in rows[1:]}
            self.assertEqual(unique_svs,
                             consolidate_historical.ALLOWED_STAT_VARS)
            self.assertEqual(
                tmcf_path.read_text(encoding="utf-8"),
                consolidate_historical.COMMON_TMCF_CONTENT,
            )
            csv_text = csv_path.read_text(encoding="utf-8")
            mcf_text = mcf_path.read_text(encoding="utf-8")
            self.assertIn("variableMeasured: dcid:dc/rn90czcrqcv06", mcf_text)
            self.assertIn("value: 10450.25", mcf_text)
            self.assertIn("observationDate: 2016\n", mcf_text)
            self.assertNotIn('observationDate: "2016"', mcf_text)
            for bad_place in ("geoId/99999", "geoId/999999", "geoId/99003",
                              "geoId/33929"):
                self.assertNotIn(f"dcid:{bad_place},", csv_text)
                self.assertIn(f"observationAbout: dcid:{bad_place}\n", mcf_text)

    def test_is_valid_historical_place(self):
        for valid in (
                "country/USA",
                "geoId/01",
                "geoId/56",
                "geoId/72",
                "geoId/01001",
                "geoId/02201",
                "geoId/24510",
                "geoId/48507",
                "geoId/51840",
                "geoId/0203000",
                "geoId/4617620",
        ):
            self.assertTrue(
                consolidate_historical.is_valid_historical_place(valid), valid)
        for invalid in (
                "",
                "USA",
                "geoId/",
                "geoId/03",
                "geoId/07",
                "geoId/99",
                "geoId/01000",
                "geoId/31728",
                "geoId/31745",
                "geoId/33929",
                "geoId/99003",
                "geoId/99999",
                "geoId/999999",
                "geoId/0100000",
        ):
            self.assertFalse(
                consolidate_historical.is_valid_historical_place(invalid),
                invalid)

    def test_consolidate_baseline_excludes_sub_1000_reim_and_applies_reim_csv(
            self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cns_root = Path(tmpdir) / "stat_pop"
            out_dir = Path(tmpdir) / "historical"
            for tbl in consolidate_historical.ACTIVE_SUBTABLES:
                val = "218.5" if tbl == "dartmouth_reim" else "4100"
                sv = ("dc/rn90czcrqcv06"
                      if tbl == "dartmouth_reim" else "Count_MedicareEnrollee")
                self._write_subtable_mcf(
                    cns_root,
                    tbl,
                    ("Node: E:Obs0\n"
                     "typeOf: dcs:StatVarObservation\n"
                     'observationDate: "2016"\n'
                     "observationAbout: dcid:geoId/01001\n"
                     f"variableMeasured: dcid:{sv}\n"
                     f"value: {val}\n"
                     'observationPeriod: "P1Y"\n'),
                )

            csv_no_override, _, mcf_no_override = (
                consolidate_historical.consolidate_baseline(
                    source_dir=str(cns_root),
                    output_dir=out_dir,
                ))
            self.assertNotIn(
                "dcid:dc/rn90czcrqcv06",
                csv_no_override.read_text(encoding="utf-8"),
            )
            self.assertIn(
                "variableMeasured: dcid:dc/rn90czcrqcv06\nvalue: 218.5",
                mcf_no_override.read_text(encoding="utf-8"),
            )

            reim_csv = Path(tmpdir) / "dartmouth_reim.csv"
            reim_csv.write_text(
                "year,geoId,hasMedicareReimbursementFor,adjustmentType,value\n"
                "2016,geoId/01001,TotalMedicareReimbursement,"
                "ageSexRace,11111\n"
                "2016,geoId/01001,TotalMedicareReimbursement,"
                "priceAgeSexRace,10321.50\n"
                "2015,1001,TotalMedicareReimbursement,"
                "priceAgeSexRace,9800\n"
                "2016,06,TotalMedicareReimbursement,"
                "priceAgeSexRace,9500.25\n"
                "2016,99,TotalMedicareReimbursement,"
                "priceAgeSexRace,10100\n"
                "2016,06001,,,500\n",
                encoding="utf-8",
            )
            csv_path, _, mcf_path = consolidate_historical.consolidate_baseline(
                source_dir=str(cns_root),
                output_dir=out_dir,
                reim_csv=str(reim_csv),
            )
            with csv_path.open("r", encoding="utf-8") as handle:
                rows = list(csv.reader(handle))
            by_key = {(r[0], r[1], r[2]): r[3] for r in rows[1:]}
            self.assertEqual(
                by_key[("2016", "dcid:geoId/01001", "dcid:dc/rn90czcrqcv06")],
                "10321.5",
            )
            self.assertEqual(
                by_key[("2015", "dcid:geoId/01001", "dcid:dc/rn90czcrqcv06")],
                "9800",
            )
            self.assertEqual(
                by_key[("2016", "dcid:geoId/06", "dcid:dc/rn90czcrqcv06")],
                "9500.25",
            )
            self.assertEqual(
                by_key[("2016", "dcid:country/USA", "dcid:dc/rn90czcrqcv06")],
                "10100",
            )
            self.assertNotIn(
                ("2016", "dcid:geoId/06001", "dcid:dc/rn90czcrqcv06"), by_key)
            self.assertNotIn("9500.25", mcf_path.read_text(encoding="utf-8"))

    def _encode_varint(self, val: int) -> bytes:
        out = bytearray()
        while True:
            to_write = val & 0x7F
            val >>= 7
            if val:
                out.append(to_write | 0x80)
            else:
                out.append(to_write)
                return bytes(out)

    def _encode_len_field(self, field_num: int, payload: bytes) -> bytes:
        tag = (field_num << 3) | 2
        return (self._encode_varint(tag) + self._encode_varint(len(payload)) +
                payload)

    def _encode_double_field(self, field_num: int, val: float) -> bytes:
        tag = (field_num << 3) | 1
        return self._encode_varint(tag) + struct.pack("<d", val)

    def _encode_extra_pvs(self, pvs: dict[str, str]) -> bytes:
        entries = bytearray()
        for k, v in pvs.items():
            typed_val = self._encode_len_field(2, v.encode("utf-8"))
            vals_msg = self._encode_len_field(2, typed_val)
            entry = (self._encode_len_field(1, k.encode("utf-8")) +
                     self._encode_len_field(2, vals_msg))
            entries.extend(self._encode_len_field(1, entry))
        return bytes(entries)

    def _build_tfrecord_gz(self, records: list[bytes]) -> bytes:
        raw = io.BytesIO()
        for rec in records:
            raw.write(struct.pack("<QI", len(rec), 0))
            raw.write(rec)
            raw.write(struct.pack("<I", 0))
        gz_buf = io.BytesIO()
        with gzip.GzipFile(fileobj=gz_buf, mode="wb") as gz:
            gz.write(raw.getvalue())
        return gz_buf.getvalue()

    def test_consolidate_tfrecord_gzip_with_schema_only_nodes_mcf(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cns_root = Path(tmpdir) / "stat_pop"
            out_dir = Path(tmpdir) / "historical"

            for idx, tbl in enumerate(consolidate_historical.ACTIVE_SUBTABLES):
                sub_dir = cns_root / tbl
                sub_dir.mkdir(parents=True, exist_ok=True)
                (sub_dir / "nodes.mcf").write_text(
                    "Node: dcid:Count_MedicareEnrollee\n"
                    "typeOf: dcs:StatisticalVariable\n",
                    encoding="utf-8",
                )
                if tbl == "dartmouth_reim":
                    key_msg = (self._encode_len_field(1, b"geoId/01001") +
                               self._encode_len_field(2, b"dc/rn90czcrqcv06") +
                               self._encode_len_field(4, b"P1Y"))
                    obs_asr = (self._encode_len_field(1, b"2016") +
                               self._encode_double_field(2, 11500.0) +
                               self._encode_len_field(
                                   4,
                                   self._encode_extra_pvs({
                                       "adjustmentType":
                                           "ageSexRace",
                                       "hasMedicareReimbursementFor":
                                           "TotalMedicareReimbursement",
                                   }),
                               ))
                    obs_pasr = (self._encode_len_field(1, b"2016") +
                                self._encode_double_field(2, 10450.25) +
                                self._encode_len_field(
                                    4,
                                    self._encode_extra_pvs({
                                        "adjustmentType":
                                            "priceAgeSexRace",
                                        "hasMedicareReimbursementFor":
                                            "TotalMedicareReimbursement",
                                    }),
                                ))
                    series = (self._encode_len_field(1, key_msg) +
                              self._encode_len_field(2, obs_asr) +
                              self._encode_len_field(2, obs_pasr))
                else:
                    key_msg = (
                        self._encode_len_field(
                            1, f"geoId/0100{idx + 1}".encode()) +
                        self._encode_len_field(2, b"Count_MedicareEnrollee") +
                        self._encode_len_field(4, b"P1Y"))
                    obs_good = (self._encode_len_field(1, b"2015") +
                                self._encode_double_field(2, 3000.0 + idx))
                    obs_nan = (self._encode_len_field(1, b"2016") +
                               self._encode_double_field(2, float("nan")))
                    series = (self._encode_len_field(1, key_msg) +
                              self._encode_len_field(2, obs_good) +
                              self._encode_len_field(2, obs_nan))

                opt_graph = self._encode_len_field(1, series)
                (sub_dir / "graph.tfrecord-00000-of-00001.gz").write_bytes(
                    self._build_tfrecord_gz([opt_graph]))

            csv_path, _, _ = consolidate_historical.consolidate_baseline(
                source_dir=str(cns_root),
                output_dir=out_dir,
            )
            with csv_path.open("r", encoding="utf-8") as handle:
                rows = list(csv.reader(handle))
            by_key = {(r[0], r[1], r[2]): r[3] for r in rows[1:]}
            self.assertEqual(len(by_key), 6)
            self.assertEqual(
                by_key[("2016", "dcid:geoId/01001", "dcid:dc/rn90czcrqcv06")],
                "10450.25",
            )
            self.assertEqual(
                by_key[("2015", "dcid:geoId/01001",
                        "dcid:Count_MedicareEnrollee")],
                "3000",
            )

    def test_consolidate_baseline_raises_on_missing_subtable(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cns_root = Path(tmpdir) / "stat_pop"
            out_dir = Path(tmpdir) / "historical"
            self._write_subtable_mcf(
                cns_root,
                "dartmouth_reim_count",
                "Node: E:Obs0\ntypeOf: dcs:StatVarObservation\n",
            )
            with self.assertRaisesRegex(RuntimeError,
                                        "Missing required legacy"):
                consolidate_historical.consolidate_baseline(
                    source_dir=str(cns_root),
                    output_dir=out_dir,
                )


if __name__ == "__main__":
    unittest.main()
