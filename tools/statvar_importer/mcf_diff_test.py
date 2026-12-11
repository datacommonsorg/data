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
"""Tests for mcf_diff.py"""

import os
import shutil
import sys
import tempfile
import unittest

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.append(_SCRIPT_DIR)
sys.path.append(os.path.dirname(_SCRIPT_DIR))
sys.path.append(
    os.path.join(os.path.dirname(os.path.dirname(_SCRIPT_DIR)), 'util'))

_TEST_DIR = os.path.join(_SCRIPT_DIR, 'test_data')

from counters import Counters
import mcf_diff
from mcf_file_util import load_mcf_nodes
from mcf_file_util import write_mcf_nodes

_SAMPLE_MCF_NODES = """
# Sample nodes
Node: SampleNode1
dcid: "SampleNode1"
typeOf: schema:Class
description: "Sample node"
myProp: dcs:Value
multiValueProp: dcs:Value1, schame:Value2
strProp: "String value for a property"

Node: dcid:Node2
name: "Sample node"
propInt: 123
propRange: [10 20 Years]
"""

_node1 = {
    'Node': 'dcid:Node1',
    'typeOf': 'dcs:Class',
    'prop1': 'dcs:Value',
    'prop2': 'dcs:DeletedProp',
    'propList': 'dcs:Value3,dcs:Value2',
    'strProp': '"Quoted String"',
    'propRange': '[10 20 Years]',
}

_node2 = {
    'Node': 'dcid:Node1',
    'propList': 'dcid:Value2,dcid:Value3,dcid:Value1',
    'prop1': 'dcid:Value',
    'propRange': '[Years 10 20]',
    'strProp': '"Some quoted string"',
    'newProp2': 'schema:NewValue',
    'typeOf': 'dcid:Class',
}


