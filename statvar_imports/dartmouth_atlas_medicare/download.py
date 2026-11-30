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
"""Downloads and stages raw Dartmouth Atlas Medicare tables for stat_var_processor."""

import argparse
import csv
import io
import math
import os
from pathlib import Path
import re
import tempfile
import urllib.parse
import xml.etree.ElementTree as ET
import zipfile

from absl import logging
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

_CODEDIR = os.path.dirname(os.path.abspath(__file__))

DEFAULT_OUTPUT_DIR = os.path.join(_CODEDIR, "input_files")

PORTAL_HOST = "data.dartmouthatlas.org"
PORTAL_URL = f"https://{PORTAL_HOST}"
BASE_URL = f"{PORTAL_URL}/downloads"

# Official Dartmouth Atlas topic pages scraped dynamically on each run so newly
# published annual tables or longitudinal research archives are picked up
# automatically without code changes.
TOPIC_DISCOVERY_PAGES: tuple[str, ...] = (
    f"{PORTAL_URL}/medicare-reimbursements/",
    f"{PORTAL_URL}/primary-care/",
    f"{PORTAL_URL}/mortality/",
)

# Note on mortality scope:
# - HSA mortality workbooks (hsa_mortality_dead6599ffs_2016..2017.xlsx and any
#   future hsa_mortality* releases) advance the 2,964 7-digit HSA City/Town/
#   Village/Neighborhood Count_MedicareEnrollee series from dartmouth_mortality_count.
# - State mortality files are excluded because they report all-Medicare (HMO +
#   FFS) enrollees whereas state_stdprices_ffs.csv.zip supplies consistent FFS
#   counts through 2019+.
# - HRR mortality files are excluded because HRRs are multi-county referral
#   regions ~2x-10x larger than the HSA city series stored on 7-digit place
#   DCIDs in 1999-2015 (e.g., Birmingham AL 2015 prod = 120,523 matches 2016 HSA
#   = 124,299 vs 2016 HRR = 359,057).
#
# Ordering within each archive group is chronological (older archives first) so
# stat_var_processor.py with aggregate_duplicate_svobs=last retains newer values
# across overlapping years.
SOURCE_ARCHIVES = (
    {
        "filename": "county_stdprices_2003_2010.csv.zip",
        "url": f"{BASE_URL}/research_files/county_stdprices_2003_2010.csv.zip",
        "kind": "stdprices",
        "is_state": False,
    },
    {
        "filename": "county_stdprices_ffs.csv.zip",
        "url": f"{BASE_URL}/research_files/county_stdprices_ffs.csv.zip",
        "kind": "stdprices",
        "is_state": False,
    },
    {
        "filename": "state_stdprices_2003_2010.csv.zip",
        "url": f"{BASE_URL}/research_files/state_stdprices_2003_2010.csv.zip",
        "kind": "stdprices",
        "is_state": True,
    },
    {
        "filename": "state_stdprices_ffs.csv.zip",
        "url": f"{BASE_URL}/research_files/state_stdprices_ffs.csv.zip",
        "kind": "stdprices",
        "is_state": True,
    },
    {
        "filename": "county_hedis_6575ffs.csv.zip",
        "url": f"{BASE_URL}/research_files/county_hedis_6575ffs.csv.zip",
        "kind": "hedis",
        "is_state": False,
    },
    {
        "filename": "state_hedis_6575ffs.csv.zip",
        "url": f"{BASE_URL}/research_files/state_hedis_6575ffs.csv.zip",
        "kind": "hedis",
        "is_state": True,
    },
    {
        "filename": "hsa_mortality_dead6599ffs_2016.xlsx",
        "url": f"{BASE_URL}/tables/hsa_mortality_dead6599ffs_2016.xlsx",
        "kind": "hsa_mortality",
        "is_state": False,
    },
    {
        "filename": "hsa_mortality_dead6599ffs_2017.xlsx",
        "url": f"{BASE_URL}/tables/hsa_mortality_dead6599ffs_2017.xlsx",
        "kind": "hsa_mortality",
        "is_state": False,
    },
)

STAGED_GROUPS: tuple[str, ...] = (
    "county_stdprices",
    "state_stdprices",
    "county_hedis",
    "state_hedis",
    "hsa_mortality",
)

STDPRICES_TABLE_PRICE_COL = (
    "price-adjusted total medicare reimbursements per enrollee (parts a and b)"
)

