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
"""Utility and constants for IBTrACS CSV and shapefile to MCF processing."""

from collections.abc import Iterable
import csv
import glob
import os
import sys
import threading

from absl import logging

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(_SCRIPT_DIR)))
if _REPO_ROOT not in sys.path:
    sys.path.append(_REPO_ROOT)
_UTIL_DIR = os.path.join(_REPO_ROOT, "util")
if _UTIL_DIR not in sys.path:
    sys.path.append(_UTIL_DIR)

from util import dc_api_wrapper
from util import file_util

# Default GCS path to cached latlong -> place mapping.
DEFAULT_LATLON_CACHE = (
    "gs://unresolved_mcf/cyclone/ibtracs_latlon2place_cache_new.csv")

_RESOLVE_BATCH_SIZE = 50

# Mapping of IBTrACS (Basin, Subbasin) shorthand to the basins they represent.
_ALL_BASINS = {
    ("WP", "MM"): "WesternNorthPacific",
    ("SI", "MM"): "SouthIndian",
    ("SP", "MM"): "SouthernPacific",
    ("EP", "MM"): "EasternNorthPacific",
    ("NI", "MM"): "NorthIndian",
    ("SA", "MM"): "SouthAtlantic",
    ("NA", "MM"): "NorthAtlantic",
    (None, "CS"): "CaribbeanSea",
    (None, "GM"): "GulfOfMexico",
    ("SI", "WA"): "WesternAustralia",
    ("NI", "BB"): "BayOfBengal",
    ("SP", "EA"): "EasternAustralia",
    ("NI", "AS"): "ArabianSea",
    ("EP", "CP"): "CentralPacific",
}

# Mapping of IBTrACS "NATURE" to storm type they represent.
_HURR = {
    "TS": "TropicalStorm",  # TD < 34 knots; TS 34-63 knots; HU > 64 knots
    "ET": "ExtratropicalCyclone",  # ET always
    "SS": "SubtropicalStorm",  # SD < 34 knots; SS > 34 knots
    "DS": "TropicalDisturbance",
    "NR": "NotReported",
    "MX": "MixtureOfContradictingReports",
}

# International weather agencies that IBTrACS sources from.
_AGENCIES = [
    "WMO",
    "USA",
    "TOKYO",
    "CMA",
    "HKO",
    "NEWDELHI",
    "REUNION",
    "BOM",
    "NADI",
    "WELLINGTON",
    "DS824",
    "TD9636",
    "TD9635",
    "NEUMANN",
    "MLC",
]

# Dominant place types corresponding to administrative_area2,
# administrative_area1, and country in Data Commons.
_ALLOWED_PLACE_TYPES = frozenset({
    "Country",
    "State",
    "County",
    "AdministrativeArea1",
    "AdministrativeArea2",
    "EurostatNUTS1",
    "EurostatNUTS2",
    "EurostatNUTS3",
})

# Normalized IBTrACS TRACK_TYPE -> Data Commons IBTrACS_CycloneTrackTypeEnum.
_TRACK_TYPE_ENUM = {
    "main": "IBTrACS_MainCycloneTrack",
    "provisional": "IBTrACS_ProvisionalCycloneTrack",
    "us-provisional": "IBTrACS_ProvisionalCycloneTrack",
    "provisional_spur": "IBTrACS_ProvisionalSpurCycloneTrack",
    "spur": "IBTrACS_SpurCycloneTrack",
    "spur-merge": "IBTrACS_SpurCycloneTrack",
    "spur-split": "IBTrACS_SpurCycloneTrack",
    "spur-other": "IBTrACS_SpurCycloneTrack",
}


def reformat_date(date: str) -> str:
    """Reformats IBTrACS dates into ISO 8601 compatible dates."""
    return date.strip().replace(" ", "T")


