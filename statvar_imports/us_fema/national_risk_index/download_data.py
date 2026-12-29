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
"""Downloads FEMA National Risk Index Counties and Census Tracts CSVs."""

import argparse
import csv
import os
import sys
import tempfile
import time

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_MODULE_DIR, "..", "..", ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from util import log_util

COUNTIES_API = (
    "https://services.arcgis.com/XG15cJAlne2vxtgt/arcgis/rest/services/"
    "National_Risk_Index_Counties/FeatureServer/0/query")
TRACTS_API = (
    "https://services.arcgis.com/XG15cJAlne2vxtgt/arcgis/rest/services/"
    "National_Risk_Index_Census_Tracts/FeatureServer/0/query")
DEFAULT_OUTPUT_DIR = os.path.join(_MODULE_DIR, "artifacts",
                                  "USFEMA_NationalRiskIndex", "input_files")
DEFAULT_RECORD_COUNT = 2000
MAX_JSON_ERROR_RETRIES = 5
JSON_ERROR_BACKOFF_FACTOR = 1.0
TRANSIENT_ARCGIS_ERROR_CODES = frozenset({429, 500, 502, 503, 504})


def get_retry_session():
    """Creates a requests session with bounded retries for transient errors."""
    session = requests.Session()
    retries = Retry(total=5,
                    backoff_factor=1,
                    status_forcelist=[429, 500, 502, 503, 504],
                    allowed_methods=["GET"])
    session.mount("https://", HTTPAdapter(max_retries=retries))
    return session


def _is_transient_arcgis_error(error_payload):
    """Returns True when an ArcGIS HTTP-200 JSON error payload is retryable."""
    if not isinstance(error_payload, dict):
        return False
    code = error_payload.get("code")
    try:
        return int(code) in TRANSIENT_ARCGIS_ERROR_CODES
    except (TypeError, ValueError):
        return False


def _fetch_page(session,
                api_url,
                params,
                offset,
                max_json_retries=MAX_JSON_ERROR_RETRIES,
                backoff_factor=JSON_ERROR_BACKOFF_FACTOR,
                sleep_fn=time.sleep):
    """Fetches one ArcGIS JSON page with structured logging and error checks."""
    for attempt in range(max_json_retries + 1):
        try:
            response = session.get(api_url, params=params, timeout=120)
            status_code = getattr(response, "status_code", None)
            response.raise_for_status()
        except requests.RequestException as exc:
            status_code = getattr(getattr(exc, "response", None), "status_code",
                                  None)
            log_util.log_struct(
                "ERROR",
                f"HTTP request failed for {api_url} at offset {offset}",
                {
                    "url": api_url,
                    "method": "GET",
                    "params": params,
                    "status_code": status_code,
                    "status": "error",
                    "error": str(exc),
                },
            )
            raise

        try:
            data = response.json()
        except ValueError as exc:
            body_preview = (getattr(response, "text", "") or "")[:300]
            log_util.log_struct(
                "ERROR",
                f"Invalid JSON response from {api_url} at offset {offset}",
                {
                    "url": api_url,
                    "method": "GET",
                    "params": params,
                    "status_code": status_code,
                    "status": "error",
                    "body_preview": body_preview,
                },
            )
            raise RuntimeError(
                f"Non-JSON response from {api_url} at offset {offset} "
                f"(HTTP {status_code}): {body_preview!r}") from exc

        if not isinstance(data, dict):
            log_util.log_struct(
                "ERROR",
                f"Unexpected JSON payload type from {api_url} at offset {offset}",
                {
                    "url": api_url,
                    "method": "GET",
                    "params": params,
                    "status_code": status_code,
                    "status": "error",
                    "payload_type": type(data).__name__,
                },
            )
            raise RuntimeError(
                f"Expected JSON object from {api_url} at offset {offset} "
                f"(HTTP {status_code}), got {type(data).__name__}")

        if "error" in data:
            error_payload = data["error"]
            if (_is_transient_arcgis_error(error_payload) and
                    attempt < max_json_retries):
                delay = backoff_factor * (2**attempt)
                log_util.log_struct(
                    "WARNING",
                    f"Transient ArcGIS JSON error for {api_url} at offset "
                    f"{offset}; retrying in {delay}s",
                    {
                        "url": api_url,
                        "method": "GET",
                        "params": params,
                        "status_code": status_code,
                        "status": "retry",
                        "attempt": attempt + 1,
                        "arcgis_error": error_payload,
                    },
                )
                sleep_fn(delay)
                continue

            log_util.log_struct(
                "ERROR",
                f"ArcGIS API error for {api_url} at offset {offset}",
                {
                    "url": api_url,
                    "method": "GET",
                    "params": params,
                    "status_code": status_code,
                    "status": "error",
                    "arcgis_error": error_payload,
                },
            )
            raise RuntimeError(
                f"ArcGIS API error for {api_url} at offset {offset}: "
                f"{error_payload}")

        features = data.get("features")
        if not isinstance(features, list):
            log_util.log_struct(
                "ERROR",
                f"Missing or invalid 'features' list from {api_url} at offset {offset}",
                {
                    "url": api_url,
                    "method": "GET",
                    "params": params,
                    "status_code": status_code,
                    "status": "error",
                    "response_keys": sorted(data.keys()),
                    "features_type": type(features).__name__,
                },
            )
            raise RuntimeError(
                f"Missing or invalid 'features' list from {api_url} at offset "
                f"{offset} (HTTP {status_code}), got {type(features).__name__}")

        log_util.log_struct(
            "INFO",
            f"Fetched {len(features)} records from {api_url} at offset {offset}",
            {
                "url": api_url,
                "method": "GET",
                "params": params,
                "status_code": status_code,
                "status": "success",
                "records_in_page": len(features),
                "exceeded_transfer_limit": data.get("exceededTransferLimit"),
            },
        )
        return data

    raise RuntimeError(f"Exhausted retries for {api_url} at offset {offset}")


