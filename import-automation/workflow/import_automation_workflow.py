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
"""Airflow DAG for Data Commons Import Automation.

Orchestrates Cloud Batch data imports, updates metadata via import-helper Cloud Run,
and triggers Spanner ingestion Cloud Workflows for staging and production.
"""

from __future__ import annotations

from datetime import datetime
from datetime import timezone
import json
import logging
import os
import re
import sys
import time
from typing import Any, Callable

from airflow.exceptions import AirflowException
from airflow.exceptions import AirflowFailException
from airflow.exceptions import AirflowSkipException
from airflow.providers.google.cloud.hooks.cloud_batch import CloudBatchHook
from airflow.providers.google.cloud.hooks.workflows import WorkflowsHook
from airflow.providers.google.cloud.sensors.workflows import WorkflowExecutionSensor
from airflow.sdk import DAG
from airflow.sdk import BaseSensorOperator
from airflow.sdk import Param
from airflow.sdk import Variable
from airflow.sdk import task
from airflow.utils.trigger_rule import TriggerRule

# Enable Jinja templating for project_id on WorkflowExecutionSensor
WorkflowExecutionSensor.template_fields = (
    *WorkflowExecutionSensor.template_fields, "project_id")

current_dir = os.path.dirname(os.path.abspath(__file__))
if current_dir not in sys.path:
    sys.path.insert(0, current_dir)
executor_dir = os.path.abspath(
    os.path.join(current_dir, "..", "executor", "app", "executor"))
if os.path.isdir(executor_dir) and executor_dir not in sys.path:
    sys.path.append(executor_dir)

from cloud_batch import DEFAULT_RESOURCES
from cloud_batch import get_gce_instance as get_gce_instance
from cloud_batch import normalize_batch_resources
from golden_verification import HumanApprovalSensor
from golden_verification import get_golden_test_imports
from golden_verification import is_golden_test_import
from golden_verification import verify_golden_tests

# -----------------------------------------------------------------------------
# Configuration & Helpers
# -----------------------------------------------------------------------------

DAG_ID = os.environ.get("IMPORT_AUTOMATION_DAG_ID", "ManualRefresh")
DEFAULT_IMAGE_URI = "us-docker.pkg.dev/datcom-ci/gcr.io/dc-import-executor:stable"

# Data Commons Platform (DCP) load stacks. Each environment has its own project.
DCP_WORKFLOW_NAME = "main-dc-ingestion-workflow"
DCP_REGION = "us-central1"
DCP_DEFAULT_PROJECTS = {
    "STAGING": "datcom-dcp-staging",
    "PROD": "datcom-dcp-prod",
}


def get_config_var(key: str, default: str = "") -> str:
    """Reads configuration from OS environment or Airflow Variable."""
    env_val = os.environ.get(key)
    if env_val:
        return env_val
    try:
        return Variable.get(key, default=default)
    except Exception:
        return default


def generate_job_id(import_name: str, timestamp: int | None = None) -> str:
    """Generates a valid RFC 1035 Cloud Batch job ID."""
    cleaned = re.sub(r"[^a-z0-9-]", "-",
                     import_name.split(":")[-1][:50].lower()).strip("-")
    job_id = f"{cleaned}-{timestamp or int(time.time())}"
    return job_id if job_id[0].isalpha() else f"job-{job_id}"[:63]


def _get_oidc_token(audience: str) -> str | None:
    """Fetches an OIDC identity token for invoking Cloud Run services."""
    from google.auth.transport.requests import Request
    req = Request()
    try:
        from google.oauth2 import id_token
        return id_token.fetch_id_token(req, audience)
    except Exception:
        try:
            import google.auth
            creds, _ = google.auth.default()
            creds.refresh(req)
            return getattr(creds, "id_token", None) or getattr(
                creds, "token", None)
        except Exception as ex:
            logging.error("OIDC token fetch failed: %s", ex)
            return None


def _make_http_post(url: str,
                    body: dict[str, Any],
                    timeout: int = 60) -> dict[str, Any]:
    """Posts JSON payload to an authenticated Cloud Run endpoint with retries."""
    import requests
    from requests.adapters import HTTPAdapter
    from urllib3.util import Retry

    headers = {"Content-Type": "application/json"}
    token = _get_oidc_token(url)
    if token:
        headers["Authorization"] = f"Bearer {token}"

    session = requests.Session()
    retries = Retry(total=3,
                    backoff_factor=2,
                    status_forcelist=[500, 502, 503, 504])
    session.mount("https://", HTTPAdapter(max_retries=retries))

    resp = session.post(url, json=body, headers=headers, timeout=timeout)
    resp.raise_for_status()
    return resp.json() if resp.content else {}


def _report_import_failure(
    helper_url: str,
    job_id: str,
    import_name: str,
    bucket: str,
    exec_time: int,
    status: str = "FAILURE",
) -> None:
    """Notifies import-helper of a batch job failure to update BigQuery metadata."""
    try:
        _make_http_post(
            f"{helper_url}/imports/status", {
                "jobId":
                    job_id,
                "executionTime":
                    exec_time,
                "imports": [{
                    "importName":
                        import_name,
                    "status":
                        status,
                    "latestVersion":
                        f"gs://{bucket}/{import_name.replace(':', '/')}"
                }],
            })
    except Exception as e:
        logging.error("Failed reporting import failure: %s", e)


# -----------------------------------------------------------------------------
# Cloud Batch Job Spec & TaskFlow Operator
# -----------------------------------------------------------------------------


