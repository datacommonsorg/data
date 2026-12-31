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
"""The node engine: compile rules once, evaluate lists of nodes or columns, finalize.

    engine = NodeEngine.from_json(rules_path)      # compile; ConfigError
    result = engine.evaluate(nodes)                # per list of nodes; pure
    result = engine.evaluate_columns(...)          # columnar fast-path; pure
    merged = merge_results(result_a, result_b)     # across batches / workers
    report = engine.finalize(merged)               # once, at the end
"""

from collections.abc import Mapping, Sequence
from typing import Any

from .columnar import evaluate_rule_columns
from .config import RuleConfig
from .config import load_rules
from .config import parse_rules
from .model import Node
from .model import ValueKind
from .results import BatchResult
from .results import RulePartial
from .results import ValidationReport
from .rules import ReferenceResolver
from .rules import Rule


class NodeEngine:
    """Runs a set of node-level rules.

    The engine is picklable, so a caller can compile it once and send it to
    worker processes.
    """

    def __init__(self, rules: Sequence[RuleConfig]) -> None:
        """Compiles the enabled rules. Raises ConfigError on a bad rule."""
        self._rules = [Rule(r) for r in rules if r.enabled]
        self._rules_by_type: dict[str, list[Rule]] = {}
        self._untyped_rules: list[Rule] = []
        self._ref_rules: list[Rule] = []
        for rule in self._rules:
            if rule._ref_props:
                self._ref_rules.append(rule)
            if rule._type_when is None:
                self._untyped_rules.append(rule)
            else:
                for node_type in rule._type_when:
                    self._rules_by_type.setdefault(node_type, []).append(rule)

    @classmethod
    def from_json(cls, rules: str | dict[str, Any]) -> "NodeEngine":
        """Compiles a rule file, given as a path or as its parsed JSON."""
        return cls(
            load_rules(rules) if isinstance(rules, str) else parse_rules(rules))

    @property
    def rule_ids(self) -> list[str]:
        return [r.config.id for r in self._rules]

    def _active_rules_for_type(self, type_of: str,
                               has_dcids: bool) -> list[Rule]:
        """Returns rules that may match `type_of` or need `dcids`."""
        active: list[Rule] = list(self._untyped_rules)
        seen = {r.config.id for r in active}
        if type_of:
            for rule in self._rules_by_type.get(type_of, ()):
                if rule.config.id not in seen:
                    active.append(rule)
                    seen.add(rule.config.id)
        if has_dcids:
            for rule in self._ref_rules:
                if rule.config.id not in seen:
                    active.append(rule)
                    seen.add(rule.config.id)
        return active

    def evaluate(self, nodes: list[Node]) -> BatchResult:
        """Evaluates every rule on `nodes`, validated together as one batch."""
        if not nodes:
            return BatchResult(
                {rule.config.id: RulePartial() for rule in self._rules})

        # Pre-filter by types present in this batch so non-matching typed rules
        # don't iterate over the entire node list.
        present_types: set[str] = set()
        for node in nodes:
            present_types.update(node.types)

        partials: dict[str, RulePartial] = {}
        for rule in self._rules:
            if (rule._type_when is not None and not rule._ref_props and
                    rule._type_when.isdisjoint(present_types)):
                partials[rule.config.id] = RulePartial()
            else:
                partials[rule.config.id] = rule.evaluate(nodes)
        return BatchResult(partials)

    def evaluate_columns(
        self,
        type_of: str,
        columns: Mapping[str, Sequence[Any]],
        *,
        num_rows: int | None = None,
        value_kinds: Mapping[str, ValueKind] | None = None,
        file: str = "",
        row_offset: int = 2,
        rows: Sequence[int] | None = None,
        column_names: Mapping[str, str | None] | None = None,
        dcids: Sequence[str] | None = None,
    ) -> BatchResult:
        """Evaluates every rule over columnar data of a single node type.

        Produces the exact same `BatchResult` (counts, samples, locations,
        references) as converting each row to a `Node` and calling `evaluate`,
        without allocating per-row `Node`/`Value`/`SourceLocation` objects on
        the happy path.

        Args:
            type_of: The `typeOf` value shared by every row (or "" if untyped).
            columns: Mapping from property name to a column sequence (e.g.
                NumPy array, pandas Series, or Python list) of equal length.
            num_rows: Row count; inferred from `rows`, `columns`, or `dcids`
                when omitted.
            value_kinds: Mapping from property name to its `ValueKind`
                (defaults to `ValueKind.TEXT` for unlisted properties).
            file: Input file path, for sample locations.
            row_offset: Spreadsheet row of index 0 when `rows` is None
                (default 2, i.e. row 1 is the header).
            rows: Optional per-row spreadsheet row numbers (e.g. when rows were
                dropped before validation); overrides `row_offset`.
            column_names: Optional mapping from property name to physical input
                column name, for sample locations.
            dcids: Optional per-row node DCIDs, used by `ref_exists` rules.
        """
        if num_rows is None:
            if rows is not None:
                num_rows = len(rows)
            elif columns:
                num_rows = len(next(iter(columns.values())))
            elif dcids is not None:
                num_rows = len(dcids)
            else:
                num_rows = 0

        if num_rows == 0:
            return BatchResult(
                {rule.config.id: RulePartial() for rule in self._rules})

        for prop, col in columns.items():
            if len(col) != num_rows:
                raise ValueError(
                    f"Column {prop!r} has length {len(col)}, expected {num_rows}"
                )
        if rows is not None and len(rows) != num_rows:
            raise ValueError(
                f"rows has length {len(rows)}, expected {num_rows}")
        if dcids is not None and len(dcids) != num_rows:
            raise ValueError(
                f"dcids has length {len(dcids)}, expected {num_rows}")

        kinds = value_kinds or {}
        col_names = column_names or {}
        active_ids = {
            r.config.id
            for r in self._active_rules_for_type(type_of, dcids is not None)
        }

        partials: dict[str, RulePartial] = {}
        for rule in self._rules:
            if rule.config.id not in active_ids:
                partials[rule.config.id] = RulePartial()
            else:
                partials[rule.config.id] = evaluate_rule_columns(
                    rule=rule,
                    type_of=type_of,
                    columns=columns,
                    n=num_rows,
                    value_kinds=kinds,
                    file=file,
                    row_offset=row_offset,
                    rows=rows,
                    column_names=col_names,
                    dcids=dcids,
                )
        return BatchResult(partials)

    def finalize(self,
                 result: BatchResult,
                 resolver: ReferenceResolver | None = None) -> ValidationReport:
        """Returns the report for the merged result of all batches.

        `resolver` looks up references the import doesn't define; rules with
        `ref_exists` checks that need it are NOT_VERIFIED without one.
        """
        results = []
        for rule in self._rules:
            partial = result.partials.get(rule.config.id)
            if partial is None:  # No batch was evaluated.
                partial = rule.evaluate([])
            results.append(rule.finalize(partial, resolver))
        return ValidationReport(tuple(results))
