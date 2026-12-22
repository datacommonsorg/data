# Copyright 2022 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the 'License');
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#         https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an 'AS IS' BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Class to store configuration parameters as a dictionary."""

import ast
from collections import OrderedDict
import os
import sys

from absl import flags
from absl import logging

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.append(_SCRIPT_DIR)
sys.path.append(os.path.dirname(_SCRIPT_DIR))
sys.path.append(os.path.dirname(os.path.dirname(_SCRIPT_DIR)))
sys.path.append(
    os.path.join(os.path.dirname(os.path.dirname(_SCRIPT_DIR)), 'util'))

from config_map import ConfigMap
import file_util
from mcf_file_util import get_numeric_value
import redaction

_FLAGS = flags.FLAGS

_DEFAULT_SPELL_ALLOWLIST = os.path.join(_SCRIPT_DIR, 'schema',
                                        'words_allowlist.txt')

# Config keys populated from identically named flags in define_config_flags().
_IDENTICAL_FLAG_CONFIG_KEYS = (
    'reconcile_nodes',
    'resume',
    'shard_input_by_column',
    'shard_prefix_length',
    'check_url',
    'recon_lookup_api',
    'recon_property',
    'input_data',
    'data_url',
    'input_encoding',
    'intermediate_dir',
    'aggregate_duplicate_svobs',
    'schemaless',
    'existing_statvar_mcf',
    'existing_schema_mcf',
    'statvar_dcid_remap_csv',
    'dc_api_key',
    'maps_api_key',
    'resolve_places',
    'places_csv',
    'places_resolved_csv',
    'place_type',
    'places_within',
    'place_resolver_local_only',
    'output_path',
    'output_columns',
    'skip_constant_csv_columns',
    'output_only_new_statvars',
    'generate_schema_mcf',
    'pv_map',
    'input_rows',
    'input_columns',
    'skip_rows',
    'header_rows',
    'header_columns',
    'parallelism',
    'output_counters',
    'spell_check',
    'spell_check_ignore_props',
    'debug',
    'log_level',
    'log_every_n',
    'generate_pvmap',
    'sample_pvmap',
    'sample_statvars',
    'data_context',
    'generate_statvar_name',
    'llm_generate_statvar_name',
)

# (flag_name, config_key) pairs mapping flags in define_config_flags() to
# config keys in get_default_config(), including renamed and duplicated keys.
_FLAG_TO_CONFIG_KEYS = tuple(
    (name, name) for name in _IDENTICAL_FLAG_CONFIG_KEYS) + (
        ('input_xls_sheets', 'input_xls'),
        ('spell_check_allow_list', 'spell_allowlist'),
        ('sanity_check_output', 'output_sanity_check'),
        ('spell_check_text', 'spell_check_text_only'),
        ('google_genai_key', 'google_api_key'),
        ('generate_pvmap', 'llm_data_annotation'),
    )


