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
"""Compiles extract_properties.json from google3 seeds, curated_ids.csv, and Wikidata."""

import csv
import json
import os
import sys
from typing import Any, Dict, Optional, Tuple

from absl import app
from absl import flags
from absl import logging

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, '..', '..', '..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from scripts.wikidata.common import gcs_cache

SPARQL_ENDPOINT = 'https://query-next.wikidata.org/sparql'
USER_AGENT = ('DataCommonsWikidataPropertyCompiler/1.0 '
              '(https://datacommons.org; support@datacommons.org)')

# Core place, hierarchy, geography, and lifecycle properties (from magic_query.sql + schema).
CORE_PROPERTIES: Dict[str, Dict[str, str]] = {
    'P31': {
        'name': 'instance of',
        'dc_name': 'typeOf'
    },
    'P279': {
        'name': 'subclass of',
        'dc_name': 'subClassOf'
    },
    'P131': {
        'name': 'located in admin territorial entity',
        'dc_name': 'containedInPlace'
    },
    'P17': {
        'name': 'country',
        'dc_name': 'country'
    },
    'P30': {
        'name': 'continent',
        'dc_name': 'continent'
    },
    'P36': {
        'name': 'capital',
        'dc_name': 'administrativeCapital'
    },
    'P150': {
        'name': 'contains admin territorial entity',
        'dc_name': 'containsPlace'
    },
    'P625': {
        'name': 'coordinate location',
        'dc_name': 'location'
    },
    'P2044': {
        'name': 'elevation above sea level',
        'dc_name': 'elevation'
    },
    'P421': {
        'name': 'located in time zone',
        'dc_name': 'timezone'
    },
    'P571': {
        'name': 'inception',
        'dc_name': 'inceptionDate'
    },
    'P576': {
        'name': 'dissolved, abolished or demolished date',
        'dc_name': 'dissolutionDate'
    },
    'P1366': {
        'name': 'replaced by',
        'dc_name': 'supersededBy'
    },
    'P1365': {
        'name': 'replaces',
        'dc_name': 'replaces'
    },
    'P460': {
        'name': 'said to be the same as',
        'dc_name': 'sameAs'
    },
}

# Canonical DCID-assignable & resolvable IDs (from wikidataid_mapping.sql & mcf_vocab.h).
CANONICAL_EXTERNAL_IDS: Dict[str, Dict[str, str]] = {
    'P297': {
        'name': 'ISO 3166-1 alpha-2 code',
        'dc_name': 'countryAlpha2Code'
    },
    'P298': {
        'name': 'ISO 3166-1 alpha-3 code',
        'dc_name': 'countryAlpha3Code'
    },
    'P299': {
        'name': 'ISO 3166-1 numeric code',
        'dc_name': 'countryNumericCode'
    },
    'P300': {
        'name': 'ISO 3166-2 code',
        'dc_name': 'isoCode'
    },
    'P605': {
        'name': 'NUTS code',
        'dc_name': 'nutsCode'
    },
    'P782': {
        'name': 'LAU',
        'dc_name': 'lauCode'
    },
    'P774': {
        'name': 'FIPS 55-3 (locations in the US)',
        'dc_name': 'fips553'
    },
    'P882': {
        'name': 'FIPS 6-4 (US counties)',
        'dc_name': 'fips64'
    },
    'P5087': {
        'name': 'FIPS 5-2 numeric code',
        'dc_name': 'fips52Numeric'
    },
    'P901': {
        'name': 'FIPS 10-4 (countries and regions)',
        'dc_name': 'fips104'
    },
    'P2483': {
        'name': 'NCES District ID',
        'dc_name': 'ncesDistrictId'
    },
    'P1566': {
        'name': 'GeoNames ID',
        'dc_name': 'geoNamesId'
    },
    'P635': {
        'name': 'ISTAT ID',
        'dc_name': 'istatId'
    },
    'P964': {
        'name': 'Austrian municipality key',
        'dc_name': 'austrianMunicipalityKey'
    },
    'P5578': {
        'name': 'Indian census area code (2011)',
        'dc_name': 'indianCensusAreaCode2011'
    },
    'P3213': {
        'name': 'Indian census area code (2001)',
        'dc_name': 'indianCensusAreaCode2001'
    },
    'P6425': {
        'name': 'LGD local body code',
        'dc_name': 'indiaLgdLocalBodyCode'
    },
}

