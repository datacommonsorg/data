# Copyright 2026 Google LLC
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
"""Utilities to test statvar imports.

StatVar imports use a JSON test config for regression tests that invoke
statvar processor with a specified set of configs on a test input and
verifies the expected output files.
The test config is a file named statvar_test_config.json in the import folder,
or statvar_test_config_<name>.json for an import with more than one.
The test config is a list of statvar processor command line invocation
settings with each invocation as a dictionary with the following sections:
  test_name: name of the test for logs
  env_file: a file with environment variables such as API keys
  statvar_processor_args: dictionary with the command line arguments
    for statvar processor. Input files are copied into the test temp dir.
  statvar_processor_config_override: (optional) dictionary of statvar processor
    configs for the test, such as 'reconcile_nodes', that override the options
    in the import's config_file and _DEFAULT_TEST_PROCESSOR_CONFIG.
    ('statvar_processor_config' is also supported as an alias.)
  expected_error_counters: (optional) list of error counters of the statvar
    processor that are expected for the test, such as 'error-unresolved-place'.
    A test fails if the statvar processor has any other error counter.
  statvar_processor_outputs:
    A list of expected output files mapped to output files.

  All file references are relative to the import folder with the
  test config.

Example:
[
  {
    "test_name": "Test_Import",
    "statvar_processor_args": {
      "config_file": "metadata.csv",
      "pv_map": "import_pvmap.csv",
      "places_resolved_csv": "places.csv",
      "input_data": "test_data/sample_input.csv",
      "existing_statvar_mcf": "test_data/existing_stat_vars.mcf",
      "output_path": "output/sample_output"
    },
    "statvar_processor_config_override": {
      "header_rows": 2
    },
    "statvar_processor_outputs": [
      {
        "output_name": "Test_Import_Observations",
        "output_file": "output/sample_output.csv",
        "expected_output_file": "test_data/sample_output.csv"
      }
    ]
  }
]

"""

import ast
import json
import os
import pprint
import re
import subprocess
import sys
import tempfile
import threading
import time

from absl import app
from absl import flags
from absl import logging

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.append(_SCRIPT_DIR)
sys.path.append(os.path.dirname(_SCRIPT_DIR))
sys.path.append(os.path.dirname(os.path.dirname(_SCRIPT_DIR)))
sys.path.append(
    os.path.join(os.path.dirname(os.path.dirname(_SCRIPT_DIR)), 'util'))

from counters import Counters
import file_util
from mcf_diff import diff_mcf_files

from util import redaction_util

_FLAGS = flags.FLAGS

# Environment variables with API keys removed for the statvar processor.
_API_KEY_ENV_VARS = [
    'DC_API_KEY',
    'MAPS_API_KEY',
    'GOOGLE_GENAI_KEY',
    'SEARCH_API_KEY',
]

# Keys reserved for top-level metadata in the run_tests() / verify_outputs()
# result dictionaries.
_RESERVED_TEST_NAMES = {
    'status', 'temp_dir', 'error', 'returncode', 'new_files', 'modified_files',
    'deleted_files', 'log'
}
_RESERVED_OUTPUT_NAMES = {'status'}

# Remote URI prefixes rejected in hermetic test configs unless opted in.
_REMOTE_PATH_PREFIXES = ('gs://', 'http://', 'https://')

# Statvar processor input file flags copied into test_dir before running so
# committed files in the import folder or test_data/ cannot be modified in place.
_INPUT_FILE_ARGS = (
    'input_data',
    'places_resolved_csv',
    'places_csv',
    'existing_statvar_mcf',
    'existing_schema_mcf',
    'statvar_dcid_remap_csv',
)

# Number of trailing lines from child stderr/stdout included on non-zero exit.
_FAILURE_LOG_TAIL_LINES = 50
# Maximum characters of diff text stored inline in diff_sample.
_DIFF_SAMPLE_CHARS = 1000

# Statvar processor counters that fail a test, optionally preceded by a stage
# prefix such as '1:process_input_'. A source string or place that is dropped
# on purpose should be mapped to '#ignore' in the PV map.
_ERROR_COUNTER_RE = re.compile(r'^(?:\d+:[a-z0-9_]+_)?('
                               r'error[-_].*'
                               r'|dropped-svobs-unresolved-place'
                               r'|dropped-svobs-unresolved-date'
                               r'|dropped-svobs-invalid'
                               r'|dropped-svobs-with-invalid-statvar'
                               r'|dropped-invalid-statvars'
                               r'|dropped-invalid-svobs'
                               r'|input-rows-ignored-too-few-columns'
                               r')$')