def define_config_flags(flag_values: flags.FlagValues = None) -> None:
    """Defines shared configuration command-line flags."""
    if flag_values is None:
        flag_values = _FLAGS

    flags.DEFINE_string(
        'config_file',
        '',
        'File with configuration parameters.',
        flag_values=flag_values,
    )
    flags.DEFINE_list(
        'data_url',
        [],
        'URLs to download the data from.',
        flag_values=flag_values,
    )
    flags.DEFINE_string(
        'shard_input_by_column',
        '',
        'Shard input data by unique values in column.',
        flag_values=flag_values,
    )
    flags.DEFINE_integer(
        'shard_prefix_length',
        sys.maxsize,
        'Shard input data by value prefix of given length.',
        flag_values=flag_values,
    )
    flags.DEFINE_list(
        'pv_map',
        [],
        'Comma separated list of namespace:file with property values.',
        flag_values=flag_values,
    )
    flags.DEFINE_list(
        'input_data',
        [],
        'Comma separated list of data files to be processed.',
        flag_values=flag_values,
    )
    flags.DEFINE_string(
        'input_encoding',
        'utf-8',
        'Encoding for input_data files.',
        flag_values=flag_values,
    )
    flags.DEFINE_list(
        'input_xls_sheets',
        [],
        'Comma separated list of sheet names within input_data xls files to be'
        ' processed.',
        flag_values=flag_values,
    )
    flags.DEFINE_string(
        'intermediate_dir',
        '',
        'Folder for intermediate files such as csv files converted from xls'
        ' input and the http request cache. Uses the current folder if not'
        ' set.',
        flag_values=flag_values,
    )
    flags.DEFINE_integer(
        'input_rows',
        sys.maxsize,
        'Number of rows per input file to process.',
        flag_values=flag_values,
    )
    flags.DEFINE_integer(
        'input_columns',
        sys.maxsize,
        'Number of columns in input file to process.',
        flag_values=flag_values,
    )
    flags.DEFINE_integer(
        'skip_rows',
        0,
        'Number of rows to skip at the beginning of the input file.',
        flag_values=flag_values,
    )
    flags.DEFINE_integer(
        'header_rows',
        -1,
        'Number of header rows with property-value mappings for columns. If -1,'
        ' will lookup PVs for all rows.',
        flag_values=flag_values,
    )
    flags.DEFINE_integer(
        'header_columns',
        -1,
        'Number of header columns with property-value mappings for rows. If -1,'
        ' will lookup PVs for all columns.',
        flag_values=flag_values,
    )
    flags.DEFINE_string(
        'aggregate_duplicate_svobs',
        None,
        'Aggregate SVObs with same place, date by one of the following: sum,'
        ' min or max.',
        flag_values=flag_values,
    )
    flags.DEFINE_bool(
        'schemaless',
        False,
        'Allow schemaless StatVars.',
        flag_values=flag_values,
    )
    flags.DEFINE_string(
        'output_path',
        '',
        'File prefix for output mcf, csv and tmcf.',
        flag_values=flag_values,
    )
    flags.DEFINE_list(
        'output_columns',
        [],
        'Comma separated list of columns to emit in the SVObs CSV output.',
        flag_values=flag_values,
    )
    flags.DEFINE_string(
        'existing_statvar_mcf',
        os.environ.get('EXISTING_STATVAR_MCF', ''),
        'StatVar MCF files for any existing stat var nodes to be reused.',
        flag_values=flag_values,
    )
    flags.DEFINE_string(
        'existing_schema_mcf',
        '',
        'StatVar MCF files for any existing schema nodes to be reused.',
        flag_values=flag_values,
    )
    flags.DEFINE_integer(
        'parallelism',
        0,
        'Number of parallel processes to use.',
        flag_values=flag_values,
    )
    flags.DEFINE_bool(
        'debug',
        False,
        'Enable debug messages.',
        flag_values=flag_values,
    )
    flags.DEFINE_integer(
        'log_level',
        logging.INFO,
        'Log level messages to be shown.',
        flag_values=flag_values,
    )
    flags.DEFINE_integer(
        'log_every_n',
        1,
        'Log one in N messages.',
        flag_values=flag_values,
    )

    # Flags for place name resolution
    flags.DEFINE_string(
        'dc_api_key',
        os.environ.get('DC_API_KEY', ''),
        'DataCommons v2 API key used for APIs such as v2/resolve',
        flag_values=flag_values,
    )
    flags.DEFINE_string(
        'maps_api_key',
        os.environ.get('MAPS_API_KEY', ''),
        'Maps API key for place lookup by name.',
        flag_values=flag_values,
    )
    flags.DEFINE_list(
        'places_csv',
        [],
        'CSV file with place names and dcids to match.',
        flag_values=flag_values,
    )
    flags.DEFINE_string(
        'places_resolved_csv',
        '',
        'CSV file with resolved place names and dcids to match.',
        flag_values=flag_values,
    )
    flags.DEFINE_list(
        'place_type',
        [],
        'List of place types for name resolution.',
        flag_values=flag_values,
    )
    flags.DEFINE_list(
        'places_within',
        [],
        'List of parent places for name resolution.',
        flag_values=flag_values,
    )
    flags.DEFINE_bool(
        'place_resolver_local_only',
        False,
        'Block external API calls in PlaceResolver and only use local files.',
        flag_values=flag_values,
    )
    flags.DEFINE_string(
        'statvar_dcid_remap_csv',
        '',
        'CSV file with existing DCIDs for generated statvars.',
        flag_values=flag_values,
    )
    flags.DEFINE_string(
        'output_counters',
        '',
        'CSV file with counters.',
        flag_values=flag_values,
    )

    flags.DEFINE_bool(
        'resume',
        False,
        'Resume processing to create output files not yet generated.',
        flag_values=flag_values,
    )
    flags.DEFINE_bool(
        'skip_constant_csv_columns',
        True,
        'Whether to drop CSV columns whose values remain constant.',
        flag_values=flag_values,
    )

    # Flags for spell checks
    flags.DEFINE_bool(
        'spell_check',
        True,
        'Run schema spell checker',
        flag_values=flag_values,
    )
    flags.DEFINE_string(
        'sanity_check_output',
        '',
        'File with list of spell errors',
        flag_values=flag_values,
    )
    flags.DEFINE_string(
        'spell_check_allow_list',
        _DEFAULT_SPELL_ALLOWLIST,
        'File with words to be allowed',
        flag_values=flag_values,
    )
    flags.DEFINE_bool(
        'spell_check_text',
        False,
        'if True, spell check quoted text values only.',
        flag_values=flag_values,
    )
    flags.DEFINE_list(
        'spell_check_ignore_props',
        None,
        'List of properties to ignore for spell check.',
        flag_values=flag_values,
    )

    # Flags for pvmap generation
    flags.DEFINE_bool(
        'generate_pvmap',
        True,
        'Generate PVmap',
        flag_values=flag_values,
    )
    flags.DEFINE_string(
        'google_genai_key',
        os.environ.get('GOOGLE_GENAI_KEY', ''),
        'Google API key for GenAI prompt.',
        flag_values=flag_values,
    )
    flags.DEFINE_string(
        'sample_pvmap',
        os.path.join(_SCRIPT_DIR, 'sample_pvmap.csv'),
        'Sample PVmap for gen AI.',
        flag_values=flag_values,
    )
    flags.DEFINE_string(
        'sample_statvars',
        os.path.join(_SCRIPT_DIR, 'sample_statvars.mcf'),
        'Sample statvars MCF for GenAI prompt.',
        flag_values=flag_values,
    )
    flags.DEFINE_string(
        'data_context',
        '',
        'Text file with metadata descriptions for data.',
        flag_values=flag_values,
    )
    flags.DEFINE_bool(
        'generate_statvar_name',
        False,
        'Generate names for Statvars.',
        flag_values=flag_values,
    )
    flags.DEFINE_bool(
        'llm_generate_statvar_name',
        False,
        'Generate names for Statvars.',
        flag_values=flag_values,
    )
    flags.DEFINE_bool(
        'enable_cloud_logging',
        False,
        'Enable cloud logging when running on cloud.',
        flag_values=flag_values,
    )

    # Flags for lookups in external services such as the Data Commons API.
    # A config file can also set these with the flag name as the parameter.
    flags.DEFINE_bool(
        'reconcile_nodes',
        True,
        'Reconcile generated nodes with the Data Commons schema.',
        flag_values=flag_values,
    )
    flags.DEFINE_bool(
        'recon_lookup_api',
        True,
        'Look up schema in the DC API for reconciliation.',
        flag_values=flag_values,
    )
    flags.DEFINE_list(
        'recon_property',
        [],
        'List of properties to be looked up for reconciliation.',
        flag_values=flag_values,
    )
    flags.DEFINE_bool(
        'resolve_places',
        False,
        'Resolve place names into dcids. Enabled if an API key or a places csv'
        ' is set.',
        flag_values=flag_values,
    )
    flags.DEFINE_bool(
        'check_url',
        True,
        'Check URLs in generated nodes.',
        flag_values=flag_values,
    )
    flags.DEFINE_bool(
        'output_only_new_statvars',
        True,
        'Drop statvars that exist in the DC API from the statvar MCF output.',
        flag_values=flag_values,
    )
    flags.DEFINE_bool(
        'generate_schema_mcf',
        True,
        'Generate MCF file with schema for new statvars.',
        flag_values=flag_values,
    )


