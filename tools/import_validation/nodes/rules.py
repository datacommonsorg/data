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
"""Node-level rule types: the `validator`s a node rule config can name.

Each rule type parses and checks its `params` when it is constructed
(compile), evaluates lists of nodes into a `RulePartial` (pure, no I/O) and
turns the merged partial into a `RuleResult` (finalize). `RULE_TYPES` is the
dispatch table, like `ValidationRunner.validation_dispatch` for the existing
validators.
"""

from abc import ABC
from abc import abstractmethod
from collections.abc import Collection
import re
from typing import Any, Protocol

from .config import ConfigError
from .config import RuleConfig
from .model import Node
from .model import Value
from .model import ValueKind
from .model import is_number
from .results import MAX_SAMPLES
from .results import ReferencePartial
from .results import RulePartial
from .results import RuleResult
from .results import Sample
from .results import Status

TYPE_OF = "typeOf"

# YYYY, YYYY-MM or YYYY-MM-DD, optionally with a time.
_ISO_DATE = re.compile(r"\d{4}(?:-(?:0[1-9]|1[0-2])(?:-(?:0[1-9]|[12]\d|3[01])"
                       r"(?:T\d{2}:\d{2}(?::\d{2})?)?)?)?")


class ReferenceResolver(Protocol):
    """Looks up DCIDs that the import references but doesn't define.

    TODO: a MixerResolver that checks the instance's graph in batched calls.
    """

    def missing(self, dcids: Collection[str]) -> set[str]:
        """Returns the DCIDs in `dcids` that don't exist."""
        ...


class NodeRule(ABC):
    """A compiled rule: a rule config whose params have been checked."""

    def __init__(self, config: RuleConfig) -> None:
        self.config = config

    @abstractmethod
    def evaluate(self, nodes: list[Node]) -> RulePartial:
        """Evaluates the rule on `nodes`. Pure: no I/O, never raises on data."""

    def finalize(self, partial: RulePartial,
                 resolver: ReferenceResolver | None) -> RuleResult:
        """Turns the merged partial over all nodes into the rule's result."""
        del resolver  # Only rules that look things up use it.
        return self._result(partial.checked, partial.violations,
                            partial.first_samples())

    def _result(self,
                checked: int,
                violations: int,
                samples: list[Sample],
                status: Status | None = None,
                message: str = "") -> RuleResult:
        if status is None:
            status = Status.FAILED if violations else Status.PASSED
        return RuleResult(rule_id=self.config.rule_id,
                          validator=self.config.validator,
                          severity=self.config.severity,
                          status=status,
                          checked=checked,
                          violations=violations,
                          message=message,
                          samples=tuple(samples))

    def _params(self, required: set[str], optional: set[str]) -> dict[str, Any]:
        params = self.config.params
        unknown = sorted(set(params) - required - optional)
        missing = sorted(required - set(params))
        if unknown or missing:
            raise ConfigError(f"Rule {self.config.rule_id!r}: unknown params "
                              f"{unknown}, missing params {missing}")
        return params

    def _string_list(self, name: str, value: Any) -> list[str]:
        if isinstance(value, str):
            value = [value]
        if (not isinstance(value, list) or not value or
                not all(isinstance(v, str) and v for v in value)):
            raise ConfigError(f"Rule {self.config.rule_id!r}: {name!r} must "
                              f"be a non-empty list of strings, got {value!r}")
        return value