# Default statvar processor configs for all tests.
# These turn off lookups in external services, such as the Data Commons API,
# so that tests don't depend on the network or the API quota.
# A test can override these in its 'statvar_processor_config_override' section.
_DEFAULT_TEST_PROCESSOR_CONFIG = {
    # Don't look up schema in the DC API for reconciliation.
    'recon_lookup_api': False,
    # Don't reconcile generated nodes with the Data Commons schema.
    'reconcile_nodes': False,
    # Don't resolve places with APIs. The statvar processor still resolves
    # places with the test's places_resolved_csv, if any.
    'resolve_places': False,
    # Block all external API calls in PlaceResolver and only use local files
    # (such as places_resolved_csv and places_csv).
    'place_resolver_local_only': True,
    # Don't look up generated statvars in the DC API to drop existing ones.
    # The statvar MCF output has all statvars instead of only the new ones.
    'output_only_new_statvars': False,
    # Don't generate the schema MCF, which looks up schema in the DC API.
    'generate_schema_mcf': False,
    # Don't make live HTTP requests to validate URLs in StatVars.
    'check_url': False,
    # Don't call dc_api_is_defined_dcid() for schemaless/undefined PV checks.
    'schemaless_statvar_comment_undefined_pvs': False,
    'pv_map_drop_undefined_nodes': False,
    # Don't download input data from a remote URL if local input is missing.
    'data_url': '',
    # Run single-process inside each test; statvar_imports_test.py parallelizes
    # across import configs.
    'parallelism': 0,
}


def _split_path_list(spec: str | list | tuple | None) -> list[str]:
    """Splits a file path or list of file paths without adding quotes."""
    if not spec:
        return []
    if isinstance(spec, (list, tuple)):
        items = spec
    else:
        items = str(spec).split(',')
    return [
        str(item).strip()
        for item in items
        if item is not None and str(item).strip()
    ]


def _is_remote_path(path: str) -> bool:
    """Returns True if path uses a remote URI scheme."""
    lower = str(path).strip().lower()
    return lower.startswith(_REMOTE_PATH_PREFIXES)


def _has_remote_pvmap_path(entry: str) -> bool:
    """Returns True if a pv_map entry (path or prefix:path) uses a remote URI."""
    if _is_remote_path(entry):
        return True
    if ':' in entry:
        _, path_part = entry.split(':', 1)
        return _is_remote_path(path_part)
    return False


def _resolve_in_test_dir(val: str, test_dir: str, arg_name: str,
                         allow_remote: bool) -> str:
    """Resolves a relative output/temp path safely inside test_dir."""
    val = str(val).strip()
    if _is_remote_path(val):
        if not allow_remote:
            raise ValueError(
                f'Remote path not allowed for {arg_name} in hermetic test: {val}'
            )
        return val
    if os.path.isabs(val):
        resolved = os.path.abspath(val)
    else:
        resolved = os.path.abspath(os.path.join(test_dir, val))
    test_root = os.path.abspath(test_dir)
    if os.path.commonpath([test_root, resolved]) != test_root:
        raise ValueError(
            f'Path for {arg_name} escapes test temp dir ({test_dir}): {val}')
    return resolved


def _define_flags():
    flags.DEFINE_string('test_config', '', 'JSON test config file')
    flags.DEFINE_string('test_output', '', 'Output JSON file with test summary')
    flags.DEFINE_bool(
        'keep_temp_dir',
        False,
        'Retain temp dir after test completes for debugging test failures.',
    )
    flags.DEFINE_bool(
        'quiet',
        False,
        'Quiet mode that hides child script stdout/stderr logs.',
    )
    flags.DEFINE_bool(
        'strip_api_keys',
        True,
        'Remove the API keys from the environment of the statvar processor.'
        ' This does not turn off lookups in APIs, which is done with the'
        ' default statvar processor configs for tests. Without a key, the'
        ' statvar processor skips resolving places with the API.',
    )
    flags.DEFINE_bool(
        'allow_remote_paths',
        False,
        'Allow gs:// or http(s):// paths in test configs for ad-hoc debugging.',
    )


