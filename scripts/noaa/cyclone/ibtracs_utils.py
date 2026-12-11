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

import os
import sys
import threading
import zipfile

from absl import logging
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(_SCRIPT_DIR)))
if _REPO_ROOT not in sys.path:
    sys.path.append(_REPO_ROOT)
_UTIL_DIR = os.path.join(_REPO_ROOT, "util")
if _UTIL_DIR not in sys.path:
    sys.path.append(_UTIL_DIR)

from util import dc_api_wrapper
from util import file_util

# Default NOAA IBTrACS v04r01 download URLs.
DEFAULT_IBTRACS_CSV_URL = (
    "https://www.ncei.noaa.gov/data/"
    "international-best-track-archive-for-climate-stewardship-ibtracs/"
    "v04r01/access/csv/ibtracs.ALL.list.v04r01.csv")
DEFAULT_IBTRACS_SHAPEFILE_ZIP_URL = (
    "https://www.ncei.noaa.gov/data/"
    "international-best-track-archive-for-climate-stewardship-ibtracs/"
    "v04r01/access/shapefile/IBTrACS.ALL.list.v04r01.lines.zip")

# Default GCS path to cached latlong -> place mapping.
DEFAULT_LATLON_CACHE = (
    "gs://datcom-import-cache/cyclone/ibtracs_latlon2place_cache_new.csv")

# Mapping of IBTrACS "BASIN" to the basins they represent.
_BASINS = {
    "WP": "WesternNorthPacific",
    "SI": "SouthIndian",  # includes Western Australia (WA)
    "EP": "EasternNorthPacific",  # includes Central Pacific (CP)
    "NI": "NorthIndian",  # includes Bay of Bengal (BB) and Arabian Sea (AS)
    "SA": "SouthAtlantic",
    "NA": "NorthAtlantic",
    "SP": "SouthernPacific",  # includes Eastern Australia (EA)
    "MM": "Missing",
}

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


def reformat_date(date: str) -> str:
    """Reformats IBTrACS dates into ISO 8601 compatible dates."""
    return date.strip().replace(" ", "T")


def download_file(url: str,
                  output_path: str,
                  extract_dir: str = "",
                  timeout: int = 120) -> str:
    """Downloads a file from a URL with retry logic and optionally unzips it."""
    if os.path.dirname(output_path):
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
    logging.info("Downloading %s to %s", url, output_path)
    session = requests.Session()
    retries = Retry(
        total=3,
        backoff_factor=2,
        status_forcelist=[429, 500, 502, 503, 504],
    )
    session.mount("https://", HTTPAdapter(max_retries=retries))
    session.mount("http://", HTTPAdapter(max_retries=retries))
    with session.get(url, stream=True, timeout=timeout) as response:
        response.raise_for_status()
        with open(output_path, "wb") as out_f:
            for chunk in response.iter_content(chunk_size=1024 * 1024):
                if chunk:
                    out_f.write(chunk)
    logging.info("Finished downloading %s", output_path)
    if extract_dir and output_path.endswith(".zip"):
        os.makedirs(extract_dir, exist_ok=True)
        logging.info("Extracting %s into %s", output_path, extract_dir)
        with zipfile.ZipFile(output_path, "r") as zf:
            zf.extractall(extract_dir)
    return output_path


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
        self._updated = False

        if cache_file:
            self._load_cache(cache_file)

    def _load_cache(self, cache_file: str) -> None:
        """Loads cached lat/lng -> DCIDs mappings from local or GCS file."""
        try:
            if not file_util.file_get_matching(cache_file):
                logging.warning("Cache file %s not found; starting empty.",
                                cache_file)
                return
            with file_util.FileIO(cache_file, "r", encoding="utf-8") as cf:
                for line in cf:
                    parts = line.strip().split(",")
                    if len(parts) < 2:
                        continue
                    latlng = f"{parts[0]},{parts[1]}"
                    self._latlng2place[latlng] = [p for p in parts[2:] if p]
            logging.info("Loaded %d entries from place cache %s",
                         len(self._latlng2place), cache_file)
        except Exception as exc:  # pylint: disable=broad-except
            logging.warning("Failed to load place cache %s: %s", cache_file,
                            exc)

    def save_cache(self) -> None:
        """Writes updated cache entries back to local or GCS cache file."""
        if not self._updated or not self._cache_file:
            return
        try:
            with file_util.FileIO(self._cache_file, "w",
                                  encoding="utf-8") as cf:
                for latlng, dcids in self._latlng2place.items():
                    if dcids:
                        cf.write(f"{latlng},{','.join(dcids)}\n")
                    else:
                        cf.write(f"{latlng}\n")
            self._updated = False
            logging.info("Saved %d entries to place cache %s",
                         len(self._latlng2place), self._cache_file)
        except Exception as exc:  # pylint: disable=broad-except
            logging.warning("Failed to save place cache %s: %s",
                            self._cache_file, exc)

    def _resolve_via_dc_api(self, lat: float, lng: float) -> list[str]:
        """Resolves a single (lat, lng) coordinate using the Data Commons API."""
        resp = dc_api_wrapper.dc_api_resolve_latlng([{
            "latitude": lat,
            "longitude": lng
        }])
        key = f"{lat}{lng}"
        entity = resp.get(key, {}) if resp else {}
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

    def resolve(self, lat: float, lng: float) -> list[str]:
        """Returns containing place DCIDs for (lat, lng)."""
        latlng = f"{lat},{lng}"
        with self._lock:
            if latlng in self._latlng2place:
                return self._latlng2place[latlng]
        if self._cache_only:
            return []
        dcids = self._resolve_via_dc_api(lat, lng)
        if not dcids:
            raise LookupError(f"Could not resolve ({lat}, {lng}) to DCID")
        with self._lock:
            self._latlng2place[latlng] = dcids
            self._updated = True
        return dcids
