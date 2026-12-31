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
"""Unit tests for StatisticalVariable and schema checks in schema_checker.py."""

import os
import sys
import tempfile
import unittest
from unittest import mock

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_DIR = os.path.dirname(os.path.dirname(os.path.dirname(_SCRIPT_DIR)))
sys.path.append(_SCRIPT_DIR)
sys.path.append(os.path.dirname(_SCRIPT_DIR))
sys.path.append(os.path.dirname(os.path.dirname(_SCRIPT_DIR)))
sys.path.append(_REPO_DIR)
sys.path.append(os.path.join(_REPO_DIR, 'util'))

from config_map import ConfigMap
from counters import Counters
import mcf_file_util
import schema_checker
import statvar_utils


class SchemaCheckerStatVarTest(unittest.TestCase):

    def setUp(self):
        super().setUp()
        self.counters = Counters()
        self.config = ConfigMap({
            'spell_check': False,
            'check_url': False,
            'check_statvar': True,
            'check_statvar_refs': False,
        })

    def test_check_statvar_node_required_props_and_valid_stat_type(self):
        valid_node = {
            'Node': 'dcid:Count_Person',
            'typeOf': 'dcid:StatisticalVariable',
            'populationType': 'dcid:Person',
            'measuredProperty': 'dcid:count',
            'statType': 'dcid:measuredValue',
        }
        self.assertEqual(
            statvar_utils.check_statvar_node('Count_Person',
                                             valid_node,
                                             counters=self.counters),
            [],
        )

        # Missing statType
        missing_stat_type = {
            'Node': 'dcid:Missing_StatType',
            'typeOf': 'dcid:StatisticalVariable',
            'populationType': 'dcid:Person',
            'measuredProperty': 'dcid:count',
        }
        errs = statvar_utils.check_statvar_node('Missing_StatType',
                                                missing_stat_type,
                                                counters=self.counters)
        self.assertEqual(len(errs), 1)
        self.assertEqual(errs[0]['property'], 'statType')
        self.assertEqual(
            self.counters.get_counter('statvar-invalid-missing-statType'), 1)

        # Invalid statType (IsValidStatTypeVal check)
        invalid_stat_type = {
            'Node': 'dcid:Invalid_StatType',
            'typeOf': 'dcid:StatisticalVariable',
            'populationType': 'dcid:Person',
            'measuredProperty': 'dcid:count',
            'statType': 'dcid:notAValidStatType',
        }
        errs = statvar_utils.check_statvar_node('Invalid_StatType',
                                                invalid_stat_type,
                                                counters=self.counters)
        self.assertEqual(len(errs), 1)
        self.assertEqual(errs[0]['property'], 'statType')
        self.assertEqual(self.counters.get_counter('statvar-invalid-statType'),
                         1)

    def test_check_statvar_node_single_value_on_all_non_text_props_and_name_warning(
        self,):
        multi_val_constraint = {
            'Node': 'dcid:Multi_Gender_Person',
            'typeOf': 'dcid:StatisticalVariable',
            'populationType': 'dcid:Person',
            'measuredProperty': 'dcid:count',
            'statType': 'dcid:measuredValue',
            'gender': 'dcid:Male,dcid:Female',
            'name': '"Name One","Name Two"',
        }
        errs = statvar_utils.check_statvar_node('Multi_Gender_Person',
                                                multi_val_constraint,
                                                counters=self.counters)
        self.assertEqual(len(errs), 1)
        self.assertEqual(errs[0]['property'], 'gender')
        self.assertEqual(
            self.counters.get_counter('statvar-invalid-multi-value-gender'), 1)
        self.assertEqual(
            self.counters.get_counter('warning-statvar-multiple-names'), 1)

    def test_check_statvar_node_constraint_properties_and_concatenated_enums(
        self,):
        # Extra property in constraintProperties not on the StatVar node
        extra_cprop_node = {
            'Node': 'dcid:Extra_Cprop_SV',
            'typeOf': 'dcid:StatisticalVariable',
            'populationType': 'dcid:Person',
            'measuredProperty': 'dcid:count',
            'statType': 'dcid:measuredValue',
            'age': 'dcid:Years10To20',
            'constraintProperties': 'dcid:age,dcid:income',
        }
        errs = statvar_utils.check_statvar_node('Extra_Cprop_SV',
                                                extra_cprop_node,
                                                counters=self.counters)
        self.assertEqual(len(errs), 1)
        self.assertEqual(errs[0]['property'], 'constraintProperties')
        self.assertEqual(
            self.counters.get_counter(
                'statvar-invalid-constraintProperties-extra'),
            1,
        )

        # Mixed '&' and '__' in concatenated enum value
        mixed_enum_node = {
            'Node': 'dcid:Mixed_Enum_SV',
            'typeOf': 'dcid:StatisticalVariable',
            'populationType': 'dcid:Person',
            'measuredProperty': 'dcid:count',
            'statType': 'dcid:measuredValue',
            'causeOfDeath': 'dcid:A&B__C',
        }
        errs = statvar_utils.check_statvar_node('Mixed_Enum_SV',
                                                mixed_enum_node,
                                                counters=self.counters)
        self.assertEqual(len(errs), 1)
        self.assertEqual(
            self.counters.get_counter('statvar-invalid-concatenated-enum'), 1)

    def test_check_statvar_duplicates_detects_same_pv_fingerprint(self):
        nodes = {
            'dcid:Count_Person_10To20Years': {
                'Node': 'dcid:Count_Person_10To20Years',
                'typeOf': 'dcid:StatisticalVariable',
                'populationType': 'dcid:Person',
                'measuredProperty': 'dcid:count',
                'statType': 'dcid:measuredValue',
                'age': '[10 20 Years]',
            },
            'dcid:Duplicate_Count_Person_10To20Years': {
                'Node': 'dcid:Duplicate_Count_Person_10To20Years',
                'typeOf': 'dcid:StatisticalVariable',
                'populationType': 'dcid:Person',
                'measuredProperty': 'dcid:count',
                'statType': 'dcid:measuredValue',
                'age': '[Years 10 20]',
            },
        }
        dup_errors = schema_checker.check_statvar_duplicates(
            nodes, counters=self.counters)
        self.assertEqual(len(dup_errors), 2)
        self.assertEqual(
            dup_errors[0]['dcid'],
            'dcid:Duplicate_Count_Person_10To20Years',
        )
        self.assertEqual(
            dup_errors[1]['dcid'],
            'Count_Person_10To20Years',
        )
        self.assertEqual(
            self.counters.get_counter('error-statvar-duplicate-pv-fingerprint'),
            1,
        )

    def test_check_statvar_refs_and_provisional_schema_and_error_nodes_mcf(
        self,):
        nodes = {
            'dcid:Custom_SV': {
                'Node': 'dcid:Custom_SV',
                'typeOf': 'dcid:StatisticalVariable',
                'populationType': 'dcid:Person',
                'measuredProperty': 'dcid:count',
                'statType': 'dcid:measuredValue',
                'customUndefinedProp': 'dcid:CustomUndefinedVal',
                'age': '[10 20 UndefinedUnit]',
            }
        }
        with tempfile.TemporaryDirectory() as tmp_dir:
            prov_mcf = os.path.join(tmp_dir, 'provisional_schema.mcf')
            err_mcf = os.path.join(tmp_dir, 'error_nodes.mcf')
            cfg = ConfigMap({
                'spell_check': False,
                'check_url': False,
                'check_statvar': True,
                'check_statvar_refs': True,
                'provisional_schema_mcf': prov_mcf,
                'error_nodes_mcf': err_mcf,
            })

            def _fake_is_defined(dcids, config=None):
                del config
                return {
                    d: d in ('Person', 'count', 'measuredValue', 'age')
                    for d in dcids
                }

            with mock.patch.object(
                    schema_checker.dc_api_wrapper,
                    'dc_api_is_defined_dcid',
                    side_effect=_fake_is_defined,
            ):
                errors = schema_checker.sanity_check_nodes(
                    nodes, config=cfg, counters=self.counters)

            self.assertEqual(len(errors), 3)
            self.assertTrue(os.path.exists(prov_mcf))
            self.assertTrue(os.path.exists(err_mcf))

            prov_nodes = mcf_file_util.load_mcf_nodes(prov_mcf)
            self.assertIn('dcid:customUndefinedProp', prov_nodes)
            self.assertEqual(
                prov_nodes['dcid:customUndefinedProp'].get('isProvisional'),
                'dcs:True',
            )
            self.assertIn('dcid:CustomUndefinedVal', prov_nodes)
            self.assertEqual(
                prov_nodes['dcid:CustomUndefinedVal'].get('isProvisional'),
                'dcs:True',
            )

            with open(err_mcf, 'r', encoding='utf-8') as f:
                err_text = f.read()
            self.assertIn('# Error [STATVAR]', err_text)
            self.assertIn('Node: dcid:Custom_SV', err_text)

    def test_sanity_check_mcf_detects_errors_across_files_and_populates_error_nodes(
        self,):
        mcf_file_1_content = """Node: dcid:Conflicting_Same_DCID_SV
typeOf: dcid:StatisticalVariable
populationType: dcid:Person
measuredProperty: dcid:count
statType: dcid:measuredValue
gender: dcid:Female

Node: dcid:Duplicate_PV_File1_SV
typeOf: dcid:StatisticalVariable
populationType: dcid:Person
measuredProperty: dcid:count
statType: dcid:measuredValue
age: [10 20 Years]
"""
        mcf_file_2_content = """Node: dcid:Conflicting_Same_DCID_SV
typeOf: dcid:StatisticalVariable
populationType: dcid:Person
measuredProperty: dcid:count
statType: dcid:measuredValue
gender: dcid:Male

Node: dcid:Duplicate_PV_File2_SV
typeOf: dcid:StatisticalVariable
populationType: dcid:Person
measuredProperty: dcid:count
statType: dcid:measuredValue
age: [Years 10 20]
"""
        with tempfile.TemporaryDirectory() as tmp_dir:
            file1 = os.path.join(tmp_dir, 'part1.mcf')
            file2 = os.path.join(tmp_dir, 'part2.mcf')
            err_mcf = os.path.join(tmp_dir, 'across_files_errors.mcf')
            with open(file1, 'w', encoding='utf-8') as f:
                f.write(mcf_file_1_content)
            with open(file2, 'w', encoding='utf-8') as f:
                f.write(mcf_file_2_content)

            cfg = ConfigMap({
                'spell_check': False,
                'check_url': False,
                'check_statvar': True,
                'error_nodes_mcf': err_mcf,
            })
            error_nodes_dict = {}
            errors = schema_checker.sanity_check_mcf(
                f'{file1},{file2}',
                config=cfg,
                counters=self.counters,
                error_nodes=error_nodes_dict,
            )

            self.assertEqual(
                self.counters.get_counter('error-mcf-node-merge'),
                1,
            )
            self.assertEqual(
                self.counters.get_counter(
                    'error-statvar-duplicate-pv-fingerprint'),
                1,
            )
            checks = {e.get('check') for e in errors.values()}
            self.assertIn('MCF_MERGE_CONFLICT', checks)
            self.assertIn('STATVAR', checks)

            self.assertIn('dcid:Conflicting_Same_DCID_SV', error_nodes_dict)
            self.assertIn('dcid:Duplicate_PV_File1_SV', error_nodes_dict)
            self.assertIn('dcid:Duplicate_PV_File2_SV', error_nodes_dict)

            self.assertTrue(os.path.exists(err_mcf))
            with open(err_mcf, 'r', encoding='utf-8') as f:
                err_text = f.read()
            self.assertIn('# Error [MCF_MERGE_CONFLICT]', err_text)
            self.assertIn('gender: dcid:Female', err_text)
            self.assertIn('gender: dcid:Male', err_text)
            self.assertIn('Node: dcid:Duplicate_PV_File1_SV', err_text)
            self.assertIn('Node: dcid:Duplicate_PV_File2_SV', err_text)


if __name__ == '__main__':
    unittest.main()
