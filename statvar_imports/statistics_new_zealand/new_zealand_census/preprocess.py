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
"""Preprocesses raw Stats NZ files into year-agnostic long-format CSVs.

Why preprocessing is required outside stat_var_processor.py:
1. National summary XLSX:
   - Identical row labels ("Males", "Females") appear under both the
     "Population" and "Life expectancy at birth (years)" sections and must be
     disambiguated by prefixing their enclosing section header.
   - Year columns run dynamically across Row 4 (1991..2025+); unpivoting them
     to (indicator, year, value) avoids hardcoding one PVMap row per year.
   - Stats NZ adds/renumbers inline footnote markers such as "(4)" in
     "Infant deaths(4)" between releases; stripping footnotes and normalizing
     keys prevents silent StatVar drops.
2. Subnational population estimates (2021 CSV + 2022+ multi-sheet XLSX):
   - Post-2021 XLSX releases only publish a rolling 3-year window (e.g., the
     2026 workbook covers 2024-2026). Preserving 2018-2026+ history requires
     stitching the 2021 legacy CSV with dynamically discovered 2022+ XLSX
     releases chronologically so newer releases override overlapping years.
   - Multi-sheet XLSX workbooks split regions (Table 1, 2 header rows) and
     territorial authorities / indented Auckland local boards (Table 2, 3
     header rows, place names in Col A or Col B) and append " P" provisional
     markers to year headers.
   - Place names exhibit macron drift between releases (e.g., "Whangārei" in
     2021-2025 vs. "Whangarei" in 2026), requiring NFKD normalization before
     deduplicating across vintages.
"""

import argparse
import csv
from decimal import Decimal
import glob
import os
import re
import sys
import tempfile
import unicodedata

from absl import logging
import openpyxl

_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_MODULE_DIR, "..", "..", ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

if __package__:
    from . import config
else:
    from statvar_imports.statistics_new_zealand.new_zealand_census import config

from util import log_util

_FOOTNOTE_REF_RE = re.compile(r"\(\d+\)")
_YEAR_RE = re.compile(r"^((?:19|20)\d{2})(?:\s*[PR])?$", re.IGNORECASE)
_TRAILING_DECIMAL_ZERO_RE = re.compile(r"^((?:19|20)\d{2})\.0+\b")
_POP_CHANGE_HEADER_RE = re.compile(
    r"population\s+change[,\s]+year\s+ended\s+30\s+june\s+((?:19|20)\d{2})",
    re.IGNORECASE,
)
_FOOTNOTE_START_RE = re.compile(r"^\d+\.\s")
_SUBNATIONAL_XLSX_YEAR_RE = re.compile(
    r"^subnational_((?:19|20)\d{2})_.*\.xlsx$")
_LEGACY_ERP_COL_RE = re.compile(r"^erp(\d{2})$", re.IGNORECASE)
_LEGACY_CHG_COL_RE = re.compile(r"^chg((?:19|20)\d{2})num$", re.IGNORECASE)

_FOOTER_PREFIXES = (
    "notes:",
    "note:",
    "symbol:",
    "symbols:",
    "source:",
    "updated ",
    "all derived ",
    "..",
)
_EXCLUDED_SUBNATIONAL_PLACES = frozenset({
    "new zealand",
    "north island regions",
    "south island regions",
})


def normalize_indicator_token(text: str) -> str:
    """Strips footnote markers and punctuation into a stable lowercase token."""
    cleaned = _FOOTNOTE_REF_RE.sub("", str(text))
    cleaned = cleaned.replace("\u2013", " ").replace("\u2014", " ")
    cleaned = cleaned.lower()
    cleaned = re.sub(r"[^a-z0-9\s]", " ", cleaned)
    return " ".join(cleaned.split())


def normalize_place_key(name: str) -> str:
    """Normalizes place names (NFKD + strip macrons + lowercase) for merging."""
    cleaned = _FOOTNOTE_REF_RE.sub("", str(name)).strip()
    nfkd = unicodedata.normalize("NFKD", cleaned).lower()
    alnum = "".join(ch for ch in nfkd if ch.isalnum() or ch == " ")
    return " ".join(alnum.split())


def clean_place_display_name(name: str) -> str:
    """Removes trailing footnote numbers and excess spaces from a place name."""
    cleaned = _FOOTNOTE_REF_RE.sub("", str(name))
    return " ".join(cleaned.split())


