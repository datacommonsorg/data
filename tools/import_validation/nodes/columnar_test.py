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
"""Strict equivalence tests for `NodeEngine.evaluate_columns` vs `evaluate`."""

import math
import unittest

from . import DEFAULT_RULES_PATH
from .engine import NodeEngine
from .model import Node
from .model import SourceLocation
from .model import Value
from .model import ValueKind
from .results import MAX_SAMPLES
from .results import BatchResult
from .results import merge_results

try:
    import numpy as np
except ImportError:  # pragma: no cover
    np = None

try:
    import pandas as pd
except ImportError:  # pragma: no cover
    pd = None


def _to_str(v) -> str:
    if isinstance(v, str):
        return v
    if v is None:
        return ""
    if isinstance(v, float) and math.isnan(v):
        return ""
    try:
        if v != v:
            return ""
    except TypeError:
        return ""
    return str(v)


def _columns_to_nodes(
    type_of: str,
    columns: dict[str, list],
    value_kinds: dict[str, ValueKind],
    file: str,
    row_offset: int = 2,
    rows: list[int] | None = None,
    column_names: dict[str, str | None] | None = None,
    dcids: list[str] | None = None,
) -> list[Node]:
    """Reference conversion of columnar data into `list[Node]`."""
    col_names = column_names or {}
    if rows is not None:
        n = len(rows)
    elif columns:
        n = len(next(iter(columns.values())))
    elif dcids is not None:
        n = len(dcids)
    else:
        n = 0
    types = (type_of,) if type_of else ()
    nodes = []
    for i in range(n):
        props: dict[str, list[Value]] = {}
        for prop, col in columns.items():
            kind = value_kinds.get(prop, ValueKind.TEXT)
            cname = col_names.get(prop)
            cell = col[i]
            if isinstance(cell, list):
                props[prop] = [Value(_to_str(x), kind, cname) for x in cell]
            else:
                props[prop] = [Value(_to_str(cell), kind, cname)]
        row_num = rows[i] if rows is not None else row_offset + i
        dcid = _to_str(dcids[i]) if dcids is not None else ""
        nodes.append(
            Node(dcid=dcid,
                 types=types,
                 properties=props,
                 location=SourceLocation(file, row_num)))
    return nodes


def _normalize_batch(batch: BatchResult) -> dict[str, dict]:
    """Canonical form of a BatchResult for strict equality checks."""
    out = {}
    for rule_id, p in batch.partials.items():
        out[rule_id] = {
            "checked": p.checked,
            "violations": p.violations,
            "samples": [s.to_dict() for s in p.first_samples()],
            "referenced": {k: v.to_dict() for k, v in p.referenced.items()},
            "defined": set(p.defined),
        }
    return out