def _build_batch_job_spec(
    image_uri: str,
    import_name: str,
    import_config: str,
    job_id: str,
    resources: dict[str, Any],
    gcs_mount_bucket: str,
    gcs_mount_path: str = "/tmp/gcs",
    entrypoint: str | None = None,
    commands: list[str] | None = None,
) -> dict[str, Any]:
    """Builds a dictionary-based Cloud Batch job descriptor."""
    sa_email = get_config_var("CLOUD_BATCH_SERVICE_ACCOUNT")
    container_spec: dict[str, Any] = {
        "imageUri":
            image_uri,
        "commands":
            commands if commands is not None else [
                f"--import_name={import_name}",
                f"--import_config={import_config}",
            ],
    }
    if entrypoint:
        container_spec["entrypoint"] = entrypoint
    task_spec = {
        "runnables": [{
            "container": container_spec,
            "environment": {
                "variables": {
                    "IMPORT_NAME": import_name,
                    "BATCH_JOB_NAME": job_id
                }
            },
        }],
        "computeResource": {
            "cpuMilli": int(resources.get("cpu", 8000)),
            "memoryMib": int(resources.get("memory", 32768))
        },
        **({
            "volumes": [{
                "gcs": {
                    "remotePath": gcs_mount_bucket
                },
                "mountPath": gcs_mount_path
            }]
        } if gcs_mount_bucket else {}),
    }
    policy = {
        "instances": [{
            "policy": {
                "machineType": str(resources.get("machine", "n2-standard-8")),
                "provisioningModel": "STANDARD",
                "bootDisk": {
                    "image":
                        "projects/debian-cloud/global/images/family/debian-12",
                    "sizeGb":
                        int(resources.get("disk", 100))
                },
            },
            "installOpsAgent": True,
        }],
        **({
            "serviceAccount": {
                "email": sa_email
            }
        } if sa_email else {}),
    }
    return {
        "taskGroups": [{
            "taskSpec": task_spec,
            "taskCount": 1,
            "parallelism": 1
        }],
        "allocationPolicy": policy,
        "logsPolicy": {
            "destination": "CLOUD_LOGGING"
        },
    }


_BATCH_STATE_BY_INT = {
    0: "STATE_UNSPECIFIED",
    1: "QUEUED",
    2: "SCHEDULED",
    3: "RUNNING",
    4: "SUCCEEDED",
    5: "FAILED",
    6: "DELETION_IN_PROGRESS",
    7: "CANCELLATION_IN_PROGRESS",
    8: "CANCELLED",
}
_BATCH_TERMINAL_FAILURE_STATES = frozenset({
    "FAILED",
    "DELETION_IN_PROGRESS",
    "CANCELLATION_IN_PROGRESS",
    "CANCELLED",
})


def _get_batch_job_state(job: Any) -> str:
    """Extracts normalized uppercase state name from a Cloud Batch Job object."""
    status = getattr(job, "status", None)
    state = getattr(status, "state", None) if status is not None else None
    if state is None and isinstance(job, dict):
        state = (job.get("status") or {}).get("state")
    if state is None:
        return "STATE_UNSPECIFIED"
    name = getattr(state, "name", None)
    if isinstance(name, str) and name:
        return name.upper()
    if isinstance(state, int) and state in _BATCH_STATE_BY_INT:
        return _BATCH_STATE_BY_INT[state]
    if isinstance(state, str) and state:
        s = state.strip().upper()
        if s.startswith("STATE."):
            s = s.split(".", 1)[1]
        return s
    return str(state).upper()


def _is_not_found_error(exc: Exception) -> bool:
    """Returns True if exc represents a 404 NotFound error from Cloud Batch."""
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if code == 404:
        return True
    cls_name = type(exc).__name__
    msg = str(exc)
    return "NotFound" in cls_name or "404" in msg or "not found" in msg.lower()


def _is_already_exists_error(exc: Exception) -> bool:
    """Returns True if exc represents a 409 AlreadyExists error from Cloud Batch."""
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if code == 409:
        return True
    cls_name = type(exc).__name__
    msg = str(exc)
    return ("AlreadyExists" in cls_name or "409" in msg or
            "already exists" in msg.lower())


def _compute_batch_exec_time(
    job: Any,
    context: dict[str, Any],
    fallback_start_time: float,
) -> int:
    """Computes total elapsed seconds for a Cloud Batch job across reschedule pokes."""
    if job is not None:
        for attr in ("create_time", "createTime"):
            ct = getattr(job, attr, None)
            if ct is not None and hasattr(ct, "timestamp"):
                try:
                    ts = ct.timestamp()
                    if isinstance(ts, (int, float)):
                        return max(0, int(time.time() - ts))
                except Exception:
                    pass
    dag_run = context.get("dag_run")
    start_dt = getattr(dag_run, "start_date", None) if dag_run else None
    if start_dt is not None and hasattr(start_dt, "timestamp"):
        try:
            ts = start_dt.timestamp()
            if isinstance(ts, (int, float)):
                return max(0, int(time.time() - ts))
        except Exception:
            pass
    return max(0, int(time.time() - fallback_start_time))


