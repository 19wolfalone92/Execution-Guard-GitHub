import copy
import json
import unittest
from pathlib import Path
from eggithub import __version__
from eggithub.code_index import packed, sha
from eggithub.core import GuardError
from eggithub.worker_release import bind_worker


class WorkerReleaseTests(unittest.TestCase):
    def setUp(self):
        self.template = (Path(__file__).resolve().parents[1] / 'hosting/site/worker/index.js').read_text()
        self.manifest = {'schema': 1, 'mode': 'READ_ONLY', 'adapter_version': __version__, 'objects': {'a'*64: {'bytes': 2, 'kind': 'catalog'}}, 'projects': []}
        self.raw, self.deployment = self.prepare(self.manifest)

    def prepare(self, manifest):
        raw = packed(manifest).encode()
        d = copy.deepcopy(manifest)
        d['manifest_sha256'] = sha(raw)
        d['objects'][sha(raw)] = {'bytes': len(raw), 'kind': 'snapshot-manifest'}
        return raw, d

    def test_exact_binding(self):
        source, proof = bind_worker(self.template, self.raw, self.deployment, __version__)
        self.assertIn(packed(self.deployment), source)
        self.assertEqual(proof['worker_sha256'], sha(source.encode()))
        self.assertEqual(proof['release_version'], __version__)
        self.assertEqual(proof['manifest_sha256'], sha(self.raw))
        self.assertFalse(proof['legacy_snapshot'])
        self.assertEqual(source, bind_worker(self.template, self.raw, self.deployment, __version__)[0])

    def test_stale_worker_version(self):
        with self.assertRaisesRegex(GuardError, 'worker release'):
            bind_worker(self.template.replace(f"const VERSION = '{__version__}';", "const VERSION = '0.9.4';"), self.raw, self.deployment, __version__)

    def test_wrong_expected_release(self):
        with self.assertRaisesRegex(GuardError, 'package version'):
            bind_worker(self.template, self.raw, self.deployment, '0.9.7')

    def test_double_template_marker(self):
        with self.assertRaisesRegex(GuardError, 'template identity'):
            bind_worker(self.template + '\n/* SNAPSHOT_MANIFEST */ null', self.raw, self.deployment, __version__)

    def test_changed_manifest_bytes(self):
        with self.assertRaisesRegex(GuardError, 'manifest identity'):
            bind_worker(self.template, self.raw + b' ', self.deployment, __version__)

    def test_changed_deployment_metadata(self):
        self.deployment['projects'] = [{'repo': 'foreign/project'}]
        with self.assertRaisesRegex(GuardError, 'immutable manifest metadata'):
            bind_worker(self.template, self.raw, self.deployment, __version__)

    def test_changed_original_object(self):
        self.deployment['objects']['a'*64]['bytes'] += 1
        with self.assertRaisesRegex(GuardError, 'original object registry'):
            bind_worker(self.template, self.raw, self.deployment, __version__)

    def test_missing_manifest_object(self):
        del self.deployment['objects'][sha(self.raw)]
        with self.assertRaisesRegex(GuardError, 'not pinned'):
            bind_worker(self.template, self.raw, self.deployment, __version__)

    def test_historical_object_preserved(self):
        self.deployment['objects']['b'*64] = {'bytes': 5, 'kind': 'historical'}
        _, proof = bind_worker(self.template, self.raw, self.deployment, __version__)
        self.assertEqual(proof['allowlisted_objects'], 3)

    def test_legacy_requires_acknowledgement(self):
        self.manifest['adapter_version'] = '0.9.4'
        raw, deployment = self.prepare(self.manifest)
        with self.assertRaisesRegex(GuardError, 'explicit acknowledgement'):
            bind_worker(self.template, raw, deployment, __version__)
        with self.assertRaisesRegex(GuardError, 'explicit acknowledgement'):
            bind_worker(self.template, raw, deployment, __version__, '0.9.7')
        _, proof = bind_worker(self.template, raw, deployment, __version__, '0.9.4')
        self.assertTrue(proof['legacy_snapshot'])
        self.assertEqual(proof['manifest_sha256'], sha(raw))
        self.assertEqual(proof['manifest_export_version'], '0.9.4')

    def test_unnecessary_legacy_acknowledgement(self):
        with self.assertRaisesRegex(GuardError, 'unnecessary'):
            bind_worker(self.template, self.raw, self.deployment, __version__, '0.9.4')

    def test_unsafe_additional_object(self):
        self.deployment['objects']['b'*64] = {'bytes': 12*1024*1024+1, 'kind':'historical'}
        with self.assertRaisesRegex(GuardError, 'invalid deployment object registry'):
            bind_worker(self.template, self.raw, self.deployment, __version__)