def download_dataset(session,
                     api_url,
                     output_dir,
                     output_csv_name,
                     record_count=DEFAULT_RECORD_COUNT,
                     max_json_retries=MAX_JSON_ERROR_RETRIES,
                     backoff_factor=JSON_ERROR_BACKOFF_FACTOR,
                     sleep_fn=time.sleep):
    """Fetches all paginated ArcGIS features and writes them atomically."""
    os.makedirs(output_dir, exist_ok=True)
    csv_path = os.path.join(output_dir, output_csv_name)
    offset = 0
    tmp_path = None

    try:
        with tempfile.NamedTemporaryFile(mode="w",
                                         newline="",
                                         encoding="utf-8",
                                         dir=output_dir,
                                         prefix=f".{output_csv_name}.",
                                         suffix=".tmp",
                                         delete=False) as csvfile:
            tmp_path = csvfile.name
            writer = None

            while True:
                params = {
                    "where": "1=1",
                    "outFields": "*",
                    "resultOffset": offset,
                    "resultRecordCount": record_count,
                    "orderByFields": "OBJECTID ASC",
                    "returnGeometry":
                        "false",  # Exclude heavy map geometry coordinates
                    "f": "json",
                }
                data = _fetch_page(session,
                                   api_url,
                                   params,
                                   offset,
                                   max_json_retries=max_json_retries,
                                   backoff_factor=backoff_factor,
                                   sleep_fn=sleep_fn)

                features = data["features"]
                if not features:
                    if offset == 0:
                        raise RuntimeError(
                            f"No features returned from {api_url}")
                    break

                if writer is None:
                    headers = list(features[0]["attributes"].keys())
                    writer = csv.DictWriter(csvfile,
                                            fieldnames=headers,
                                            extrasaction="ignore")
                    writer.writeheader()

                for feature in features:
                    writer.writerow(feature["attributes"])

                offset += len(features)
                exceeded = data.get("exceededTransferLimit")
                if exceeded is False or (exceeded is None and
                                         len(features) < record_count):
                    break

        os.replace(tmp_path, csv_path)
        tmp_path = None
        log_util.log_struct(
            "INFO",
            f"Completed download of {output_csv_name} ({offset} records)",
            {
                "url": api_url,
                "output_csv": output_csv_name,
                "total_records": offset,
                "status": "success",
            },
        )
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.remove(tmp_path)


def parse_args(argv=None):
    """Parses CLI arguments."""
    parser = argparse.ArgumentParser(
        description="Download FEMA National Risk Index CSV files.")
    parser.add_argument(
        "--output_dir",
        default=DEFAULT_OUTPUT_DIR,
        help=("Directory to write downloaded CSV files "
              "(relative paths resolve against the script directory)."),
    )
    return parser.parse_args(argv)


def main(argv=None):
    log_util.configure_logging(enable_cloud_logging=True)
    args = parse_args(argv)
    output_dir = (args.output_dir if os.path.isabs(args.output_dir) else
                  os.path.join(_MODULE_DIR, args.output_dir))
    os.makedirs(output_dir, exist_ok=True)
    with get_retry_session() as session:
        download_dataset(session, COUNTIES_API, output_dir,
                         "NRI_Table_Counties.csv")
        download_dataset(session, TRACTS_API, output_dir,
                         "NRI_Table_CensusTracts.csv")


if __name__ == "__main__":
    main()
