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
"""End-to-end PVMap fixture tests for CanadaStatistics import."""

import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, '..', '..'))
_CONFIG_DIR = os.path.join(_SCRIPT_DIR, 'config_files')
_TEST_DATA_DIR = os.path.join(_SCRIPT_DIR, 'test_data')
_SV_PROCESSOR = os.path.join(_REPO_ROOT, 'tools', 'statvar_importer',
                             'stat_var_processor.py')
_PLACES_PVMAP = os.path.join(_CONFIG_DIR, 'can_places_pvmap.csv')
_COMMON_METADATA = os.path.join(_CONFIG_DIR, 'common_metadata.csv')
_SV_REMAP = os.path.join(_CONFIG_DIR, 'can_sv_remap.csv')


def _get_python_executable() -> str:
    """Returns sys.executable, falling back to repo .env when deps are absent."""
    if importlib.util.find_spec('fastavro') is not None:
        return sys.executable
    venv_python = os.path.join(_REPO_ROOT, '.env', 'bin', 'python3')
    if os.path.isfile(venv_python):
        return venv_python
    return sys.executable


class CanadaStatisticsProcessorTest(unittest.TestCase):
    """Runs stat_var_processor.py on all 8 test_data fixtures."""

    def _run_fixture(self, dataset: str, input_columns: int,
                     use_sv_remap: bool):
        input_csv = os.path.join(_TEST_DATA_DIR, f'{dataset}_input.csv')
        expected_csv = os.path.join(_TEST_DATA_DIR, f'{dataset}_output.csv')
        expected_tmcf = os.path.join(_TEST_DATA_DIR, f'{dataset}_output.tmcf')
        pvmap_csv = os.path.join(_CONFIG_DIR, f'{dataset}_pvmap.csv')

        with tempfile.TemporaryDirectory() as tmp_dir:
            test_config = os.path.join(tmp_dir, 'test_metadata.csv')
            with open(_COMMON_METADATA, 'r', encoding='utf-8') as f_in, open(
                    test_config, 'w', encoding='utf-8') as f_out:
                content = f_in.read()
                if not content.endswith('\n'):
                    content += '\n'
                f_out.write(content)
                f_out.write('generate_statvar_mcf,False\n')
                f_out.write('generate_schema_mcf,False\n')
                f_out.write('recon_lookup_api,False\n')
                f_out.write('dc_api_root,\n')

            output_prefix = os.path.join(tmp_dir, f'{dataset}_output')
            counters_csv = os.path.join(tmp_dir, f'{dataset}_counters.csv')
            cmd = [
                _get_python_executable(),
                _SV_PROCESSOR,
                f'--input_data={input_csv}',
                f'--pv_map=GEO:{_PLACES_PVMAP},{pvmap_csv}',
                f'--config_file={test_config}',
                f'--input_columns={input_columns}',
                f'--output_path={output_prefix}',
                f'--output_counters={counters_csv}',
            ]
            if use_sv_remap:
                cmd.append(f'--statvar_dcid_remap_csv={_SV_REMAP}')

            result = subprocess.run(cmd,
                                    cwd=tmp_dir,
                                    capture_output=True,
                                    text=True,
                                    check=False)
            self.assertEqual(
                result.returncode,
                0,
                f'stat_var_processor.py failed for {dataset}:\n'
                f'STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}',
            )

            actual_csv = f'{output_prefix}.csv'
            actual_tmcf = f'{output_prefix}.tmcf'
            with open(expected_csv, 'r', encoding='utf-8') as f_exp, open(
                    actual_csv, 'r', encoding='utf-8') as f_act:
                self.assertEqual(
                    f_exp.read().splitlines(),
                    f_act.read().splitlines(),
                    f'CSV mismatch for {dataset}',
                )

            with open(expected_tmcf, 'r', encoding='utf-8') as f_exp, open(
                    actual_tmcf, 'r', encoding='utf-8') as f_act:
                self.assertEqual(
                    f_exp.read().splitlines(),
                    f_act.read().splitlines(),
                    f'TMCF mismatch for {dataset}',
                )

    def test_can_population(self):
        self._run_fixture('can_population', 7, False)

    def test_can_agri_producer_deliveries_major_grains(self):
        self._run_fixture('can_agri_producer_deliveries_major_grains', 11,
                          False)

    def test_can_infant_mortality(self):
        self._run_fixture('can_infant_mortality', 12, True)

    def test_can_life_expectancy(self):
        self._run_fixture('can_life_expectancy', 13, False)

    def test_can_mortality_rate(self):
        self._run_fixture('can_mortality_rate', 13, True)

    def test_can_pop_age_gender(self):
        self._run_fixture('can_pop_age_gender', 37, False)

    def test_can_public_school_enrollment(self):
        self._run_fixture('can_public_school_enrollment', 12, False)

    def test_can_unemployment_rate_above15(self):
        self._run_fixture('can_unemployment_rate_above15', 13, False)


if __name__ == '__main__':
    unittest.main()
