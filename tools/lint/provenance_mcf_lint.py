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
"""Validates Provenance MCF files and manifest.json node_mcf wiring.

Enforces the external Provenance metadata rules for `*provenance.mcf` files:
  - Single `Node: dcid:dc/base/<ImportName>` per file matching filename and
    `manifest.json` `import_name` when referenced by `node_mcf`.
  - Unquoted `dcid:` references and valid schema enums (`provenanceCategory`,
    `licenseType`, `processingMethod`, `entityResolutionType`,
    `automaticRefreshType`).
  - Valid `source` (`dcid:dc/s/...`) and `isPartOf` (`dcid:dc/d/...`) syntax.
  - Public `https://` URLs with no internal paths (`/cns/`, `/bigstore/`,
    `google3/`, or private GCS buckets) and directory-level
    `dataTransformationLogic` (`/tree/master/...`).
  - No automation-owned or internal-only properties (`lastDataRefreshDate`,
    `nextDataRefreshDate`, `latestObservationDate`, `dataBuildGroup`, etc.).
  - Valid ISO-8601 duration in `sourceReleaseFrequency`, ISO dates in date
    properties, and 5-field cron expressions in `automaticRefreshSchedule`.
  - Bidirectional consistency between `*provenance.mcf` files and sibling
    `manifest.json` `node_mcf` entries.

Usage (from the repo root):
  python3 tools/lint/provenance_mcf_lint.py
  python3 tools/lint/provenance_mcf_lint.py statvar_imports/us_census
"""

import glob
import json
import os
import re
import sys
import time
from typing import NamedTuple

_REPO_ROOT = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

EXCLUDED_DIRS = frozenset({
    '.git',
    '.env',
    '.venv',
    'venv',
    'node_modules',
    '__pycache__',
    '.ruff_cache',
    'scratch',
    'tmp',
    'lib',
    'bin',
})

VALID_ENUMS = {
    'provenanceCategory':
        frozenset({
            'dcid:AggregatedStatisticsProvenance',
            'dcid:CuratedStatvarProvenance',
            'dcid:EntityProvenance',
            'dcid:GeneratedStatvarProvenance',
            'dcid:ImputedStatisticsProvenance',
            'dcid:IntermediateStatisticsProvenance',
            'dcid:PlaceProvenance',
            'dcid:SchemaProvenance',
            'dcid:StatisticsProvenance',
            'dcid:CustomSchemaProvenance',
        }),
    'licenseType':
        frozenset({
            'dcid:PublicDomain',
            'dcid:CreativeCommons0',
            'dcid:CreativeCommonsAttributionLicense',
            'dcid:CreativeCommonsAttributionIntergovernmentalOrganizationLicense',
            'dcid:CreativeCommonsAttributionLicenseGeneric',
            'dcid:CreativeCommonsAttributionShareAlikeLicense',
            'dcid:CreativeCommonsAttributionNonCommercialLicense',
            'dcid:CreativeCommonsAttributionShareAlikeLicenseSingapore',
            'dcid:CreativeCommonsAttributionNonCommercialShareAlikeLicense',
            'dcid:CreativeCommonsAttributionNoDerivativesLicense',
            'dcid:CreativeCommonsAttributionNonCommercialNoDerivativesLicense',
            'dcid:UAE_FederalOpenDataLicense',
            'dcid:CommunityDataLicenseAgreementPermissive1.0',
            'dcid:CommunityDataLicenseAgreementSharing1.0',
            'dcid:OpenDataCommonsAttributionLicense',
            'dcid:OpenDataCommonsOpenDatabaseLicense',
            'dcid:INSEEOpenLicense',
            'dcid:BankForInternationalSettlementsLicense',
            'dcid:TexasDepartmentOfStateHealthServicesDataUsePolicy',
        }),
    'processingMethod':
        frozenset({
            'dcid:SimpleImporter',
            'dcid:StatVarProcessor',
            'dcid:CustomScript',
            'dcid:InternalPipeline',
        }),
    'entityResolutionType':
        frozenset({
            'dcid:NoEntityResolution',
            'dcid:IdResolutionWithoutKg',
            'dcid:IdBasedKgResolution',
            'dcid:NameBasedKgResolution',
        }),
    'automaticRefreshType':
        frozenset({
            'dcid:NoAutomaticRefresh',
            'dcid:GoogleKubernetesEngine',
            'dcid:GCPCloudRunAutomaticRefresh',
            'dcid:GCPCloudRunSemiAutomaticRefresh',
            'dcid:InternalPipeline',
        }),
}