class StatVarProcessorTestRunner:
    """Class to run statvar processor for a test config
  """

    def __init__(self,
                 test_config_file: str | dict | list | None = None,
                 test_config: list | dict | None = None,
                 keep_temp_dir: bool = False,
                 quiet: bool = False,
                 strip_api_keys: bool = True,
                 allow_remote_paths: bool = False):
        self._keep_temp_dir = keep_temp_dir
        self._quiet = quiet
        self._strip_api_keys = strip_api_keys
        self._allow_remote_paths = allow_remote_paths
        self._test_config = []
        self._test_config_file = None
        if test_config:
            self.load_config(test_config)
        self.load_config(test_config_file)
        if self._keep_temp_dir:
            self._temp_dir = None
            self._temp_dir_name = tempfile.mkdtemp(prefix='statvar_test_')
        else:
            self._temp_dir = tempfile.TemporaryDirectory(prefix='statvar_test_')
            self._temp_dir_name = self._temp_dir.name

    def load_config(self, test_config_file: str | dict | list):
        """Loads a test config from a JSON file, dict, or list of dicts."""
        if not test_config_file:
            return
        if isinstance(test_config_file, dict):
            self._test_config.append(test_config_file)
        elif isinstance(test_config_file, list):
            self._test_config.extend(test_config_file)
        else:
            if not file_util.file_get_matching(test_config_file):
                raise FileNotFoundError(
                    f'Test config file not found: {test_config_file}')
            file_config = file_util.file_load_py_dict(test_config_file)
            logging.info(f'Loading test config:'
                         f' {redaction_util.redact_dict(file_config)}')
            if isinstance(file_config, dict):
                self._test_config.append(file_config)
            elif file_config:
                self._test_config.extend(file_config)
            self._test_config_file = os.path.realpath(test_config_file)

    def get_config(self) -> list:
        """Returns the test config."""
        return self._test_config

    def get_local_dir(self) -> str:
        """Returns the local directory for the test."""
        if self._test_config_file:
            return os.path.dirname(self._test_config_file)
        return os.getcwd()

    def run_tests(self, test_output: str | None = None) -> dict:
        """Runs all the statvar processor tests and verifies each output.

        Args:
          test_output: JSON file with the test output status

        Returns:
          JSON dict with the test summary
        """
        if test_output and file_util.file_is_local(test_output):
            test_output = os.path.abspath(test_output)
        orig_cwd = os.getcwd()
        cwd = self.get_local_dir()
        os.chdir(cwd)
        try:
            logging.info(
                f'Running statvar processor for {len(self._test_config)} tests from {cwd}'
            )
            if not self._test_config:
                logging.error('No tests found in test config.')
                return_status = {
                    'status': 'FAIL',
                    'error': 'No tests found in test config.',
                }
                if test_output:
                    with file_util.FileIO(test_output, 'w') as output_file:
                        json.dump(return_status, output_file, indent=2)
                return return_status

            return_status = {'status': 'PASS'}
            seen_test_names = set()
            for index, test_config in enumerate(self._test_config):
                test_name = test_config.get('test_name')
                if not test_name:
                    test_name = f'statvar-processor-test-{index}'
                    basedir = os.path.basename(self.get_local_dir())
                    if basedir:
                        test_name += '-' + basedir
                    test_config['test_name'] = test_name
                if (test_name in _RESERVED_TEST_NAMES or
                        test_name in seen_test_names):
                    error_msg = (
                        f'Invalid or duplicate test_name: {test_name!r}')
                    logging.error(error_msg)
                    return_status['status'] = 'FAIL'
                    return_status[f'invalid_test_{index}'] = {
                        'returncode': 1,
                        'error': error_msg,
                    }
                    continue
                seen_test_names.add(test_name)
                logging.info(
                    f'Running statvar processor test: {index}:{test_name}')
                test_passed = True
                test_status = self.run_statvar_processor(test_config,
                                                         test_index=index)
                if test_status.get('error_counters'):
                    test_passed = False
                    return_status['status'] = 'FAIL'
                if test_status.get('returncode', 1) != 0:
                    logging.error(
                        f'statvar processor test failed for {test_name}: {test_status}'
                    )
                    test_passed = False
                    return_status['status'] = 'FAIL'
                else:
                    outputs = test_config.get('statvar_processor_outputs')
                    if not outputs:
                        error_msg = (
                            f'No statvar_processor_outputs configured for'
                            f' {test_name}')
                        logging.error(error_msg)
                        test_status['error'] = error_msg
                        test_passed = False
                        return_status['status'] = 'FAIL'
                    else:
                        output_status = self.verify_outputs(
                            outputs,
                            test_config,
                            test_status.get('output_dir'),
                            test_status.get('test_dir'),
                        )
                        if output_status.get('status', '') != 'PASS':
                            logging.error(
                                f'Failed to verify outputs for test: {index}:{test_name}:{output_status}'
                            )
                            test_passed = False
                            return_status['status'] = 'FAIL'
                        test_status['output_status'] = output_status
                return_status[test_name] = test_status
                logging.info(f'statvar processor test: {index}:{test_name}:'
                             f' {"PASS" if test_passed else "FAIL"}')
            if self._keep_temp_dir:
                return_status['temp_dir'] = self._temp_dir_name
                logging.info(
                    f'Retaining temp dir for debugging: {self._temp_dir_name}')
            if test_output:
                with file_util.FileIO(test_output, 'w') as output_file:
                    json.dump(return_status, output_file, indent=2)
            return return_status
        finally:
            os.chdir(orig_cwd)

    def _stage_file_arg(self, arg: str, val, test_dir: str) -> str:
        """Copies input files for one flag into test_dir/inputs/<arg>/<idx>/."""
        inputs_dir = os.path.join(test_dir, 'inputs')
        local_dir = self.get_local_dir()
        staged_files = []
        for entry in _split_path_list(val):
            if _is_remote_path(entry):
                if not self._allow_remote_paths:
                    raise ValueError(
                        f'Remote path not allowed for {arg} in hermetic test:'
                        f' {entry}')
                resolved = entry
            elif os.path.isabs(entry):
                resolved = entry
            else:
                resolved = os.path.join(local_dir, entry)
            matched = file_util.file_get_matching(resolved)
            if not matched:
                # Keep unmatched entries as-is so downstream validation or
                # mocked unit tests see the original path.
                staged_files.append(entry)
                continue
            for src in matched:
                # Preserve exact basename in a per-file subdirectory so
                # filename-based PVMaps still match while avoiding collisions.
                dst_dir = os.path.join(inputs_dir, arg, str(len(staged_files)))
                os.makedirs(dst_dir, exist_ok=True)
                dst = os.path.join(dst_dir, os.path.basename(src))
                file_util.file_copy(src, dst)
                staged_files.append(dst)
        return ','.join(staged_files)

    def _stage_input_files(self, args_dict: dict, test_dir: str) -> dict:
        """Copies local or GCS input files into test_dir/inputs/."""
        staged_args = {}
        for arg in _INPUT_FILE_ARGS:
            val = args_dict.get(arg)
            if not val:
                continue
            staged = self._stage_file_arg(arg, val, test_dir)
            if staged:
                args_dict[arg] = staged
                staged_args[arg] = staged
        return staged_args

    def run_statvar_processor(self, config: dict, test_index: int = 0) -> dict:
        """Runs a single instance of statvar processor."""
        test_name = config.get('test_name', 'statvar_processor_test')
        safe_test_name = re.sub(r'[^A-Za-z0-9_-]+', '_', str(test_name))
        test_dir = os.path.join(self._temp_dir_name,
                                f'{test_index}_{safe_test_name}')
        output_dir = os.path.join(test_dir, 'output')
        try:
            env_dict = get_env_dict(config.get('env_file'),
                                    allow_remote_paths=self._allow_remote_paths)
            # Build the statvar processor commandline
            args_dict = dict(config.get('statvar_processor_args', {}))
            if not self._allow_remote_paths:
                for entry in _split_path_list(args_dict.get('pv_map')):
                    if _has_remote_pvmap_path(entry):
                        raise ValueError(
                            f'Remote path not allowed for pv_map in hermetic'
                            f' test: {entry}')
            staged_args = self._stage_input_files(args_dict, test_dir)
            if 'output_path' in args_dict:
                val = str(args_dict['output_path'])
                resolved_output_path = _resolve_in_test_dir(
                    val, test_dir, 'output_path', self._allow_remote_paths)
                args_dict['output_path'] = resolved_output_path
                if val.endswith('/'):
                    output_dir = resolved_output_path
                else:
                    output_dir = os.path.dirname(resolved_output_path)
            else:
                args_dict['output_path'] = os.path.join(output_dir,
                                                        safe_test_name)

            if 'output_counters' in args_dict:
                args_dict['output_counters'] = _resolve_in_test_dir(
                    args_dict['output_counters'], test_dir, 'output_counters',
                    self._allow_remote_paths)
            else:
                args_dict['output_counters'] = os.path.join(
                    output_dir, 'statvar_counters.csv')

            # Save intermediate files such as csv for xls inputs and the http
            # cache in the temp dir instead of the import folder.
            if 'intermediate_dir' in args_dict:
                args_dict['intermediate_dir'] = _resolve_in_test_dir(
                    args_dict['intermediate_dir'], test_dir, 'intermediate_dir',
                    self._allow_remote_paths)
            else:
                args_dict['intermediate_dir'] = os.path.join(
                    test_dir, 'intermediate')
            if file_util.file_is_local(args_dict['intermediate_dir']):
                os.makedirs(args_dict['intermediate_dir'], exist_ok=True)
                env_dict.setdefault('TMPDIR', args_dict['intermediate_dir'])
                env_dict['DC_HTTP_CACHE_DIR'] = args_dict['intermediate_dir']

            # Apply the default statvar processor configs for tests, staged
            # input paths, and any test config overrides over the import's
            # config file. Also set output_path, output_counters, and
            # intermediate_dir in the merged config so an import's config_file
            # cannot override temp paths.
            processor_config = dict(_DEFAULT_TEST_PROCESSOR_CONFIG)
            processor_config.update(staged_args)
            user_overrides = dict(config.get('statvar_processor_config', {}))
            user_overrides.update(
                config.get('statvar_processor_config_override', {}))
            already_staged = set(staged_args.keys()) - set(
                user_overrides.keys())
            processor_config.update(user_overrides)
            processor_config['output_path'] = args_dict['output_path']
            processor_config['output_counters'] = args_dict['output_counters']
            processor_config['intermediate_dir'] = args_dict['intermediate_dir']
            args_dict['config_file'] = self._write_processor_config(
                args_dict.get('config_file'),
                processor_config,
                test_dir,
                already_staged=already_staged,
            )
        except (FileNotFoundError, ValueError) as e:
            logging.error(f'Invalid test configuration for {test_name}: {e}')
            return {
                'returncode': 1,
                'error': str(e),
                'output_dir': output_dir,
                'test_dir': test_dir,
            }

        cmd_args = []
        for arg, val in args_dict.items():
            if isinstance(val, (list, tuple)):
                val_str = ','.join(str(item) for item in val)
            else:
                val_str = str(val)
            cmd_args.append(f'--{arg}={val_str}')
        cwd = self.get_local_dir()
        script_status = run_script(
            interpreter=sys.executable,
            script=os.path.join(_SCRIPT_DIR, 'stat_var_processor.py'),
            args=cmd_args,
            cwd=cwd,
            env=env_dict,
            output_dir=output_dir,
            log_dir=os.path.join(output_dir, 'debug'),
            quiet=self._quiet,
            unset_env=_API_KEY_ENV_VARS if self._strip_api_keys else None,
        )
        script_status['output_dir'] = output_dir
        script_status['test_dir'] = test_dir
        # Check for errors counted by the statvar processor, such as
        # 'error-unresolved-place', that don't fail the statvar processor.
        if script_status.get('returncode') == 0:
            if not file_util.file_get_matching(args_dict['output_counters']):
                logging.error(f'Missing counters file for test {test_name}:'
                              f' {args_dict["output_counters"]}')
                script_status['error_counters'] = {'missing-counters-file': 1}
            else:
                error_counters = get_error_counters(
                    args_dict['output_counters'],
                    config.get('expected_error_counters'))
                if error_counters:
                    logging.error(
                        f'Got error counters for test {test_name}: {error_counters}'
                    )
                    script_status['error_counters'] = error_counters
        return script_status

    def _write_processor_config(
        self,
        config_file: str | list | tuple | None,
        test_config: dict,
        test_dir: str,
        already_staged: set | None = None,
    ) -> str:
        """Returns a config file with the import's configs and test configs.

        Settings in an import's config_file override command-line flags in
        config_flags.py, so the import's configs are merged with the test's
        default/override configs into a new config file in test_dir.

        Args:
          config_file: config file(s) for the import, relative to the import
            folder, or a dictionary of configs as a string.
          test_config: dictionary of configs for the test that override the
            configs in config_file.
          test_dir: folder for the new config file.
          already_staged: set of _INPUT_FILE_ARGS keys already staged into
            test_dir.

        Returns:
          the new config file with the configs for the test.
        """
        merged_config = {}
        if config_file:
            if (isinstance(config_file, str) and
                    config_file.strip().startswith('{') and
                    config_file.strip().endswith('}')):
                # Config is a dictionary instead of a file.
                config_str = config_file.strip()
                try:
                    dict_config = ast.literal_eval(config_str)
                except (SyntaxError, ValueError) as e:
                    raise ValueError(
                        f'Invalid config dictionary: {config_str}') from e
                if isinstance(dict_config, dict):
                    merged_config.update(dict_config)
                else:
                    raise ValueError(f'Invalid config dictionary: {config_str}')
            else:
                local_dir = self.get_local_dir()
                config_files = []
                for entry in _split_path_list(config_file):
                    if _is_remote_path(entry):
                        if not self._allow_remote_paths:
                            raise ValueError(
                                f'Remote path not allowed for config_file in'
                                f' hermetic test: {entry}')
                        resolved = entry
                    elif os.path.isabs(entry):
                        resolved = entry
                    else:
                        resolved = os.path.join(local_dir, entry)
                    matched = file_util.file_get_matching(resolved)
                    if not matched:
                        raise FileNotFoundError(
                            f'Config file not found: {entry}')
                    config_files.extend(matched)
                if config_files:
                    merged_config.update(
                        file_util.file_load_py_dict(config_files))
        merged_config.update(test_config)
        staged_set = already_staged or set()
        for arg in _INPUT_FILE_ARGS:
            if arg in staged_set:
                continue
            val = merged_config.get(arg)
            if val:
                merged_config[arg] = self._stage_file_arg(arg, val, test_dir)
        if not self._allow_remote_paths:
            for entry in _split_path_list(merged_config.get('data_url')):
                if _is_remote_path(entry):
                    raise ValueError(
                        f'Remote path not allowed for data_url in hermetic'
                        f' test: {entry}')
            for entry in _split_path_list(merged_config.get('pv_map')):
                if _has_remote_pvmap_path(entry):
                    raise ValueError(
                        f'Remote path not allowed for pv_map in hermetic'
                        f' test: {entry}')
        os.makedirs(test_dir, exist_ok=True)
        test_config_file = os.path.join(test_dir, 'statvar_processor_config.py')
        with file_util.FileIO(test_config_file, 'w') as output_file:
            output_file.write(pprint.pformat(merged_config, indent=4))
        logging.info(
            f'Saved statvar processor configs {config_file} with test configs:'
            f' {redaction_util.redact_dict(test_config)} into'
            f' {test_config_file}')
        return test_config_file

    def verify_outputs(self,
                       outputs: list[dict],
                       config: dict,
                       output_path: str,
                       test_dir: str | None = None) -> dict:
        """Compare actual and expected outputs.

        Args:
          outputs: list of expected and actual outputs to be compared.
            each item in the list is a dictionary:
            {
              output_name: (optional) name of the output for debug and logs
              output_file: actual output file to be compared.
                this is a local file or path relative to test_dir/output_path
              expected_output_file: path to expected file to be compared with
              diff_config: (optional) dictionary with diff configs such as:
                ignore_property: ['name']
            }

        Returns:
          dictionary with the overall status as well as a list
          of status per output.
          {
            'status': 'PASS' if there are no diffs else 'FAIL'

            # diff summary per output
            '<output_name>': {
              <summary of diffs for output>
              'diff_status': 'MATCHED' or 'ADDED' or 'DELETED' or 'MODIFIED'
              'missing': count of deleted nodes
              'added': count of added nodes
              'modified': count of modified nodes
            },
          }
        """
        logging.info(f'Comparing outputs: {outputs}')
        return_status = {'status': 'PASS'}
        seen_output_names = set()
        for index, output in enumerate(outputs):
            output_name = output.get('output_name') or output.get('name')
            if (output_name in _RESERVED_OUTPUT_NAMES or
                    output_name in seen_output_names):
                error_msg = (
                    f'Invalid or duplicate output_name: {output_name!r}')
                logging.error(error_msg)
                return_status['status'] = 'FAIL'
                return_status[f'invalid_output_{index}'] = {
                    'diff_status': 'INVALID_OUTPUT',
                    'error': error_msg,
                }
                continue
            expected_spec = output.get('expected_output_file')
            expected_entries = _split_path_list(expected_spec)
            actual_files = output.get('output_file')
            actual_entries = _split_path_list(actual_files)
            if not self._allow_remote_paths:
                remote_paths = [
                    p for p in expected_entries + actual_entries
                    if _is_remote_path(p)
                ]
                if remote_paths:
                    err_name = output_name or f'output_{index}'
                    seen_output_names.add(err_name)
                    error_msg = (
                        f'Remote path not allowed in hermetic test output'
                        f' {err_name}: {remote_paths}')
                    logging.error(error_msg)
                    return_status['status'] = 'FAIL'
                    return_status[err_name] = {
                        'diff_status': 'INVALID_OUTPUT',
                        'error': error_msg,
                    }
                    continue
            expected_files = (file_util.file_get_matching(
                list(expected_entries)) if expected_entries else [])
            if not expected_files:
                output_name = output_name or f'output_{index}'
                seen_output_names.add(output_name)
                logging.error(
                    f'Missing expected output file for {output_name}: {output}')
                return_status['status'] = 'FAIL'
                return_status[output_name] = {
                    'diff_status': 'MISSING_EXPECTED',
                    'expected': expected_spec,
                }
                continue
            if not output_name:
                output_name = (
                    f'output_{index}_{os.path.basename(expected_files[0])}')
            if output_name in seen_output_names:
                error_msg = f'Duplicate output_name: {output_name!r}'
                logging.error(error_msg)
                return_status['status'] = 'FAIL'
                return_status[f'invalid_output_{index}'] = {
                    'diff_status': 'INVALID_OUTPUT',
                    'error': error_msg,
                }
                continue
            seen_output_names.add(output_name)
            actuals = []
            for file in actual_entries:
                matching_files = []
                if file_util.file_is_local(file) and not os.path.isabs(file):
                    search_paths = []
                    for base in (test_dir, output_path):
                        if not base:
                            continue
                        candidate = os.path.abspath(os.path.join(base, file))
                        base_root = os.path.abspath(base)
                        if os.path.commonpath([base_root,
                                               candidate]) == base_root:
                            search_paths.append(candidate)
                    if not test_dir and not output_path:
                        search_paths.append(file)
                    for candidate in search_paths:
                        matching_files = file_util.file_get_matching(candidate)
                        if matching_files:
                            break
                else:
                    matching_files = file_util.file_get_matching(file)
                if matching_files:
                    actuals.extend(matching_files)
            if not actuals:
                logging.error(
                    f'Missing actual outputs for {output_name}: {output}')
                return_status['status'] = 'FAIL'
                return_status[output_name] = {
                    'diff_status': 'MISSING_ACTUAL',
                    'actual': actual_files,
                    'expected': expected_files,
                }
                continue
            safe_output_name = re.sub(r'[^A-Za-z0-9_.-]+', '_',
                                      str(output_name))
            diff_status = diff_files(
                actuals, expected_files, output.get('diff_config'),
                os.path.join(output_path, f'{safe_output_name}.diff'))
            if diff_status.get('diff_status') != 'MATCHED':
                return_status['status'] = 'FAIL'
                logging.error(
                    f'Failed to match {index}:{output}, diff: {diff_status}')
            return_status[output_name] = diff_status
        logging.info(
            f'Verify outputs: {return_status.get("status")} for {outputs}')
        return return_status


