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
being processed. This package adds that: a **node-level engine**, configured
with a small **JSON rule language**, next to the existing validators.

## Rules in JSON

A rule says: **when** a node matches, it must have the **required**
properties, and each must pass its checks.

```json
{
  "id": "dc.obs.value",
  "description": "Every observation has one numeric value.",
  "severity": "ERROR",
  "when": {"typeOf": "StatVarObservation"},
  "require": {"value": ["present", "single_value", "number"]}
}
```

reads as: *when `typeOf` is `StatVarObservation`, `value` must be present,
have a single value, and parse as a number.*

### Grammar

```
rule file := {"schema_version": "1.0", "rules": [rule, ...]}

rule      := {
               "id":          string,            unique; reported with results
               "description": string,            optional
               "severity":    "ERROR" | "WARNING",  default "ERROR"
               "when":        selector,          optional; {} = every node
               "require":     {property: checks, ...},
               "enabled":     boolean            optional; default true
             }

selector  := {property: value | [value, ...], ...}
             A node matches if, for every key, it has one of the values.
             Keys are ANDed, list items ORed. "typeOf" matches the node's types.

checks    := check | [check, ...]                ANDed, in order
check     := "present" | "single_value" | "number" | "iso_date"
           | "reference" | "url" | "ref_exists"
           | {"one_of": [value, ...]} | {"regex": pattern}
```

`require` can also name `typeOf`, e.g. `"require": {"typeOf": ["present"]}`.

### Checks

| Check | Passes when |
|---|---|
| `present` | The property has a non-empty value |
| `single_value` | The property has at most one value |
| `number` | Every value is a finite number (`42`, `-1.5e3`) |
| `iso_date` | Every value is `YYYY`, `YYYY-MM` or `YYYY-MM-DD`, optionally with a time |
| `reference` | Every value is a reference to a node (a DCID), not a literal |
| `url` | Every value is an `http(s)://` URL |
| `{"one_of": [...]}` | Every value is one of the listed values |
| `{"regex": "..."}` | Every value fully matches the pattern |
| `ref_exists` | Every referenced DCID exists: defined in the same run, or found by a `ReferenceResolver` at finalize. The prototype has no Mixer resolver yet (TODO), so external references are `NOT_VERIFIED` |

Only `present` fails on an absent property; the other checks pass when there
is no value, so optional properties are written without `present`, e.g.
`"unit": ["single_value", "reference"]`.

### How a rule is enforced

- Each selected node is checked once per required property. That's what a
  rule's `checked` counts.
- A property's checks run in order and the **first failure** is the
  violation. A missing value is reported as `missing value`, not also as
  not a number.
- Each violation has a sample with its location (file, row, column) and a
  message, e.g. `observationDate '2020/13' is not an ISO-8601 date`.
- An `ERROR` rule with any violation **fails** the import. A `WARNING`
  rule is only reported.

### The default rules

[`default_rules.json`](default_rules.json) has 11 rules for Data Commons
nodes:

