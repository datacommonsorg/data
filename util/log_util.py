# Copyright 2020 Google LLC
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
"""Utility functions for logging."""

from collections.abc import Mapping
from functools import wraps
import json
import logging
import os
import sys
import traceback

from absl import flags
from google.cloud.logging.handlers import StructuredLogHandler

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.append(SCRIPT_DIR)

from timer import Timer

if __package__:
    from . import redaction
else:
    import redaction

flags.DEFINE_integer('funcion_call_log_level', logging.INFO,
                     'Log level for function call logs.')

_FLAGS = flags.FLAGS


def _json_default(value) -> str:
    """Fallback JSON serializer that scrubs stringified custom objects."""
    return redaction.redact_text(str(value))


def log_struct(level: str, message: str, labels: dict):
    """Logs a structured message. In GCP Log Explorer, the labels will appear under `jsonPayload`.

    Args:
        level: Log level (e.g., "INFO", "WARNING", "ERROR").
        message: Log message.
        labels: Additional labels to include in the log.
    """
    # With Python logging lib, json is interpreted as text (populates textPayload field).
    # Using print to populate json as structured logs (populate jsonPayload field).
    # Ref: https://cloud.google.com/functions/docs/monitoring/logging#writing_structured_logs
    try:
        safe_level = redaction.redact_dict(level)
        safe_message = redaction.redact_dict(message)
        if labels is None:
            safe_labels = {}
        elif isinstance(labels, Mapping):
            redacted_labels = redaction.redact_dict(labels)
            safe_labels = (redacted_labels if isinstance(
                redacted_labels, Mapping) else {})
        else:
            safe_labels = {'labels': redaction.redact_dict(labels)}
        payload = {
            'message': safe_message,
            'severity': safe_level,
            **safe_labels,
        }
        serialized = json.dumps(payload, default=_json_default)
    except Exception as exc:
        fallback_level = 'ERROR'
        if isinstance(level, str):
            try:
                fallback_level = redaction.redact_text(level)
            except Exception:
                fallback_level = 'ERROR'
        print(
            json.dumps({
                'message':
                    (f'[REDACTED: log redaction failed ({type(exc).__name__})]'
                    ),
                'severity': fallback_level,
            }))
        return
    print(serialized)


def log_metric(log_type: str, level: str, message: str, metric_labels: dict):
    """Logs a structured message suitable for creating log-based metrics.
        In GCP Log Explorer, the labels will appear under `jsonPayload`.

        Guidelines for GCP log-based metrics:
        - Keep logging queries simple and focused.
            - More query fields might increase the chances of false negatives.
            - Filter logs by resource.type to focus on specific resources. This is auto populated by 
                GCP and does not need to be set here.
        - The same log can be used to create multiple log-based metrics, 
            especially when it contains multiple metric values (e.g. count, latency)
            - If so, metric_labels can be used as additional filtering criteria.       
    Args:
        log_type: Log type identifier; used for filtering log lines when creating log-based metrics.
            - Published as `log_type` label in structured log.
            - Use a unique log_type to filter log entries when creating log-based metrics. 
            - Reduces the number of fields required in the filtering query. This simplifies the query.
            - This method is more robust and easier to maintain than relying on labels, 
                which might be shared by other, unrelated log entries.
        level: Log level ("INFO", "WARNING", "ERROR").
        message: Log message. Provides a summary for display in the log explorer
            but should not be used for log queries or metric label derivation.  Use `metric_labels` instead.
        metric_labels: Labels for the metric. Might not be required for counter metrics when log_type alone might be sufficient.
            - Used to derive metric label values and metric value. Also used in logging queries,
                 especially when creating multiple log-based metrics from the same logs.
            - For metric labels, use scalar values (string, number, boolean) whenever possible.
            - This allows direct assignment to metric labels, avoiding the need for regular expressions.  
            - When using the same `log_type` in different parts of your code,
              maintain consistency in the labels used to guarantee correct population of log labels.
    """
    metric_labels = metric_labels or {}
    log_struct(level, message, {"log_type": log_type, **metric_labels})


