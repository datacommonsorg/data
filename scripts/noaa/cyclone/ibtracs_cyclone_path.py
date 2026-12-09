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
"""Extract GeoJSONs from IBTrACS shapefiles to get cyclone paths."""

import collections
from collections.abc import Sequence
import json
import os
import sys

from absl import app
from absl import flags
import geopandas as gpd
import pandas as pd
from shapely import geometry

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.append(_SCRIPT_DIR)

from ibtracs_utils import DEFAULT_IBTRACS_SHAPEFILE_ZIP_URL
from ibtracs_utils import download_file

_FLAGS = flags.FLAGS


def _define_flags() -> None:
    flags.DEFINE_string(
        "cyclone_path_input_url",
        DEFAULT_IBTRACS_SHAPEFILE_ZIP_URL,
        "URL to download IBTrACS lines shapefile zip archive if not present.",
    )
    flags.DEFINE_string(
        "cyclone_path_input_shapefile",
        ("gcs_output/source_files/ibtracs_all_v04r01_lines/"
         "IBTrACS.ALL.list.v04r01.lines.shp"),
        "Path to input shapefile.",
    )
    flags.DEFINE_string(
        "cyclone_path_output_path",
        "gcs_output/output/cyclone_path.csv",
        "Output CSV path (or directory) to write cyclone paths.",
    )


def extract_geodf(input_shapefile: str) -> gpd.GeoDataFrame:
    """Extracts a GeoDataFrame from the provided shapefile.

    Args:
      input_shapefile: Path to the input shapefile (.shp or .zip).

    Returns:
      A GeoDataFrame with GeoJSON features for cyclones.
    """
    return gpd.read_file(input_shapefile)


def extract_geojsons(geo_df: gpd.GeoDataFrame) -> pd.DataFrame:
    """Extracts GeoJSONs from a GeoDataFrame and returns a pandas DataFrame.

    The GeoJSONs are LineStrings associated with a Storm Identifier (SID).
    These are combined into a MultiLineString for each SID.

    Args:
      geo_df: A GeoDataFrame with cyclone line paths recorded at different
        points in time.

    Returns:
      A pandas DataFrame with columns ['SID', 'geojson'] containing a
      MultiLineString representing the path for each cyclone.
    """
    geojson_map = collections.defaultdict(list)
    if "SID" in geo_df.columns:
        for sid, geom in zip(geo_df["SID"], geo_df.geometry, strict=True):
            if geom is not None and not geom.is_empty and pd.notna(sid):
                geojson_map[sid].append(geom)
    geojson_data = []
    # Convert list of line strings to a multiline string.
    for key, line_strings in geojson_map.items():
        # Combine line strings into a MultiLineString and double-serialize so
        # the CSV cell contains an escaped MCF string literal for Data Commons
        # TMCF ingestion (see docs/formatting_tips.md).
        multiline = geometry.MultiLineString(line_strings)
        formatted_geojson = json.dumps(json.dumps(geometry.mapping(multiline)))
        geojson_data.append([key, formatted_geojson])
    result_df = pd.DataFrame(geojson_data, columns=["SID", "geojson"])
    return result_df


def process(input_file: str, output_file: str) -> None:
    """Processes an IBTrACS lines shapefile into a cyclone_path CSV."""
    if os.path.isdir(output_file) or output_file.endswith("/"):
        output_file = os.path.join(output_file, "cyclone_path.csv")
    if os.path.dirname(output_file):
        os.makedirs(os.path.dirname(output_file), exist_ok=True)
    geo_df = extract_geodf(input_file)
    gj_data = extract_geojsons(geo_df)
    gj_data["SID"] = gj_data["SID"].apply(lambda s: s if str(s).startswith(
        "cyclone/ibtracs_") else f"cyclone/ibtracs_{s}")
    # Data Commons TMCF ingestion expects backslash-escaped quotes in CSV
    # cells rather than RFC 4180 doubled quotes (see docs/formatting_tips.md).
    with open(output_file, "w", encoding="utf-8", newline="") as f:
        gj_data.to_csv(f, index=False, doublequote=False, escapechar="\\")


def _resolve_input_shapefile(input_shapefile: str, input_url: str) -> str:
    if not os.path.exists(input_shapefile) and input_url:
        extract_dir = os.path.dirname(input_shapefile) or "."
        zip_path = os.path.join(extract_dir,
                                "IBTrACS.ALL.list.v04r01.lines.zip")
        download_file(input_url, zip_path, extract_dir=extract_dir)
    return input_shapefile


def main(argv: Sequence[str]) -> None:
    if len(argv) > 1:
        raise app.UsageError("Too many command-line arguments.")
    process(
        _resolve_input_shapefile(
            _FLAGS.cyclone_path_input_shapefile,
            _FLAGS.cyclone_path_input_url,
        ),
        _FLAGS.cyclone_path_output_path,
    )


if __name__ == "__main__":
    _define_flags()
    app.run(main)
