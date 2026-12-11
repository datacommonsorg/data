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
"""Script to import stats for IBTrACS hurricane/cyclone data."""

import collections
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
from ibtracs_utils import _HURR
from ibtracs_utils import DEFAULT_IBTRACS_CSV_URL
from ibtracs_utils import DEFAULT_LATLON_CACHE
from ibtracs_utils import PlaceResolver
from ibtracs_utils import download_file
from ibtracs_utils import reformat_date

_FLAGS = flags.FLAGS


def _define_flags() -> None:
    flags.DEFINE_string(
        "stats_input_url",
        DEFAULT_IBTRACS_CSV_URL,
        "URL to download IBTrACS CSV file from if input file is not present.",
    )
    flags.DEFINE_string(
        "stats_input_file",
        "gcs_output/source_files/ibtracs.ALL.list.v04r01.csv",
        "Path to input IBTrACS CSV file.",
    )
    flags.DEFINE_string(
        "stats_input_dir",
        "gcs_output/source_files/",
        "Directory of input file (used if stats_input_file is empty).",
    )
    flags.DEFINE_string(
        "stats_output_dir",
        "gcs_output/output/",
        "Directory to write MCF output.",
    )
    flags.DEFINE_string(
        "stats_latlon_map",
        DEFAULT_LATLON_CACHE,
        "Path (local or gs://) to the CSV caching latlon to place map.",
    )
    flags.DEFINE_boolean(
        "stats_cache_only",
        False,
        ("If False, PlaceResolver will issue DC API calls for reverse "
         "geocoding on cache misses. If True, it will only reference "
         "stats_latlon_map."),
    )


