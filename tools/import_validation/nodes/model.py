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
"""The node model that node-level rules are written against.

A `Node` is one entity of the graph, as an import produces it: a DCID, its
types and its property values. It is the equivalent of one entry in
dc-import's McfGraph. Callers convert whatever they hold (CSV rows, triples,
MCF) into `Node`s and pass them to the engine in lists.
"""

from dataclasses import dataclass
from dataclasses import field
from enum import Enum
import math


class ValueKind(str, Enum):
    """Whether a property value points at another node or is a literal."""
    REFERENCE = "REFERENCE"  # The DCID of another node.
    TEXT = "TEXT"
    NUMBER = "NUMBER"


@dataclass(frozen=True, order=True)
class SourceLocation:
    """Where a node or value came from, for error samples.

    `row` is the spreadsheet row (the header is row 1), or None when the
    input has no rows (e.g. MCF). `column` is the input column, if any.
    """
    file: str
    row: int | None = None
    column: str | None = None


@dataclass(frozen=True)
class Value:
    """One property value of a node.

    `column` is the input column the value was read from, if any. An empty
    `value` counts as missing; callers may keep empty cells as empty values so
    that a missing value can be reported with its column.
    """
    value: str
    kind: ValueKind
    column: str | None = None

    @classmethod
    def reference(cls, dcid: str, column: str | None = None) -> "Value":
        return cls(dcid, ValueKind.REFERENCE, column)

    @classmethod
    def text(cls, value: str, column: str | None = None) -> "Value":
        return cls(value, ValueKind.TEXT, column)

    @classmethod
    def literal(cls, value: str, column: str | None = None) -> "Value":
        """Returns a NUMBER value if `value` parses as a number, else TEXT."""
        kind = ValueKind.NUMBER if is_number(value) else ValueKind.TEXT
        return cls(value, kind, column)


@dataclass(frozen=True)
class Node:
    """A node of the graph: its DCID, types and property values.

    `types` are the node's `typeOf` values; they are not repeated in
    `properties`. `location` is where the node was defined (the file, and the
    row for row-based inputs).
    """
    dcid: str
    types: tuple[str, ...]
    properties: dict[str, list[Value]] = field(default_factory=dict)
    location: SourceLocation = SourceLocation(file="")

    def values(self, prop: str) -> list[Value]:
        """Returns the values of `prop`, or [] if the node doesn't have it."""
        return self.properties.get(prop, [])

    def value_location(self, value: Value | None = None) -> SourceLocation:
        """Returns the location of `value` (or of the node, if None)."""
        column = value.column if value is not None else None
        return SourceLocation(self.location.file, self.location.row, column)


def is_number(value: str) -> bool:
    """Returns whether `value` is a finite number, e.g. "42", "-1.5e3"."""
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False
