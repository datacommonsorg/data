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
"""Rule configs for node-level rules.

Rules use the same shape as the existing `validation_config.json` rules
(`rule_id`, `validator`, `params`, `description`, `enabled`), plus a
`severity`: ERROR rules block ingestion, WARNING rules are only reported.
"""

from dataclasses import dataclass
from dataclasses import field
from enum import Enum
import json
from typing import Any


class ConfigError(ValueError):
    """A rule config is invalid. Raised before any data is read."""


class Severity(str, Enum):
    ERROR = "ERROR"
    WARNING = "WARNING"


_RULE_KEYS = frozenset(
    {"rule_id", "validator", "params", "severity", "description", "enabled"})


@dataclass(frozen=True)
class RuleConfig:
    """One rule of a catalog."""
    rule_id: str
    validator: str
    params: dict[str, Any] = field(default_factory=dict)
    severity: Severity = Severity.ERROR
    description: str = ""
    enabled: bool = True

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "RuleConfig":
        unknown = sorted(set(raw) - _RULE_KEYS)
        if unknown:
            raise ConfigError(
                f"Rule {raw.get('rule_id')!r} has unknown keys: {unknown}")
        for key in ("rule_id", "validator"):
            if not isinstance(raw.get(key), str) or not raw[key]:
                raise ConfigError(f"Rule {raw!r} needs a non-empty {key!r}")
        try:
            severity = Severity(raw.get("severity", Severity.ERROR))
        except ValueError:
            raise ConfigError(f"Rule {raw['rule_id']!r} has an invalid "
                              f"severity: {raw['severity']!r}") from None
        return cls(rule_id=raw["rule_id"],
                   validator=raw["validator"],
                   params=dict(raw.get("params", {})),
                   severity=severity,
                   description=raw.get("description", ""),
                   enabled=bool(raw.get("enabled", True)))


def load_rules(path: str) -> list[RuleConfig]:
    """Reads a catalog file: {"schema_version": ..., "rules": [...]}."""
    with open(path, encoding="utf-8") as f:
        return parse_rules(json.load(f))


def parse_rules(catalog: dict[str, Any]) -> list[RuleConfig]:
    """Parses a catalog's rules and checks that rule IDs are unique."""
    rules = [RuleConfig.from_dict(r) for r in catalog.get("rules", [])]
    seen = set()
    for rule in rules:
        if rule.rule_id in seen:
            raise ConfigError(f"Duplicate rule_id: {rule.rule_id!r}")
        seen.add(rule.rule_id)
    return rules