_XLSX_INT_ID_COLS = frozenset({
    "year",
    "geo_code",
    "county #",
    "state #",
    "hsa #",
})

REQUEST_TIMEOUT_SECONDS = 120

_DOWNLOAD_LINK_RE = re.compile(
    r"https?://data\.dartmouthatlas\.org/downloads/[^\s\"'<>]+",
    re.IGNORECASE,
)
_HREF_ATTR_RE = re.compile(
    r"""href\s*=\s*["']([^"'\s<>]+)["']""",
    re.IGNORECASE,
)
_STDPRICES_RESEARCH_RE = re.compile(
    r"^/downloads/research_files/(county|state)_stdprices[a-z0-9_]*\.csv\.zip$",
    re.IGNORECASE,
)
_HEDIS_RESEARCH_RE = re.compile(
    r"^/downloads/research_files/(county|state)_hedis[a-z0-9_]*\.csv\.zip$",
    re.IGNORECASE,
)
_HSA_MORTALITY_TABLE_RE = re.compile(
    r"^/downloads/(?:tables/(?:hsa_mortality[a-z0-9_]*_(201[6-9]|20[2-9]\d)"
    r"|(201[6-9]|20[2-9]\d)_mortality_hsa)\.(?:xlsx|csv\.zip)"
    r"|research_files/hsa_mortality[a-z0-9_]*\.csv\.zip)$",
    re.IGNORECASE,
)
_STDPRICES_ANNUAL_TABLE_RE = re.compile(
    r"^/downloads/tables/(county|state)_stdprices[a-z0-9_]*_(20[2-9]\d)\.(?:csv\.zip|xlsx)$",
    re.IGNORECASE,
)
_XLSX_NS = {
    "main": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
}
_CELL_COL_RE = re.compile(r"^([A-Z]+)")


def create_session() -> requests.Session:
    """Creates an HTTP session with bounded retries and backoff."""
    session = requests.Session()
    retry_strategy = Retry(
        total=3,
        backoff_factor=1.0,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset({"GET", "HEAD"}),
    )
    adapter = HTTPAdapter(max_retries=retry_strategy)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    session.headers.update({"User-Agent": "DataCommons-Import/1.0"})
    return session


