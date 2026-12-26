# syntax=docker/dockerfile:1

# Copyright 2023 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

# docker buildx build --load --build-context data=/data/repo/path --build-arg build_type=local -f Dockerfile . -t dc-import-executor

# build_type: local or cloud
ARG build_type=cloud

# build base image with all the dependencies installed
FROM python:3.12-slim-trixie AS base
ARG DEBIAN_FRONTEND=noninteractive
ARG OS_PATCH_WEEK=1
RUN echo "OS patch week: ${OS_PATCH_WEEK}" && \
    apt-get update && \
    apt-get upgrade -y && \
    apt-get install -y --no-install-recommends \
      jq \
      gnupg \
      ca-certificates \
      curl \
      git \
      fonts-liberation \
      chromium \
      chromium-driver \
      7zip \
      unzip \
      mdbtools \
      libeccodes-dev \
      libeccodes-tools \
      openjdk-21-jre-headless && \
    curl -fsSL https://packages.cloud.google.com/apt/doc/apt-key.gpg | gpg --dearmor -o /usr/share/keyrings/cloud.google.gpg && \
    echo "deb [signed-by=/usr/share/keyrings/cloud.google.gpg] https://packages.cloud.google.com/apt cloud-sdk main" | tee /etc/apt/sources.list.d/google-cloud-sdk.list && \
    apt-get update && \
    apt-get install -y --no-install-recommends google-cloud-cli && \
    rm -rf /var/lib/apt/lists/*

# Cloud Batch injects CLOUDSDK_PYTHON=/usr/bin/python3 at runtime, which
# overrides image ENV; python:3.12-slim installs Python at /usr/local/bin/python3.
RUN ln -sfn /usr/local/bin/python3 /usr/bin/python3

# Google Cloud Logging configuration
ENV GOOGLE_CLOUD_LOGGING_BATCH_SIZE=100
ENV GOOGLE_CLOUD_LOGGING_MAX_LATENCY=5.0
ENV GOOGLE_CLOUD_LOGGING_GRACE_PERIOD=30.0
ENV GRPC_VERBOSITY=ERROR

COPY requirements.txt .
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/
RUN apt-get update && \
    apt-get install -y --no-install-recommends build-essential && \
    uv pip install --system --no-cache --upgrade "pip>=26.2" && \
    uv pip install --system --no-cache -r requirements.txt && \
    rm -rf /usr/local/lib/python3.12/ensurepip && \
    apt-get purge -y --auto-remove build-essential && \
    rm -rf /var/lib/apt/lists/*

ARG CACHE_BUSTER=1
ADD --chmod=644 https://storage.googleapis.com/datacommons_public/import_tools/import-tool.jar?cb=${CACHE_BUSTER} /import-tool.jar
RUN groupadd --gid 10001 appuser && \
    useradd --uid 10001 --gid 10001 --no-log-init -M -d /tmp -s /usr/sbin/nologin appuser

# build_type: local (copy local data repo; intentionally broader chown than
# cloud builds to avoid duplicating /data into a second layer during local dev)
FROM base AS local
COPY --from=data --chown=10001:10001 . /data

# build_type: cloud (clone github data repo) 
FROM base AS cloud
ARG CACHE_BUSTER=1
# Nothing in the image uses git history, so it is not shipped.
# Only import directories need runtime write access; executor code stays root-owned.
RUN echo "Cache buster: $CACHE_BUSTER" && \
    git clone --depth 1 --single-branch https://github.com/datacommonsorg/data.git /data && \
    rm -rf /data/.git && \
    chown -R 10001:10001 /data/scripts /data/statvar_imports /data/simple_imports

# build the final image
FROM ${build_type} AS final
ENV HOME=/tmp
WORKDIR /data/import-automation/executor
USER 10001:10001
ENTRYPOINT ["python", "main.py"]
