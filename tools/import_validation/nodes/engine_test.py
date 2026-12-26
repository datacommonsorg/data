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
"""Tests for NodeEngine: evaluate, merge, finalize and the report."""

from dataclasses import replace
import json
import os
import pickle
import unittest

from . import DEFAULT_RULES_PATH
from .config import Severity
from .engine import NodeEngine
from .model import Node
from .model import SourceLocation
from .model import Value
from .results import MAX_SAMPLES
from .results import BatchResult
from .results import merge_results
from .rules_test import GOOD
from .rules_test import obs

_EXPECTED_REPORT = os.path.join(os.path.dirname(__file__), "testdata",
                                "expected_report.json")
_OBS_RULES = [
    "dc.obs.variable_measured", "dc.obs.observation_about",
    "dc.obs.observation_date", "dc.obs.value"
]


def _rules(rules: list[dict]) -> NodeEngine:
    return NodeEngine.from_json({"schema_version": "1.0", "rules": rules})


def _nodes():
    """A missing date, a bad date, a bad value and a StatVar without a
    measuredProperty."""
    return [
        obs(2, **GOOD),
        obs(3, **{
            **GOOD, "observationDate": ""
        }),
        obs(4, **{
            **GOOD, "observationDate": "2020/13"
        }),
        obs(5, **{
            **GOOD, "value": "abc"
        }),
        obs(6, **GOOD),
        Node(
            "Count_Person", ("StatisticalVariable",), {
                "populationType": [Value.reference("Person")],
                "statType": [Value.reference("measuredValue")],
            }, SourceLocation("schema.mcf")),
    ]


class NodeEngineTest(unittest.TestCase):

    def setUp(self):
        self.engine = NodeEngine.from_json(DEFAULT_RULES_PATH)

    def test_default_rules(self):
        self.assertEqual(len(self.engine.rule_ids), 11)
        self.assertEqual(self.engine.rule_ids[1:5], _OBS_RULES)

    def test_report_snapshot(self):
        report = self.engine.finalize(self.engine.evaluate(_nodes()))
        with open(_EXPECTED_REPORT, encoding="utf-8") as f:
            self.assertEqual(report.to_dict(), json.load(f))
        self.assertFalse(report.passed)
        self.assertEqual([r.rule_id for r in report.blocking], [
            "dc.obs.observation_date", "dc.obs.value", "dc.sv.measured_property"
        ])

    def test_clean_nodes_pass(self):
        report = self.engine.finalize(
            self.engine.evaluate([obs(2, **GOOD),
                                  obs(3, **GOOD)]))
        self.assertTrue(report.passed)
        checked = {r.rule_id: r.checked for r in report.results}
        self.assertEqual(checked["dc.node.type"], 2)
        self.assertEqual(checked["dc.obs.optional_properties"], 8)
        self.assertEqual(checked["dc.sv.stat_type"], 0)

    def test_no_batches(self):
        report = self.engine.finalize(BatchResult())
        self.assertTrue(report.passed)
        self.assertEqual({r.checked for r in report.results}, {0})

    def test_split_and_merge_equals_whole(self):
        # More violations than samples kept, so merging must pick samples.
        nodes = [
            obs(i, **{
                **GOOD, "value": f"bad{i}"
            }) for i in range(2, 2 + 2 * MAX_SAMPLES + 5)
        ]
        whole = self.engine.finalize(self.engine.evaluate(nodes))
        batches = [nodes[i::3] for i in range(3)]  # Interleaved, any order.
        parts = [self.engine.evaluate(b) for b in reversed(batches)]
        merged = self.engine.finalize(merge_results(*parts))
        self.assertEqual(merged.to_dict(), whole.to_dict())
        value = merged.results[4]
        self.assertEqual(value.rule_id, "dc.obs.value")
        self.assertEqual(len(value.samples), MAX_SAMPLES)
        self.assertEqual(value.samples[0].location.row, 2)

    def test_parts_shifted_by_their_offset_merge_like_the_whole(self):
        whole = self.engine.evaluate(_nodes())
        # Two parts of the same file, each numbering its rows from row 2.
        part1 = self.engine.evaluate(_nodes()[:2])
        part2 = self.engine.evaluate([
            replace(n, location=replace(n.location, row=n.location.row -
                                        2)) if n.location.row else n
            for n in _nodes()[2:]
        ])
        merged = merge_results(part1, part2.shift_rows("data.csv", 2))
        self.assertEqual(
            self.engine.finalize(merged).to_dict(),
            self.engine.finalize(whole).to_dict())
        self.assertEqual(
            part2.shift_rows(
                "other.csv",
                2).partials["dc.obs.observation_date"].samples[0].location.row,
            2)

    def test_engine_and_results_pickle(self):
        engine = pickle.loads(pickle.dumps(self.engine))
        result = pickle.loads(pickle.dumps(engine.evaluate(_nodes())))
        self.assertEqual(
            engine.finalize(result).to_dict(),
            self.engine.finalize(self.engine.evaluate(_nodes())).to_dict())

    def test_warning_does_not_block(self):
        engine = _rules([{
            "id": "w",
            "severity": "WARNING",
            "require": {
                "value": ["number"]
            }
        }])
        report = engine.finalize(engine.evaluate(_nodes()))
        self.assertEqual(report.results[0].severity, Severity.WARNING)
        self.assertEqual(report.results[0].violations, 1)
        self.assertTrue(report.passed)

    def test_disabled_rules_are_skipped(self):
        engine = _rules([{
            "id": "off",
            "enabled": False,
            "require": {
                "value": ["present"]
            }
        }])
        self.assertEqual(engine.rule_ids, [])


if __name__ == "__main__":
    unittest.main()