def get_default_config() -> dict:
    """Returns the default config as a dict of config parameters and values."""
    return {
        # 'config parameter in snake_case': value
        'ignore_numeric_commas':
            True,  # Numbers may have commas
        # Boolean settings read by the processor. Listing them here lets a
        # config file turn them off with 'False' or '0'.
        'match_substring_word_boundary':
            True,  # Partial key matches must be whole words.
        'reconcile_nodes':
            True,  # Reconcile generated nodes with the DC schema.
        'drop_statvars_with_dup_svobs':
            True,  # Drop StatVars that have duplicate observations.
        'resume':
            False,  # Only create output files that don't exist.
        'shard_input_by_column':
            '',
        'shard_prefix_length':
            sys.maxsize,
        # Boolean settings read by modules the processor calls, with the
        # defaults used in their code.
        'check_url':
            True,  # Check URLs in generated nodes.
        'ignore_non_alphanum':
            True,  # Ignore non-alphanumeric characters in n-gram matches.
        'maps_api_text_search':
            True,  # Use the Maps API text search to resolve places.
        'resolver_normalize_key':
            True,  # Normalize place names before a resolver cache lookup.
        'use_place_names':
            True,  # Also match the place name without its parent names.
        'recon_lookup_api':
            True,  # Look up schema in the DC API for recon.
        'recon_property': [],
        'recon_keep_legacy_svobs':
            True,
        'llm_response_drop_extra_output':
            True,  # Drop LLM output outside the expected format.
        'output_nodes_with_additions':
            False,  # Output existing nodes whose PVs differ.
        'input_reference_column':
            '#input',
        'input_min_columns_per_row':
            2,
        'input_data': [],
        'data_url': [],
        'input_encoding':
            'utf-8',
        'input_xls': [],
        'intermediate_dir':
            '',
        'pv_map_drop_undefined_nodes':
            (False),  # Don't drop undefined PVs in the column PV Map.
        'duplicate_svobs_key':
            '#ErrorDuplicateSVObs',
        'duplicate_statvars_key':
            '#ErrorDuplicateStatVar',
        'drop_statvars_without_svobs':
            1,
        # Aggregate values for duplicate SVObs with the same statvar, place, date
        # and units with one of the following functions:
        #   sum: Add all values.
        #   min: Set the minimum value.
        #   max: Set the maximum value.
        # Internal property in PV map to aggregate values for a specific statvar.
        'aggregate_key':
            '#Aggregate',
        # Aggregation type duplicate SVObs for all statvars.
        'aggregate_duplicate_svobs':
            None,
        'merged_pvs_property':
            '#MergedSVObs',
        'multi_value_properties': [
            'name', 'alternateName', 'measurementDenominator'
        ],
        # Enable schemaless StatVars,
        # If True, allow statvars with capitalized property names.
        # Those properties are commented out when generating MCF but used for
        # statvar dcid.
        'schemaless':
            False,
        # Whether to lookup DC API and drop undefined PVs in statvars.
        'schemaless_statvar_comment_undefined_pvs':
            False,
        'default_statvar_pvs':
            OrderedDict({
                'typeOf': 'dcs:StatisticalVariable',
                'measurementQualifier': '',
                'statType': 'dcs:measuredValue',
                'measuredProperty': 'dcs:count',
                'populationType': '',
                'memberOf': '',
                'name': '',
                'nameWithLanguage': '',
                'alternateName': '',
                'description': '',
                'descriptionUrl': '',
            }),
        'statvar_dcid_ignore_properties': [
            'description', 'name', 'nameWithLanguage', 'descriptionUrl',
            'alternateName'
        ],
        'statvar_dcid_ignore_values': ['measuredValue', 'StatisticalVariable'],
        'default_svobs_pvs':
            OrderedDict({
                'typeOf': 'dcs:StatVarObservation',
                'observationDate': '',
                'observationAbout': '',
                'value': '',
                'observationPeriod': '',
                'measurementMethod': '',
                'unit': '',
                'scalingFactor': '',
                'variableMeasured': '',
                'measurementResult': '',
                '#Aggregate': '',
            }),
        'required_statvar_properties': [
            'measuredProperty',
            'populationType',
        ],
        'required_statvarobs_properties': [
            'variableMeasured',
            'observationAbout',
            'observationDate',
            'value',
        ],
        # Settings to compare StatVars with existing statvars to reuse dcids.
        'existing_statvar_mcf':
            os.environ.get('EXISTING_STATVAR_MCF', ''),
        'existing_schema_mcf':
            '',
        'statvar_fingerprint_ignore_props': [
            'Node',
            'dcid',
            'name',
            'nameWithLanguage',
            'alternateName',
            'description',
            'descriptionUrl',
            'provenance',
            'memberOf',
            'member',
            'relevantVariable',
        ],
        'statvar_fingerprint_include_props': [],
        # File with generated DCIDs remapped to existing dcids.
        # This is used for schemaless statvars that can't be matched with
        # existing statvars using property:value
        'statvar_dcid_remap_csv':
            '',
        # Use numeric data in any column as a value.
        # It may still be dropped if no SVObs can be constructed out of it.
        # If False, SVObs is only emitted for PVs that have a map for 'value',
        # for example, 'MyColumn': { 'value': '@Data' }
        'use_all_numeric_data_values':
            False,
        # Number format in input.
        'number_decimal':
            '.',  # decimal character
        'number_separator':
            ', ',  # separators stripped.
        # Word separator, used to split words into phrases for PV map lookups.
        'word_delimiter':
            ' ',
        # Enable merged cells that inherit PVs from previous column.
        'merged_cells':
            sys.maxsize,
        # List of default PVS maps to lookup column values if there is no map for a
        # column name.
        'default_pv_maps': ['GLOBAL'],
        # Row and column indices with content to be looked up in pv_maps.
        'mapped_rows':
            0,
        'mapped_columns': [],
        'show_counters_every_n':
            0,
        'show_counters_every_sec':
            30,
        # Settings for place name resolution
        'dc_api_key':
            os.environ.get('DC_API_KEY', ''),
        'maps_api_key':
            os.environ.get('MAPS_API_KEY', ''),
        'resolve_places':
            False,
        'places_csv': [],
        'places_resolved_csv':
            '',
        'place_type': [],
        'places_within': [],
        'place_resolver_local_only':
            False,

        # Filter settings
        'filter_data_min_value':
            None,
        'filter_data_max_value':
            None,
        'filter_data_max_change_ratio':
            None,
        'filter_data_max_yearly_change_ratio':
            None,

        # Output options
        'output_path':
            '',
        'generate_statvar_mcf':
            True,  # Generate MCF file with all statvars
        'generate_csv':
            True,  # Generate CSV with SVObs
        'output_csv_mode':
            'w',  # Overwrite output CSV file.
        'output_columns': [],
        'generate_tmcf':
            True,  # Generate tMCF for CSV columns
        'skip_constant_csv_columns':
            True,
        'output_only_new_statvars':
            True,  # Drop existing statvars.
        'output_precision_digits':
            5,  # Round floating values to 5 decimal digits.
        'generate_schema_mcf':
            True,
        'generate_provisional_schema':
            True,
        # Settings for DC API.
        'dc_api_root':
            os.environ.get('DC_API_ROOT', 'https://api.datacommons.org'),
        'dc_api_use_cache':
            False,
        'dc_api_batch_size':
            100,
        # Settings from flags
        'pv_map': [],
        'input_rows':
            sys.maxsize,
        'input_columns':
            sys.maxsize,
        'skip_rows':
            0,
        'ignore_rows': [0],
        'header_rows':
            -1,
        'header_columns':
            -1,
        'process_rows': [0],
        'parallelism':
            0,
        'output_counters':
            '',

        # Settings for spell checks
        'spell_check':
            True,
        'spell_allowlist':
            _DEFAULT_SPELL_ALLOWLIST,
        'spell_allow_words': [],
        'output_sanity_check':
            '',
        'spell_check_text_only':
            False,
        'spell_check_ignore_props':
            None,
        'debug':
            False,
        'log_level':
            logging.INFO,
        'log_every_n':
            1,

        # Settings for PV Map generator
        'generate_pvmap':
            True,
        'google_api_key':
            os.environ.get('GOOGLE_GENAI_KEY', ''),
        'sample_pvmap':
            os.path.join(_SCRIPT_DIR, 'sample_pvmap.csv'),
        'sample_statvars':
            os.path.join(_SCRIPT_DIR, 'sample_statvars.mcf'),
        'data_context':
            '',
        'llm_data_annotation':
            True,

        # Settings for statvar name generator
        'generate_statvar_name':
            False,  # Generate names for StatVars
        'llm_generate_statvar_name':
            False,
    }