class CloudBatchImportSensor(BaseSensorOperator):
    """Submits and polls a Google Cloud Batch import or validation job in reschedule mode.

    Running in ``mode="reschedule"`` ensures each poke executes quickly and releases
    the Celery worker slot between checks. This prevents long-running imports (>6h)
    from exceeding the Redis Celery ``visibility_timeout`` (21,600s) and failing
    with ``ServerResponseError: Invalid auth token`` on redelivery.
    """

    template_fields = ("import_name",)

    def __init__(
        self,
        import_name: str = "",
        gcp_conn_id: str = "google_cloud_default",
        mode: str = "reschedule",
        poke_interval: int = 300,
        timeout: int = 604800,
        is_validation: bool = False,
        **kwargs: Any,
    ):
        super().__init__(
            mode=mode,
            poke_interval=poke_interval,
            timeout=timeout,
            **kwargs,
        )
        self.import_name = import_name
        self.gcp_conn_id = gcp_conn_id
        self.is_validation = is_validation
        self._job_result: dict[str, Any] = {}

    def poke(self, context: dict[str, Any]) -> bool:
        cfg = resolve_workflow_context(context,
                                       default_import_name=self.import_name)
        if self.is_validation:
            if cfg["skipImportJob"] or cfg.get("skipValidationJob"):
                logging.info(
                    "Skipping Cloud Batch validation job (skipImportJob=%s, skipValidationJob=%s).",
                    cfg["skipImportJob"],
                    cfg.get("skipValidationJob"),
                )
                raise AirflowSkipException(
                    "Validation job skipped by configuration.")
            job_id = cfg["validationJobId"]
            job_label = "validation"
        else:
            if cfg["skipImportJob"]:
                logging.info(
                    "skipImportJob is True; skipping Cloud Batch import job.")
                raise AirflowSkipException(
                    "Import job skipped by configuration (skipImportJob=True).")
            job_id = cfg["jobId"]
            job_label = "import"

        hook = CloudBatchHook(gcp_conn_id=self.gcp_conn_id)
        job_resource_name = (
            f"projects/{cfg['projectId']}/locations/{cfg['region']}/jobs/{job_id}"
        )
        poke_start_time = time.time()
        job = None

        try:
            try:
                job = hook.get_conn().get_job(name=job_resource_name)
            except Exception as get_err:
                if not _is_not_found_error(get_err):
                    raise
                if self.is_validation:
                    val_commands = [
                        "/data/import-automation/validator/main.py",
                        f"--import_name={cfg['importName']}",
                        f"--import_config={cfg['importConfig']}",
                        "--run_bq_differ",
                    ]
                    job_spec = _build_batch_job_spec(
                        cfg["imageUri"],
                        cfg["importName"],
                        cfg["importConfig"],
                        job_id,
                        cfg["resources"],
                        cfg["gcsMountBucket"],
                        cfg["gcsMountPath"],
                        entrypoint="python",
                        commands=val_commands,
                    )
                else:
                    job_spec = _build_batch_job_spec(
                        cfg["imageUri"],
                        cfg["importName"],
                        cfg["batchImportConfig"],
                        job_id,
                        cfg["resources"],
                        cfg["gcsMountBucket"],
                        cfg["gcsMountPath"],
                    )
                logging.info(
                    "Submitting Cloud Batch %s job '%s' (%s, %s)...",
                    job_label,
                    job_id,
                    cfg["projectId"],
                    cfg["region"],
                )
                try:
                    job = hook.submit_batch_job(
                        job_name=job_id,
                        job=job_spec,
                        region=cfg["region"],
                        project_id=cfg["projectId"],
                    )
                except Exception as submit_err:
                    if _is_already_exists_error(submit_err):
                        logging.info(
                            "Cloud Batch %s job '%s' already exists; fetching status.",
                            job_label,
                            job_id,
                        )
                        job = hook.get_conn().get_job(name=job_resource_name)
                    else:
                        raise

            job_name_attr = getattr(job, "name", None)
            if isinstance(job_name_attr, str) and job_name_attr:
                job_resource_name = job_name_attr

            state = _get_batch_job_state(job)
            if state == "SUCCEEDED":
                exec_time = _compute_batch_exec_time(job, context,
                                                     poke_start_time)
                logging.info("Cloud Batch %s job '%s' succeeded in %ss.",
                             job_label, job_id, exec_time)
                self._job_result = {
                    "status": "SUCCESS",
                    "jobId": job_id,
                    "name": job_resource_name,
                    "executionTime": exec_time,
                    "result": str(job),
                }
                return True

            if state in _BATCH_TERMINAL_FAILURE_STATES:
                status_events = getattr(getattr(job, "status", None),
                                        "status_events", None) or []
                event_desc = "; ".join(
                    getattr(ev, "description", str(ev))
                    for ev in status_events[-3:])
                detail = f" (events: {event_desc})" if event_desc else ""
                raise RuntimeError(
                    f"Cloud Batch {job_label} job '{job_id}' entered terminal state {state}{detail}"
                )

            logging.info(
                "Cloud Batch %s job '%s' is in state %s; rescheduling next check in %ss.",
                job_label,
                job_id,
                state,
                self.poke_interval,
            )
            return False
        except Exception as e:
            exec_time = _compute_batch_exec_time(job, context, poke_start_time)
            helper_url = cfg["helperUrlFn"](cfg["importHelperService"], "")
            failure_status = "VALIDATION" if self.is_validation else "FAILURE"
            _report_import_failure(
                helper_url,
                job_id,
                cfg["importName"],
                cfg["gcsImportBucket"],
                exec_time,
                status=failure_status,
            )
            raise AirflowException(
                f"Cloud Batch {job_label} job failed: {e}") from e

    def execute(self, context: dict[str, Any]) -> dict[str, Any]:
        super().execute(context)
        if self._job_result:
            return self._job_result
        cfg = resolve_workflow_context(context,
                                       default_import_name=self.import_name)
        job_id = cfg["validationJobId"] if self.is_validation else cfg["jobId"]
        return {
            "status":
                "SUCCESS",
            "jobId":
                job_id,
            "name":
                f"projects/{cfg['projectId']}/locations/{cfg['region']}/jobs/{job_id}",
            "executionTime":
                0,
            "result":
                "",
        }


def run_import_job(
    import_name: str = "",
    task_id: str = "run_import_job",
    **kwargs: Any,
) -> CloudBatchImportSensor:
    """Creates a reschedule-mode sensor that submits and monitors a Cloud Batch import job."""
    return CloudBatchImportSensor(
        task_id=task_id,
        import_name=import_name,
        **kwargs,
    )


def _run_import_job_fn(import_name: str = "", **context: Any) -> dict[str, Any]:
    sensor = CloudBatchImportSensor(
        task_id="run_import_job",
        import_name=import_name,
    )
    if not sensor.poke(context):
        cfg = resolve_workflow_context(context, default_import_name=import_name)
        return {
            "status": "RUNNING",
            "jobId": cfg["jobId"],
        }
    return sensor._job_result