def track_type_measurement_method(track_type: str) -> str:
    """Maps an IBTrACS TRACK_TYPE value to a valid schema measurementMethod."""
    cleaned = track_type.strip()
    enum_val = _TRACK_TYPE_ENUM.get(cleaned.lower())
    if enum_val:
        return f"dcs:{enum_val}"
    return f"dcs:IBTrACS_{cleaned.title()}CycloneTrack"


def _extract_allowed_dcids(entity: dict) -> list[str]:
    places = entity.get("places", [])
    dcids = []
    for candidate in places:
        dcid = candidate.get("dcid")
        dominant_type = candidate.get("dominantType")
        if dcid and (not dominant_type or
                     dominant_type in _ALLOWED_PLACE_TYPES):
            dcids.append(dcid)
    if not dcids and entity.get("placeDcids") and not places:
        dcids = list(entity["placeDcids"])
    return dcids


class PlaceResolver:
    """Resolves (lat, lng) coordinates to containing Data Commons place DCIDs.

    Reads and writes a CSV cache of the form `lat,lng,dcid1,dcid2,...` (stored
    either locally or on GCS) and falls back to the Data Commons coordinate
    resolution API on cache misses when `cache_only=False`.
    """

    def __init__(self, cache_file: str = "", cache_only: bool = False):
        self._cache_file = cache_file
        self._cache_only = cache_only
        self._lock = threading.Lock()
        self._latlng2place: dict[str, list[str]] = {}
        self._dirty_entries: dict[str, list[str]] = {}

        if cache_file:
            self._latlng2place = self._read_cache_file(cache_file)

    @staticmethod
    def _read_cache_file(cache_file: str) -> dict[str, list[str]]:
        """Loads cached lat/lng -> DCIDs mappings from local or GCS file."""
        entries: dict[str, list[str]] = {}
        try:
            if not file_util.file_get_matching(cache_file):
                logging.warning("Cache file %s not found; starting empty.",
                                cache_file)
                return entries
            with file_util.FileIO(cache_file, "r", encoding="utf-8") as cf:
                for line in cf:
                    parts = line.strip().split(",")
                    if len(parts) < 2:
                        continue
                    latlng = f"{parts[0]},{parts[1]}"
                    entries[latlng] = [p for p in parts[2:] if p]
            logging.info("Loaded %d entries from place cache %s", len(entries),
                         cache_file)
        except Exception as exc:  # pylint: disable=broad-except
            logging.warning("Failed to load place cache %s: %s", cache_file,
                            exc)
        return entries

    def save_cache(self) -> None:
        """Merges and writes newly resolved entries back to local or GCS cache."""
        with self._lock:
            if not self._dirty_entries or not self._cache_file:
                return
            dirty_copy = dict(self._dirty_entries)

        merged: dict[str, list[str]] = {}
        if file_util.file_get_matching(self._cache_file):
            merged.update(self._read_cache_file(self._cache_file))
        with self._lock:
            merged.update(self._latlng2place)
            merged.update(dirty_copy)

        try:
            with file_util.FileIO(self._cache_file, "w",
                                  encoding="utf-8") as cf:
                for latlng, dcids in merged.items():
                    if dcids:
                        cf.write(f"{latlng},{','.join(dcids)}\n")
                    else:
                        cf.write(f"{latlng}\n")
            with self._lock:
                self._latlng2place = merged
                self._dirty_entries.clear()
            logging.info("Saved %d entries to place cache %s", len(merged),
                         self._cache_file)
        except Exception as exc:  # pylint: disable=broad-except
            logging.warning("Failed to save place cache %s: %s",
                            self._cache_file, exc)

    def _resolve_batch_via_dc_api(
            self, batch: list[tuple[float, float]]) -> dict[str, list[str]]:
        """Resolves a batch of (lat, lng) coordinates using the Data Commons API."""
        payload = [{"latitude": lat, "longitude": lng} for lat, lng in batch]
        resp = dc_api_wrapper.dc_api_resolve_latlng(payload,
                                                    return_v1_response=True)
        resolved: dict[str, list[str]] = {
            f"{lat},{lng}": [] for lat, lng in batch
        }
        if not resp:
            return resolved
        if "placeCoordinates" in resp:
            for entity in resp.get("placeCoordinates", []):
                lat = entity.get("latitude")
                lng = entity.get("longitude")
                if lat is None or lng is None:
                    continue
                latlng = f"{float(lat)},{float(lng)}"
                if latlng in resolved:
                    resolved[latlng] = _extract_allowed_dcids(entity)
        else:
            for lat, lng in batch:
                entity = resp.get(f"{lat}{lng}", {})
                resolved[f"{lat},{lng}"] = _extract_allowed_dcids(entity)
        return resolved

    def prefetch(self, coords: Iterable[tuple[float, float]]) -> None:
        """Batch-resolves any uncached (lat, lng) coordinates via the DC API."""
        if self._cache_only:
            return
        uncached: list[tuple[float, float]] = []
        seen: set[str] = set()
        with self._lock:
            for lat, lng in coords:
                lat_f = float(lat)
                lng_f = float(lng)
                latlng = f"{lat_f},{lng_f}"
                if latlng not in self._latlng2place and latlng not in seen:
                    seen.add(latlng)
                    uncached.append((lat_f, lng_f))

        for start in range(0, len(uncached), _RESOLVE_BATCH_SIZE):
            batch = uncached[start:start + _RESOLVE_BATCH_SIZE]
            try:
                batch_results = self._resolve_batch_via_dc_api(batch)
            except Exception as exc:  # pylint: disable=broad-except
                logging.error(
                    "DC coordinate resolution failed for batch of %d coords: %s",
                    len(batch),
                    exc,
                )
                continue
            with self._lock:
                for latlng, dcids in batch_results.items():
                    self._latlng2place[latlng] = dcids
                    self._dirty_entries[latlng] = dcids

    def resolve(self, lat: float, lng: float) -> list[str]:
        """Returns containing place DCIDs for (lat, lng)."""
        lat_f = float(lat)
        lng_f = float(lng)
        latlng = f"{lat_f},{lng_f}"
        with self._lock:
            if latlng in self._latlng2place:
                return self._latlng2place[latlng]
        if self._cache_only:
            return []
        self.prefetch([(lat_f, lng_f)])
        with self._lock:
            return self._latlng2place.get(latlng, [])