# Time-varying quantitative statistics (all statements & date qualifiers preserved).
STAT_PROPERTIES: Dict[str, Dict[str, Any]] = {
    'P1082': {
        'name': 'population',
        'dc_name': 'Count_Person',
        'extract_all_dates': True,
    },
    'P2046': {
        'name': 'area',
        'dc_name': 'area',
        'extract_all_dates': True,
    },
    'P2131': {
        'name': 'nominal GDP',
        'dc_name': 'Amount_EconomicActivity_GrossDomesticProduction_Nominal',
        'extract_all_dates': True,
    },
    'P2132': {
        'name':
            'nominal GDP per capita',
        'dc_name':
            'Amount_EconomicActivity_GrossDomesticProduction_Nominal_PerCapita',
        'extract_all_dates':
            True,
    },
    'P1198': {
        'name': 'unemployment rate',
        'dc_name': 'UnemploymentRate_Person',
        'extract_all_dates': True,
    },
    'P2250': {
        'name': 'life expectancy',
        'dc_name': 'LifeExpectancy_Person',
        'extract_all_dates': True,
    },
}


def parse_curated_ids_csv(
    csv_path: str,
) -> Tuple[Dict[str, Dict[str, str]], Dict[str, Dict[str, str]]]:
    """Parses curated_ids.csv into (kept_external_ids, rejected_properties)."""
    kept: Dict[str, Dict[str, str]] = {}
    rejected: Dict[str, Dict[str, str]] = {}
    with open(csv_path, 'r', encoding='utf-8') as f:
        reader = csv.DictReader(f)
        for row in reader:
            id_space = (row.get('id_space') or '').strip()
            if 'Property:P' not in id_space:
                continue
            pid = id_space.rsplit('Property:', 1)[-1].strip()
            name = (row.get('name') or '').strip()
            filt = (row.get('filter (reason)') or '').strip()
            dc_name = (row.get('new_name') or row.get('generated_id') or
                       '').strip()
            if filt.startswith('Y'):
                rejected[pid] = {'name': name, 'reason': filt}
            else:
                kept[pid] = {'name': name, 'dc_name': dc_name}
    return kept, rejected


def query_wikidata_identifier_properties(
    endpoint: str = SPARQL_ENDPOINT,
    max_retries: int = 5,
) -> Dict[str, Dict[str, str]]:
    """Queries Wikidata SPARQL for place and identifier property classes."""
    query = """
    SELECT DISTINCT ?prop ?propLabel ?datatype WHERE {
      VALUES ?cls { wd:Q19829908 wd:Q18614948 wd:Q55977691 wd:Q19847637 wd:Q6545185 }
      ?prop wikibase:propertyType ?datatype ;
            wdt:P31/wdt:P279* ?cls .
      SERVICE wikibase:label { bd:serviceParam wikibase:language "en". }
    }
    """
    data = gcs_cache.query_sparql_json(
        query=query,
        endpoint=endpoint,
        user_agent=USER_AGENT,
        timeout=60,
        max_retries=max_retries,
    )
    results: Dict[str, Dict[str, str]] = {}
    for row in data.get('results', {}).get('bindings', []):
        pid = row['prop']['value'].rsplit('/', 1)[-1]
        label = row.get('propLabel', {}).get('value', pid)
        datatype = row['datatype']['value'].rsplit('#', 1)[-1]
        results[pid] = {'label': label, 'datatype': datatype}
    return results


