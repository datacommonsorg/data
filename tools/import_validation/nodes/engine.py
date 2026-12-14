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
"""The node engine: compile rules once, evaluate lists of nodes, finalize.

    engine = NodeEngine.from_file(catalog_path)    # compile; ConfigError
    result = engine.evaluate(nodes)                # per list of nodes; pure
    merged = merge_results(result_a, result_b)     # across batches / workers
    report = engine.finalize(merged)               # once, at the end
"""

from collections.abc import Sequence

from .config import RuleConfig
from .config import load_rules
from .model import Node
from .results import BatchResult
from .results import ValidationReport
from .rules import ReferenceResolver
from .rules import compile_rule


class NodeEngine:
    """Runs a catalog of node-level rules.

    The engine is picklable, so a caller can compile it once and send it to
    worker processes.
    """

    def __init__(self, rules: Sequence[RuleConfig]) -> None:
        """Compiles the enabled rules. Raises ConfigError on a bad rule."""
        self._rules = [compile_rule(r) for r in rules if r.enabled]

    @classmethod
    def from_file(cls, path: str) -> "NodeEngine":
        return cls(load_rules(path))

    @property
    def rule_ids(self) -> list[str]:
        return [r.config.rule_id for r in self._rules]

    def evaluate(self, nodes: list[Node]) -> BatchResult:
        """Evaluates every rule on `nodes`, validated together as one batch."""
        return BatchResult(
            {rule.config.rule_id: rule.evaluate(nodes) for rule in self._rules})

    def finalize(self,
                 result: BatchResult,
                 resolver: ReferenceResolver | None = None) -> ValidationReport:
        """Returns the report for the merged result of all batches.

        `resolver` looks up references the import doesn't define; rules that
        need it are NOT_VERIFIED without one.
        """
        results = []
        for rule in self._rules:
            partial = result.partials.get(rule.config.rule_id)
            if partial is None:  # No batch was evaluated.
                partial = rule.evaluate([])
            results.append(rule.finalize(partial, resolver))
        return ValidationReport(tuple(results))