UNQUOTED_DCID_PROPS = frozenset({
    'source',
    'isPartOf',
    'provenanceCategory',
    'licenseType',
    'processingMethod',
    'entityResolutionType',
    'automaticRefreshType',
    'isBasedOn',
})

URL_PROPS = frozenset({
    'url',
    'sourceDataUrl',
    'descriptionUrl',
    'cachedSourceDataUrl',
    'dataTransformationLogic',
    'license',
})

FORBIDDEN_PROPS = frozenset({
    'nextDataRefreshDate',
    'curator',
    'importTime',
    'importDuration',
    'resolvedTextMcfUrl',
    'resolvedProtoMcfUrl',
    'preResolutionTableUrl',
    'preResolutionDownloadPrefixDir',
    'preResolutionDownloadVersionFile',
    'licenseAttribution',
    'dataBuildGroup',
})

# Automation computes these on every refresh; allowed only for manual imports
# (`automaticRefreshType: dcid:NoAutomaticRefresh` without a `manifest.json`).
AUTO_ONLY_FORBIDDEN_PROPS = frozenset({
    'lastDataRefreshDate',
    'latestObservationDate',
})

ISO_DATE_PROPS = frozenset({
    'earliestObservationDate',
    'earliestDataImportDate',
    'importedSourceReleaseDate',
})

_PUBLIC_CACHE_PREFIX = (
    'https://console.cloud.google.com/storage/browser/datacommons_public/')
_LOGIC_PREFIX = 'https://github.com/datacommonsorg/data/tree/master/'

_NODE_DCID_RE = re.compile(r'^dcid:dc/base/([A-Za-z0-9_.-]+)$')
_SOURCE_DCID_RE = re.compile(r'^dcid:dc/s/[A-Za-z0-9_.-]+$')
_DATASET_DCID_RE = re.compile(r'^dcid:dc/d/[A-Za-z0-9_.-]+$')
_ISO_DURATION_RE = re.compile(r'^P(\d+[YMWD])+$')
_ISO_DATE_RE = re.compile(r'^\d{4}(-\d{2}(-\d{2})?)?$')
_QUOTED_STRINGS_RE = re.compile(r'"((?:[^"\\]|\\.)*)"')

# Legacy files missing `source` or `isPartOf` (tracked for backfill).
# Do not add new files here; remove entries once fixed.
EXCLUDED_MISSING_SOURCE_FILES = frozenset({
    'scripts/covid19_india/medical_tests_in_data/provenance.mcf',
    'scripts/covid_tracking_project/historic_state_data/provenance.mcf',
    'scripts/covid_tracking_project/historic_us_data/provenance.mcf',
    'scripts/fires/firms/provenance.mcf',
    'scripts/fires/perimeter/provenance.mcf',
    'scripts/fires/provenance.mcf',
    'scripts/floods/provenance.mcf',
    'scripts/nces_nationsreportcard/provenance.mcf',
    'scripts/pcm-dpc/covid-19/provenance.mcf',
    'scripts/us_fed/treasury_constant_maturity_rates/'
    'USFed_ConstantMaturityRates_Test_provenance.mcf',
    'scripts/us_gs/earthquake/provenance.mcf',
    'statvar_imports/southafrica_budget/provenance.mcf',
    'statvar_imports/statistics_poland/provenance.mcf',
    'statvar_imports/us_cdc/mortality_underlying_cause/provenance.mcf',
    'statvar_imports/us_urban_school/ap_ib_gt_enrollment/'
    'advanced_placements/provenance.mcf',
    'statvar_imports/us_urban_school/ap_ib_gt_enrollment/'
    'gifted_and_talented/provenance.mcf',
    'statvar_imports/us_urban_school/ap_ib_gt_enrollment/'
    'international_baccalaureate/provenance.mcf',
})

