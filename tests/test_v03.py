import hashlib
import tempfile
import time
import unittest
from pathlib import Path
from eggithub.core import GitHub, GuardError
from eggithub.durable import Ledger
from eggithub.cache import Cache,cache_key,FIELDS
from eggithub.scheduler import Scheduler
from eggithub.context import summarize,delta
from eggithub.batch import batch_read
from tests.test_durable import REPO,SHA,CFG,Fake

def node(kind="sha256",text="abc",deps=(),priority=0,expected=None):
    payload={} if kind=="aggregate" else {"text":text}
    if expected is not None: payload["expected"]=expected
    return {"kind":kind,"payload":payload,"deps":list(deps),"priority":priority}

class SchedulerTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/"state.db"
        self.s=Scheduler(Ledger(self.path))
        self.nodes={"a":node(),"b":node("verify_sha256","def",expected=hashlib.sha256(b"def").hexdigest()),
                    "c":node("aggregate",deps=("a","b"))}

    def test_graph_cache_restart(self):
        gid=self.s.create(REPO,SHA,"first",self.nodes)
        first=self.s.tick(REPO,gid)
        self.assertEqual(first["state"],"SUCCEEDED")
        self.s=Scheduler(Ledger(self.path))
        gid2=self.s.create(REPO,SHA,"second",self.nodes)
        second=self.s.tick(REPO,gid2)
        self.assertEqual(second["state"],"SUCCEEDED")
        self.assertTrue(all(x["cache_status"]=="HIT" for x in second["nodes"]))
        self.assertEqual([x["result"] for x in first["nodes"]],[x["result"] for x in second["nodes"]])
        self.assertEqual(self.s.cache.stats(REPO)["hits"],3)

    def test_changed_commit_no_cache(self):
        self.s.tick(REPO,self.s.create(REPO,SHA,"a",self.nodes))
        r=self.s.tick(REPO,self.s.create(REPO,"b"*40,"b",self.nodes))
        self.assertTrue(all(x["cache_status"]=="MISS" for x in r["nodes"]))

    def test_changed_input(self):
        self.s.tick(REPO,self.s.create(REPO,SHA,"a",self.nodes))
        self.nodes["a"]=node(text="changed")
        r=self.s.tick(REPO,self.s.create(REPO,SHA,"b",self.nodes))
        self.assertEqual([x["cache_status"] for x in r["nodes"]],["MISS","HIT","MISS"])

    def test_failure_propagates(self):
        self.nodes["b"]=node("verify_sha256","wrong",expected="a"*64)
        r=self.s.tick(REPO,self.s.create(REPO,SHA,"bad",self.nodes))
        self.assertEqual([x["state"] for x in r["nodes"]],["SUCCEEDED","FAILED","BLOCKED"])

    def test_cycle(self):
        with self.assertRaises(GuardError): self.s.create(REPO,SHA,"cycle",{"a":node(deps=("a",))})

    def test_isolation_and_idempotency(self):
        gid=self.s.create(REPO,SHA,"same",self.nodes)
        self.assertEqual(gid,self.s.create(REPO,SHA,"same",self.nodes))
        with self.assertRaises(GuardError): self.s.create(REPO,"b"*40,"same",self.nodes)
        with self.assertRaises(GuardError): self.s.status("owner/other",gid)

    def test_fenced_recovery(self):
        gid=self.s.create(REPO,SHA,"crash",{"a":node()},1)
        old=self.s.claim(REPO,gid)
        with self.s.ledger.tx() as db:
            db.execute("UPDATE graph_node SET lease=0 WHERE graph_id=?",(gid,))
        self.s=Scheduler(Ledger(self.path))
        self.assertIsNone(self.s.claim(REPO,gid))
        with self.s.ledger.tx() as db:
            db.execute("UPDATE graph_node SET ready_at=0 WHERE graph_id=?",(gid,))
        new=self.s.claim(REPO,gid)
        self.assertGreater(new["fence"],old["fence"])
        self.assertFalse(self.s.finish(old,"SUCCEEDED",{},None,"stale"))
        self.assertTrue(self.s.execute(new))
        self.assertEqual(self.s.status(REPO,gid)["state"],"SUCCEEDED")

    def test_cancel_fences_running(self):
        gid=self.s.create(REPO,SHA,"cancel",self.nodes,1)
        old=self.s.claim(REPO,gid)
        self.assertEqual(self.s.cancel(REPO,gid)["state"],"CANCELLED")
        self.assertFalse(self.s.finish(old,"SUCCEEDED",{},None,"stale"))

    def test_parallel_claim_budget(self):
        gid=self.s.create(REPO,SHA,"budget",self.nodes,1)
        self.assertIsNotNone(self.s.claim(REPO,gid))
        self.assertIsNone(self.s.claim(REPO,gid))

class CacheTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.c=Cache(Ledger(Path(tmp.name)/"cache.db"))
        self.key="a"*64
    def test_corruption(self):
        self.c.put(REPO,self.key,{"value":1})
        with self.c.ledger.tx() as db:
            db.execute("UPDATE computation_cache SET body=?",(b"{}",))
        self.assertEqual(self.c.get(REPO,self.key),("CORRUPT",None))
    def test_expired(self):
        self.c.put(REPO,self.key,{"value":1})
        with self.c.ledger.tx() as db: db.execute("UPDATE computation_cache SET expires=0")
        self.assertEqual(self.c.get(REPO,self.key),("EXPIRED",None))
    def test_cross_project(self):
        self.c.put(REPO,self.key,{"value":1})
        self.assertEqual(self.c.get("owner/other",self.key),("MISS",None))
    def test_fingerprint_fields(self):
        identity={k:"a"*64 for k in FIELDS}
        a=cache_key(REPO,SHA,identity,"sha256",[])
        for k in FIELDS:
            self.assertNotEqual(a,cache_key(REPO,SHA,{**identity,k:"b"*64},"sha256",[]))
        with self.assertRaises(GuardError): cache_key(REPO,SHA,{},"sha256",[])

class ContextTests(unittest.TestCase):
    def test_detail_and_privacy(self):
        log="warning: token secret-123\nAssertionError: secret-123\nunknown fatal thing\nwarning: deprecated"
        r=summarize(REPO,SHA,1,2,log,3)
        self.assertEqual(r["warnings"],2)
        self.assertEqual(r["unknown_errors"],1)
        self.assertNotIn("secret-123",str(r))
        self.assertEqual(r["source"]["log_sha256"],hashlib.sha256(log.encode()).hexdigest())
        self.assertTrue(all(x["first_line"]<=x["last_line"] for x in r["groups"]))
        self.assertFalse(summarize(REPO,SHA,1,2,log,4)["original_inline"])
    def test_delta(self):
        a=summarize(REPO,SHA,1,2,"warning")
        b=summarize(REPO,SHA,1,3,"warning\nwarning")
        self.assertEqual(delta(a,b)["changes"],{"WARNING":1})

class BatchTests(unittest.TestCase):
    def test_partial(self):
        fake=Fake()
        fake.responses=[(200,{"resources":{"core":{"remaining":50}}}),(200,{"id":7}),GuardError("network")]
        api=GitHub("test",CFG,fake)
        out=batch_read(api,REPO,[{"kind":"run","run_id":7},{"kind":"jobs","run_id":7}])
        self.assertEqual([r["status"] for r in out["items"]],["PASS","FAIL"])
        self.assertEqual(len(fake.calls),3)
    def test_budget_and_invalid(self):
        fake=Fake()
        api=GitHub("test",CFG,fake)
        with self.assertRaises(GuardError): batch_read(api,REPO,[{"kind":"cancel","run_id":1}])
        self.assertEqual(fake.calls,[])
        fake.responses=[(200,{"resources":{"core":{"remaining":0}}})]
        with self.assertRaises(GuardError): batch_read(api,REPO,[{"kind":"run","run_id":1}])