def get_error_counters(counters_file: str,
                       expected_counters: list | None = None) -> dict:
    """Returns the error counters from a statvar processor counters file.

  The statvar processor counts errors, such as 'error-unresolved-place', in
  counters with a name that starts with 'error-' after an optional prefix for
  the processing stage, such as '1:process_input_error-unresolved-place'.
  Dropped observation/row counters (such as 'dropped-svobs-unresolved-place',
  'dropped-svobs-unresolved-date', 'dropped-svobs-invalid', and
  'input-rows-ignored-too-few-columns') are also errors.

  Args:
    counters_file: csv file with the counters saved by the statvar processor
      with the columns: key, value.
    expected_counters: list of error counters to be ignored, without the
      prefix for the processing stage, such as 'error-unresolved-place'.

  Returns:
    dictionary of error counter name to value for counters with a value
    greater than 0 that are not expected.
  """
    error_counters = {}
    counters_files = file_util.file_get_matching(counters_file)
    if not counters_files:
        # The statvar processor failed before it saved the counters.
        return error_counters
    expected = set(_split_path_list(expected_counters))
    # The statvar processor saves counters as csv for any file extension,
    # so load the file as csv instead of with file_load_py_dict(), which
    # picks the format by the file extension.
    counters = file_util.file_load_csv_dict(counters_files[0],
                                            key_column='key',
                                            value_column='value')
    for name, counter_value in counters.items():
        match = _ERROR_COUNTER_RE.match(name)
        if not match:
            continue
        if match.group(1) in expected:
            continue
        try:
            value = float(counter_value or 0)
        except ValueError:
            continue
        if value > 0:
            error_counters[name] = value
    return error_counters