# Legacy files whose `cachedSourceDataUrl` references a non-public bucket path.
# Do not add new files here; remove entries once migrated to datacommons_public.
EXCLUDED_PRIVATE_CACHE_FILES = frozenset({
    'scripts/copernicus_ecmwf_era5_monthly/provenance.mcf',
    'scripts/feeding_america/food_insecurity/provenance.mcf',
    'scripts/feeding_america/map_meal_gap/provenance.mcf',
    'scripts/nces_nationsreportcard/provenance.mcf',
    'scripts/opportunity_insights_outcomes/provenance.mcf',
    'scripts/us_education/california_school_performance/provenance.mcf',
    'scripts/us_epa/facility/provenance.mcf',
    'scripts/us_epa/parent_company/'
    'EPA_GHGRP_ParentCompanies_Ownership_provenance.mcf',
    'scripts/us_epa/parent_company/EPA_GHGRP_ParentCompanies_provenance.mcf',
    'scripts/us_epa/parent_company/EPA_ParentCompanies_provenance.mcf',
    'statvar_imports/argentina_census/provenance.mcf',
    'statvar_imports/brazil_census/provenance.mcf',
    'statvar_imports/canada_statistics/provenance.mcf',
    'statvar_imports/cdc/CDCDiabetes/provenance.mcf',
    'statvar_imports/cdc_prams/provenance.mcf',
    'statvar_imports/commerce_eda_poverty/provenance.mcf',
    'statvar_imports/commerce_eda_usaspending/provenance.mcf',
    'statvar_imports/dartmouth_atlas_medicare/provenance.mcf',
    'statvar_imports/glims/rgi/provenance.mcf',
    'statvar_imports/india_ndap/niti_india_population_projection/provenance.mcf',
    'statvar_imports/india_nhm/provenance.mcf',
    'statvar_imports/indonesia_census/crime/provenance.mcf',
    'statvar_imports/indonesia_census/demographics/provenance.mcf',
    'statvar_imports/indonesia_census/education/provenance.mcf',
    'statvar_imports/indonesia_census/labor/provenance.mcf',
    'statvar_imports/opendataforafrica/ethiopia_statistics/provenance.mcf',
    'statvar_imports/opendataforafrica/kenya_census/provenance.mcf',
    'statvar_imports/southafrica_budget/provenance.mcf',
    'statvar_imports/srilanka_census/provenance.mcf',
    'statvar_imports/statistics_poland/provenance.mcf',
    'statvar_imports/sweden_census/demographic/provenance.mcf',
    'statvar_imports/sweden_census/education/provenance.mcf',
    'statvar_imports/sweden_census/health/provenance.mcf',
    'statvar_imports/us_bls/bls_laus/provenance.mcf',
    'statvar_imports/us_cdc/cdc_mortality/provenance.mcf',
    'statvar_imports/zurich/Zurich_Population_By_Age_Sex_Origin_provenance.mcf',
    'statvar_imports/zurich/'
    'Zurich_Population_Number_Of_Birth_By_Sex_Origin_provenance.mcf',
})

# Legacy files whose `dataTransformationLogic` does not use `/tree/master/...`
# (for example linking to `/blob/...` instead of the import directory).
EXCLUDED_BLOB_LOGIC_FILES = frozenset({
    'statvar_imports/commerce_eda_poverty/provenance.mcf',
    'statvar_imports/us_cdc/cdc_mortality/provenance.mcf',
})

# Legacy files still containing `dataBuildGroup`.
EXCLUDED_DATABUILDGROUP_FILES = frozenset({
    'statvar_imports/southafrica_budget/provenance.mcf',
})


class Violation(NamedTuple):
    line: int
    message: str
    category: str = 'general'


def _parse_quoted_values(raw: str) -> list[str] | None:
    """Parses one or more comma-separated double-quoted string literals."""
    pos = 0
    values = []
    n = len(raw)
    expect_value = False
    while pos < n:
        while pos < n and raw[pos].isspace():
            pos += 1
        if pos >= n:
            break
        match = _QUOTED_STRINGS_RE.match(raw, pos)
        if not match:
            return None
        values.append(match.group(1))
        expect_value = False
        pos = match.end()
        while pos < n and raw[pos].isspace():
            pos += 1
        if pos < n:
            if raw[pos] != ',':
                return None
            pos += 1
            expect_value = True
    if expect_value or not values:
        return None
    return values


