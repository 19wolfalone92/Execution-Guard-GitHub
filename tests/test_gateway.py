import json, tempfile, time, unittest, zipfile, hashlib
from pathlib import Path
from eggithub.core import GitHub,GuardError
from eggithub.gateway import Gateway
from eggithub.durable import DurableDispatch,Ledger
from tests.test_workspace import Fixture,REPO
class GatewayTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);self.f=Fixture(tmp.name);self.now=1000
        self.run_state='completed';self.conclusion='success';self.posts=0;self.revoke=None;self.dispatched_task=None;self.head_reads=0
        self.source=self.f.root/'source.zip';self.art=self.f.root/'artifact.zip'
        with zipfile.ZipFile(self.source,'w') as z:z.comment=self.f.head.encode();z.writestr('eggithub/__init__.py','__version__ = "0.9.1"\n')
        with zipfile.ZipFile(self.art,'w') as z:z.write(self.source,'source.zip')
        self.sha=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()
        self.art_record={'id':8,'expired':False,'digest':'sha256:'+self.sha(self.art),'workflow_run':{'id':7,'repository_id':1,'head_sha':self.f.head}}
        self.api=GitHub('fixture',{'allow_mutations':True,'repositories':{REPO:{'workflows':{'qualification.yml':['main']}}}},self.transport)
        self.g=Gateway(self.api,self.f.ledger,self.f.catalog,'fixture-owner',artifacts={(REPO,8):{'run_id':7,'commit':self.f.head,'path':self.art,'sha256':self.sha(self.art),'source_path':self.source,'source_sha256':self.sha(self.source)}},clock=lambda:self.now)
    def transport(self,method,path,body,token):
        prefix='/repos/'+REPO
        if method=='POST':
            self.posts+=1;self.dispatched_task=body['inputs']['eg_task_id'];return 204,{}
        if path==prefix+'/git/ref/heads/main':
            self.head_reads+=1
            if self.revoke and self.head_reads==self.revoke[1]:
                wid=self.revoke[0];r=self.g.workspaces.get(REPO,wid);self.g.workspaces.cancel(REPO,wid,r['revision'])
        if path.startswith(prefix+'/compare/'):
            base=path.split('/compare/')[1].split('...')[0];return 200,{'base_commit':{'sha':base},'merge_base_commit':{'sha':base},'status':'ahead','files':[{'filename':'p00001.py','status':'modified'}]}
        if path==prefix+'/actions/runs/7':return 200,{'id':7,'status':self.run_state,'conclusion':self.conclusion,'head_sha':self.f.head,'head_branch':'main','head_repository':{'full_name':REPO},'event':'workflow_dispatch','path':'.github/workflows/qualification.yml','run_attempt':1}
        if path.startswith(prefix+'/actions/runs/7/jobs?'):return 200,{'total_count':1,'jobs':[{'id':9,'name':'fixture','status':'completed','conclusion':self.conclusion}]}
        if path.startswith(prefix+'/actions/runs/7/artifacts?'):return 200,{'total_count':1,'artifacts':[self.art_record]}
        if path==prefix+'/actions/artifacts/8':return 200,self.art_record
        if path.startswith(prefix+'/git/ref/tags/v'):return 404,{}
        if path.startswith(prefix+'/actions/workflows/qualification.yml/runs?'):return 200,{'workflow_runs':[{'id':7,'display_title':'eg:'+str(self.dispatched_task)}]}
        return self.f.transport(method,path,body,token)
    def authorize(self,mode,params=None,task=None,**kw):
        return self.g.authorize(REPO,1,'main',self.f.head,task or mode,mode,params or {},['f00001'],kw.get('budget',16384),self.now+600,kw.get('max_api_calls'))
    def invoke(self,r,mode,**kw):
        return self.g.invoke(kw.get('repo',REPO),kw.get('rid',1),'main',kw.get('commit',self.f.head),r['id'],mode,kw.get('revision',r['revision']))
    def test_read_restore_and_plan(self):
        r=self.authorize('READ_CONTEXT',{'include_source':True});v=self.invoke(r,'READ_CONTEXT');self.assertEqual(v['state'],'SUCCEEDED');self.assertIn('def f00001',v['result']['data']['context']['source_snippets'][0]['source']);self.assertEqual(self.g.governor.status(REPO)['used']['index_segments'],1)
        with self.assertRaises(GuardError):self.invoke(r,'READ_CONTEXT',revision=v['revision'])
        r=self.authorize('RESTORE_WORKSPACE',{'source_workspace':r['id']});o=self.invoke(r,'RESTORE_WORKSPACE');self.assertEqual(o['result']['data']['source_digest'],v['result']['digest'])
        r=self.authorize('PREPARE_TEST_PLAN');self.assertEqual(self.invoke(r,'PREPARE_TEST_PLAN')['result']['data']['required_tests'],'FULL')
        r=self.authorize('ANALYZE_CHANGE',{'base_commit':'a'*40});self.assertEqual(self.invoke(r,'ANALYZE_CHANGE')['result']['data']['changed_count'],1)
    def test_strict_scope(self):
        for p in ({'command':'ls'},{'paths':['../x']},{'include_source':1}):
            with self.assertRaises(GuardError):self.authorize('READ_CONTEXT',p)
        r=self.authorize('READ_CONTEXT')
        for kwargs in ({'rid':2},{'commit':'f'*40},{'repo':'other/repo'},{'revision':1}):
            with self.assertRaises(GuardError):self.invoke(r,'READ_CONTEXT',**kwargs)
        with self.assertRaises(GuardError):self.invoke(r,'VERIFY_ARTIFACT')
        with self.assertRaises(GuardError):self.g.workspaces.run(REPO,r['id'],self.f.context)
        self.now+=601
        with self.assertRaises(GuardError):self.invoke(r,'READ_CONTEXT')
    def test_restore_after_worker_loss(self):
        r=self.authorize('PREPARE_TEST_PLAN');old=self.g.workspaces.claim(REPO,r['id']);self.now+=181
        g=Gateway(self.api,Ledger(self.f.ledger.path),self.f.catalog,'fixture-owner',clock=lambda:self.now)
        out=g.invoke(REPO,1,'main',self.f.head,r['id'],'PREPARE_TEST_PLAN',old['revision']);self.assertEqual(out['state'],'SUCCEEDED')
        with self.assertRaises(GuardError):g.workspaces.advance(REPO,r['id'],old['fence'],old['revision'],'RESTORING','stale')
    def test_ci_failure_not_success(self):
        self.conclusion='failure';r=self.authorize('COLLECT_CI_EVIDENCE',{'run_id':7});v=self.invoke(r,'COLLECT_CI_EVIDENCE');self.assertEqual(v['state'],'FAILED');self.assertEqual(v['result']['data']['run']['conclusion'],'failure')
        self.conclusion='success';r=self.authorize('COLLECT_CI_EVIDENCE',{'run_id':7},'ci-fixed');self.assertEqual(self.invoke(r,'COLLECT_CI_EVIDENCE')['state'],'SUCCEEDED')
    def test_artifact_and_release(self):
        r=self.authorize('VERIFY_ARTIFACT',{'run_id':7,'artifact_id':8});self.assertEqual(self.invoke(r,'VERIFY_ARTIFACT')['result']['data']['verification']['crc'],'PASS')
        r=self.authorize('PREPARE_RELEASE',{'run_id':7,'artifact_id':8,'version':'0.9.1'});v=self.invoke(r,'PREPARE_RELEASE');self.assertEqual(v['result']['data']['state'],'PREPARED_NOT_PUBLISHED');self.assertFalse(v['result']['data']['publication_approved']);self.assertEqual(self.posts,0)
        self.art.write_bytes(b'changed');r=self.authorize('VERIFY_ARTIFACT',{'run_id':7,'artifact_id':8},'tampered');self.assertEqual(self.invoke(r,'VERIFY_ARTIFACT')['state'],'BLOCKED')
    def test_dispatch_and_reconcile(self):
        params={'workflow':'qualification.yml','idempotency_key':'gateway-task001'};r=self.authorize('EXECUTE_AUTHORIZED_WORKFLOW',params)
        v=self.invoke(r,'EXECUTE_AUTHORIZED_WORKFLOW');self.assertEqual(v['state'],'PARTIAL');self.assertEqual(v['result']['data']['dispatch_state'],'DISPATCHED');self.assertEqual(self.posts,1)
        self.assertEqual(self.g.governor.status(REPO)['remote_pending'],1)
        self.now+=86400 # local reservation window elapsed, external run not yet reconciled
        self.assertEqual(self.g.governor.status(REPO)['remote_pending'],1)
        with self.assertRaises(GuardError):DurableDispatch(self.api,self.f.ledger).submit(REPO,'qualification.yml','main',self.f.head,'gateway-task001')
        r=self.authorize('RECONCILE_TASK',{'task_id':v['result']['data']['dispatch_task_id']});x=self.invoke(r,'RECONCILE_TASK');self.assertEqual(x['state'],'SUCCEEDED');self.assertEqual(self.posts,1);self.assertEqual(self.g.governor.status(REPO)['remote_pending'],0)
    def test_revocation_before_send_fence(self):
        r=self.authorize('BUILD',{'workflow':'qualification.yml','idempotency_key':'gateway-revoke1'});self.revoke=(r['id'],2)
        with self.assertRaises(GuardError):self.invoke(r,'BUILD')
        self.assertEqual(self.posts,0);self.assertEqual(self.g.workspaces.get(REPO,r['id'])['state'],'CANCELLED')
        with self.assertRaises(GuardError):DurableDispatch(self.api,self.f.ledger).submit(REPO,'qualification.yml','main',self.f.head,'gateway-revoke1')
    def test_test_workflow_partial(self):
        r=self.authorize('TEST',{'workflow':'qualification.yml','idempotency_key':'gateway-test001'});v=self.invoke(r,'TEST');self.assertEqual(v['state'],'PARTIAL');self.assertEqual(self.posts,1)
    def test_bad_head_and_source(self):
        self.f.live='f'*40;r=self.authorize('READ_CONTEXT');self.assertEqual(self.invoke(r,'READ_CONTEXT')['state'],'BLOCKED')
        self.f.live=self.f.head;self.f.corrupt=True;r=self.authorize('READ_CONTEXT',{'include_source':True},'bad-source');self.assertEqual(self.invoke(r,'READ_CONTEXT')['state'],'PARTIAL')
    def test_budget_and_owner(self):
        with self.assertRaises(GuardError):self.authorize('READ_CONTEXT',max_api_calls=1)
        r=self.authorize('READ_CONTEXT');other=Gateway(self.api,self.f.ledger,self.f.catalog,'foreign-owner',clock=lambda:self.now)
        with self.assertRaises(GuardError):other.invoke(REPO,1,'main',self.f.head,r['id'],'READ_CONTEXT',0)
