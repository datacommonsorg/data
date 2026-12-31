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
"""Vectorized columnar fast-path for `NodeEngine.evaluate_columns`.

Evaluates compiled `Rule` objects directly over columnar arrays (NumPy arrays,
pandas Series, or Python sequences) without allocating per-row `Node`, `Value`,
or `SourceLocation` objects on the happy path. Produces the exact same
`RulePartial` (counts, samples, locations, references) as `Rule.evaluate`.

NumPy is optional: when installed and columns are NumPy/pandas arrays, numeric
and empty/null checks run in C; otherwise pure-Python unique-value and sequence
fast-paths are used. Any rule or column that cannot be vectorized (e.g. custom
non-`typeOf` `when` clauses or multi-valued list cells) falls back cleanly to
per-row `Rule.evaluate`.
"""

from collections.abc import Mapping, Sequence
import heapq
import math
from typing import Any

from .model import Node
from .model import SourceLocation
from .model import Value
from .model import ValueKind
from .model import is_number
from .results import MAX_SAMPLES
from .results import RulePartial
from .results import Sample
from .results import _first_samples
from .rules import _ISO_DATE
from .rules import _URL
from .rules import TYPE_OF
from .rules import Check
from .rules import IsNumber
from .rules import IsoDate
from .rules import IsReference
from .rules import IsUrl
from .rules import OneOf
from .rules import Present
from .rules import RefExists
from .rules import Regex
from .rules import Rule
from .rules import SingleValue

try:
    import numpy as np
except ImportError:  # pragma: no cover
    np = None


def _as_numpy(col: Sequence[Any]) -> Any:
    """Returns a 1D numpy ndarray view if `col` is a numpy/pandas array, else None."""
    if np is None:
        return None
    if isinstance(col, np.ndarray):
        return col
    to_numpy = getattr(col, "to_numpy", None)
    if callable(to_numpy):
        return to_numpy(copy=False)
    return None


def _as_list(col: Sequence[Any], arr: Any) -> list[Any] | Sequence[Any]:
    """Returns a fast Python list (via C `.tolist()` for arrays/Series)."""
    if arr is not None:
        return arr.tolist()
    if isinstance(col, list):
        return col
    return list(col)


def _to_str(v: Any) -> str:
    """Normalizes a scalar cell to a string (None / NaN -> '')."""
    if isinstance(v, str):
        return v
    if v is None:
        return ""
    if isinstance(v, float) and math.isnan(v):
        return ""
    try:
        if v != v:  # e.g. numpy float32/float64 NaN
            return ""
    except TypeError:  # e.g. pandas.NA
        return ""
    return str(v)


def _is_nan(v: Any) -> bool:
    if isinstance(v, float):
        return math.isnan(v)
    if v is None or isinstance(v, str):
        return False
    try:
        return bool(v != v)
    except TypeError:
        return True  # e.g. pandas.NA


def _row_number(idx: int, rows: Sequence[int] | None, row_offset: int) -> int:
    return int(rows[idx]) if rows is not None else row_offset + idx


def _pick_first_indices(indices: Sequence[int], rows: Sequence[int] | None,
                        limit: int) -> list[int]:
    """Returns up to `limit` indices with the smallest row numbers."""
    if len(indices) <= limit:
        return [int(i) for i in indices]
    if rows is None:
        return [int(indices[k]) for k in range(limit)]
    return [
        int(i)
        for i in heapq.nsmallest(limit, indices, key=lambda idx: int(rows[idx]))
    ]


def _record_violations(partial: RulePartial, count: int,
                       new_samples: list[Sample]) -> None:
    """Adds `count` violations and merges `new_samples` keeping MAX_SAMPLES."""
    partial.violations += count
    if new_samples:
        partial.samples = _first_samples(partial.samples + new_samples)


