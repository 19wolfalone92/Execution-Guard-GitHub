"""One operator-authorized entry point over existing engineering components.
No free-form command, URL, path, credential, or grant creation is exposed to MCP.
One immutable mode per durable workspace; all repository/commit bindings are checked.
Remote OAuth admission remains a separate deployment gate.
"""
import json,re,time,uuid
from pathlib import Path
from typing import Literal
from urllib.parse import quote
from .core import GuardError,GitHub,require_sha,positive_id,WORKFLOW
from .code_index import packed,sha
from .engineering_context import EngineeringContext,live_identity,check_head,hex64,path_ok,wire
from .workspace import Workspaces,identifier,TERMINAL
from .durable import DurableDispatch
from .release_plan import inspect_archive,prepare

Mode=Literal['READ_CONTEXT','RESTORE_WORKSPACE','ANALYZE_CHANGE','PREPARE_TEST_PLAN','COLLECT_CI_EVIDENCE','VERIFY_ARTIFACT','RECONCILE_TASK','PREPARE_RELEASE','EXECUTE_AUTHORIZED_WORKFLOW','BUILD','TEST']
MODES=set(Mode.__args__)
CONTEXT={'READ_CONTEXT','PREPARE_TEST_PLAN','ANALYZE_CHANGE'}
WORKFLOW_MODES={'EXECUTE_AUTHORIZED_WORKFLOW','BUILD','TEST'}
# Hard upper bounds for the existing API operations, including identity/head checks.
# Context retrieval reserves its own fixed budget; other modes use Gateway admission.
CALL_LIMIT={'READ_CONTEXT':5,'PREPARE_TEST_PLAN':5,'ANALYZE_CHANGE':9,'RESTORE_WORKSPACE':3,'COLLECT_CI_EVIDENCE':6,
            'VERIFY_ARTIFACT':5,'RECONCILE_TASK':12,'PREPARE_RELEASE':7,'EXECUTE_AUTHORIZED_WORKFLOW':5,'BUILD':5,'TEST':5}

def validate_params(mode,params):
    if mode not in MODES or not isinstance(params,dict):raise GuardError('gateway mode or parameter schema')
    required={
      'READ_CONTEXT':set(),'PREPARE_TEST_PLAN':set(),'ANALYZE_CHANGE':{'base_commit'},'RESTORE_WORKSPACE':{'source_workspace'},
      'COLLECT_CI_EVIDENCE':{'run_id'},'VERIFY_ARTIFACT':{'run_id','artifact_id'},'RECONCILE_TASK':{'task_id'},
      'PREPARE_RELEASE':{'run_id','artifact_id','version'},
      **{m:{'workflow','idempotency_key'} for m in WORKFLOW_MODES}}
    optional={'READ_CONTEXT':{'include_source','paths'},'PREPARE_TEST_PLAN':{'paths'},'ANALYZE_CHANGE':{'paths'}}
    if not required[mode]<=set(params)<=required[mode]|optional.get(mode,set()):raise GuardError('gateway parameter schema')
    if 'base_commit' in params:require_sha(params['base_commit'])
    for key in ('run_id','artifact_id'):
        if key in params:positive_id(params[key])
    for key in ('source_workspace','task_id'):
        if key in params:identifier(params[key])
    if 'paths' in params and (not isinstance(params['paths'],list) or len(params['paths'])>8 or any(not path_ok(x) for x in params['paths'])):raise GuardError('gateway path scope')
    if 'include_source' in params and type(params['include_source'])is not bool:raise GuardError('gateway source scope')
    if 'workflow' in params and (not isinstance(params['workflow'],str) or not WORKFLOW.fullmatch(params['workflow'])):raise GuardError('gateway workflow scope')
    if 'idempotency_key' in params and (not isinstance(params['idempotency_key'],str) or not re.fullmatch(r'[A-Za-z0-9_-]{8,64}',params['idempotency_key'])):raise GuardError('gateway idempotency scope')
    if 'version' in params and (not isinstance(params['version'],str) or not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9.-]{1,32})?',params['version'])):raise GuardError('gateway version scope')
    return json.loads(packed(params))

class BoundedAPI:
    """Existing GitHub methods, counted before each call; never an exposed generic API."""
    def __init__(self,api,limit):self.api,self.limit,self.calls=api,limit,0;self.allow_mutations=api.allow_mutations
    def base(self,repo):return self.api.base(repo)
    def mutation_policy(self,*args):return self.api.mutation_policy(*args)
    def call(self,method,path,body=None,expected=200):
        if self.calls>=self.limit:raise GuardError('gateway API budget exhausted')
        self.calls+=1
        return self.api.call(method,path,body,expected)
    run=GitHub.run;page=GitHub.page;jobs=GitHub.jobs;artifacts=GitHub.artifacts

