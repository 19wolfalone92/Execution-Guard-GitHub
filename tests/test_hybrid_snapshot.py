import gzip
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from eggithub import __version__
from eggithub.hybrid_snapshot import emit
from eggithub.core import GuardError
from eggithub.code_index import sha
from eggithub.state_backup import backup
from eggithub.workspace import Workspaces
from tests.test_workspace import Fixture, REPO


class HybridSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.f = Fixture(self.tmp.name)
        self.ws = Workspaces(self.f.ledger, 'fixture-owner')
        self.ws.add_fact(REPO, 'main', self.f.head, 'verified-fact', 'VERIFIED', 3,
                         'actual fixture export', 'fixture', 'immutable fact')
        self.workspace = Path(self.tmp.name) / 'portable.db'
        backup(self.f.ledger, self.workspace)
        self.out = Path(self.tmp.name) / 'out'

    def run_export(self, digest=None):
        return emit(self.out, self.f.catalog_path, self.f.root, digest or self.f.digest,
                    self.workspace, {REPO:self.f.head})

    def test_roundtrip_and_namespaces(self):
        result = self.run_export()
        raw = (self.out / 'manifest.json').read_bytes()
        self.assertEqual(sha(raw), result['manifest_sha256'])
        m = json.loads(raw)
        self.assertEqual(m['adapter_version'], __version__)
        self.assertEqual(len(m['projects']), 1)
        r = m['projects'][0]
        v = json.loads((self.out/'objects'/r['view_sha256']).read_bytes())
        self.assertEqual(v['project']['repo'], REPO)
        shard = json.loads((self.out/'objects'/v['symbol_shards'][sha(b'f00001')[0]]).read_bytes())
        self.assertEqual(shard['f00001']['definition_count'], 1)
        self.assertEqual(v['memory'][0]['repo'], REPO)
        self.assertEqual(gzip.decompress((self.out/'objects'/r['backup_sha256']).read_bytes()), self.f.path.read_bytes())
        self.assertEqual(gzip.decompress((self.out/'objects'/m['workspace']['object_sha256']).read_bytes()), self.workspace.read_bytes())
        for h, meta in m['objects'].items():
            b = (self.out/'objects'/h).read_bytes()
            self.assertEqual(sha(b), h)
            self.assertEqual(len(b), meta['bytes'])

    def test_reject_catalog_and_database_corruption(self):
        with self.assertRaises(GuardError): self.run_export('0'*64)
        self.f.path.write_bytes(b'corrupt')
        with self.assertRaises(GuardError): self.run_export()

    def test_reject_corrupt_memory(self):
        with closing(sqlite3.connect(self.workspace)) as db, db:
            db.execute("UPDATE eng_fact SET body='{}'")
        with self.assertRaisesRegex(GuardError, 'fact digest'): self.run_export()

    def test_replay_is_deterministic(self):
        first = self.run_export()
        before = (self.out/'manifest.json').read_bytes()
        self.assertEqual(first, self.run_export())
        self.assertEqual(before, (self.out/'manifest.json').read_bytes())
