import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from eggithub.resources import ResourceMeter
from eggithub.durable import Ledger
from eggithub.scheduler import Scheduler
from tests.test_durable import REPO,SHA,Fake
from tests.test_v03 import node

class PersistentTests(unittest.TestCase):
    def test_accounting_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"db"
            fake=Fake()
            fake.responses=[(200,{"ok":1}),(403,{})]
            m=ResourceMeter(fake,Ledger(path))
            m("GET","/repos/owner/project/actions/runs",None,"token")
            m("GET","/repos/owner/project/actions/runs",None,"token")
            m2=ResourceMeter(fake,Ledger(path))
            self.assertEqual(m2.persistent_snapshot(REPO)["calls"],2)
            self.assertEqual(m2.persistent_snapshot(REPO)["errors"],1)
            self.assertEqual(m2.persistent_snapshot("owner/other")["calls"],0)

    def test_real_process_interruption(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=str(Path(tmp)/"db")
            scheduler=Scheduler(Ledger(path),lease_seconds=1)
            gid=scheduler.create(REPO,SHA,"crash-real",{"a":node()},1)
            # Separate process claims and terminates without cleanup or finalization.
            child=subprocess.run([sys.executable,"-c",
              "import os,sys; from eggithub.scheduler import Scheduler; from eggithub.durable import Ledger; s=Scheduler(Ledger(sys.argv[1]),lease_seconds=1); assert s.claim(sys.argv[2],sys.argv[3]); os._exit(17)",path,REPO,gid],timeout=10)
            self.assertEqual(child.returncode,17)
            recovered=Scheduler(Ledger(path),lease_seconds=1)
            self.assertEqual(recovered.status(REPO,gid)["nodes"][0]["state"],"RUNNING")
            time.sleep(1.1)
            recovered.tick(REPO,gid)
            time.sleep(1.1)
            result=recovered.tick(REPO,gid)
            self.assertEqual(result["state"],"SUCCEEDED")
            self.assertEqual(result["nodes"][0]["attempt"],2)
