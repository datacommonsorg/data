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
"""Checks that the StatVar Processor kept every preprocessed row.

The StatVar Processor exits successfully even when it drops rows, for example
when it can't map a value. This script compares the number of data rows in the
processor's input and output CSVs, and fails if they differ or if the output
is empty.

Usage:
  python3 check_output_rows.py \
      --input_csv=input_files/wikidata_population_preprocessed.csv \
      --output_csv=output/wikidata_population.csv
"""

import csv
import os

from absl import app
from absl import flags
from absl import logging

_FLAGS = flags.FLAGS
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))


def _define_flags():
    flags.DEFINE_string(
        'input_csv',
        os.path.join(_SCRIPT_DIR, 'input_files',
                     'wikidata_population_preprocessed.csv'),
        'CSV passed to the StatVar Processor.')
    flags.DEFINE_string(
        'output_csv',
        os.path.join(_SCRIPT_DIR, 'output', 'wikidata_population.csv'),
        'CSV written by the StatVar Processor.')


def count_data_rows(path: str) -> int:
    """Returns the number of rows in a CSV file, not counting the header."""
    with open(path, newline='') as f:
        return max(sum(1 for _ in csv.reader(f)) - 1, 0)


def check_output_rows(input_csv: str, output_csv: str) -> int:
    """Raises ValueError unless the output has as many rows as the input.

    Returns:
      The number of output rows.
    """
    input_rows = count_data_rows(input_csv)
    output_rows = count_data_rows(output_csv)
    if output_rows == 0 or output_rows != input_rows:
        raise ValueError(
            f'The StatVar Processor wrote {output_rows} rows to {output_csv} '
            f'from {input_rows} rows in {input_csv}. Check its counters for '
            'dropped rows.')
    logging.info('The StatVar Processor kept all %d rows.', output_rows)
    return output_rows


def main(_):
    check_output_rows(_FLAGS.input_csv, _FLAGS.output_csv)


if __name__ == '__main__':
    _define_flags()
    app.run(main)
