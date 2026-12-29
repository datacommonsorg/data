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
"""Downloads raw South Korea vital statistics and disease CSVs from KOSIS.

Fetches all three annual SouthKorea_Health tables from KOSIS without
credentials, delegating the stateful session export to
``statvar_imports/southkorea_statistics/kosis_download.py``:
  - DT_1B8000K (orgId=101, Ministry of Data and Statistics, from 2004): Vital
    Statistics (live births, deaths, natural increase, marriages, divorces),
    Total gender (``C=0``), all level-1 and level-2 divisions nationwide plus
    level-3 eup/myeon/dong divisions under Seoul (11), Busan (21), Daegu (22),
    and Incheon (23) to retain the existing Knowledge Graph sub-municipal
    coverage. Exported with ``dataOpt=cden`` (admin code + English label),
    ``rowAxis=A,C,TIME``, ``colAxis=ITEM``, in batches of 400 divisions to stay
    well below KOSIS's per-export cell and request-size limits and expose a
    ``TIME Period`` column for dynamic year parsing without a hardcoded year
    cutoff.
  - DT_117N_A00406 (orgId=177, KDCA, 2010-2019, archived): Reported cases of
    Infectious Disease by Year, Age and Sex (legacy Groups 1-4, English view
    ``MT_ETITLE``). Capped at 2019 via ``fixed_end_year`` and exported with
    ``TIME`` on the row axis (``Period`` column).
  - DT_117052_A003 (orgId=177, KDCA, from 2020): Post-2020 successor table for
    notifiable infectious diseases by year, age, and sex (Classes 1-3,
    published only on the Korean view ``MT_ZTITLE``), exported with ``TIME`` on
    the row axis (``시점`` column) for dynamic year parsing.

Raw, unmodified UTF-8 CSV exports are written to:
  <output_dir>/health_<start_year>_<end_year>_p<NN>.csv
  <output_dir>/diseasereport_legacy_<start_year>_<end_year>.csv
  <output_dir>/diseasereport_kdca_<start_year>_<end_year>.csv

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

DEFAULT_CHUNK_YEARS = 5
VITAL_STATS_BATCH_SIZE = 400
# 2-digit KOSIS prefixes whose level-3 eup/myeon/dong divisions were included in
# the initial SouthKorea_Health import: Seoul (11), Busan (21), Daegu (22), and
# Incheon (23).
RETAINED_L3_PREFIXES = ('11', '21', '22', '23')

TABLES: tuple[kosis_download.TableSpec, ...] = (
    kosis_download.TableSpec(
        name='health',
        tbl_id='DT_1B8000K',
        org_id='101',
        view_code='MT_ETITLE',
        list_id='A2_6',
        start_year=2004,
        header_rows=1,
        expected_leading_headers=(
            'A By administrative divisions',
            'C By gender',
            'TIME Period',
        ),
        data_opt='cden',
        row_axis='A,C,TIME',
        col_axis='ITEM',
        year_col_index=2,
        class_selections=(
            (
                'A',
                kosis_download.ClassSelection(
                    levels=(1, 2),
                    extra_level_prefixes=((3, RETAINED_L3_PREFIXES),),
                ),
            ),
            ('C', kosis_download.ClassSelection(codes=('0',))),
        ),
        batch_class_id='A',
        batch_size=VITAL_STATS_BATCH_SIZE,
        # 5 item columns (T10-T50). Live 2004-2025 exports total 1,255-1,367
        # active divisions/year across all batches (trailing batch is small, so
        # the floor is enforced across combined batches per year).
        min_data_cols=5,
        min_total_rows_per_year=1200,
    ),
    kosis_download.TableSpec(
        name='diseasereport_legacy',
        tbl_id='DT_117N_A00406',
        org_id='177',
        view_code='MT_ETITLE',
        list_id='F_24',
        start_year=2010,
        fixed_end_year=2019,
        header_rows=2,
        expected_leading_headers=(
            'By Notifiable Disease Group(1)',
            'By Notifiable Disease Group(2)',
            'Period',
        ),
        row_axis='15117ac0006,TIME',
        col_axis='1511713101268215C,A001',
        year_col_index=2,
        # Archived 2010-2019 table has 71 rows/year and 27 age-by-sex columns.
        min_rows_per_year=71,
        min_data_cols=27,
    ),
    kosis_download.TableSpec(
        name='diseasereport_kdca',
        tbl_id='DT_117052_A003',
        org_id='177',
        view_code='MT_ZTITLE',
        list_id='F_24',
        start_year=2020,
        header_rows=2,
        expected_leading_headers=('급별(1)', '급별(2)', '시점'),
        language='ko',
        row_axis='A,TIME',
        col_axis='B,C',
        year_col_index=2,
        # Live 2020-2025 exports have 65-72 rows/year and 27-30 age-by-sex
        # columns (30 once the 3 unknown-age columns appear in 2024+).
        min_rows_per_year=60,
        min_data_cols=27,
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
    """Downloads all configured KOSIS health and disease tables."""
    return kosis_download.download_all(
        output_dir,
        tables=tables,
        import_label='health',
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
