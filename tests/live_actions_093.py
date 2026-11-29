"""Bounded owner-authorized real GitHub operations through the existing stdio MCP.
Only the unchanged bootstrap fixture on the owner's own repository is eligible.
No public endpoint, project index, secret, or unrelated repository is published.
"""
import asyncio,json,os,sys,time
from pathlib import Path
from mcp import ClientSession,StdioServerParameters
from mcp.client.stdio import stdio_client
from eggithub.core import http_transport,GuardError

REPO='19wolfalone92/Execution-Guard-GitHub'
MAIN='f614e6b5db5919e0bb8b14c5d4869e0efb217ea1'
WORKFLOW='eg-bootstrap.yml'
TASKS={'cancellable':'a03fef9b-d093-4783-a0e4-40d123b7c101','fail_first_attempt':'a03fef9b-d093-4783-a0e4-40d123b7c102'}
OUT=Path('live-actions-093-evidence');OUT.mkdir(exist_ok=True)
report={'scope':'real stdio MCP with live GitHub; no remote MCP or actual ChatGPT activation','core_commit':'d663e273fa4e56f7aec3ada9801eab1478d19d14','controller_commit':os.environ.get('GITHUB_SHA'),'controller_run':os.environ.get('GITHUB_RUN_ID'),'repo':REPO,'main':MAIN,'rpc':[],'http':[]}
def save():
 p=OUT/'report.json';p.write_text(json.dumps(report,indent=2)+'\n')
 with p.open('rb') as f:os.fsync(f.fileno())
async def api(method,path,body=None,expected=200):
 status,data=await asyncio.to_thread(http_transport,method,'/repos/'+REPO+path,body,os.environ['GH_TOKEN'])
 report['http'].append({'method':method,'path':path,'status':status});save()
 if status!=expected:raise GuardError('unexpected bootstrap API status')
 return data
async def find(task):
 result=await api('GET','/actions/workflows/'+WORKFLOW+'/runs?branch=main&event=workflow_dispatch&per_page=100')
 assert result['total_count']<=100
 matches=[r for r in result['workflow_runs'] if r.get('display_title')=='eg:'+task];assert len(matches)<=1
 if matches:
  r=matches[0];assert r['head_sha']==MAIN and r['head_branch']=='main' and r['event']=='workflow_dispatch' and r['head_repository']['id']==1475561872
  return r
async def wait_run(task,predicate):
 for _ in range(45):
  r=await find(task)
  if r and predicate(r):return r
  await asyncio.sleep(2)
 raise GuardError('bounded observation timeout; never replay writes')
async def main():
 assert os.environ['GITHUB_REPOSITORY']==REPO and os.environ['GITHUB_REPOSITORY_ID']=='1475561872'
 assert os.environ['GITHUB_REF']=='refs/heads/qualification/live-actions-20261129-093' and os.environ['GITHUB_RUN_ATTEMPT']=='1'
 assert (await api('GET','/git/ref/heads/main'))['object']['sha']==MAIN
 for mode,task in TASKS.items():
  assert await find(task) is None,'existing correlation: do not resend'
  report['http'].append({'operation':'SEND_FENCED','task':task,'mode':mode});save()
  await api('POST','/actions/workflows/'+WORKFLOW+'/dispatches',{'ref':'main','inputs':{'eg_task_id':task,'eg_expected_sha':MAIN,'mode':mode}},204)
 config=OUT/'config.json';config.write_text(json.dumps({'allow_mutations':True,'repositories':{REPO:{'workflows':{WORKFLOW:['main']}}}}))
 params=StdioServerParameters(command=sys.executable,args=['-m','eggithub.mcp_server'],cwd=str(Path.cwd()),env={'EG_GITHUB_TOKEN':os.environ['GH_TOKEN'],'EG_GITHUB_CONFIG':str(config.resolve()),'EG_GITHUB_DB':str((OUT/'state.db').resolve())})
 async with stdio_client(params) as (read,write):
  async with ClientSession(read,write) as session:
   await session.initialize()
   async def call(name,args):
    out=await session.call_tool(name,args);assert not out.isError,(name,out)
    value=out.structuredContent
    if value is None:value=json.loads(out.content[0].text)
    if isinstance(value,dict) and set(value)=={'result'}:value=value['result']
    report['rpc'].append({'name':name,'args':args,'result':value});save();return value
   cancel=await wait_run(TASKS['cancellable'],lambda r:r['status'] in ('queued','in_progress','waiting','pending','requested'))
   args={'repo':REPO,'run_id':cancel['id'],'expected_sha':MAIN,'expected_attempt':1,'idempotency_key':'live-093-cancel'}
   mutation=await call('cancel_run',args);assert (await call('cancel_run',args))['id']==mutation['id']
   cancelled=await wait_run(TASKS['cancellable'],lambda r:r['status']=='completed');assert cancelled['conclusion']=='cancelled'
   observed=await call('reconcile_mutation',{'repo':REPO,'mutation_id':mutation['id']});assert observed['state']=='EFFECT_OBSERVED'
   failed=await wait_run(TASKS['fail_first_attempt'],lambda r:r['status']=='completed');assert failed['conclusion']=='failure' and failed['run_attempt']==1
   args={'repo':REPO,'run_id':failed['id'],'expected_sha':MAIN,'expected_attempt':1,'idempotency_key':'live-093-rerun'}
   mutation=await call('rerun_failed_jobs',args);assert (await call('rerun_failed_jobs',args))['id']==mutation['id']
   recovered=await wait_run(TASKS['fail_first_attempt'],lambda r:r['status']=='completed' and r['run_attempt']==2);assert recovered['conclusion']=='success'
   assert (await call('reconcile_mutation',{'repo':REPO,'mutation_id':mutation['id']}))['state']=='EFFECT_OBSERVED'
   args={'repo':REPO,'workflow':WORKFLOW,'branch':'main','expected_sha':MAIN,'idempotency_key':'live-093-dispatch'}
   task=await call('dispatch_workflow',args);assert (await call('dispatch_workflow',args))['id']==task['id']
   succeeded=await wait_run(task['id'],lambda r:r['status']=='completed');assert succeeded['conclusion']=='success'
   final=await call('reconcile_task',{'repo':REPO,'task_id':task['id']});assert final['state']=='SUCCEEDED'
   report['observed_runs']={'cancelled':cancelled,'failed_attempt':failed,'rerun_success':recovered,'dispatch_success':succeeded}
   report['status']='PASS';save()
 print('LIVE_ACTIONS_093='+json.dumps({'status':report['status'],'rpc_calls':len(report['rpc']),'runs':{k:v['id'] for k,v in report['observed_runs'].items()},'scope':report['scope']}))
if __name__=='__main__':
 try:asyncio.run(main())
 except BaseException as e:report['status']='FAIL';report['error_type']=type(e).__name__;save();raise
