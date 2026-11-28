"""Local stdio adapter; hosting and remote OAuth are separate qualification gates."""
import json
import os
from mcp.server.fastmcp import FastMCP
from .core import GitHub

def main():
    with open(os.environ["EG_GITHUB_CONFIG"], encoding="utf-8") as file:
        client = GitHub(os.environ["EG_GITHUB_TOKEN"], json.load(file))
    server = FastMCP("Execution Guard GitHub")

    @server.tool()
    def list_runs(repo: str, page: int = 1, limit: int = 20) -> dict:
        return client.runs(repo, page, limit)

    @server.tool()
    def get_run(repo: str, run_id: int) -> dict:
        return client.run(repo, run_id)

    @server.tool()
    def list_jobs(repo: str, run_id: int, page: int = 1, limit: int = 20) -> dict:
        return client.jobs(repo, run_id, page, limit)

    @server.tool()
    def list_artifacts(repo: str, run_id: int, page: int = 1, limit: int = 20) -> dict:
        return client.artifacts(repo, run_id, page, limit)

    @server.tool()
    def get_rate_limit() -> dict:
        return client.rate_limit()

    @server.tool()
    def dispatch_workflow(repo: str, workflow: str, branch: str, expected_sha: str) -> dict:
        """Dispatch an allowlisted workflow only after explicit user authorization."""
        return client.dispatch(repo, workflow, branch, expected_sha)

    @server.tool()
    def cancel_run(repo: str, run_id: int, expected_sha: str) -> dict:
        """Cancel an allowlisted run only after explicit user authorization."""
        return client.mutate_run(repo, run_id, "cancel", expected_sha)

    @server.tool()
    def rerun_failed_jobs(repo: str, run_id: int, expected_sha: str) -> dict:
        """Rerun failed jobs only after explicit user authorization."""
        return client.mutate_run(repo, run_id, "rerun-failed-jobs", expected_sha)

    server.run(transport="stdio")

if __name__ == "__main__":
    main()
