from collections import Counter
import csv
import datetime
import numbers
import os
import sys

from absl import app
from absl import flags
from absl import logging
import pandas as pd

_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
current_year = datetime.datetime.now().year
statvar_csv = os.path.join(_MODULE_DIR, 'statvars.csv')
_GCS_OUTPUT_DIR = os.path.join(_MODULE_DIR, 'gcs_output')
input_directory = os.path.join(_GCS_OUTPUT_DIR, 'input_files')
output = os.path.join(_GCS_OUTPUT_DIR, 'output')
output_file_path = os.path.join(output, 'transformed_data_for_all_final.csv')

places_csv = os.path.join(_MODULE_DIR, 'places.csv')
skip_places_csv = os.path.join(_MODULE_DIR, 'skip_places.csv')

_UTIL_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.append(os.path.join(_UTIL_DIR, '../../../util/'))
import file_util

MEASUREMENT_METHOD = "WorldBank_WDI_CSV"

FLAGS = flags.FLAGS


def _define_flags() -> None:
    """Defines command-line flags for this script."""
    flags.DEFINE_string(
        "gs_path",
        "gs://unresolved_mcf/world_bank/datasets/observations/historical_retained/",
        "historical file path")
    flags.DEFINE_string("historical_file", "bq-results-20250423.csv",
                        "historical file name")
    flags.DEFINE_string(
        'historical_gcs_path',
        'gs://unresolved_mcf/world_bank/datasets/deleted_historical_data_06_2026.csv',
        'GCS path to the deleted historical data CSV file')


DCID_MAP = {}
IGNORE_DCIDS = set()


def _load_place_mapping():
    try:
        with open(places_csv, 'r', newline='', encoding='utf-8') as f:
            reader = csv.DictReader(f)
            for row in reader:
                DCID_MAP[row['country code'].strip()] = row['dcid'].strip()
    except FileNotFoundError:
        logging.fatal(f"File not found: {places_csv}")
    except csv.Error as e:
        logging.fatal(f"Error reading CSV {places_csv}: {e}")

    try:
        with open(skip_places_csv, 'r', newline='', encoding='utf-8') as f:
            reader = csv.DictReader(f)
            for row in reader:
                IGNORE_DCIDS.add(row['country code'].strip())
    except FileNotFoundError:
        logging.fatal(f"File not found: {skip_places_csv}")
    except csv.Error as e:
        logging.fatal(f"Error reading CSV {skip_places_csv}: {e}")


def _format_excel_value(value) -> str:
    """Formats an Excel cell value to match World Bank CSV string formatting."""
    if value is None or pd.isna(value):
        return ''
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, numbers.Integral):
        return str(int(value))
    if isinstance(value, numbers.Real):
        float_val = float(value)
        if float_val.is_integer():
            return str(int(float_val))
        return f'{float_val:.15g}'
    return str(value).strip()


def _format_header_cell(cell) -> str:
    """Normalizes a CSV or Excel header cell for case-insensitive matching."""
    if cell is None or pd.isna(cell):
        return ''
    if isinstance(cell, numbers.Integral) and not isinstance(cell, bool):
        return str(int(cell))
    if isinstance(cell, numbers.Real) and not isinstance(cell, bool):
        float_val = float(cell)
        if float_val.is_integer():
            return str(int(float_val))
    return str(cell).strip().lower()


def _transform_worldbank_rows(header,
                              data_rows,
                              input_filename,
                              writer,
                              write_header=False) -> bool:
    """Transforms parsed wide World Bank rows into long observation CSV rows."""
    processed_rows = set()
    try:
        indicator_code_column_index = header.index('indicator code')
        country_code_column_index = header.index('country code')
        year_columns_start_index = None
        for index, col in enumerate(header):
            try:
                year = int(col)
                if 1960 <= year <= current_year:
                    year_columns_start_index = index
                    break
            except ValueError:
                pass
    except ValueError:
        logging.info(
            "Error: Could not find required columns in header of '%s'.",
            input_filename,
        )
        return False

    if year_columns_start_index is None:
        logging.info(
            "Error: Could not find year columns in header of '%s'.",
            input_filename,
        )
        return False

    if write_header:
        writer.writerow([
            'indicatorcode', 'statvar', 'measurementmethod', 'observationabout',
            'observationdate', 'observationvalue', 'unit'
        ])

    for row in data_rows:
        if len(row) <= max(indicator_code_column_index,
                           country_code_column_index):
            continue
        indicator_code = row[indicator_code_column_index].strip()
        code_from_csv = row[country_code_column_index].strip()
        if not indicator_code or not code_from_csv:
            continue
        raw_country_code = 'country/' + code_from_csv

        if code_from_csv in IGNORE_DCIDS:
            continue
        if code_from_csv in DCID_MAP:
            country_code = DCID_MAP[code_from_csv]
        else:
            country_code = raw_country_code

        stat_var = 'worldBank/' + indicator_code.replace('.', '_')
        unit_value = get_unit_by_indicator(indicator_code)
        for j in range(year_columns_start_index, min(len(row), len(header))):
            year = header[j]
            value = row[j].strip()
            if year and value:
                duplicate_key = (indicator_code, stat_var, MEASUREMENT_METHOD,
                                 country_code, year, unit_value)
                if duplicate_key not in processed_rows:
                    writer.writerow([
                        indicator_code, stat_var, MEASUREMENT_METHOD,
                        country_code, year, value, unit_value
                    ])
                    processed_rows.add(duplicate_key)

    return write_header