class ColumnarEquivalenceTest(unittest.TestCase):

    def setUp(self):
        self.engine = NodeEngine.from_json(DEFAULT_RULES_PATH)
        self.obs_kinds = {
            "variableMeasured": ValueKind.REFERENCE,
            "observationAbout": ValueKind.REFERENCE,
            "observationDate": ValueKind.TEXT,
            "value": ValueKind.NUMBER,
            "unit": ValueKind.REFERENCE,
            "measurementMethod": ValueKind.REFERENCE,
            "scalingFactor": ValueKind.NUMBER,
            "observationPeriod": ValueKind.TEXT,
        }
        self.obs_col_names = {
            "variableMeasured": "var",
            "observationAbout": "place",
            "observationDate": "date",
            "value": "val",
            "unit": "unit_col",
            "measurementMethod": None,
            "scalingFactor": "scale",
            "observationPeriod": "period",
        }

    def _assert_equivalent(self,
                           engine: NodeEngine,
                           type_of: str,
                           columns: dict[str, list],
                           value_kinds: dict[str, ValueKind],
                           file: str = "data.csv",
                           row_offset: int = 2,
                           rows: list[int] | None = None,
                           column_names: dict[str, str | None] | None = None,
                           dcids: list[str] | None = None,
                           col_wrappers=None):
        nodes = _columns_to_nodes(type_of,
                                  columns,
                                  value_kinds,
                                  file,
                                  row_offset=row_offset,
                                  rows=rows,
                                  column_names=column_names,
                                  dcids=dcids)
        expected = engine.evaluate(nodes)
        expected_norm = _normalize_batch(expected)
        expected_report = engine.finalize(expected).to_dict()

        wrappers = col_wrappers or [lambda c: c]
        for wrap in wrappers:
            wrapped_cols = {k: wrap(v) for k, v in columns.items()}
            actual = engine.evaluate_columns(type_of,
                                             wrapped_cols,
                                             value_kinds=value_kinds,
                                             file=file,
                                             row_offset=row_offset,
                                             rows=rows,
                                             column_names=column_names,
                                             dcids=dcids)
            self.assertEqual(_normalize_batch(actual), expected_norm)
            self.assertEqual(engine.finalize(actual).to_dict(), expected_report)

    def _all_wrappers(self):
        wrappers = [lambda c: list(c), lambda c: tuple(c)]
        if np is not None:
            wrappers.append(lambda c: np.array(c, dtype=object))
        if pd is not None:
            wrappers.append(lambda c: pd.Series(c, dtype=object))
        return wrappers

    def test_clean_observations_all_containers(self):
        cols = {
            "variableMeasured": ["Count_Person"] * 5,
            "observationAbout": [f"geoId/0{i}" for i in range(5)],
            "observationDate": ["2020", "2020-01", "2020-01-31", "2021", "2022"],
            "value": ["10", "-2.5", "1.5e3", "0", "42"],
            "unit": [""] * 5,
            "measurementMethod": [""] * 5,
            "scalingFactor": [""] * 5,
            "observationPeriod": [""] * 5,
        }
        self._assert_equivalent(self.engine,
                                "StatVarObservation",
                                cols,
                                self.obs_kinds,
                                column_names=self.obs_col_names,
                                col_wrappers=self._all_wrappers())

    def test_mixed_good_and_bad_observations(self):
        cols = {
            "variableMeasured": [
                "Count_Person", "", "Count_Person", "Count_Person", None,
                "Count_Person", "Count_Person"
            ],
            "observationAbout": [
                "geoId/06", "geoId/06", "", "geoId/06", "geoId/06", "geoId/06",
                float("nan")
            ],
            "observationDate": [
                "2020", "", "2020/13", "2020-01-31", "not-a-date", "2020-05",
                "2020"
            ],
            "value": ["10", "20", "abc", "", "inf", "-inf", "nan"],
            "unit": ["USD", "", "USD", "", "", "", ""],
            "measurementMethod": ["", "", "", "", "", "", ""],
            "scalingFactor": ["", "100", "bad", "", "1e2", "inf", ""],
            "observationPeriod": ["", "P1Y", "bad", "P10D", "", "", "P2M"],
        }
        self._assert_equivalent(self.engine,
                                "StatVarObservation",
                                cols,
                                self.obs_kinds,
                                column_names=self.obs_col_names,
                                col_wrappers=self._all_wrappers())

    def test_missing_columns_and_untyped_rows(self):
        cols = {
            "variableMeasured": ["Count_Person", "Count_Person"],
            "value": ["10", "bad"],
        }
        # observationAbout and observationDate absent -> column=None in samples.
        self._assert_equivalent(self.engine,
                                "StatVarObservation",
                                cols,
                                self.obs_kinds,
                                column_names=self.obs_col_names,
                                col_wrappers=self._all_wrappers())
        # Empty type_of -> dc.node.type warning triggers on every row.
        self._assert_equivalent(self.engine,
                                "",
                                cols,
                                self.obs_kinds,
                                column_names=self.obs_col_names,
                                col_wrappers=self._all_wrappers())

    def test_many_violations_cap_and_non_contiguous_rows(self):
        n = 2 * MAX_SAMPLES + 10
        cols = {
            "variableMeasured": ["Count_Person"] * n,
            "observationAbout": [f"geoId/{i:05d}" for i in range(n)],
            "observationDate": ["2020" if i % 2 == 0 else f"bad{i}" for i in range(n)],
            "value": [f"notnum{i}" for i in range(n)],
        }
        # Contiguous row_offset
        self._assert_equivalent(self.engine,
                                "StatVarObservation",
                                cols,
                                self.obs_kinds,
                                row_offset=100,
                                column_names=self.obs_col_names,
                                col_wrappers=self._all_wrappers())
        # Non-contiguous rows (simulating NA-dropped rows)
        gapped_rows = [2 + i * 3 for i in range(n)]
        self._assert_equivalent(self.engine,
                                "StatVarObservation",
                                cols,
                                self.obs_kinds,
                                rows=gapped_rows,
                                column_names=self.obs_col_names,
                                col_wrappers=self._all_wrappers())
        # Out-of-order rows
        unsorted_rows = list(reversed(gapped_rows))
        self._assert_equivalent(self.engine,
                                "StatVarObservation",
                                cols,
                                self.obs_kinds,
                                rows=unsorted_rows,
                                column_names=self.obs_col_names,
                                col_wrappers=self._all_wrappers())

    def test_all_check_types_and_custom_when(self):
        engine = NodeEngine.from_json({
            "schema_version": "1.0",
            "rules": [
                {
                    "id": "r.url_and_one_of",
                    "when": {"typeOf": "Provenance"},
                    "require": {
                        "url": ["present", "url"],
                        "status": ["present", {"one_of": ["ACTIVE", "DRAFT"]}],
                        "source": ["reference", "ref_exists"],
                    },
                },
                {
                    "id": "r.custom_when",
                    "when": {"typeOf": "Provenance", "status": "ACTIVE"},
                    "require": {"code": ["present", {"regex": "P[0-9]+"}]},
                },
            ],
        })
        cols = {
            "url": ["https://a.org", "not-a-url", ""],
            "status": ["ACTIVE", "ACTIVE", "UNKNOWN"],
            "source": ["src1", "src2", "src1"],
            "code": ["P1", "bad", "ignored"],
        }
        kinds = {
            "url": ValueKind.TEXT,
            "status": ValueKind.TEXT,
            "source": ValueKind.REFERENCE,
            "code": ValueKind.TEXT,
        }
        dcids = ["src1", "prov2", "prov3"]
        self._assert_equivalent(engine,
                                "Provenance",
                                cols,
                                kinds,
                                dcids=dcids,
                                column_names={k: k for k in cols},
                                col_wrappers=self._all_wrappers())

    def test_multi_valued_cells_fallback(self):
        cols = {
            "variableMeasured": [["Count_Person", "Count_Household"], "Count_Person", [""]],
            "observationAbout": ["geoId/06", "geoId/06", "geoId/06"],
            "observationDate": ["2020", "2020", "2020"],
            "value": ["10", ["1", "2"], "30"],
            "unit": [["USD", "EUR"], "", "USD"],
        }
        self._assert_equivalent(self.engine,
                                "StatVarObservation",
                                cols,
                                self.obs_kinds,
                                column_names=self.obs_col_names)

    def test_typed_numpy_arrays(self):
        if np is None:
            self.skipTest("numpy not installed")
        cols_list = {
            "variableMeasured": ["Count_Person", "Count_Person", ""],
            "observationAbout": ["geoId/06", "geoId/07", "geoId/08"],
            "observationDate": ["2020", "2021", "2022"],
            "value": [10.0, 20.5, float("nan")],
        }
        nodes = _columns_to_nodes("StatVarObservation",
                                  cols_list,
                                  self.obs_kinds,
                                  "data.csv",
                                  column_names=self.obs_col_names)
        expected = self.engine.evaluate(nodes)
        actual = self.engine.evaluate_columns(
            "StatVarObservation",
            {
                "variableMeasured": np.array(cols_list["variableMeasured"], dtype=str),
                "observationAbout": np.array(cols_list["observationAbout"], dtype=str),
                "observationDate": np.array(cols_list["observationDate"], dtype=str),
                "value": np.array(cols_list["value"], dtype=np.float64),
            },
            value_kinds=self.obs_kinds,
            file="data.csv",
            column_names=self.obs_col_names,
        )
        self.assertEqual(_normalize_batch(actual), _normalize_batch(expected))

    def test_empty_table_and_merge_in_place(self):
        empty = self.engine.evaluate_columns("StatVarObservation", {}, num_rows=0)
        self.assertEqual(_normalize_batch(empty),
                         _normalize_batch(self.engine.evaluate([])))

        c1 = {
            "variableMeasured": ["Count_Person", "Count_Person"],
            "observationAbout": ["geoId/06", "geoId/07"],
            "observationDate": ["2020", "bad"],
            "value": ["10", "20"],
        }
        c2 = {
            "variableMeasured": ["Count_Person"],
            "observationAbout": ["geoId/08"],
            "observationDate": ["2021"],
            "value": ["oops"],
        }
        r1 = self.engine.evaluate_columns("StatVarObservation",
                                          c1,
                                          value_kinds=self.obs_kinds,
                                          file="a.csv",
                                          row_offset=2)
        r2 = self.engine.evaluate_columns("StatVarObservation",
                                          c2,
                                          value_kinds=self.obs_kinds,
                                          file="a.csv",
                                          row_offset=4)
        merged_pure = merge_results(r1, r2)
        merged_inplace = BatchResult()
        merged_inplace.merge_in_place(r1)
        merged_inplace.merge_in_place(r2)
        self.assertEqual(_normalize_batch(merged_inplace),
                         _normalize_batch(merged_pure))


if __name__ == "__main__":
    unittest.main()