run_import_job.function = _run_import_job_fn  # type: ignore[attr-defined]


def run_validation_job(
    import_name: str = "",
    task_id: str = "run_validation_job",
    **kwargs: Any,
) -> CloudBatchImportSensor:
    """Creates a reschedule-mode sensor that submits and monitors a Cloud Batch validation job."""
    return CloudBatchImportSensor(
        task_id=task_id,
        import_name=import_name,
        is_validation=True,
        **kwargs,
    )


def _run_validation_job_fn(import_name: str = "",
                           **context: Any) -> dict[str, Any]:
    sensor = CloudBatchImportSensor(
        task_id="run_validation_job",
        import_name=import_name,
        is_validation=True,
    )
    if not sensor.poke(context):
        cfg = resolve_workflow_context(context, default_import_name=import_name)
        return {
            "status": "RUNNING",
            "jobId": cfg["validationJobId"],
        }
    return sensor._job_result


run_validation_job.function = _run_validation_job_fn  # type: ignore[attr-defined]

# -----------------------------------------------------------------------------
# Cloud Workflows & Ingestion Helpers
# -----------------------------------------------------------------------------


def update_import_version_helper(cfg: dict[str, Any]) -> dict[str, Any]:
    """Updates import version once in prod import-helper-service and returns importEntry."""
    import_helper_url = cfg["helperUrlFn"](cfg["importHelperService"], "")
    comment = f"import-workflow:{cfg['runId']}"
    if cfg.get("comment"):
        comment = f"{comment} {cfg['comment']}"
    version_res = _make_http_post(
        f"{import_helper_url}/imports/version", {
            "imports": [cfg["importName"]],
            "version": cfg.get("version") or "STAGING",
            "override": bool(cfg.get("overrideVersion", False)),
            "comment": comment,
        })

    imports_res = version_res.get("imports", [])
    if not imports_res or imports_res[0].get("status") not in (
            "STAGING",
            "SKIP",
            "INACTIVE",
    ):
        msg = version_res.get("message",
                              "Status not STAGING, SKIP, or INACTIVE")
        logging.info(
            "Import status is not STAGING, SKIP, or INACTIVE (%s); skipping Spanner ingestion.",
            msg)
        return {"status": "SKIPPED", "message": f"Skipped: {msg}"}

    target = imports_res[0]
    import_entry = {
        "importName":
            target.get("importName", cfg["importName"]).split(":")[-1],
        "latestVersion":
            target.get("latestVersion", ""),
    }
    return {
        "status": target.get("status", "STAGING"),
        "importEntry": import_entry,
        "message": version_res.get("message", ""),
    }


def _uses_dcp(environment: str, import_name: str) -> bool:
    """Returns True if an import's loads go to DCP in an environment.

    The DCP_IMPORTS_STAGING and DCP_IMPORTS_PROD variables hold a comma-separated list
    of import names, or '*' for all of them. They're empty by default.
    """
    names = [
        name.strip().split(":")[-1]
        for name in get_config_var(f"DCP_IMPORTS_{environment}").split(",")
        if name.strip()
    ]
    return "*" in names or import_name.split(":")[-1] in names


def _start_dcp_workflow(cfg: dict[str, Any], environment: str,
                        import_entry: dict[str, str]) -> str:
    """Starts DCP's load workflow and returns the name of the execution.

    The workflow checks whether the version is already loaded. If it is, the execution
    succeeds without loading anything.
    """
    argument: dict[str, Any] = {
        "importList": [import_entry],
        "forceIngestion": cfg.get("forceIngestion", False),
        "skipDelete": cfg.get("skipDeleteData", False),
    }
    if cfg.get("dryRunIngestion"):
        argument["mode"] = "DRY_RUN"
    execution = WorkflowsHook().create_execution(
        workflow_id=DCP_WORKFLOW_NAME,
        location=DCP_REGION,
        project_id=get_config_var(f"DCP_PROJECT_{environment}",
                                  DCP_DEFAULT_PROJECTS[environment]),
        execution={"argument": json.dumps(argument)},
    )
    return execution.name


def _submitted_result(cfg: dict[str, Any], exec_name: str) -> dict[str, Any]:
    """Describes a started execution in the form the wait sensors need."""
    parts = exec_name.split("/")
    # Cloud Workflows execution format: projects/{project}/locations/{location}/workflows/{workflow}/executions/{execution_id}
    project_id = parts[1] if len(parts) >= 2 else cfg["projectId"]
    location = parts[3] if len(parts) >= 4 else cfg["region"]
    workflow_id = parts[5] if len(parts) >= 6 else cfg["spannerWorkflowName"]
    execution_id = parts[7] if len(parts) >= 8 else ""

    return {
        "status": "SUBMITTED",
        "executionName": exec_name,
        "projectId": project_id,
        "location": location,
        "workflowId": workflow_id,
        "executionId": execution_id,
    }


