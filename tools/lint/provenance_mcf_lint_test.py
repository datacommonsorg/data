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

import contextlib
import io
import json
import os
import tempfile
import textwrap
import unittest

from tools.lint import provenance_mcf_lint

_VALID_MCF = textwrap.dedent("""\
    Node: dcid:dc/base/ExampleImport
    typeOf: dcid:Provenance
    source: dcid:dc/s/ExampleOrg
    isPartOf: dcid:dc/d/ExampleOrg_ExampleDataset
    provenanceCategory: dcid:StatisticsProvenance
    url: "https://example.org/dataset"
    sourceDataUrl: "https://example.org/data.csv"
    cachedSourceDataUrl: "https://console.cloud.google.com/storage/browser/datacommons_public/unresolved_mcf/example/latest/input_files"
    license: "https://example.org/license"
    licenseType: dcid:PublicDomain
    processingMethod: dcid:StatVarProcessor
    dataTransformationLogic: "https://github.com/datacommonsorg/data/tree/master/statvar_imports/example"
    entityResolutionType: dcid:IdBasedKgResolution
    automaticRefreshType: dcid:GCPCloudRunAutomaticRefresh
    automaticRefreshSchedule: "0 5 * * 1"
    sourceReleaseFrequency: "P1Y"
    earliestObservationDate: "2010-01-01"
""")


def _lint(source, **kwargs):
    return provenance_mcf_lint.lint_mcf_source(
        textwrap.dedent(source).lstrip('\n'), **kwargs)


