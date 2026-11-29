# Execution Guard GitHub 0.9.3 candidate

This change retains the existing core, READ-ONLY remote tools and operator-provisioned
OAuth authority. It does not deploy a server or enable remote mutations.

* Upgrade MCP SDK 1.28.0 to 1.30.0 to address the advisories discovered by the
  dependency audit. Enable `validate_token_resource=True` as well as the existing
  introspection audience check. `requirements-runtime.lock.txt` pins the Linux
  runtime and parser dependency closure used for qualification.
* Limit introspection to four concurrent requests, with a total five-second
  deadline, no redirect following and a 32 KiB response budget. A timed-out
  synchronous test backend retains its slot until its thread exits.
* Apply one upload deadline across all chunks, a 64 KiB request cap and eight
  concurrent ASGI requests. Return 429 with Retry-After when capacity is occupied.
* Add a small `/health` response with version and READ_ONLY mode. Health is not
  evidence of authentication, tool invocation, index access or production readiness.
* Reject future `nbf`, malformed configured URLs, mismatched verifier configuration
  and conceal backend exception text in remote tool replies.

`tests.test_remote_security` covers abusive uploads, concurrency, late backend
completion, revocation, claims, redirects and response budgets. Existing stdio,
Gateway and local HTTP qualification remain separate from deployed MCP and actual
ChatGPT invocation. All identifiers and bearer strings in these tests are fixtures.

Hosting prerequisites remain a CPython-compatible authorized host, durable SQLite
storage, HTTPS and an independently qualified introspection authority. The existing
Pro Worker and Lab Site are read-only references for this task; their credentials,
configuration and deployments must not be changed or copied.