def compile_property_config(
    curated_ids_csv: Optional[str] = None,
    sparql_props: Optional[Dict[str, Dict[str, str]]] = None,
) -> Tuple[Dict[str, Any], Dict[str, Dict[str, str]]]:
    """Builds extract_properties.json dict and unreviewed candidate dict."""
    external_ids = dict(CANONICAL_EXTERNAL_IDS)
    rejected: Dict[str, Dict[str, str]] = {}

    if curated_ids_csv and os.path.exists(curated_ids_csv):
        kept, rej = parse_curated_ids_csv(curated_ids_csv)
        for pid, info in kept.items():
            if pid not in external_ids:
                external_ids[pid] = info
        for pid, info in rej.items():
            # Canonical DCIDs (e.g. P297/P298/P605/P2483) override curated_ids filter=Y.
            if pid not in external_ids and pid not in CORE_PROPERTIES and pid not in STAT_PROPERTIES:
                rejected[pid] = info

    known_all = (set(CORE_PROPERTIES) | set(external_ids) |
                 set(STAT_PROPERTIES) | set(rejected))
    candidates: Dict[str, Dict[str, str]] = {}
    if sparql_props:
        for pid, info in sparql_props.items():
            if pid not in known_all:
                candidates[pid] = info

    config = {
        'description': (
            'Compiled exhaustive Wikidata property list for Stage 1 extraction. '
            'All dated statements and qualifiers are preserved losslessly.'),
        'core_properties': dict(sorted(CORE_PROPERTIES.items())),
        'external_id_properties': dict(sorted(external_ids.items())),
        'stat_properties': dict(sorted(STAT_PROPERTIES.items())),
        'rejected_properties': dict(sorted(rejected.items())),
    }
    return config, candidates


def _define_flags():
    flags.DEFINE_string(
        'curated_ids_csv', '',
        'Path to google3 datacommons/import/otherids/wikidata_ids/curated_ids.csv.'
    )
    flags.DEFINE_string(
        'output_json',
        os.path.join(_SCRIPT_DIR, 'extract_properties.json'),
        'Output path for compiled extract_properties.json.',
    )
    flags.DEFINE_string(
        'candidates_csv',
        '',
        'Optional output CSV for unreviewed Wikidata properties from SPARQL.',
    )
    flags.DEFINE_bool(
        'query_sparql',
        False,
        'Whether to query query-next.wikidata.org for unreviewed place/ID properties.',
    )


def main(_):
    FLAGS = flags.FLAGS
    sparql_props = None
    if FLAGS.query_sparql:
        logging.info('Querying Wikidata SPARQL property catalog...')
        sparql_props = query_wikidata_identifier_properties()
        logging.info('Fetched %d Wikidata properties from SPARQL.',
                     len(sparql_props))

    config, candidates = compile_property_config(
        curated_ids_csv=FLAGS.curated_ids_csv or None,
        sparql_props=sparql_props,
    )
    with open(FLAGS.output_json, 'w', encoding='utf-8') as f:
        json.dump(config, f, indent=2, sort_keys=True)
        f.write('\n')
    logging.info(
        'Wrote %s (%d core, %d external IDs, %d stats, %d rejected).',
        FLAGS.output_json,
        len(config['core_properties']),
        len(config['external_id_properties']),
        len(config['stat_properties']),
        len(config['rejected_properties']),
    )

    if FLAGS.candidates_csv and candidates:
        with open(FLAGS.candidates_csv, 'w', encoding='utf-8', newline='') as f:
            writer = csv.writer(f)
            writer.writerow(['property_id', 'label', 'datatype'])
            for pid, info in sorted(candidates.items(),
                                    key=lambda kv: int(kv[0][1:])):
                writer.writerow([pid, info['label'], info['datatype']])
        logging.info('Wrote %d candidate properties to %s.', len(candidates),
                     FLAGS.candidates_csv)


if __name__ == '__main__':
    _define_flags()
    app.run(main)
