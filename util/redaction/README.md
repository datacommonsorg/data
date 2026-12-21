# `util/redaction`

Standard-library Python package that scrubs credentials from logs, URLs, configs, command-line arguments, and generated outputs.

## What it does

Import jobs pass API keys, access tokens, and passwords through config files, environment variables, HTTP requests, and subprocess flags. The `util/redaction` package strips those secrets before they reach logs, `.mcf` headers, HTTP responses, or tracebacks while leaving live API calls untouched.

The package relies exclusively on the Python standard library (`python3 -S`) so it runs in minimal containers that lack third-party logging dependencies. It splits work across six focused internal modules with strictly one-way imports:

| Module | Responsibility |
| :--- | :--- |
| `keys.py` | Normalizes config, header, query, and flag names, and classifies sensitive keys while excluding operational names such as `PWD`, `nextToken`, and LLM token counters. |
| `registry.py` | Maintains a thread-safe runtime registry of exact secret values (plus their URL-encoded forms) behind a lock-free read snapshot. |
| `text.py` | Scrubs inline URLs, userinfo (`user:pass@host`), query and fragment parameters, `/key/` and `/api/area/csv/` path segments, and high-precision credential patterns (`AIza` API keys, `ya29` OAuth2 tokens, GitHub tokens, Bearer tokens, and PEM private key blocks). |
| `containers.py` | Recursively copies and redacts dicts, lists, sets, HTTP headers, and query parameter mappings without mutating inputs, guarding against cycles and nesting deeper than 64 levels. |
| `cli.py` | Scrubs command-line argument lists (`--flag=val`, `--flag val`, `ENV=val`), inline JSON or Python dict config strings, and extracts secrets from CLI args for registration. |
| `logging_filter.py` | Provides `SecretRedactingFilter`, a fail-closed `logging.Filter` that formats and scrubs messages, `extra` attributes, stack info, and tracebacks before emission. |

Callers may import the package as either `from util import redaction` or bare `import redaction` (when `util/` is on `sys.path`). Package initialization aliases `'util.redaction'` ↔ `'redaction'` to one canonical module object so every caller shares the same runtime secret registry, without importing or mutating an unrelated local `util/` package that shadows `util/`.

**If logging redaction raises an unexpected error, it fails closed without crashing the job.** `SecretRedactingFilter` replaces the log message with `[REDACTED: log redaction failed (<ErrorType>)]`, clears raw tracebacks and string/container extras, and preserves boolean and `None` control flags.

## How to use it

### Install the logging filter at startup

Install the filter once during entrypoint initialization so every `logging` and `absl.logging` call gets scrubbed automatically. Call `log_util.install_redacting_filter()` when you want to keep existing handlers and formatting intact, or `log_util.configure_logging(enable_cloud_logging)` when setting up Cloud Logging:

```python
import log_util

log_util.install_redacting_filter()
```

In containers without `util/log_util.py` dependencies, attach `redaction.SecretRedactingFilter()` directly to your root logger or handlers. The filter stamps each processed `LogRecord` so attaching it to both a logger and its handlers runs redaction only once per record.

### Call explicit helpers outside Python `logging`

Python logging filters do not intercept text written to files, stdout `print()` calls, or HTTP responses. Call the package helpers directly at those boundaries:

| Helper | Use when writing or formatting |
| :--- | :--- |
| `redact_url(url)` | Standalone URLs in logs, metrics, or error messages. |
| `redact_headers(headers)` | HTTP header mappings (never mutates input). |
| `redact_http_params(params)` | HTTP query parameter mappings (masks bare `key`, `auth`, `sig`, and signed-URL signatures, while keeping pagination tokens like `nextToken`). |
| `redact_dict(obj)` | Nested config dicts, JSON payloads, or `ConfigMap` views. |
| `redact_cli_args(args)` | `sys.argv` or subprocess command lists before logging or writing `.mcf` headers. |
| `redact_config_string(value)` | Inline JSON/Python dict strings, `key=val` config flags, or shell command strings. |
| `redact_text(text)` | Free-form text such as streamed subprocess stdout/stderr, HTTP responses, or tracebacks. |

