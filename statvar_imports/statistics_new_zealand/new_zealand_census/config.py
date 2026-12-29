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
"""Configuration constants for the New_Zealand_Census import."""

STATS_NZ_BASE_URL = "https://www.stats.govt.nz"

# National summary figures landing page (SilverStripe SSR JSON embeds the
# latest Summary-figures-for-the-NZ-population-*.xlsx DocumentLink).
NATIONAL_TOPIC_URL = f"{STATS_NZ_BASE_URL}/topics/population/"
NATIONAL_XLSX_JSON_PATTERN = (
    r'"DocumentLink"\s*:\s*"'
    r'(/assets/Topics/Population/'
    r'Summary-figures-for-the-NZ-population-[^"]+\.xlsx)"')
NATIONAL_XLSX_HREF_PATTERN = (
    r'href=["\']('
    r'(?:https?://www\.stats\.govt\.nz)?/assets/Topics/Population/'
    r'Summary-figures-for-the-NZ-population-[^"\']+\.xlsx)["\']')

# Post-2021 Stats NZ subnational population estimate XLSX workbooks only cover
# a rolling 3-year window (e.g., the 2026 workbook covers 2024-2026). The 2021
# ZIP archive provides the 2018-2021 baseline before 2022+ annual XLSX releases
# are dynamically discovered and stitched chronologically on top.
SUBNATIONAL_LEGACY_2021_ZIP_URL = (
    f"{STATS_NZ_BASE_URL}/assets/Uploads/Subnational-population-estimates/"
    "Subnational-population-estimates-At-30-June-2021/Download-data/"
    "subnational-population-estimates-at-30-june-2021.zip")
SUBNATIONAL_LEGACY_CSV_FILENAME = "snpe-at30june21-population-table.csv"

SUBNATIONAL_FIRST_XLSX_YEAR = 2022
SUBNATIONAL_RELEASE_SLUG_TEMPLATES = (
    "/information-releases/"
    "subnational-population-estimates-at-30-june-{year}/",
    "/information-releases/"
    "subnational-population-estimates-at-30-june-{year}-provisional/",
)
SUBNATIONAL_XLSX_JSON_PATTERN = (
    r'"DocumentLink"\s*:\s*"'
    r'(/assets/Uploads/Subnational-population-estimates/[^"]+\.xlsx)"')
SUBNATIONAL_XLSX_HREF_PATTERN = (
    r'href=["\']('
    r'(?:https?://www\.stats\.govt\.nz)?/assets/Uploads/'
    r'Subnational-population-estimates/[^"\']+\.xlsx)["\']')

REQUEST_TIMEOUT_SECS = 60
MAX_RETRIES = 3
RETRY_BACKOFF_FACTOR = 2.0
USER_AGENT = "DataCommons/1.0 (+https://datacommons.org)"