class LintMcfSourceTest(unittest.TestCase):

    def test_valid_mcf_passes(self):
        self.assertEqual(_lint(_VALID_MCF, filename='provenance.mcf'), [])

    def test_default_string_filename_skips_basename_check(self):
        self.assertEqual(_lint(_VALID_MCF), [])

    def test_valid_named_provenance_mcf_passes(self):
        violations = _lint(
            _VALID_MCF,
            filename='ExampleImport_provenance.mcf',
            expected_import_names=['ExampleImport'],
            has_sibling_manifest=True,
            is_referenced_by_manifest=True,
        )
        self.assertEqual(violations, [])

    def test_in_block_hash_comment_passes(self):
        with_comment = _VALID_MCF.replace(
            'url: "https://example.org/dataset"\n',
            '# Comment inside block should not split the node.\n'
            'url: "https://example.org/dataset"\n',
        )
        self.assertEqual(_lint(with_comment, filename='provenance.mcf'), [])

    def test_leading_utf8_bom_passes(self):
        self.assertEqual(
            _lint('\ufeff' + _VALID_MCF, filename='provenance.mcf'), [])

    def test_empty_and_two_blocks_fail(self):
        for label, src, expected_msg in [
            ('empty', '# comment only\n\n',
             'Expected exactly 1 Provenance node, found 0.'),
            ('two_blocks', _VALID_MCF + '\n' + _VALID_MCF,
             'Expected exactly 1 Provenance node, found 2.'),
        ]:
            with self.subTest(label=label):
                violations = _lint(src, filename='provenance.mcf')
                self.assertEqual(len(violations), 1)
                self.assertEqual(violations[0].line, 1)
                self.assertEqual(violations[0].category, 'structure')
                self.assertEqual(violations[0].message, expected_msg)

    def test_missing_colon_and_empty_property_name_fail(self):
        src = _VALID_MCF + 'line without colon\n: "https://example.org"\n:\n'
        violations = _lint(src, filename='provenance.mcf')
        self.assertEqual([(v.line, v.message) for v in violations], [
            (18, 'Expected `property: value`, got: line without colon'),
            (19,
             'Expected non-empty property name, got: : "https://example.org"'),
            (20, 'Expected non-empty property name, got: :'),
        ])

    def test_multiple_quoted_urls_and_trailing_comma(self):
        multi_url = _VALID_MCF.replace(
            'sourceDataUrl: "https://example.org/data.csv"',
            'sourceDataUrl: "https://example.org/a.csv", "https://example.org/b.csv"',
        )
        self.assertEqual(_lint(multi_url, filename='provenance.mcf'), [])

        trailing = _VALID_MCF.replace(
            'sourceDataUrl: "https://example.org/data.csv"',
            'sourceDataUrl: "https://example.org/a.csv", ',
        )
        violations = _lint(trailing, filename='provenance.mcf')
        self.assertEqual([(v.line, v.message) for v in violations], [
            (7, '`sourceDataUrl` must be quoted URL string(s), '
             'got: "https://example.org/a.csv",'),
        ])

    def test_filename_mismatch_fails(self):
        violations = _lint(_VALID_MCF, filename='Wrong_provenance.mcf')
        self.assertEqual(len(violations), 1)
        self.assertEqual(violations[0].line, 1)
        self.assertIn('Filename `Wrong_provenance.mcf`', violations[0].message)

    def test_invalid_node_dcid_and_missing_node_fail(self):
        bad = _VALID_MCF.replace('dcid:dc/base/ExampleImport', 'dcid:Example')
        violations = _lint(bad, filename='provenance.mcf')
        self.assertEqual(len(violations), 1)
        self.assertEqual(violations[0].line, 1)
        self.assertIn('dcid:dc/base/<ImportName>', violations[0].message)

        no_node = '\n'.join(line for line in _VALID_MCF.splitlines()
                            if not line.startswith('Node:'))
        violations = _lint(no_node, filename='provenance.mcf')
        self.assertEqual(len(violations), 1)
        self.assertEqual(violations[0].message,
                         'Expected exactly one `Node:` property.')

    def test_wrong_typeof_fails(self):
        bad = _VALID_MCF.replace('typeOf: dcid:Provenance',
                                 'typeOf: dcid:Dataset')
        violations = _lint(bad, filename='provenance.mcf')
        self.assertEqual([(v.line, v.message) for v in violations],
                         [(2, '`typeOf` must be `dcid:Provenance`.')])

    def test_enum_validation(self):
        for label, old, new, substr in [
            ('quoted_enum', 'dcid:PublicDomain', '"dcid:PublicDomain"',
             'unquoted `dcid:`'),
            ('unknown_enum', 'dcid:PublicDomain', 'dcid:MadeUpLicense',
             'Unknown `licenseType`'),
        ]:
            with self.subTest(label=label):
                violations = _lint(_VALID_MCF.replace(old, new),
                                   filename='provenance.mcf')
                self.assertEqual(len(violations), 1)
                self.assertIn(substr, violations[0].message)

    def test_source_dataset_and_is_based_on_prefixes(self):
        valid_based_on = _VALID_MCF + 'isBasedOn: dcid:dc/base/ParentImport\n'
        self.assertEqual(_lint(valid_based_on, filename='provenance.mcf'), [])

        for label, src_text, substr in [
            ('bad_source',
             _VALID_MCF.replace('dcid:dc/s/ExampleOrg',
                                'dcid:dc/d/WrongPrefix'),
             '`source` must match'),
            ('bad_is_part_of',
             _VALID_MCF.replace('dcid:dc/d/ExampleOrg_ExampleDataset',
                                'dcid:dc/s/WrongPrefix'),
             '`isPartOf` must match'),
            ('quoted_is_based_on',
             _VALID_MCF + 'isBasedOn: "dcid:dc/base/ParentImport"\n',
             '`isBasedOn` must use unquoted `dcid:`'),
        ]:
            with self.subTest(label=label):
                violations = _lint(src_text, filename='provenance.mcf')
                self.assertEqual(len(violations), 1)
                self.assertIn(substr, violations[0].message)

    def test_missing_source_fails_with_category(self):
        bad = '\n'.join(line for line in _VALID_MCF.splitlines()
                        if not line.startswith('source:'))
        violations = _lint(bad, filename='provenance.mcf')
        self.assertEqual([v.category for v in violations], ['missing_source'])

    def test_url_scheme_and_internal_paths_fail(self):
        for label, old, new, substr in [
            ('http_url', 'https://example.org/dataset',
             'http://example.org/dataset', 'must start with `https://`'),
            ('cns_path', 'https://example.org/data.csv',
             '/cns/jv-d/home/datcom/data.csv', 'internal path'),
        ]:
            with self.subTest(label=label):
                violations = _lint(_VALID_MCF.replace(old, new),
                                   filename='provenance.mcf')
                self.assertEqual(len(violations), 1)
                self.assertIn(substr, violations[0].message)

    def test_cached_source_and_logic_prefix_allowlists(self):
        bad_cache_urls = [
            'https://console.cloud.google.com/storage/browser/datcom-prod-imports/x',
            'https://console.cloud.google.com/storage/browser/datcom-dev-imports/x',
            'https://storage.googleapis.com/unresolved_mcf/x',
            'https://console.cloud.google.com/datacommons_public/x',
        ]
        for url in bad_cache_urls:
            with self.subTest(cached_url=url):
                bad = _VALID_MCF.replace(
                    'https://console.cloud.google.com/storage/browser/'
                    'datacommons_public/unresolved_mcf/example/latest/'
                    'input_files',
                    url,
                )
                violations = _lint(bad, filename='provenance.mcf')
                self.assertEqual([v.category for v in violations],
                                 ['private_cache'])

        bad_logic_urls = [
            'https://github.com/datacommonsorg/data/blob/master/scripts/x/README.md',
            'https://github.com/datacommonsorg/data/tree/main/statvar_imports/x',
            'https://github.com/someone/data/tree/master/statvar_imports/x',
        ]
        for url in bad_logic_urls:
            with self.subTest(logic_url=url):
                bad = _VALID_MCF.replace(
                    'https://github.com/datacommonsorg/data/tree/master/'
                    'statvar_imports/example',
                    url,
                )
                violations = _lint(bad, filename='provenance.mcf')
                self.assertEqual([v.category for v in violations],
                                 ['blob_logic'])

    def test_forbidden_props_and_manual_date_policy(self):
        with_date = _VALID_MCF + 'lastDataRefreshDate: "2026-01-01"\n'
        violations = _lint(
            with_date,
            filename='provenance.mcf',
            has_sibling_manifest=True,
            is_referenced_by_manifest=True,
        )
        self.assertEqual([(v.line, v.message) for v in violations], [
            (18, '`lastDataRefreshDate` must not be set in hand-written '
             'provenance.mcf for automated imports.'),
        ])

        manual_base = _VALID_MCF.replace('dcid:GCPCloudRunAutomaticRefresh',
                                         'dcid:NoAutomaticRefresh')
        manual_with_manifest = _lint(
            manual_base + 'lastDataRefreshDate: "2026-01-01"\n',
            filename='provenance.mcf',
            has_sibling_manifest=True,
            is_referenced_by_manifest=True,
        )
        self.assertEqual([(v.line, v.message) for v in manual_with_manifest], [
            (18, '`lastDataRefreshDate` must not be set in hand-written '
             'provenance.mcf for automated imports.'),
        ])
        manual_valid = (manual_base + 'lastDataRefreshDate: "2026-01-01"\n' +
                        'latestObservationDate: "2025"\n')
        self.assertEqual(
            _lint(manual_valid,
                  filename='provenance.mcf',
                  has_sibling_manifest=False),
            [],
        )

        manual_bad_date = manual_base + 'lastDataRefreshDate: "2026/01/01"\n'
        violations = _lint(manual_bad_date,
                           filename='provenance.mcf',
                           has_sibling_manifest=False)
        self.assertEqual([(v.line, v.message) for v in violations], [
            (18, '`lastDataRefreshDate` must be quoted YYYY, YYYY-MM, or '
             'YYYY-MM-DD, got: "2026/01/01"'),
        ])

        with_group = _VALID_MCF + 'dataBuildGroup: "auto1w"\n'
        violations = _lint(with_group, filename='provenance.mcf')
        self.assertEqual([v.category for v in violations], ['data_build_group'])

    def test_frequency_date_and_cron_formats(self):
        for label, src_text, substr in [
            ('frequency', _VALID_MCF.replace('"P1Y"', '"Never"'),
             'sourceReleaseFrequency'),
            ('earliest_obs_date',
             _VALID_MCF.replace('"2010-01-01"',
                                '"2010/01/01"'), 'earliestObservationDate'),
            ('imported_release_date',
             _VALID_MCF + 'importedSourceReleaseDate: "2026/02/01"\n',
             'importedSourceReleaseDate'),
            ('cron', _VALID_MCF.replace('"0 5 * * 1"',
                                        '"0 5 *"'), 'automaticRefreshSchedule'),
        ]:
            with self.subTest(label=label):
                violations = _lint(src_text, filename='provenance.mcf')
                self.assertEqual(len(violations), 1)
                self.assertIn(substr, violations[0].message)

    def test_expected_cron_schedule_parity(self):
        self.assertEqual(
            _lint(
                _VALID_MCF,
                filename='provenance.mcf',
                expected_cron_schedules={'ExampleImport': '0 5 * * 1'},
            ),
            [],
        )

        mismatch = _lint(
            _VALID_MCF,
            filename='provenance.mcf',
            expected_cron_schedules={'ExampleImport': '0 6 * * 2'},
        )
        self.assertEqual(len(mismatch), 1)
        self.assertEqual(mismatch[0].line, 15)
        self.assertIn('does not match manifest `cron_schedule` "0 6 * * 2"',
                      mismatch[0].message)

        missing = _lint(
            _VALID_MCF.replace('automaticRefreshSchedule: "0 5 * * 1"\n', ''),
            filename='provenance.mcf',
            expected_cron_schedules={'ExampleImport': '0 5 * * 1'},
        )
        self.assertEqual(len(missing), 1)
        self.assertEqual(missing[0].line, 1)
        self.assertIn('Missing `automaticRefreshSchedule`', missing[0].message)

        bad_syntax = _lint(
            _VALID_MCF.replace('"0 5 * * 1"', '"bad cron"'),
            filename='provenance.mcf',
            expected_cron_schedules={'ExampleImport': '0 6 * * 2'},
        )
        self.assertEqual(len(bad_syntax), 1)
        self.assertIn('quoted 5-field cron expression', bad_syntax[0].message)


