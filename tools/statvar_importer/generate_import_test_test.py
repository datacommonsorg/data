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
"""Unit tests for generate_import_test.py."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.append(_SCRIPT_DIR)

import generate_import_test


class GenerateImportTestUnitTest(unittest.TestCase):

    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self._dir = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()
        super().tearDown()

    def _write(self, rel_path: str, content: str) -> str:
        full = os.path.join(self._dir, rel_path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, 'w', encoding='utf-8') as f:
            f.write(content)
        return full

    def test_parse_svp_command_and_manifest(self):
        cmd = (
            "../../../tools/statvar_importer/stat_var_processor.py "
            "--input_data='input/*.csv' --pv_map=a.csv,b.csv "
            "--config_file metadata.csv "
            "--existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf "
            "--output_path=output/my_imp --output_counters=counters/c.csv")
        parsed = generate_import_test.parse_svp_command(cmd)
        self.assertEqual(parsed['input_data'], 'input/*.csv')
        self.assertEqual(parsed['pv_map'], 'a.csv,b.csv')
        self.assertEqual(parsed['config_file'], 'metadata.csv')

        self._write(
            'manifest.json',
            json.dumps({
                'import_specifications': [{
                    'import_name': 'MyImport',
                    'scripts': ['download.py', cmd],
                }]
            }),
        )
        specs = generate_import_test.load_manifest_svp_specs(self._dir)
        self.assertEqual(len(specs), 1)
        self.assertEqual(specs[0]['import_name'], 'MyImport')
        self.assertEqual(len(specs[0]['svp_commands']), 1)

    def test_extract_pvmap_schema(self):
        pv = self._write(
            'pvmap.csv',
            'key,p1,v1,p2,v2,p3,v3\n'
            'REF_AREA,observationAbout,{Data},populationType,Person,measuredProperty,count\n'
            'Male,gender,Male,,,,\n'
            'AgeGroup,#Regex,(?P<Age>[0-9]+),age,{@Age}Years,,\n'
            'Total,#ignore,ignore,,,,\n',
        )
        schema = generate_import_test.extract_pvmap_schema([pv])
        self.assertEqual(
            schema['properties'],
            {'populationType', 'measuredProperty', 'gender', 'age'})
        self.assertIn('#ignore', schema['special_rules'])
        self.assertIn('#Regex', schema['special_rules'])
        self.assertTrue(schema['has_ignore'])

    def test_classify_place_dcid(self):
        self.assertEqual(
            generate_import_test.classify_place_dcid('dcid:country/USA'),
            'Country')
        self.assertEqual(generate_import_test.classify_place_dcid('geoId/06'),
                         'USState')
        self.assertEqual(
            generate_import_test.classify_place_dcid('geoId/06085'), 'USCounty')
        self.assertEqual(
            generate_import_test.classify_place_dcid('geoId/0649670'), 'USCity')
        self.assertEqual(
            generate_import_test.classify_place_dcid('geoId/06085500100'),
            'USCensusTract')
        self.assertEqual(generate_import_test.classify_place_dcid('nuts/DE1'),
                         'EurostatNUTS1')
        self.assertEqual(generate_import_test.classify_place_dcid('zip/94043'),
                         'ZipCode')

    def test_select_exhaustive_sample_rows_covers_all_props_and_place_types(
            self):
        # Construct a 60-row Cartesian space (10 ages x 2 genders x 3 places)
        # where each row emits 1 StatVar, and verify greedy set-cover achieves
        # 100% property & place-type coverage in far fewer rows/StatVars.
        statvar_pvs = {}
        row_obs = {}
        places = [
            ('country/USA', '2020'),
            ('geoId/06', '2021'),
            ('geoId/06085', '2022'),
        ]
        row_num = 2
        for age_idx in range(10):
            for gender in ('Male', 'Female'):
                sv = f'Count_Person_{gender}_Age{age_idx}'
                statvar_pvs[f'dcid:{sv}'] = {
                    'populationType': 'dcs:Person',
                    'measuredProperty': 'dcs:count',
                    'statType': 'dcs:measuredValue',
                    'gender': f'dcs:{gender}',
                    'age': f'dcid:{age_idx}Years',
                }
                for place, year in places:
                    val = '0' if (age_idx == 0 and place == 'country/USA'
                                 ) else ('12.5' if age_idx == 1 else '100')
                    row_obs[row_num] = [{
                        'variableMeasured': f'dcid:{sv}',
                        'observationAbout': f'dcid:{place}',
                        'observationDate': year,
                        'value': val,
                    }]
                    row_num += 1

        res = generate_import_test.select_exhaustive_sample_rows(
            row_observations=row_obs,
            statvar_pvs=statvar_pvs,
            target_pvmap_props={
                'populationType', 'measuredProperty', 'statType', 'gender',
                'age'
            },
            non_emitting_rows=[999],
            max_rows=20,
            max_statvars=10,
            max_values_per_prop=2,
        )
        cov = res['coverage']
        self.assertEqual(cov['pvmap_properties_covered'], 5)
        self.assertEqual(cov['uncovered_pvmap_properties'], [])
        self.assertEqual(cov['place_types_covered'],
                         ['Country', 'USCounty', 'USState'])
        self.assertLessEqual(cov['distinct_statvars'], 10)
        self.assertLessEqual(cov['selected_row_count'], 10)
        self.assertIn(999, res['selected_rows'])

    def test_write_sampled_csv_and_strip_header_and_build_config(self):
        src = self._write(
            'full.csv',
            'title line\n'
            'col1,col2\n'
            'a,1\n'
            'b,2\n'
            'c,3\n',
        )
        dst = os.path.join(self._dir, 'sample.csv')
        generate_import_test.write_sampled_csv(src,
                                               dst,
                                               selected_rows=[3, 5],
                                               header_rows=2)
        with open(dst, encoding='utf-8') as f:
            lines = [line.strip() for line in f]
        self.assertEqual(lines, ['title line', 'col1,col2', 'a,1', 'c,3'])

        mcf = self._write(
            'sv.mcf',
            '# Auto generated using command: /home/user/stat_var_processor.py\n\n'
            'Node: dcid:Count_Person\n'
            'typeOf: dcid:StatisticalVariable\n',
        )
        generate_import_test.strip_autogenerated_header(mcf)
        with open(mcf, encoding='utf-8') as f:
            self.assertTrue(f.read().startswith('Node: dcid:Count_Person'))

        entry = generate_import_test.build_test_config_entry(
            import_name='OECD_Test',
            svp_args={
                'input_data': 'input/raw.csv',
                'pv_map': 'pvmap.csv',
                'existing_statvar_mcf': 'gs://unresolved_mcf/stat_vars.mcf',
                'output_path': 'output/prod',
                'output_counters': 'counters/c.csv',
            },
            sample_input_rel='test_data/oecd_test_input.csv',
            output_stem='oecd_test_output',
            has_existing_statvar_mcf=True,
        )
        self.assertEqual(entry['test_name'], 'Test_OECD_Test')
        self.assertEqual(entry['statvar_processor_args']['input_data'],
                         'test_data/oecd_test_input.csv')
        self.assertEqual(
            entry['statvar_processor_args']['existing_statvar_mcf'],
            'test_data/existing_stat_vars.mcf')
        self.assertNotIn('output_counters', entry['statvar_processor_args'])

    def test_presample_large_csv_preserves_rare_values_within_budget(self):
        lines = ['place,category,value\n']
        for i in range(1000):
            cat = 'RARE_CATEGORY' if i == 995 else f'cat_{i % 3}'
            lines.append(f'country/USA,{cat},{i}\n')
        src = self._write('big.csv', ''.join(lines))
        dst = os.path.join(self._dir, 'presampled.csv')
        out = generate_import_test.presample_large_csv(src,
                                                       dst,
                                                       header_rows=1,
                                                       max_rows=250)
        self.assertEqual(out, dst)
        with open(dst, encoding='utf-8') as f:
            content = f.read()
        self.assertIn('RARE_CATEGORY', content)
        self.assertLessEqual(len(content.splitlines()), 251)

    def test_presample_large_csv_truncates_early_at_budget(self):
        lines = ['place,value\n'] + [f'country/USA,{i}\n' for i in range(500)]
        src = self._write('early.csv', ''.join(lines))
        dst = os.path.join(self._dir, 'early_out.csv')
        out = generate_import_test.presample_large_csv(src,
                                                       dst,
                                                       header_rows=1,
                                                       max_rows=50)
        self.assertEqual(out, dst)
        with open(dst, encoding='utf-8') as f:
            self.assertEqual(len(f.read().splitlines()), 51)

    def test_get_header_rows_supports_inline_dict(self):
        self.assertEqual(
            generate_import_test._get_header_rows(
                {'config_file': "{'header_rows': 3}"}, self._dir),
            3,
        )

    def test_mint_readonly_token_uses_user_specific_path(self):
        fake_proc = subprocess.CompletedProcess(args=['gcloud'],
                                                returncode=0,
                                                stdout='fake-token\n',
                                                stderr='')
        with mock.patch.object(generate_import_test.subprocess,
                               'run',
                               return_value=fake_proc), \
             mock.patch.object(generate_import_test.tempfile,
                               'gettempdir',
                               return_value=self._dir), \
             mock.patch.object(generate_import_test.getpass,
                               'getuser',
                               return_value='alice'):
            tok_path = generate_import_test._mint_readonly_token('')
        self.assertEqual(tok_path, os.path.join(self._dir,
                                                'dc_ro_tok_alice.txt'))
        with open(tok_path, encoding='utf-8') as f:
            self.assertEqual(f.read(), 'fake-token')

    def test_fetch_gcs_latest_source_files_raises_on_cp_failure(self):
        responses = [
            subprocess.CompletedProcess(['gcloud'], 0, '2026_01_01\n', ''),
            subprocess.CompletedProcess(
                ['gcloud'],
                0,
                'gs://b/statvar_imports/demo/Demo/2026_01_01/source_files/a.csv\n',
                '',
            ),
            subprocess.CompletedProcess(['gcloud'], 1, '', '403 Forbidden'),
        ]
        with mock.patch.object(generate_import_test,
                               '_mint_readonly_token',
                               return_value=os.path.join(self._dir, 'tok')), \
             mock.patch.object(generate_import_test,
                               '_run_gcloud_storage',
                               side_effect=responses):
            with self.assertRaisesRegex(RuntimeError, '403 Forbidden'):
                generate_import_test.fetch_gcs_latest_source_files(
                    import_dir=os.path.join(generate_import_test._REPO_DIR,
                                            'statvar_imports', 'demo'),
                    import_name='Demo',
                    dest_dir=self._dir,
                    gcs_bucket='b',
                )


if __name__ == '__main__':
    unittest.main()
