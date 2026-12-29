# Copyright 2020 Google LLC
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
"""Country, US state and Canadian province Alpha2 -> DCID maps."""

import csv
import os

_DIR = os.path.dirname(os.path.abspath(__file__))


def _load_place_pvmap(filename: str) -> dict[str, str]:
    """Returns {alpha2 code: place dcid} from a shared place PV map in util/."""
    with open(os.path.join(_DIR, filename), encoding='utf-8') as csv_file:
        return {
            row[0]: row[2]
            for row in csv.reader(csv_file)
            if row and not row[0].startswith('#')
        }


COUNTRY_MAP = _load_place_pvmap('country_alpha2_pvmap.csv')

USSTATE_MAP = _load_place_pvmap('us_state_alpha2_pvmap.csv')

CAN_PROVINCE_MAP = {
    'AB': 'wikidataId/Q1951',
    'BC': 'wikidataId/Q1974',
    'MB': 'wikidataId/Q1948',
    'NB': 'wikidataId/Q1965',
    'NL': 'wikidataId/Q2003',
    'NS': 'wikidataId/Q1952',
    'ON': 'wikidataId/Q1904',
    'PE': 'wikidataId/Q1979',
    'QC': 'wikidataId/Q176',
    'SK': 'wikidataId/Q1989',
    'NT': 'wikidataId/Q2007',
    'NU': 'wikidataId/Q2023',
    'YT': 'wikidataId/Q2009',
}
