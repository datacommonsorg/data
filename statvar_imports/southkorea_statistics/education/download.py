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
"""Downloads raw KEDI education summary CSVs from KOSIS (orgId=334).

Fetches all five annual SouthKorea_Education tables published by the Korean
Educational Development Institute (KEDI) on the Korean Statistical Information
Service (KOSIS) without credentials, delegating the stateful session export to
``statvar_imports/southkorea_statistics/kosis_download.py``:
  - DT_1963003_001: Summary of Kindergarten (from 2014)
  - DT_1963003_002: Summary of Elementary School (from 2011)
  - DT_1963003_003: Summary of Middle School (from 2013)
  - DT_1963003_004: Summary of High School (from 2013)
  - DT_1963003_011: Summary of Junior College (from 2013)

Available annual years are discovered dynamically from KOSIS so newly published
years are picked up automatically. Each table is exported in <=5-year chunks
(default 4 years to stay below KOSIS's per-export column/cell limit on High
School) and written unchanged as raw UTF-8 CSV bytes to:
  <output_dir>/<table_name>_<start_year>_<end_year>.csv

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

ORG_ID = '334'
VIEW_CODE = 'MT_ETITLE'
LIST_ID = 'H1_2'
DEFAULT_CHUNK_YEARS = 4
_LEADING_HEADERS = ('By province(1)', 'Classification(1)')


def _education_spec(name: str, tbl_id: str, start_year: int, header_rows: int,
                    min_cols_per_year: int) -> kosis_download.TableSpec:
    return kosis_download.TableSpec(
        name=name,
        tbl_id=tbl_id,
        org_id=ORG_ID,
        view_code=VIEW_CODE,
        list_id=LIST_ID,
        start_year=start_year,
        header_rows=header_rows,
        expected_leading_headers=_LEADING_HEADERS,
        min_cols_per_year=min_cols_per_year,
        # 18 divisions (Total + 17 Si/Do) x 4 classifications.
        min_data_rows=72,
    )


# start_year values preserve existing SouthKorea_Education KG coverage and
# match each table's *_metadata.csv. min_cols_per_year is the minimum observed
# across historical exports (allowing later column additions such as 2025+
# Others/Classrooms_Other while catching mid-year truncation).
TABLES: tuple[kosis_download.TableSpec, ...] = (
    _education_spec('elementary_school', 'DT_1963003_002', 2011, 3, 15),
    _education_spec('high_school', 'DT_1963003_004', 2013, 5, 56),
    _education_spec('junior_college', 'DT_1963003_011', 2013, 4, 29),
    _education_spec('kindergarten', 'DT_1963003_001', 2014, 3, 17),
    _education_spec('middle_school', 'DT_1963003_003', 2013, 4, 27),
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
    """Downloads all configured KOSIS KEDI education tables."""
    return kosis_download.download_all(
        output_dir,
        tables=tables,
        import_label='education',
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
