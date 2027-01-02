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
"""Metadata for downloading Eurostat EHIS Health Determinants SDMX-CSV datasets.

Eurostat serves flat long-format CSV files directly from its SDMX 2.1
dissemination bulk endpoint (`?format=SDMX-CSV&compressed=true`). Keeping the
direct CSV bulk URL avoids custom SDMX parsing and matches the StatVar Processor
migration Stage 1 rule (recorded guideline gap: keep direct SDMX-CSV URL rather
than migrating to tools/sdmx_import/sdmx_cli.py).
"""

_EUROSTAT_EHIS_BASE_URL = (
    "https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/data/hlth_ehis_")
_SDMX_CSV_EXTENSION = "?format=SDMX-CSV&compressed=true"

download_details = {
    "alcohol_consumption": {
        "filenames": [
            "al1e",
            "al1i",
            "al1u",
            "al3e",
            "al3i",
            "al3u",
            "al2e",
            "al2i",
            "al2u",
            "al1b",
            "al1c",
            "de10",
            "de6",
        ],
        "input_url": _EUROSTAT_EHIS_BASE_URL,
        "file_extension": _SDMX_CSV_EXTENSION,
    },
    "bmi": {
        "filenames": [
            "bm1e",
            "bm1i",
            "bm1u",
            "bm1b",
            "bm1c",
            "bm1d",
            "de1",
            "de2",
        ],
        "input_url": _EUROSTAT_EHIS_BASE_URL,
        "file_extension": _SDMX_CSV_EXTENSION,
    },
    "physical_activity": {
        "filenames": [
            "pe9e",
            "pe9i",
            "pe9u",
            "pe1e",
            "pe1i",
            "pe1u",
            "pe3e",
            "pe3i",
            "pe3u",
            "pe2e",
            "pe2i",
            "pe2u",
            "pe9b",
            "pe9c",
            "pe9d",
            "pe2m",
            "de9",
            "pe6e",
        ],
        "input_url": _EUROSTAT_EHIS_BASE_URL,
        "file_extension": _SDMX_CSV_EXTENSION,
    },
    "tobacco_consumption": {
        "filenames": [
            "sk1i",
            "sk1e",
            "sk1u",
            "sk3e",
            "sk3i",
            "sk3u",
            "sk4e",
            "sk4u",
            "sk1b",
            "sk1c",
            "sk2i",
            "sk2e",
            "sk5e",
            "sk6e",
            "de3",
            "de4",
            "de5",
        ],
        "input_url": _EUROSTAT_EHIS_BASE_URL,
        "file_extension": _SDMX_CSV_EXTENSION,
    },
    "social_environment": {
        "filenames": ["ss1e", "ss1u", "ic1e", "ic1u", "ss1b", "ss1c", "ss1d"],
        "input_url": _EUROSTAT_EHIS_BASE_URL,
        "file_extension": _SDMX_CSV_EXTENSION,
    },
    "fruits_vegetables": {
        "filenames": [
            "fv1b",
            "fv1c",
            "fv1d",
            "fv1e",
            "fv1i",
            "fv1m",
            "fv1u",
            "fv3b",
            "fv3c",
            "fv3d",
            "fv3e",
            "fv3i",
            "fv3m",
            "fv3u",
            "fv7e",
            "fv7i",
            "fv7m",
            "de7",
            "de8",
            "fv5e",
        ],
        "input_url": _EUROSTAT_EHIS_BASE_URL,
        "file_extension": _SDMX_CSV_EXTENSION,
    },
}