def lint_mcf_source(
    source: str,
    filename: str = '<string>',
    expected_import_names: list[str] | None = None,
    has_sibling_manifest: bool = False,
    is_referenced_by_manifest: bool = False,
    expected_cron_schedules: dict[str, str] | None = None,
) -> list[Violation]:
    """Lints the text of a single `*provenance.mcf` file."""
    if source.startswith('\ufeff'):
        source = source[1:]

    violations: list[Violation] = []
    blocks: list[dict[str, list[tuple[int, str]]]] = []
    cur: dict[str, list[tuple[int, str]]] = {}

    for lineno, line in enumerate(source.splitlines(), 1):
        stripped = line.strip()
        if stripped.startswith('#'):
            continue
        if not stripped:
            if cur:
                blocks.append(cur)
                cur = {}
            continue
        if ':' not in stripped:
            violations.append(
                Violation(lineno,
                          f'Expected `property: value`, got: {stripped}'))
            continue
        prop, val = stripped.split(':', 1)
        prop_stripped = prop.strip()
        if not prop_stripped:
            violations.append(
                Violation(lineno,
                          f'Expected non-empty property name, got: {stripped}'))
            continue
        cur.setdefault(prop_stripped, []).append((lineno, val.strip()))
    if cur:
        blocks.append(cur)

    if len(blocks) != 1:
        violations.append(
            Violation(
                1,
                f'Expected exactly 1 Provenance node, found {len(blocks)}.',
                category='structure',
            ))
        return violations

    props = blocks[0]
    node_entries = props.get('Node', [])
    import_id = None
    if len(node_entries) != 1:
        violations.append(Violation(1,
                                    'Expected exactly one `Node:` property.'))
    else:
        ln, node_val = node_entries[0]
        match = _NODE_DCID_RE.match(node_val)
        if not match:
            violations.append(
                Violation(
                    ln,
                    f'`Node` must match `dcid:dc/base/<ImportName>`, got: {node_val}',
                ))
        else:
            import_id = match.group(1)
            if filename != '<string>':
                base = os.path.basename(filename)
                if base not in ('provenance.mcf',
                                f'{import_id}_provenance.mcf'):
                    violations.append(
                        Violation(
                            ln,
                            f'Filename `{base}` must be `provenance.mcf` or '
                            f'`{import_id}_provenance.mcf`.',
                        ))
            if expected_import_names:
                for imp_name in expected_import_names:
                    if imp_name != import_id:
                        violations.append(
                            Violation(
                                ln,
                                f'Node DCID `{import_id}` does not match '
                                f'manifest import_name `{imp_name}`.',
                            ))

    if has_sibling_manifest and not is_referenced_by_manifest:
        violations.append(
            Violation(
                1,
                'Provenance MCF is not referenced in any sibling '
                'manifest.json `node_mcf`.',
            ))

    type_entries = props.get('typeOf', [])
    if [v for _, v in type_entries] != ['dcid:Provenance']:
        ln = type_entries[0][0] if type_entries else 1
        violations.append(Violation(ln, '`typeOf` must be `dcid:Provenance`.'))

    for prop in sorted(UNQUOTED_DCID_PROPS):
        for ln, raw in props.get(prop, []):
            for item in (part.strip() for part in raw.split(',')):
                if '"' in item or not item.startswith('dcid:'):
                    violations.append(
                        Violation(
                            ln,
                            f'`{prop}` must use unquoted `dcid:` reference(s), '
                            f'got: {raw}',
                        ))
                elif prop in VALID_ENUMS and item not in VALID_ENUMS[prop]:
                    violations.append(
                        Violation(ln, f'Unknown `{prop}` enum value: {item}'))
                elif prop == 'source' and not _SOURCE_DCID_RE.match(item):
                    violations.append(
                        Violation(
                            ln,
                            f'`source` must match `dcid:dc/s/...`, got: {item}',
                        ))
                elif prop == 'isPartOf' and not _DATASET_DCID_RE.match(item):
                    violations.append(
                        Violation(
                            ln,
                            f'`isPartOf` must match `dcid:dc/d/...`, got: {item}',
                        ))

    if 'source' not in props or 'isPartOf' not in props:
        missing = [p for p in ('source', 'isPartOf') if p not in props]
        violations.append(
            Violation(
                1,
                f'Missing required property {", ".join(missing)}.',
                category='missing_source',
            ))

    for prop in sorted(URL_PROPS):
        for ln, raw in props.get(prop, []):
            vals = _parse_quoted_values(raw)
            if not vals:
                violations.append(
                    Violation(
                        ln,
                        f'`{prop}` must be quoted URL string(s), got: {raw}',
                    ))
                continue
            for url in vals:
                if '/cns/' in url or '/bigstore/' in url or 'google3/' in url:
                    violations.append(
                        Violation(
                            ln,
                            f'`{prop}` contains internal path: {url}',
                        ))
                elif not url.startswith('https://'):
                    violations.append(
                        Violation(
                            ln,
                            f'`{prop}` URL must start with `https://`: {url}',
                        ))
                elif prop == 'cachedSourceDataUrl' and not url.startswith(
                        _PUBLIC_CACHE_PREFIX):
                    violations.append(
                        Violation(
                            ln,
                            f'`cachedSourceDataUrl` must start with '
                            f'`{_PUBLIC_CACHE_PREFIX}`, got: {url}',
                            category='private_cache',
                        ))
                elif prop == 'dataTransformationLogic' and (
                        not url.startswith(_LOGIC_PREFIX) or '/blob/' in url):
                    violations.append(
                        Violation(
                            ln,
                            f'`dataTransformationLogic` must point to a '
                            f'directory under `{_LOGIC_PREFIX}`, got: {url}',
                            category='blob_logic',
                        ))

    for prop in sorted(FORBIDDEN_PROPS):
        for ln, _ in props.get(prop, []):
            category = ('data_build_group'
                        if prop == 'dataBuildGroup' else 'general')
            violations.append(
                Violation(
                    ln,
                    f'`{prop}` must not be set in hand-written provenance.mcf.',
                    category=category,
                ))

    is_manual = (not has_sibling_manifest and
                 [v for _, v in props.get('automaticRefreshType', [])
                 ] == ['dcid:NoAutomaticRefresh'])
    for prop in sorted(AUTO_ONLY_FORBIDDEN_PROPS):
        for ln, raw in props.get(prop, []):
            if not is_manual:
                violations.append(
                    Violation(
                        ln,
                        f'`{prop}` must not be set in hand-written '
                        f'provenance.mcf for automated imports.',
                    ))
            else:
                vals = _parse_quoted_values(raw)
                if not vals or any(not _ISO_DATE_RE.match(v) for v in vals):
                    violations.append(
                        Violation(
                            ln,
                            f'`{prop}` must be quoted YYYY, YYYY-MM, or '
                            f'YYYY-MM-DD, got: {raw}',
                        ))

    for ln, raw in props.get('sourceReleaseFrequency', []):
        vals = _parse_quoted_values(raw)
        if not vals or any(not _ISO_DURATION_RE.match(v) for v in vals):
            violations.append(
                Violation(
                    ln,
                    f'`sourceReleaseFrequency` must be quoted ISO-8601 '
                    f'duration (e.g. "P1Y"), got: {raw}',
                ))

    for prop in sorted(ISO_DATE_PROPS):
        for ln, raw in props.get(prop, []):
            vals = _parse_quoted_values(raw)
            if not vals or any(not _ISO_DATE_RE.match(v) for v in vals):
                violations.append(
                    Violation(
                        ln,
                        f'`{prop}` must be quoted YYYY, YYYY-MM, or '
                        f'YYYY-MM-DD, got: {raw}',
                    ))

    sched_entries = props.get('automaticRefreshSchedule', [])
    sched_syntax_valid = True
    parsed_scheds: list[tuple[int, str, list[str]]] = []
    for ln, raw in sched_entries:
        vals = _parse_quoted_values(raw)
        if not vals or any(len(v.split()) != 5 for v in vals):
            sched_syntax_valid = False
            violations.append(
                Violation(
                    ln,
                    f'`automaticRefreshSchedule` must be a quoted 5-field '
                    f'cron expression, got: {raw}',
                ))
        else:
            parsed_scheds.append((ln, raw, vals))

    if (expected_cron_schedules and import_id and
            import_id in expected_cron_schedules):
        expected_cron = expected_cron_schedules[import_id]
        if not sched_entries:
            violations.append(
                Violation(
                    1,
                    f'Missing `automaticRefreshSchedule` matching manifest '
                    f'`cron_schedule` "{expected_cron}" for `{import_id}`.',
                ))
        elif sched_syntax_valid:
            for ln, raw, vals in parsed_scheds:
                if vals != [expected_cron]:
                    violations.append(
                        Violation(
                            ln,
                            f'`automaticRefreshSchedule` {raw} does not match '
                            f'manifest `cron_schedule` "{expected_cron}" for '
                            f'`{import_id}`.',
                        ))

    return violations


