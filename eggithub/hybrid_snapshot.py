"""Export verified immutable index views for the READ-ONLY Sites transport.

No parser, scheduler or impact engine is implemented here. Canonical SQLite and
workspace backups remain recoverable byte-for-byte; R2 views are read models.
Only an operator can export/publish. No credentials or executable source included.
"""
import argparse
import gzip
import json
import sqlite3
from collections import defaultdict
from pathlib import Path
from . import __version__
from .code_index import packed, sha
from .core import GuardError
from .engineering_context import IndexCatalog, select_context
from .state_backup import check, digest_file

MAX_OBJECT = 12 * 1024 * 1024


def emit(output, catalog, indexes, expected_catalog_sha, workspace, heads):
    catalog = Path(catalog)
    doc = json.loads(catalog.read_text())
    allowed = {r['repo']: (r['repository_id'], r['branch']) for r in doc['projects']}
    verified = IndexCatalog(catalog, indexes, expected_catalog_sha, allowed)
    out = Path(output)
    objects = out / 'objects'
    objects.mkdir(parents=True, exist_ok=True)
    manifest = {'schema': 1, 'adapter_version': __version__, 'mode': 'READ_ONLY',
                'catalog_sha256': expected_catalog_sha, 'objects': {}, 'projects': []}

    def put(raw, kind):
        if not 0 < len(raw) <= MAX_OBJECT:
            raise GuardError('snapshot object budget')
        digest = sha(raw)
        target = objects / digest
        if target.exists() and target.read_bytes() != raw:
            raise GuardError('snapshot content collision')
        target.write_bytes(raw)
        manifest['objects'][digest] = {'bytes': len(raw), 'kind': kind}
        return digest

    check(workspace)
    sql = sqlite3.connect(Path(workspace).resolve().as_uri() + '?mode=ro', uri=True)
    sql.row_factory = sqlite3.Row
    try:
        ws = [dict(r) for r in sql.execute('SELECT * FROM eng_workspace ORDER BY id')]
        facts = [dict(r) for r in sql.execute('SELECT * FROM eng_fact ORDER BY repo,id')]
    finally:
        sql.close()
    for r in facts:
        if sha(r['body'].encode()) != r['digest']:
            raise GuardError('engineering fact digest mismatch')
    for r in ws:
        if r['result']:
            v = json.loads(r['result'])
            if v['digest'] != sha(packed({k: x for k, x in v.items() if k not in ('digest', 'unchanged')}).encode()):
                raise GuardError('workspace result digest mismatch')
    for record in doc['projects']:
        _, reader = verified.load(record['repo'], record['branch'], record['commit'])
        # Projection keys mirror StoredIndexReader.relevant's short-name matching.
        definitions, references = defaultdict(list), defaultdict(list)
        files = {}
        for path, item in reader.iterate(reader.repo, reader.commit):
            ast = item.get('ast', {})
            files[path] = {k: item[k] for k in ('blob', 'size', 'status')}
            files[path]['imports'] = ast.get('imports', [])
            files[path]['semantic_status'] = ast.get('semantic_status', 'SYNTAX_ONLY')
            for s in ast.get('symbols', []):
                definitions[s['name'].rsplit('.', 1)[-1].casefold()].append({'path': path, 'blob': item['blob'], **s})
            for c in ast.get('calls', []):
                references[str(c.get('name', '')).rsplit('.', 1)[-1].casefold()].append(
                    {'path': path, 'blob': item['blob'], 'line': c.get('line'), 'caller': c.get('caller')})
        views = {}
        for key in sorted(definitions.keys() | references.keys()):
            ds, rs = definitions[key], references[key]
            views[key] = {'definitions': ds[:50], 'candidate_references': rs[:50],
                          'definition_count': len(ds), 'reference_count': len(rs)}
        # Compare the projected transport view against the existing reader.
        for key in list(views)[::max(1, len(views) // 5)]:
            if not key or len(key) > 128:
                continue
            expected = reader.relevant(key, 50)
            if any(expected[k] != views[key][k] for k in views[key]):
                raise GuardError('canonical symbol view differs')
        examples = [s['name'] for ds in definitions.values() for s in ds[:1] if 1 <= len(s['name']) <= 128][:3]
        context = select_context(reader, examples or ['__no_symbol__'], [], 24)
        project_ws = [{k: r[k] for k in ('id', 'repo', 'state', 'revision', 'spec', 'result')} for r in ws if r['repo'] == record['repo']]
        project_facts = [{k: r[k] for k in ('repo', 'branch', 'commit_sha', 'id', 'body', 'digest', 'at')} for r in facts if r['repo'] == record['repo']]
        head = heads.get(record['repo'])
        meta = {**record, 'observed_head': head, 'final_ref_check': 'MATCHED' if head == record['commit'] else 'STALE',
                'source': 'verified immutable SQLite export; live HEAD checked separately', 'examples': examples}
        # Bounded shards keep a symbol lookup inside a small Worker request.
        # This is a serialized lookup table, not a second analysis engine.
        shards = {k: {} for k in '0123456789abcdef'}
        for key, value in views.items():
            shards[sha(key.encode())[0]][key] = value
        shard_objects = {k: put(packed(v).encode(), 'symbol-shard') for k, v in shards.items()}
        payload = {'schema': 1, 'project': meta, 'symbol_shards': shard_objects, 'files': files, 'context': context,
                   'workspaces': project_ws, 'memory': project_facts,
                   'limitations': ['syntax candidates; compiler binding unresolved', 'FULL regression required',
                                   'workspace results retain their historical commit identities']}
        projection = put(packed(payload).encode(), 'project-view')
        db = Path(indexes) / record['database']
        compressed = put(gzip.compress(db.read_bytes(), mtime=0), 'sqlite-gzip-backup')
        manifest['projects'].append({**meta, 'view_sha256': projection, 'backup_sha256': compressed})
    manifest['workspace'] = {'sha256': digest_file(workspace), 'object_sha256': put(gzip.compress(Path(workspace).read_bytes(), mtime=0), 'workspace-gzip-backup'),
                             'workspaces': len(ws), 'facts': len(facts)}
    manifest['catalog_object'] = put(catalog.read_bytes(), 'catalog')
    raw = packed(manifest).encode()
    (out / 'manifest.json').write_bytes(raw)
    return {'manifest_sha256': sha(raw), 'objects': len(manifest['objects']),
            'bytes': sum(o['bytes'] for o in manifest['objects'].values()), 'projects': len(manifest['projects'])}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for k in ('catalog', 'indexes', 'catalog-sha256', 'workspace', 'heads', 'output'):
        p.add_argument('--' + k, required=True)
    a = p.parse_args()
    print(json.dumps(emit(a.output, a.catalog, a.indexes, a.catalog_sha256, a.workspace, json.loads(Path(a.heads).read_text())), indent=2))


if __name__ == '__main__':
    main()
