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
"""Tests for the node-level rule types."""

import unittest

from .config import ConfigError
from .config import RuleConfig
from .model import Node
from .model import SourceLocation
from .model import Value
from .results import Status
from .rules import compile_rule

FILE = "data.csv"


def obs(row: int, **props: str) -> Node:
    """A StatVarObservation from CSV row `row`; each prop from its column."""
    return Node(dcid="",
                types=("StatVarObservation",),
                properties={
                    p: [Value.literal(v, column=p)] for p, v in props.items()
                },
                location=SourceLocation(FILE, row))


GOOD = dict(variableMeasured="Count_Person",
            observationAbout="geoId/06",
            observationDate="2020",
            value="10")


def rule(validator: str, **params) -> RuleConfig:
    return RuleConfig(rule_id="r", validator=validator, params=params)


def property_check(check: str, *properties: str, **when) -> RuleConfig:
    return rule("PROPERTY_CHECK",
                properties=list(properties),
                check=check,
                when=when or {"typeOf": "StatVarObservation"})


class PropertyCheckTest(unittest.TestCase):

    def test_present(self):
        r = compile_rule(property_check("present", "observationDate", "value"))
        nodes = [
            obs(2, **GOOD),
            obs(3, **{
                **GOOD, "observationDate": ""
            }),
            obs(4, variableMeasured="Count_Person", value="1"),
        ]
        partial = r.evaluate(nodes)
        self.assertEqual(partial.checked, 6)
        self.assertEqual(partial.violations, 2)
        self.assertEqual([(s.location.row, s.message) for s in partial.samples],
                         [(3, "missing observationDate"),
                          (4, "missing observationDate")])

    def test_iso_date(self):
        r = compile_rule(property_check("iso_date", "observationDate"))
        dates = ["2020", "2020-01", "2020-01-31", "2020/13", "2020-13", "Jan"]
        nodes = [obs(i + 2, observationDate=d) for i, d in enumerate(dates)
                ] + [obs(9)]  # No date: not this check's job.
        partial = r.evaluate(nodes)
        self.assertEqual(partial.checked, 6)
        self.assertEqual([s.message for s in partial.samples], [
            "observationDate '2020/13' is not an ISO-8601 date",
            "observationDate '2020-13' is not an ISO-8601 date",
            "observationDate 'Jan' is not an ISO-8601 date",
        ])
        self.assertEqual(partial.samples[0].location,
                         SourceLocation(FILE, 5, "observationDate"))

    def test_number(self):
        r = compile_rule(property_check("number", "value"))
        nodes = [obs(2, value="1.5e3"), obs(3, value="abc"), obs(4, value="-2")]
        partial = r.evaluate(nodes)
        self.assertEqual((partial.checked, partial.violations), (3, 1))
        self.assertEqual(partial.samples[0].message,
                         "value 'abc' is not a number")

    def test_when_selects_nodes(self):
        r = compile_rule(property_check("present", "name", typeOf="Place"))
        place = Node("geoId/06", ("Place",), location=SourceLocation(FILE))
        partial = r.evaluate([place, obs(2)])
        self.assertEqual((partial.checked, partial.violations), (1, 1))
        self.assertEqual(partial.samples[0].location, SourceLocation(FILE))

    def test_bad_params(self):
        for params in [
                dict(properties=["value"], check="regex"),
                dict(properties=[], check="present"),
                dict(properties=["value"]),
                dict(properties=["value"], check="present", typo=1),
                dict(properties=["value"], check="present", when=["x"]),
        ]:
            with self.subTest(params=params):
                with self.assertRaises(ConfigError):
                    compile_rule(rule("PROPERTY_CHECK", **params))

    def test_unknown_validator(self):
        with self.assertRaisesRegex(ConfigError, "unknown node validator"):
            compile_rule(rule("MAX_DATE_LATEST"))


class ReferenceExistsTest(unittest.TestCase):

    def setUp(self):
        self.rule = compile_rule(
            rule("REFERENCE_EXISTS", properties=["variableMeasured"]))
        sv = Node("Count_Person", ("StatisticalVariable",),
                  location=SourceLocation("schema.mcf"))

        def ref(row: int, dcid: str) -> Node:
            return Node(
                "", ("StatVarObservation",),
                {"variableMeasured": [Value.reference(dcid, "variable")]},
                SourceLocation(FILE, row))

        self.nodes = [sv, ref(2, "Count_Person"), ref(3, "Count_Persn")]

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
                         SourceLocation(FILE, 3, "variable"))


if __name__ == "__main__":
    unittest.main()