def _is_under(path: str, roots: list[str]) -> bool:
    """Returns whether `path` equals or is inside one of `roots`."""
    abs_path = os.path.abspath(path)
    for root in roots:
        abs_root = os.path.abspath(root)
        if abs_path == abs_root or abs_path.startswith(
                abs_root.rstrip(os.sep) + os.sep):
            return True
    return False


def _iter_manifest_node_mcf_items(
        data: object,
        m_rel: str) -> tuple[list[tuple[str, str, str]], list[str]]:
    """Extracts `(import_name, node_mcf_item, cron_schedule)` and errors."""
    items_out: list[tuple[str, str, str]] = []
    errors: list[str] = []
    if not isinstance(data, dict):
        errors.append(f'{m_rel}: manifest root must be a JSON object.')
        return items_out, errors
    specs = data.get('import_specifications', [])
    if not isinstance(specs, list):
        errors.append(f'{m_rel}: `import_specifications` must be a list.')
        return items_out, errors
    for idx, spec in enumerate(specs):
        if not isinstance(spec, dict):
            errors.append(
                f'{m_rel}: `import_specifications[{idx}]` must be an object.')
            continue
        imp_name = spec.get('import_name', '')
        if not isinstance(imp_name, str):
            errors.append(
                f'{m_rel}: `import_specifications[{idx}].import_name` must '
                'be a string.')
            continue
        raw_cron = spec.get('cron_schedule')
        cron_schedule = ''
        if raw_cron is not None:
            if not isinstance(raw_cron, str):
                errors.append(
                    f'{m_rel}: `cron_schedule` for `{imp_name}` must be a '
                    'string.')
                continue
            cron_schedule = raw_cron.strip()
        inputs = spec.get('import_inputs', [])
        if inputs is None:
            continue
        if not isinstance(inputs, list):
            errors.append(
                f'{m_rel}: `import_inputs` for `{imp_name}` must be a list.')
            continue
        for in_idx, inp in enumerate(inputs):
            if not isinstance(inp, dict):
                errors.append(
                    f'{m_rel}: `import_inputs[{in_idx}]` for `{imp_name}` '
                    'must be an object.')
                continue
            nm = inp.get('node_mcf')
            if not nm:
                continue
            if isinstance(nm, str):
                items_out.append((imp_name, nm, cron_schedule))
            elif isinstance(nm, list):
                for entry in nm:
                    if not isinstance(entry, str):
                        errors.append(
                            f'{m_rel}: `node_mcf` entries for `{imp_name}` '
                            'must be strings.')
                    elif entry:
                        items_out.append((imp_name, entry, cron_schedule))
            else:
                errors.append(
                    f'{m_rel}: `node_mcf` for `{imp_name}` must be a string '
                    'or list of strings.')
    return items_out, errors