def get_env_dict(filename: str | dict | None,
                 allow_remote_paths: bool = False) -> dict:
    """Returns a dictionary of env variable settings from a file or dict.

  Args:
    filename: file with the environment settings (csv, json, txt, or shell
      file), or a dictionary of env variables.
    allow_remote_paths: whether gs:// or http(s):// env_file paths are allowed.

  Returns:
    dictionary of env variable to string value mappings.
  """
    env_dict = {}
    if not filename:
        return env_dict
    if isinstance(filename, dict):
        # Return a copy with string values so callers' dicts are never mutated.
        return {str(k): str(v) for k, v in filename.items()}

    env_files = []
    for entry in _split_path_list(filename):
        if _is_remote_path(entry) and not allow_remote_paths:
            raise ValueError(
                f'Remote path not allowed for env_file in hermetic test:'
                f' {entry}')
        matched = file_util.file_get_matching(entry)
        if not matched:
            raise FileNotFoundError(f'Env file not found: {entry}')
        env_files.extend(matched)

    for env_file in env_files:
        _, file_ext = os.path.splitext(env_file)
        file_ext_lower = file_ext.lower()
        if (file_util.file_is_csv(env_file) or
                file_ext_lower in ('.json', '.py', '.pkl')):
            # Load dictionary from CSV, JSON, Python dict, or pickle file.
            loaded = file_util.file_load_py_dict(env_file)
            env_dict.update({str(k): str(v) for k, v in loaded.items()})
        else:
            # Load line-based env files (.env, .list, env.list, .sh, .txt, etc.)
            with file_util.FileIO(env_file) as fp:
                for line in fp.readlines():
                    line = line.strip()
                    if not line or line.startswith('#'):
                        # Ignore empty and commented lines
                        continue
                    if line.startswith('export '):
                        line = line[len('export '):].strip()
                    if '=' in line:
                        env_var, value = line.split('=', 1)
                        env_var = env_var.strip().strip('"\'')
                        value = value.strip().strip('"\'')
                        env_dict[env_var] = value

    logging.info(f'Loaded {len(env_dict)} env vars from {env_files}')
    return env_dict