class PropertyCheck(NodeRule):
    """PROPERTY_CHECK: applies one check to some properties of some nodes.

    Params:
      when: Selects the nodes the rule applies to; {} for all. Each key is a
        property (or "typeOf") and each value a value or list of values that
        the node must have. Keys are ANDed, list items ORed.
      properties: The properties to check.
      check: "present" (the node has a non-empty value), "iso_date" or
        "number" (every value has that format; absent values aren't checked,
        use "present" for that).
    """
    CHECKS = ("present", "iso_date", "number")

    def __init__(self, config: RuleConfig) -> None:
        super().__init__(config)
        params = self._params({"properties", "check"}, {"when"})
        self.properties = self._string_list("properties", params["properties"])
        self.check = params["check"]
        if self.check not in self.CHECKS:
            raise ConfigError(f"Rule {config.rule_id!r}: check must be one of "
                              f"{list(self.CHECKS)}, got {self.check!r}")
        when = params.get("when", {})
        if not isinstance(when, dict):
            raise ConfigError(f"Rule {config.rule_id!r}: 'when' must be an "
                              f"object, got {when!r}")
        self.when = {
            prop: frozenset(self._string_list(f"when.{prop}", values))
            for prop, values in when.items()
        }

    def evaluate(self, nodes: list[Node]) -> RulePartial:
        partial = RulePartial()
        for node in nodes:
            if not self._selects(node):
                continue
            for prop in self.properties:
                raw = node.values(prop)
                values = [v for v in raw if v.value != ""]
                if self.check == "present":
                    partial.checked += 1
                    if not values:  # Point at the empty cell, if any.
                        location = node.value_location(raw[0] if raw else None)
                        partial.add_violation(
                            Sample(location, f"missing {prop}"))
                    continue
                for value in values:
                    partial.checked += 1
                    error = self._format_error(prop, value)
                    if error:
                        partial.add_violation(
                            Sample(node.value_location(value), error))
        return partial

    def _selects(self, node: Node) -> bool:
        for prop, wanted in self.when.items():
            have = (node.types if prop == TYPE_OF else
                    [v.value for v in node.values(prop)])
            if wanted.isdisjoint(have):
                return False
        return True

    def _format_error(self, prop: str, value: Value) -> str | None:
        if self.check == "iso_date":
            if value.kind == ValueKind.REFERENCE or not _ISO_DATE.fullmatch(
                    value.value):
                return f"{prop} {value.value!r} is not an ISO-8601 date"
        elif self.check == "number":
            if value.kind == ValueKind.REFERENCE or not is_number(value.value):
                return f"{prop} {value.value!r} is not a number"
        return None


class ReferenceExists(NodeRule):
    """REFERENCE_EXISTS: referenced DCIDs must exist.

    Each batch records the DCIDs its nodes define and the DCIDs that the
    given properties reference ("typeOf" checks the node types). At finalize,
    references to nodes defined in the same run pass. The rest need a
    `ReferenceResolver`; without one the rule is NOT_VERIFIED.

    Params:
      properties: The properties whose REFERENCE values are checked.
    """

    def __init__(self, config: RuleConfig) -> None:
        super().__init__(config)
        params = self._params({"properties"}, set())
        self.properties = self._string_list("properties", params["properties"])

    def evaluate(self, nodes: list[Node]) -> ReferencePartial:
        partial = ReferencePartial()
        for node in nodes:
            if node.dcid:
                partial.defined.add(node.dcid)
            for prop in self.properties:
                for value in self._references(node, prop):
                    partial.add_reference(
                        value.value,
                        Sample(node.value_location(value),
                               f"{prop} {value.value!r} does not exist"))
        return partial

    def _references(self, node: Node, prop: str) -> list[Value]:
        if prop == TYPE_OF:
            return [Value.reference(t) for t in node.types]
        return [v for v in node.values(prop) if v.kind == ValueKind.REFERENCE]

    def finalize(self, partial: RulePartial,
                 resolver: ReferenceResolver | None) -> RuleResult:
        assert isinstance(partial, ReferencePartial)
        external = sorted(set(partial.referenced) - partial.defined)
        if not external:
            return self._result(partial.checked, 0, [])
        if resolver is None:
            return self._result(
                partial.checked,
                0, [],
                status=Status.NOT_VERIFIED,
                message=f"{len(external)} referenced DCIDs are not defined "
                "in the import, and no resolver was given to look them up")
        missing = sorted(resolver.missing(external))
        samples = sorted((partial.referenced[d] for d in missing),
                         key=Sample.sort_key)
        return self._result(partial.checked, len(missing),
                            samples[:MAX_SAMPLES])


# The node-level validators, by the name a rule config uses.
RULE_TYPES: dict[str, type[NodeRule]] = {
    "PROPERTY_CHECK": PropertyCheck,
    "REFERENCE_EXISTS": ReferenceExists,
}


def compile_rule(config: RuleConfig) -> NodeRule:
    """Returns the rule for `config`, or raises ConfigError."""
    rule_type = RULE_TYPES.get(config.validator)
    if rule_type is None:
        raise ConfigError(
            f"Rule {config.rule_id!r}: unknown node validator "
            f"{config.validator!r}; expected one of {sorted(RULE_TYPES)}")
    return rule_type(config)
