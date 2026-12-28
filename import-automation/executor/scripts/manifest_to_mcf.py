#!/usr/bin/env python3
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
"""Script to convert DataCommons manifest files (.textproto) to MCF format.

This script scans a directory for .textproto files containing DataCommons
manifests (DataCommonsManifest proto) and converts them into corresponding
.mcf files. It processes both 'import' and 'dataset_source' fields from
the manifest.

Usage:
    python3 manifest_to_mcf.py <directory_path>
"""
import hashlib
import os
import re
from urllib.parse import urlparse

from absl import app
from absl import flags
import dc_manifest_pb2
from google.protobuf import text_format

FLAGS = flags.FLAGS


def _define_flags() -> None:
    """Defines command-line flags for this script."""
    flags.DEFINE_string("directory",
                        os.getcwd(),
                        "Directory to scan for .textproto files.",
                        allow_override=True)


DEFAULT_CURATOR_DCID = "dcid:dc/cjj7vp"
DC_BASE_PREFIX = "dc/base"


def _format_mcf_string(value: str) -> str:
    """Formats a value as a single-line, double-quoted MCF string literal."""
    cleaned = re.sub(r"[\r\n]+", " ", value).strip()
    escaped = cleaned.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def clean_id(name):
    if not name:
        return name
    r = []
    first = True
    for c in name:
        if c.isalpha() and first:
            r.append(c.upper())
            first = False
        elif c.isalpha() and not first:
            r.append(c.lower())
        elif c.isspace():
            first = True
        elif c.isdigit() or c in ('_', '-'):
            r.append(c)
    return "".join(r)


def convert_to_mcf(import_proto, dataset_to_source, test_time=15700000):
    import_name = import_proto.import_name
    dcid = f"{DC_BASE_PREFIX}/{import_name}"

    mcf_lines = []
    mcf_lines.append(f"Node: dcid:{dcid}")

    # curator
    curator_email = import_proto.curator_email
    if not curator_email or curator_email == "imports@datacommons.org":
        mcf_lines.append(f"curator: {DEFAULT_CURATOR_DCID}")
    else:
        curator_hash = int(
            hashlib.sha256(curator_email.encode('utf-8')).hexdigest(),
            16) & 0xffffffff
        mcf_lines.append(f"curator: dcid:dc/curator_{curator_hash}")

    mcf_lines.append(f'dcid: {_format_mcf_string(dcid)}')

    if import_proto.provenance_description.strip():
        mcf_lines.append(
            f'description: {_format_mcf_string(import_proto.provenance_description)}'
        )

    # entityResolutionType
    res_type = "dcid:NoEntityResolution"
    if import_proto.HasField("resolution_info"):
        res_info = import_proto.resolution_info
        if res_info.uses_id_resolver:
            if res_info.kg_for_resolution == dc_manifest_pb2.ResolutionInfo.KG_MCF:
                res_type = "dcid:IdBasedKgResolution"
            else:
                res_type = "dcid:IdResolutionWithoutKg"
    mcf_lines.append(f"entityResolutionType: {res_type}")

    # isPartOf
    dataset_name = import_proto.dataset_name
    source_id = None
    if dataset_name and dataset_name in dataset_to_source:
        source_id = dataset_to_source[dataset_name]
    else:
        if dataset_name:
            print(
                f"Warning: Source not found for dataset '{dataset_name}', skipping isPartOf and source"
            )

    if source_id:
        clean_dataset_name = clean_id(dataset_name)
        mcf_lines.append(
            f"isPartOf: dcid:dc/d/{source_id}_{clean_dataset_name}")

    mcf_lines.append(f'name: {_format_mcf_string(import_name)}')
    mcf_lines.append(f"provenance: dcid:{dcid}")

    # provenanceCategory
    cat_map = {
        dc_manifest_pb2.DataCommonsManifest.SCHEMA:
            "SchemaProvenance",
        dc_manifest_pb2.DataCommonsManifest.PLACE:
            "PlaceProvenance",
        dc_manifest_pb2.DataCommonsManifest.CURATED_STATVAR:
            "CuratedStatvarProvenance",
        dc_manifest_pb2.DataCommonsManifest.GENERATED_STATVAR:
            "GeneratedStatvarProvenance",
        dc_manifest_pb2.DataCommonsManifest.STATS:
            "StatisticsProvenance",
        dc_manifest_pb2.DataCommonsManifest.AGGREGATED_STATS:
            "StatisticsProvenance",
        dc_manifest_pb2.DataCommonsManifest.IMPUTED_STATS:
            "StatisticsProvenance",
        dc_manifest_pb2.DataCommonsManifest.INTERMEDIATE_STATS:
            "StatisticsProvenance",
    }
    category = import_proto.category
    cat_dcid = cat_map.get(category)
    if cat_dcid:
        mcf_lines.append(f"provenanceCategory: dcid:{cat_dcid}")

    if import_proto.mcf_url and import_proto.mcf_url[0].strip():
        mcf_lines.append(
            f'resolvedTextMcfUrl: {_format_mcf_string(import_proto.mcf_url[0])}'
        )

    if source_id:
        mcf_lines.append(f"source: dcid:dc/s/{source_id}")
    mcf_lines.append("typeOf: dcid:Provenance")

    if import_proto.provenance_url.strip():
        mcf_lines.append(
            f'url: {_format_mcf_string(import_proto.provenance_url)}')

    return "\n".join(mcf_lines)


