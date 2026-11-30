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
"""Reconciles stat_var_processor outputs with the 1999-2016 historical baseline.

Runs after the five stat_var_processor.py invocations in manifest.json:
1. Copies dartmouth_atlas_medicare_historical_1999_2016.csv from GCS into
   output_files/.
2. Prunes corrupted < $1,000 dc/rn90czcrqcv06 sub-service slices and
   superseded 2003-2009 20%-sample 5-digit county Count_MedicareEnrollee rows
   from the staged historical CSV when unified 100% live counts exist.
3. Deduplicates cross-file overlaps across the five SVP CSVs (state_* takes
   precedence over county_* for country/USA) and removes live rows already
   present in the retained historical baseline so every
   (observationDate, observationAbout, variableMeasured) key is unique across
   all output_files/*.csv inputs.
"""

import argparse
import csv
import io
import math
import os
from pathlib import Path
import sys
import tempfile

_CODEDIR = os.path.dirname(os.path.abspath(__file__))
_UTIL_DIR = os.path.abspath(os.path.join(_CODEDIR, "../../util"))
if _UTIL_DIR not in sys.path:
    sys.path.insert(1, _UTIL_DIR)

from absl import logging
import file_util

DEFAULT_HISTORICAL_GCS_DIR = (
    "gs://unresolved_mcf/dartmouth_atlas_medicare/historical")
DEFAULT_OUTPUT_DIR = os.path.join(_CODEDIR, "output_files")

HISTORICAL_CSVS: tuple[str, ...] = (
    "dartmouth_atlas_medicare_historical_1999_2016.csv", )

# Precedence order for cross-SVP deduplication: state-level tables win over
# county-level tables when both emit country/USA observations.
SVP_OUTPUT_PRIORITY: tuple[str, ...] = (
    "dartmouth_state_stdprices.csv",
    "dartmouth_county_stdprices.csv",
    "dartmouth_state_hedis.csv",
    "dartmouth_county_hedis.csv",
    "dartmouth_hsa_mortality.csv",
)

OUTPUT_COLUMNS: list[str] = [
    "observationDate",
    "observationAbout",
    "variableMeasured",
    "value",
    "observationPeriod",
]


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


def _strip_namespace_prefix(value: str) -> str:
    """Strips whitespace, quotes, and leading dcid:/dcs: prefixes."""
    cleaned = (value or "").strip().strip('"').strip("'").strip()
    for prefix in ("dcid:", "dcs:"):
        if cleaned.startswith(prefix):
            cleaned = cleaned[len(prefix):].strip()
    return cleaned


def _parse_positive_float(raw_value: str) -> float | None:
    """Parses a finite non-negative float from a CSV value cell."""
    cleaned = (raw_value or "").strip().replace(",", "").replace("$", "")
    if not cleaned:
        return None
    try:
        parsed = float(cleaned)
    except ValueError:
        return None
    if not math.isfinite(parsed) or parsed < 0:
        return None
    return parsed


def copy_historical_files_from_gcs(
    historical_gcs_dir: str,
    output_dir: str | Path,
) -> list[Path]:
    """Copies consolidated historical CSVs into output_dir (no custom TMCF)."""
    if not historical_gcs_dir:
        return []
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    gcs_base = historical_gcs_dir.rstrip("/")
    copied_paths: list[Path] = []
    for fname in HISTORICAL_CSVS:
        src_path = f"{gcs_base}/{fname}"
        dst_path = out_dir / fname
        if (not src_path.startswith("gs://") and os.path.abspath(src_path)
                == os.path.abspath(str(dst_path))):
            logging.info(
                "Historical CSV already present at %s; skipping self-copy",
                dst_path)
            copied_paths.append(dst_path)
            continue
        logging.info("Copying historical CSV from %s to %s", src_path,
                     dst_path)
        file_util.file_copy(src_path, str(dst_path))
        copied_paths.append(dst_path)
    return copied_paths


def should_supersede_historical_row(
    year: str,
    place: str,
    sv: str,
    raw_value: str,
    live_keys: set[tuple[str, str, str]] | None = None,
) -> bool:
    """Returns True when a historical row is corrupted or superseded by live SVP data.

    Specifically:
    1. Drops legacy CNS TFRecord sub-service slices on dc/rn90czcrqcv06 where
       value < $1,000 (comma-quoted >= $1,000 Total values were dropped during
       cl/954587569 StatPop conversion).
    2. Supersedes 2003-2009 5-digit county Count_MedicareEnrollee rows (which
       used a 20% sample in legacy tables) whenever the unified 100% count is
       present in live_keys, while preserving retired counties absent from live
       archives.
    """
    if sv == "dc/rn90czcrqcv06":
        parsed = _parse_positive_float(raw_value)
        if parsed is None or parsed < 1000.0:
            return True
    if (live_keys is not None and sv == "Count_MedicareEnrollee"
            and "2003" <= year <= "2009" and place.startswith("geoId/")
            and len(place) == 11 and (year, place, sv) in live_keys):
        return True
    return False


def collect_svp_observation_keys(
        svp_csv_paths: list[Path]) -> set[tuple[str, str, str]]:
    """Collects bare (year, place, sv) keys across SVP output CSVs."""
    keys: set[tuple[str, str, str]] = set()
    for csv_path in svp_csv_paths:
        with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            for row in reader:
                year = _strip_namespace_prefix(row.get("observationDate", ""))
                place = _strip_namespace_prefix(row.get(
                    "observationAbout", ""))
                sv = _strip_namespace_prefix(row.get("variableMeasured", ""))
                if year and place and sv:
                    keys.add((year, place, sv))
    return keys