def trigger_environment_ingestion(
    cfg: dict[str, Any],
    env_suffix: str,
    import_entry: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Triggers Spanner ingestion for the target environment.

    Imports that are set to use DCP start its workflow directly. The rest go through
    ingestion-helper.
    """
    if not import_entry:
        version_res = update_import_version_helper(cfg)
        if version_res.get("status") == "SKIPPED":
            return version_res
        import_entry = version_res["importEntry"]

    environment = "STAGING" if env_suffix == "-staging" else "PROD"
    if _uses_dcp(environment, import_entry["importName"]):
        exec_name = _start_dcp_workflow(cfg, environment, import_entry)
        logging.info("Started DCP workflow execution: %s", exec_name)
        return _submitted_result(cfg, exec_name)

    ingestion_helper_url = cfg["helperUrlFn"](cfg["ingestionHelperService"],
                                              env_suffix)

    ingest_res = _make_http_post(
        f"{ingestion_helper_url}/imports/ingest", {
            "importList": [import_entry],
            "dryRun": cfg.get("dryRunIngestion", False),
            "forceIngestion": cfg.get("forceIngestion", False),
            "skipDelete": cfg.get("skipDeleteData", False),
        })

    if ingest_res.get("status") == "SKIPPED":
        logging.info("Ingestion helper skipped ingestion: %s",
                     ingest_res.get("message"))
        return {
            "status": "SKIPPED",
            "message": ingest_res.get("message", "Skipped")
        }

    if ingest_res.get("status") != "SUBMITTED":
        raise RuntimeError(
            f"Ingestion helper returned unexpected status: {ingest_res.get('status')}"
        )

    exec_name = ingest_res.get("executionName", "")
    if not exec_name:
        raise RuntimeError(
            "Ingestion helper returned status 'SUBMITTED' but executionName was empty."
        )

    logging.info("Triggered ingestion workflow execution: %s", exec_name)
    return _submitted_result(cfg, exec_name)


# -----------------------------------------------------------------------------
# Workflow Context Resolver
# -----------------------------------------------------------------------------


def _is_true(val: Any) -> bool:
    """Returns True if val is boolean True or the case-insensitive string 'true'."""
    return val is True or str(val).lower() == "true"


def resolve_workflow_context(context: dict[str, Any],
                             default_import_name: str = "") -> dict[str, Any]:
    """Normalizes runtime parameters, environment variables, and fallback defaults."""
    dag_run, dag = context.get("dag_run"), context.get("dag")
    conf = dag_run.conf if dag_run and dag_run.conf else {}
    params = context.get("params") or {}
    dag_params = getattr(dag, "params", {}) if dag else {}

    def get_val(key: str, default: Any = None) -> Any:
        for src in (conf, params, dag_params):
            if hasattr(src, "get"):
                v = src.get(key)
                if v is not None and v != "":
                    if hasattr(v, "value"):
                        return v.value
                    return getattr(v, "default", v)
        return default

    def cfg_val(key: str, default: str, *env_keys: str) -> str:
        v = get_val(key)
        if v:
            return str(v)
        for ek in env_keys:
            ev = get_config_var(ek)
            if ev:
                return ev
        return default

    def to_bool(key: str, default: bool = False) -> bool:
        v = get_val(key, default)
        return _is_true(v)

    import_name = get_val("importName", default_import_name) or getattr(
        dag, "dag_id", "")
    if not import_name:
        raise ValueError(
            "Parameter 'importName' is required to execute the import workflow."
        )

    project_id = cfg_val("projectId", "datcom-ci", "GCP_PROJECT_ID",
                         "PROJECT_ID")
    region = cfg_val("region", "us-central1", "CLOUD_BATCH_REGION", "LOCATION")
    default_proj_num = "965988403328" if project_id == "datcom-import-automation-prod" else "879489846695"
    project_number = cfg_val("projectNumber", default_proj_num,
                             "PROJECT_NUMBER")
    gcs_mount_bucket = cfg_val("gcsMountBucket", "datcom-ci-test",
                               "GCS_MOUNT_BUCKET")
    gcs_import_bucket = cfg_val("gcsImportBucket", "datcom-ci-test",
                                "GCS_BUCKET_ID")
    import_helper = cfg_val("importHelperService", "import-helper-service",
                            "IMPORT_HELPER_SERVICE")
    ingestion_helper = cfg_val("ingestionHelperService",
                               "ingestion-helper-service",
                               "INGESTION_HELPER_SERVICE")
    spanner_workflow = cfg_val("spannerWorkflowName",
                               "spanner-ingestion-workflow",
                               "SPANNER_INGESTION_WORKFLOW_NAME")

    default_import_config: dict[str, Any] = {
        "gcp_project_id": project_id,
        "gcs_project_id": project_id,
        "storage_prod_bucket_name": gcs_import_bucket,
        "gcs_bucket_volume_mount": gcs_mount_bucket,
    }
    import_config = get_val("importConfig")
    if not import_config or import_config == "{}":
        import_config_dict = dict(default_import_config)
    elif isinstance(import_config, str):
        try:
            parsed_cfg = json.loads(import_config)
            import_config_dict = {
                **default_import_config,
                **(parsed_cfg if isinstance(parsed_cfg, dict) else {}),
            }
        except Exception:
            import_config_dict = dict(default_import_config)
    elif isinstance(import_config, dict):
        import_config_dict = {**default_import_config, **import_config}
    else:
        import_config_dict = dict(default_import_config)

    raw_invoke_val = import_config_dict.get("invoke_import_validation", True)
    skip_validation_job = (raw_invoke_val is False or
                           str(raw_invoke_val).lower() == "false")
    skip_staging_cfg = _is_true(
        import_config_dict.get("skip_staging_ingestion", False))
    skip_prod_cfg = _is_true(
        import_config_dict.get("skip_prod_ingestion", False))
    skip_delete_cfg = _is_true(import_config_dict.get("skip_delete_data",
                                                      False))
    if "skipStagingIngestion" in conf:
        skip_staging_ingestion = _is_true(conf["skipStagingIngestion"])
    else:
        skip_staging_ingestion = (to_bool("skipStagingIngestion") or
                                  skip_staging_cfg)
    if "skipProdIngestion" in conf:
        skip_prod_ingestion = _is_true(conf["skipProdIngestion"])
    else:
        skip_prod_ingestion = to_bool("skipProdIngestion") or skip_prod_cfg
    if "skipDeleteData" in conf:
        skip_delete_data = _is_true(conf["skipDeleteData"])
    else:
        skip_delete_data = to_bool("skipDeleteData") or skip_delete_cfg
    batch_config_dict = dict(import_config_dict)
    batch_config_dict["invoke_import_validation"] = False
    batch_config_dict["invoke_differ_tool"] = False

    import_config_str = json.dumps(import_config_dict)
    batch_import_config_str = json.dumps(batch_config_dict)

    exec_dt = (context.get("logical_date") or
               getattr(dag_run, "logical_date", None) or
               getattr(dag_run, "run_after", None) or
               getattr(dag_run, "start_date", None))
    run_ts = int(exec_dt.timestamp()) if exec_dt else int(time.time())
    run_id = dag_run.run_id if dag_run else f"manual__{datetime.now(timezone.utc).isoformat()}"
    job_id = get_val("jobId") or generate_job_id(import_name, run_ts)
    validation_job_id = (get_val("validationJobId") or
                         get_val("validationJobName") or
                         f"{job_id[:58].rstrip('-')}-val")

    def helper_url(service_name: str, suffix: str = "") -> str:
        svc = f"{service_name}{suffix}"
        return f"https://{svc}-{project_number}.{region}.run.app" if project_number else f"https://{svc}.{region}.run.app"

    return {
        "projectId":
            project_id,
        "region":
            region,
        "projectNumber":
            project_number,
        "importName":
            import_name,
        "jobId":
            job_id,
        "validationJobId":
            validation_job_id,
        "validationJobName":
            validation_job_id,
        "imageUri":
            get_val("imageUri", DEFAULT_IMAGE_URI),
        "importConfig":
            import_config_str,
        "batchImportConfig":
            batch_import_config_str,
        "gcsMountBucket":
            gcs_mount_bucket,
        "gcsImportBucket":
            gcs_import_bucket,
        "gcsMountPath":
            get_val("gcsMountPath", "/tmp/gcs"),
        "helperUrlFn":
            helper_url,
        "importHelperService":
            import_helper,
        "ingestionHelperService":
            ingestion_helper,
        "spannerWorkflowName":
            spanner_workflow,
        "skipImportJob":
            to_bool("skipImportJob"),
        "skipValidationJob":
            to_bool("skipImportJob") or to_bool("skipValidationJob")
            or skip_validation_job,
        "skipStagingIngestion":
            skip_staging_ingestion,
        "skipProdIngestion":
            skip_prod_ingestion,
        "skipDeleteData":
            skip_delete_data,
        "dryRunIngestion":
            to_bool("dryRunIngestion"),
        "forceIngestion":
            to_bool("forceIngestion"),
        "version":
            get_val("version", "STAGING"),
        "overrideVersion":
            to_bool("overrideVersion") or to_bool("override"),
        "comment":
            get_val("comment", ""),
        "resources": {
            **DEFAULT_RESOURCES,
            **(get_val("resources")
               if isinstance(get_val("resources"), dict) else {}),
        },
        "runId":
            run_id,
    }


# -----------------------------------------------------------------------------
# Airflow Tasks
# -----------------------------------------------------------------------------


@task(task_id="update_import_version", trigger_rule=TriggerRule.NONE_FAILED)
def update_import_version(**context) -> dict[str, Any]:
    """Updates import version once in prod import-helper-service."""
    cfg = resolve_workflow_context(context)
    return update_import_version_helper(cfg)


@task(task_id="trigger_staging_ingestion")
def trigger_staging_ingestion(**context) -> dict[str, Any]:
    """Triggers staging Spanner ingestion via ingestion-helper."""
    cfg = resolve_workflow_context(context)
    ti = context.get("ti")
    if cfg["skipStagingIngestion"]:
        if ti:
            ti.xcom_push(
                key="return_value",
                value={
                    "status": "SKIPPED",
                    "message": "Staging ingestion skipped",
                },
            )
        raise AirflowSkipException(
            "Staging ingestion skipped by configuration (skipStagingIngestion=True)."
        )

    version_res = ti.xcom_pull(task_ids="update_import_version") if ti else None
    if isinstance(version_res, dict) and version_res.get("status") == "SKIPPED":
        if ti:
            ti.xcom_push(
                key="return_value",
                value={
                    "status": "SKIPPED",
                    "message": version_res.get("message", "Skipped"),
                },
            )
        raise AirflowSkipException(
            f"Staging ingestion skipped: {version_res.get('message', 'Skipped')}"
        )

    import_entry = version_res.get("importEntry") if isinstance(
        version_res, dict) else None
    res = trigger_environment_ingestion(cfg,
                                        env_suffix="-staging",
                                        import_entry=import_entry)
    if res.get("status") == "SKIPPED":
        if ti:
            ti.xcom_push(key="return_value", value=res)
        raise AirflowSkipException(
            f"Staging ingestion skipped: {res.get('message', 'Skipped')}")

    return res


@task(task_id="trigger_prod_ingestion", trigger_rule=TriggerRule.NONE_FAILED)
def trigger_prod_ingestion(**context) -> dict[str, Any]:
    """Triggers prod Spanner ingestion via ingestion-helper."""
    cfg = resolve_workflow_context(context)
    ti = context.get("ti")
    version_res = ti.xcom_pull(task_ids="update_import_version") if ti else None
    staging_res = ti.xcom_pull(
        task_ids="trigger_staging_ingestion") if ti else None

    def _skip_prod(message: str) -> None:
        res = {"status": "SKIPPED", "message": message}
        if ti:
            ti.xcom_push(key="return_value", value=res)
        raise AirflowSkipException(f"Production ingestion skipped: {message}")

    if isinstance(version_res, dict) and version_res.get("status") == "SKIPPED":
        _skip_prod(version_res.get("message", "Import version skipped"))

    # Check if an upstream golden test verification or pre-prod gate reported failure
    for gate_task_id in ("verify_golden_tests", "verify_schema_golden_gate",
                         "pre_prod_gate"):
        gate_res = ti.xcom_pull(task_ids=gate_task_id) if ti else None
        if isinstance(gate_res,
                      dict) and gate_res.get("status") in ("FAILURE", "FAILED"):
            logging.error(
                "Pre-prod gate '%s' failed: %s. Blocking production promotion.",
                gate_task_id, gate_res)
            res = {
                "status":
                    "BLOCKED",
                "message":
                    f"Blocked by pre-prod gate {gate_task_id}: {gate_res.get('message', 'FAILURE')}"
            }
            if ti:
                ti.xcom_push(key="return_value", value=res)
                raise AirflowSkipException(res["message"])
            return res

    if cfg["skipProdIngestion"]:
        logging.info(
            "skipProdIngestion is True; skipping production ingestion.")
        _skip_prod("Production ingestion skipped")

    if not cfg["skipStagingIngestion"] and (
            not isinstance(staging_res, dict) or staging_res.get("status")
            not in ("SUBMITTED", "SUCCESS", "SKIPPED")):
        logging.info(
            "Staging ingestion was not triggered or was skipped; skipping production ingestion."
        )
        _skip_prod("Staging was not executed; skipping production ingestion.")

    import_entry = version_res.get("importEntry") if isinstance(
        version_res, dict) else None
    res = trigger_environment_ingestion(cfg,
                                        env_suffix="",
                                        import_entry=import_entry)
    if res.get("status") == "SKIPPED":
        _skip_prod(res.get("message", "Skipped"))

    return res


@task(task_id="workflow_summary", trigger_rule=TriggerRule.NONE_FAILED)
def workflow_summary(**context) -> dict[str, Any]:
    """Aggregates workflow outputs and fails the DAG run if any upstream task failed."""
    cfg, ti = resolve_workflow_context(context), context.get("ti")
    default_res = {"status": "SKIPPED"}
    dag = context.get("dag")
    dag_task_ids = set(
        dag.task_ids) if dag and hasattr(dag, "task_ids") else None
    has_golden = (("verify_golden_tests" in dag_task_ids) if dag_task_ids
                  is not None else is_golden_test_import(cfg["importName"]))
    has_validation = bool(dag_task_ids and "run_validation_job" in dag_task_ids)
    stages = [
        ("import", "run_import_job"),
        *([("validation", "run_validation_job")] if has_validation else []),
        ("version", "update_import_version"),
        ("staging_trigger", "trigger_staging_ingestion"),
        ("staging_wait", "wait_staging_ingestion"),
        *([
            ("golden_check", "verify_golden_tests"),
            ("human_approval", "await_human_approval"),
        ] if has_golden else []),
        ("prod", "trigger_prod_ingestion"),
        ("prod_wait", "wait_prod_ingestion"),
    ]
    results = {
        name:
            default_res if val is None else (val if isinstance(val, dict) else {
                "status": "SUCCESS",
                "result": val
            }) for name, tid in stages
        for val in [(ti.xcom_pull(task_ids=tid) if ti else default_res)]
    }
    for gate_task_id in ("verify_schema_golden_gate", "pre_prod_gate"):
        gate_val = ti.xcom_pull(task_ids=gate_task_id) if ti else None
        if gate_val is not None:
            results[gate_task_id] = gate_val if isinstance(
                gate_val, dict) else {
                    "status": "SUCCESS",
                    "result": gate_val
                }

    summary = {
        "jobId": cfg["jobId"],
        "importName": cfg["importName"],
        **results
    }
    logging.info("Workflow summary: %s", json.dumps(summary, indent=2))

    failed = [
        f"{k} ({v.get('status')})" for k, v in results.items()
        if isinstance(v, dict) and v.get("status") in ("FAILURE", "FAILED")
    ]
    if not failed and ti is not None and (
            dag_task_ids is None or "trigger_prod_ingestion" in dag_task_ids):
        if ti.xcom_pull(task_ids="trigger_prod_ingestion") is None:
            failed.append("prod (upstream_failed or failed)")
    if failed:
        error_msg = f"Workflow failed in upstream stage(s): {', '.join(dict.fromkeys(failed))}"
        logging.error(error_msg)
        raise AirflowFailException(error_msg)

    return summary


# -----------------------------------------------------------------------------
# DAG Factory
# -----------------------------------------------------------------------------

default_args = {
    "owner": "data-commons",
    "depends_on_past": False,
    "retries": 0,
    "email_on_failure": False,
    "email_on_retry": False,
}

base_dag_params = {
    "importName":
        Param(default="", type="string", description="Full import name"),
    "imageUri":
        Param(default=DEFAULT_IMAGE_URI,
              type="string",
              description="Executor container image"),
    "importConfig":
        Param(default={},
              type=["null", "string", "object"],
              description="Import configuration JSON"),
    "skipImportJob":
        Param(default=False,
              type="boolean",
              description="Skip Batch import job"),
    "skipStagingIngestion":
        Param(default=False,
              type="boolean",
              description="Skip staging ingestion"),
    "skipProdIngestion":
        Param(default=False, type="boolean", description="Skip prod ingestion"),
    "skipDeleteData":
        Param(
            default=False,
            type="boolean",
            description="Skip deleting existing data during Spanner ingestion"),
    "resources":
        Param(default=DEFAULT_RESOURCES,
              type="object",
              description="Batch job resources"),
}

golden_dag_params = {
    "runGoldenTests":
        Param(default=False,
              type="boolean",
              description="Force staging golden verification gate"),
    "skipGoldenTests":
        Param(default=False,
              type="boolean",
              description="Skip staging golden verification gate"),
    "goldenTestTriggerId":
        Param(default="",
              type=["null", "string"],
              description="Cloud Build trigger ID override"),
    "goldenTestBranch":
        Param(default="master",
              type="string",
              description="Cloud Build branch override"),
    "goldenTestProjectId":
        Param(default="datcom-ci",
              type="string",
              description="Cloud Build project ID override"),
    "goldenDiffBucket":
        Param(default="datcom-ci-test",
              type="string",
              description="GCS bucket containing golden diff summaries"),
    "autoApproveGoldenDiff":
        Param(
            default=False,
            type="boolean",
            description=
            "Auto-approve staging golden diffs without waiting for human input"
        ),
}

dag_params = {
    **base_dag_params,
    **golden_dag_params,
}


def build_dag(
    dag_id: str = DAG_ID,
    schedule: str | None = None,
    import_name: str = "",
    curator_emails: list[str] | None = None,
    config_override: dict[str, Any] | None = None,
    resource_limits: dict[str, Any] | None = None,
    extra_tags: list[str] | None = None,
    is_paused_upon_creation: bool | None = None,
    pre_prod_gate_factory: Callable[[], Any] | None = None,
    golden_test_allowlist: set[str] | None = None,
) -> DAG | None:
    """Builds and returns an Airflow DAG instance for import automation."""
    cfg_override = config_override if isinstance(config_override, dict) else {}
    if _is_true(cfg_override.get("exclude_import_workflow", False)):
        return None

    allowlist = golden_test_allowlist if golden_test_allowlist is not None else get_golden_test_imports(
    )
    has_golden_check = (is_golden_test_import(import_name, allowlist=allowlist)
                        or is_golden_test_import(dag_id, allowlist=allowlist))

    skip_staging_default = _is_true(
        cfg_override.get("skip_staging_ingestion", False))
    skip_prod_default = _is_true(cfg_override.get("skip_prod_ingestion", False))
    skip_delete_default = _is_true(cfg_override.get("skip_delete_data", False))
    disable_workflow = _is_true(
        cfg_override.get("disable_import_workflow", False))
    if is_paused_upon_creation is None:
        paused_upon_creation = disable_workflow
    else:
        paused_upon_creation = bool(is_paused_upon_creation) or disable_workflow

    params = {
        **base_dag_params,
        **(golden_dag_params if has_golden_check else {}),
        "skipStagingIngestion":
            Param(default=skip_staging_default,
                  type="boolean",
                  description="Skip staging ingestion"),
        "skipProdIngestion":
            Param(default=skip_prod_default,
                  type="boolean",
                  description="Skip prod ingestion"),
        "skipDeleteData":
            Param(default=skip_delete_default,
                  type="boolean",
                  description=
                  "Skip deleting existing data during Spanner ingestion"),
        **({
            "importName":
                Param(import_name,
                      type="string",
                      description="Full import name")
        } if import_name else {}),
        **({
            "importConfig":
                Param(config_override,
                      type=["null", "string", "object"],
                      description="Import configuration JSON")
        } if config_override else {}),
        **({
            "resources":
                Param(normalize_batch_resources(resource_limits,
                                                context=import_name or dag_id),
                      type="object",
                      description="Batch job resources")
        } if resource_limits else {}),
    }

    dag_instance = DAG(
        dag_id=dag_id,
        default_args={
            **default_args,
            **({
                "email": curator_emails
            } if curator_emails else {})
        },
        description=
        f"Orchestrates import automation for {import_name or dag_id}",
        schedule=schedule,
        start_date=datetime(2025, 1, 1, tzinfo=timezone.utc),
        catchup=False,
        max_active_runs=10,
        params=params,
        tags=["data-commons", "import-automation"] + (extra_tags or []),
        is_paused_upon_creation=paused_upon_creation,
    )

    with dag_instance:
        staging_wait = WorkflowExecutionSensor(
            task_id="wait_staging_ingestion",
            project_id=
            "{{ (ti.xcom_pull(task_ids='trigger_staging_ingestion') or {}).get('projectId', '') }}",
            location=
            "{{ (ti.xcom_pull(task_ids='trigger_staging_ingestion') or {}).get('location', '') }}",
            workflow_id=
            "{{ (ti.xcom_pull(task_ids='trigger_staging_ingestion') or {}).get('workflowId', '') }}",
            execution_id=
            "{{ (ti.xcom_pull(task_ids='trigger_staging_ingestion') or {}).get('executionId', '') }}",
            mode="reschedule",
            poke_interval=300,
            timeout=86400,
        )
        prod_wait = WorkflowExecutionSensor(
            task_id="wait_prod_ingestion",
            project_id=
            "{{ (ti.xcom_pull(task_ids='trigger_prod_ingestion') or {}).get('projectId', '') }}",
            location=
            "{{ (ti.xcom_pull(task_ids='trigger_prod_ingestion') or {}).get('location', '') }}",
            workflow_id=
            "{{ (ti.xcom_pull(task_ids='trigger_prod_ingestion') or {}).get('workflowId', '') }}",
            execution_id=
            "{{ (ti.xcom_pull(task_ids='trigger_prod_ingestion') or {}).get('executionId', '') }}",
            mode="reschedule",
            poke_interval=300,
            timeout=86400,
        )
        batch_task = run_import_job(import_name=import_name)
        validation_task = run_validation_job(import_name=import_name)
        version_task = update_import_version()
        staging_task = trigger_staging_ingestion()
        prod_task = trigger_prod_ingestion()
        summary_task = workflow_summary()

        pipeline: list[Any] = [
            batch_task, validation_task, version_task, staging_task,
            staging_wait
        ]
        if has_golden_check:
            golden_task = verify_golden_tests()
            approval_task = HumanApprovalSensor(
                task_id="await_human_approval",
                import_name=import_name,
            )
            pipeline.extend([golden_task, approval_task])

        if pre_prod_gate_factory:
            custom_gate = pre_prod_gate_factory()
            pipeline.append(custom_gate)

        pipeline.extend([prod_task, prod_wait, summary_task])

        for upstream, downstream in zip(pipeline, pipeline[1:]):
            upstream >> downstream

    return dag_instance
