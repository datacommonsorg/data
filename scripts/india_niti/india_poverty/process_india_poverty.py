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
"""Deterministic processor for IndiaPoverty (Planning Commission & NITI Aayog MPI).

Generates clean Table 1, Table 2, and Table 3 CSVs for IndiaPoverty:
  - Table 1 (1974-1994 Planning Commission Lakdawala URP): sets
    measurementMethod = dcid:PlanningCommission_Lakdawala.
  - Table 2 (2005 Planning Commission Lakdawala URP): remaps legacy
    wikidataId/Q1180 -> wikidataId/Q66278313 and sets
    measurementMethod = dcid:PlanningCommission_Lakdawala.
  - Table 3 (2015-16 revised & 2019-21 NFHS-5 actuals from NITI Aayog July 2023
    Progress Review PDF, report pages 36-37 / PDF pages 64-65): extracts all 37
    regions (28 States, 8 Union Territories including split Ladakh and merged
    Dadra & Nagar Haveli and Daman & Diu, plus All-India), sets
    observationDate = "2016" and "2021", maps to canonical Data Commons DCIDs,
    and sets measurementMethod = dcid:NITI_NationalMPI.
"""

from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass
import logging
import os
import re
import subprocess
import tempfile
from typing import Dict, List, Optional, Tuple

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

MPI_2023_PDF_URL = ("https://www.niti.gov.in/sites/default/files/2023-08/"
                    "India-National-Multidimentional-Poverty-Index-2023.pdf")
MPI_2023_PDF_FILENAME = "India-National-Multidimentional-Poverty-Index-2023.pdf"
PDFTOTEXT_TIMEOUT_SECS = 60

CSV_HEADER = [
    "observationAbout",
    "observationDate",
    "value",
    "variableMeasured",
    "unit",
    "scalingFactor",
    "measurementMethod",
]

METHOD_LAKDAWALA = "dcid:PlanningCommission_Lakdawala"
METHOD_NITI_MPI = "dcid:NITI_NationalMPI"
MPI_STATVAR = (
    "dcid:Count_Person_BelowPovertyLevelInThePast12Months_AsFractionOf_Count_Person"
)

PLACE_DCID_FIXES = {
    "wikidataId/Q1180": "wikidataId/Q66278313",
}

REGION_TO_DCID: Dict[str, str] = {
    "Andhra Pradesh": "wikidataId/Q1159",
    "Arunachal Pradesh": "wikidataId/Q1162",
    "Assam": "wikidataId/Q1164",
    "Bihar": "wikidataId/Q1165",
    "Chhattisgarh": "wikidataId/Q1168",
    "Goa": "wikidataId/Q1171",
    "Gujarat": "wikidataId/Q1061",
    "Haryana": "wikidataId/Q1174",
    "Himachal Pradesh": "wikidataId/Q1177",
    "Jharkhand": "wikidataId/Q1184",
    "Karnataka": "wikidataId/Q1185",
    "Kerala": "wikidataId/Q1186",
    "Madhya Pradesh": "wikidataId/Q1188",
    "Maharashtra": "wikidataId/Q1191",
    "Manipur": "wikidataId/Q1193",
    "Meghalaya": "wikidataId/Q1195",
    "Mizoram": "wikidataId/Q1502",
    "Nagaland": "wikidataId/Q1599",
    "Odisha": "wikidataId/Q22048",
    "Punjab": "wikidataId/Q22424",
    "Rajasthan": "wikidataId/Q1437",
    "Sikkim": "wikidataId/Q1505",
    "Tamil Nadu": "wikidataId/Q1445",
    "Telangana": "wikidataId/Q677037",
    "Tripura": "wikidataId/Q1363",
    "Uttar Pradesh": "wikidataId/Q1498",
    "Uttarakhand": "wikidataId/Q1499",
    "West Bengal": "wikidataId/Q1356",
    "Andaman & Nicobar Islands": "wikidataId/Q40888",
    "Chandigarh": "wikidataId/Q43433",
    "Dadra & Nagar Haveli and Daman & Diu": "wikidataId/Q77997266",
    "Dadra & Nagar Haveli & Daman & Diu": "wikidataId/Q77997266",
    "Delhi": "wikidataId/Q1353",
    "Jammu & Kashmir": "wikidataId/Q66278313",
    "Ladakh": "wikidataId/Q200667",
    "Lakshadweep": "wikidataId/Q26927",
    "Puducherry": "wikidataId/Q66743",
    "India": "country/IND",
}


