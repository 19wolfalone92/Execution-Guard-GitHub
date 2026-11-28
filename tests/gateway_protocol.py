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
                assert {x.name for x in tools}=={'run_engineering_workspace','dispatch_workflow'}
                args=json.loads(cfg.read_text());name='run_engineering_workspace'
                denied=await s.call_tool('dispatch_workflow',{'repo':args['repo'],'workflow':'qualification.yml','branch':'main','expected_sha':args['commit'],'idempotency_key':'bypass-check'})
                assert denied.isError and 'legacy mutation disabled' in denied.content[0].text,denied
                for bad in ({**args,'repository_id':2},{**args,'commit':'f'*40},{**args,'mode':'EXECUTE_AUTHORIZED_WORKFLOW'},{**args,'expected_revision':3},{**args,'repo':'other/repo'},{**args,'repository_id':str(args['repository_id'])},{**args,'command':'echo no'},{k:v for k,v in args.items() if k!='mode'},{**args,'workspace_id':'x'*524289}):
                    result=await s.call_tool(name,bad);assert result.isError,result
                out=await s.call_tool(name,args);assert not out.isError,out
                value=out.structuredContent or json.loads(out.content[0].text)
                if set(value)=={'result'}:value=value['result']
                assert value['state']=='SUCCEEDED',value
                again=await s.call_tool(name,args);assert again.isError
    print('GATEWAY_PROTOCOL=PASS; one real stdio invocation, 10 gateway negatives and 1 legacy bypass denial; operator fixture grants; no remote OAuth or real GitHub write')
if __name__=='__main__':asyncio.run(asyncio.wait_for(main(),timeout=30))
