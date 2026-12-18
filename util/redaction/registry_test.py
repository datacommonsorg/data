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
"""Unit tests for util.redaction.registry."""

import concurrent.futures
import os
import sys
import threading
import unittest

_REPO_ROOT = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from util.redaction import registry
from util.redaction import text


class SecretRegistryTest(unittest.TestCase):

    def setUp(self):
        super().setUp()
        registry.clear_registered_secrets()

    def tearDown(self):
        registry.clear_registered_secrets()
        super().tearDown()

    def test_registered_secrets_respect_min_length_and_longest_first(self):
        registry.register_secrets(
            None,  # type: ignore[arg-type]
            12345678,  # type: ignore[arg-type]
            '        ',
            '1234567',
            '   abc   ',
            '12345678',
            'shared_secret',
            'shared_secret_extended',
            'sec+ret.key$123[0]',
        )
        sample = ('short=1234567 exact8=12345678 '
                  'long=shared_secret_extended base=shared_secret '
                  'regex=sec+ret.key$123[0]')

        redacted = text.redact_text(sample)

        self.assertEqual(
            redacted,
            'short=1234567 exact8=[REDACTED] '
            'long=[REDACTED] base=[REDACTED] '
            'regex=[REDACTED]',
        )

        registry.clear_registered_secrets()
        self.assertEqual(text.redact_text('exact8=12345678'), 'exact8=12345678')

    def test_ignores_redacted_marker_substrings_for_idempotency(self):
        registry.register_secrets('REDACTED', '[REDACTED]')
        sample = 'key=[REDACTED] status=REDACTED'

        once = text.redact_text(sample)
        twice = text.redact_text(once)

        self.assertEqual(once, sample)
        self.assertEqual(twice, sample)

    def test_registers_url_encoded_form_of_registered_secret(self):
        registry.register_secrets('sec+ret/123')

        redacted = text.redact_text('raw=sec+ret/123 encoded=sec%2Bret%2F123')

        self.assertEqual(redacted, 'raw=[REDACTED] encoded=[REDACTED]')

    def test_register_secrets_is_thread_safe(self):
        worker_count = 16
        barrier = threading.Barrier(worker_count)
        values = tuple(
            map('thread-secret-value-{:04d}'.format, range(worker_count)))

        def worker(val: str) -> str:
            barrier.wait(timeout=5)
            registry.register_secrets(val)
            return text.redact_text(f'leak={val}')

        with concurrent.futures.ThreadPoolExecutor(
                max_workers=worker_count) as executor:
            outputs = list(executor.map(worker, values))

        self.assertEqual(outputs, ['leak=[REDACTED]'] * worker_count)
        self.assertEqual(
            text.redact_text(' '.join(values)),
            ' '.join(['[REDACTED]'] * worker_count),
        )


if __name__ == '__main__':
    unittest.main()