def convert_dataset_sources_to_mcf(dataset_sources):
    out_nodes = []

    for ds in dataset_sources:
        source_id = clean_id(ds.name)
        s_node_id = f"dcid:dc/s/{source_id}"

        s_props = {}
        s_props['dcid'] = [_format_mcf_string(s_node_id.split(":", 1)[1])]
        s_props['name'] = [_format_mcf_string(ds.name)]

        if ds.url.strip():
            s_props['url'] = [_format_mcf_string(ds.url)]
            domain = urlparse(ds.url.strip()).netloc
            if domain:
                s_props['domain'] = [_format_mcf_string(domain)]

        s_props['provenance'] = [f'dcid:{DC_BASE_PREFIX}/GeneratedGraphs']
        s_props['typeOf'] = ['dcid:Source']

        d_nodes_out = []
        for d in ds.datasets:
            dataset_id = clean_id(d.name)
            d_node_id = f"dcid:dc/d/{source_id}_{dataset_id}"

            d_props = {}
            d_props['dcid'] = [_format_mcf_string(d_node_id.split(":", 1)[1])]
            d_props['isPartOf'] = [f"dcid:dc/s/{source_id}"]
            d_props['name'] = [_format_mcf_string(d.name)]

            if d.url.strip():
                d_props['url'] = [_format_mcf_string(d.url)]

            d_props['provenance'] = [f'dcid:{DC_BASE_PREFIX}/GeneratedGraphs']
            d_props['typeOf'] = ['dcid:Dataset']

            lines = [f"Node: {d_node_id}"]
            for prop in sorted(d_props.keys()):
                for val in d_props[prop]:
                    lines.append(f"{prop}: {val}")
            d_nodes_out.append("\n".join(lines))

        lines = [f"Node: {s_node_id}"]
        for prop in sorted(s_props.keys()):
            for val in s_props[prop]:
                lines.append(f"{prop}: {val}")

        out_nodes.extend(d_nodes_out)
        out_nodes.append("\n".join(lines))

    return "\n\n".join(out_nodes)


def process_text(input_text, dataset_to_source=None):
    if dataset_to_source is None:
        dataset_to_source = {}
    input_text = input_text.strip()

    # Try parsing as DataCommonsManifest
    manifest = dc_manifest_pb2.DataCommonsManifest()
    try:
        text_format.Merge(input_text, manifest)
    except Exception as e:
        raise ValueError(
            f"Failed to parse input as DataCommonsManifest: {e}") from e

    # Use getattr because 'import' is a Python keyword and cannot be accessed via dot notation.
    imports = getattr(manifest, 'import', [])
    dataset_sources = getattr(manifest, 'dataset_source', [])

    if not imports and not dataset_sources:
        return ""

    out_mcf = []
    if dataset_sources:
        out_mcf.append(convert_dataset_sources_to_mcf(dataset_sources))
    if imports:
        for imp in imports:
            out_mcf.append(convert_to_mcf(imp, dataset_to_source))

    return "\n\n".join(out_mcf)


def extract_dataset_source_map(textproto_path):
    dataset_to_source = {}
    with open(textproto_path, 'r') as f:
        content = f.read()
    if 'dataset_source' not in content:
        return dataset_to_source
    manifest = dc_manifest_pb2.DataCommonsManifest()
    try:
        text_format.Merge(content, manifest)
        dataset_sources = getattr(manifest, 'dataset_source', [])
        for ds in dataset_sources:
            source_id = clean_id(ds.name)
            for d in ds.datasets:
                dataset_to_source[d.name] = source_id
    except Exception:
        pass
    return dataset_to_source


def build_dataset_to_source_map(directory):
    dataset_to_source = {}
    for root, _, files in os.walk(directory):
        for file in files:
            if file.endswith(".textproto"):
                path = os.path.join(root, file)
                dataset_to_source.update(extract_dataset_source_map(path))
    return dataset_to_source


def process_directory(path):
    dataset_to_source = build_dataset_to_source_map(path)
    for root, _dirs, files in os.walk(path):
        for file in files:
            if file.endswith(".textproto"):
                textproto_path = os.path.join(root, file)
                mcf_path = os.path.join(root,
                                        file.replace(".textproto", ".mcf"))

                with open(textproto_path, 'r') as f:
                    input_text = f.read()

                try:
                    out_mcf = process_text(input_text, dataset_to_source)
                    if not out_mcf:
                        print(
                            f"Skipping {textproto_path} (no imports or dataset_sources)"
                        )
                        continue
                    with open(mcf_path, 'w') as f:
                        f.write(out_mcf + "\n")
                    print(f"Processed {textproto_path} -> {mcf_path}")
                except Exception as e:
                    raise RuntimeError(
                        f"Error processing {textproto_path}: {e}") from e


def main(_):
    process_directory(FLAGS.directory)


if __name__ == "__main__":
    _define_flags()
    app.run(main)
