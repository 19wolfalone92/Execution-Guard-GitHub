import tempfile,unittest
from pathlib import Path
from eggithub.core import GitHub,GuardError
from eggithub.durable import Ledger
from eggithub.reconcile_worker import ReconcileWorker
from tests.test_durable import REPO,SHA,CFG,Fake
class WorkerTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.ledger=Ledger(Path(tmp.name)/"db")
        self.now=1000
        self.api=GitHub("fixture",{**CFG,"allow_mutations":False},Fake())
        self.w=ReconcileWorker(self.api,self.ledger,clock=lambda:self.now,lease=60,max_attempts=2)
        r=self.ledger.create(REPO,"worker-task","qualification.yml","main",SHA)
        for state in ("VALIDATED","QUEUED","DISPATCHING","UNKNOWN"):r=self.ledger.advance(r,state,"fixture")
        self.task=r["id"]
    def test_expired_fence_and_dead_letter(self):
        a=self.w.claim(REPO);self.assertIsNotNone(a)
        self.assertIsNone(self.w.claim(REPO))
        self.now+=61;b=self.w.claim(REPO)
        self.assertEqual(b["fence"],a["fence"]+1)
        self.assertFalse(self.w.finish(a,"SUCCEEDED","stale"))
        self.assertTrue(self.w.finish(b,"UNKNOWN","unresolved"))
        self.assertEqual(self.w.status(REPO,self.task)["state"],"DEAD_LETTER")
        self.now+=100;self.assertIsNone(self.w.claim(REPO))
    def test_read_only_and_isolation(self):
        with self.assertRaises(GuardError):ReconcileWorker(GitHub("fixture",CFG,Fake()),self.ledger)
        with self.assertRaises(GuardError):self.w.claim("other/project")
    def test_backoff_persists(self):
        a=self.w.claim(REPO);self.assertTrue(self.w.finish(a,"UNKNOWN","retry read"))
        self.w=ReconcileWorker(self.api,Ledger(self.ledger.path),clock=lambda:self.now,lease=60,max_attempts=2)
        self.assertIsNone(self.w.claim(REPO))
        self.now+=2;self.assertIsNotNone(self.w.claim(REPO))
