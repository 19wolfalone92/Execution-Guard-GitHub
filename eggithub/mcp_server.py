"""Local stdio adapter; hosting and remote OAuth are separate qualification gates."""
import json
import os
from mcp.server.fastmcp import FastMCP
from .core import GitHub, GuardError
from .durable import Ledger, DurableDispatch
from .run_mutations import RunMutations
from .resources import ResourceMeter
from .engines import dag_batches, fingerprint, diagnose
from mcp.types import ToolAnnotations

def main():
    meter = ResourceMeter()
    with open(os.environ["EG_GITHUB_CONFIG"], encoding="utf-8") as file:
        client = GitHub(os.environ["EG_GITHUB_TOKEN"], json.load(file), meter)
    server = FastMCP("Execution Guard GitHub")
    db_path = os.environ.get("EG_GITHUB_DB")
    durable = DurableDispatch(client, Ledger(db_path)) if db_path else None
    mutations = RunMutations(client,durable.ledger) if durable else None
    if client.allow_mutations and durable is None:
        raise GuardError("write mode requires EG_GITHUB_DB")
    read_only = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=True)
    write = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=True)

    @server.tool(annotations=read_only)
    def list_runs(repo: str, page: int = 1, limit: int = 20) -> dict:
        return client.runs(repo, page, limit)

    @server.tool(annotations=read_only)
    def get_run(repo: str, run_id: int) -> dict:
        return client.run(repo, run_id)

    @server.tool(annotations=read_only)
    def list_jobs(repo: str, run_id: int, page: int = 1, limit: int = 20) -> dict:
        return client.jobs(repo, run_id, page, limit)

    @server.tool(annotations=read_only)
    def list_artifacts(repo: str, run_id: int, page: int = 1, limit: int = 20) -> dict:
        return client.artifacts(repo, run_id, page, limit)

    @server.tool(annotations=read_only)
    def get_rate_limit() -> dict:
        return client.rate_limit()

    @server.tool(annotations=write)
    def dispatch_workflow(repo: str, workflow: str, branch: str, expected_sha: str, idempotency_key: str) -> dict:
        """Dispatch an allowlisted workflow only after explicit user authorization."""
        if durable is None:
            raise GuardError("durable dispatch disabled")
        return durable.submit(repo, workflow, branch, expected_sha, idempotency_key)

    @server.tool(annotations=write)
    def cancel_run(repo: str, run_id: int, expected_sha: str, expected_attempt: int, idempotency_key: str) -> dict:
        """Cancel an allowlisted run only after explicit user authorization."""
        if mutations is None: raise GuardError("durable mutation disabled")
        return mutations.submit(repo,run_id,"cancel",expected_sha,expected_attempt,idempotency_key)

    @server.tool(annotations=write)
    def rerun_failed_jobs(repo: str, run_id: int, expected_sha: str, expected_attempt: int, idempotency_key: str) -> dict:
        """Rerun failed jobs only after explicit user authorization."""
        if mutations is None: raise GuardError("durable mutation disabled")
        return mutations.submit(repo,run_id,"rerun-failed-jobs",expected_sha,expected_attempt,idempotency_key)

    @server.tool(annotations=read_only)
    def get_task(repo: str, task_id: str) -> dict:
        if durable is None: raise GuardError("ledger disabled")
        return durable.get(repo,task_id)

    @server.tool(annotations=write)
    def reconcile_task(repo: str, task_id: str) -> dict:
        """Read GitHub and persist reconciliation; never sends a workflow."""
        if durable is None: raise GuardError("ledger disabled")
        return durable.reconcile(repo,task_id)

    @server.tool(annotations=read_only)
    def task_history(repo: str, task_id: str) -> list:
        if durable is None: raise GuardError("ledger disabled")
        durable.get(repo,task_id)
        return durable.ledger.history(repo.lower(),task_id)

    @server.tool(annotations=read_only)
    def list_workflows(repo: str, page: int=1, limit: int=20) -> dict:
        return client.page(repo,"/actions/workflows","workflows",("id","name","path","state"),page,limit)

    @server.tool(annotations=read_only)
    def list_runners(repo: str, page: int=1, limit: int=20) -> dict:
        return client.page(repo,"/actions/runners","runners",("id","name","os","status","busy"),page,limit)

    @server.tool(annotations=read_only)
    def list_caches(repo: str, page: int=1, limit: int=20) -> dict:
        return client.page(repo,"/actions/caches","actions_caches",("id","ref","key","size_in_bytes","last_accessed_at"),page,limit)

    @server.tool(annotations=read_only)
    def plan_dag(graph: dict[str,list[str]], parallelism: int=4) -> list:
        return dag_batches(graph,parallelism)

    @server.tool(annotations=read_only)
    def build_fingerprint(repo: str, expected_sha: str, adapter: str, inputs: dict[str,str]) -> str:
        client.base(repo)
        return fingerprint(repo,expected_sha,adapter,inputs)

    @server.tool(annotations=read_only)
    def diagnose_log(log: str) -> dict:
        return diagnose(log)

    @server.tool(annotations=write)
    def reconcile_mutation(repo: str, mutation_id: str) -> dict:
        if mutations is None: raise GuardError("durable mutation disabled")
        return mutations.reconcile(repo,mutation_id)

    @server.tool(annotations=read_only)
    def get_mutation(repo: str, mutation_id: str) -> dict:
        if mutations is None: raise GuardError("durable mutation disabled")
        return mutations.get(repo,mutation_id)

    @server.tool(annotations=read_only)
    def get_resource_usage() -> dict:
        return meter.snapshot()

    server.run(transport="stdio")

if __name__ == "__main__":
    main()