Every public function is exported at the package root (`util/redaction/__init__.py`) and returns a fresh redacted value without modifying its input:

```python
import sys

import redaction

safe_cmd = ' '.join(redaction.redact_cli_args(sys.argv))
safe_cfg = redaction.redact_dict(config_dict)
safe_url = redaction.redact_url(request_url)
```

## What and when to register

Pattern matching alone cannot catch arbitrary opaque tokens printed outside a labeled field (for example, a raw API key echoed in a subprocess stack trace). Register runtime secret values immediately after loading each config source, before logging or spawning subprocesses:

- **Explicit values:** Call `redaction.register_secrets(api_key, token)` for individual credential strings.
- **Config dicts and environment maps:** Call `redaction.register_secrets_from_mapping(config_dict)` and `redaction.register_secrets_from_mapping(os.environ)` to walk nested mappings and register every string stored under a sensitive key.
- **CLI argument lists:** Call `redaction.register_secrets_from_cli_args(args)` to extract and register values from `--flag=value`, `--flag value`, and `ENV_KEY=value` arguments.

Registering secrets incrementally as each config layer loads ensures that mid-load validation errors are already protected:

```python
import os

import redaction

redaction.register_secrets_from_mapping(os.environ)
redaction.register_secrets_from_mapping(loaded_config)
redaction.register_secrets_from_cli_args(user_script_args)
```

Keep three registration rules in mind:

- **Minimum length:** Values shorter than 8 characters after stripping whitespace (`_MIN_SECRET_LENGTH = 8`) and substrings of `[REDACTED]` are ignored so short words never corrupt unrelated logs.
- **URL-encoded variants:** Registration automatically adds `urllib.parse.quote(value, safe='')` when it differs from the raw value, catching percent-encoded copies in URLs.
- **Test cleanup:** Registered values persist in process memory. Always reset the registry in unit tests with `self.addCleanup(redaction.clear_registered_secrets)`.

## How to extend it

Place new rules in the narrowest module that owns the concept:

- **Key and parameter rules (`keys.py`):** Add new credential substrings to `_SENSITIVE_KEY_SUBSTRINGS`, query-only names to `_SENSITIVE_QUERY_PARAM_NAMES`, or false-positive operational names to `_NON_SECRET_KEYS` / `_NON_SECRET_KEY_SUFFIXES`.
- **Token and URL patterns (`text.py`):** Add high-precision credential regexes in `_scrub_known_patterns()` behind a cheap `in` substring guard.
- **Container traversal (`containers.py`):** Update `redact_value()` or `_collect_secrets_from_obj()`, keeping non-mutation, cycle detection, and the `_MAX_REDACTION_DEPTH` cap intact.
- **CLI and config-string parsing (`cli.py`):** Keep `redact_cli_args()` and `register_secrets_from_cli_args()` aligned on flag detection (`_FLAG_NAME_RE`, `_looks_like_cli_flag`).

Follow four invariants whenever editing this package:

1. **Stay standard-library only:** Never import third-party packages anywhere under `util/redaction/`.
2. **Keep regexes readable and linear-time:** Add a plain-English comment with a concrete example above every regex, use `re.VERBOSE` for multi-part patterns, and verify new patterns run in under 10 ms on large adversarial inputs (such as 50,000-character strings or repeated delimiters).
3. **Use neutral internal helper names:** Avoid words such as `secret`, `token`, `key`, `password`, `credential`, or `auth` in internal scrub helper names that return redacted strings, so static taint analyzers (such as CodeQL) do not treat redacted outputs as cleartext secrets.
4. **Keep tests offline and deterministic:** Write flat assertions with no loops, comprehensions, network calls, or `try`/`finally` cleanup blocks, and assemble synthetic token fixtures at runtime so static secret scanners do not trigger on test files.

Run the standalone standard-library test suite from the repository root before committing:

```bash
python3 -S -m unittest discover -s util/redaction -p '*_test.py'
```
