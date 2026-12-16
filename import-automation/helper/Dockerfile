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

# Stage 1: Build Python 3.12 environment and stage runtime libraries.
FROM python:3.12-slim-trixie AS builder

# Copy uv binary
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

# Apply security patches for OS libraries staged into the runtime image.
# Pass --build-arg OS_PATCH_DATE=YYYY-MM-DD in CI to avoid reusing stale apt layers.
ARG OS_PATCH_DATE=""
RUN apt-get update && apt-get upgrade -y \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Copy dependency definition files to leverage Docker layer caching
COPY pyproject.toml __init__.py ./

# Install production dependencies, strip build-only tooling, and stage C libs absent from distroless.
RUN uv pip install --system --no-cache . \
    && python3 -m pip uninstall -y pip setuptools wheel \
    && rm -rf /usr/local/lib/python3.*/ensurepip/_bundled \
    && cp -a /usr/lib/*-linux-gnu/libffi.so.8* \
             /usr/lib/*-linux-gnu/liblzma.so.5* \
             /usr/local/lib/

# Copy runtime application code and lock permissions so /app stays read-only for nonroot.
COPY app.py config.py dependencies.py ./
COPY clients/ ./clients/
COPY routes/ ./routes/
COPY utils/ ./utils/
RUN find /app ! -type l \( -perm /022 -o ! -perm -444 -o \( -type d ! -perm -111 \) -o \( -perm /111 ! -perm -111 \) \) -exec chmod go-w,a+rX {} +

# Stage 2: Minimal distroless non-root runtime (no shell, dpkg, acl, attr, or perl).
FROM gcr.io/distroless/cc-debian13:nonroot AS runner

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    LD_LIBRARY_PATH="/usr/local/lib" \
    PYTHONPATH="/app"

WORKDIR /app

COPY --from=builder /usr/local /usr/local
COPY --from=builder /app /app

USER nonroot

# Verify Python stdlib C extensions and application imports work in distroless.
RUN ["/usr/local/bin/python3", "-c", "import ssl, zlib, ctypes, xml.parsers.expat, lzma, uvicorn, fastapi, requests, croniter, google.cloud.bigquery, google.cloud.spanner, google.cloud.storage, google.cloud.workflows, app"]

# Run the FastAPI service with Uvicorn
CMD ["/usr/local/bin/python3", "-m", "uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8080"]
