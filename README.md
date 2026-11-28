# Execution Guard GitHub 0.3.2

A bounded engineering control plane for GitHub Actions, designed to complement the existing ChatGPT GitHub connector, not replace it.

## Implemented
- Read workflow runs, run jobs, artifact metadata and API rate limits.
- Durable dispatch for an explicitly configured correlation-aware workflow; fixed task ID and expected SHA inputs only.
- Cancel or rerun failed jobs only for runs belonging to an explicitly configured workflow and branch.
- Explicit mutation opt-in; repository isolation; bounded output; no secret logging.
- Local stdio MCP adapter (optional official Python MCP SDK).

## Run locally
Python 3.11+:
```sh
python -m unittest discover -s tests -v
python -m pip install -r requirements-mcp.txt
# Supply EG_GITHUB_TOKEN via a secure environment, never a command-line literal.
# Copy config.example.json to a private config location; set EG_GITHUB_CONFIG.
python -m eggithub.mcp_server
```
Use a fine-grained credential scoped to selected repositories with Actions read for inspection, Actions write only for approved mutations. The default configuration is read-only. No credentials in public repositories, logs, checkpoints or artifacts.

## Operational constraints
Dispatch reports API acceptance, not completion. Query runs and verify the actual head SHA and conclusion separately. Every mutation requires an expected full commit SHA; dispatch preflights the branch head, but branch refs are mutable and the REST API does not provide an atomic compare-and-dispatch. Verify the resulting run head before accepting evidence. Cancel and rerun also require same-repository push or workflow_dispatch provenance, never fork or PR runs. No automatic retries of writes, no automatic merge, no release publication, no arbitrary shell commands. Rate limits are reported, not bypassed. Artifact metadata is not proof of artifact integrity. No remote MCP deployment or live authorization has been qualified.

CI runs isolated unit tests, a local MCP protocol smoke test and a live read-only API smoke test on pull requests. The live test uses only the ephemeral repository-scoped GITHUB_TOKEN with contents/actions read permissions. Public source remains public during development by owner instruction; production credentials and private project material must remain external.

## 0.2 candidate scope
Set EG_GITHUB_DB to a persistent, access-controlled SQLite file outside the repository. The stdio server requires it in mutation mode. Use a unique idempotency key for each authorized dispatch. An ambiguous response is never retried; reconcile by exact run title, repository, branch, workflow and commit. A successful task confirms workflow and jobs only, not artifact integrity. A crash before sending may leave a permanently unresolved task; this is intentional fail-closed behavior. MCP cancellation and failed-job rerun now also use a persisted per-run/attempt/operation fence; external effects are observed separately from causal attribution or completion. The original low-level client remains for compatibility and is not exposed as direct MCP writes. SQLite is single-host storage; no cloud hosting or multi-host lock claim. The workflow must exist on the default branch and implement the correlation and SHA guard contract before live dispatch. Do not merge solely to qualify this candidate.

DAG batches, content fingerprints, bounded ZIP verification (no extraction), and log classification are building blocks, not yet a distributed scheduler, cache service or artifact downloader. Diagnostic categories are hypotheses, never verified causes. See docs/capabilities.md.

0.2.1: process-local resource counters, independent two-way CI matrix, real sequential/parallel unit benchmark, exact-head source archive and manifest. Resource counters are not billed minutes or durable aggregate accounting. The benchmark is a single measurement and does not prove savings on other workloads.

## 0.3.0 local engineering executor
The persistent DAG engine executes only bounded SHA-256, verification and dependency aggregation. It uses SQLite leases and fencing, a two-attempt recovery limit, bounded parallelism and per-repository cache. Graph payloads are persisted: do not submit secrets or private source. The cache is for deterministic computation, not reuse of CI/build qualification. The graph requires an explicit tick (execute_graph) after restart; no continuously running remote daemon is provided. Live GitHub dispatch remains separate. Read-only GitHub mode permits local computation and SQLite writes but not GitHub mutations. Context summaries do not return raw log lines; level 4 references original authorized logs. Caller-supplied log provenance is not independently authenticated. Batch REST is sequential, bounded, and adds a rate-limit preflight. It reduces MCP calls, not necessarily API calls. See docs/bootstrap-main.patch for the proposed main-only bootstrap, NOT applied; requires separate owner consent.

0.3.1 adds fixed read-only GraphQL repository identity and bounded live GitHub job-log retrieval. The only redirects permitted are HTTPS GitHub Actions/blob storage hosts; GitHub credentials are never forwarded. No arbitrary GraphQL or URL inputs. Live experiments compare actual REST calls and real logs and test persistent cache using source checksums. Cache overhead may outweigh savings for cheap work.

