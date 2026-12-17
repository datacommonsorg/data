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

FROM python:3.12-slim-trixie AS builder

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

RUN apt-get update && apt-get upgrade -y \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY pyproject.toml __init__.py ./

# Strip pip tooling and stage C libraries needed by Python that are not in distroless.
RUN uv pip install --system --no-cache . \
    && python3 -m pip uninstall -y pip setuptools wheel \
    && rm -rf /usr/local/lib/python3.*/ensurepip/_bundled \
    && cp -a /usr/lib/*-linux-gnu/libffi.so.8* \
             /usr/lib/*-linux-gnu/liblzma.so.5* \
             /usr/local/lib/

COPY app.py config.py dependencies.py ./
COPY clients/ ./clients/
COPY routes/ ./routes/
COPY utils/ ./utils/

# Keep /app read-only for nonroot.
RUN find /app ! -type l \( -perm /022 -o ! -perm -444 -o \( -type d ! -perm -111 \) -o \( -perm /111 ! -perm -111 \) \) -exec chmod go-w,a+rX {} +

FROM gcr.io/distroless/cc-debian13:nonroot AS runner

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    LD_LIBRARY_PATH="/usr/local/lib" \
    PYTHONPATH="/app"

WORKDIR /app

COPY --from=builder /usr/local /usr/local
COPY --from=builder /app /app

USER nonroot

# Fail build if any C extension or runtime import is missing in distroless.
RUN ["/usr/local/bin/python3", "-c", "import ssl, zlib, ctypes, xml.parsers.expat, lzma, uvicorn, fastapi, requests, croniter, google.cloud.bigquery, google.cloud.spanner, google.cloud.storage, google.cloud.workflows, app"]

CMD ["/usr/local/bin/python3", "-m", "uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8080"]