def format_numeric_value(raw_value) -> str | None:
    """Parses a cell value into a clean numeric string, or None if missing."""
    if raw_value is None:
        return None
    if isinstance(raw_value, bool):
        return None
    if isinstance(raw_value, int):
        return str(raw_value)
    if isinstance(raw_value, float):
        if raw_value != raw_value:  # NaN check
            return None
        rounded = round(raw_value, 6)
        if rounded == int(rounded):
            return str(int(rounded))
        return format(Decimal(str(rounded)).normalize(), "f")

    text = str(raw_value).strip().replace(",", "")
    if not text or text in ("..", "...", "-", "C", "S", "NA", "N/A"):
        return None
    try:
        num = float(text)
    except ValueError:
        return None
    return format_numeric_value(num)


def _parse_year_header(cell) -> str | None:
    """Extracts a 4-digit year, stripping footnotes, trailing .0, and P/R."""
    if cell is None or isinstance(cell, bool):
        return None
    if isinstance(cell, int):
        text = str(cell)
    elif isinstance(cell, float):
        if cell != cell or cell != int(cell):
            return None
        text = str(int(cell))
    else:
        text = _FOOTNOTE_REF_RE.sub("", str(cell)).strip()
        text = _TRAILING_DECIMAL_ZERO_RE.sub(r"\1", text)
    match = _YEAR_RE.match(text)
    return match.group(1) if match else None


def _is_footer_row(label: str) -> bool:
    """Returns True if a row label marks the start of table footnotes."""
    stripped = label.strip()
    lower = stripped.lower()
    return bool(_FOOTNOTE_START_RE.match(stripped)) or any(
        lower.startswith(prefix) for prefix in _FOOTER_PREFIXES)


def _atomic_write_csv(
    target_path: str,
    header: list[str],
    rows: list[list[str]],
) -> None:
    """Atomically writes a UTF-8 CSV file using temp file + os.replace."""
    parent = os.path.dirname(os.path.abspath(target_path))
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".tmp_", suffix=".csv", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(header)
            writer.writerows(rows)
        os.replace(tmp_path, target_path)
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


def _load_xlsx_workbook(xlsx_path: str):
    """Loads an .xlsx workbook via openpyxl, rejecting legacy .xls files."""
    if xlsx_path.lower().endswith(".xls"):
        raise ValueError(
            f"Legacy .xls format is not supported by openpyxl: {xlsx_path}")
    return openpyxl.load_workbook(xlsx_path, data_only=True, read_only=True)


def preprocess_national(input_xlsx_path: str, output_csv_path: str) -> int:
    """Unpivots the National summary XLSX into (indicator, year, value) CSV."""
    wb = _load_xlsx_workbook(input_xlsx_path)
    try:
        ws = wb["Table 1"] if "Table 1" in wb.sheetnames else wb.active
        all_rows = [list(r) for r in ws.iter_rows(values_only=True)]
    finally:
        wb.close()

    # Locate the year header row (first row containing >= 5 four-digit years).
    year_row_idx = None
    year_cols: list[tuple[int, str]] = []
    for idx, row in enumerate(all_rows):
        found: list[tuple[int, str]] = []
        for col_idx, cell in enumerate(row):
            if col_idx == 0 or cell is None:
                continue
            year_str = _parse_year_header(cell)
            if year_str:
                found.append((col_idx, year_str))
        if len(found) >= 5:
            year_row_idx = idx
            year_cols = found
            break

    if year_row_idx is None:
        raise RuntimeError(
            f"Could not find year header row in National XLSX {input_xlsx_path}"
        )

    current_section: str | None = None
    output_rows: list[list[str]] = []
    skipped_missing = 0

    for row in all_rows[year_row_idx + 1:]:
        label_cell = row[0] if row else None
        if label_cell is None or not str(label_cell).strip():
            continue
        raw_label = str(label_cell).strip()
        if _is_footer_row(raw_label):
            break

        # Check whether any year column has a non-empty value on this row.
        has_any_data = any(col_idx < len(row) and row[col_idx] is not None and
                           str(row[col_idx]).strip() != ""
                           for col_idx, _ in year_cols)
        if not has_any_data:
            current_section = normalize_indicator_token(raw_label)
            continue

        metric_token = normalize_indicator_token(raw_label)
        indicator = (f"{current_section}__{metric_token}"
                     if current_section else metric_token)
        for col_idx, year_str in year_cols:
            cell_val = row[col_idx] if col_idx < len(row) else None
            formatted = format_numeric_value(cell_val)
            if formatted is None:
                skipped_missing += 1
                continue
            output_rows.append([indicator, year_str, formatted])

    if not output_rows:
        raise RuntimeError(
            f"National preprocessing produced 0 rows from {input_xlsx_path}")

    _atomic_write_csv(output_csv_path, ["indicator", "year", "value"],
                      output_rows)
    years = sorted({r[1] for r in output_rows})
    log_util.log_struct(
        "INFO",
        "Preprocessed National summary XLSX.",
        {
            "input_file": os.path.basename(input_xlsx_path),
            "output_file": os.path.basename(output_csv_path),
            "rows_written": len(output_rows),
            "skipped_missing_cells": skipped_missing,
            "min_year": years[0],
            "max_year": years[-1],
        },
    )
    return len(output_rows)


