"""Fail-closed, offline binding of a READ_ONLY Sites Worker to a verified manifest.

The runtime version is an explicit release input. An immutable older snapshot is
not a runtime version; its original bytes may only be retained with explicit
legacy-version acknowledgement. This helper neither deploys nor accesses secrets.
"""
import argparse
import json
import re
from pathlib import Path
from . import __version__
from .code_index import packed, sha
from .core import GuardError

MARKER = '/* SNAPSHOT_MANIFEST */ null'
VERSION = re.compile(r"^const VERSION = '([0-9]+\.[0-9]+\.[0-9]+)';$", re.M)
SEMVER = re.compile(r'[0-9]+\.[0-9]+\.[0-9]+')
DIGEST = re.compile(r'[a-f0-9]{64}')


def bind_worker(template, raw_manifest, deployment, expected_version, legacy_manifest_version=None):
    """Return exact bound source and proof; raise before producing a bad artifact."""
    if not isinstance(expected_version, str) or not SEMVER.fullmatch(expected_version) or expected_version != __version__:
        raise GuardError('expected release differs from package version')
    versions = VERSION.findall(template)
    if versions != [expected_version] or template.count(MARKER) != 1:
        raise GuardError('worker release or template identity mismatch')
    try:
        manifest = json.loads(raw_manifest)
    except (ValueError, UnicodeError) as exc:
        raise GuardError('invalid immutable manifest') from exc
    if not isinstance(manifest, dict) or not isinstance(deployment, dict):
        raise GuardError('manifest schema mismatch')
    if manifest.get('schema') != 1 or manifest.get('mode') != 'READ_ONLY':
        raise GuardError('unsupported manifest schema or mode')
    export_version = manifest.get('adapter_version')
    if export_version != expected_version:
        if not isinstance(export_version, str) or not SEMVER.fullmatch(export_version) or export_version != legacy_manifest_version:
            raise GuardError('legacy snapshot version requires explicit acknowledgement')
    elif legacy_manifest_version is not None:
        raise GuardError('legacy acknowledgement is unnecessary for current snapshot')
    digest = sha(raw_manifest)
    if set(deployment) != set(manifest) | {'manifest_sha256'} or deployment.get('manifest_sha256') != digest:
        raise GuardError('deployment manifest identity mismatch')
    if any(deployment[k] != v for k, v in manifest.items() if k != 'objects'):
        raise GuardError('deployment changes immutable manifest metadata')
    original, allowed = manifest.get('objects'), deployment.get('objects')
    if not isinstance(original, dict) or not isinstance(allowed, dict):
        raise GuardError('invalid object registry')
    if any(allowed.get(k) != v for k, v in original.items()):
        raise GuardError('deployment changes original object registry')
    if allowed.get(digest) != {'bytes': len(raw_manifest), 'kind': 'snapshot-manifest'}:
        raise GuardError('immutable manifest object not pinned')
    if len(allowed) > 2000 or any(not isinstance(k, str) or not DIGEST.fullmatch(k) or
            not isinstance(v, dict) or type(v.get('bytes')) is not int or
            not 0 < v['bytes'] <= 12 * 1024 * 1024 or not isinstance(v.get('kind'), str)
            for k, v in allowed.items()):
        raise GuardError('invalid deployment object registry')
    bound = template.replace(MARKER, packed(deployment))
    return bound, {'release_version': expected_version, 'manifest_export_version': export_version,
                   'legacy_snapshot': export_version != expected_version,
                   'manifest_sha256': digest, 'template_sha256': sha(template.encode()),
                   'worker_sha256': sha(bound.encode()), 'allowlisted_objects': len(allowed),
                   'scope': 'offline release binding; not deployment or provider verification'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('template', 'manifest', 'deployment', 'expected-version', 'output'):
        parser.add_argument('--' + arg, required=True)
    parser.add_argument('--legacy-manifest-version')
    a = parser.parse_args()
    template = Path(a.template)
    output = Path(a.output)
    if output.resolve() in {template.resolve(), Path(a.manifest).resolve(), Path(a.deployment).resolve()}:
        raise GuardError('release output must not overwrite an input')
    bound, evidence = bind_worker(template.read_text(encoding='utf-8'), Path(a.manifest).read_bytes(),
                                  json.loads(Path(a.deployment).read_text(encoding='utf-8')),
                                  a.expected_version, a.legacy_manifest_version)
    with output.open('x', encoding='utf-8', newline='') as f:
        f.write(bound)
    print(json.dumps(evidence, sort_keys=True))


if __name__ == '__main__':
    main()