class Processor:
    """Class to process the CSV file into stats MCF files."""

    def __init__(self, in_path: str, out_path: str, place_map: PlaceResolver):
        self._in_path = in_path
        self._out_path = out_path
        self._place_map = place_map

        # dict[str, dict[str, list[str]]] that maps geo -> year -> storm type
        self._hurr_counts_geo_year = collections.defaultdict(
            lambda: collections.defaultdict(list))

        # dict[str, dict[str, list[str]]] that maps geo -> month -> storm type
        self._hurr_counts_geo_month = collections.defaultdict(
            lambda: collections.defaultdict(list))

    def __enter__(self):
        if os.path.dirname(self._out_path):
            os.makedirs(os.path.dirname(self._out_path), exist_ok=True)
        self._in_file = open(self._in_path, "r", encoding="utf-8")
        self._out_file = open(self._out_path, "w", encoding="utf-8")
        return self

    def __exit__(self, exc_type, exc_value, exc_traceback):
        self._in_file.close()
        self._out_file.close()

    def _write_obs(self, obs_pvs: dict[str, str], node_name: str) -> None:
        """Writes a single StatVarObs node to the output file.

        Args:
          obs_pvs: mapping of property -> value of the observation
          node_name: first line of the node's MCF entry beginning with 'Node:'
        """
        node = [node_name]
        for tpl in obs_pvs.items():
            node.append(": ".join(tpl))
        node.append("\n")
        self._out_file.write("\n".join(node))

    def _process_storm(self, max_line, landfall):
        """Processes storms for aggregating counts.

        Resolves a storm's lat/long into DCIDs, and increments the storm counts
        for the resolved locations.

        Args:
          max_line: row in CSV containing the storm's peak entry
          landfall: list of (lat, lon) coordinates where storm made landfall
        """
        htype = _HURR.get(max_line["NATURE"])
        year = max_line["ISO_TIME"][:4]  # get YYYY from start of ISO_TIME
        month = max_line["ISO_TIME"][:7]  # get YYYY-MM from start of ISO_TIME

        if not htype:
            htype = "NotReported"

        locations = set()
        for lat, lon in landfall:
            try:
                for geo in self._place_map.resolve(lat, lon):
                    locations.add(geo)
            except Exception:  # pylint: disable=broad-except
                logging.error("Unresolved lat long: %s, %s", lat, lon)

        for geo in locations:
            self._hurr_counts_geo_year[geo][year].append(htype)
            if month:
                self._hurr_counts_geo_month[geo][month].append(htype)

    def process_file(self):
        """Reads CSV file and writes MCF."""
        storm_id = ""
        max_line = None
        max_speed = 0
        landfall = []

        skip = True  # Just skip first row (units)

        for row in csv.DictReader(self._in_file):
            if skip:
                skip = False
                continue
            if row["SID"] != storm_id:  # new storm
                # First, add previous storm to aggregated counts.
                if max_line:
                    self._process_storm(max_line, landfall)
                # Reset the params.
                storm_id = row["SID"]
                max_line = None
                max_speed = 0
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
                    pressure = int(row[agency + "_PRES"].strip())
                    break  # success if we got an int
                except ValueError:
                    pressure = None
                    continue
            cyc_dcid = "cyclone/ibtracs_" + storm_id
            obs_date = reformat_date(row["ISO_TIME"])
            lat = float(row["LAT"].strip())
            lon = float(row["LON"].strip())
            if lon > 180:
                lon = lon - 360
            if int(row["DIST2LAND"]) == 0:
                landfall.append((lat, lon))

            # Write location obs
            if lat is not None and lon is not None:
                obs_pvs = {
                    "typeOf":
                        "dcs:StatVarObservation",
                    "observationAbout":
                        "dcid:" + cyc_dcid,
                    "variableMeasured":
                        "dcs:Location_CycloneEvent",
                    "value":
                        f"[LatLong {lat} {lon}]",
                    "observationDate":
                        f'"{obs_date}"',
                    "measurementMethod":
                        (f"dcs:IBTrACS_{row['TRACK_TYPE'].title()}CycloneTrack"
                        ),
                }
                node = "Node: {}-{}-{}-{}-{}".format(cyc_dcid, "location", lat,
                                                     lon, obs_date)
                self._write_obs(obs_pvs, node)

            # Write windspeed obs
            if windspeed:
                obs_pvs = {
                    "typeOf":
                        "dcs:StatVarObservation",
                    "observationAbout":
                        "dcid:" + cyc_dcid,
                    "variableMeasured":
                        "dcs:WindSpeed_CycloneEvent",
                    "unit":
                        "dcs:Knot",
                    "value":
                        str(windspeed),
                    "observationDate":
                        f'"{obs_date}"',
                    "measurementMethod":
                        (f"dcs:IBTrACS_{row['TRACK_TYPE'].title()}CycloneTrack"
                        ),
                }
                node = "Node: {}-{}-{}-{}-{}".format(cyc_dcid, "windspeed", lat,
                                                     lon, obs_date)
                self._write_obs(obs_pvs, node)

            # Write pressure obs
            if pressure:
                obs_pvs = {
                    "typeOf":
                        "dcs:StatVarObservation",
                    "observationAbout":
                        "dcid:" + cyc_dcid,
                    "variableMeasured":
                        "dcs:BarometricPressure_CycloneEvent",
                    "unit":
                        "dcs:Millibar",
                    "value":
                        str(pressure),
                    "observationDate":
                        f'"{obs_date}"',
                    "measurementMethod":
                        (f"dcs:IBTrACS_{row['TRACK_TYPE'].title()}CycloneTrack"
                        ),
                }
                node = "Node: {}-{}-{}-{}-{}".format(cyc_dcid, "pressure", lat,
                                                     lon, obs_date)
                self._write_obs(obs_pvs, node)

            # Write dist2land obs
            obs_pvs = {
                "typeOf":
                    "dcs:StatVarObservation",
                "observationAbout":
                    "dcid:" + cyc_dcid,
                "variableMeasured":
                    "dcs:DistanceToLand_CycloneEvent",
                "unit":
                    "dcs:Kilometer",
                "value":
                    str(row["DIST2LAND"]),
                "observationDate":
                    f'"{obs_date}"',
                "measurementMethod":
                    (f"dcs:IBTrACS_{row['TRACK_TYPE'].title()}CycloneTrack"),
            }
            node = "Node: {}-{}-{}-{}-{}".format(cyc_dcid, "distanceToLand",
                                                 lat, lon, obs_date)
            self._write_obs(obs_pvs, node)

            # Write classification obs
            if (htype != "NotReported" and
                    htype != "MixtureOfContradictingReports"):
                obs_pvs = {
                    "typeOf":
                        "dcs:StatVarObservation",
                    "observationAbout":
                        "dcid:" + cyc_dcid,
                    "variableMeasured":
                        "dcs:Classification_CycloneEvent",
                    "value":
                        "dcs:" + htype,
                    "observationDate":
                        f'"{obs_date}"',
                    "measurementMethod":
                        (f"dcs:IBTrACS_{row['TRACK_TYPE'].title()}CycloneTrack"
                        ),
                }
                node = "Node: {}-{}-{}-{}-{}".format(cyc_dcid, "classification",
                                                     lat, lon, obs_date)
                self._write_obs(obs_pvs, node)

        # Covers the very last storm.
        if max_line:
            self._process_storm(max_line, landfall)

    def _emit_weather_event_counts(self, hurr_counts_geo, obs_period):
        """Writes MCF for the count of different weather events."""
        for place_dcid in hurr_counts_geo:
            if not place_dcid:
                continue
            for obs_date in hurr_counts_geo[place_dcid]:
                event_types = hurr_counts_geo[place_dcid][obs_date]
                # Emit the total number of events (Count_CycloneEvent)
                if event_types:
                    count = len(event_types)
                    obs_pvs = {
                        "typeOf": "dcs:StatVarObservation",
                        "observationAbout": "dcid:" + place_dcid,
                        "variableMeasured": "dcs:Count_CycloneEvent",
                        "value": str(count),
                        "measurementMethod": "dcs:DataCommonsAggregate",
                        "observationDate": '"%s"' % obs_date,
                        "observationPeriod": '"%s"' % obs_period,
                    }
                    node = "Node: Obs-agg-{}-{}-CycloneEvent-{}-{}".format(
                        obs_period, place_dcid, count, obs_date)
                    self._write_obs(obs_pvs, node)

                # Emit counts for each event subtype
                for etype in _HURR.values():
                    if (etype == "NotReported" or
                            etype == "MixtureOfContradictingReports"):
                        continue
                    count = event_types.count(etype)
                    if count > 0:
                        obs_pvs = {
                            "typeOf":
                                "dcs:StatVarObservation",
                            "observationAbout":
                                "dcid:" + place_dcid,
                            "variableMeasured":
                                "dcs:Count_CycloneEvent_" + etype,
                            "value":
                                str(count),
                            "measurementMethod":
                                "dcs:DataCommonsAggregate",
                            "observationDate":
                                '"%s"' % obs_date,
                            "observationPeriod":
                                '"%s"' % obs_period,
                        }
                        node = "Node: Obs-agg-{}-{}-{}-{}-{}".format(
                            obs_period, place_dcid, etype, count, obs_date)
                        self._write_obs(obs_pvs, node)

    def weather_event_yearly_counts(self) -> None:
        """Writes MCF for yearly obs of different weather events."""
        return self._emit_weather_event_counts(self._hurr_counts_geo_year,
                                               "P1Y")

    def weather_event_monthly_counts(self) -> None:
        """Writes MCF for monthly obs of different weather events."""
        return self._emit_weather_event_counts(self._hurr_counts_geo_month,
                                               "P1M")


def processor_fn(
    input_file: str,
    output_dir: str,
    latlong_map: str = DEFAULT_LATLON_CACHE,
    cache_only: bool = False,
) -> None:
    """Processes an IBTrACS CSV file and writes ibtracs_stats.mcf."""
    place_map = PlaceResolver(cache_file=latlong_map, cache_only=cache_only)
    output_path = os.path.join(output_dir, "ibtracs_stats.mcf")
    with Processor(input_file, output_path, place_map) as processor:
        processor.process_file()
        processor.weather_event_yearly_counts()
        processor.weather_event_monthly_counts()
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
            _FLAGS.stats_input_file,
            _FLAGS.stats_input_dir,
            _FLAGS.stats_input_url,
        ),
        output_dir=_FLAGS.stats_output_dir,
        latlong_map=_FLAGS.stats_latlon_map,
        cache_only=_FLAGS.stats_cache_only,
    )


if __name__ == "__main__":
    _define_flags()
    app.run(main)