def _scalar_failure(raw_v: Any, prop: str, kind: ValueKind,
                    checks: tuple[Check, ...]) -> str | None:
    """Evaluates `checks` in order on one scalar cell; returns message or None."""
    s = _to_str(raw_v)
    if s == "":
        for check in checks:
            if isinstance(check, Present):
                return f"missing {prop}"
        return None
    for check in checks:
        if isinstance(check, (Present, SingleValue, RefExists)):
            continue
        if isinstance(check, IsReference):
            if kind != ValueKind.REFERENCE:
                return f"{prop} {s!r} {check.problem}"
        elif isinstance(check, IsNumber):
            if kind == ValueKind.REFERENCE or not is_number(s):
                return f"{prop} {s!r} {check.problem}"
        elif isinstance(check, IsoDate):
            if kind == ValueKind.REFERENCE or _ISO_DATE.fullmatch(s) is None:
                return f"{prop} {s!r} {check.problem}"
        elif isinstance(check, IsUrl):
            if _URL.fullmatch(s) is None:
                return f"{prop} {s!r} {check.problem}"
        elif isinstance(check, OneOf):
            if s not in check.allowed:
                return f"{prop} {s!r} {check.problem}"
        elif isinstance(check, Regex):
            if check.pattern.fullmatch(s) is None:
                return f"{prop} {s!r} {check.problem}"
        else:
            failure = check.failure(prop, [Value(s, kind)])
            if failure is not None:
                return failure.message
    return None


def _cell_to_values(raw_v: Any, kind: ValueKind,
                    column: str | None) -> list[Value]:
    if isinstance(raw_v, list):
        return [Value(_to_str(item), kind, column) for item in raw_v]
    return [Value(_to_str(raw_v), kind, column)]


def _evaluate_rule_per_row(
    rule: Rule,
    type_of: str,
    columns: Mapping[str, Sequence[Any]],
    n: int,
    value_kinds: Mapping[str, ValueKind],
    file: str,
    row_offset: int,
    rows: Sequence[int] | None,
    column_names: Mapping[str, str | None],
    dcids: Sequence[str] | None,
) -> RulePartial:
    """Per-row fallback using `Rule.evaluate` for custom `when` or list cells."""
    types = (type_of,) if type_of else ()
    # Only materialize columns that this rule references in `when` or `require`.
    needed = (set(rule.when) | set(rule.require)) - {TYPE_OF}
    col_specs = [(prop, columns[prop], value_kinds.get(prop, ValueKind.TEXT),
                  column_names.get(prop)) for prop in needed if prop in columns]
    nodes: list[Node] = []
    for i in range(n):
        props = {
            prop: _cell_to_values(col[i], kind, col_name)
            for prop, col, kind, col_name in col_specs
        }
        dcid = _to_str(dcids[i]) if dcids is not None else ""
        nodes.append(
            Node(dcid=dcid,
                 types=types,
                 properties=props,
                 location=SourceLocation(file, _row_number(i, rows,
                                                           row_offset))))
    return rule.evaluate(nodes)


def _evaluate_property_per_row(
    partial: RulePartial,
    prop: str,
    checks: tuple[Check, ...],
    is_ref: bool,
    col: Sequence[Any],
    n: int,
    kind: ValueKind,
    file: str,
    col_name: str | None,
    row_offset: int,
    rows: Sequence[int] | None,
) -> None:
    """Per-row fallback for a single property containing multi-valued list cells."""
    for i in range(n):
        raw = _cell_to_values(col[i], kind, col_name)
        values = [v for v in raw if v.value != ""]
        failure = None
        for check in checks:
            failure = check.failure(prop, values)
            if failure is not None:
                break
        if failure is not None:
            at = failure.value or (raw[0] if raw else None)
            loc = SourceLocation(file, _row_number(i, rows, row_offset),
                                 at.column if at is not None else None)
            partial.add_violation(Sample(loc, failure.message))
        if is_ref:
            row_num = _row_number(i, rows, row_offset)
            for v in values:
                if v.kind == ValueKind.REFERENCE:
                    partial.add_reference(
                        v.value,
                        Sample(SourceLocation(file, row_num, v.column),
                               f"{prop} {v.value!r} does not exist"))


