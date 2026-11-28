import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from eggithub.core import GitHub, GuardError
from eggithub.durable import Ledger, DurableDispatch
from eggithub.engines import dag_batches, fingerprint, verify_zip, diagnose

REPO="owner/project"
SHA="a"*40
CFG={"repositories":{REPO:{"workflows":{"ci.yml":["main"]}}},"allow_mutations":True}
class Fake:
    def __init__(self):
        self.calls=[]
        self.responses=[]
    def __call__(self,method,path,body,token):
        self.calls.append((method,path,body))
        response=self.responses.pop(0)
        if isinstance(response,Exception): raise response
        return response

class DurableTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/"state.db"
        self.fake=Fake()
        self.api=GitHub("test",CFG,self.fake)
        self.ledger=Ledger(self.path)
        self.engine=DurableDispatch(self.api,self.ledger)

    def submit(self,response=(204,{})):
        self.fake.responses=[(200,{"ref":"refs/heads/main","object":{"sha":SHA}}),response]
        return self.engine.submit(REPO,"ci.yml","main",SHA,"unique-key-01")

    def test_persistence_and_replay_fence(self):
        row=self.submit(GuardError("lost response"))
        self.assertEqual(row["state"],"UNKNOWN")
        self.engine=DurableDispatch(self.api,Ledger(self.path))
        again=self.engine.submit(REPO,"ci.yml","main",SHA,"unique-key-01")
        self.assertEqual(again["id"],row["id"])
        self.assertEqual(len([c for c in self.fake.calls if c[0]=="POST"]),1)

    def test_key_conflict(self):
        self.submit()
        with self.assertRaises(GuardError):
            self.engine.submit(REPO,"ci.yml","main","b"*40,"unique-key-01")

    def test_cas(self):
        row=self.ledger.create(REPO,"unique-key-02","ci.yml","main",SHA)
        self.ledger.advance(row,"VALIDATED","ok")
        with self.assertRaises(GuardError): self.ledger.advance(row,"BLOCKED","stale")
        self.assertEqual(len(self.ledger.history(REPO,row["id"])),2)

    def test_branch_mismatch(self):
        self.fake.responses=[(200,{"ref":"refs/heads/main","object":{"sha":"b"*40}})]
        row=self.engine.submit(REPO,"ci.yml","main",SHA,"unique-key-01")
        self.assertEqual(row["state"],"BLOCKED")
        self.assertEqual(len(self.fake.calls),1)

    def test_missing_correlation_no_replay(self):
        row=self.submit()
        self.fake.responses=[(200,{"workflow_runs":[]})]
        self.assertEqual(self.engine.reconcile(REPO,row["id"])["state"],"UNKNOWN")
        self.engine.submit(REPO,"ci.yml","main",SHA,"unique-key-01")
        self.assertEqual(len([c for c in self.fake.calls if c[0]=="POST"]),1)

    def response(self,row,sha=SHA):
        return [(200,{"workflow_runs":[{"display_title":"eg:"+row["id"],"id":7}]}),
                (200,{"id":7,"head_repository":{"full_name":REPO},"head_sha":sha,"head_branch":"main",
                 "path":".github/workflows/ci.yml","event":"workflow_dispatch","status":"completed","conclusion":"success"})]

    def test_recover_and_verify(self):
        row=self.submit(GuardError("lost response"))
        self.fake.responses=self.response(row)+[(200,{"jobs":[{"status":"completed","conclusion":"success"}],"total_count":1})]
        result=self.engine.reconcile(REPO,row["id"])
        self.assertEqual(result["state"],"SUCCEEDED")
        self.assertEqual(result["run_id"],7)
        self.assertIn("artifacts not verified",result["detail"])

    def test_wrong_commit(self):
        row=self.submit()
        self.fake.responses=self.response(row,"b"*40)
        self.assertEqual(self.engine.reconcile(REPO,row["id"])["state"],"BLOCKED")

    def test_incomplete_jobs(self):
        row=self.submit()
        self.fake.responses=self.response(row)+[(200,{"jobs":[],"total_count":0})]
        self.assertEqual(self.engine.reconcile(REPO,row["id"])["state"],"BLOCKED")

    def test_cross_project(self):
        row=self.submit()
        with self.assertRaises(GuardError): self.ledger.get("owner/other",row["id"])

class EngineTests(unittest.TestCase):
    def test_dag(self):
        self.assertEqual(dag_batches({"a":[],"b":[],"c":["a","b"]},2),[["a","b"],["c"]])
        for graph in ({"a":["b"]},{"a":["a"]}):
            with self.assertRaises(GuardError): dag_batches(graph)
    def test_fingerprint(self):
        a={"x":"a"*64,"y":"b"*64}
        self.assertEqual(fingerprint(REPO,SHA,"python",a),fingerprint(REPO,SHA,"python",dict(reversed(list(a.items())))))
        self.assertNotEqual(fingerprint(REPO,SHA,"python",a),fingerprint("owner/other",SHA,"python",a))
    def archive(self,name,data):
        buf=io.BytesIO()
        with zipfile.ZipFile(buf,"w",zipfile.ZIP_DEFLATED) as z: z.writestr(name,data)
        blob=buf.getvalue()
        return blob,hashlib.sha256(blob).hexdigest()
    def test_zip(self):
        blob,digest=self.archive("safe.txt",b"hello")
        self.assertEqual(verify_zip(blob,digest)["members"],1)
        with self.assertRaises(GuardError): verify_zip(blob,"a"*64)
    def test_bad_zip(self):
        for name,data in [("../bad",b"x"),("C:/bad",b"x"),("bomb",b"x"*1000000)]:
            with self.assertRaises(GuardError): verify_zip(*self.archive(name,data))
    def test_log(self):
        result=diagnose("AssertionError: secret-token\npermission denied")
        self.assertEqual(result["candidates"],{"TEST_ERROR":1,"AUTHORIZATION_ERROR":1})
        self.assertNotIn("secret-token",str(result))
        self.assertFalse(result["root_cause_verified"])
