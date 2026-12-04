# Copyright 2024 Google LLC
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

import json
import os
from pathlib import Path
import sys

from absl import app
from absl import flags
from absl import logging
import numpy as np
import pandas as pd

_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.append(os.path.join(_MODULE_DIR, '../../../util/'))
import file_util

_FLAGS = flags.FLAGS


def _define_flags() -> None:
    """Defines command-line flags for this script."""
    flags.DEFINE_string('input_file_path', 'input_files', 'Input files path')
    flags.DEFINE_string(
        'config_file',
        'gs://unresolved_mcf/cdc/environmental/import_configs.json',
        'Config file path')
    flags.DEFINE_string('output_file_path', 'output', 'Output files path')


_INPUT_FILE_PATH = None
_OUTPUT_FILE_PATH = None

# Mapping of column names in file to StatVar names.
STATVARS = {
    "DS_PM_pred": "Mean_Concentration_AirPollutant_PM2.5",
    "ds_pm_pred": "Mean_Concentration_AirPollutant_PM2.5",
    "ds_pm_stdd": "Mean_Concentration_AirPollutant_PM2.5_StandardError",
    "DS_O3_pred": "Mean_Concentration_AirPollutant_Ozone",
    "ds_o3_pred": "Mean_Concentration_AirPollutant_Ozone",
    "PM25_max_pred": "Max_Concentration_AirPollutant_PM2.5",
    "PM25_med_pred": "Median_Concentration_AirPollutant_PM2.5",
    "PM25_mean_pred": "Mean_Concentration_AirPollutant_PM2.5",
    "PM25_pop_pred": "PopulationWeighted_Concentration_AirPollutant_PM2.5",
    "O3_max_pred": "Max_Concentration_AirPollutant_Ozone",
    "O3_med_pred": "Median_Concentration_AirPollutant_Ozone",
    "O3_mean_pred": "Mean_Concentration_AirPollutant_Ozone",
    "O3_pop_pred": "PopulationWeighted_Concentration_AirPollutant_Ozone"
}


def format_date_column(df: pd.DataFrame, date_col: str = "date") -> pd.Series:
    """Parses CDC date format %d%b%Y (e.g. 01Jan2001) to ISO %Y-%m-%d."""
    return pd.to_datetime(df[date_col], format="%d%b%Y",
                          errors="raise").dt.strftime("%Y-%m-%d")


def format_county_dcid(df: pd.DataFrame,
                       state_col: str = "statefips",
                       county_col: str = "countyfips") -> pd.Series:
    """Constructs county DCID from state and county FIPS columns."""
    return ("geoId/" + df[state_col].astype(str).str.zfill(2) +
            df[county_col].astype(str).str.zfill(3))


def _clean_county_pm_file(input_file_path: str, output_file_name: str,
                          outputpath: str) -> None:
    """Cleans and shards County-level PM2.5 CSV data into 4 output shards."""
    num_shards = 4
    base_name, ext = os.path.splitext(output_file_name)
    shard_paths = []
    for idx in range(num_shards):
        shard_file_name = f"{base_name}_{idx}{ext}"
        if not os.path.isabs(shard_file_name):
            shard_output_path = os.path.join(outputpath, shard_file_name)
        else:
            shard_output_path = shard_file_name
        shard_paths.append(shard_output_path)

    # TODO: Transition from equal row-count sharding to deterministic 5-year
    # date-range sharding (`shard_idx = min((year - 2001) // 5, num_shards - 1)`)
    # once the baseline `latest_version` in GCS is re-baselined.
    with open(input_file_path, 'r') as f:
        total_rows = sum(1 for _ in f) - 1
    if total_rows <= 0:
        raise ValueError(f"Input file {input_file_path} contains "
                         f"no data rows (total_rows={total_rows}).")
    base_size = total_rows // num_shards
    rem_size = total_rows % num_shards
    shard_sizes = [
        base_size + 1 if i < rem_size else base_size for i in range(num_shards)
    ]

    chunk_size = 500_000
    shard_idx = 0
    shard_written = 0
    first_chunk = True

    for chunk in pd.read_csv(input_file_path, chunksize=chunk_size):
        chunk["date"] = format_date_column(chunk)
        chunk["statefips"] = chunk["statefips"].astype(str).str.zfill(2)
        chunk["countyfips"] = chunk["countyfips"].astype(str).str.zfill(3)
        chunk["dcid"] = format_county_dcid(chunk)

        if first_chunk:
            for p in shard_paths:
                pd.DataFrame(columns=chunk.columns).to_csv(p, index=False)
            first_chunk = False

        start_idx = 0
        while start_idx < len(chunk):
            if shard_idx < num_shards - 1:
                remaining_in_shard = shard_sizes[shard_idx] - shard_written
                end_idx = min(start_idx + remaining_in_shard, len(chunk))
            else:
                end_idx = len(chunk)

            sub_chunk = chunk.iloc[start_idx:end_idx]

            sub_chunk.to_csv(shard_paths[shard_idx],
                             mode='a',
                             header=False,
                             float_format='%.6f',
                             index=False)
            shard_written += len(sub_chunk)
            start_idx = end_idx

            if (shard_idx < num_shards - 1 and
                    shard_written >= shard_sizes[shard_idx]):
                shard_idx += 1
                shard_written = 0

    for p in shard_paths:
        logging.info(f"Finished cleaning file {os.path.basename(p)}!")


