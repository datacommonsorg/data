# Node-level validation (prototype)

> [!NOTE]
> Prototype, not for merge. It shows the shape of the node-level engine
> proposed in the
> [DCP ingestion validation design](https://docs.google.com/document/d/19Gqf6DJ1DMAaCqLOGi-laAfBYLFgV4L8p9rMM90lUuU/edit).
> The preprocessor side is in
> [datacommonsorg/import#911](https://github.com/datacommonsorg/import/pull/911).

## Why

Validation is split across tools today:

- dc-import's lint, reference and stat checks run inside genmcf;
- Import Validation (this directory) runs summary and differ rules after it;
- the DCP preprocessor runs neither.

The goal is **one validation framework for both DCP and Base DC**: the same
rules, config format and report wherever an import is processed. The existing
validators check *artifacts* produced after the fact. The checks that genmcf's
lint does today need to look at the data itself, node by node, while it is
being processed. This package adds that: a **node-level engine** next to the
existing validators.

## The node engine next to the existing validators

| | Existing validators (`runner.py`, `validator.py`) | Node engine (`nodes/`) |
|---|---|---|
| Input | Artifacts: StatVar summary (`stats`), lint report (`lint`), differ output (`differ`, `differ_summary`) | Lists of `Node`s |
| When | Once, after the import ran | Batch by batch, while the caller processes the data, in any number of processes |
| Rule config | `rule_id`, `validator`, `params`, `scope` | Same shape: `rule_id`, `validator`, `params`, plus `severity` |
| Validators | `MAX_DATE_LATEST`, `DELETED_RECORDS_PERCENT`, `SQL_VALIDATOR`, ... | `PROPERTY_CHECK`, `REFERENCE_EXISTS` |
| Dispatch | `ValidationRunner.validation_dispatch` | `rules.RULE_TYPES` |
| Result | One pass/fail per rule | Per rule: status, severity, counts, samples with file/row/column |

The existing runner, validators and CLI are unchanged.

## The node model

Rules are written against a logical node, the equivalent of one entry in
dc-import's [McfGraph](https://github.com/datacommonsorg/import/blob/master/util/src/main/proto/Mcf.proto):

```python
@dataclass(frozen=True)
class Node:
    dcid: str                            # "" if the caller doesn't know it yet
    types: tuple[str, ...]               # typeOf values
    properties: dict[str, list[Value]]
    location: SourceLocation             # file, and row for row-based inputs

@dataclass(frozen=True)
class Value:
    value: str
    kind: ValueKind                      # REFERENCE | TEXT | NUMBER
    column: str | None = None            # input column, for error samples

@dataclass(frozen=True)
class SourceLocation:
    file: str
    row: int | None = None               # spreadsheet row; the header is row 1
    column: str | None = None
```

A caller converts whatever it holds into nodes. For example, the preprocessor
turns each observation CSV row into a `StatVarObservation` node
(`variable` → `variableMeasured`, `entity` → `observationAbout`, `date` →
`observationDate`, ...) and groups triples by subject into nodes
(`object_id` → REFERENCE, `object_value` → TEXT or NUMBER).

## How it runs: compile, evaluate, merge, finalize

```mermaid
flowchart LR
  C["Catalog JSON"] -->|compile once| E["NodeEngine"]
  subgraph W1["Worker 1"]
    N1["list[Node]"] -->|evaluate| P1["BatchResult"]
    N2["list[Node]"] -->|evaluate| P2["BatchResult"]
  end
  subgraph W2["Worker 2"]
    N3["list[Node]"] -->|evaluate| P3["BatchResult"]
  end
  P1 & P2 & P3 -->|merge_results| M["BatchResult"]
  M -->|finalize| R["ValidationReport"]
```

```python
from import_validation.nodes import NodeEngine, merge_results

engine = NodeEngine.from_file("catalog.json")  # compile: ConfigError on bad config
result = engine.evaluate(nodes)                # nodes: list[Node], validated together
merged = merge_results(*results)               # across batches, files and workers
report = engine.finalize(merged)               # once, at the end
report.passed                                  # False if any ERROR rule didn't pass
report.to_json()                               # validation_output.json
```

1. **Compile.** `NodeEngine(...)` checks every rule's params and fails with a
   `ConfigError` before any data is read. The engine is picklable, so it can
   be compiled once and sent to workers.
2. **Evaluate.** `engine.evaluate(nodes)` takes a `list[Node]` and returns a
   `BatchResult`: one `RulePartial` per rule, holding `checked`,
   `violations` and up to 20 samples with their location. It is pure (no
   I/O) and never raises on bad data: it counts it.
3. **Merge.** `merge_results(...)` combines any number of batch results.
   Samples are kept sorted by location and capped, so the merged result is
   the same however the nodes were split into batches. A caller that reads
   one file in parts, each numbering its rows from the start of the part,
   shifts each part's result with `BatchResult.shift_rows(file, offset)`
   before merging.
4. **Finalize.** `engine.finalize(merged)` returns a `ValidationReport` with
   one `RuleResult` per rule. This is where lookups would happen (see
   `REFERENCE_EXISTS`).

An import fails if any `ERROR` rule is not `PASSED`. `WARNING` rules are
reported but never block.

## Rule types

### PROPERTY_CHECK

Selects nodes with `when` and applies one `check` to `properties`.

- `when`: `{property: value or [values]}`, ANDed across keys; `typeOf`
  matches the node's types. `{}` selects every node.
- `check`:
  - `present`: the node has a non-empty value for each property;
  - `iso_date`: every value is `YYYY`, `YYYY-MM` or `YYYY-MM-DD` (optionally
    with a time);
  - `number`: every value is a finite number.

```json
{
  "rule_id": "dc.obs.date_format",
  "validator": "PROPERTY_CHECK",
  "severity": "ERROR",
  "params": {
    "when": {"typeOf": "StatVarObservation"},
    "properties": ["observationDate"],
    "check": "iso_date"
  }
}
```

### REFERENCE_EXISTS

Checks that the DCIDs referenced by `properties` exist. Each batch records
the DCIDs it defines and the ones it references; at finalize, references to
nodes defined in the same run pass. The rest need a `ReferenceResolver`. The
prototype has no Mixer resolver yet (TODO), so without one the rule reports
`NOT_VERIFIED`, which blocks if the rule is an `ERROR`.

```json
{
  "rule_id": "dc.ref.exists",
  "validator": "REFERENCE_EXISTS",
  "params": {"properties": ["variableMeasured", "unit", "measurementMethod"]}
}
```

### Example catalog

[`example_catalog.json`](example_catalog.json) has three rules for
observations: required properties (`variableMeasured`, `observationAbout`,
`observationDate`, `value`), ISO-8601 dates and numeric values.

## Sample report

For five observations with a missing date, a bad date and a non-numeric value
([`testdata/expected_report.json`](testdata/expected_report.json),
abridged):

```json
{
  "schema_version": "2.0",
  "passed": false,
  "results": [
    {
      "rule_id": "dc.obs.date_format",
      "validator": "PROPERTY_CHECK",
      "severity": "ERROR",
      "status": "FAILED",
      "checked": 4,
      "violations": 1,
      "message": "",
      "samples": [
        {
          "location": {"file": "data.csv", "row": 4, "column": "observationDate"},
          "message": "observationDate '2020/13' is not an ISO-8601 date"
        }
      ]
    }
  ]
}
```

## Packaging

The node engine is an installable package with no dependencies.
`pyproject.toml` packages only `nodes/`, as `import_validation.nodes`, and the
code uses relative imports only (no `sys.path` changes). The preprocessor pins
a commit of this repo in its `requirements.txt`
([datacommonsorg/import#911](https://github.com/datacommonsorg/import/pull/911)):

```
import-validation @ https://github.com/datacommonsorg/data/archive/<commit-sha>.tar.gz#subdirectory=tools/import_validation
```

In this repo, the tests run with the rest of `tools/`:

```bash
python3 -m unittest discover -s tools/import_validation -t tools -p "*_test.py"
```

## Out of scope for this prototype

- Rebuilding the existing summary and differ validators on the engine (the
  "artifact" rule types), and running them from the same catalog.
- Schema conformance (`domainIncludes` / `rangeIncludes`).
- Mixer lookups for `REFERENCE_EXISTS`: only the `ReferenceResolver` hook is
  there.
- Cross-node checks such as StatVar series, and the StatVar summary.
- Moving the existing modules into the package and a `python -m` CLI.

## Code

| File | What |
|---|---|
| `model.py` | `Node`, `Value`, `ValueKind`, `SourceLocation` |
| `config.py` | `RuleConfig`, `Severity`, catalog loading, `ConfigError` |
| `rules.py` | `PROPERTY_CHECK`, `REFERENCE_EXISTS`, `RULE_TYPES` |
| `results.py` | `RulePartial`, `BatchResult`, `merge_results`, `RuleResult`, `ValidationReport` |
| `engine.py` | `NodeEngine` |