def _add_redacting_filter(target) -> None:
    """Prepends SecretRedactingFilter to a logger or handler idempotently.

    Prepending ensures SecretRedactingFilter runs before CloudLoggingFilter on
    StructuredLogHandler so extra fields (labels, http_request, json_fields) are
    scrubbed as dicts before CloudLoggingFilter serializes them to JSON strings,
    and so fail-closed attribute cleanup never strips CloudLoggingFilter's
    internal formatting fields.
    """
    if any(
            isinstance(f, redaction.SecretRedactingFilter)
            for f in target.filters):
        return
    target.filters.insert(0, redaction.SecretRedactingFilter())


def install_redacting_filter() -> None:
    """Installs SecretRedactingFilter on active loggers, handlers, and lastResort."""
    root = logging.getLogger()
    _add_redacting_filter(root)
    for handler in list(root.handlers):
        _add_redacting_filter(handler)

    if logging.lastResort is not None:
        _add_redacting_filter(logging.lastResort)

    for name, logger in list(logging.Logger.manager.loggerDict.items()):
        if not isinstance(logger, logging.Logger):
            continue
        if name == 'absl':
            _add_redacting_filter(logger)
        for handler in list(logger.handlers):
            _add_redacting_filter(handler)

    absl_logging = sys.modules.get('absl.logging')
    if absl_logging is not None:
        get_handler = getattr(absl_logging, 'get_absl_handler', None)
        absl_handler = get_handler() if callable(get_handler) else None
        if absl_handler is not None:
            _add_redacting_filter(absl_handler)


def configure_cloud_logging():
    """Configure a structured log handler to send logs to stdout.

    This is the standard way to get structured logs with correct severity
    in Google Cloud environments like Cloud Run, Cloud Functions, and Batch.
    The logs are captured from stdout by the environment's logging agent.

    It also removes any existing handlers to prevent log duplication.
    """
    # Remove all existing handlers from the root logger.
    root = logging.getLogger()
    for handler in list(root.handlers):
        root.removeHandler(handler)

    # Add a handler that formats logs as JSON and sends them to stdout.
    handler = StructuredLogHandler(stream=sys.stdout)

    root.addHandler(handler)
    root.setLevel(logging.INFO)  # Set root logger level
    install_redacting_filter()


def running_on_cloud() -> bool:
    """Check if running on Cloud.
    
    Returns:
        bool: True if running on Cloud services or jobs, False otherwise.
    """
    return bool(os.getenv('K_SERVICE')) or bool(
        os.getenv('CLOUD_RUN_JOB')) or bool(os.getenv('BATCH_JOB_UID'))


def configure_logging(enable_cloud_logging: bool):
    running_on_cloud_result = running_on_cloud()
    if running_on_cloud_result:
        if enable_cloud_logging:
            configure_cloud_logging()
            logging.info("Google Cloud Logging configured.")
        else:
            if not logging.getLogger().handlers:
                logging.basicConfig()
            install_redacting_filter()
            logging.info('Not enabling cloud logging')
    else:
        if not logging.getLogger().handlers:
            logging.basicConfig()
        install_redacting_filter()
        logging.info('Not running on cloud, using default logging')


def log_function_call(func):
    """
    A decorator to log function entry and exit.

    To log a function, add the @log_function_call before it.
    Example:
      @log_function_call
      def my_function():
         ...
    """

    @wraps(func)
    def wrapper(*args, **kwargs):
        func_name = func.__name__
        log_level = logging.INFO
        if _FLAGS.is_parsed():
            log_level = _FLAGS.funcion_call_log_level
        logging.log(log_level, f"Function start: {func_name}")
        timer = Timer()
        try:
            result = func(*args, **kwargs)
            logging.log(
                log_level,
                f"Function end: {func_name}, time: {timer.time():.4f}s")
            return result
        except Exception as e:
            try:
                safe_error = redaction.redact_text(str(e))
                safe_tb = redaction.redact_text(
                    traceback.format_exc()).rstrip('\n')
            except Exception as redact_exc:
                safe_error = (f'[REDACTED: log redaction failed '
                              f'({type(redact_exc).__name__})]')
                safe_tb = safe_error
            logging.log(
                log_level - 1,
                f"Function error: {func_name}: {safe_error},"
                f" time: {timer.time():.4f}s\n{safe_tb}",
            )
            raise  # Re-raise the exception after logging

    return wrapper
