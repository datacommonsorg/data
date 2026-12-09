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

import logging
import os
import re

from clients.bigquery import BigQueryClient
from clients.storage import StorageClient
from dependencies import get_bigquery_client
from dependencies import get_storage_client
from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from routes.models import BaseResponse
from routes.models import ImportState
from routes.models import ImportVersionItem
from routes.models import ResponseStatus
from routes.models import UpdateImportStatusRequest
from routes.models import UpdateImportVersionRequest
from routes.models import UpdateImportVersionResponse
from utils import imports as import_utils

router = APIRouter(prefix="/imports", tags=["imports"])

_DELETE_WIPEOUT_RE = re.compile(r"(^|/)(delete|wipeout)(/|$)")


def is_delete_wipeout_path(gcs_path: str | None) -> bool:
    """Returns True if the GCS path represents an intentional delete/wipeout path."""
    if not gcs_path:
        return False
    return bool(_DELETE_WIPEOUT_RE.search(gcs_path.strip().rstrip("/")))


def _ensure_data_files_exist(
    import_name: str,
    params: dict,
    comment_prefix: str,
    bigquery: BigQueryClient,
    storage: StorageClient,
    manifest: dict | None = None,
) -> None:
    """Verifies non-empty data files exist for STAGING updates, failing fast otherwise."""
    if import_utils.is_gcs_upload_skipped(import_name, manifest):
        logging.info(f"Skipping empty data file check for {import_name} "
                     f"(skip_gcs_upload=True).")
        return

    latest_version_path = params.get('latest_version', '')
    if (is_delete_wipeout_path(latest_version_path) or storage.has_data_files(
            latest_version_path, import_name=import_name)):
        return

    logging.error(
        f"No non-empty data files found for {import_name} at "
        f"{latest_version_path}; marking status as FAILURE and skipping updates."
    )
    params['status'] = ImportState.FAILURE.value
    bigquery.update_import_summary(
        params, comment=f"{comment_prefix} (no data files)".strip())
    raise HTTPException(
        status_code=400,
        detail=(f"No non-empty data files found for import {import_name} at "
                f"{latest_version_path}"),
    )


@router.post("/status", response_model=BaseResponse)
def update_import_status(
    req: UpdateImportStatusRequest,
    bigquery: BigQueryClient = Depends(get_bigquery_client),
    storage: StorageClient = Depends(get_storage_client)):
    """Updates status and metadata of import jobs in BigQuery (ImportHistory & ImportSummary view)."""
    for item in req.imports:
        logging.info(
            f"Updating import {item.importName} to status {item.status}")

        import_req = {
            "importName": item.importName,
            "status": item.status,
            "jobId": req.jobId,
            "workflowId": req.workflowId,
            "executionTime": req.executionTime,
            "dataVolume": req.dataVolume,
            "latestVersion": item.latestVersion,
            "graphPath": item.graphPath,
            "nextRefresh": req.nextRefresh,
        }
        req_dict = {k: v for k, v in import_req.items() if v is not None}
        params = import_utils.get_import_params(req_dict)

        staging_version = (os.path.basename(item.latestVersion or '')
                           if item.status == ImportState.STAGING else None)
        manifest = None
        if item.status == ImportState.INACTIVE:
            params['next_refresh'] = None
        elif req.nextRefresh is None:
            manifest = storage.get_import_manifest(item.importName,
                                                   version=staging_version or
                                                   None)
            params['next_refresh'] = import_utils.get_next_refresh(
                item.importName, manifest=manifest)

        wf_id = req.workflowId or req.jobId
        comment = None
        if item.status == ImportState.STAGING:
            version = staging_version
            if not version:
                raise HTTPException(
                    status_code=400,
                    detail=f"Empty version for import {item.importName}")
            if manifest is None:
                manifest = storage.get_import_manifest(item.importName,
                                                       version=version)
            _ensure_data_files_exist(item.importName,
                                     params,
                                     f"import-failure:{wf_id or ''}",
                                     bigquery,
                                     storage,
                                     manifest=manifest)
            storage.update_version_file(item.importName,
                                        version,
                                        is_staging=True)
            storage.update_provenance_file(item.importName, version)
            storage.update_import_summary(params, version=version)
            storage.update_version_file(item.importName,
                                        version,
                                        is_staging=False)
            comment = f"import-workflow:{wf_id or ''}"
        elif item.status == ImportState.FAILURE:
            comment = f"import-failure:{wf_id or ''}"

        bigquery.update_import_summary(params, comment=comment)
    return BaseResponse(status=ResponseStatus.OK)


@router.post("/version", response_model=UpdateImportVersionResponse)
def update_import_version(
    req: UpdateImportVersionRequest,
    bigquery: BigQueryClient = Depends(get_bigquery_client),
    storage: StorageClient = Depends(get_storage_client)):
    """Updates version and status of multiple imports in BigQuery (ImportHistory & ImportSummary view)."""
    updated_imports = []
    import_items = []

    for import_name in req.imports:
        logging.info(
            f"Updating import {import_name} to version {req.version} comment: {req.comment}"
        )

        version = req.version
        if version == 'STAGING':
            version = storage.get_import_version(import_name, is_staging=True)
        candidate_version = version

        summary = storage.get_import_summary(import_name, version)
        params = import_utils.get_import_params(summary)

        comment = req.comment
        if req.override:
            params['status'] = 'STAGING'
        elif params.get('status') == 'SKIP':
            version = storage.get_import_version(import_name, is_staging=False)
            summary = storage.get_import_summary(import_name, version)
            params['latest_version'] = import_utils.get_import_params(
                summary).get('latest_version')

        if not params.get('latest_version'):
            params['latest_version'] = version

        manifest = None
        if params.get('status') == 'INACTIVE':
            params['next_refresh'] = None
        else:
            manifest = storage.get_import_manifest(import_name,
                                                   version=candidate_version)
            params['next_refresh'] = import_utils.get_next_refresh(
                import_name,
                manifest=manifest,
                fallback=params.get('next_refresh'))

        return_status = params.get('status') or 'FAILURE'

        if params['status'] == 'STAGING':
            _ensure_data_files_exist(import_name,
                                     params,
                                     comment or '',
                                     bigquery,
                                     storage,
                                     manifest=manifest)
            storage.update_provenance_file(import_name, version)
            storage.update_version_file(import_name, version, is_staging=False)
            logging.info(f"Updated import {import_name} to version {version}")
        else:
            logging.info(f"Skipping {import_name} version update")

        bigquery.update_import_summary(params, comment=comment)

        import_items.append(
            ImportVersionItem(importName=import_name,
                              status=return_status,
                              latestVersion=params.get('latest_version')))
        updated_imports.append(
            f"Import: {import_name} Version: {version} Status: {params['status']}"
        )

    return UpdateImportVersionResponse(status=ResponseStatus.OK,
                                       message="; ".join(updated_imports),
                                       imports=import_items)
