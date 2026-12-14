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
"""Checks and compiled rules.

A `Rule` is a `RuleConfig` whose `when` and `require` have been parsed. It
evaluates lists of nodes into a `RulePartial` (pure, no I/O, never raises on
data) and turns the merged partial into a `RuleResult` (finalize).

Checks come in two kinds:
  - node checks look at all the values of a property: `present`,
    `single_value`;
  - value checks look at each value: `number`, `iso_date`, `reference`,
    `url`, `one_of`, `regex`.
`ref_exists` is resolved at finalize, across all nodes (see Rule.finalize).
"""

from abc import ABC
from abc import abstractmethod
from collections.abc import Collection
from dataclasses import dataclass
import re
from typing import Any, Protocol

from .config import ConfigError
from .config import RuleConfig
from .model import Node
from .model import Value
from .model import ValueKind
from .model import is_number
from .results import MAX_SAMPLES
from .results import RulePartial
from .results import RuleResult
from .results import Sample
from .results import Status

TYPE_OF = "typeOf"

# YYYY, YYYY-MM or YYYY-MM-DD, optionally with a time.
_ISO_DATE = re.compile(r"\d{4}(?:-(?:0[1-9]|1[0-2])(?:-(?:0[1-9]|[12]\d|3[01])"
                       r"(?:T\d{2}:\d{2}(?::\d{2})?)?)?)?")
_URL = re.compile(r"https?://\S+")


class ReferenceResolver(Protocol):
    """Looks up DCIDs that the import references but doesn't define.

    TODO: a MixerResolver that checks the instance's graph in batched calls.
    """

    def missing(self, dcids: Collection[str]) -> set[str]:
        """Returns the DCIDs in `dcids` that don't exist."""
        ...


@dataclass(frozen=True)
class Failure:
    """Why a property failed a check, and the value at fault, if any."""
    message: str
    value: Value | None = None


class Check(ABC):
    """One check on the (non-empty) values of a property of a node."""

    @abstractmethod
    def failure(self, prop: str, values: list[Value]) -> Failure | None:
        """Returns why `values` fail the check, or None if they pass."""


class Present(Check):
    """`present`: the property has a non-empty value."""

    def failure(self, prop: str, values: list[Value]) -> Failure | None:
        return None if values else Failure(f"missing {prop}")


class SingleValue(Check):
    """`single_value`: the property has at most one value."""

    def failure(self, prop: str, values: list[Value]) -> Failure | None:
        if len(values) <= 1:
            return None
        return Failure(f"{prop} has {len(values)} values", values[1])


class ValueCheck(Check):
    """A check that every value must pass. Absent properties pass."""
    problem = ""

    @abstractmethod
    def accepts(self, value: Value) -> bool:
        ...

    def failure(self, prop: str, values: list[Value]) -> Failure | None:
        for value in values:
            if not self.accepts(value):
                return Failure(f"{prop} {value.value!r} {self.problem}", value)
        return None


class IsNumber(ValueCheck):
    """`number`: a finite number, e.g. 42 or -1.5e3."""
    problem = "is not a number"

    def accepts(self, value: Value) -> bool:
        return value.kind != ValueKind.REFERENCE and is_number(value.value)


class IsoDate(ValueCheck):
    """`iso_date`: YYYY, YYYY-MM or YYYY-MM-DD, optionally with a time."""
    problem = "is not an ISO-8601 date"

    def accepts(self, value: Value) -> bool:
        return (value.kind != ValueKind.REFERENCE and
                _ISO_DATE.fullmatch(value.value) is not None)


class IsReference(ValueCheck):
    """`reference`: a reference to another node (a DCID), not a literal."""
    problem = "is not a reference"

    def accepts(self, value: Value) -> bool:
        return value.kind == ValueKind.REFERENCE


class IsUrl(ValueCheck):
    """`url`: an http(s) URL."""
    problem = "is not a URL"

    def accepts(self, value: Value) -> bool:
        return _URL.fullmatch(value.value) is not None


