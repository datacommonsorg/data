#!/usr/bin/env python3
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
"""Downloads raw South Korea demographic CSVs from KOSIS (orgId=101).

Fetches both annual SouthKorea_Demographics tables published by the Ministry of
Data and Statistics (formerly Statistics Korea / KOSTAT) on KOSIS without
credentials, delegating the stateful session export to
``statvar_imports/southkorea_statistics/kosis_download.py``:
  - DT_1IN1502: Population, Households and Housing Units (from 2015), filtered
    strictly to hierarchy levels 1 and 2 (country, Si/Do, and Si/Gun/Gu) so
    years ending in 0 or 5 do not pull thousands of level-3 eup/myeon/dong
    rows. Exported with ``dataOpt=cden`` (admin code + English label) and
    ``rowAxis=A,TIME``, ``colAxis=ITEM`` so duplicate district names (such as
    Jung-gu, Dong-gu, Seo-gu, Nam-gu, Buk-gu, and Gangseo-gu) remain uniquely
    keyed by their KOSIS administrative code.
  - DT_1B08024: Population Density (from 2015), all 18 level-1 divisions
    (Whole country + 17 Si/Do).

Raw, unmodified UTF-8 CSV exports are written to:
  <output_dir>/population_census_<start_year>_<end_year>.csv
  <output_dir>/population_density_<start_year>_<end_year>.csv

Usage:
  python3 download.py --output_dir=source_files
"""

from collections.abc import Sequence
import os
import sys

from absl import app
from absl import flags

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_DIR = os.path.abspath(os.path.join(_SCRIPT_DIR, '../../..'))
if _REPO_DIR not in sys.path:
    sys.path.insert(0, _REPO_DIR)

from statvar_imports.southkorea_statistics import kosis_download
from util import log_util

FLAGS = flags.FLAGS

ORG_ID = '101'
VIEW_CODE = 'MT_ETITLE'
DEFAULT_CHUNK_YEARS = 4

# start_year=2015 preserves existing SouthKorea_Demographics KG coverage and
# matches population_metadata.csv and population_density_metadata.csv.
# "population_census" avoids glob-prefix overlap with "population_density".
TABLES: tuple[kosis_download.TableSpec, ...] = (
    kosis_download.TableSpec(
        name='population_census',
        tbl_id='DT_1IN1502',
        org_id=ORG_ID,
        view_code=VIEW_CODE,
        list_id='A11_2015_1',
        start_year=2015,
        header_rows=1,
        expected_leading_headers=(
            'A By administrative divisions(eup, myeon, dong)',
            'TIME Period',
        ),
        data_opt='cden',
        row_axis='A,TIME',
        col_axis='ITEM',
        year_col_index=1,
        class_selections=(('A', kosis_download.ClassSelection(levels=(1, 2))),),
        # Live 2015-2025 exports have 324-327 rows/year and 20 item columns.
        min_rows_per_year=300,
        min_data_cols=20,
    ),
    kosis_download.TableSpec(
        name='population_density',
        tbl_id='DT_1B08024',
        org_id=ORG_ID,
        view_code=VIEW_CODE,
        list_id='A1_13',
        start_year=2015,
        header_rows=1,
        expected_leading_headers=('By administrative divisions',),
        min_cols_per_year=1,
        min_data_rows=18,
    ),
)


def download_all(
    output_dir: str,
    *,
    tables: Sequence[kosis_download.TableSpec] = TABLES,
    end_year: int | None = None,
    chunk_size: int = DEFAULT_CHUNK_YEARS,
    timeout: int = kosis_download.DEFAULT_TIMEOUT_SECS,
    max_retries: int = kosis_download.DEFAULT_MAX_RETRIES,
    retry_delay: float = kosis_download.DEFAULT_RETRY_DELAY_SECS,
    retry_backoff: float = kosis_download.DEFAULT_RETRY_BACKOFF,
) -> list[str]:
    """Downloads all configured KOSIS demographics tables."""
    return kosis_download.download_all(
        output_dir,
        tables=tables,
        import_label='demographics',
        end_year=end_year,
        chunk_size=chunk_size,
        timeout=timeout,
        max_retries=max_retries,
        retry_delay=retry_delay,
        retry_backoff=retry_backoff,
    )


def _define_flags() -> None:
    """Defines command-line flags for download.py."""
    kosis_download.define_common_flags(default_chunk_years=DEFAULT_CHUNK_YEARS)
    flags.adopt_module_key_flags(kosis_download)


def main(argv: Sequence[str]) -> None:
    if len(argv) > 1:
        raise app.UsageError(f'Unexpected positional arguments: {argv[1:]}')
    log_util.configure_logging(FLAGS.enable_cloud_logging)
    output_dir = kosis_download.resolve_output_dir(_SCRIPT_DIR,
                                                   FLAGS.output_dir)
    download_all(
        output_dir=output_dir,
        end_year=FLAGS.end_year,
        chunk_size=FLAGS.chunk_years,
        timeout=FLAGS.timeout_secs,
        max_retries=FLAGS.max_retries,
        retry_delay=FLAGS.retry_delay_secs,
        retry_backoff=FLAGS.retry_backoff,
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
