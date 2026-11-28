"""Protocol test with no GitHub credentials or outbound requests."""
import asyncio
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
                             "dispatch_workflow","cancel_run","rerun_failed_jobs"}, tools
            denied = await session.call_tool("list_runs", {"repo":"unauthorized/repository"})
            assert denied.isError, denied
            readonly = await session.call_tool("dispatch_workflow", {
                "repo":"19wolfalone92/Execution-Guard-GitHub","workflow":"qualification.yml",
                "branch":"main","expected_sha":"a"*40})
            assert readonly.isError, readonly
            print("MCP initialize/list_tools: 8/8; isolation/read-only negative calls: 2/2")

if __name__ == "__main__":
    asyncio.run(asyncio.wait_for(main(), timeout=30))
