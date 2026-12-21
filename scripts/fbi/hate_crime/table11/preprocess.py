# Copyright 2021 Google LLC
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
"""A script to process FBI Hate Crime table 11 publications."""
import csv
import json
import os
import sys
import tempfile

from absl import app
from absl import flags
from absl import logging
import pandas as pd

# Allows the following module imports to work when running as a script
_SCRIPT_PATH = os.path.dirname(os.path.abspath(__file__))
sys.path.append(os.path.join(_SCRIPT_PATH, '../../../../util/'))  # state map
sys.path.append(os.path.join(_SCRIPT_PATH, '..'))  # for utils, table_parser

from alpha2_to_dcid import USSTATE_MAP
from name_to_alpha2 import USSTATE_MAP_SPACE
import table_parser
import utils


def _define_flags() -> None:
    """Defines command-line flags for this script."""
    flags.DEFINE_string('config_file',
                        os.path.join(_SCRIPT_PATH, '../table_config.json'),
                        'Deprecated legacy config file (unused).')
    flags.DEFINE_string(
        'input_dir', os.path.join(_SCRIPT_PATH,
                                  '../hate_crime_publication_data'),
        'Base directory containing per-year publication folders.')
    flags.DEFINE_string(
        'output_dir', _SCRIPT_PATH,
        'Directory path to write the cleaned CSV and '
        'MCF. Default behaviour is to write the artifacts in the current working '
        'directory.')
    flags.DEFINE_bool(
        'gen_statvar_mcf', False,
        'Generate MCF of StatVars. Default behaviour is '
        'to not generate the MCF file.')


_FLAGS = flags.FLAGS

USSTATE_MAP_SPACE['U.S. Virgin Islands'] = 'VI'
USSTATE_MAP_SPACE['Virgin Islands'] = 'VI'

_YEAR_INDEX = 0

# Columns in final cleaned CSV
_OUTPUT_COLUMNS = ('Year', 'Geo', 'StatVar', 'Quantity')

# A config that maps the year to corresponding xls file with args to be used
# with pandas.read_excel().
_YEARWISE_CONFIG = None


def _write_row(year: int, geo: str, statvar_dcid: str, quantity: str,
               writer: csv.DictWriter):
    """A wrapper to write data to the cleaned CSV."""
    processed_dict = {
        'Year': year,
        'Geo': geo,
        'StatVar': statvar_dcid,
        'Quantity': quantity
    }
    writer.writerow(processed_dict)


def _write_output_csv(reader: csv.DictReader, writer: csv.DictWriter,
                      config: dict) -> list:
    """Reads each row of a CSV and creates statvars for counts of
    Incidents, Offenses, Victims and Known Offenders with different bias
    motivations.

    Args:
        reader: CSV dict reader.
        writer: CSV dict writer of final cleaned CSV.
        config: A dict which maps constraint props to the statvar based on
          values in the CSV. See scripts/fbi/hate_crime/table2/config.json for
          an example.

    Returns:
        A list of statvars.
    """
    statvars = []
    columns = list(reader.fieldnames)
    columns.remove('state')
    columns.remove('Year')

    for crime in reader:
        geo = crime['state']
        if geo == 'Total':
            geo_id = 'country/USA'
        else:
            geo_alpha = USSTATE_MAP_SPACE[geo]
            geo_id = USSTATE_MAP[geo_alpha]

        statvar_list = []
        for c in columns:
            statvar = {**config['populationType'][c]}
            statvar_list.append(statvar)

        utils.update_statvar_dcids(statvar_list, config)

        for idx, c in enumerate(columns):
            if crime[c] not in ('', ' ') and pd.notna(crime[c]):
                _write_row(crime['Year'], geo_id, statvar_list[idx]['Node'],
                           crime[c], writer)

        statvars.extend(statvar_list)

    return statvars


def _clean_dataframe(df: pd.DataFrame, year: str, table_num: str):
    """Clean the column names and offense type values in a dataframe."""
    if 'state' not in df.columns and _YEARWISE_CONFIG:
        year_config = _YEARWISE_CONFIG['table_config'][table_num]

        if year_config:
            if isinstance(year_config, list):
                df.columns = year_config
            else:
                for year_range_str, columns in year_config.items():
                    year_range = year_range_str.split(",")
                    if year in year_range:
                        df.columns = columns
    df = df.copy()
    df['state'] = df['state'].fillna('').astype(str).str.replace(
        r'\d+', '', regex=True).str.strip()
    federal_rows = df.index[df['state'] == 'Federal']
    if len(federal_rows) > 0:
        df = df.loc[:federal_rows[0] - 1]
    df = df[(df['state'] == 'Total') | df['state'].isin(USSTATE_MAP_SPACE)]
    return df


def main(argv):
    del argv
    csv_files = []
    table_num = '11'
    table_files = table_parser.discover_table_files(_FLAGS.input_dir, table_num)
    with tempfile.TemporaryDirectory() as tmp_dir:
        for year, xls_file_path in table_files:
            csv_file_path = os.path.join(tmp_dir, year + '.csv')
            logging.info(f"Processing : {xls_file_path}")
            read_file = table_parser.read_publication_table(
                xls_file_path, table_num)
            read_file = _clean_dataframe(read_file, year, table_num)
            read_file.insert(_YEAR_INDEX, 'Year', year)
            read_file.to_csv(csv_file_path, header=True, index=False)
            csv_files.append(csv_file_path)

        config_path = os.path.join(_SCRIPT_PATH, 'config.json')
        with open(config_path, 'r', encoding='utf-8') as f:
            config = json.load(f)

        cleaned_csv_path = os.path.join(_FLAGS.output_dir,
                                        f"table{table_num}_output.csv")
        statvars = utils.create_csv_mcf(csv_files, cleaned_csv_path, config,
                                        _OUTPUT_COLUMNS, _write_output_csv)
        if _FLAGS.gen_statvar_mcf:
            mcf_path = os.path.join(_FLAGS.output_dir, 'output.mcf')
            utils.create_mcf(statvars, mcf_path)


if __name__ == '__main__':
    _define_flags()
    app.run(main)