def prune_historical_csvs(
    historical_csv_paths: list[Path],
    live_keys: set[tuple[str, str, str]] | None = None,
) -> set[tuple[str, str, str]]:
    """Prunes corrupted/superseded rows from staged historical CSVs and returns kept keys."""
    retained_keys: set[tuple[str, str, str]] = set()
    for csv_path in historical_csv_paths:
        retained_rows: list[list[str]] = []
        superseded = 0
        with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            fieldnames = list(reader.fieldnames or OUTPUT_COLUMNS)
            for row in reader:
                year = _strip_namespace_prefix(row.get("observationDate", ""))
                place = _strip_namespace_prefix(row.get(
                    "observationAbout", ""))
                sv = _strip_namespace_prefix(row.get("variableMeasured", ""))
                raw_val = row.get("value", "")
                if should_supersede_historical_row(
                        year=year,
                        place=place,
                        sv=sv,
                        raw_value=raw_val,
                        live_keys=live_keys,
                ):
                    superseded += 1
                    continue
                if year and place and sv:
                    retained_keys.add((year, place, sv))
                retained_rows.append([row.get(col, "") for col in fieldnames])
        if superseded > 0:
            buf = io.StringIO()
            writer = csv.writer(buf, lineterminator="\n")
            writer.writerow(fieldnames)
            writer.writerows(retained_rows)
            atomic_write_bytes(csv_path, buf.getvalue().encode("utf-8"))
            logging.info(
                "Pruned %d superseded/corrupted row(s) from staged %s "
                "(retained %d rows)",
                superseded,
                csv_path,
                len(retained_rows),
            )
    logging.info("Retained %d historical observation keys from %d file(s)",
                 len(retained_keys), len(historical_csv_paths))
    return retained_keys


def deduplicate_svp_csvs(
    svp_csv_paths: list[Path],
    historical_keys: set[tuple[str, str, str]],
) -> dict[str, tuple[int, int]]:
    """Removes historical and cross-file duplicate keys from SVP CSVs in priority order."""
    seen_keys: set[tuple[str, str, str]] = set(historical_keys)
    stats: dict[str, tuple[int, int]] = {}

    for csv_path in svp_csv_paths:
        kept_rows: list[list[str]] = []
        dropped = 0
        with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            fieldnames = list(reader.fieldnames or OUTPUT_COLUMNS)
            for row in reader:
                year = _strip_namespace_prefix(row.get("observationDate", ""))
                place = _strip_namespace_prefix(row.get(
                    "observationAbout", ""))
                sv = _strip_namespace_prefix(row.get("variableMeasured", ""))
                key = (year, place, sv)
                if key in seen_keys:
                    dropped += 1
                    continue
                if year and place and sv:
                    seen_keys.add(key)
                kept_rows.append([row.get(col, "") for col in fieldnames])
        if dropped > 0:
            buf = io.StringIO()
            writer = csv.writer(buf, lineterminator="\n")
            writer.writerow(fieldnames)
            writer.writerows(kept_rows)
            atomic_write_bytes(csv_path, buf.getvalue().encode("utf-8"))
        stats[csv_path.name] = (len(kept_rows), dropped)
        logging.info(
            "Reconciled %s: kept=%d, dropped_duplicate_or_historical=%d",
            csv_path.name,
            len(kept_rows),
            dropped,
        )
    return stats


def reconcile_outputs(
    output_dir: Path,
    historical_gcs_dir: str = DEFAULT_HISTORICAL_GCS_DIR,
) -> dict[str, tuple[int, int]]:
    """Stages/prunes historical baseline and deduplicates SVP CSV outputs."""
    svp_csvs = [
        output_dir / fname for fname in SVP_OUTPUT_PRIORITY
        if (output_dir / fname).exists()
    ]
    if not svp_csvs:
        raise RuntimeError(
            f"No stat_var_processor output CSVs found in {output_dir}; "
            f"expected one or more of {SVP_OUTPUT_PRIORITY}")

    live_keys = collect_svp_observation_keys(svp_csvs)
    historical_keys: set[tuple[str, str, str]] = set()
    if historical_gcs_dir:
        copied_csvs = copy_historical_files_from_gcs(
            historical_gcs_dir=historical_gcs_dir,
            output_dir=output_dir,
        )
        historical_keys = prune_historical_csvs(
            copied_csvs,
            live_keys=live_keys,
        )

    return deduplicate_svp_csvs(svp_csvs, historical_keys)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parses CLI arguments for post-SVP historical reconciliation."""
    parser = argparse.ArgumentParser(
        description=
        "Reconciles Dartmouth Atlas SVP CSVs with historical baseline.")
    parser.add_argument(
        "--output_dir",
        default=DEFAULT_OUTPUT_DIR,
        help="Directory containing stat_var_processor output CSVs.",
    )
    parser.add_argument(
        "--historical_gcs_dir",
        default=DEFAULT_HISTORICAL_GCS_DIR,
        help=("GCS or local directory containing the consolidated 1999-2016 "
              "historical CSV file. Pass empty string to skip historical "
              "baseline copy/dedup."),
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    logging.set_verbosity(logging.INFO)
    args = parse_args(argv)
    reconcile_outputs(
        output_dir=Path(args.output_dir),
        historical_gcs_dir=args.historical_gcs_dir,
    )


if __name__ == "__main__":
    main()
