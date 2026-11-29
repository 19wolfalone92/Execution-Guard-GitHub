"""Local stdio adapter; hosting and remote OAuth are separate qualification gates."""
import json
import os
import uuid
from .mcp_guard import StrictMCP
from .core import GitHub, GuardError
from .durable import Ledger, DurableDispatch
from .run_mutations import RunMutations
from .resources import ResourceMeter
from .scheduler import Scheduler
from .code_index import CodeIndex
from .segmented import SegmentedIndex
from .governor import Governor
from .project_snapshot import ProjectSnapshots
from .context import summarize
from .batch import batch_read
from .graphql import repository_identity
from .logs import fetch_job_log
from .engines import dag_batches, fingerprint, diagnose
from mcp.types import ToolAnnotations

def main():
    db_path = os.environ.get("EG_GITHUB_DB")
    ledger = Ledger(db_path) if db_path else None
    meter = ResourceMeter(ledger=ledger)
    with open(os.environ["EG_GITHUB_CONFIG"], encoding="utf-8") as file:
        client = GitHub(os.environ["EG_GITHUB_TOKEN"], json.load(file), meter)
    server = StrictMCP("Execution Guard GitHub",gateway_only=bool(os.environ.get("EG_GATEWAY_OWNER")))
    governor = Governor(ledger) if ledger else None
    snapshots = ProjectSnapshots(client,ledger) if ledger else None
    durable = DurableDispatch(client, ledger) if ledger else None
    mutations = RunMutations(client,durable.ledger) if durable else None
    scheduler = Scheduler(durable.ledger) if durable else None
    index_type = SegmentedIndex if os.environ.get("EG_INDEX_SEGMENTED")=="1" else CodeIndex
    index = index_type(ledger,multilingual=os.environ.get("EG_INDEX_MULTILINGUAL")=="1") if ledger else None
    index_repo = os.environ.get("EG_INDEX_REPO","").lower()
    index_root = os.environ.get("EG_INDEX_ROOT")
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
    def plan_dag(graph: dict[str,list[str]], parallelism: int=4) -> dict:
        return {"batches":dag_batches(graph,parallelism)}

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

    def local(repo):
        client.base(repo)
        if scheduler is None: raise GuardError("persistent local scheduler disabled")
        return repo.lower()

    @server.tool(annotations=write)
    def create_graph(repo: str, expected_sha: str, idempotency_key: str, nodes: dict, parallelism: int=2) -> dict:
        """Create bounded local deterministic work; input text is persisted, never submit secrets."""
        namespace=local(repo)
        return {"graph_id":scheduler.create(namespace,expected_sha,idempotency_key,nodes,parallelism)}

    @server.tool(annotations=write)
    def execute_graph(repo: str, graph_id: str) -> dict:
        return scheduler.tick(local(repo),graph_id)

    @server.tool(annotations=read_only)
    def get_graph(repo: str, graph_id: str) -> dict:
        return scheduler.status(local(repo),graph_id)

    @server.tool(annotations=write)
    def cancel_graph(repo: str, graph_id: str) -> dict:
        return scheduler.cancel(local(repo),graph_id)

    @server.tool(annotations=read_only)
    def get_cache_stats(repo: str) -> dict:
        return scheduler.cache.stats(local(repo))

    @server.tool(annotations=read_only)
    def summarize_log(repo: str, expected_sha: str, run_id: int, job_id: int, log: str, level: int=1, offset: int=0, limit: int=20) -> dict:
        client.base(repo)
        return summarize(repo.lower(),expected_sha,run_id,job_id,log,level,offset,limit)

    @server.tool(annotations=read_only)
    def batch_read_runs(repo: str, items: list[dict]) -> dict:
        return batch_read(client,repo,items)

    @server.tool(annotations=read_only)
    def get_repository_identity(repo: str) -> dict:
        return repository_identity(client,repo)

    @server.tool(annotations=read_only)
    def summarize_job_log(repo: str, run_id: int, job_id: int, level: int=1, offset: int=0, limit: int=20) -> dict:
        run=client.run(repo,run_id)
        log=fetch_job_log(client,repo,run_id,job_id)
        result=summarize(repo.lower(),run["head_sha"],run_id,job_id,log,level,offset,limit)
        result["source"]["provenance"]="GitHub API run/job association and downloaded log; no attestation"
        return result

    @server.tool(annotations=read_only)
    def get_persistent_usage(repo: str) -> dict:
        client.base(repo)
        if ledger is None: raise GuardError("persistent accounting disabled")
        return meter.persistent_snapshot(repo)

    def code_scope(repo):
        namespace=local(repo)
        if index is None or not index_root or namespace!=index_repo:
            raise GuardError("local Git index not enabled for repository")
        return namespace

    @server.tool(annotations=write)
    def index_commit(repo: str, expected_sha: str) -> dict:
        namespace=code_scope(repo)
        if isinstance(index,SegmentedIndex):
            reservation=governor.reserve(namespace,uuid.uuid4().hex,"index",{"api_calls":0,"index_segments":313,"context_bytes":65536},ttl=600)
            result=index.build(namespace,index_root,expected_sha)
            governor.settle(namespace,reservation,{"api_calls":0,"index_segments":result["processed_segments"]+result["resumed_segments"],"context_bytes":len(json.dumps(result).encode())})
            return result
        return index.build(namespace,index_root,expected_sha)

    @server.tool(annotations=read_only)
    def search_symbols(repo: str, expected_sha: str, name: str, offset: int=0, limit: int=20) -> dict:
        namespace=code_scope(repo)
        return index.search(namespace,expected_sha,name,offset,limit)

    @server.tool(annotations=read_only)
    def extract_symbol(repo: str, expected_sha: str, path: str, name: str) -> dict:
        namespace=code_scope(repo)
        return index.extract(namespace,index_root,expected_sha,path,name)

    @server.tool(annotations=read_only)
    def analyze_impact(repo: str, base_sha: str, target_sha: str) -> dict:
        namespace=code_scope(repo)
        return index.impact(namespace,base_sha,target_sha)

    @server.tool(annotations=read_only)
    def get_project_snapshot(repo: str, branch: str, expected_sha: str, previous_digest: str|None=None) -> dict:
        """Read current allowed repository branch twice, collect bounded identity/CI observations, return full or delta. Local persistence only."""
        client.base(repo)
        if snapshots is None:raise GuardError("persistent snapshots disabled")
        reservation=governor.reserve(repo,uuid.uuid4().hex,"snapshot",{"api_calls":4,"index_segments":0,"context_bytes":65536})
        result=snapshots.collect(repo,branch,expected_sha,previous_digest)
        governor.settle(repo,reservation,{"api_calls":4,"index_segments":0,"context_bytes":len(json.dumps(result).encode())})
        return result

    if os.environ.get("EG_GATEWAY_OWNER"):
        if ledger is None:raise GuardError("gateway requires durable ledger")
        from .gateway import Gateway,register_gateway
        from .engineering_context import IndexCatalog
        with open(os.environ["EG_GATEWAY_PROJECTS"],encoding="utf-8") as f:raw=json.load(f)
        allowed={}
        if not isinstance(raw,dict) or not 1<=len(raw)<=8:raise GuardError("gateway project registry")
        for repo,entry in raw.items():
            client.base(repo)
            if not isinstance(entry,list) or len(entry)!=2 or type(entry[0])is not int:raise GuardError("gateway project identity")
            allowed[repo.lower()]=tuple(entry)
        catalog=IndexCatalog(os.environ["EG_INDEX_CATALOG"],os.environ["EG_INDEX_STORAGE"],os.environ["EG_INDEX_CATALOG_SHA256"],allowed)
        artifacts={}
        if os.environ.get("EG_GATEWAY_ARTIFACTS"):
            with open(os.environ["EG_GATEWAY_ARTIFACTS"],encoding="utf-8") as f:registry=json.load(f)
            if not isinstance(registry,list) or len(registry)>64:raise GuardError("artifact registry")
            for entry in registry:
                repo=entry["repo"].lower();client.base(repo)
                key=(repo,int(entry["artifact_id"]))
                if key in artifacts:raise GuardError("duplicate artifact registry entry")
                artifacts[key]=entry
        register_gateway(server,Gateway(client,ledger,catalog,os.environ["EG_GATEWAY_OWNER"],artifacts,governor=governor),write)
    server.run(transport="stdio")

if __name__ == "__main__":
    main()