0.3.2 adds repository-scoped persistent JSON API counters, a real process termination test, and fixed Python/TypeScript/Gradle qualification fixtures. No arbitrary build commands are exposed via MCP. Gradle distribution checksum is from gradle.org/release-checksums; AGP dependencies use normal official repositories. Fixture signing is debug-only. Remote OAuth and general build adapters remain separate.

## 0.4.0: local code intelligence and autonomous service
Set EG_INDEX_REPO to the one permitted repository and EG_INDEX_ROOT to a trusted local Git checkout administered by the operator. Indexing reads immutable Git blobs, not worktree files; it does not fetch remote commits. Python AST only; all tracked paths have metadata. Static dependencies and call names are heuristic; production impact reports always require FULL regression. Index cache is SQLite per repository/path/blob/parser version. The service `python -m eggithub.service --db /persistent/state.db --repo owner/repo` advances already accepted deterministic local graphs without further MCP calls; it requires an operator-managed process and does not dispatch GitHub jobs. Not a hosted or distributed service. Do not mount untrusted Git repositories/configurations or persist secrets. Main and remote MCP remain blocked.

0.4.1: AST snapshots have integrity digests and bounded aggregate size; old index rows are retained but must be rebuilt under the new version. Batch deduplicates reads and can reuse a conservative five-second local rate estimate; stops on unknown transport failure. It does not guarantee account-wide quota coordination. Fixed fixture QUICK/TARGETED/FULL test selection and mutation experiment are isolated from production; production impact reports still require FULL.

0.4.2 adds a separate complete stdio protocol fixture matrix. GitHub transport and log bytes are simulated in a test-only launcher; actual remote writes and authentication are not claimed. Negative input checks do not constitute full security certification.

0.4.2 protocol correction: plan_dag returns an object with a batches field rather than a bare nested list, because the SDK flattens nested list content and loses batch boundaries. The Python dag_batches function is unchanged. MCP clients must read the batches field.

0.4.3: separate read-only Streamable HTTP resource-server candidate, owner-bound external OAuth introspection and request limits. See docs/remote-http-candidate.md; no remote deployment or actual issuer enrollment has occurred.

## 0.5.0
The owner-authorized single-file bootstrap on main was exercised by a native, repository-scoped GitHub Actions token using the fixed one-shot qualification workflow. Optional multilingual indexing: install requirements-index.txt and set EG_INDEX_MULTILINGUAL=1. Python uses stdlib AST, Kotlin/Java/JS/TS use pinned tree-sitter grammar syntax; XML and JSON are bounded structural metadata. Bindings, overload resolution, cross-language calls and Android lifecycle correctness are unqualified; conservative FULL regression remains mandatory. Optional dependencies are not silently required by the original Python-only mode. Remote production activation still needs an authorized host and private registration.

0.5.1: read-only reconciliation worker for existing durable dispatches; persistent leases, fencing, bounded backoff and dead-letter state. One additional authorized success probe deliberately terminates its dispatcher after a real HTTP 204 before ledger acknowledgement, then starts a fresh read-only process using the same SQLite database. This is a runner-local crash test, not a hosted distributed scheduler.

0.5.2: syntax-derived candidate import edges (Java/Kotlin same-package and explicit import, relative JS/TS imports, Android manifest component relationships), conservative transitive impact. These are candidate file edges, not resolved call graphs. Added optional read-only reconciliation to the existing service via --reconcile-config, using its same persistent SQLite ledger and no external writes. Added public read-only indexing qualification of pinned Execution Guard source; no target code execution.

## 0.6.0
Opt-in scalable index via EG_INDEX_SEGMENTED=1. Immutable Git blobs are processed in bounded 64-file segments; snapshots become visible only after all segments commit and aggregate digest verification. A fresh process resumes committed segments; unchanged path/blob/parser tuples reuse verified AST. The legacy small-index mode remains for compatibility; large-index impact is conservative Python candidate analysis with FULL fallback, not a complete cross-language graph. Maximum 20,000 tracked entries, 128 KiB per parsed source, 512 KiB per AST, 1 GiB SQLite page budget. Larger files and unsupported formats are counted, not silently omitted. Public qualification fetches pinned public Git objects only, does not execute target code or upload source. No remote hosting claim.

0.6.1 adds a shared SQLite reservation governor and a bounded project snapshot/delta MCP tool. Admission limits are default UTC-day units, not actual billing, and shared only by processes using the same volume. The governor gates segmented indexing and snapshot requests; it does not yet govern all API, graph, CI, or external operations. Snapshots verify the exact branch SHA before and after the observations; only identity and first-page recent CI data are collected, with explicit partial failure. Historical snapshots never substitute for a fresh branch check. No cloud deployment.