def _discover_files(paths: list[str]) -> tuple[list[str], list[str]]:
    """Finds `manifest.json` and `*provenance.mcf` files under `paths`."""
    manifests = set()
    prov_mcfs = set()
    direct_manifests = set()

    for path in paths:
        if os.path.isfile(path):
            abs_p = os.path.abspath(path)
            name = os.path.basename(path)
            parent = os.path.dirname(abs_p)
            if name == 'manifest.json':
                manifests.add(abs_p)
                direct_manifests.add(abs_p)
                # Include sibling *provenance.mcf files to detect unreferenced ones.
                try:
                    for fn in sorted(os.listdir(parent)):
                        if fn.endswith('provenance.mcf'):
                            sibling_mcf = os.path.join(parent, fn)
                            if os.path.isfile(sibling_mcf):
                                prov_mcfs.add(sibling_mcf)
                except OSError:
                    pass
            elif name.endswith('provenance.mcf'):
                prov_mcfs.add(abs_p)
                sibling_manifest = os.path.join(parent, 'manifest.json')
                if os.path.isfile(sibling_manifest):
                    manifests.add(sibling_manifest)
        else:
            for dirpath, dirnames, filenames in os.walk(path):
                dirnames[:] = sorted(
                    d for d in dirnames if d not in EXCLUDED_DIRS)
                for fn in sorted(filenames):
                    full = os.path.abspath(os.path.join(dirpath, fn))
                    if fn == 'manifest.json':
                        manifests.add(full)
                    elif fn.endswith('provenance.mcf'):
                        prov_mcfs.add(full)

    # When linting a manifest.json directly, include any referenced *provenance.mcf.
    for m_path in sorted(direct_manifests):
        m_dir = os.path.dirname(m_path)
        try:
            with open(m_path, encoding='utf-8') as f:
                data = json.load(f)
        except (OSError, UnicodeDecodeError, ValueError):
            continue
        node_items, _ = _iter_manifest_node_mcf_items(data, m_path)
        for _, item, _ in node_items:
            if glob.has_magic(item):
                for matched in sorted(
                        glob.glob(os.path.normpath(os.path.join(m_dir, item)))):
                    if os.path.isfile(matched) and matched.endswith(
                            'provenance.mcf'):
                        prov_mcfs.add(os.path.abspath(matched))
            elif item.endswith('provenance.mcf'):
                candidate = os.path.normpath(os.path.join(m_dir, item))
                if os.path.isfile(candidate):
                    prov_mcfs.add(os.path.abspath(candidate))

    return sorted(manifests), sorted(prov_mcfs)