def _record_references(
    partial: RulePartial,
    prop: str,
    col_list: Sequence[Any],
    file: str,
    col_name: str | None,
    row_offset: int,
    rows: Sequence[int] | None,
) -> None:
    """Records distinct non-empty referenced DCIDs with their first sample."""
    referenced = partial.referenced
    if rows is None:
        for i, raw_v in enumerate(col_list):
            s = _to_str(raw_v)
            if s and s not in referenced:
                referenced[s] = Sample(
                    SourceLocation(file, row_offset + i, col_name),
                    f"{prop} {s!r} does not exist")
    else:
        for i, raw_v in enumerate(col_list):
            s = _to_str(raw_v)
            if s:
                partial.add_reference(
                    s,
                    Sample(SourceLocation(file, int(rows[i]), col_name),
                           f"{prop} {s!r} does not exist"))


def _evaluate_column_property(
    partial: RulePartial,
    prop: str,
    checks: tuple[Check, ...],
    is_ref: bool,
    col: Sequence[Any],
    n: int,
    kind: ValueKind,
    file: str,
    col_name: str | None,
    row_offset: int,
    rows: Sequence[int] | None,
) -> None:
    """Evaluates `checks` on one column `col` of length `n`, updating `partial`."""
    partial.checked += n

    arr = _as_numpy(col)
    has_present = any(isinstance(c, Present) for c in checks)
    has_single_value = any(isinstance(c, SingleValue) for c in checks)
    effective = tuple(
        c for c in checks if not isinstance(c, (SingleValue, RefExists)) and
        not (isinstance(c, IsReference) and kind == ValueKind.REFERENCE))

    # Fast path 1: no checks can fail on a single-valued column (e.g.
    # `unit: ["single_value", "reference"]` with ValueKind.REFERENCE).
    if not effective:
        if has_single_value and (arr is None or
                                 arr.dtype.kind not in ("U", "S", "i", "u",
                                                        "f")):
            col_list = _as_list(col, arr)
            if any(col_list):
                try:
                    set(col_list)
                except TypeError:
                    # Contains an unhashable cell (e.g. a multi-valued list).
                    _evaluate_property_per_row(partial, prop, checks, is_ref,
                                               col, n, kind, file, col_name,
                                               row_offset, rows)
                    return
        if is_ref and kind == ValueKind.REFERENCE:
            _record_references(partial, prop, _as_list(col, arr), file,
                               col_name, row_offset, rows)
        return

    # Fast path 2: optional column (no `present`) that is all empty strings.
    if not has_present:
        if arr is not None and arr.dtype.kind in ("U", "S", "O"):
            if bool((arr == "").all()):
                return
        elif arr is None:
            col_list = _as_list(col, None)
            if all(v == "" for v in col_list):
                return

    # Fast path 3: `number` check (optionally with `present`) via NumPy C float64.
    non_present = tuple(c for c in effective if not isinstance(c, Present))
    if (len(non_present) == 1 and isinstance(non_present[0], IsNumber) and
            kind != ValueKind.REFERENCE and np is not None and
            arr is not None and arr.dtype.kind != "b"):
        try:
            nums = np.asarray(arr, dtype=np.float64)
        except (TypeError, ValueError):
            nums = None
        if nums is not None and nums.ndim == 1 and bool(np.isfinite(nums).all()):
            if is_ref and kind == ValueKind.REFERENCE:
                _record_references(partial, prop, _as_list(col, arr), file,
                                   col_name, row_offset, rows)
            return

    # Fast path 4: `present`-only (no other effective checks).
    if len(effective) == 1 and isinstance(effective[0], Present):
        if arr is not None and arr.dtype.kind in ("U", "S"):
            empty_mask = (arr == "")
            if bool(empty_mask.any()):
                fail_indices = np.flatnonzero(empty_mask)
                chosen = _pick_first_indices(fail_indices, rows, MAX_SAMPLES)
                msg = f"missing {prop}"
                _record_violations(partial, len(fail_indices), [
                    Sample(
                        SourceLocation(file, _row_number(idx, rows, row_offset),
                                       col_name), msg) for idx in chosen
                ])
            if is_ref and kind == ValueKind.REFERENCE:
                _record_references(partial, prop, _as_list(col, arr), file,
                                   col_name, row_offset, rows)
            return
        if arr is not None and arr.dtype.kind in ("i", "u"):
            if is_ref and kind == ValueKind.REFERENCE:
                _record_references(partial, prop, _as_list(col, arr), file,
                                   col_name, row_offset, rows)
            return
        if arr is not None and arr.dtype.kind == "f":
            nan_mask = np.isnan(arr)
            if bool(nan_mask.any()):
                fail_indices = np.flatnonzero(nan_mask)
                chosen = _pick_first_indices(fail_indices, rows, MAX_SAMPLES)
                msg = f"missing {prop}"
                _record_violations(partial, len(fail_indices), [
                    Sample(
                        SourceLocation(file, _row_number(idx, rows, row_offset),
                                       col_name), msg) for idx in chosen
                ])
            return

        col_list = _as_list(col, arr)
        # Pure-C type + non-empty check: 100% sound against None, NaN, pd.NA,
        # and multi-valued lists when every cell is a str.
        if set(map(type, col_list)) == {str}:
            if not all(col_list):
                msg = f"missing {prop}"
                fail_indices_list = [
                    i for i, v in enumerate(col_list) if v == ""
                ]
                chosen = _pick_first_indices(fail_indices_list, rows,
                                             MAX_SAMPLES)
                _record_violations(partial, len(fail_indices_list), [
                    Sample(
                        SourceLocation(file, _row_number(idx, rows, row_offset),
                                       col_name), msg) for idx in chosen
                ])
            if is_ref and kind == ValueKind.REFERENCE:
                _record_references(partial, prop, col_list, file, col_name,
                                   row_offset, rows)
            return

        try:
            unique = set(col_list)
        except TypeError:
            _evaluate_property_per_row(partial, prop, checks, is_ref, col, n,
                                       kind, file, col_name, row_offset, rows)
            return
        if arr is not None:
            try:
                has_nan = not bool((arr == arr).all())
            except TypeError:
                has_nan = True
        else:
            has_nan = any(_is_nan(v) for v in unique)
        if "" not in unique and None not in unique and not has_nan:
            if is_ref and kind == ValueKind.REFERENCE:
                _record_references(partial, prop, col_list, file, col_name,
                                   row_offset, rows)
            return
        # Scan for exact failing rows.
        msg = f"missing {prop}"
        fail_indices_list = [
            i for i, v in enumerate(col_list)
            if v == "" or v is None or _is_nan(v)
        ]
        chosen = _pick_first_indices(fail_indices_list, rows, MAX_SAMPLES)
        _record_violations(partial, len(fail_indices_list), [
            Sample(
                SourceLocation(file, _row_number(idx, rows, row_offset),
                               col_name), msg) for idx in chosen
        ])
        if is_ref and kind == ValueKind.REFERENCE:
            _record_references(partial, prop, col_list, file, col_name,
                               row_offset, rows)
        return

    # Fast path 5: general unique-value check (covers iso_date, one_of, regex,
    # url, number failure path, and any multi-check combination).
    col_list = _as_list(col, arr)
    try:
        unique = set(col_list)
    except TypeError:
        _evaluate_property_per_row(partial, prop, checks, is_ref, col, n, kind,
                                   file, col_name, row_offset, rows)
        return

    bad_map: dict[Any, str] = {}
    nan_msg: str | None = None
    for v in unique:
        msg = _scalar_failure(v, prop, kind, checks)
        if msg is not None:
            if _is_nan(v):
                nan_msg = msg
            else:
                bad_map[v] = msg

    if bad_map or nan_msg is not None:
        fail_count = 0
        if rows is None:
            samples: list[Sample] = []
            for i, v in enumerate(col_list):
                msg = bad_map.get(v)
                if msg is None and nan_msg is not None and _is_nan(v):
                    msg = nan_msg
                if msg is not None:
                    fail_count += 1
                    if len(samples) < MAX_SAMPLES:
                        samples.append(
                            Sample(
                                SourceLocation(file, row_offset + i, col_name),
                                msg))
            _record_violations(partial, fail_count, samples)
        else:
            # Keep exact MAX_SAMPLES with smallest row numbers even if `rows`
            # is unsorted.
            failed_rows: list[tuple[int, int, str]] = []
            for i, v in enumerate(col_list):
                msg = bad_map.get(v)
                if msg is None and nan_msg is not None and _is_nan(v):
                    msg = nan_msg
                if msg is not None:
                    fail_count += 1
                    failed_rows.append((int(rows[i]), i, msg))
            chosen_rows = (failed_rows if len(failed_rows) <= MAX_SAMPLES else
                           heapq.nsmallest(MAX_SAMPLES,
                                           failed_rows,
                                           key=lambda t: (t[0], t[2])))
            _record_violations(partial, fail_count, [
                Sample(SourceLocation(file, row_num, col_name), msg)
                for row_num, _, msg in chosen_rows
            ])

    if is_ref and kind == ValueKind.REFERENCE:
        _record_references(partial, prop, col_list, file, col_name, row_offset,
                           rows)


