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
"""Tests for the JSON rule language: selectors, checks and rules."""

import unittest

from .config import ConfigError
from .config import RuleConfig
from .config import parse_rules
from .model import Node
from .model import SourceLocation
from .model import Value
from .results import Status
from .rules import Rule

FILE = "data.csv"
_REFERENCES = {"variableMeasured", "observationAbout", "unit"}


def obs(row: int, **props: str | list[str]) -> Node:
    """A StatVarObservation from CSV row `row`, each prop from its column.

    variableMeasured, observationAbout and unit are references; a list gives
    several values.
    """
    properties = {}
    for prop, values in props.items():
        make = Value.reference if prop in _REFERENCES else Value.literal
        values = values if isinstance(values, list) else [values]
        properties[prop] = [make(v, column=prop) for v in values]
    return Node(dcid="",
                types=("StatVarObservation",),
                properties=properties,
                location=SourceLocation(FILE, row))


GOOD = dict(variableMeasured="Count_Person",
            observationAbout="geoId/06",
            observationDate="2020",
            value="10")


def rule(require: dict,
         when: dict | None = None,
         severity: str = "ERROR") -> Rule:
    return Rule(
        RuleConfig.from_dict({
            "id": "r",
            "severity": severity,
            "when": {
                "typeOf": "StatVarObservation"
            } if when is None else when,
            "require": require
        }))


def violations(r: Rule, nodes: list[Node]) -> list[tuple]:
    return [(s.location.row, s.location.column, s.message)
            for s in r.evaluate(nodes).first_samples()]


class ChecksTest(unittest.TestCase):

    def test_present(self):
        r = rule({"observationDate": ["present"]})
        nodes = [
            obs(2, **GOOD),
            obs(3, **{
                **GOOD, "observationDate": ""
            }),
            obs(4, value="1")
        ]
        self.assertEqual(violations(r, nodes), [
            (3, "observationDate", "missing observationDate"),
            (4, None, "missing observationDate"),
        ])

    def test_single_value(self):
        r = rule({"value": ["single_value"]})
        self.assertEqual(violations(
            r, [obs(2, value=["1", "2"]), obs(3)]),
                         [(2, "value", "value has 2 values")])

    def test_value_checks(self):
        cases = [
            ("number", ["1.5e3", "-2"], "abc", "'abc' is not a number"),
            ("iso_date", ["2020", "2020-01", "2020-01-31"], "2020/13",
             "'2020/13' is not an ISO-8601 date"),
            ("url", ["https://x.org/a"], "x.org", "'x.org' is not a URL"),
            ({
                "one_of": ["A", "B"]
            }, ["A", "B"], "C", "'C' is not one of ['A', 'B']"),
            ({
                "regex": "P[0-9]+Y"
            }, ["P1Y", "P10Y"], "P1M", "'P1M' does not match 'P[0-9]+Y'"),
        ]
        for check, good, bad, problem in cases:
            with self.subTest(check=check):
                r = rule({"p": [check]})
                nodes = [obs(i + 2, p=v) for i, v in enumerate(good + [bad])]
                partial = r.evaluate(nodes + [obs(99)])  # Absent: passes.
                self.assertEqual(partial.checked, len(nodes) + 1)
                self.assertEqual([s.message for s in partial.samples],
                                 [f"p {problem}"])

    def test_reference(self):
        r = rule({"variableMeasured": ["reference"], "value": ["reference"]})
        self.assertEqual(violations(r, [obs(2, **GOOD)]),
                         [(2, "value", "value '10' is not a reference")])

    def test_checks_are_anded_and_the_first_failure_is_reported(self):
        r = rule({"value": ["present", "single_value", "number"]})
        nodes = [
            obs(2, **GOOD),
            obs(3, variableMeasured="X"),
            obs(4, value=["a", "b"]),
            obs(5, value="a")
        ]
        partial = r.evaluate(nodes)
        self.assertEqual((partial.checked, partial.violations), (4, 3))
        self.assertEqual([s.message for s in partial.first_samples()], [
            "missing value", "value has 2 values", "value 'a' is not a number"
        ])

    def test_every_required_property_is_checked(self):
        r = rule({
            "variableMeasured": ["present"],
            "observationDate": ["present"]
        })
        partial = r.evaluate([obs(2, **GOOD), obs(3)])
        self.assertEqual((partial.checked, partial.violations), (4, 2))