| Rule | When | Requires | Severity |
|---|---|---|---|
| `dc.node.type` | every node | `typeOf`: present (warns only: an MCF block may add properties to a node typed elsewhere) | WARNING |
| `dc.obs.variable_measured` | `StatVarObservation` | `variableMeasured`: present, single_value, reference | ERROR |
| `dc.obs.observation_about` | `StatVarObservation` | `observationAbout`: present, single_value, reference | ERROR |
| `dc.obs.observation_date` | `StatVarObservation` | `observationDate`: present, single_value, iso_date | ERROR |
| `dc.obs.value` | `StatVarObservation` | `value`: present, single_value, number | ERROR |
| `dc.obs.optional_properties` | `StatVarObservation` | if given: `unit` and `measurementMethod` single references, `scalingFactor` a single number, `observationPeriod` a single `P<n>Y/M/W/D` | ERROR |
| `dc.sv.population_type` | `StatisticalVariable` | `populationType`: present, single_value, reference | ERROR |
| `dc.sv.measured_property` | `StatisticalVariable` | `measuredProperty`: present, single_value, reference | ERROR |
| `dc.sv.stat_type` | `StatisticalVariable` | `statType`: present, single_value, one_of the known stat types | ERROR |
| `dc.sv.constraint_properties` | `StatisticalVariable` | `constraintProperties`: present (advisory: unconstrained variables such as `Count_Person` have none) | WARNING |
| `dc.provenance.source` | `Provenance` | `source`: single_value, reference; `url`: single_value, url (the preprocessor's metadata check requires the source) | ERROR |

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
  C["Rules JSON"] -->|compile once| E["NodeEngine"]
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
from import_validation.nodes import DEFAULT_RULES_PATH, NodeEngine, merge_results

engine = NodeEngine.from_json(DEFAULT_RULES_PATH)  # a path or a parsed dict; ConfigError on bad rules
result = engine.evaluate(nodes)                    # nodes: list[Node], validated together
result = engine.evaluate_columns(...)              # columnar fast-path for tabular chunks
merged = merge_results(*results)                   # across batches, files and workers
report = engine.finalize(merged)                   # once, at the end
report.passed                                      # False if any ERROR rule didn't pass
report.to_json()                                   # validation_output.json
```

1. **Compile.** `NodeEngine.from_json(...)` parses every rule and check and
   fails with a `ConfigError` (unknown check, bad regex, ...) before any
   data is read. The engine is picklable, so it can be compiled once and
   sent to workers.
2. **Evaluate.** `engine.evaluate(nodes)` takes a `list[Node]` and returns a
   `BatchResult`: per rule, `checked`, `violations` and up to 20 samples. It
   is pure (no I/O) and never raises on bad data: it counts it. For large
   tabular batches of one node type (such as `StatVarObservation` CSV chunks),
   `engine.evaluate_columns(...)` evaluates the same compiled rules directly
   over column arrays (NumPy arrays, pandas Series, or Python sequences)
   without allocating per-row `Node`/`Value`/`SourceLocation` objects on the
   happy path, falling back to per-row evaluation for custom `when` clauses or
   multi-valued cells.
3. **Merge.** `merge_results(...)` combines any number of batch results.
   Samples are kept sorted by location and capped, so the merged result is
   the same however the nodes were split into batches. A caller that reads
   one file in parts, each numbering its rows from the start of the part,
   shifts each part's result with `BatchResult.shift_rows(file, offset)`
   before merging.
4. **Finalize.** `engine.finalize(merged, resolver=None)` returns a
   `ValidationReport` with one result per rule. `ref_exists` lookups would
   happen here, once, in the main process.

## Sample report

For observations with a missing date, a bad date and a non-numeric value, and
a StatVar without a `measuredProperty`
([`testdata/expected_report.json`](testdata/expected_report.json),
abridged):

```json
{
  "schema_version": "2.0",
  "passed": false,
  "results": [
    {
      "rule_id": "dc.obs.observation_date",
      "description": "Every observation has one ISO-8601 date: YYYY, YYYY-MM or YYYY-MM-DD.",
      "severity": "ERROR",
      "status": "FAILED",
      "checked": 5,
      "violations": 2,
      "message": "",
      "samples": [
        {"location": {"file": "data.csv", "row": 3, "column": "observationDate"},
         "message": "missing observationDate"},
        {"location": {"file": "data.csv", "row": 4, "column": "observationDate"},
         "message": "observationDate '2020/13' is not an ISO-8601 date"}
      ]
    },
    {
      "rule_id": "dc.sv.measured_property",
      "description": "Every statistical variable has one measured property.",
      "severity": "ERROR",
      "status": "FAILED",
      "checked": 1,
      "violations": 1,
      "message": "",
      "samples": [
        {"location": {"file": "schema.mcf", "row": null, "column": null},
         "message": "missing measuredProperty"}
      ]
    }
  ]
}
```

## The node engine next to the existing validators

| | Existing validators (`runner.py`, `validator.py`) | Node engine (`nodes/`) |
|---|---|---|
| Input | Artifacts: StatVar summary (`stats`), lint report (`lint`), differ output (`differ`, `differ_summary`) | Lists of `Node`s |
| When | Once, after the import ran | Batch by batch, while the caller processes the data, in any number of processes |
| Config | `rule_id`, `validator`, `params`, `scope` | `id`, `when`, `require`, `severity` |
| Result | One pass/fail per rule | Per rule: status, severity, counts, samples with file/row/column |

The existing runner, validators and CLI are unchanged.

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

- Rebuilding the existing summary and differ validators on the engine, and
  running them from the same rule file.
- Schema conformance (`domainIncludes` / `rangeIncludes`).
- Mixer lookups for `ref_exists`: only the `ReferenceResolver` hook is there.
- Cross-node checks such as StatVar series, and the StatVar summary.
- Moving the existing modules into the package and a `python -m` CLI.

## Code

| File | What |
|---|---|
| `config.py` | The rule file format: `RuleConfig`, `Severity`, `load_rules`, `ConfigError` |
| `rules.py` | The checks, and `Rule`: a compiled rule that evaluates and finalizes |
| `model.py` | `Node`, `Value`, `ValueKind`, `SourceLocation` |
| `results.py` | `RulePartial`, `BatchResult`, `merge_results`, `RuleResult`, `ValidationReport` |
| `engine.py` | `NodeEngine` (`evaluate`, `evaluate_columns`, `finalize`) |
| `columnar.py` | Vectorized columnar fast-path compiled from the same JSON rules |
| `default_rules.json` | The 11 default rules |
