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