class WhenTest(unittest.TestCase):

    def setUp(self):
        self.sv = Node("Count_Person", ("StatisticalVariable",),
                       {"statType": [Value.reference("measuredValue")]},
                       SourceLocation("schema.mcf"))
        self.untyped = Node("x", (), location=SourceLocation("schema.mcf"))

    def test_type_list(self):
        r = rule({"name": ["present"]},
                 when={"typeOf": ["StatisticalVariable", "Place"]})
        self.assertEqual(r.evaluate([self.sv, obs(2)]).checked, 1)

    def test_property_value(self):
        r = rule({"name": ["present"]}, when={"statType": "measuredValue"})
        self.assertEqual(r.evaluate([self.sv, obs(2)]).checked, 1)

    def test_empty_when_selects_every_node(self):
        r = rule({"typeOf": ["present"]}, when={})
        partial = r.evaluate([self.sv, obs(2), self.untyped])
        self.assertEqual((partial.checked, partial.violations), (3, 1))
        self.assertEqual(partial.samples[0].message, "missing typeOf")


class RefExistsTest(unittest.TestCase):

    def setUp(self):
        self.rule = rule({"variableMeasured": ["reference", "ref_exists"]})
        sv = Node("Count_Person", ("StatisticalVariable",),
                  location=SourceLocation("schema.mcf"))
        self.nodes = [
            sv,
            obs(2, variableMeasured="Count_Person"),
            obs(3, variableMeasured="Count_Persn")
        ]

    def test_defined_in_import_passes(self):
        result = self.rule.finalize(self.rule.evaluate(self.nodes[:2]), None)
        self.assertEqual((result.status, result.checked), (Status.PASSED, 1))

    def test_external_without_resolver_is_not_verified(self):
        result = self.rule.finalize(self.rule.evaluate(self.nodes), None)
        self.assertEqual(result.status, Status.NOT_VERIFIED)

    def test_external_with_resolver(self):

        class Resolver:

            def missing(self, dcids):
                return {d for d in dcids if d == "Count_Persn"}

        result = self.rule.finalize(self.rule.evaluate(self.nodes), Resolver())
        self.assertEqual((result.status, result.violations), (Status.FAILED, 1))
        self.assertEqual(result.samples[0].message,
                         "variableMeasured 'Count_Persn' does not exist")
        self.assertEqual(result.samples[0].location,
                         SourceLocation(FILE, 3, "variableMeasured"))


class ConfigTest(unittest.TestCase):

    def test_check_shorthand_string(self):
        r = rule({"value": "number"})
        self.assertEqual(r.evaluate([obs(2, value="x")]).violations, 1)

    def test_invalid_rules(self):
        base = {"id": "a", "require": {"value": ["present"]}}
        for bad in [
            {
                "require": {
                    "value": ["presnt"]
                }
            },
            {
                "require": {
                    "value": [{
                        "one_of": "A"
                    }]
                }
            },
            {
                "require": {
                    "value": [{
                        "regex": "("
                    }]
                }
            },
            {
                "require": {
                    "value": []
                }
            },
            {
                "require": {}
            },
            {
                "severity": "FATAL"
            },
            {
                "when": ["StatVarObservation"]
            },
            {
                "when": {
                    "typeOf": []
                }
            },
            {
                "validator": "PROPERTY_CHECK"
            },
        ]:
            with self.subTest(rule=bad):
                with self.assertRaises(ConfigError):
                    Rule(RuleConfig.from_dict({**base, **bad}))

    def test_duplicate_ids(self):
        rule_ = {"id": "a", "require": {"value": ["present"]}}
        with self.assertRaisesRegex(ConfigError, "Duplicate"):
            parse_rules({"rules": [rule_, rule_]})


if __name__ == "__main__":
    unittest.main()