def evaluate_rule_columns(
    rule: Rule,
    type_of: str,
    columns: Mapping[str, Sequence[Any]],
    n: int,
    value_kinds: Mapping[str, ValueKind],
    file: str,
    row_offset: int,
    rows: Sequence[int] | None,
    column_names: Mapping[str, str | None],
    dcids: Sequence[str] | None,
) -> RulePartial:
    """Evaluates a single compiled `Rule` over columnar data."""
    partial = RulePartial()
    if n == 0:
        return partial

    # Record defined DCIDs for `ref_exists` rules even when `type_of` doesn't
    # match the rule's selector.
    if rule._ref_props and dcids is not None:
        partial.defined.update(s for d in dcids if (s := _to_str(d)))

    # Type selector check: O(1) for the entire chunk.
    if rule._type_when is not None:
        if not type_of or type_of not in rule._type_when:
            return partial

    # Custom non-typeOf `when` clauses fall back cleanly to per-row evaluation.
    if rule._prop_when:
        return _evaluate_rule_per_row(rule, type_of, columns, n, value_kinds,
                                      file, row_offset, rows, column_names,
                                      dcids)

    for prop, checks, is_ref in rule._require_items:
        if prop == TYPE_OF:
            partial.checked += n
            vals = [Value.reference(type_of)] if type_of else []
            failure = None
            for check in checks:
                failure = check.failure(prop, vals)
                if failure is not None:
                    break
            if failure is not None:
                chosen = _pick_first_indices(range(n), rows, MAX_SAMPLES)
                _record_violations(partial, n, [
                    Sample(
                        SourceLocation(file, _row_number(idx, rows, row_offset),
                                       None), failure.message) for idx in chosen
                ])
            if is_ref and type_of:
                first_idx = _pick_first_indices(range(n), rows, 1)[0]
                partial.add_reference(
                    type_of,
                    Sample(
                        SourceLocation(file,
                                       _row_number(first_idx, rows, row_offset),
                                       None),
                        f"{prop} {type_of!r} does not exist"))
            continue

        col = columns.get(prop)
        if col is None:
            # Property absent on every row: evaluate checks once on [].
            partial.checked += n
            failure = None
            for check in checks:
                failure = check.failure(prop, [])
                if failure is not None:
                    break
            if failure is not None:
                chosen = _pick_first_indices(range(n), rows, MAX_SAMPLES)
                _record_violations(partial, n, [
                    Sample(
                        SourceLocation(file, _row_number(idx, rows, row_offset),
                                       None), failure.message) for idx in chosen
                ])
            continue

        _evaluate_column_property(
            partial=partial,
            prop=prop,
            checks=checks,
            is_ref=is_ref,
            col=col,
            n=n,
            kind=value_kinds.get(prop, ValueKind.TEXT),
            file=file,
            col_name=column_names.get(prop),
            row_offset=row_offset,
            rows=rows,
        )

    return partial