def atomic_write_bytes(target_path: Path, content: bytes) -> None:
    """Writes bytes to target_path atomically via a sibling temporary file."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=target_path.parent, prefix=".tmp_")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
        os.replace(tmp_name, target_path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def _format_redirect_suffix(requested_url: str,
                            response: requests.Response | None) -> str:
    """Formats a redirect log suffix when the final response URL differs."""
    final_url = getattr(response, "url", None)
    if isinstance(final_url, str) and final_url and final_url != requested_url:
        return f" (redirected to {final_url})"
    return ""


def download_file(session: requests.Session, url: str,
                  dest_path: Path) -> None:
    """Downloads url to dest_path atomically, logging HTTP status and redirects."""
    logging.info("GET %s", url)
    response: requests.Response | None = None
    try:
        response = session.get(url, timeout=REQUEST_TIMEOUT_SECONDS)
        status_code = getattr(response, "status_code", None)
        redirect_note = _format_redirect_suffix(url, response)
        logging.info("HTTP %s for %s%s", status_code, url, redirect_note)
        response.raise_for_status()
    except requests.RequestException as err:
        err_resp = getattr(err, "response", None) or response
        status_code = getattr(err_resp, "status_code", None)
        redirect_note = _format_redirect_suffix(url, err_resp)
        if status_code is not None:
            logging.error(
                "Download failed for %s%s with HTTP %s: %s",
                url,
                redirect_note,
                status_code,
                err,
            )
            raise RuntimeError(
                f"Failed to download {url} (HTTP {status_code}): {err}"
            ) from err
        logging.error("Download failed for %s: %s", url, err)
        raise RuntimeError(f"Failed to download {url}: {err}") from err
    if not response.content:
        raise RuntimeError(f"Downloaded empty response from {url} "
                           f"(HTTP {getattr(response, 'status_code', None)})")
    atomic_write_bytes(dest_path, response.content)
    logging.info(
        "Saved %s (%d bytes, HTTP %s)",
        dest_path,
        len(response.content),
        getattr(response, "status_code", None),
    )


def get_archive_group(kind: str, is_state: bool) -> str:
    """Maps an archive (kind, is_state) pair to its SVP input group name."""
    if kind in ("stdprices", "stdprices_table"):
        return "state_stdprices" if is_state else "county_stdprices"
    if kind == "hedis":
        return "state_hedis" if is_state else "county_hedis"
    if kind == "hsa_mortality":
        return "hsa_mortality"
    raise ValueError(f"Unknown archive kind: {kind}")


def classify_download_url(url: str) -> dict[str, object] | None:
    """Classifies a Dartmouth Atlas download URL into an archive spec."""
    try:
        parsed = urllib.parse.urlsplit(url.strip())
    except ValueError:
        return None
    if parsed.scheme.lower() not in ("http", "https"):
        return None
    if not parsed.hostname or parsed.hostname.lower() != PORTAL_HOST:
        return None
    if (parsed.username is not None or parsed.password is not None
            or parsed.port is not None or parsed.query or parsed.fragment):
        return None

    rel_path = parsed.path
    if ".." in rel_path.split("/"):
        return None
    canonical_url = f"{PORTAL_URL}{rel_path}"
    filename = os.path.basename(rel_path)

    m_std = _STDPRICES_RESEARCH_RE.match(rel_path)
    if m_std:
        return {
            "filename": filename,
            "url": canonical_url,
            "kind": "stdprices",
            "is_state": m_std.group(1).lower() == "state",
        }
    m_hedis = _HEDIS_RESEARCH_RE.match(rel_path)
    if m_hedis:
        return {
            "filename": filename,
            "url": canonical_url,
            "kind": "hedis",
            "is_state": m_hedis.group(1).lower() == "state",
        }
    if _HSA_MORTALITY_TABLE_RE.match(rel_path):
        return {
            "filename": filename,
            "url": canonical_url,
            "kind": "hsa_mortality",
            "is_state": False,
        }
    m_annual = _STDPRICES_ANNUAL_TABLE_RE.match(rel_path)
    if m_annual:
        return {
            "filename": filename,
            "url": canonical_url,
            "kind": "stdprices_table",
            "is_state": m_annual.group(1).lower() == "state",
        }
    return None


def discover_source_archives(
        session: requests.Session) -> list[dict[str, object]]:
    """Discovers upstream archives dynamically with fallback to SOURCE_ARCHIVES."""
    archives: list[dict[str,
                        object]] = [dict(spec) for spec in SOURCE_ARCHIVES]
    seen_urls: set[str] = {str(spec["url"]).lower() for spec in archives}
    discovered_new = 0

    for page_url in TOPIC_DISCOVERY_PAGES:
        logging.info("GET %s", page_url)
        resp: requests.Response | None = None
        try:
            resp = session.get(page_url, timeout=REQUEST_TIMEOUT_SECONDS)
            status_code = getattr(resp, "status_code", None)
            redirect_note = _format_redirect_suffix(page_url, resp)
            logging.info("HTTP %s for %s%s", status_code, page_url,
                         redirect_note)
            resp.raise_for_status()
            html = getattr(resp, "text", "")
            if not isinstance(html, str) or not html:
                logging.warning(
                    "Empty or non-text HTML from %s (HTTP %s); keeping baseline archives",
                    page_url,
                    status_code,
                )
                continue
        except Exception as err:  # pylint: disable=broad-except
            err_resp = getattr(err, "response", None) or resp
            status_code = getattr(err_resp, "status_code", None)
            redirect_note = _format_redirect_suffix(page_url, err_resp)
            logging.warning(
                "Dynamic discovery failed for %s%s (HTTP %s, %s); keeping baseline archives",
                page_url,
                redirect_note,
                status_code,
                err,
            )
            continue

        candidate_links = set(_DOWNLOAD_LINK_RE.findall(html))
        for raw_href in _HREF_ATTR_RE.findall(html):
            candidate_links.add(urllib.parse.urljoin(page_url, raw_href))

        for raw_link in sorted(candidate_links):
            spec = classify_download_url(raw_link)
            if spec and str(spec["url"]).lower() not in seen_urls:
                seen_urls.add(str(spec["url"]).lower())
                archives.append(spec)
                discovered_new += 1
                logging.info("Discovered new upstream Dartmouth archive: %s",
                             spec["url"])

    if discovered_new:
        logging.info("Added %d newly discovered upstream archive(s)",
                     discovered_new)
    return archives


def _excel_col_index(cell_ref: str) -> int | None:
    """Converts an Excel cell reference such as 'C12' to a 0-based col index."""
    match = _CELL_COL_RE.match(cell_ref.upper())
    if not match:
        return None
    idx = 0
    for ch in match.group(1):
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx - 1


def _normalize_excel_int_cell(raw_val: str) -> str:
    """Normalizes Excel float-encoded integers (e.g. '2016.0' -> '2016')."""
    cleaned = (raw_val or "").strip()
    if not cleaned:
        return ""
    if cleaned.isdigit():
        return cleaned
    try:
        as_float = float(cleaned)
    except ValueError:
        return cleaned
    if math.isfinite(as_float) and as_float.is_integer():
        return str(int(as_float))
    return cleaned


def _is_four_digit_year(raw_val: str) -> bool:
    """Returns True when raw_val represents a 4-digit calendar year."""
    normalized = _normalize_excel_int_cell(raw_val)
    return len(normalized) == 4 and normalized.isdigit()


def _extract_zip_csv_tables(
        zip_path: Path) -> list[tuple[list[str], list[list[str]]]]:
    """Reads raw CSV members from a ZIP archive with lowercased headers."""
    tables: list[tuple[list[str], list[list[str]]]] = []
    with zipfile.ZipFile(zip_path, "r") as zf:
        csv_members = [
            name for name in zf.namelist()
            if name.lower().endswith(".csv") and not name.startswith(
                "__MACOSX/") and not os.path.basename(name).startswith("._")
        ]
        if not csv_members:
            raise RuntimeError(f"No CSV files found in archive {zip_path}")
        for member in csv_members:
            with zf.open(member, "r") as raw_file:
                with io.TextIOWrapper(raw_file,
                                      encoding="utf-8-sig",
                                      errors="replace",
                                      newline="") as text_stream:
                    reader = csv.reader(text_stream)
                    header_raw = next(reader, None)
                    if not header_raw:
                        continue
                    header = [
                        col.lstrip("\ufeff").strip().lower()
                        for col in header_raw
                    ]
                    rows = [
                        row for row in reader if any(c.strip() for c in row)
                    ]
                    tables.append((header, rows))
    if not tables:
        raise RuntimeError(f"No non-empty CSV tables found in {zip_path}")
    return tables


def _extract_xlsx_tables(
        xlsx_path: Path) -> list[tuple[list[str], list[list[str]]]]:
    """Converts tabular data sheets in an .xlsx workbook to raw CSV tables.

    Skips explanatory note sheets lacking a 'Year' header in the first 10 rows,
    strips banner rows above the header and trailing non-year footnotes below
    the table, and normalizes Excel float-encoded integers in year/place ID
    columns while leaving value columns raw for stat_var_processor.py.
    """
    tables: list[tuple[list[str], list[list[str]]]] = []
    with zipfile.ZipFile(xlsx_path, "r") as zf:
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            sst_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in sst_root.findall("main:si", _XLSX_NS):
                shared_strings.append("".join(
                    t.text or "" for t in si.findall(".//main:t", _XLSX_NS)))

        sheet_files = sorted(
            name for name in zf.namelist()
            if re.match(r"xl/worksheets/sheet\d+\.xml$", name))
        if not sheet_files:
            raise RuntimeError(f"No worksheets found in workbook {xlsx_path}")

        for sheet_file in sheet_files:
            ws_root = ET.fromstring(zf.read(sheet_file))
            raw_rows: list[list[str]] = []
            for row_el in ws_root.findall(".//main:sheetData/main:row",
                                          _XLSX_NS):
                cells: list[str] = []
                for cell_el in row_el.findall("main:c", _XLSX_NS):
                    col_idx = _excel_col_index(cell_el.attrib.get("r", ""))
                    if col_idx is not None and col_idx >= len(cells):
                        cells.extend([""] * (col_idx - len(cells) + 1))
                    cell_type = cell_el.attrib.get("t", "")
                    val_el = cell_el.find("main:v", _XLSX_NS)
                    if val_el is not None and val_el.text is not None:
                        text_val = (shared_strings[int(val_el.text)]
                                    if cell_type == "s" else val_el.text)
                    else:
                        inline_el = cell_el.find("main:is", _XLSX_NS)
                        text_val = ("".join(
                            t.text or ""
                            for t in inline_el.findall(".//main:t", _XLSX_NS))
                                    if inline_el is not None else "")
                    if col_idx is not None:
                        cells[col_idx] = text_val
                    else:
                        cells.append(text_val)
                if any(c.strip() for c in cells):
                    raw_rows.append(cells)

            header_idx: int | None = None
            header: list[str] = []
            for idx, candidate in enumerate(raw_rows[:10]):
                normalized_hdr = [
                    h.lstrip("\ufeff").strip().lower() for h in candidate
                ]
                if "year" in normalized_hdr:
                    header_idx = idx
                    header = normalized_hdr
                    break
            if header_idx is None or header_idx + 1 >= len(raw_rows):
                continue

            # Keep only columns with non-empty headers.
            keep_indices = [i for i, col in enumerate(header) if col]
            clean_header = [header[i] for i in keep_indices]
            year_pos = clean_header.index("year")
            int_id_positions = {
                pos
                for pos, col in enumerate(clean_header)
                if col in _XLSX_INT_ID_COLS
            }

            data_rows: list[list[str]] = []
            for values in raw_rows[header_idx + 1:]:
                row_vals = [(values[i] if i < len(values) else "").strip()
                            for i in keep_indices]
                if not _is_four_digit_year(row_vals[year_pos]):
                    continue
                for pos in int_id_positions:
                    row_vals[pos] = _normalize_excel_int_cell(row_vals[pos])
                data_rows.append(row_vals)
            if data_rows:
                tables.append((clean_header, data_rows))

    if not tables:
        raise RuntimeError(
            f"No tabular Year header sheet found in {xlsx_path}")
    return tables


def _validate_archive_schema(
    archive_path: Path,
    kind: str,
    is_state: bool,
    header: list[str],
    rows: list[list[str]],
) -> None:
    """Verifies expected source columns and target events exist (schema drift check)."""
    col_idx = {name: i for i, name in enumerate(header)}

    def _cell(row: list[str], col: str) -> str:
        idx = col_idx[col]
        return row[idx].strip() if idx < len(row) else ""

    if kind == "stdprices":
        required = ("year", "geo_code", "eventname", "population",
                    "adjusted_rate")
        missing = [c for c in required if c not in col_idx]
        if missing:
            raise RuntimeError(
                f"Schema drift in {archive_path} (kind={kind}): "
                f"missing required columns {missing}")
        has_pop = any(
            _cell(r, "eventname").lower() == "stdprice_total"
            and _cell(r, "population") for r in rows)
        has_price = any(
            _cell(r, "eventname").lower() == "stdprice_total"
            and _cell(r, "adjusted_rate") for r in rows)
        if not has_pop or not has_price:
            raise RuntimeError(
                f"Schema drift or empty data in {archive_path} (kind={kind}): "
                f"has_stdprice_total_pop={has_pop}, "
                f"has_stdprice_total_price={has_price}")
    elif kind == "stdprices_table":
        code_col = "state #" if is_state else "county #"
        required = ("year", code_col, "medicare enrollees",
                    STDPRICES_TABLE_PRICE_COL)
        missing = [c for c in required if c not in col_idx]
        if missing:
            raise RuntimeError(
                f"Schema drift in {archive_path} (kind={kind}): "
                f"missing required columns {missing}")
        has_pop = any(_cell(r, "medicare enrollees") for r in rows)
        has_price = any(_cell(r, STDPRICES_TABLE_PRICE_COL) for r in rows)
        if not has_pop or not has_price:
            raise RuntimeError(
                f"Schema drift or empty data in {archive_path} (kind={kind}): "
                f"has_pop={has_pop}, has_price={has_price}")
    elif kind == "hedis":
        required = ("year", "geo_code", "eventname", "race", "population")
        missing = [c for c in required if c not in col_idx]
        if missing:
            raise RuntimeError(
                f"Schema drift in {archive_path} (kind={kind}): "
                f"missing required columns {missing}")
        has_part_b = any(
            _cell(r, "eventname").lower() == "ptbjune_amcare2"
            and _cell(r, "population") for r in rows)
        has_diabetic = any(
            _cell(r, "eventname").lower() == "diab_hgb"
            and _cell(r, "population") for r in rows)
        if not has_part_b or not has_diabetic:
            raise RuntimeError(
                f"Schema drift or empty data in {archive_path} (kind={kind}): "
                f"has_part_b={has_part_b}, has_diabetic={has_diabetic}")
    elif kind == "hsa_mortality":
        code_col = ("hsa #" if "hsa #" in col_idx else
                    "geo_code" if "geo_code" in col_idx else None)
        pop_col = ("medicare enrollees" if "medicare enrollees" in col_idx else
                   "population" if "population" in col_idx else None)
        if "year" not in col_idx or not code_col or not pop_col:
            raise RuntimeError(
                f"Schema drift in {archive_path} (kind={kind}): "
                f"header={header}")
        has_data = any(_cell(r, code_col) and _cell(r, pop_col) for r in rows)
        if not has_data:
            raise RuntimeError(
                f"Schema drift or empty data in {archive_path} (kind={kind}): "
                "no HSA enrollee rows found")
    else:
        raise ValueError(f"Unknown archive kind: {kind}")


def _archive_stem(filename: str) -> str:
    """Strips .csv.zip / .zip / .xlsx suffixes to form a clean CSV stem."""
    lower = filename.lower()
    for suffix in (".csv.zip", ".zip", ".xlsx"):
        if lower.endswith(suffix):
            return filename[:-len(suffix)]
    return Path(filename).stem


def stage_archive(
    archive_path: Path,
    kind: str,
    is_state: bool,
    staged_dir: Path,
    order_index: int,
) -> list[Path]:
    """Unpacks/converts a raw archive into staged CSV(s) for stat_var_processor."""
    lower_name = archive_path.name.lower()
    if lower_name.endswith(".zip"):
        tables = _extract_zip_csv_tables(archive_path)
    elif lower_name.endswith(".xlsx"):
        tables = _extract_xlsx_tables(archive_path)
    else:
        raise ValueError(f"Unsupported archive format: {archive_path}")

    group = get_archive_group(kind=kind, is_state=is_state)
    group_dir = staged_dir / group
    stem = _archive_stem(archive_path.name)
    staged_paths: list[Path] = []
    total_rows = 0

    for table_idx, (header, rows) in enumerate(tables, start=1):
        _validate_archive_schema(
            archive_path=archive_path,
            kind=kind,
            is_state=is_state,
            header=header,
            rows=rows,
        )
        suffix = f"_{table_idx}" if len(tables) > 1 else ""
        dest_csv = group_dir / f"{order_index:02d}_{stem}{suffix}.csv"
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)
        atomic_write_bytes(dest_csv, buf.getvalue().encode("utf-8"))
        staged_paths.append(dest_csv)
        total_rows += len(rows)

    logging.info(
        "Staged %d raw row(s) from %s into %s (%d file(s))",
        total_rows,
        archive_path.name,
        group_dir,
        len(staged_paths),
    )
    return staged_paths


def _clear_staged_csvs(staged_dir: Path) -> None:
    """Removes stale staged CSVs from prior runs so globs reflect current downloads."""
    for group in STAGED_GROUPS:
        group_dir = staged_dir / group
        if not group_dir.exists():
            continue
        for old_csv in group_dir.glob("*.csv"):
            old_csv.unlink()


def run_download_and_stage(output_dir: Path) -> dict[str, list[Path]]:
    """Downloads raw upstream archives and stages raw CSV tables by SVP group."""
    raw_dir = output_dir / "raw"
    staged_dir = output_dir / "staged"
    _clear_staged_csvs(staged_dir)

    staged_by_group: dict[str, list[Path]] = {g: [] for g in STAGED_GROUPS}
    group_counters: dict[str, int] = {g: 0 for g in STAGED_GROUPS}

    with create_session() as session:
        archives = discover_source_archives(session)
        for spec in archives:
            filename = str(spec["filename"])
            url = str(spec["url"])
            kind = str(spec["kind"])
            is_state = bool(spec["is_state"])
            group = get_archive_group(kind=kind, is_state=is_state)
            group_counters[group] += 1

            dest_path = raw_dir / filename
            download_file(session, url, dest_path)
            staged_paths = stage_archive(
                archive_path=dest_path,
                kind=kind,
                is_state=is_state,
                staged_dir=staged_dir,
                order_index=group_counters[group],
            )
            staged_by_group[group].extend(staged_paths)

    for group in STAGED_GROUPS:
        if not staged_by_group[group]:
            raise RuntimeError(
                f"No staged CSV files produced for required group '{group}'")
    return staged_by_group


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parses CLI arguments for Dartmouth Atlas raw download and staging."""
    parser = argparse.ArgumentParser(
        description="Downloads and stages raw Dartmouth Atlas Medicare tables."
    )
    parser.add_argument(
        "--output_dir",
        default=DEFAULT_OUTPUT_DIR,
        help="Directory path to save raw downloads and staged CSVs for SVP.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    logging.set_verbosity(logging.INFO)
    args = parse_args(argv)
    run_download_and_stage(output_dir=Path(args.output_dir))


if __name__ == "__main__":
    main()