_REQUIRED_CDCPM25_COLUMNS = (
    'year',
    'date',
    'statefips',
    'countyfips',
    'pm25_mean_pred',
)


def _normalize_cdcpm25_dates(dates: pd.Series, source_desc: str) -> pd.Series:
    """Normalizes CDC `%d%b%Y` (e.g. `01JAN2001`) or ISO `%Y-%m-%d` dates."""
    cleaned = dates.astype(str).str.strip()
    iso_mask = cleaned.str.match(r'^\d{4}-\d{2}-\d{2}$')
    result = pd.Series(index=cleaned.index, dtype='object')
    if iso_mask.any():
        try:
            result.loc[iso_mask] = pd.to_datetime(
                cleaned.loc[iso_mask], format='%Y-%m-%d',
                errors='raise').dt.strftime('%Y-%m-%d')
        except ValueError as exc:
            raise ValueError(
                f'Invalid ISO date in {source_desc}: {exc}') from exc
    non_iso = ~iso_mask
    if non_iso.any():
        try:
            result.loc[non_iso] = pd.to_datetime(
                cleaned.loc[non_iso].str.upper(),
                format='%d%b%Y',
                errors='raise',
            ).dt.strftime('%Y-%m-%d')
        except ValueError as exc:
            raise ValueError(
                f'Invalid CDC %d%b%Y date in {source_desc}: {exc}') from exc
    return result


def _normalize_cdcpm25_fips(
    state_fips: pd.Series,
    county_fips: pd.Series,
    source_desc: str,
) -> tuple[pd.Series, pd.Series, pd.Series]:
    """Validates and zero-pads state/county FIPS into `(state_2, county_3, dcid)`."""
    state_clean = state_fips.astype(str).str.strip()
    county_clean = county_fips.astype(str).str.strip()

    invalid_state = ~state_clean.str.match(r'^\d{1,2}$')
    if invalid_state.any():
        bad_vals = state_clean[invalid_state].unique()[:5].tolist()
        raise ValueError(
            f'Invalid statefips values {bad_vals} in {source_desc}')
    state_padded = state_clean.str.zfill(2)

    five_digit_mask = county_clean.str.match(r'^\d{5}$')
    if five_digit_mask.any():
        mismatched = five_digit_mask & (county_clean.str.slice(0, 2)
                                        != state_padded)
        if mismatched.any():
            bad_pairs = list(
                zip(state_clean[mismatched].head(5),
                    county_clean[mismatched].head(5)))
            raise ValueError(
                f'Mismatched statefips/countyfips pairs {bad_pairs} in '
                f'{source_desc}')
        county_clean = county_clean.where(~five_digit_mask,
                                          county_clean.str.slice(2, 5))

    invalid_county = ~county_clean.str.match(r'^\d{1,3}$')
    if invalid_county.any():
        bad_vals = county_clean[invalid_county].unique()[:5].tolist()
        raise ValueError(
            f'Invalid countyfips values {bad_vals} in {source_desc}')
    county_padded = county_clean.str.zfill(3)
    dcid = 'geoId/' + state_padded + county_padded
    return state_padded, county_padded, dcid


