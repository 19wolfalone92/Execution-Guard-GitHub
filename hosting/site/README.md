# READ-ONLY Sites transport

This adapter serves immutable read models produced by the existing Python core.
It does not compile, infer dependencies, execute jobs or hold GitHub tokens.
The canonical SQLite indexes and workspace database are preserved as exact gzip
backups; the active catalog pointer and request admission use transactional D1.

The Worker MUST be hosted behind confirmed owner-private Sites dispatch. Sites
owns TLS, OAuth and caller header authentication. Never run this module as an
unprotected public service: its maintenance routes rely on that platform boundary.
Tool calls additionally pin the verified owner email from EG_OWNER_EMAIL.

Export with `python -m eggithub.hybrid_snapshot` using a digest-pinned catalog.
Replace the SNAPSHOT_MANIFEST placeholder only in the private deployment checkout
with the exported manifest plus its SHA-256. Set logical bindings `d1: "DB"`,
`r2: "BUCKET"`, and `capabilities: ["mcp"]`. Upload only the allowlisted object
digests through authenticated Sites service access and activate with an expected
revision. No MCP mutation tool is registered. No source credentials belong in
this repository, reports or snapshots.

Storage recovery: download each allowlisted object, verify SHA-256, decompress
SQLite copies and verify their original catalog digests and PRAGMA integrity_check.
Activation is a compare-and-swap pointer update, never a file overwrite. Keep old
objects for rollback; deploying an old manifest requires an explicit activation.

READ-ONLY snapshots do not establish automatic synchronization, distributed job
scheduling, production semantic analysis or complete A–Z qualification.