def run_script(interpreter: str,
               script: str,
               args: list,
               cwd: str,
               env: dict,
               output_dir: str,
               log_dir: str,
               quiet: bool = False,
               unset_env: list | None = None) -> dict:
    """Run a commandline script as a child process.

        Args:
          interpreter: interpreter for the script such as python, bash
          script: local or full path to the script file.
          args: command line arguments for the script as a list
          cwd: current directory for the script
          env: dictionary of environment variables.
          output_dir: folder for output files generated by the script, if any.
          log_dir: directory to store logs.
          quiet: if True, suppress streaming child stdout/stderr to logging.
          unset_env: list of environment variables removed for the script,
            even if set in env.

        Returns:
          dictionary of command and status
        """
    cmd_args = []
    if not interpreter:
        if script and script.endswith('.py'):
            interpreter = sys.executable
        elif script and script.endswith('.sh'):
            interpreter = 'bash'
    if interpreter:
        cmd_args.append(interpreter)
    if script:
        cmd_args.append(script)
    if args:
        cmd_args.extend(args)

    env_keys = sorted(env.keys()) if env else []
    safe_cmd_args = redaction_util.redact_cli_args(cmd_args)
    logging.info(
        f'Running command: {safe_cmd_args} in {cwd}, env keys: {env_keys}')
    env_dict = dict(os.environ)
    if env:
        env_dict.update(env)
    for env_var in unset_env or []:
        env_dict.pop(env_var, None)
    if log_dir and file_util.file_is_local(log_dir):
        os.makedirs(log_dir, exist_ok=True)
    start_time = time.perf_counter()
    process = subprocess.Popen(
        cmd_args,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env_dict,
    )

    # Drain stdout and stderr in parallel to prevent pipe deadlocks.
    stderr_file = os.path.join(log_dir, 'stderr.log')
    stdout_file = os.path.join(log_dir, 'stdout.log')

    def drain_stream(stream, log_file, stream_name):
        try:
            with file_util.FileIO(log_file, 'wb') as f_log:
                for line in stream:
                    f_log.write(line)
                    if not quiet:
                        text = line.decode('utf-8', errors='replace')
                        logging.info(f'{stream_name}: {text.rstrip()}')
        finally:
            stream.close()

    stdout_thread = threading.Thread(
        target=drain_stream,
        args=(process.stdout, stdout_file, 'stdout'),
        daemon=True,
    )
    stderr_thread = threading.Thread(
        target=drain_stream,
        args=(process.stderr, stderr_file, 'stderr'),
        daemon=True,
    )
    stdout_thread.start()
    stderr_thread.start()

    # Wait for process and log threads to complete; terminate child on
    # interrupt or unexpected error so no orphan subprocess is left running.
    try:
        process.wait()
    except BaseException:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        stdout_thread.join(timeout=5)
        stderr_thread.join(timeout=5)
        raise
    stdout_thread.join()
    stderr_thread.join()
    end_time = time.perf_counter()
    return_code = process.returncode
    duration = end_time - start_time

    logging.info(
        f'Completed command: {safe_cmd_args}, return code: {return_code}, time:'
        f' {duration} secs, logs in: {log_dir}')

    result = {
        'command': ' '.join(safe_cmd_args),
        'cwd': cwd,
        'returncode': return_code,
        'output_path': output_dir,
        'debug': log_dir,
        'duration': duration,
        'stdout': stdout_file,
        'stderr': stderr_file,
    }
    if return_code != 0:
        tail = ''
        for candidate in (stderr_file, stdout_file):
            if os.path.exists(candidate):
                with open(candidate, errors='replace') as f:
                    lines = f.read().splitlines()
                if lines:
                    tail = '\n'.join(lines[-_FAILURE_LOG_TAIL_LINES:])
                    break
        if tail:
            result['stderr_tail'] = tail
            logging.error(
                f'Command failed (exit {return_code}); log tail:\n{tail}')
    return result