@dataclass(frozen=True)
class MpiRow:
    region: str
    dcid: str
    nfhs4_2016: str
    nfhs5_2021: str


def _create_http_session() -> requests.Session:
    """Builds a requests Session with bounded retries for transient errors."""
    session = requests.Session()
    retry = Retry(
        total=3,
        backoff_factor=1.0,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset(["GET", "HEAD"]),
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def _atomic_write_bytes(dest_path: str, payload: bytes) -> None:
    dest_dir = os.path.dirname(os.path.abspath(dest_path))
    os.makedirs(dest_dir, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=dest_dir,
                                    prefix=".tmp_",
                                    suffix=".part")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(payload)
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, dest_path)
    except Exception:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        raise


def download_pdf(url: str,
                 dest_path: str,
                 session: Optional[requests.Session] = None) -> str:
    """Downloads the upstream PDF with status and content validation."""
    own_session = session is None
    sess = _create_http_session() if own_session else session
    try:
        logging.info("Requesting GET %s", url)
        response = sess.get(url, timeout=60)
        logging.info(
            "HTTP GET %s -> status=%s, content_type=%s, bytes=%d",
            url,
            response.status_code,
            response.headers.get("Content-Type", ""),
            len(response.content),
        )
        response.raise_for_status()
        if not response.content.startswith(b"%PDF"):
            raise ValueError(
                f"Response from {url} did not start with %PDF magic bytes "
                f"(got content-type={response.headers.get('Content-Type', '')!r})"
            )
        _atomic_write_bytes(dest_path, response.content)
        return dest_path
    finally:
        if own_session:
            sess.close()


def _canonical_region_name(raw_name: str) -> str:
    cleaned = re.sub(r"^(?:States|State|Union Territories)\s+", "",
                     raw_name.strip())
    if cleaned == "Dadra & Nagar Haveli & Daman & Diu":
        return "Dadra & Nagar Haveli and Daman & Diu"
    return cleaned


