"""Protocol test with no GitHub credentials or outbound requests."""
import asyncio
import json
import sys
import tempfile
from pathlib import Path
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

async def main():
    root = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory() as tmp:
        await protocol(root,tmp)

async def protocol(root,tmp):
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "eggithub.mcp_server"], cwd=str(root),
        env={"EG_GITHUB_TOKEN":"test-only", "EG_GITHUB_CONFIG":str(root / "config.example.json"),"EG_GITHUB_DB":str(Path(tmp)/"state.db")})
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = {t.name for t in (await session.list_tools()).tools}
            assert tools == {"list_runs","get_run","list_jobs","list_artifacts","get_rate_limit",
                             "dispatch_workflow","cancel_run","rerun_failed_jobs","get_task","reconcile_task","task_history",
                             "list_workflows","list_runners","list_caches","plan_dag","build_fingerprint","diagnose_log","reconcile_mutation","get_mutation","get_resource_usage","create_graph","execute_graph","get_graph","cancel_graph","get_cache_stats","summarize_log","batch_read_runs","get_repository_identity","summarize_job_log","get_persistent_usage"}, tools
            denied = await session.call_tool("list_runs", {"repo":"unauthorized/repository"})
            assert denied.isError, denied
            readonly = await session.call_tool("dispatch_workflow", {
                "repo":"19wolfalone92/Execution-Guard-GitHub","workflow":"qualification.yml",
                "branch":"main","expected_sha":"a"*40,"idempotency_key":"test-key-0001"})
            assert readonly.isError, readonly
            meter = await session.call_tool("get_resource_usage", {})
            assert not meter.isError, meter
            payload = meter.structuredContent
            if payload is None:
                # SDK emits JSON text for unparameterized dict return annotations.
                assert len(meter.content) == 1 and meter.content[0].type == "text", meter
                payload = json.loads(meter.content[0].text)
            assert payload["api_calls"] == 0 and payload["api_errors"] == 0, payload
            assert payload["scope"] == "process_local_not_billing", payload
            async def call(name,args):
                res=await session.call_tool(name,args)
                assert not res.isError,res
                if res.structuredContent is not None:return res.structuredContent
                return json.loads(res.content[0].text)
            repo="19wolfalone92/Execution-Guard-GitHub"
            nodes={"hash":{"kind":"sha256","payload":{"text":"abc"},"deps":[],"priority":1}}
            gid=(await call("create_graph",{"repo":repo,"expected_sha":"a"*40,"idempotency_key":"mcp-graph","nodes":nodes}))["graph_id"]
            assert (await call("get_graph",{"repo":repo,"graph_id":gid}))["state"]=="RUNNING"
            completed=await call("execute_graph",{"repo":repo,"graph_id":gid})
            assert completed["state"]=="SUCCEEDED" and completed["nodes"][0]["result"]["sha256"]=="ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
            assert (await call("get_cache_stats",{"repo":repo}))["n"]==1
            other=(await call("create_graph",{"repo":repo,"expected_sha":"a"*40,"idempotency_key":"cancel-graph","nodes":nodes}))["graph_id"]
            assert (await call("cancel_graph",{"repo":repo,"graph_id":other}))["state"]=="CANCELLED"
            diag=await call("summarize_log",{"repo":repo,"expected_sha":"a"*40,"run_id":1,"job_id":2,"log":"warning: deprecated"})
            assert diag["warnings"]==1
            denied_batch=await session.call_tool("batch_read_runs",{"repo":"other/project","items":[{"kind":"run","run_id":1}]})
            assert denied_batch.isError
            assert (await call("get_persistent_usage",{"repo":repo}))["calls"]==0
            print("MCP_DISCOVERY=30; local new tools success=7; batch isolation denial=1; original negatives=2; resource call=1")

if __name__ == "__main__":
    asyncio.run(asyncio.wait_for(main(), timeout=30))
