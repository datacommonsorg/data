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
"""The JSON rule language: rule files and rules.

A rule file is {"schema_version": "1.0", "rules": [rule, ...]}. A rule is:

    {
      "id": "dc.obs.value",
      "description": "Every observation has one numeric value.",
      "severity": "ERROR",
      "when": {"typeOf": "StatVarObservation"},
      "require": {"value": ["present", "single_value", "number"]}
    }

`when` selects the nodes the rule applies to, and `require` lists, per
property, the checks every selected node must pass. See README.md for the
checks; they are parsed and compiled in rules.py.
"""

from dataclasses import dataclass
from dataclasses import field
from enum import Enum
import json
from typing import Any


class ConfigError(ValueError):
    """A rule is invalid. Raised before any data is read."""


class Severity(str, Enum):
    ERROR = "ERROR"  # Blocks ingestion if the rule fails.
    WARNING = "WARNING"  # Reported only.


_RULE_KEYS = frozenset(
    {"id", "description", "severity", "when", "require", "enabled"})


@dataclass(frozen=True)
class RuleConfig:
    """One rule, as written in a rule file.

    `when` maps a property (or "typeOf") to a value or list of values; a node
    is selected if, for every key, it has one of the values. {} selects every
    node. `require` maps each property to its check specs, e.g. "present" or
    {"one_of": [...]}.
    """
    id: str
    require: dict[str, list[Any]]
    description: str = ""
    severity: Severity = Severity.ERROR
    when: dict[str, Any] = field(default_factory=dict)
    enabled: bool = True

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "RuleConfig":
        if not isinstance(raw, dict):
            raise ConfigError(f"A rule must be an object, got {raw!r}")
        rule_id = raw.get("id")
        if not isinstance(rule_id, str) or not rule_id:
            raise ConfigError(f"Rule {raw!r} needs a non-empty 'id'")
        unknown = sorted(set(raw) - _RULE_KEYS)
        if unknown:
            raise ConfigError(f"Rule {rule_id!r} has unknown keys: {unknown}")
        try:
            severity = Severity(raw.get("severity", Severity.ERROR))
        except ValueError:
            raise ConfigError(f"Rule {rule_id!r} has an invalid severity: "
                              f"{raw['severity']!r}") from None
        when = raw.get("when", {})
        if not isinstance(when, dict):
            raise ConfigError(f"Rule {rule_id!r}: 'when' must be an object")
        require = raw.get("require")
        if not isinstance(require, dict) or not require:
            raise ConfigError(
                f"Rule {rule_id!r}: 'require' must be a non-empty object")
        return cls(id=rule_id,
                   require={
                       prop: checks if isinstance(checks, list) else [checks]
                       for prop, checks in require.items()
                   },
                   description=raw.get("description", ""),
                   severity=severity,
                   when=dict(when),
                   enabled=bool(raw.get("enabled", True)))


def load_rules(path: str) -> list[RuleConfig]:
    """Reads a rule file."""
    with open(path, encoding="utf-8") as f:
        return parse_rules(json.load(f))


def parse_rules(rule_file: dict[str, Any]) -> list[RuleConfig]:
    """Parses the rules of a rule file and checks that IDs are unique."""
    rules = [RuleConfig.from_dict(r) for r in rule_file.get("rules", [])]
    seen = set()
    for rule in rules:
        if rule.id in seen:
            raise ConfigError(f"Duplicate rule id: {rule.id!r}")
        seen.add(rule.id)
    return rules