class OneOf(ValueCheck):
    """`{"one_of": [...]}`: one of the listed values."""

    def __init__(self, allowed: Any) -> None:
        if (not isinstance(allowed, list) or not allowed or
                not all(isinstance(a, str) for a in allowed)):
            raise ConfigError(
                f"one_of needs a list of strings, got {allowed!r}")
        self.allowed = frozenset(allowed)
        self.problem = f"is not one of {sorted(self.allowed)}"

    def accepts(self, value: Value) -> bool:
        return value.value in self.allowed


class Regex(ValueCheck):
    """`{"regex": "..."}`: the whole value matches the pattern."""

    def __init__(self, pattern: Any) -> None:
        try:
            self.pattern = re.compile(pattern)
        except (TypeError, re.error) as e:
            raise ConfigError(f"Invalid regex {pattern!r}: {e}") from None
        self.problem = f"does not match {pattern!r}"

    def accepts(self, value: Value) -> bool:
        return self.pattern.fullmatch(value.value) is not None


class RefExists(Check):
    """`ref_exists`: the referenced DCIDs exist; checked at finalize."""

    def failure(self, prop: str, values: list[Value]) -> Failure | None:
        return None


# The checks a rule can name, as strings or as {"name": argument}.
CHECKS: dict[str, Check] = {
    "present": Present(),
    "single_value": SingleValue(),
    "number": IsNumber(),
    "iso_date": IsoDate(),
    "reference": IsReference(),
    "url": IsUrl(),
    "ref_exists": RefExists(),
}
PARAMETERIZED_CHECKS: dict[str, type[ValueCheck]] = {
    "one_of": OneOf,
    "regex": Regex,
}


def parse_check(spec: Any) -> Check:
    """Returns the check for `spec`, e.g. "present" or {"regex": "P\\d+Y"}."""
    if isinstance(spec, str) and spec in CHECKS:
        return CHECKS[spec]
    if isinstance(spec, dict) and len(spec) == 1:
        [(name, argument)] = spec.items()
        if name in PARAMETERIZED_CHECKS:
            return PARAMETERIZED_CHECKS[name](argument)
    raise ConfigError(
        f"Unknown check {spec!r}; expected one of {sorted(CHECKS)} or an "
        f"object with one of {sorted(PARAMETERIZED_CHECKS)}")


def _string_set(rule_id: str, key: str, values: Any) -> frozenset[str]:
    if isinstance(values, str):
        values = [values]
    if (not isinstance(values, list) or not values or
            not all(isinstance(v, str) and v for v in values)):
        raise ConfigError(f"Rule {rule_id!r}: when.{key} must be a string or "
                          f"a non-empty list of strings, got {values!r}")
    return frozenset(values)


