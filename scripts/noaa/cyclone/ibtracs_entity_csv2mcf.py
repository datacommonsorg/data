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
"""Script to import entities for IBTrACS hurricane/cyclone data."""

import csv
import glob
import os
import sys

from absl import app
from absl import flags
from absl import logging

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.append(_SCRIPT_DIR)

from ibtracs_utils import _AGENCIES
from ibtracs_utils import _ALL_BASINS
from ibtracs_utils import _HURR
from ibtracs_utils import DEFAULT_IBTRACS_CSV_URL
from ibtracs_utils import DEFAULT_LATLON_CACHE
from ibtracs_utils import PlaceResolver
from ibtracs_utils import download_file
from ibtracs_utils import reformat_date

_FLAGS = flags.FLAGS


def _define_flags() -> None:
    flags.DEFINE_string(
        "entity_input_url",
        DEFAULT_IBTRACS_CSV_URL,
        "URL to download IBTrACS CSV file from if input file is not present.",
    )
    flags.DEFINE_string(
        "entity_input_file",
        "gcs_output/source_files/ibtracs.ALL.list.v04r01.csv",
        "Path to input IBTrACS CSV file.",
    )
    flags.DEFINE_string(
        "entity_input_dir",
        "gcs_output/source_files/",
        "Directory of input file (used if entity_input_file is empty).",
    )
    flags.DEFINE_string(
        "entity_output_path",
        "gcs_output/output/",
        "Directory to write MCF output.",
    )
    flags.DEFINE_string(
        "entity_latlon_map",
        DEFAULT_LATLON_CACHE,
        "Path (local or gs://) to the CSV caching latlon to place map.",
    )
    flags.DEFINE_boolean(
        "entity_cache_only",
        False,
        ("If False, PlaceResolver will issue DC API calls for reverse "
         "geocoding on cache misses. If True, it will only reference "
         "entity_latlon_map."),
    )