def run(
    paths: list[str],
    repo_root: str = _REPO_ROOT,
    excluded_missing_source: frozenset[str] = EXCLUDED_MISSING_SOURCE_FILES,
    excluded_private_cache: frozenset[str] = EXCLUDED_PRIVATE_CACHE_FILES,
    excluded_blob_logic: frozenset[str] = EXCLUDED_BLOB_LOGIC_FILES,
    excluded_databuildgroup: frozenset[str] = EXCLUDED_DATABUILDGROUP_FILES,
) -> int:
    """Validates `*provenance.mcf` and `manifest.json` files under `paths`."""
    start = time.monotonic()
    missing_paths = [p for p in paths if not os.path.exists(p)]
    if missing_paths:
        for p in missing_paths:
            print(f'{p}: no such file or directory', file=sys.stderr)
        return 1

    manifests, prov_mcfs = _discover_files(paths)
    manifest_by_dir: dict[str, str] = {}
    referenced_mcfs: dict[str, list[str]] = {}
    referenced_crons: dict[str, dict[str, str]] = {}
    manifest_errors: list[str] = []

    for m_abs in manifests:
        m_rel = os.path.relpath(m_abs, repo_root).replace(os.sep, '/')
        m_dir = os.path.dirname(m_abs)
        manifest_by_dir[m_dir] = m_rel
        try:
            with open(m_abs, encoding='utf-8') as f:
                data = json.load(f)
        except (OSError, UnicodeDecodeError, ValueError) as e:
            manifest_errors.append(f'{m_rel}: invalid JSON: {e}')
            continue
        node_items, shape_errors = _iter_manifest_node_mcf_items(data, m_rel)
        manifest_errors.extend(shape_errors)
        for imp_name, item, cron_schedule in node_items:
            if glob.has_magic(item):
                pattern = os.path.normpath(os.path.join(m_dir, item))
                for matched in sorted(glob.glob(pattern)):
                    if os.path.isfile(matched) and matched.endswith(
                            'provenance.mcf'):
                        target_abs = os.path.abspath(matched)
                        refs = referenced_mcfs.setdefault(target_abs, [])
                        if imp_name not in refs:
                            refs.append(imp_name)
                        if cron_schedule:
                            referenced_crons.setdefault(
                                target_abs, {})[imp_name] = cron_schedule
                continue
            if not item.endswith('provenance.mcf'):
                continue
            target_abs = os.path.abspath(
                os.path.normpath(os.path.join(m_dir, item)))
            refs = referenced_mcfs.setdefault(target_abs, [])
            if imp_name not in refs:
                refs.append(imp_name)
            if cron_schedule:
                referenced_crons.setdefault(target_abs,
                                            {})[imp_name] = cron_schedule
            if not os.path.isfile(target_abs):
                manifest_errors.append(
                    f'{m_rel}: `node_mcf` entry `{item}` does not exist '
                    f'(expected by `{imp_name}`).')

    num_checked = 0
    num_failed = 0
    found_violations = bool(manifest_errors)
    for err in manifest_errors:
        print(err)

    exclusion_rules = [
        ('missing_source', 'EXCLUDED_MISSING_SOURCE_FILES',
         excluded_missing_source),
        ('private_cache', 'EXCLUDED_PRIVATE_CACHE_FILES',
         excluded_private_cache),
        ('blob_logic', 'EXCLUDED_BLOB_LOGIC_FILES', excluded_blob_logic),
        ('data_build_group', 'EXCLUDED_DATABUILDGROUP_FILES',
         excluded_databuildgroup),
    ]
    exclusion_map = {cat: exc for cat, _, exc in exclusion_rules}
    seen_categories: dict[str, set[str]] = {
        cat: set() for cat, _, _ in exclusion_rules
    }
    seen_files: set[str] = set()
    early_failed_files: set[str] = set()

    for p_abs in prov_mcfs:
        rel_path = os.path.relpath(p_abs, repo_root).replace(os.sep, '/')
        seen_files.add(rel_path)
        num_checked += 1
        try:
            with open(p_abs, encoding='utf-8') as f:
                src = f.read()
        except (OSError, UnicodeDecodeError) as e:
            num_failed += 1
            found_violations = True
            early_failed_files.add(rel_path)
            print(f'{rel_path}: cannot read file: {e}')
            continue

        raw_violations = lint_mcf_source(
            src,
            filename=p_abs,
            expected_import_names=referenced_mcfs.get(p_abs),
            has_sibling_manifest=(os.path.dirname(p_abs) in manifest_by_dir),
            is_referenced_by_manifest=(p_abs in referenced_mcfs),
            expected_cron_schedules=referenced_crons.get(p_abs),
        )
        if any(v.category == 'structure' for v in raw_violations):
            early_failed_files.add(rel_path)
        for v in raw_violations:
            seen_categories.setdefault(v.category, set()).add(rel_path)

        kept = [
            v for v in raw_violations
            if rel_path not in exclusion_map.get(v.category, frozenset())
        ]
        if kept:
            num_failed += 1
            found_violations = True
            for v in kept:
                print(f'{rel_path}:{v.line}: {v.message}')

    stale_entries = []
    for cat, list_name, exc_set in exclusion_rules:
        for rel_path in sorted(exc_set):
            if not _is_under(os.path.join(repo_root, rel_path), paths):
                continue
            if rel_path in early_failed_files:
                continue
            if rel_path not in seen_files:
                stale_entries.append(
                    f"{rel_path}: listed in {list_name}, but file wasn't found."
                )
            elif rel_path not in seen_categories.get(cat, set()):
                stale_entries.append(
                    f'{rel_path}: listed in {list_name}, but no longer has '
                    f'this violation.')

    for msg in stale_entries:
        print(msg)

    duration = time.monotonic() - start
    print(f'Checked {num_checked} Provenance MCF files ({len(manifests)} '
          f'manifests), {num_failed} failed, {len(manifest_errors)} '
          f'manifest errors ({duration:.1f}s).')
    if found_violations:
        print(
            'ERROR: Provenance MCF lint violations found. See '
            'docs/provenance_metadata.md and tools/lint/README.md.',
            file=sys.stderr,
        )
    if stale_entries:
        print(
            'ERROR: Remove stale entries listed above from '
            'tools/lint/provenance_mcf_lint.py.',
            file=sys.stderr,
        )
    return 1 if found_violations or stale_entries else 0


def main(argv: list[str]) -> int:
    return run(argv[1:] or [_REPO_ROOT])


if __name__ == '__main__':
    sys.exit(main(sys.argv))