def _extract_pdf_pages_text(pdf_path: str,
                            first_page: int,
                            last_page: int,
                            timeout: int = PDFTOTEXT_TIMEOUT_SECS) -> str:
    try:
        proc = subprocess.run(
            [
                "pdftotext",
                "-f",
                str(first_page),
                "-l",
                str(last_page),
                "-layout",
                pdf_path,
                "-",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except FileNotFoundError as e:
        raise RuntimeError(
            "pdftotext command not found. Please ensure poppler-utils is "
            "installed and pdftotext is in your PATH.") from e
    except subprocess.TimeoutExpired as e:
        raise RuntimeError(
            f"pdftotext timed out after {timeout}s for {pdf_path} "
            f"(pages {first_page}-{last_page})") from e
    except subprocess.CalledProcessError as e:
        stderr = (e.stderr or "").strip()
        raise RuntimeError(
            f"pdftotext failed (exit {e.returncode}) for {pdf_path} "
            f"(pages {first_page}-{last_page}): {stderr}") from e
    return proc.stdout


def parse_2023_mpi_tables(
    pdf_path: str,
    expected_subnational: int = 36,
    expected_total: int = 37,
) -> List[MpiRow]:
    """Extracts and cross-validates report pages 36-37 (PDF pages 64-65)."""
    raw_text = _extract_pdf_pages_text(pdf_path, 64, 65)
    pages = raw_text.split("\f")
    if len(pages) < 2:
        raise ValueError(
            f"Expected 2 PDF pages from -f 64 -l 65, got {len(pages)}")

    # Report page 36 (PDF page 64):
    #   Region | HCR 15-16% | Intensity 15-16% | MPI 15-16 | HCR 19-21% | Intensity 19-21% | MPI 19-21
    p36_pattern = re.compile(
        r"^\s*(.+?)\s+(\d+\.\d+)%\s+(\d+\.\d+)%\s+\d+\.\d+\s+(\d+\.\d+)%\s+(\d+\.\d+)%\s+\d+\.\d+\s*$"
    )
    # Report page 37 (PDF page 65):
    #   Region | PopShare% | HCR 15-16% | HCR 19-21% | EscapedCount
    p37_pattern = re.compile(
        r"^\s*(.+?)\s+(\d+(?:\.\d+)?)%\s+(\d+\.\d+)%\s+(\d+\.\d+)%\s+[\d,]+\s*$"
    )

    p36_rows: Dict[str, Tuple[str, str]] = {}
    for line in pages[0].splitlines():
        match = p36_pattern.match(line)
        if not match:
            continue
        region = _canonical_region_name(match.group(1))
        if region in p36_rows:
            raise ValueError(f"Duplicate region parsed on page 36: {region!r}")
        p36_rows[region] = (match.group(2), match.group(4))

    p37_rows: List[MpiRow] = []
    seen_dcids = set()
    for line in pages[1].splitlines():
        match = p37_pattern.match(line)
        if not match:
            continue
        region = _canonical_region_name(match.group(1))
        if region not in REGION_TO_DCID:
            raise KeyError(f"Unmapped region in 2023 MPI table: {region!r}")
        dcid = REGION_TO_DCID[region]
        if dcid in seen_dcids:
            raise ValueError(f"Duplicate region DCID parsed: {dcid} ({region})")
        seen_dcids.add(dcid)
        hcr_2016, hcr_2021 = match.group(3), match.group(4)

        if region != "India":
            if region not in p36_rows:
                raise ValueError(
                    f"Region {region!r} missing from printed page 36 cross-check"
                )
            if p36_rows[region] != (hcr_2016, hcr_2021):
                raise ValueError(
                    f"Page 36 vs 37 mismatch for {region}: "
                    f"p36={p36_rows[region]} vs p37={(hcr_2016, hcr_2021)}")
        p37_rows.append(
            MpiRow(region=region,
                   dcid=dcid,
                   nfhs4_2016=hcr_2016,
                   nfhs5_2021=hcr_2021))

    if len(p36_rows) != expected_subnational or len(p37_rows) != expected_total:
        raise ValueError(
            f"Expected {expected_subnational} subnational rows on p36 and "
            f"{expected_total} total rows on p37, got {len(p36_rows)} and {len(p37_rows)}"
        )
    return p37_rows


def _write_csv_atomic(out_csv_path: str, rows: List[Dict[str, str]]) -> int:
    dest_dir = os.path.dirname(os.path.abspath(out_csv_path))
    os.makedirs(dest_dir, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=dest_dir, prefix=".tmp_", suffix=".csv")
    try:
        with os.fdopen(fd, "w", newline="", encoding="utf-8") as fout:
            writer = csv.DictWriter(fout,
                                    fieldnames=CSV_HEADER,
                                    lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, out_csv_path)
    except Exception:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        raise
    return len(rows)


def _load_remediated_historical_rows(
        in_csv_path: str, dcid_fixes: Dict[str, str]) -> List[Dict[str, str]]:
    """Loads a historical Lakdawala CSV, applying place fixes and measurementMethod."""
    out_rows: List[Dict[str, str]] = []
    with open(in_csv_path, newline="", encoding="utf-8") as fin:
        reader = csv.DictReader(fin)
        if reader.fieldnames != CSV_HEADER:
            raise ValueError(
                f"Unexpected header in {in_csv_path}: {reader.fieldnames} != {CSV_HEADER}"
            )
        for row in reader:
            row["observationAbout"] = dcid_fixes.get(row["observationAbout"],
                                                     row["observationAbout"])
            row["measurementMethod"] = METHOD_LAKDAWALA
            out_rows.append(row)
    return out_rows


def _build_table3_rows(mpi_rows: List[MpiRow]) -> List[Dict[str, str]]:
    """Builds Table 3 observation rows from validated 2023 Progress Review MPI rows."""
    out_rows: List[Dict[str, str]] = []
    for entry in mpi_rows:
        for obs_date, val in (("2016", entry.nfhs4_2016), ("2021",
                                                           entry.nfhs5_2021)):
            out_rows.append({
                "observationAbout": entry.dcid,
                "observationDate": obs_date,
                "value": val,
                "variableMeasured": MPI_STATVAR,
                "unit": "Percent",
                "scalingFactor": "100",
                "measurementMethod": METHOD_NITI_MPI,
            })
    return out_rows


def remediate_all(
    historical_dir: str,
    pdf_path: str,
    output_dir: str,
    expected_subnational: int = 36,
    expected_total: int = 37,
) -> Tuple[int, int, int]:
    """Validates all inputs in memory before writing remediated CSVs into output_dir."""
    t1_rows = _load_remediated_historical_rows(
        os.path.join(historical_dir, "India_Poverty1.csv"),
        dcid_fixes={},
    )
    t2_rows = _load_remediated_historical_rows(
        os.path.join(historical_dir, "India_Poverty2.csv"),
        dcid_fixes=PLACE_DCID_FIXES,
    )
    mpi_rows = parse_2023_mpi_tables(
        pdf_path,
        expected_subnational=expected_subnational,
        expected_total=expected_total,
    )
    t3_rows = _build_table3_rows(mpi_rows)

    os.makedirs(output_dir, exist_ok=True)
    t1_count = _write_csv_atomic(os.path.join(output_dir, "India_Poverty1.csv"),
                                 t1_rows)
    t2_count = _write_csv_atomic(os.path.join(output_dir, "India_Poverty2.csv"),
                                 t2_rows)
    t3_count = _write_csv_atomic(os.path.join(output_dir, "India_Poverty3.csv"),
                                 t3_rows)
    return t1_count, t2_count, t3_count


def main() -> None:
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--historical_dir",
        default=os.path.join(SCRIPT_DIR, "historical_data"),
        help="Directory containing India_Poverty1.csv and India_Poverty2.csv.",
    )
    parser.add_argument(
        "--raw_data_dir",
        default=os.path.join(SCRIPT_DIR, "raw_data"),
        help="Directory where downloaded upstream PDF is archived.",
    )
    parser.add_argument(
        "--pdf_path",
        default=None,
        help=
        "Optional path to an already downloaded 2023 MPI Progress Review PDF.",
    )
    parser.add_argument(
        "--output_dir",
        default=os.path.join(SCRIPT_DIR, "output"),
        help=
        "Directory where cleaned India_Poverty{1,2,3}.csv outputs are written.",
    )
    args = parser.parse_args()

    pdf_path = args.pdf_path
    if not pdf_path:
        pdf_path = os.path.join(args.raw_data_dir, MPI_2023_PDF_FILENAME)
        download_pdf(MPI_2023_PDF_URL, pdf_path)

    c1, c2, c3 = remediate_all(args.historical_dir, pdf_path, args.output_dir)
    logging.info(
        "Generated IndiaPoverty outputs: Table1=%d, Table2=%d, Table3=%d, Total=%d",
        c1,
        c2,
        c3,
        c1 + c2 + c3,
    )


if __name__ == "__main__":
    main()
