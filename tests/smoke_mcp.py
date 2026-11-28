"""Protocol test with no GitHub credentials or outbound requests."""
import asyncio
import json
import sys
from pathlib import Path
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

async def main():
    root = Path(__file__).resolve().parents[1]
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "eggithub.mcp_server"], cwd=str(root),
        env={"EG_GITHUB_TOKEN":"test-only", "EG_GITHUB_CONFIG":str(root / "config.example.json")})
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = {t.name for t in (await session.list_tools()).tools}
            assert tools == {"list_runs","get_run","list_jobs","list_artifacts","get_rate_limit",
                             "dispatch_workflow","cancel_run","rerun_failed_jobs","get_task","reconcile_task","task_history",
                             "list_workflows","list_runners","list_caches","plan_dag","build_fingerprint","diagnose_log","reconcile_mutation","get_mutation","get_resource_usage"}, tools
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
            print("MCP initialize/list_tools: 20/20; isolation/read-only negative calls: 2/2")

if __name__ == "__main__":
    asyncio.run(asyncio.wait_for(main(), timeout=30))
