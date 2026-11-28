import tempfile,unittest,concurrent.futures
from pathlib import Path
from eggithub.governor import Governor
from eggithub.durable import Ledger
from eggithub.core import GuardError,GitHub
from eggithub.project_snapshot import ProjectSnapshots
# Keep core unit tests independent of the optional MCP SDK.
REPO="fixture/repo"
SHA="a"*40
class Transport:
    def __call__(self,method,path,body,token):
        if path=="/graphql":
            return 200,{"data":{"repository":{"databaseId":1,"nameWithOwner":REPO,"isPrivate":False,"defaultBranchRef":{"name":"main"}},"rateLimit":{"remaining":500}}}
        if path.endswith("/git/ref/heads/main"):
            return 200,{"ref":"refs/heads/main","object":{"sha":SHA}}
        if "/actions/runs?" in path:
            return 200,{"workflow_runs":[],"total_count":0}
        raise GuardError("unexpected fixture path")
V={"api_calls":4,"index_segments":0,"context_bytes":10}
class GovernorTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);self.db=Path(tmp.name)/"db";self.now=1000
        self.limits={"api_calls":8,"index_segments":10,"context_bytes":100}
        self.g=Governor(Ledger(self.db),self.limits,self.limits,global_slots=2,project_slots=1,clock=lambda:self.now)
    def other(self):
        return Governor(Ledger(self.db),self.limits,self.limits,global_slots=2,project_slots=1,clock=lambda:self.now)
    def test_isolation_and_atomic_capacity(self):
        def work(i):
            try:return self.other().reserve("fixture/a","task000"+str(i),"api",V)
            except GuardError:return None
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:ids=list(ex.map(work,[1,2]))
        self.assertEqual(sum(x is not None for x in ids),1)
        b=self.g.reserve("fixture/b","task0003","api",V)
        with self.assertRaises(GuardError):self.g.reserve("fixture/c","task0004","api",V)
        with self.assertRaises(GuardError):self.g.settle("fixture/a",b,V)
        self.g.settle("fixture/b",b,{"api_calls":1,"index_segments":0,"context_bytes":1})
        self.assertEqual(self.g.status("fixture/b")["global_used"]["api_calls"],5)
    def test_expiry_charged_and_fencing(self):
        key=self.g.reserve("fixture/a","task0001","api",V,ttl=10)
        self.now+=11
        with self.assertRaises(GuardError):self.g.settle("fixture/a",key,V)
        self.assertEqual(self.other().status("fixture/a")["used"]["api_calls"],4)
        self.g.reserve("fixture/a","task0002","api",V)
        with self.assertRaises(GuardError):self.g.reserve("fixture/b","task0003","api",V)
        self.now+=86400
        self.assertEqual(self.g.status("fixture/a")["global_used"]["api_calls"],0)
    def test_duplicate_and_policy_conflict(self):
        self.g.reserve("fixture/a","task0001","api",V)
        with self.assertRaises(GuardError):self.g.reserve("fixture/a","task0001","api",V)
        with self.assertRaises(GuardError):Governor(Ledger(self.db))
    def test_overspend_retains_charge(self):
        k=self.g.reserve("fixture/a","task0001","api",V)
        with self.assertRaises(GuardError):self.g.settle("fixture/a",k,{**V,"api_calls":5})
        self.assertEqual(self.g.status("fixture/a")["used"]["api_calls"],4)
    def test_seven_projects_and_resource_recovery(self):
        repos=['fixture/project'+str(i) for i in range(7)]
        for i in range(0,7,2):
            batch=repos[i:i+2]
            self.now+=86400
            tokens=[self.g.reserve(r,'task000'+str(i+j),'api',V) for j,r in enumerate(batch)]
            if len(batch)==2:
                with self.assertRaises(GuardError):self.other().reserve('fixture/other','overflow1','api',V)
            for r,t in zip(batch,tokens):self.other().settle(r,t,V)
        self.assertEqual(self.g.status(repos[-1])['used']['api_calls'],4)
    def test_remote_holds_never_expire_and_preserve_local_reconciler_slot(self):
        ledger=Ledger(self.db);authorities=['11111111-1111-1111-1111-111111111111','22222222-2222-2222-2222-222222222222','33333333-3333-3333-3333-333333333333']
        rows=[]
        for i,authority in enumerate(authorities):
            repo='fixture/project'+str(i);r=ledger.create(repo,'idem000'+str(i),'ci.yml','main',SHA,authority=authority)
            r=ledger.advance(r,'VALIDATED','fixture');r=ledger.advance(r,'QUEUED','fixture');rows.append(r)
        for i,r in enumerate(rows[:2]):
            ledger.advance(r,'DISPATCHING','fixture',guard=lambda db,i=i,r=r:self.g.hold_remote(db,r['repo'],authorities[i],r['id']))
        self.now+=86400
        self.assertEqual(self.other().status(rows[0]['repo'])['global_remote_pending'],2)
        r=rows[2]
        with self.assertRaisesRegex(GuardError,'remote global concurrency'):
            ledger.advance(r,'DISPATCHING','fixture',guard=lambda db:self.g.hold_remote(db,r['repo'],authorities[2],r['id']))
        token=self.other().reserve(rows[0]['repo'],'reconcile1','api',V);self.g.settle(rows[0]['repo'],token,V)
        r=ledger.get(rows[0]['repo'],rows[0]['id']);r=ledger.advance(r,'UNKNOWN','ambiguous');r=ledger.advance(r,'RECOVERING','probe');r=ledger.advance(r,'UNKNOWN','missing')
        self.assertEqual(self.other().status(r['repo'])['global_remote_pending'],2)
        r=ledger.advance(r,'RECOVERING','probe');ledger.advance(r,'CANCELLED','GitHub reports cancellation',7)
        self.assertEqual(self.other().status(r['repo'])['global_remote_pending'],1)

class SnapshotTests(unittest.TestCase):
    def test_freshness_and_delta(self):
        with tempfile.TemporaryDirectory() as tmp:
            t=Transport()
            api=GitHub("fixture",{"repositories":{REPO:{"workflows":{}}}},t)
            s=ProjectSnapshots(api,Ledger(Path(tmp)/"db"))
            full=s.collect(REPO,"main",SHA)
            d=s.collect(REPO,"main",SHA,full["digest"])
            self.assertTrue(d["same_snapshot"]);self.assertEqual(d["changed_sections"],{})
            with self.assertRaises(GuardError):s.collect(REPO,"main","b"*40)
            with self.assertRaises(GuardError):s.collect("other/repo","main",SHA)