def _clean_county_pm_file_by_year(input_file_path: str, output_file_name: str,
                                  outputpath: str) -> None:
    """Cleans County PM2.5 CSV into 4 deterministic 5-year shards for CDCPM25.

    Shards:
      - shard 0 (`_0.csv`): 2001-2005
      - shard 1 (`_1.csv`): 2006-2010
      - shard 2 (`_2.csv`): 2011-2015
      - shard 3 (`_3.csv`): 2016+ (accumulates future annual releases without
        shifting rows across historical shards)
    """
    num_shards = 4
    base_name, ext = os.path.splitext(output_file_name)
    shard_paths = []
    for idx in range(num_shards):
        shard_file_name = f'{base_name}_{idx}{ext}'
        shard_output_path = (shard_file_name if os.path.isabs(shard_file_name)
                             else os.path.join(outputpath, shard_file_name))
        shard_paths.append(shard_output_path)
    shard_tmp_paths = [f'{p}.tmp' for p in shard_paths]

    chunk_size = 500_000
    first_chunk = True
    total_valid_rows = 0
    total_dropped_rows = 0

    try:
        with pd.read_csv(input_file_path,
                         chunksize=chunk_size,
                         dtype=str,
                         keep_default_na=False) as reader:
            for chunk in reader:
                if first_chunk:
                    missing_cols = [
                        c for c in _REQUIRED_CDCPM25_COLUMNS
                        if c not in chunk.columns
                    ]
                    if missing_cols:
                        raise ValueError(
                            f'Missing required columns {missing_cols} in '
                            f'{input_file_path}; got {list(chunk.columns)}')

                years_clean = chunk['year'].astype(str).str.strip()
                invalid_years = ~years_clean.str.match(r'^\d{4}$')
                if invalid_years.any():
                    bad_years = years_clean[invalid_years].unique()[:5].tolist()
                    raise ValueError(
                        f'Invalid year values {bad_years} in {input_file_path}')
                years_int = years_clean.astype(int)
                if (years_int < 2001).any():
                    bad_years = years_int[years_int <
                                          2001].unique()[:5].tolist()
                    raise ValueError(
                        f'Unsupported year(s) < 2001 ({bad_years}) in '
                        f'{input_file_path}')

                chunk['year'] = years_clean
                chunk['date'] = _normalize_cdcpm25_dates(
                    chunk['date'], input_file_path)
                state_pad, county_pad, dcid = _normalize_cdcpm25_fips(
                    chunk['statefips'], chunk['countyfips'], input_file_path)
                chunk['statefips'] = state_pad
                chunk['countyfips'] = county_pad
                chunk['dcid'] = dcid

                if first_chunk:
                    out_cols = list(chunk.columns)
                    for tmp_p in shard_tmp_paths:
                        pd.DataFrame(columns=out_cols).to_csv(tmp_p,
                                                              index=False)
                    first_chunk = False

                pm_raw = chunk['pm25_mean_pred'].astype(str).str.strip()
                pm_num = pd.to_numeric(pm_raw, errors='coerce')
                valid_mask = pm_num.notna() & np.isfinite(pm_num)
                dropped_in_chunk = int((~valid_mask).sum())
                total_dropped_rows += dropped_in_chunk
                if not valid_mask.any():
                    continue

                valid_chunk = chunk.loc[valid_mask].copy()
                valid_chunk['pm25_mean_pred'] = pm_raw.loc[valid_mask]
                shard_indices = ((years_int.loc[valid_mask] - 2001) // 5).clip(
                    lower=0, upper=num_shards - 1)

                for shard_idx, grp in valid_chunk.groupby(shard_indices,
                                                          sort=True):
                    grp.to_csv(shard_tmp_paths[int(shard_idx)],
                               mode='a',
                               header=False,
                               index=False)
                total_valid_rows += len(valid_chunk)

        if first_chunk or total_valid_rows <= 0:
            raise ValueError(
                f'Input file {input_file_path} contains no valid numeric '
                f'pm25_mean_pred rows (valid={total_valid_rows}, '
                f'dropped={total_dropped_rows}).')

        for tmp_p, final_p in zip(shard_tmp_paths, shard_paths):
            os.replace(tmp_p, final_p)
            logging.info(f'Finished cleaning file {os.path.basename(final_p)}!')
        logging.info(f'Completed year-sharded cleaning for {input_file_path}: '
                     f'valid_rows={total_valid_rows}, '
                     f'dropped_non_numeric={total_dropped_rows}')
    except Exception:
        for tmp_p in shard_tmp_paths:
            if os.path.exists(tmp_p):
                try:
                    os.remove(tmp_p)
                except OSError:
                    pass
        raise