class Rule:
    """A compiled rule: selects nodes with `when`, checks `require`.

    Every selected node is checked once per required property: the checks of
    a property run in order and the first that fails is the violation, so a
    missing value is reported as missing, not also as not a number.
    """

    def __init__(self, config: RuleConfig) -> None:
        """Parses `when` and the checks. Raises ConfigError on a bad rule."""
        self.config = config
        self.when = {
            key: _string_set(config.id, key, values)
            for key, values in config.when.items()
        }
        try:
            self.require = {
                prop: tuple(parse_check(spec) for spec in specs)
                for prop, specs in config.require.items()
            }
        except ConfigError as e:
            raise ConfigError(f"Rule {config.id!r}: {e}") from None
        for prop, checks in self.require.items():
            if not checks:
                raise ConfigError(
                    f"Rule {config.id!r}: {prop!r} needs at least one check")
        self._ref_props = [
            prop for prop, checks in self.require.items() if any(
                isinstance(c, RefExists) for c in checks)
        ]
        self._type_when: frozenset[str] | None = self.when.get(TYPE_OF)
        self._prop_when: tuple[tuple[str, frozenset[str]], ...] = tuple(
            (k, v) for k, v in self.when.items() if k != TYPE_OF)
        ref_set = frozenset(self._ref_props)
        self._require_items: tuple[tuple[str, tuple[Check, ...], bool],
                                   ...] = tuple(
                                       (prop, checks, prop in ref_set)
                                       for prop, checks in self.require.items())

    def evaluate(self, nodes: list[Node]) -> RulePartial:
        partial = RulePartial()
        has_ref_props = bool(self._ref_props)
        type_when = self._type_when
        prop_when = self._prop_when
        require_items = self._require_items

        for node in nodes:
            if has_ref_props and node.dcid:
                partial.defined.add(node.dcid)
            if type_when is not None and type_when.isdisjoint(node.types):
                continue
            if prop_when:
                matched = True
                props = node.properties
                for key, wanted in prop_when:
                    vals = props.get(key)
                    if not vals or all(v.value not in wanted for v in vals):
                        matched = False
                        break
                if not matched:
                    continue

            props = node.properties
            for prop, checks, is_ref in require_items:
                if prop == TYPE_OF:
                    # Fast path for the common `typeOf: ["present"]` rule
                    # without allocating Value objects per node.
                    if (len(checks) == 1 and isinstance(checks[0], Present)
                            and not is_ref):
                        partial.checked += 1
                        if not any(node.types):
                            partial.add_violation(
                                Sample(node.value_location(None),
                                       f"missing {prop}"))
                        continue
                    raw = [Value.reference(t) for t in node.types]
                else:
                    raw = props.get(prop, [])

                if len(raw) == 1 and raw[0].value != "":
                    values = raw
                elif not raw:
                    values = raw
                else:
                    values = [v for v in raw if v.value != ""]

                partial.checked += 1
                failure = None
                for check in checks:
                    failure = check.failure(prop, values)
                    if failure is not None:
                        break
                if failure is not None:
                    # A missing value points at its empty cell, if any.
                    at = failure.value or (raw[0] if raw else None)
                    partial.add_violation(
                        Sample(node.value_location(at), failure.message))
                if is_ref:
                    for v in values:
                        if v.kind == ValueKind.REFERENCE:
                            partial.add_reference(
                                v.value,
                                Sample(node.value_location(v),
                                       f"{prop} {v.value!r} does not exist"))
        return partial

    def _selects(self, node: Node) -> bool:
        if self._type_when is not None and self._type_when.isdisjoint(
                node.types):
            return False
        for key, wanted in self._prop_when:
            vals = node.properties.get(key)
            if not vals or all(v.value not in wanted for v in vals):
                return False
        return True

    def finalize(self, partial: RulePartial,
                 resolver: ReferenceResolver | None) -> RuleResult:
        """Turns the merged partial over all nodes into the rule's result.

        References that the import itself defines pass. Others are looked up
        with `resolver`; without one, the rule is NOT_VERIFIED (unless it has
        already FAILED).
        """
        violations = partial.violations
        samples = partial.first_samples()
        status, message = None, ""
        external = sorted(set(partial.referenced) - partial.defined)
        if external and resolver is None:
            status = Status.NOT_VERIFIED
            message = (f"{len(external)} referenced DCIDs are not defined in "
                       "the import, and no resolver was given to look them up")
        elif external:
            missing = sorted(resolver.missing(external))
            violations += len(missing)
            samples = sorted(samples + [partial.referenced[d] for d in missing],
                             key=Sample.sort_key)[:MAX_SAMPLES]
        if violations:
            status = Status.FAILED
        return RuleResult(rule_id=self.config.id,
                          description=self.config.description,
                          severity=self.config.severity,
                          status=status or Status.PASSED,
                          checked=partial.checked,
                          violations=violations,
                          message=message,
                          samples=tuple(samples))


def _values(node: Node, prop: str) -> list[Value]:
    """The values of `prop`; for "typeOf", the node's types as references."""
    if prop == TYPE_OF:
        return [Value.reference(t) for t in node.types]
    return node.values(prop)