def init_config_from_flags(
    filename: str = None,
    flag_values: flags.FlagValues = None,
) -> ConfigMap:
    """Returns a Config object with parameters loaded from flags and a file.

  Args:
    filename: name of the file to load.
    flag_values: optional absl FlagValues to overlay parsed flag values from.
      Defaults to flags.FLAGS when None.

  Returns:
    Config object with all the parameters loaded into the config_dict.
  """
    config_dict = get_default_config()
    fv = _FLAGS if flag_values is None else flag_values
    if fv.is_parsed():
        for flag_name, config_key in _FLAG_TO_CONFIG_KEYS:
            if flag_name in fv:
                value = fv[flag_name].value
                if isinstance(value, list):
                    value = list(value)
                config_dict[config_key] = value
    if isinstance(filename, dict):
        config_dict.update(filename)
        filename = None
    elif isinstance(filename, ConfigMap):
        config_dict.update(filename.get_configs())
    elif isinstance(filename, str):
        file_config = {}
        # Check if filename is a file.
        config_files = file_util.file_get_matching(filename)
        if config_files:
            # Load config from file.
            file_config = file_util.file_load_py_dict(config_files)
        elif ':' in filename:
            # Try parsing config as a string
            file_config = _parse_dict(filename)
        if file_config:
            update_config(file_config, config_dict)
    else:
        logging.error(f'Unknown config {filename}, ignored')
    redaction.register_secrets_from_mapping(config_dict)
    _set_verbosity(config_dict)
    config = ConfigMap(config_dict=config_dict)
    return config