def _clean_county_ozone_file(input_file_path: str, output_file_path: str,
                             output_file_name: str) -> None:
    """Cleans County-level Ozone CSV data in streaming chunks."""
    chunk_size = 500_000
    first_chunk = True
    for chunk in pd.read_csv(input_file_path, chunksize=chunk_size):
        chunk["date"] = format_date_column(chunk)
        chunk["statefips"] = chunk["statefips"].astype(str).str.zfill(2)
        chunk["countyfips"] = chunk["countyfips"].astype(str).str.zfill(3)
        chunk["dcid"] = format_county_dcid(chunk)
        if first_chunk:
            chunk.to_csv(output_file_path, float_format='%.6f', index=False)
            first_chunk = False
        else:
            chunk.to_csv(output_file_path,
                         mode='a',
                         header=False,
                         float_format='%.6f',
                         index=False)
    if first_chunk:
        raise ValueError(f"Input file {input_file_path} contains no data rows.")
    logging.info(f"Finished cleaning file {output_file_name}!")


def _clean_census_tract_file(input_file_name: str, input_file_path: str,
                             output_file_path: str,
                             output_file_name: str) -> None:
    """Cleans and melts Census Tract-level PM2.5 or Ozone CSV data."""
    chunk_size = 500_000
    first_chunk = True
    if "PM2.5" in input_file_name:
        census_tract = "ds_pm"
    elif "Ozone" in input_file_name:
        census_tract = "ds_o3"
    else:
        census_tract = None

    for chunk in pd.read_csv(input_file_path, chunksize=chunk_size):
        chunk["date"] = format_date_column(chunk)

        if "Census" in input_file_name:
            if "PM2.5" in input_file_name:
                chunk = pd.melt(chunk,
                                id_vars=[
                                    'year', 'date', 'statefips', 'countyfips',
                                    'ctfips', 'latitude', 'longitude'
                                ],
                                value_vars=[
                                    str(census_tract + '_pred'),
                                    str(census_tract + '_stdd')
                                ],
                                var_name='StatisticalVariable',
                                value_name='Value')
            elif "Ozone" in input_file_name:
                chunk = pd.melt(chunk,
                                id_vars=[
                                    'year', 'date', 'statefips', 'countyfips',
                                    'ctfips', 'latitude', 'longitude',
                                    census_tract + '_stdd'
                                ],
                                value_vars=[str(census_tract + '_pred')],
                                var_name='StatisticalVariable',
                                value_name='Value')
            chunk = chunk.rename(columns={census_tract + '_stdd': 'Error'})
            chunk['ctfips'] = chunk['ctfips'].astype(str).str.zfill(11)
            chunk["dcid"] = "geoId/" + chunk["ctfips"].astype(str)
            chunk['StatisticalVariable'] = chunk['StatisticalVariable'].map(
                STATVARS)
        if first_chunk:
            chunk.to_csv(output_file_path, float_format='%.6f', index=False)
            first_chunk = False
        else:
            chunk.to_csv(output_file_path,
                         mode='a',
                         header=False,
                         float_format='%.6f',
                         index=False)
    if first_chunk:
        raise ValueError(f"Input file {input_file_path} contains no data rows.")
    logging.info(f"Finished cleaning file {output_file_name}!")