def diff_files(actual: str | list,
               expected: str | list,
               diff_config: dict | None = None,
               diff_output_file: str | None = None) -> dict:
    """Compares actual and expected files and returns dictionary with results.

  Args:
    actual: list of actual files as csv or mcf.
    expected: list of expected output files as csv or mcf.
    diff_config: dictionary of diff settings (refer to mcf_diff:diff_mcf_files)
      compare_dcids: list of dcids to be compared
      compare_nodes_with_pv: only compare nodes that have a listed property:value
      ignore_nodes_with_pv: ignore nodes with any of the property:value listed
      compare_property: only compare listed properties in a node
      allow_empty_output: if True, allow 0-node actual and expected outputs

  Returns:
      {
        diff_status: MATCHED or pipe-joined statuses (ADDED, DELETED, MODIFIED,
          CONFLICT, EMPTY_OUTPUT)
        diff_output: log file with all the text style diffs with +|- prefixes.
        missing: count of expected nodes missing in actual
        added: count of unexpected nodes in actual not in expected
        modified: count of expected nodes with modified pvs in actual
        conflicts: count of duplicate node/fingerprint merge collisions
        diff_sample: a sample of diff output
      }
  """
    effective_diff_config = dict(diff_config) if diff_config is not None else {}

    counters = Counters()
    diff_str = diff_mcf_files(actual, expected, effective_diff_config, counters)
    counter_map = counters.get_counters()
    actual_nodes = sum(v for k, v in counter_map.items()
                       if k.startswith('input-nodes-in-mcf1:'))
    expected_nodes = sum(v for k, v in counter_map.items()
                         if k.startswith('input-nodes-in-mcf2:'))
    deleted = max(counters.get_counter('dcid-missing-in-nodes1'),
                  counters.get_counter('nodes-missing-in-mcf1'))
    added = max(counters.get_counter('dcid-missing-in-nodes2'),
                counters.get_counter('nodes-missing-in-mcf2'))
    modified = counters.get_counter('nodes-with-diff')
    conflicts = counters.get_counter('error-mcf-node-merge')
    statuses = []
    if added:
        statuses.append('ADDED')
    if modified:
        statuses.append('MODIFIED')
    if deleted:
        statuses.append('DELETED')
    if conflicts:
        statuses.append('CONFLICT')
    if (not statuses and actual_nodes == 0 and expected_nodes == 0 and
            not effective_diff_config.get('allow_empty_output')):
        statuses.append('EMPTY_OUTPUT')
    status = '|'.join(statuses) if statuses else 'MATCHED'
    return_status = {
        'actual': actual,
        'expected': expected,
        'diff_status': status,
        'missing': deleted,
        'added': added,
        'modified': modified,
        'conflicts': conflicts,
        'counters': counter_map,
    }
    logging.info(f'Diff summary: {return_status}')

    if diff_str:
        if diff_output_file:
            with file_util.FileIO(diff_output_file, 'w') as diff_file:
                diff_file.write(diff_str)
            return_status['diff_output'] = diff_output_file
        return_status['diff_sample'] = diff_str[:_DIFF_SAMPLE_CHARS]

    return return_status


def main(_):
    if _FLAGS.quiet:
        # Keep WARNING and ERROR logs visible while hiding INFO/DEBUG noise.
        logging.set_verbosity(logging.WARNING)
    statvar_processor_tester = StatVarProcessorTestRunner(
        test_config_file=_FLAGS.test_config,
        keep_temp_dir=_FLAGS.keep_temp_dir,
        quiet=_FLAGS.quiet,
        strip_api_keys=_FLAGS.strip_api_keys,
        allow_remote_paths=_FLAGS.allow_remote_paths,
    )
    test_result = statvar_processor_tester.run_tests(_FLAGS.test_output)
    logging.info(f'Test result: {test_result}')
    if test_result.get('status') != 'PASS':
        sys.exit(1)


if __name__ == '__main__':
    _define_flags()
    app.run(main)
