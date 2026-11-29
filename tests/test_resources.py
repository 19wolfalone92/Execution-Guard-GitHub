import tempfile
import unittest
from pathlib import Path
from eggithub.core import GitHub, GuardError
from eggithub.durable import Ledger
from eggithub.run_mutations import RunMutations
from eggithub.resources import ResourceMeter
from tests.test_durable import Fake, REPO, SHA, CFG

class MutationTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/"state.db"
        self.fake=Fake()
        self.api=GitHub("test",CFG,self.fake)
        self.engine=RunMutations(self.api,Ledger(self.path))
    def run_data(self,status="in_progress",conclusion=None,attempt=1):
        return {"id":7,"head_repository":{"full_name":REPO},"head_sha":SHA,"head_branch":"main",
                "path":".github/workflows/ci.yml","event":"workflow_dispatch","status":status,
                "conclusion":conclusion,"run_attempt":attempt}
    def test_cancel_lost_response(self):
        self.fake.responses=[(200,self.run_data()),GuardError("lost response")]
        row=self.engine.submit(REPO,7,"cancel",SHA,1,"cancel-key-01")
        self.assertEqual(row["state"],"UNKNOWN")
        self.engine=RunMutations(self.api,Ledger(self.path))
        self.assertEqual(self.engine.submit(REPO,7,"cancel",SHA,1,"cancel-key-01")["id"],row["id"])
        with self.assertRaises(GuardError):
            self.engine.submit(REPO,7,"cancel",SHA,1,"cancel-key-02")
        self.fake.responses=[(200,self.run_data("completed","cancelled"))]
        self.assertEqual(self.engine.reconcile(REPO,row["id"])["state"],"EFFECT_OBSERVED")
        self.assertEqual(sum(c[0]=="POST" for c in self.fake.calls),1)
    def test_rerun_attempt(self):
        self.fake.responses=[(200,self.run_data("completed","failure")),(201,{})]
        row=self.engine.submit(REPO,7,"rerun-failed-jobs",SHA,1,"rerun-key-01")
        self.assertEqual(row["state"],"ACCEPTED")
        self.fake.responses=[(200,self.run_data(attempt=2))]
        self.assertEqual(self.engine.reconcile(REPO,row["id"])["state"],"EFFECT_OBSERVED")
    def test_attempt_changed(self):
        self.fake.responses=[(200,self.run_data(attempt=2))]
        with self.assertRaises(GuardError):
            self.engine.submit(REPO,7,"cancel",SHA,1,"cancel-key-01")
        self.assertEqual(len(self.fake.calls),1)
    def test_repo_isolation(self):
        with self.assertRaises(GuardError): self.engine.get("owner/other","any")
        self.assertEqual(self.fake.calls,[])

class ResourceTests(unittest.TestCase):
    def test_counts(self):
        fake=Fake()
        fake.responses=[(200,{"ok":1}),GuardError("network"),(403,{})]
        meter=ResourceMeter(fake)
        self.assertEqual(meter("GET","/rate_limit",None,"token")[0],200)
        with self.assertRaises(GuardError): meter("GET","/rate_limit",None,"token")
        meter("GET","/rate_limit",None,"token")
        summary=meter.snapshot()
        self.assertEqual(summary["api_calls"],3)
        self.assertEqual(summary["api_errors"],2)
        self.assertGreater(summary["decoded_json_bytes"],0)
        self.assertNotIn("token",str(summary))
