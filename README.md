# Execution Guard GitHub 0.1.0

A bounded engineering control plane for GitHub Actions, designed to complement the existing ChatGPT GitHub connector, not replace it.

## Implemented
- Read workflow runs, run jobs, artifact metadata and API rate limits.
- Dispatch an explicitly configured workflow on an allowed branch, with no arbitrary inputs.
- Cancel or rerun failed jobs only for runs belonging to an explicitly configured workflow and branch.
- Explicit mutation opt-in; repository isolation; bounded output; no secret logging.
- Local stdio MCP adapter (optional official Python MCP SDK).

## Run locally
Python 3.11+:
```sh
python -m unittest discover -s tests -v
python -m pip install 'mcp>=1.12,<2'
# Supply EG_GITHUB_TOKEN via a secure environment, never a command-line literal.
# Copy config.example.json to a private config location; set EG_GITHUB_CONFIG.
python -m eggithub.mcp_server
```
Use a fine-grained credential scoped to selected repositories with Actions read for inspection, Actions write only for approved mutations. The default configuration is read-only. No credentials in public repositories, logs, checkpoints or artifacts.

## Operational constraints
Dispatch reports API acceptance, not completion. Query runs and verify the actual head SHA and conclusion separately. Branch refs are mutable: this version does not guarantee a pinned dispatch SHA. No automatic retries of writes, no automatic merge, no release publication, no arbitrary shell commands. Rate limits are reported, not bypassed. Artifact metadata is not proof of artifact integrity. No remote MCP deployment or live authorization has been qualified.

CI runs unprivileged tests on pull requests. Public source remains public during development by owner instruction; production credentials and private project material must remain external.