def _set_verbosity(config: dict):
    """Set logging verbosity by the config."""
    if config.get('debug'):
        logging.set_verbosity(1)
    if config.get('log_level'):
        logging.set_verbosity(config.get('log_level'))
    logging.info(f'Logging verbosity {logging.get_verbosity()}')


def set_config_value(param: str, value: str, config: dict):
    """Set the config value for the param with the original type."""
    if param is None:
        return
    if isinstance(config, ConfigMap):
        config = config.get_configs()
    orig_value = config.get(param)
    if orig_value is None:
        # Use the default of a flag with the same name, if one is defined,
        # so that values such as 'False' or '0' get the flag's type.
        orig_value = _get_flag_default(param)
    if orig_value is not None:
        value = get_value_type(value, orig_value)
    config[param] = value


def _get_flag_default(param: str):
    """Returns the default value of the flag named param, or None."""
    defaults = get_default_config()
    if param in defaults:
        return defaults[param]
    extra_flag_defaults = {
        'config_file': '',
        'enable_cloud_logging': False,
        'input_xls_sheets': [],
        'spell_check_allow_list': _DEFAULT_SPELL_ALLOWLIST,
        'sanity_check_output': '',
        'spell_check_text': False,
        'google_genai_key': '',
    }
    return extra_flag_defaults.get(param)