def transform_worldbank_csv(input_filename,
                            writer,
                            data_start_row=5,
                            write_header=False):
    try:
        with open(input_filename, 'r', newline='', encoding='utf-8') as infile:
            reader = csv.reader(infile)
            header = None
            for i, row in enumerate(reader):
                if i == data_start_row - 1:
                    header = [col.strip().lower() for col in row]
                    return _transform_worldbank_rows(
                        header=header,
                        data_rows=reader,
                        input_filename=input_filename,
                        writer=writer,
                        write_header=write_header,
                    )
            return False

    except FileNotFoundError as exc:
        raise FileNotFoundError(
            f"Input file '{input_filename}' not found.") from exc
    except Exception as exc:
        raise RuntimeError(
            f"Error occurred processing '{input_filename}': {exc}") from exc


def transform_worldbank_excel(input_filename, writer, write_header=False):
    """Transforms a raw World Bank Excel (.xls/.xlsx) Data sheet into CSV rows."""
    try:
        df = pd.read_excel(input_filename,
                           sheet_name='Data',
                           header=None,
                           engine='calamine')
    except ImportError:
        df = pd.read_excel(input_filename, sheet_name='Data', header=None)

    header = None
    header_row_idx = None
    for idx in range(len(df)):
        row_header = [_format_header_cell(cell) for cell in df.iloc[idx]]
        if 'indicator code' in row_header and 'country code' in row_header:
            header = row_header
            header_row_idx = idx
            break

    if header is None or header_row_idx is None:
        logging.info(
            "Error: Could not find required columns in Excel Data sheet of '%s'.",
            input_filename,
        )
        return False

    data_rows = ([_format_excel_value(cell)
                  for cell in df.iloc[idx]]
                 for idx in range(header_row_idx + 1, len(df)))
    return _transform_worldbank_rows(
        header=header,
        data_rows=data_rows,
        input_filename=input_filename,
        writer=writer,
        write_header=write_header,
    )


def get_unit_by_indicator(target_indicator_code):
    try:
        with open(statvar_csv, 'r', newline='') as csvfile:
            reader = csv.reader(csvfile)
            header = next(reader, None)

            if header:
                try:
                    indicator_code_index = header.index('seriescode')
                    unit_index = header.index('unit')
                except ValueError:
                    return ""

                for row in reader:
                    if len(row) > max(indicator_code_index, unit_index):
                        indicator = row[indicator_code_index].strip()
                        unit = row[unit_index].strip()
                        if indicator == target_indicator_code:
                            return unit
            return ""
    except FileNotFoundError:
        return ""
    except Exception as e:
        logging.warning(
            f"Error while reading unit for indicator {target_indicator_code}: {e}"
        )
        return ""


def main(_):
    _load_place_mapping()
    input_files = sorted(
        os.path.join(input_directory, f)
        for f in os.listdir(input_directory)
        if f.lower().endswith(('.csv', '.xls', '.xlsx')))
    try:
        os.makedirs(output, exist_ok=True)
        with open(output_file_path, 'w', newline='',
                  encoding='utf-8') as outfile:
            writer = csv.writer(outfile)
            header_written = False

            for input_file in input_files:
                logging.info('Processing: %s', input_file)
                if input_file.lower().endswith(('.xls', '.xlsx')):
                    wrote_header = transform_worldbank_excel(
                        input_file, writer, write_header=not header_written)
                else:
                    wrote_header = transform_worldbank_csv(
                        input_file, writer, write_header=not header_written)
                if wrote_header:
                    header_written = True

        logging.info(
            f"\nSuccessfully processed {len(input_files)} files. Combined output written to '{output_file_path}'"
        )

        # Merge required deleted historical data from GCS to prevent observation loss
        try:
            if FLAGS.historical_gcs_path:
                logging.info(
                    f"Reading historical deleted data from GCS: {FLAGS.historical_gcs_path}"
                )
                final_df = pd.read_csv(output_file_path,
                                       dtype=str,
                                       keep_default_na=False)
                with file_util.FileIO(FLAGS.historical_gcs_path, 'r') as f:
                    deleted_df = pd.read_csv(f,
                                             dtype=str,
                                             keep_default_na=False)

                # Combine dataframes. final_df is placed first so its versions are preferred.
                final_df = pd.concat([final_df, deleted_df], ignore_index=True)

                # Deduplicate based on composite keys, keeping the first occurrence (from final_df)
                composite_keys = [
                    'indicatorcode', 'statvar', 'measurementmethod',
                    'observationabout', 'observationdate', 'unit'
                ]
                final_df = final_df.drop_duplicates(subset=composite_keys,
                                                    keep='first')
                temp_output_path = f"{output_file_path}.tmp"
                try:
                    final_df.to_csv(temp_output_path, index=False)
                    os.replace(temp_output_path, output_file_path)
                finally:
                    if os.path.exists(temp_output_path):
                        os.remove(temp_output_path)
                logging.info(
                    "Successfully merged and de-duplicated deleted historical data."
                )
        except Exception as e:
            logging.fatal(
                f"Could not read historical deleted data from GCS: {e}")

        file_util.file_copy(f'{FLAGS.gs_path}{FLAGS.historical_file}',
                            f'{output}/{FLAGS.historical_file}')

        expected_output_files = [
            FLAGS.historical_file, 'transformed_data_for_all_final.csv'
        ]
        actual_files = os.listdir(output)
        if Counter(expected_output_files) != Counter(actual_files):
            logging.fatal("Actual otuput files are not equal to expected files")
        else:
            logging.info("Successfully processed")
    except Exception as e:
        logging.fatal(f"An error occurred in the main function: {e}")


if __name__ == "__main__":
    _define_flags()
    app.run(main)