class Processor:
    """Class to process the CSV file into entity MCF files."""

    def __init__(self, in_path: str, out_path: str, place_map: PlaceResolver):
        self._in_path = in_path
        self._out_path = out_path
        self._place_map = place_map

    def __enter__(self):
        if os.path.dirname(self._out_path):
            os.makedirs(os.path.dirname(self._out_path), exist_ok=True)
        self._in_file = open(self._in_path, "r", encoding="utf-8")
        self._out_file = open(self._out_path, "w", encoding="utf-8")
        return self

    def __exit__(self, exc_type, exc_value, exc_traceback):
        self._in_file.close()
        self._out_file.close()

    def _emit_storm_node(
        self,
        sid,
        start_date,
        end_date,
        speed,
        pres,
        max_line,
        landfall,
        landfall_lat,
        landfall_lon,
        first_recorded_lat,
        first_recorded_lon,
    ):
        """Writes MCF for summary storm node."""
        node_dcid = "cyclone/ibtracs_" + sid
        basin = _ALL_BASINS.get((max_line["BASIN"], max_line["SUBBASIN"]))
        name = max_line["NAME"].strip().title().replace(" ", "")
        if name == "Not_Named":
            if basin:
                name = f"Unnamed {basin} Cyclone ({sid})"
            else:
                name = f"Unnamed Cyclone ({sid})"

        htype = _HURR.get(max_line["NATURE"])
        location_str = ""
        if not htype:
            htype = "NotReported"

        locations = set()
        for lat, lon in landfall:
            try:
                for geo in self._place_map.resolve(lat, lon):
                    locations.add(geo)
            except Exception:  # pylint: disable=broad-except
                logging.error("Unresolved lat long: %s, %s", lat, lon)

        node = [
            "Node: dcid:" + node_dcid,
            f'name: "{name.strip()}"',
            f'startDate: "{reformat_date(start_date)}"',
            f'endDate: "{reformat_date(end_date)}"',
            "typeOf: dcs:CycloneEvent",
        ]
        if speed:
            node.append(f"maxWindSpeed: [Knot {speed}]")
        if pres is not None:
            node.append(f"minPressure: [Millibar {pres}]")
        if htype != "NotReported" and htype != "MixtureOfContradictingReports":
            node.append("maxClassification: dcs:" + htype)
        if locations:
            node.append("affectedPlace: dcid:" +
                        ", dcid:".join(sorted(locations)))
        if landfall_lat is not None:
            location_str = f"location: [LatLong {landfall_lat} {landfall_lon}]"
        else:
            # If the storm did not make landfall, associate it with first lat
            # long recorded for the storm.
            location_str = (
                f"location: [LatLong {first_recorded_lat} {first_recorded_lon}]"
            )
        if basin:
            location_str += ", dcid:oceanicBasin/" + basin
        node.append(location_str)
        node.append("\n")
        self._out_file.write("\n".join(node))

    def process_file(self):
        """Reads CSV file and writes MCF."""
        storm_id = ""
        max_line = None
        max_speed = 0
        min_pres = None
        landfall = []
        start_date = None
        end_date = None
        landfall_lat = None
        landfall_lon = None
        first_recorded_lat = None
        first_recorded_lon = None

        skip = True  # Just skip first row (units)

        for row in csv.DictReader(self._in_file):
            if skip:
                skip = False
                continue
            if row["SID"] != storm_id:  # new storm
                # First, write the previous storm with its max stats.
                if max_line:
                    self._emit_storm_node(
                        storm_id,
                        start_date,
                        end_date,
                        max_speed,
                        min_pres,
                        max_line,
                        landfall,
                        landfall_lat,
                        landfall_lon,
                        first_recorded_lat,
                        first_recorded_lon,
                    )
                # Reset the params.
                storm_id = row["SID"]
                start_date = None
                end_date = None
                max_line = None
                max_speed = 0
                min_pres = None
                landfall_lat = None
                landfall_lon = None
                first_recorded_lat = None
                first_recorded_lon = None
                landfall = []
            htype = _HURR.get(
                row["NATURE"])  # Only keep records with valid type
            if not htype:
                continue
            windspeed = None
            for agency in _AGENCIES:
                windspeed_text = row[agency + "_WIND"].strip()
                try:
                    windspeed = int(windspeed_text)
                    break  # success if we got an int
                except ValueError:
                    windspeed = None
                    continue
            if windspeed and windspeed >= max_speed:
                max_line = row
                max_speed = windspeed
            pressure = None
            for agency in _AGENCIES:
                try:
                    pressure = row[agency + "_PRES"].strip()
                    pressure = int(pressure)
                    if min_pres is None or pressure <= min_pres:
                        min_pres = pressure
                    break  # success if we got an int
                except ValueError:
                    continue
            end_date = row["ISO_TIME"]  # keep pushing back end_date
            if not start_date:
                start_date = row["ISO_TIME"]
            lat = float(row["LAT"].strip())
            lon = float(row["LON"].strip())
            if lon > 180:
                lon = lon - 360
            if first_recorded_lat is None:
                first_recorded_lat, first_recorded_lon = lat, lon
            if int(row["DIST2LAND"]) == 0:
                landfall.append((lat, lon))
                if landfall_lat is None:
                    landfall_lat, landfall_lon = lat, lon

        # Covers the very last storm's max stats.
        if max_line:
            self._emit_storm_node(
                storm_id,
                start_date,
                end_date,
                max_speed,
                min_pres,
                max_line,
                landfall,
                landfall_lat,
                landfall_lon,
                first_recorded_lat,
                first_recorded_lon,
            )


def processor_fn(
    input_file: str,
    output_dir: str,
    latlong_map: str = DEFAULT_LATLON_CACHE,
    cache_only: bool = False,
) -> None:
    """Processes an IBTrACS CSV file and writes ibtracs_entity.mcf."""
    place_map = PlaceResolver(cache_file=latlong_map, cache_only=cache_only)
    output_path = os.path.join(output_dir, "ibtracs_entity.mcf")
    with Processor(input_file, output_path, place_map) as processor:
        processor.process_file()
    place_map.save_cache()


def _resolve_input_file(input_file: str, input_dir: str, input_url: str) -> str:
    if not input_file and input_dir:
        matches = sorted(glob.glob(os.path.join(input_dir, "ibtracs*.csv")))
        if matches:
            input_file = matches[-1]
        else:
            input_file = os.path.join(input_dir, "ibtracs.ALL.list.v04r01.csv")
    if not os.path.exists(input_file) and input_url:
        download_file(input_url, input_file)
    return input_file


def main(argv: list[str]) -> None:
    if len(argv) > 1:
        raise app.UsageError("Too many command-line arguments.")
    processor_fn(
        input_file=_resolve_input_file(
            _FLAGS.entity_input_file,
            _FLAGS.entity_input_dir,
            _FLAGS.entity_input_url,
        ),
        output_dir=_FLAGS.entity_output_path,
        latlong_map=_FLAGS.entity_latlon_map,
        cache_only=_FLAGS.entity_cache_only,
    )


if __name__ == "__main__":
    _define_flags()
    app.run(main)
