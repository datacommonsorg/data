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
"""A script to process FBI Hate Crime table 3 publications."""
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
sys.path.append(os.path.join(_SCRIPT_PATH, '..'))  # for utils, table_parser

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

_YEAR_INDEX = 0

# Columns in final cleaned CSV
_OUTPUT_COLUMNS = ('Year', 'StatVar', 'Quantity')

# Years with two definitions of rape
_YEARS_WITH_TWO_RAPE_COLUMNS = ('2013', '2014', '2015', '2016')

# A config that maps the year to corresponding xls file with args to be used
# with pandas.read_excel()
_YEARWISE_CONFIG = None


def _write_row(year: int, statvar_dcid: str, quantity: str,
               writer: csv.DictWriter):
    """A wrapper to write data to the cleaned CSV."""
    processed_dict = {
        'Year': year,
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
    columns.remove('offense type')
    columns.remove('Year')
    for crime in reader:
        offense_type = crime['offense type']
        offense_type_key_value = config['pvs'][offense_type]

        statvar_list = []
        for c in columns:
            statvar = {**config['populationType'][c]}
            statvar_list.append(statvar)

        utils.update_statvars(statvar_list, offense_type_key_value)
        utils.update_statvar_dcids(statvar_list, config)

        for idx, c in enumerate(columns):
            val = crime[c]
            if val is None or pd.isna(val):
                continue
            val_str = str(val).strip()
            if not val_str or val_str.lower() == 'nan':
                continue
            if val_str.endswith('.0') and val_str[:-2].lstrip('-').isdigit():
                val_str = val_str[:-2]
            _write_row(crime['Year'], statvar_list[idx]['Node'], val_str,
                       writer)

        statvars.extend(statvar_list)

    return statvars


def _clean_dataframe(df: pd.DataFrame, year: str,
                     table_num: str) -> pd.DataFrame:
    """Clean the column names and offense type values in a dataframe."""
    if 'offense type' not in df.columns and _YEARWISE_CONFIG:
        config = _YEARWISE_CONFIG['table_config']
        year_config = config[table_num]

        if year_config:
            if isinstance(year_config, list):
                df.columns = year_config
            else:
                for year_range_str, columns in year_config.items():
                    year_range = year_range_str.split(",")
                    if year in year_range:
                        df.columns = columns

    df['offense type'] = df['offense type'].replace(r'[\d:]+', '', regex=True)
    df['offense type'] = df['offense type'].replace(r'\s+', ' ', regex=True)
    df['offense type'] = df['offense type'].str.strip()
    df['offense type'] = df['offense type'].str.lower()

    # Replace first occurrence of 'other' with 'other crimes against person' and
    # second occurrence of 'other' with 'other crimes against property'.
    first_occurrence = True
    for idx, row in df.iterrows():
        if row['offense type'] == 'other':
            if first_occurrence:
                df.at[idx, 'offense type'] = 'other crimes against person'
                first_occurrence = False
            else:
                df.at[idx, 'offense type'] = 'other crimes against property'

    df = df.set_index('offense type')

    if year in _YEARS_WITH_TWO_RAPE_COLUMNS:
        df.loc['rape (revised definition)'] += df.loc[
            'rape (legacy definition)']
        df = df.drop(['rape (legacy definition)'])

    # Keep integral columns as nullable Int64 so a blank/NaN cell does not
    # float-cast other integer counts in the same column (e.g., 2024 Table 3).
    for col in df.columns:
        if pd.api.types.is_float_dtype(df[col]):
            non_null = df[col].dropna()
            if (non_null % 1 == 0).all():
                df[col] = df[col].astype('Int64')
    return df


def main(argv):
    del argv
    csv_files = []
    table_num = '3'
    table_files = table_parser.discover_table_files(_FLAGS.input_dir, table_num)
    with tempfile.TemporaryDirectory() as tmp_dir:
        for year, xls_file_path in table_files:
            csv_file_path = os.path.join(tmp_dir, year + '.csv')
            logging.info(f"Processing : {xls_file_path}")
            read_file = table_parser.read_publication_table(
                xls_file_path, table_num)
            read_file = _clean_dataframe(read_file, year, table_num)
            read_file.insert(_YEAR_INDEX, 'Year', year)
            read_file.to_csv(csv_file_path, header=True)
            csv_files.append(csv_file_path)

        config_path = os.path.join(_SCRIPT_PATH, 'config.json')
        with open(config_path, 'r', encoding='utf-8') as f:
            config = json.load(f)

        cleaned_csv_path = os.path.join(_FLAGS.output_dir, 'cleaned.csv')
        statvars = utils.create_csv_mcf(csv_files, cleaned_csv_path, config,
                                        _OUTPUT_COLUMNS, _write_output_csv)
        if _FLAGS.gen_statvar_mcf:
            mcf_path = os.path.join(_FLAGS.output_dir, 'output.mcf')
            utils.create_mcf(statvars, mcf_path)


if __name__ == '__main__':
    _define_flags()
    app.run(main)
