#!/bin/sh

# Copyright 2026 Google LLC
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

# Temporarily installs a pinned `scc` binary in Linux x86_64 CI containers.
# Local developers should install `scc` as a system package (see README.md).

set -eu

if command -v scc >/dev/null 2>&1; then
  exit 0
fi

SCC_VERSION="v4.1.0"
SCC_URL="https://github.com/boyter/scc/releases/download/${SCC_VERSION}/scc_Linux_x86_64.tar.gz"
SCC_SHA256="c7328436d3027f4357d3d7853f7dc3ac2bbcb4ca08f1adad91a27c593884079b"
INSTALL_DIR="${INSTALL_DIR:-/usr/local/bin}"

tmp_archive=$(mktemp)
trap 'rm -f "$tmp_archive"' EXIT

if ! curl -fsSL --retry 3 --connect-timeout 10 --max-time 60 "$SCC_URL" -o "$tmp_archive"; then
  echo "WARNING: Failed to download scc ${SCC_VERSION}; skipping complexity check." >&2
  exit 0
fi

printf '%s  %s\n' "$SCC_SHA256" "$tmp_archive" | sha256sum -c - >/dev/null
tar -xzf "$tmp_archive" -C "$INSTALL_DIR" scc