class RunIntegrationTest(unittest.TestCase):

    def _run(
            self,
            root,
            paths=None,
            excluded_missing_source=frozenset(),
            excluded_private_cache=frozenset(),
            excluded_blob_logic=frozenset(),
            excluded_databuildgroup=frozenset(),
    ):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            code = provenance_mcf_lint.run(
                paths or [root],
                repo_root=root,
                excluded_missing_source=excluded_missing_source,
                excluded_private_cache=excluded_private_cache,
                excluded_blob_logic=excluded_blob_logic,
                excluded_databuildgroup=excluded_databuildgroup,
            )
        return code, buf.getvalue()

    def test_manifest_string_and_list_node_mcf_pass(self):
        for label, node_mcf in [
            ('str', 'provenance.mcf'),
            ('list', ['output/*.mcf', 'provenance.mcf']),
        ]:
            with self.subTest(node_mcf=label):
                with tempfile.TemporaryDirectory() as tmp:
                    imp_dir = os.path.join(tmp, 'statvar_imports', 'example')
                    os.makedirs(imp_dir)
                    with open(os.path.join(imp_dir, 'provenance.mcf'),
                              'w') as f:
                        f.write(_VALID_MCF)
                    manifest = {
                        'import_specifications': [{
                            'import_name':
                                'ExampleImport',
                            'import_inputs': [{
                                'template_mcf': 'out.tmcf',
                                'cleaned_csv': 'out.csv',
                                'node_mcf': node_mcf,
                            }],
                        }]
                    }
                    with open(os.path.join(imp_dir, 'manifest.json'), 'w') as f:
                        json.dump(manifest, f)
                    code, out = self._run(tmp)
                    self.assertEqual(code, 0, out)

    def test_multi_import_folder_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            imp_dir = os.path.join(tmp, 'statvar_imports', 'multi')
            os.makedirs(imp_dir)
            for imp in ('ImportA', 'ImportB'):
                with open(os.path.join(imp_dir, f'{imp}_provenance.mcf'),
                          'w') as f:
                    f.write(_VALID_MCF.replace('ExampleImport', imp))
            manifest = {
                'import_specifications': [
                    {
                        'import_name':
                            'ImportA',
                        'import_inputs': [{
                            'node_mcf': 'ImportA_provenance.mcf'
                        }],
                    },
                    {
                        'import_name':
                            'ImportB',
                        'import_inputs': [{
                            'node_mcf': ['out/*.mcf', 'ImportB_provenance.mcf']
                        }],
                    },
                ]
            }
            with open(os.path.join(imp_dir, 'manifest.json'), 'w') as f:
                json.dump(manifest, f)
            code, out = self._run(tmp)
            self.assertEqual(code, 0, out)

    def test_manifest_import_name_mismatch_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            imp_dir = os.path.join(tmp, 'statvar_imports', 'mismatch')
            os.makedirs(imp_dir)
            with open(os.path.join(imp_dir, 'Other_provenance.mcf'), 'w') as f:
                f.write(_VALID_MCF.replace('ExampleImport', 'Other'))
            manifest = {
                'import_specifications': [{
                    'import_name': 'WrongName',
                    'import_inputs': [{
                        'node_mcf': 'Other_provenance.mcf',
                    }],
                }]
            }
            with open(os.path.join(imp_dir, 'manifest.json'), 'w') as f:
                json.dump(manifest, f)
            code, out = self._run(tmp)
            self.assertEqual(code, 1, out)
            self.assertIn('does not match manifest import_name', out)

    def test_missing_node_mcf_and_unreferenced_sibling_fail(self):
        with tempfile.TemporaryDirectory() as tmp:
            imp_dir = os.path.join(tmp, 'statvar_imports', 'bad')
            os.makedirs(imp_dir)
            with open(os.path.join(imp_dir, 'Other_provenance.mcf'), 'w') as f:
                f.write(_VALID_MCF.replace('ExampleImport', 'Other'))
            manifest = {
                'import_specifications': [{
                    'import_name': 'WrongName',
                    'import_inputs': [{
                        'node_mcf': 'Missing_provenance.mcf',
                    }],
                }]
            }
            with open(os.path.join(imp_dir, 'manifest.json'), 'w') as f:
                json.dump(manifest, f)
            code, out = self._run(tmp)
            self.assertEqual(code, 1)
            self.assertIn('does not exist', out)
            self.assertIn('not referenced', out)

    def test_stale_ratchet_entry_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            imp_dir = os.path.join(tmp, 'statvar_imports', 'clean')
            os.makedirs(imp_dir)
            with open(os.path.join(imp_dir, 'provenance.mcf'), 'w') as f:
                f.write(_VALID_MCF)
            code, out = self._run(
                tmp,
                excluded_missing_source=frozenset({
                    'statvar_imports/clean/provenance.mcf',
                    'statvar_imports/deleted/provenance.mcf',
                }),
            )
            self.assertEqual(code, 1)
            self.assertIn('no longer has this violation', out)
            self.assertIn("file wasn't found", out)

    def test_early_failed_allowlisted_files_skip_stale_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            imp1 = os.path.join(tmp, 'statvar_imports', 'two_blocks')
            imp2 = os.path.join(tmp, 'statvar_imports', 'bad_utf8')
            os.makedirs(imp1)
            os.makedirs(imp2)
            with open(os.path.join(imp1, 'provenance.mcf'), 'w') as f:
                f.write(_VALID_MCF + '\n' + _VALID_MCF)
            with open(os.path.join(imp2, 'provenance.mcf'), 'wb') as f:
                f.write(b'\xff\xfe\x00\x00')
            code, out = self._run(
                tmp,
                excluded_missing_source=frozenset({
                    'statvar_imports/two_blocks/provenance.mcf',
                    'statvar_imports/bad_utf8/provenance.mcf',
                }),
            )
            self.assertEqual(code, 1, out)
            self.assertIn('Expected exactly 1 Provenance node, found 2.', out)
            self.assertIn('cannot read file', out)
            self.assertNotIn('no longer has this violation', out)

    def test_malformed_manifest_shapes_fail_gracefully(self):
        bad_shapes = [
            [],
            {
                'import_specifications': None
            },
            {
                'import_specifications': [{
                    'import_name': 'A',
                    'import_inputs': [{
                        'node_mcf': [None]
                    }]
                }]
            },
        ]
        for idx, shape in enumerate(bad_shapes):
            with self.subTest(case=idx):
                with tempfile.TemporaryDirectory() as tmp:
                    imp_dir = os.path.join(tmp, 'statvar_imports', 'bad_shape')
                    os.makedirs(imp_dir)
                    with open(os.path.join(imp_dir, 'manifest.json'), 'w') as f:
                        json.dump(shape, f)
                    code, out = self._run(tmp)
                    self.assertEqual(code, 1, out)
                    self.assertIn('1 manifest errors', out)

    def test_single_file_discovery_and_orphan_detection(self):
        with tempfile.TemporaryDirectory() as tmp:
            imp_dir = os.path.join(tmp, 'statvar_imports', 'single')
            os.makedirs(imp_dir)
            readme = os.path.join(imp_dir, 'README.md')
            manifest_path = os.path.join(imp_dir, 'manifest.json')
            prov_path = os.path.join(imp_dir, 'provenance.mcf')
            with open(readme, 'w') as f:
                f.write('readme\n')
            with open(prov_path, 'w') as f:
                f.write(_VALID_MCF)
            with open(manifest_path, 'w') as f:
                json.dump(
                    {
                        'import_specifications': [{
                            'import_name': 'ExampleImport',
                            'import_inputs': [{
                                'cleaned_csv': 'out.csv'
                            }],
                        }]
                    }, f)

            code, out = self._run(tmp, paths=[readme])
            self.assertEqual(code, 0, out)
            self.assertIn('Checked 0 Provenance MCF files (0 manifests)', out)

            code, out = self._run(tmp, paths=[manifest_path])
            self.assertEqual(code, 1, out)
            self.assertIn('not referenced in any sibling manifest.json', out)

    def test_glob_node_mcf_handling(self):
        for label, node_mcf in [
            ('bracket_glob', ['output/sv[s].mcf', 'provenance.mcf']),
            ('wildcard_covering_prov', ['*.mcf']),
        ]:
            with self.subTest(label=label):
                with tempfile.TemporaryDirectory() as tmp:
                    imp_dir = os.path.join(tmp, 'statvar_imports', 'globbed')
                    os.makedirs(imp_dir)
                    with open(os.path.join(imp_dir, 'provenance.mcf'),
                              'w') as f:
                        f.write(_VALID_MCF)
                    manifest = {
                        'import_specifications': [{
                            'import_name': 'ExampleImport',
                            'import_inputs': [{
                                'node_mcf': node_mcf
                            }],
                        }]
                    }
                    with open(os.path.join(imp_dir, 'manifest.json'), 'w') as f:
                        json.dump(manifest, f)
                    code, out = self._run(tmp)
                    self.assertEqual(code, 0, out)

    def test_missing_cli_path_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = os.path.join(tmp, 'does_not_exist')
            code, out = self._run(tmp, paths=[missing])
            self.assertEqual(code, 1, out)
            self.assertIn('no such file or directory', out)

    def test_manifest_cron_schedule_parity(self):
        for label, cron_val, expected_code, expected_substr in [
            ('matching', '0 5 * * 1', 0, None),
            ('mismatch', '0 6 * * 2', 1, 'does not match manifest'),
            ('non_string', 123, 1, '`cron_schedule` for `ExampleImport`'),
            ('omitted', None, 0, None),
        ]:
            with self.subTest(case=label):
                with tempfile.TemporaryDirectory() as tmp:
                    imp_dir = os.path.join(tmp, 'statvar_imports', 'cron')
                    os.makedirs(imp_dir)
                    prov_path = os.path.join(imp_dir, 'provenance.mcf')
                    manifest_path = os.path.join(imp_dir, 'manifest.json')
                    with open(prov_path, 'w') as f:
                        f.write(_VALID_MCF)
                    spec = {
                        'import_name': 'ExampleImport',
                        'import_inputs': [{
                            'node_mcf': 'provenance.mcf'
                        }],
                    }
                    if cron_val is not None:
                        spec['cron_schedule'] = cron_val
                    with open(manifest_path, 'w') as f:
                        json.dump({'import_specifications': [spec]}, f)

                    code, out = self._run(tmp)
                    self.assertEqual(code, expected_code, out)
                    if expected_substr:
                        self.assertIn(expected_substr, out)

                    if label == 'mismatch':
                        for target in (manifest_path, prov_path):
                            single_code, single_out = self._run(tmp,
                                                                paths=[target])
                            self.assertEqual(single_code, 1, single_out)
                            self.assertIn(expected_substr, single_out)


if __name__ == '__main__':
    unittest.main()
