# Capability and qualification matrix (0.2 candidate)

Observed ChatGPT GitHub connector: 89 operations exposed in this session (repository/branch/commit/PR/issues, PR-associated first-page runs, jobs, logs, artifacts/download, rerun failed jobs). No generic REST/GraphQL, workflow dispatch/cancel, runners or caches listed. Official GitHub MCP has an Actions toolset including action retrieval, trigger and job logs; enable only approved toolsets. It does not replace durable state or evidence verification.

| Area | Connector | Official API | This candidate |
|---|---|---|---|
| Workflows/runs/jobs | partial | Actions REST | list/read; durable dispatch candidate |
| Cancel/rerun | rerun | Actions write | persisted per-run/attempt fence; effect reconciliation |
| Runners/caches | absent | REST (permission dependent) | bounded lists |
| Logs/artifacts | read/download | REST redirects | metadata, local ZIP verifier, log summary |
| Rate limit | absent | REST | read |
| Branch/PR/commit | present | REST/GraphQL | reuse connector |
| Releases/tags/attestations | partial/absent | REST | not implemented |
| Billing | absent | billing endpoints, permission dependent | not implemented |
| GraphQL | no generic action | schema and token scopes | not qualified |
| DAG/cache | absent | matrix/reusable workflows/cache | local batches/fingerprint, CI matrix and local benchmark |
| MCP | connector | official SDK | stdio, remote not deployed |

Sources: https://github.com/github/github-mcp-server ; https://docs.github.com/en/rest/actions/workflows ; https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax ; https://docs.github.com/en/rest/authentication/permissions-required-for-github-apps ; https://docs.github.com/en/billing/concepts/product-billing/github-actions

Security: use repository-scoped credentials only; never grant arbitrary command execution. Default is read-only. Separate ledger files and credentials per trust boundary. No merge or visibility change. The exact branch SHA is preflighted, but not atomically pinned by API; the workflow checks its actual SHA before checkout. No retry on uncertain writes. Legacy direct Python client calls are not durable; do not expose them as remote write tools before further qualification. No secret-bearing logs or private datasets in public CI.

Acceptance: A/B/C/D/I/L/M/N/O/R are targeted by candidate tests, but require actual CI evidence. E/F/G/H/J/K/P/Q/S not yet qualified. Local DAG/fingerprint and ZIP tests do not establish remote parallelism, cache savings, or provenance. APK signature and attestation remain open. Benchmark and source artifact are emitted by CI; verify actual run evidence. No release qualification claimed.