def _parse_legacy_subnational_csv(
    csv_path: str,) -> list[tuple[str, int, str, str]]:
    """Parses the 2021 legacy flat CSV into (place, year, metric, value)."""
    records: list[tuple[str, int, str, str]] = []
    with open(csv_path, "r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames or "name" not in reader.fieldnames:
            raise RuntimeError(
                f"Legacy subnational CSV {csv_path} missing 'name' column.")

        col_specs: list[tuple[str, int, str]] = []
        for field in reader.fieldnames:
            erp_match = _LEGACY_ERP_COL_RE.match(field.strip())
            if erp_match:
                col_specs.append(
                    (field, 2000 + int(erp_match.group(1)), "population"))
                continue
            chg_match = _LEGACY_CHG_COL_RE.match(field.strip())
            if chg_match:
                col_specs.append(
                    (field, int(chg_match.group(1)), "population_change"))

        if not col_specs:
            raise RuntimeError(
                f"Legacy subnational CSV {csv_path} contained no recognized "
                "erpYY / chgYYYYnum columns.")

        for row in reader:
            raw_name = (row.get("name") or "").strip()
            if not raw_name:
                continue
            display_name = clean_place_display_name(raw_name)
            if normalize_place_key(
                    display_name) in _EXCLUDED_SUBNATIONAL_PLACES:
                continue
            for field, year, metric in col_specs:
                formatted = format_numeric_value(row.get(field))
                if formatted is not None:
                    records.append((display_name, year, metric, formatted))

    return records


def _parse_subnational_xlsx_sheet(
    ws,
    sheet_name: str,
    xlsx_path: str,
) -> list[tuple[str, int, str, str]]:
    """Parses Table 1 or Table 2 of a 2022+ subnational XLSX workbook."""
    rows = [list(r) for r in ws.iter_rows(values_only=True)]

    # 1. Locate super-header row containing exact "At 30 June" in col >= 1
    # (skipping title rows such as "At 30 June 2024–2026" in col 0).
    super_idx = None
    at_30_june_col = None
    for idx, row in enumerate(rows[:20]):
        for col_idx, cell in enumerate(row):
            if (col_idx > 0 and cell is not None and
                    str(cell).strip().lower() == "at 30 june"):
                super_idx = idx
                at_30_june_col = col_idx
                break
        if super_idx is not None:
            break

    if super_idx is None or at_30_june_col is None:
        raise RuntimeError(
            f"Could not find 'At 30 June' header in {sheet_name!r} of "
            f"{xlsx_path}")

    super_row = rows[super_idx]
    sub_rows = rows[super_idx + 1:super_idx + 3]

    # Determine end column of the "At 30 June" span.
    pop_end_col = len(super_row)
    for col_idx in range(at_30_june_col + 1, len(super_row)):
        if super_row[col_idx] is not None and str(super_row[col_idx]).strip():
            pop_end_col = col_idx
            break

    # 2. Map population year columns and population-change "Number" columns.
    col_mappings: list[tuple[int, int, str]] = []
    last_header_offset = 1

    # Population columns under "At 30 June" (all live on one sub-header row).
    for offset, sub_row in enumerate(sub_rows, start=1):
        row_pop_cols: list[tuple[int, int, str]] = []
        unrecognized: list[tuple[int, object]] = []
        for col_idx in range(at_30_june_col, min(pop_end_col, len(sub_row))):
            cell = sub_row[col_idx]
            if cell is None or not str(cell).strip():
                continue
            year_str = _parse_year_header(cell)
            if year_str:
                row_pop_cols.append((col_idx, int(year_str), "population"))
            else:
                unrecognized.append((col_idx, cell))
        if row_pop_cols:
            col_mappings.extend(row_pop_cols)
            last_header_offset = max(last_header_offset, offset)
            for col_idx, cell in unrecognized:
                logging.warning(
                    "Unrecognized year header %r in %r of %s; skipping column "
                    "%d.",
                    cell,
                    sheet_name,
                    xlsx_path,
                    col_idx,
                )
            break

    # Single-year population change columns ("Number" sub-column only).
    for col_idx, cell in enumerate(super_row):
        if cell is None:
            continue
        collapsed = " ".join(str(cell).split())
        match = _POP_CHANGE_HEADER_RE.search(collapsed)
        if not match:
            continue
        chg_year = int(match.group(1))
        # Find the "Number" sub-header beneath this merged super-header cell.
        found_num = False
        for offset, sub_row in enumerate(sub_rows, start=1):
            for probe_col in (col_idx, col_idx + 1):
                if probe_col < len(sub_row) and sub_row[probe_col] is not None:
                    if str(sub_row[probe_col]).strip().lower() == "number":
                        col_mappings.append(
                            (probe_col, chg_year, "population_change"))
                        last_header_offset = max(last_header_offset, offset)
                        found_num = True
                        break
            if found_num:
                break

    has_pop = any(m == "population" for _, _, m in col_mappings)
    has_chg = any(m == "population_change" for _, _, m in col_mappings)
    if not has_pop or not has_chg:
        raise RuntimeError(
            f"Incomplete column headers in {sheet_name!r} of {xlsx_path}: "
            f"has_population={has_pop}, has_population_change={has_chg}")

    # 3. Extract place rows (Col 0 for regions/TAs, Col 1 for Auckland local
    # boards indented beneath Auckland in Table 2).
    records: list[tuple[str, int, str, str]] = []
    data_start_idx = super_idx + last_header_offset + 1

    for row in rows[data_start_idx:]:
        raw_place = ""
        for cell in row[:at_30_june_col]:
            if cell is not None and str(cell).strip():
                raw_place = str(cell).strip()
                break
        if not raw_place:
            continue
        if _is_footer_row(raw_place):
            break

        display_name = clean_place_display_name(raw_place)
        if normalize_place_key(display_name) in _EXCLUDED_SUBNATIONAL_PLACES:
            continue

        row_values: list[tuple[str, int, str, str]] = []
        for col_idx, year, metric in col_mappings:
            cell_val = row[col_idx] if col_idx < len(row) else None
            formatted = format_numeric_value(cell_val)
            if formatted is not None:
                row_values.append((display_name, year, metric, formatted))

        if row_values:
            records.extend(row_values)

    return records


def _parse_subnational_xlsx(xlsx_path: str,) -> list[tuple[str, int, str, str]]:
    """Parses Table 1 (regions) and Table 2 (TAs/local boards) from an XLSX."""
    wb = _load_xlsx_workbook(xlsx_path)
    try:
        records: list[tuple[str, int, str, str]] = []
        for sheet_name in ("Table 1", "Table 2"):
            if sheet_name not in wb.sheetnames:
                raise RuntimeError(
                    f"Expected sheet {sheet_name!r} not found in {xlsx_path} "
                    f"(found: {wb.sheetnames})")
            records.extend(
                _parse_subnational_xlsx_sheet(wb[sheet_name], sheet_name,
                                              xlsx_path))
        return records
    finally:
        wb.close()


def preprocess_subnational(input_dir: str, output_csv_path: str) -> int:
    """Stitches 2021 CSV + 2022+ XLSX files into (name, year, metric, value)."""
    legacy_csv = os.path.join(input_dir, config.SUBNATIONAL_LEGACY_CSV_FILENAME)
    if not os.path.isfile(legacy_csv):
        raise RuntimeError(f"Legacy subnational CSV not found: {legacy_csv}")

    # Discover all downloaded 2022+ subnational XLSX workbooks in chronological
    # order so newer releases override overlapping (place, year, metric) values.
    xlsx_by_year: list[tuple[int, str]] = []
    for entry in os.listdir(input_dir):
        match = _SUBNATIONAL_XLSX_YEAR_RE.match(entry)
        if match:
            xlsx_by_year.append(
                (int(match.group(1)), os.path.join(input_dir, entry)))
    xlsx_by_year.sort(key=lambda item: item[0])

    if not xlsx_by_year:
        raise RuntimeError(
            f"No subnational_YYYY_*.xlsx files found in {input_dir}")

    canonical_name: dict[str, str] = {}
    merged: dict[tuple[str, int, str], str] = {}

    def _merge_records(records: list[tuple[str, int, str, str]]) -> None:
        for display_name, year, metric, value in records:
            norm_key = normalize_place_key(display_name)
            # Keep the first (macron-bearing) canonical display name for stable
            # matching with subnational_places_resolved_csv.csv.
            canonical_name.setdefault(norm_key, display_name)
            merged[(norm_key, year, metric)] = value

    _merge_records(_parse_legacy_subnational_csv(legacy_csv))
    for _release_year, xlsx_path in xlsx_by_year:
        _merge_records(_parse_subnational_xlsx(xlsx_path))

    if not merged:
        raise RuntimeError(
            f"Subnational preprocessing produced 0 rows from {input_dir}")

    output_rows = [[canonical_name[norm_key],
                    str(year), metric, value]
                   for (norm_key, year, metric), value in sorted(
                       merged.items(),
                       key=lambda item: (
                           canonical_name[item[0][0]],
                           item[0][1],
                           item[0][2],
                       ),
                   )]

    _atomic_write_csv(output_csv_path, ["name", "year", "metric", "value"],
                      output_rows)

    pop_years = sorted({y for (_, y, m) in merged if m == "population"})
    chg_years = sorted({y for (_, y, m) in merged if m == "population_change"})
    log_util.log_struct(
        "INFO",
        "Preprocessed Subnational population files.",
        {
            "output_file":
                os.path.basename(output_csv_path),
            "xlsx_vintages": [yr for yr, _ in xlsx_by_year],
            "rows_written":
                len(output_rows),
            "unique_places":
                len(canonical_name),
            "population_year_range":
                (f"{pop_years[0]}-{pop_years[-1]}" if pop_years else ""),
            "change_year_range":
                (f"{chg_years[0]}-{chg_years[-1]}" if chg_years else ""),
        },
    )
    return len(output_rows)


def preprocess_all(input_dir: str, output_dir: str) -> dict[str, str]:
    """Runs both National and Subnational preprocessing into output_dir."""
    os.makedirs(output_dir, exist_ok=True)
    national_matches = sorted(
        glob.glob(os.path.join(input_dir, "national_*.xlsx")))
    if len(national_matches) != 1:
        raise RuntimeError(
            f"Expected exactly 1 national_*.xlsx file in {input_dir}, "
            f"found {len(national_matches)}: {national_matches}")

    national_csv = os.path.join(output_dir, "nz_national_summary.csv")
    subnational_csv = os.path.join(output_dir, "nz_subnational_population.csv")

    preprocess_national(national_matches[0], national_csv)
    preprocess_subnational(input_dir, subnational_csv)
    logging.info("Preprocessing complete: %s, %s", national_csv,
                 subnational_csv)
    return {
        "national": national_csv,
        "subnational": subnational_csv,
    }


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Preprocess raw Stats NZ files for New_Zealand_Census.")
    parser.add_argument(
        "--input_dir",
        default=os.path.join(_MODULE_DIR, "input_files"),
        help="Directory containing untouched raw source files.",
    )
    parser.add_argument(
        "--output_dir",
        default=os.path.join(_MODULE_DIR, "staged_inputs"),
        help="Directory where normalized long-format CSVs are written.",
    )
    parser.add_argument(
        "--enable_cloud_logging",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Enable GCP structured cloud logging when running on Cloud.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    args = _parse_args(argv)
    log_util.configure_logging(args.enable_cloud_logging)
    preprocess_all(input_dir=args.input_dir, output_dir=args.output_dir)


if __name__ == "__main__":
    main()