0.6.1 also partitions the original source-manifest cache experiment into multiple graphs respecting the existing 128 KiB per-graph limit. No source chunks are dropped. The first 0.6.0 CI demonstrated scale but failed the older single-graph experiment as the codebase grew; safety limits were not raised. English, Lab and Bridge public qualification now use pinned substantive working/release branches rather than placeholder main branches.

0.6.2: unit tests no longer import the optional MCP SDK from a protocol fixture; the core suite remains dependency-free. Scalable qualification uses a deliberate fresh-process exit after one committed segment and reports both phases. Operator-only SQLite online backup and integrity-checked restore to a new path; no remote filesystem tool. Same-volume independent-process governor arbitration tested. No multi-host durability or real remote OAuth claim.

## 0.7.0 candidate
Operator-owned public repository synchronization with explicit 24-hour authorization, persisted branch pointer, immutable staged snapshots, lease/fence, revocation CAS, bounded retries, shared-volume governor admission, double live head validation and no writes to GitHub. No always-on hosting is configured. Large-file streaming metadata only, not partial semantic AST, and 20,000-file synthetic qualification. Public project qualification pins observed development refs, records parse errors without claiming cause, and verifies backup/restore in a separate database. Index databases are not published in public CI; remote durable storage remains blocked. Only sanitized metrics and public file metadata are in evidence.

Operator CLI: `python -m eggithub.index_sync_cli --db /protected/state.db --mirror /protected/mirrors --config /protected/read-only.json --repo owner/repo --branch approved-branch authorize --repository-id ID --seconds 3600`. Then run `tick` or explicitly start bounded `serve --seconds 3600`. Revoke with expected revision. The credential stays in operator environment. CI verifies actual public GitHub Git/REST head and no-op synchronization using a simulated poll interval; no daemon is deployed. Unchanged head checks reserve zero index segments.

0.7.1: portable read-only index reader validates backup SHA-256, namespace, immutable commit and all segment digests without requiring matching parser packages. For this single qualification run 23, a one-day public certificate encrypts each index-only database using OpenSSL CMS AES-256-GCM with RSA-OAEP SHA-256. The private key remains outside GitHub; only encrypted payloads are uploaded for transfer to the owner. The one-time certificate is not a production credential. No plaintext index, private source, task database or token is uploaded. Parser errors are localized without raw source. Kotlin grammar rejections remain unresolved until compiler verification. Revocation retains prior worker lease to prevent simultaneous reauthorization before expiry.

## 0.8.0 candidate
Verified operator-provisioned catalog (SHA-256, repository ID, branch, commit, file size, database digest, segment root) and optional `get_engineering_context` on the existing read-only HTTP MCP. Live repository identity and HEAD before/after, bounded source retrieval with exact Git blob verification, compact syntax-only context, delta fingerprints, explicit FULL fallback and shared-volume resource reservations. No Library access assumed on a remote server. Set EG_INDEX_CATALOG, EG_INDEX_CATALOG_SHA256, EG_INDEX_STORAGE, EG_INDEX_REPOSITORY_ID, EG_INDEX_BRANCH only after approved private transfer. The owner-scoped durable workspace implements the READ_CONTEXT pipeline only; explicit scope, expiration, CAS revision, fenced recovery, revocation, immutable evidence-linked project observations. Build/development/release actions are not authorized by this workspace. Prior 20k and unchanged-project scale evidence retained, not repeated in normal regression. No always-on hosting or real OAuth issuer configured.

0.8.1: portable delta metadata for the owner to apply to a previously verified index in a different runtime without rerunning unchanged parsers. Export only the own repository, exact base and target Git trees; apply validates trusted delta digest, base identity, parser version, changed/deleted entry completeness, AST digests, segment publication and final root. Operator must verify target tree through an independent GitHub read. New database is never published in the catalog before successful verification. Context scanning now has a time and metadata budget; the optional HTTP protocol fixture initializes the lazy SDK session manager before using it.

0.8.2: bounded compiler-PSI sidecar helper for exact original Kotlin file diagnostics and large source definition ranges; no compiler binding or target execution, no change of existing parser identity. Pinned Kotlin 2.3.21 release digest and official 2.0.21 checksum asset. Durable signed push-hint inbox (HMAC, duplicate/conflict detection, existing authorization only; live HEAD remains authoritative; no endpoint deployed). Offline draft release plan checks run/job/commit/artifact association, streaming ZIP/CRC/digests, source version and archive Git comment. Does not publish a release or create a tag. All external metadata requires independent operator verification.

0.8.3: the 0.8.2 compiler-helper build failed before parsing original files. The next qualification records the bounded original compiler diagnostic and uses a Java PSI helper against the same verified official Kotlin compiler distribution. Java helper tested with local Kotlin 1.9.0; exact release qualification is separate. Release plan also requires each job's observed run_id to match the run.

0.8.4: release qualification fixture uses a single independent test version constant, preserving the mismatched-version rejection test.
