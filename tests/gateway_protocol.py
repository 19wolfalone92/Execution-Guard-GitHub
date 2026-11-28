"""Actual SDK stdio MCP invocation; all GitHub operations use fixture transport."""
import asyncio,json,sys,tempfile
from pathlib import Path
from mcp import ClientSession,StdioServerParameters
from mcp.client.stdio import stdio_client
async def main():
    with tempfile.TemporaryDirectory() as t:
        cfg=Path(t)/'grant.json';params=StdioServerParameters(command=sys.executable,args=['-m','tests.gateway_protocol_fixture',str(cfg)],cwd=str(Path(__file__).resolve().parents[1]))
        async with stdio_client(params) as (read,write):
            async with ClientSession(read,write) as s:
                await s.initialize();tools=(await s.list_tools()).tools
                assert len(tools)==1 and tools[0].name=='run_engineering_workspace'
                args=json.loads(cfg.read_text());name=tools[0].name
                for bad in ({**args,'repository_id':2},{**args,'commit':'f'*40},{**args,'mode':'EXECUTE_AUTHORIZED_WORKFLOW'},{**args,'expected_revision':3},{**args,'repo':'other/repo'}):
                    result=await s.call_tool(name,bad);assert result.isError,result
                out=await s.call_tool(name,args);assert not out.isError,out
                value=out.structuredContent or json.loads(out.content[0].text)
                if set(value)=={'result'}:value=value['result']
                assert value['state']=='SUCCEEDED',value
                again=await s.call_tool(name,args);assert again.isError
    print('GATEWAY_PROTOCOL=PASS; one real stdio invocation, 6 negative calls; operator fixture grants; no remote OAuth or real GitHub write')
if __name__=='__main__':asyncio.run(asyncio.wait_for(main(),timeout=30))