def update_config(new_config: dict, config: dict) -> dict:
    """Add values from the new_config into config and return the updated dict."""
    for key, value in new_config.items():
        set_config_value(key, value, config)
    return config


def get_value_type(value: str, default_value):
    """Returns value in the type of value_type."""
    if value is None:
        return value
    value_type = type(default_value)
    if value_type is list:
        # Convert value to list
        if isinstance(value, list):
            return value
        default_element = ''
        if len(default_value) > 0:
            default_element = default_value[0]
        if isinstance(value, str):
            value = value.strip()
            if value:
                if value[0] == '[':
                    value = value[1:]
                if value[-1] == ']':
                    value = value[:-1]
        return [
            get_value_type(v.strip(), default_element)
            for v in str(value).split(',')
        ]
    if value_type is str:
        return str(value).strip()
    if value_type is int or value_type is float:
        return get_numeric_value(value)
    if value_type is bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            match value.strip().lower():
                case 'true' | 'yes' | 'on':
                    return True
                case 'false' | 'no' | 'off' | '':
                    return False
        number = get_numeric_value(value)
        if number is None:
            logging.error(
                f'Invalid boolean value {value}, using default {default_value}')
            return default_value
        return number > 0
    if value_type is dict or value_type is OrderedDict:
        if isinstance(value, str):
            logging.info(
                f'Converting {redaction.redact_config_string(value)} to dict')
            value = value.strip()
            if value and value[0] == '{':
                value = _parse_dict(value)
            elif '=' in value:
                # Dict is a list of key=value, pairs.
                pv = {}
                for prop_value in value.split(','):
                    prop, val = prop_value.split('=', 1)
                    prop = prop.strip()
                    pv[prop] = val.strip()
                value = pv
    return value


def _parse_dict(dict_str: str) -> dict:
    """Returns a dict parsed from text string."""
    try:
        return ast.literal_eval(dict_str)
    except (NameError, ValueError):
        logging.error(
            f'Unable to parse dict {redaction.redact_config_string(dict_str)}')
    return {}
