import unittest
from eggithub.core import GitHub,GuardError
from eggithub.batch import batch_read
from eggithub.test_selection import select_fixture
from tests.test_durable import REPO,CFG,Fake
class SelectionTests(unittest.TestCase):
    def test_quick_targeted_and_full(self):
        self.assertEqual(select_fixture(["calc.py"],"QUICK")["tests"],["test_calc.py"])
        self.assertEqual(select_fixture(["calc.py"],"TARGETED")["tests"],["test_calc.py","test_integration.py"])
        self.assertEqual(len(select_fixture(["requirements.txt"],"QUICK")["tests"]),3)
        self.assertEqual(select_fixture(["test_calc.py"],"TARGETED")["mode"],"FULL")
    def test_invalid(self):
        with self.assertRaises(GuardError):select_fixture(["calc.py"],"skip")
class BatchOptimizationTests(unittest.TestCase):
    def test_short_budget_and_dedup(self):
        f=Fake()
        f.responses=[(200,{"resources":{"core":{"remaining":50}}}),(200,{"id":7}),(200,{"id":7})]
        api=GitHub("test",CFG,f)
        items=[{"kind":"run","run_id":7}]*2
        a=batch_read(api,REPO,items)
        b=batch_read(api,REPO,items)
        self.assertEqual(len(f.calls),3)
        self.assertEqual(a["deduplicated_operations"],1)
        self.assertTrue(b["rate_snapshot_reused"])
        self.assertEqual(a["items"],b["items"])
    def test_failure_stops_remaining(self):
        f=Fake()
        f.responses=[(200,{"resources":{"core":{"remaining":50}}}),GuardError("HTTP 429")]
        api=GitHub("test",CFG,f)
        r=batch_read(api,REPO,[{"kind":"run","run_id":1},{"kind":"run","run_id":2}])
        self.assertEqual([x["status"] for x in r["items"]],["FAIL","BLOCKED"])
        self.assertIsNone(api.batch_budget)