def resolve_csv_input_file(input_file: str, input_dir: str) -> str:
    """Resolves the input IBTrACS CSV path or raises FileNotFoundError."""
    if not input_file and input_dir:
        matches = sorted(glob.glob(os.path.join(input_dir, "ibtracs*.csv")))
        input_file = (matches[-1] if matches else os.path.join(
            input_dir, "ibtracs.ALL.list.v04r01.csv"))
    if not os.path.exists(input_file):
        raise FileNotFoundError(
            f"Input IBTrACS CSV not found: {input_file}. "
            "Download it via util/download_util_script.py first.")
    return input_file


def parse_agency_int(row: dict[str, str], suffix: str) -> int | None:
    """Returns the first non-negative integer value across agencies for `suffix`."""
    for agency in _AGENCIES:
        val_text = row.get(f"{agency}_{suffix}", "").strip()
        try:
            val = int(val_text)
        except ValueError:
            continue
        if val >= 0:
            return val
    return None


def prefetch_landfall_coords(in_path: str, place_map: PlaceResolver) -> None:
    """Batch-resolves unique landfall coordinates from an IBTrACS CSV."""
    coords: list[tuple[float, float]] = []
    skip = True
    with open(in_path, "r", encoding="utf-8") as in_f:
        for row in csv.DictReader(in_f):
            if skip:
                skip = False
                continue
            if _HURR.get(row["NATURE"]) and int(row["DIST2LAND"]) == 0:
                lat = float(row["LAT"].strip())
                lon = float(row["LON"].strip())
                coords.append((lat, lon - 360 if lon > 180 else lon))
    if coords:
        place_map.prefetch(coords)