class TestMCFDiff(unittest.TestCase):

    def setUp(self):
        # Create a temp directory
        self._tmp_dir = tempfile.mkdtemp()
        self._sample_mcf_file = os.path.join(self._tmp_dir, 'sample.mcf')
        with open(self._sample_mcf_file, 'w') as file:
            file.write(_SAMPLE_MCF_NODES)

    def tearDown(self):
        # Remove the temp directory
        shutil.rmtree(self._tmp_dir)

    def test_diff_mcf_node_pvs(self):
        """Test diff on MCF node dictionary."""
        has_diff, diff_str, added, deleted, modified = mcf_diff.diff_mcf_node_pvs(
            _node1, _node2)
        self.assertTrue(has_diff)
        expected_diff_str = """  Node: dcid:Node1
  typeOf: dcid:Class
+ newProp2: dcid:NewValue
  prop1: dcid:Value
- prop2: dcid:DeletedProp
- propList: dcid:Value2,dcid:Value3
+ propList: dcid:Value1,dcid:Value2,dcid:Value3
?           ++++++++++++

  propRange: dcid:Years10To20
- strProp: "Quoted String"
?           ^      ^

+ strProp: "Some quoted string"
?           ^^^^^^      ^
"""
        self.assertEqual(diff_str, expected_diff_str)
        print(f'added: {added}, deleted: {deleted}')
        self.assertEqual(added, {'newProp2'})
        self.assertEqual(deleted, {'prop2'})
        self.assertEqual(modified, {'strProp', 'propList'})

        # Diff with properies ignored.
        has_diff, diff_str, added, deleted, modified = mcf_diff.diff_mcf_node_pvs(
            _node1,
            _node2,
            {
                'ignore_property': ['newProp2', 'prop2', 'propList', 'strProp'],
            },
        )
        self.assertFalse(has_diff)
        expected_str = """  Node: dcid:Node1
  typeOf: dcid:Class
  prop1: dcid:Value
  propRange: dcid:Years10To20"""
        self.assertEqual(diff_str, expected_str)

    def test_diff_mcf_files(self):
        nodes = load_mcf_nodes(self._sample_mcf_file)

        # change the name for Node1
        # Name is ignored.
        nodes['dcid:SampleNode1']['name'] = '"sample node one"'
        nodes['dcid:NewNode'] = _node2
        mcf_file2 = os.path.join(self._tmp_dir, 'sample_nodes2.mcf')
        write_mcf_nodes(nodes, mcf_file2)

        counters = Counters()
        diff_str = mcf_diff.diff_mcf_files(
            self._sample_mcf_file,
            mcf_file2,
            {'ignore_property': ['name']},
            counters,
        )
        expected_diff_str = """- 
+ Node: dcid:Node1
+ typeOf: dcid:Class
+ newProp2: dcid:NewValue
+ prop1: dcid:Value
+ propList: dcid:Value1,dcid:Value2,dcid:Value3
+ propRange: dcid:Years10To20
+ strProp: "Some quoted string"

"""
        self.assertEqual(diff_str, expected_diff_str)
        self.assertEqual(counters.get_counter('nodes-matched'), 2)
        self.assertEqual(counters.get_counter('PVs-matched'), 9)
        self.assertEqual(counters.get_counter('dcid-missing-in-nodes1'), 1)

    def test_diff_mcf_files_fingerprint_ignores_node_ids(self):
        """Test rows in a different order match with fingerprint_dcid."""
        header = 'observationAbout,variableMeasured,observationDate,value\n'
        rows = [
            'country/ARE,Count_Person,2000,100\n',
            'country/ARE,Count_Person,2001,200\n',
            'country/ARE,Count_Person_Male,2000,60\n',
        ]
        csv_file1 = os.path.join(self._tmp_dir, 'rows1.csv')
        with open(csv_file1, 'w') as file:
            file.write(header + ''.join(rows))
        csv_file2 = os.path.join(self._tmp_dir, 'rows2.csv')
        with open(csv_file2, 'w') as file:
            file.write(header + ''.join(reversed(rows)))

        counters = Counters()
        diff_str = mcf_diff.diff_mcf_files(csv_file1, csv_file2,
                                           {'fingerprint_dcid': True}, counters)
        self.assertEqual(diff_str, '')
        self.assertEqual(counters.get_counter('nodes-matched'), 3)
        self.assertFalse(counters.get_counter('nodes-with-diff'))

        # A different value for the same observation is still a diff.
        csv_file3 = os.path.join(self._tmp_dir, 'rows3.csv')
        with open(csv_file3, 'w') as file:
            file.write(header +
                       ''.join(reversed(rows)).replace(',200\n', ',999\n'))
        counters = Counters()
        diff_str = mcf_diff.diff_mcf_files(csv_file1, csv_file3,
                                           {'fingerprint_dcid': True}, counters)
        self.assertIn('999', diff_str)
        self.assertEqual(counters.get_counter('nodes-with-diff'), 1)

        # Auto-enables fingerprint_dcid for StatVarObservation CSVs when omitted.
        counters = Counters()
        diff_str = mcf_diff.diff_mcf_files(csv_file1, csv_file2, {}, counters)
        self.assertEqual(diff_str, '')
        self.assertEqual(counters.get_counter('nodes-matched'), 3)

        # String ignore_property is normalized instead of split into characters.
        counters = Counters()
        diff_str = mcf_diff.diff_mcf_files(csv_file1, csv_file3, {
            'fingerprint_dcid': True,
            'ignore_property': 'value'
        }, counters)
        self.assertEqual(diff_str, '')
        self.assertEqual(counters.get_counter('nodes-matched'), 3)

        # String compare_property is normalized instead of split into chars,
        # and empty compare_property compares all properties.
        counters = Counters()
        diff_str = mcf_diff.diff_mcf_files(csv_file1, csv_file3,
                                           {'compare_property': 'value'},
                                           counters)
        self.assertIn('999', diff_str)
        self.assertEqual(counters.get_counter('nodes-with-diff'), 1)

        counters = Counters()
        diff_str = mcf_diff.diff_mcf_files(csv_file1, csv_file3,
                                           {'compare_property': ''}, counters)
        self.assertIn('999', diff_str)
        self.assertEqual(counters.get_counter('nodes-with-diff'), 1)

        # Duplicate SVObs rows trigger a fingerprint collision and diff.
        csv_dup = os.path.join(self._tmp_dir, 'rows_dup.csv')
        with open(csv_dup, 'w') as file:
            file.write(header + 'country/ARE,Count_Person,2000,999999\n' +
                       ''.join(rows))
        counters = Counters()
        diff_str = mcf_diff.diff_mcf_files(csv_dup, csv_file1, {}, counters)
        self.assertTrue(diff_str)
        self.assertEqual(counters.get_counter('error-mcf-node-merge'), 1)

    def test_diff_mcf_files_does_not_auto_fingerprint_tmcf(self):
        tmcf1 = os.path.join(self._tmp_dir, 'a.tmcf')
        tmcf2 = os.path.join(self._tmp_dir, 'b.tmcf')
        with open(tmcf1, 'w') as file:
            file.write('Node: E:table_a->E0\n'
                       'typeOf: dcs:StatVarObservation\n'
                       'variableMeasured: C:table_a->var\n'
                       'observationAbout: C:table_a->place\n'
                       'observationDate: C:table_a->date\n'
                       'value: C:table_a->value\n')
        with open(tmcf2, 'w') as file:
            file.write('Node: E:table_b->E0\n'
                       'typeOf: dcs:StatVarObservation\n'
                       'variableMeasured: C:table_a->var\n'
                       'observationAbout: C:table_a->place\n'
                       'observationDate: C:table_a->date\n'
                       'value: C:table_a->value\n')
        counters = Counters()
        diff_str = mcf_diff.diff_mcf_files(tmcf1, tmcf2, {}, counters)
        self.assertTrue(diff_str)
        self.assertEqual(counters.get_counter('dcid-missing-in-nodes1'), 1)
        self.assertEqual(counters.get_counter('dcid-missing-in-nodes2'), 1)
