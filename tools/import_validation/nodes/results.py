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
"""Results: per-batch partials, how they merge, and the final report.

`NodeEngine.evaluate` returns a `BatchResult` per list of nodes: one
`RulePartial` per rule. Batch results from any number of batches, files and
worker processes are combined with `merge_results`, then finalized once into
a `ValidationReport`.

Merging is order-independent: samples are kept sorted by location and capped,
so the merged result doesn't depend on how the nodes were split into batches.
Partials are small (counts plus at most MAX_SAMPLES samples, plus sets of
DCIDs for `ref_exists` checks) and picklable, so they can cross processes.
"""

from dataclasses import dataclass
from dataclasses import field
from dataclasses import replace
from enum import Enum
import json
from typing import Any

from .config import Severity
from .model import SourceLocation

# Samples kept per rule.
MAX_SAMPLES = 20

SCHEMA_VERSION = "2.0"


@dataclass(frozen=True)
class Sample:
    """One example violation and where it is."""
    location: SourceLocation
    message: str

    def sort_key(self) -> tuple:
        loc = self.location
        row = -1 if loc.row is None else loc.row
        return (loc.file, row, loc.column or "", self.message)

    def to_dict(self) -> dict[str, Any]:
        loc = self.location
        return {
            "location": {
                "file": loc.file,
                "row": loc.row,
                "column": loc.column
            },
            "message": self.message,
        }


def _shift_sample(sample: Sample, file: str, offset: int) -> Sample:
    loc = sample.location
    if loc.file != file or loc.row is None:
        return sample
    return Sample(SourceLocation(loc.file, loc.row + offset, loc.column),
                  sample.message)


def _first_samples(samples: list[Sample]) -> list[Sample]:
    """Returns the MAX_SAMPLES samples that come first by location."""
    return sorted(samples, key=Sample.sort_key)[:MAX_SAMPLES]


@dataclass
class RulePartial:
    """A rule's result over some of the nodes, before finalize.

    `checked` counts the (node, property) pairs the rule applied to, and
    `violations` how many of them failed a check.

    Rules with a `ref_exists` check also record the DCIDs they saw
    referenced (each with its first sample, reported if the DCID turns out
    not to exist) and the DCIDs the nodes define. These grow with the number
    of distinct DCIDs, not with the number of nodes.
    """
    checked: int = 0
    violations: int = 0
    samples: list[Sample] = field(default_factory=list)
    referenced: dict[str, Sample] = field(default_factory=dict)
    defined: set[str] = field(default_factory=set)

    def add_violation(self, sample: Sample) -> None:
        self.violations += 1
        self.samples.append(sample)
        if len(self.samples) > 2 * MAX_SAMPLES:  # Keep memory bounded.
            self.samples = _first_samples(self.samples)

    def add_reference(self, dcid: str, sample: Sample) -> None:
        _keep_first(self.referenced, dcid, sample)

    def first_samples(self) -> list[Sample]:
        """Returns the samples to report: the first MAX_SAMPLES by location."""
        return _first_samples(self.samples)

    def shift_rows(self, file: str, offset: int) -> "RulePartial":
        """Returns a copy with the rows of `file` moved down by `offset`."""
        return replace(
            self,
            samples=[_shift_sample(s, file, offset) for s in self.samples],
            referenced={
                dcid: _shift_sample(s, file, offset)
                for dcid, s in self.referenced.items()
            })

    def merge(self, other: "RulePartial") -> "RulePartial":
        """Returns the partial over the nodes of both `self` and `other`."""
        referenced = dict(self.referenced)
        for dcid, sample in other.referenced.items():
            _keep_first(referenced, dcid, sample)
        return RulePartial(checked=self.checked + other.checked,
                           violations=self.violations + other.violations,
                           samples=_first_samples(self.samples + other.samples),
                           referenced=referenced,
                           defined=self.defined | other.defined)

    def merge_in_place(self, other: "RulePartial") -> None:
        """Folds `other` into `self` in place."""
        self.checked += other.checked
        self.violations += other.violations
        if other.samples:
            self.samples = _first_samples(self.samples + other.samples)
        if other.referenced:
            for dcid, sample in other.referenced.items():
                _keep_first(self.referenced, dcid, sample)
        if other.defined:
            self.defined.update(other.defined)


def _keep_first(samples: dict[str, Sample], dcid: str, sample: Sample) -> None:
    """Keeps, for `dcid`, whichever sample comes first by location."""
    known = samples.get(dcid)
    if known is None or sample.sort_key() < known.sort_key():
        samples[dcid] = sample


@dataclass
class BatchResult:
    """The partials of every rule, keyed by rule ID."""
    partials: dict[str, RulePartial] = field(default_factory=dict)

    def merge(self, other: "BatchResult") -> "BatchResult":
        partials = dict(self.partials)
        for rule_id, partial in other.partials.items():
            mine = partials.get(rule_id)
            partials[rule_id] = partial if mine is None else mine.merge(partial)
        return BatchResult(partials)

    def merge_in_place(self, other: "BatchResult") -> None:
        """Folds `other` into `self` in place."""
        for rule_id, partial in other.partials.items():
            mine = self.partials.get(rule_id)
            if mine is None:
                self.partials[rule_id] = partial
            else:
                mine.merge_in_place(partial)

    def shift_rows(self, file: str, offset: int) -> "BatchResult":
        """Returns a copy with the sample rows of `file` moved down by `offset`.

        For callers that read a file in parts, each numbering its rows from
        the start of the part: shift each part's result by the number of rows
        before it, then merge.
        """
        return BatchResult({
            rule_id: partial.shift_rows(file, offset)
            for rule_id, partial in self.partials.items()
        })


def merge_results(*results: BatchResult) -> BatchResult:
    """Combines batch results from any number of batches or workers."""
    merged = BatchResult()
    for result in results:
        merged = merged.merge(result)
    return merged


class Status(str, Enum):
    PASSED = "PASSED"
    FAILED = "FAILED"
    # The check couldn't run, e.g. references that need a lookup without a
    # resolver. Blocks ingestion like FAILED for ERROR rules.
    NOT_VERIFIED = "NOT_VERIFIED"


@dataclass(frozen=True)
class RuleResult:
    """The final result of one rule."""
    rule_id: str
    description: str
    severity: Severity
    status: Status
    checked: int = 0
    violations: int = 0
    message: str = ""
    samples: tuple[Sample, ...] = ()

    @property
    def blocking(self) -> bool:
        return self.severity == Severity.ERROR and self.status != Status.PASSED

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "description": self.description,
            "severity": self.severity.value,
            "status": self.status.value,
            "checked": self.checked,
            "violations": self.violations,
            "message": self.message,
            "samples": [s.to_dict() for s in self.samples],
        }


@dataclass(frozen=True)
class ValidationReport:
    """The results of every rule, in catalog order."""
    results: tuple[RuleResult, ...]
    schema_version: str = SCHEMA_VERSION

    @property
    def blocking(self) -> list[RuleResult]:
        """The ERROR rules that didn't pass."""
        return [r for r in self.results if r.blocking]

    @property
    def passed(self) -> bool:
        """True unless an ERROR rule didn't pass. WARNINGs never block."""
        return not self.blocking

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "passed": self.passed,
            "results": [r.to_dict() for r in self.results],
        }

    def to_json(self, indent: int | None = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent)