def clean_air_quality_data(configs, importname, inputpath, outputpath):
    """
    Args:
        configs: dictionary of all info required for this import 
                such as source urls, input and output file names
                for the 4 cdc imports.
        importname: name of the import
        inputpath: path to a comma-separated CDC air quality data file
        outputpath: path for the cleaned csv to be stored
    Returns:
        a cleaned csv file
    """
    try:
        logging.info(f"import name from command line {importname}")
        import_found = False
        for config in configs:
            if config["import_name"] == importname:
                import_found = True
                files = config["files"]
                for file_info in files:
                    output_file_name = file_info["output_file_name"]
                    input_file_name = file_info["input_file_name"]
                    input_file_path = os.path.join(inputpath, input_file_name)
                    output_file_path = os.path.join(outputpath,
                                                    output_file_name)
                    logging.info(f"input_file_name: {input_file_name}")
                    logging.info(f"output_file_name: {output_file_name}")
                    if str(input_file_name).endswith('.csv'):
                        logging.info(f"Cleaning {input_file_name} ....")
                        logging.info(f"Cleaning {input_file_path} ....")
                        try:
                            if ("County" in input_file_name and
                                    "PM" in input_file_name):
                                if (config.get("shard_by_year", False) or
                                        importname == "CDCPM25"):
                                    _clean_county_pm_file_by_year(
                                        input_file_path, output_file_name,
                                        outputpath)
                                else:
                                    _clean_county_pm_file(
                                        input_file_path, output_file_name,
                                        outputpath)
                            elif ("County" in input_file_name and
                                  "Ozone" in input_file_name):
                                _clean_county_ozone_file(
                                    input_file_path, output_file_path,
                                    output_file_name)
                            else:
                                _clean_census_tract_file(
                                    input_file_name, input_file_path,
                                    output_file_path, output_file_name)
                        except Exception as e:
                            logging.error(
                                f"Error cleaning {input_file_name}: {e}")
                            raise
        if not import_found:
            raise ValueError(
                f"Import name '{importname}' not found in configuration")
    except Exception as e:
        logging.fatal(f"Error while processing the data: {e}")


def _load_configs(config_file: str, importname: str) -> list:
    """Loads import_configs.json, resolving script-relative paths and fallback."""
    resolved = config_file
    if (not resolved.startswith('gs://') and not os.path.isabs(resolved) and
            not os.path.exists(resolved)):
        resolved = os.path.join(_MODULE_DIR, resolved)
    logging.info(f'Loading config: {resolved}')
    with file_util.FileIO(resolved, 'r') as f:
        configs = json.load(f)
    if not any(c.get('import_name') == importname for c in configs):
        local_cfg = os.path.join(_MODULE_DIR, 'import_configs.json')
        if os.path.exists(local_cfg) and os.path.abspath(
                local_cfg) != os.path.abspath(resolved):
            logging.info(
                f'Import {importname} not found in {resolved}; loading local '
                f'config {local_cfg}')
            with file_util.FileIO(local_cfg, 'r') as f:
                configs = json.load(f)
    return configs


def main(argv):
    """Main function to generate the cleaned csv file."""
    if len(argv) < 2:
        logging.fatal(
            "Missing import name argument. Usage: parse_air_quality.py <import_name>"
        )
        return
    global _INPUT_FILE_PATH, _OUTPUT_FILE_PATH
    _INPUT_FILE_PATH = os.path.join(_MODULE_DIR, _FLAGS.input_file_path)
    Path(_INPUT_FILE_PATH).mkdir(parents=True, exist_ok=True)
    _OUTPUT_FILE_PATH = os.path.join(_MODULE_DIR, _FLAGS.output_file_path)
    Path(_OUTPUT_FILE_PATH).mkdir(parents=True, exist_ok=True)
    importname = argv[1]
    config = _load_configs(_FLAGS.config_file, importname)
    logging.info("Started processing the script...!")
    clean_air_quality_data(config, importname, _INPUT_FILE_PATH,
                           _OUTPUT_FILE_PATH)
    logging.info("Finished processing the script...!")


if __name__ == "__main__":
    _define_flags()
    app.run(main)
