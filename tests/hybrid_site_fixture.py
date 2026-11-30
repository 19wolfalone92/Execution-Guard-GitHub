"""Build a small public fixture for transport CI; never exports owner indexes."""
import argparse
import json
from pathlib import Path
from eggithub import __version__
from eggithub.code_index import sha
from eggithub.worker_release import bind_worker
from eggithub.hybrid_snapshot import emit
from eggithub.state_backup import backup
from eggithub.workspace import Workspaces
from tests.test_workspace import Fixture, REPO


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--output', required=True)
    p.add_argument('--site', required=True)
    a = p.parse_args()
    root = Path(a.output).resolve()
    root.mkdir(parents=True, exist_ok=True)
    f = Fixture(root)
    ws = Workspaces(f.ledger, 'fixture-owner')
    ws.add_fact(REPO, 'main', f.head, 'fixture-fact', 'VERIFIED', 3, 'public CI fixture', 'fixture', 'transport fixture only')
    portable = root / 'portable.db'
    backup(f.ledger, portable)
    snapshot = root / 'snapshot'
    result = emit(snapshot, f.catalog_path, f.root, f.digest, portable, {REPO: f.head})
    raw = (snapshot / 'manifest.json').read_bytes()
    m = json.loads(raw)
    m['manifest_sha256'] = sha(raw)
    m['objects'][sha(raw)] = {'bytes': len(raw), 'kind': 'snapshot-manifest'}
    (snapshot/'objects'/sha(raw)).write_bytes(raw)
    (snapshot/'deployment.json').write_text(json.dumps(m, indent=2))
    worker = Path(a.site) / 'worker/index.js'
    template = worker.read_text()
    bound, proof = bind_worker(template, raw, m, __version__)
    worker.write_text(bound)
    print(json.dumps({'fixture_only': True, **result, **proof}))


if __name__ == '__main__':
    main()