class Gateway:
    def __init__(self,api,ledger,catalog,owner,artifacts=None,clock=time.time,governor=None):
        from .governor import Governor
        self.api,self.ledger,self.catalog,self.clock=api,ledger,catalog,clock
        self.workspaces=Workspaces(ledger,owner,clock);self.governor=governor or Governor(ledger)
        self.artifacts=artifacts or {} # operator-controlled, never MCP parameters
    def authorize(self,repo,rid,branch,commit,task,mode,params,names,budget,expires,max_api_calls=None):
        """Operator-only; never registered as MCP tool."""
        self.api.base(repo);r=self.catalog.record(repo,branch,commit)
        if r['repository_id']!=rid or type(rid)is not int:raise GuardError('gateway repository identity')
        p=validate_params(mode,params)
        bound=CALL_LIMIT[mode] if max_api_calls is None else max_api_calls
        if type(bound)is not int or not CALL_LIMIT[mode]<=bound<=24:raise GuardError('gateway resource grant')
        if mode in WORKFLOW_MODES:self.api.mutation_policy(repo,p['workflow'],branch)
        scope={'mode':mode,'params':p,'max_api_calls':bound,'catalog_sha256':self.catalog.digest}
        return self.workspaces.create(repo,rid,branch,commit,task,names,budget,expires,scope=scope)
    def _identity(self,repo,rid,branch,commit,wid,mode,revision):
        self.api.base(repo);r=self.workspaces.get(repo,wid);s=json.loads(r['spec']);scope=s.get('gateway')
        if type(revision)is not int or r['revision']!=revision or type(rid)is not int or (s['repository_id'],s['branch'],s['commit'])!=(rid,branch,commit):raise GuardError('stale or foreign gateway workspace')
        if not isinstance(scope,dict) or s.get('operations')!=[mode] or scope.get('mode')!=mode or scope.get('catalog_sha256')!=self.catalog.digest:raise GuardError('gateway operation denied')
        validate_params(mode,scope['params'])
        if r['expires']<=self.clock() or r['state']=='CANCELLED':raise GuardError('gateway authorization expired or revoked')
        return r,s,scope
    def invoke(self,repo,rid,branch,commit,wid,mode,expected_revision):
        initial,s,scope=self._identity(repo,rid,branch,commit,wid,mode,expected_revision)
        if initial['state'] in TERMINAL:raise GuardError('completed workspace; create authorized restore instead')
        r=self.workspaces.claim(repo,wid,expected_revision=expected_revision)
        if r is None or r['state'] in TERMINAL:raise GuardError('gateway workspace unavailable')
        f=r['fence'];repo=repo.lower();p=scope['params'];api=BoundedAPI(self.api,scope['max_api_calls']);reservation=None
        def step(state,detail,result=None):
            nonlocal r
            r=self.workspaces.advance(repo,wid,f,r['revision'],state,detail,result)
        def guard(db):
            # Called atomically with the existing durable dispatch send fence.
            # After the fence, revocation cannot unsend an external request; only reconcile.
            live=self.workspaces.row(db,repo,wid);now=self.clock()
            if live['revision']!=r['revision'] or live['fence']!=f or live['state']!='ANALYZING' or live['lease']<=now or live['expires']<=now:raise GuardError('gateway send authorization revoked or stale')
            tasks=db.execute('SELECT task_id FROM dispatch_guard WHERE authority=?',(wid,)).fetchall()
            if len(tasks)!=1:raise GuardError('dispatch authorization not uniquely bound')
            self.governor.hold_remote(db,repo,wid,tasks[0]['task_id'])
        try:
            step('RESTORING','catalog-check');record=self.catalog.record(repo,branch,commit)
            if record['repository_id']!=rid:raise GuardError('gateway catalog repository mismatch')
            step('READY','scope-matched');step('ANALYZING','gateway-operation')
            budget=s['budget'];status='SUCCEEDED';ctx=None
            # For context modes the existing context reader reserves its own budget.
            # Other calls receive a separate reservation before any network operation.
            if mode not in {'READ_CONTEXT','PREPARE_TEST_PLAN'}:
                reserve_calls=4 if mode=='ANALYZE_CHANGE' else scope['max_api_calls']
                reservation=self.governor.reserve(repo,'gw-'+wid+'-'+str(f),'api',{'api_calls':reserve_calls,'index_segments':0,'context_bytes':budget},ttl=180)
                live_identity(api,record);check_head(api,record)
                if mode!='ANALYZE_CHANGE':self.catalog.load(repo,branch,commit)
            if mode in CONTEXT:
                context=EngineeringContext(api,self.ledger,self.catalog,self.governor)
                ctx=context.get(repo,branch,commit,s['symbols'],p.get('paths'),budget=max(4096,budget-2048),include_source=p.get('include_source',False))
                if mode=='READ_CONTEXT':
                    value={'context':ctx}
                    if p.get('include_source') and (ctx['source_failures'] or not ctx['source_snippets']):status='PARTIAL'
                elif mode=='PREPARE_TEST_PLAN':value={'required_tests':'FULL','candidate_tests':ctx['candidate_tests'],'uncertainty':ctx['limitations'],'context_digest':ctx['digest']}
                else:
                    raw=api.call('GET',api.base(repo)+'/compare/'+p['base_commit']+'...'+commit)
                    files=raw.get('files');merge=raw.get('merge_base_commit',{}).get('sha');base=raw.get('base_commit',{}).get('sha')
                    if not isinstance(files,list) or len(files)>300 or base!=p['base_commit'] or merge!=p['base_commit'] or raw.get('status') not in ('ahead','identical'):raise GuardError('gateway compare divergence or incomplete source')
                    paths=[{'path':x.get('filename'),'status':x.get('status')} for x in files]
                    if any(not path_ok(x['path']) or not isinstance(x['status'],str) for x in paths):raise GuardError('gateway compare path')
                    value={'base_commit':p['base_commit'],'changed_count':len(paths),'changed_files':paths[:32],'compare_truncated_or_capped':len(paths)>=300 or len(paths)>32,'candidate_tests':ctx['candidate_tests'],'context_digest':ctx['digest'],'required_tests':'FULL','scope':'syntax candidates; semantic binding unresolved'}
            elif mode=='RESTORE_WORKSPACE':
                original=self.workspaces.get(repo,p['source_workspace']);ospec=json.loads(original['spec']);data=json.loads(original['result'] or 'null')
                if (ospec['repository_id'],ospec['branch'],ospec['commit'])!=(rid,branch,commit) or original['state']!='SUCCEEDED' or not isinstance(data,dict):raise GuardError('source workspace not verified in scope')
                if hex64(data.get('digest'))!=sha(wire({k:v for k,v in data.items() if k not in {'digest','unchanged'}})):raise GuardError('workspace evidence digest')
                value={'source_workspace':original['id'],'source_revision':original['revision'],'source_digest':data['digest'],'source_state':original['state'],'index_root':record['root_digest']}
            elif mode=='COLLECT_CI_EVIDENCE':
                run,jobs,arts=self._ci(api,repo,branch,commit,p['run_id'])
                value={'run':run,'jobs':jobs['items'],'artifacts':arts['items'],'complete_pages':jobs['total_count']==len(jobs['items']) and arts['total_count']==len(arts['items'])}
                if run['status']!='completed' or not value['complete_pages']:status='PARTIAL'
                elif run['conclusion']!='success' or not jobs['items'] or any(x['status']!='completed' or x['conclusion'] not in ('success','skipped') for x in jobs['items']) or not any(x['conclusion']=='success' for x in jobs['items']):status='FAILED'
            elif mode in {'VERIFY_ARTIFACT','PREPARE_RELEASE'}:
                run=api.run(repo,p['run_id']);self._bound_run(run,repo,branch,commit,p['run_id'])
                if run['status']!='completed' or run['conclusion']!='success':raise GuardError('artifact run not qualified')
                artifact=api.call('GET',api.base(repo)+'/actions/artifacts/'+positive_id(p['artifact_id']));association=artifact.get('workflow_run',{})
                if artifact.get('id')!=p['artifact_id'] or artifact.get('expired') is not False or (association.get('repository_id'),association.get('id'),association.get('head_sha'))!=(rid,p['run_id'],commit):raise GuardError('artifact provenance')
                entry=self.artifacts.get((repo,p['artifact_id']))
                if not entry or entry['commit']!=commit or entry['run_id']!=p['run_id']:raise GuardError('operator artifact unavailable')
                digest=hex64(artifact.get('digest','').removeprefix('sha256:'))
                if entry['sha256']!=digest:raise GuardError('artifact digest mismatch')
                if mode=='VERIFY_ARTIFACT':value={'run_id':p['run_id'],'artifact_id':p['artifact_id'],'verification':inspect_archive(entry['path'],digest),'scope':'GitHub metadata and archive digest/CRC; not signed attestation'}
                else:
                    jobs=api.jobs(repo,p['run_id'],1,50)
                    if jobs['total_count']!=len(jobs['items']):raise GuardError('release jobs incomplete')
                    # Only an exact 404 on an already authenticated repository counts as absent.
                    try:api.call('GET',api.base(repo)+'/git/ref/tags/'+quote('v'+p['version'],safe=''))
                    except GuardError as exc:
                        if str(exc) not in ('GitHub HTTP 404','unexpected GitHub HTTP 404'):raise
                    else:raise GuardError('release tag already present')
                    value=prepare(repo,rid,branch,commit,p['version'],run,[{**j,'run_id':p['run_id']} for j in jobs['items']],artifact,entry['path'],entry['source_path'],entry['source_sha256'],True)
            elif mode=='RECONCILE_TASK':
                durable=DurableDispatch(api,self.ledger);old=durable.get(repo,p['task_id']);wf,br,sha0=json.loads(old['spec'])
                if (br,sha0)!=(branch,commit):raise GuardError('dispatch task outside scope')
                result=durable.reconcile(repo,p['task_id']);value={'dispatch_task_id':result['id'],'dispatch_state':result['state'],'run_id':result['run_id']}
                if result['state'] not in {'SUCCEEDED','FAILED','BLOCKED','CANCELLED'}:status='PARTIAL'
                elif result['state']!='SUCCEEDED':status='FAILED' if result['state']=='FAILED' else 'BLOCKED'
            elif mode in WORKFLOW_MODES:
                durable=DurableDispatch(api,self.ledger)
                result=durable.submit(repo,p['workflow'],branch,commit,p['idempotency_key'],authority=wid,send_guard=guard)
                value={'dispatch_task_id':result['id'],'dispatch_state':result['state'],'run_id':result['run_id'],'scope':'durable dispatch admission; completion requires separate authorized reconciliation'}
                status='SUCCEEDED' if result['state']=='SUCCEEDED' else 'FAILED' if result['state']=='FAILED' else 'BLOCKED' if result['state'] in ('BLOCKED','CANCELLED') else 'PARTIAL'
            else:raise GuardError('gateway mode denied')
            if reservation is not None:check_head(api,record)
            step('VERIFYING','gateway-result')
            evidence={'repo':repo,'repository_id':rid,'branch':branch,'commit':commit,'mode':mode,'operation_status':status,'index_root':record['root_digest'],'catalog_sha256':self.catalog.digest,'api_calls':api.calls,'data':value}
            body={**evidence,'digest':sha(wire(evidence)),'unchanged':False}
            if len(wire(body))>s['budget']:raise GuardError('gateway context budget')
            if reservation is not None:
                # Context reader accounts for its own calls; remaining compare work is four calls.
                used=api.calls-(3 if mode=='ANALYZE_CHANGE' else 0)
                self.governor.settle(repo,reservation,{'api_calls':used,'index_segments':0,'context_bytes':len(wire(body))})
            step(status,'gateway-verified' if status=='SUCCEEDED' else 'gateway-observed',body)
        except (GuardError,KeyError,ValueError,OSError) as exc:
            # No external payload, secret, or exception text is persisted.
            try:step('BLOCKED','gateway-operation-blocked')
            except GuardError:raise GuardError('gateway authorization or worker invalidated') from None
        return {'workspace_id':wid,'revision':r['revision'],'state':r['state'],'result':json.loads(r['result']) if r['result'] else None}
    @staticmethod
    def _bound_run(run,repo,branch,commit,rid):
        if run.get('id')!=rid or run.get('head_sha')!=commit or run.get('head_branch')!=branch or str(run.get('head_repository','')).lower()!=repo:raise GuardError('gateway CI provenance')
    def _ci(self,api,repo,branch,commit,rid):
        run=api.run(repo,rid);self._bound_run(run,repo,branch,commit,rid)
        return run,api.jobs(repo,rid,1,50),api.artifacts(repo,rid,1,50)


def register_gateway(server,gateway,annotations):
    """Use exactly one additional tool only when an operator configures a catalog and grants."""
    @server.tool(annotations=annotations)
    def run_engineering_workspace(repo:str,repository_id:int,branch:str,commit:str,workspace_id:str,mode:Mode,expected_revision:int)->dict:
        """Execute one pre-authorized durable workspace operation. Grants, file paths and commands cannot be supplied by callers."""
        return gateway.invoke(repo,repository_id,branch,commit,workspace_id,mode,expected_revision)
    return run_engineering_workspace
