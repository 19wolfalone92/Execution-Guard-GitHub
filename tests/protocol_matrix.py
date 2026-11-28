"""Actual stdio protocol invocations of every exposed tool against test-only API fixtures."""
import asyncio,json,os,subprocess,sys,tempfile
from pathlib import Path
from mcp import ClientSession,StdioServerParameters
from mcp.client.stdio import stdio_client
REPO="19wolfalone92/Execution-Guard-GitHub"
SHA="a"*40
async def run(root,tmp):
    config=Path(tmp)/"config.json"
    config.write_text(json.dumps({"repositories":{REPO:{"workflows":{"qualification.yml":["main"]}}},"allow_mutations":True}))
    params=StdioServerParameters(command=sys.executable,args=["-m","tests.protocol_fixture"],cwd=str(root),env={
      "EG_GITHUB_TOKEN":"test-only","EG_GITHUB_CONFIG":str(config),"EG_GITHUB_DB":str(Path(tmp)/"state.db"),
      "EG_INDEX_REPO":REPO,"EG_INDEX_ROOT":str(root)})
    rows={}; valid_args={}
    async with stdio_client(params) as (read,write):
      async with ClientSession(read,write) as session:
        await session.initialize()
        tools={t.name:t for t in (await session.list_tools()).tools}
        async def ok(name,args,check=lambda x:True):
            assert name in tools and tools[name].inputSchema.get("type")=="object"
            assert tools[name].annotations is not None
            result=await session.call_tool(name,args)
            assert not result.isError,(name,result)
            data=result.structuredContent
            if data is None:
                # FastMCP scalar/list return values can be represented as JSON text or individual blocks.
                try:data=json.loads(result.content[0].text) if len(result.content)==1 else [json.loads(c.text) for c in result.content]
                except (ValueError,AttributeError):data=result.content[0].text
            if isinstance(data,dict) and set(data)=={"result"}:data=data["result"]
            assert check(data),(name,data)
            valid_args.setdefault(name,dict(args))
            rows.setdefault(name,{"schema":True,"valid_call":True,"negative":"NOT_APPLICABLE_NO_ARGUMENTS","scope":"mock_api_or_local"})["valid_call"]=True
            return data
        async def bad(name,args):
            r=await session.call_tool(name,args)
            assert r.isError,(name,r)
            rows[name]["negative"]="PASS"
        common={"repo":REPO};rid={**common,"run_id":7}
        await ok("list_runs",common,lambda x:x["items"][0]["id"]==7)
        await ok("get_run",rid,lambda x:x["head_sha"]==SHA)
        await ok("list_jobs",rid,lambda x:x["items"][0]["id"]==11)
        await ok("list_artifacts",rid,lambda x:x["items"][0]["id"]==12)
        await ok("get_rate_limit",{},lambda x:x["core"]["remaining"]==500)
        spec={**common,"workflow":"qualification.yml","branch":"main","expected_sha":SHA,"idempotency_key":"protocol-dispatch"}
        task=await ok("dispatch_workflow",spec,lambda x:x["state"]=="DISPATCHED")
        assert (await ok("dispatch_workflow",spec))["id"]==task["id"]
        task_args={**common,"task_id":task["id"]}
        await ok("get_task",task_args,lambda x:x["state"]=="DISPATCHED")
        await ok("reconcile_task",task_args,lambda x:x["state"]=="SUCCEEDED")
        await ok("task_history",task_args,lambda x:isinstance(x,list) and len(x)>=5)
        for name,run,key in (("cancel_run",8,"protocol-cancel"),("rerun_failed_jobs",9,"protocol-rerun")):
            args={**common,"run_id":run,"expected_sha":SHA,"expected_attempt":1,"idempotency_key":key}
            r=await ok(name,args,lambda x:x["state"]=="ACCEPTED")
            assert (await ok(name,args))["id"]==r["id"]
            m={**common,"mutation_id":r["id"]}
            await ok("get_mutation",m,lambda x:x["state"]=="ACCEPTED")
            await ok("reconcile_mutation",m,lambda x:x["state"]=="EFFECT_OBSERVED")
        await ok("list_workflows",common,lambda x:x["items"][0]["id"]==1)
        await ok("list_runners",common,lambda x:x["items"]==[])
        await ok("list_caches",common,lambda x:x["items"]==[])
        await ok("plan_dag",{"graph":{"a":[],"b":["a"]}},lambda x:x["batches"]==[["a"],["b"]])
        await ok("build_fingerprint",{**common,"expected_sha":SHA,"adapter":"python","inputs":{"a":"b"*64}},lambda x:isinstance(x,str) and len(x)==64)
        await ok("diagnose_log",{"log":"AssertionError: fixture"},lambda x:x["candidates"]["TEST_ERROR"]==1)
        await ok("get_resource_usage",{},lambda x:x["api_calls"]>0)
        nodes={"a":{"kind":"sha256","payload":{"text":"abc"},"deps":[],"priority":0}}
        graph={**common,"expected_sha":SHA,"idempotency_key":"protocol-graph","nodes":nodes}
        gid=(await ok("create_graph",graph))["graph_id"]
        ga={**common,"graph_id":gid}
        await ok("get_graph",ga,lambda x:x["state"]=="RUNNING")
        await ok("execute_graph",ga,lambda x:x["state"]=="SUCCEEDED")
        other=(await ok("create_graph",{**graph,"idempotency_key":"protocol-cancel-graph"}))["graph_id"]
        await ok("cancel_graph",{**common,"graph_id":other},lambda x:x["state"]=="CANCELLED")
        await ok("get_cache_stats",common,lambda x:x["n"]==1)
        await ok("summarize_log",{**common,"expected_sha":SHA,"run_id":7,"job_id":11,"log":"warning"},lambda x:x["warnings"]==1)
        await ok("batch_read_runs",{**common,"items":[{"kind":"run","run_id":7}]},lambda x:x["items"][0]["status"]=="PASS")
        await ok("get_repository_identity",common,lambda x:x["repository_id"]==1475561872)
        await ok("summarize_job_log",{**rid,"job_id":11},lambda x:x["warnings"]==1)
        await ok("get_persistent_usage",common,lambda x:x["calls"]>0)
        head=subprocess.check_output(["git","rev-parse","HEAD"],cwd=root,text=True).strip()
        ix={**common,"expected_sha":head}
        await ok("index_commit",ix,lambda x:x["parsed"]>0)
        await ok("search_symbols",{**ix,"name":"CodeIndex.build"},lambda x:x["total"]==1)
        await ok("extract_symbol",{**ix,"path":"eggithub/code_index.py","name":"CodeIndex.build"},lambda x:"def build(" in x["source"])
        await ok("analyze_impact",{**common,"base_sha":head,"target_sha":head},lambda x:x["required_mode"]=="FULL")
        snapshot=await ok("get_project_snapshot",{**common,"branch":"main","expected_sha":SHA},lambda x:x["commit"]==SHA)
        await ok("get_project_snapshot",{**common,"branch":"main","expected_sha":SHA,"previous_digest":snapshot["digest"]},lambda x:x["same_snapshot"] is True)
        assert set(rows)==set(tools)
        from jsonschema import Draft202012Validator
        async def reject(name,args):
            result=await session.call_tool(name,args)
            assert result.isError,(name,result)
            return 'PASS'
        for name,t in tools.items():
            schema=t.inputSchema;Draft202012Validator.check_schema(schema)
            assert schema.get('additionalProperties') is False
            properties=schema.get('properties',{});required=schema.get('required',[]);args=valid_args[name]
            row=rows[name];row['discovery']='PASS';row['strict_schema']='PASS'
            row['unexpected_fields']=await reject(name,{**args,'__unauthorized_extension__':'x'})
            row['oversized_input']=await reject(name,{**args,'__oversize__':'x'*524289})
            if required:
                key=required[0];row['missing_required']=await reject(name,{k:v for k,v in args.items() if k!=key})
            else:row['missing_required']='N/A: no required input'
            if properties:
                key=next(iter(properties));typ=properties[key].get('type')
                invalid=[] if typ!='array' else {}
                row['invalid_type']=await reject(name,{**args,key:invalid})
            else:row['invalid_type']='N/A: no arguments'
            if 'repo' in properties:
                # Preserve every other valid-shaped argument so this probes the actual isolation check.
                await bad(name,{**args,'repo':'other/project'})
                row['repository_isolation']='PASS'
            elif name=='plan_dag':await bad(name,{'graph':{'a':['a']}})
            elif name=='diagnose_log':await bad(name,{'log':'x'*262145})
            else:row['repository_isolation']='N/A: global or pure tool, not repository input'
            row['invalid_value']=row['negative'] if name in ('plan_dag','diagnose_log') else 'UNVERIFIED per-tool business domains'
            row['authentication']='N/A: local operator-owned stdio; no remote transport'
            row['remote_https']='BLOCKED: no endpoint'
            row['actual_chatgpt']='BLOCKED: no endpoint'
            row['response_verified']='PASS: original protocol fixture check'
            row['timeout_handling']='UNVERIFIED per-tool timeout'
            row['resource_limits']='PARTIAL: input cap verified; execution quota not proven for all paths'
            row['external_api_failure']='UNVERIFIED individually'
        assert len(rows)==35
        return rows
async def main():
    root=Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory() as tmp:rows=await run(root,tmp)
    out=Path("evidence");out.mkdir(exist_ok=True)
    (out/"protocol-matrix.json").write_text(json.dumps(rows,indent=2)+"\n")
    print("PROTOCOL_MATRIX="+json.dumps({"tools":len(rows),"valid_calls":sum(x["valid_call"] for x in rows.values()),"negative":sum(x["negative"]=="PASS" for x in rows.values()),"scope":"real stdio, simulated GitHub, no remote claim"}))
if __name__=="__main__":asyncio.run(asyncio.wait_for(main(),timeout=180))
