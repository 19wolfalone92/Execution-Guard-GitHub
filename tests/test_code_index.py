import hashlib
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from eggithub.code_index import CodeIndex,parse,git
from eggithub.core import GuardError
from eggithub.durable import Ledger
from eggithub.scheduler import Scheduler
from eggithub.service import Service
from tests.test_durable import REPO,SHA
from tests.test_v03 import node

class CodeTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)/"repo";self.root.mkdir()
        self.db=Path(tmp.name)/"state.db"
        self.index=CodeIndex(Ledger(self.db))
        self.cmd("init","-q")
        self.cmd("config","user.email","fixture@example.invalid")
        self.cmd("config","user.name","Fixture")
        self.write("pkg/__init__.py","")
        self.write("pkg/a.py","def f():\n    return 1\n")
        self.write("pkg/b.py","from .a import f\ndef g():\n    return f()\n")
        self.write("tests/test_b.py","from pkg.b import g\ndef test_g():\n    assert g()==1\n")
        self.base=self.commit()
    def cmd(self,*args):
        return subprocess.check_output(["git","-C",str(self.root),*args],stderr=subprocess.DEVNULL,text=True).strip()
    def write(self,path,body):
        p=self.root/path;p.parent.mkdir(parents=True,exist_ok=True);p.write_text(body)
    def commit(self):
        self.cmd("add",".");self.cmd("commit","-qm","fixture");return self.cmd("rev-parse","HEAD")
    def test_incremental_and_transitive(self):
        first=self.index.build(REPO,self.root,self.base)
        self.assertEqual(first["parsed"],4)
        self.write("pkg/a.py","def f():\n    return 2\n");target=self.commit()
        self.index=CodeIndex(Ledger(self.db))
        second=self.index.build(REPO,self.root,target)
        self.assertEqual((second["parsed"],second["reused"]),(1,3))
        impact=self.index.impact(REPO,self.base,target)
        self.assertEqual(impact["changed"],["pkg/a.py"])
        self.assertEqual(impact["affected"],["pkg/a.py","pkg/b.py","tests/test_b.py"])
        self.assertEqual(impact["required_mode"],"FULL")
    def test_exact_commit_not_worktree(self):
        self.index.build(REPO,self.root,self.base)
        self.write("pkg/a.py","raise RuntimeError('untrusted')\n")
        r=self.index.extract(REPO,self.root,self.base,"pkg/a.py","f")
        self.assertIn("return 1",r["source"])
        self.assertEqual(self.index.search(REPO,self.base,"f")["total"],1)
    def test_isolation_and_corruption(self):
        self.index.build(REPO,self.root,self.base)
        with self.assertRaises(GuardError):self.index.load("owner/other",self.base)
        with self.index.ledger.tx() as db: db.execute("UPDATE code_ast SET body='{}'")
        with self.assertRaises(GuardError):self.index.load(REPO,self.base)
    def test_configuration_full(self):
        self.index.build(REPO,self.root,self.base)
        self.write("pyproject.toml","[project]\nname='fixture'\n");target=self.commit()
        self.index.build(REPO,self.root,target)
        r=self.index.impact(REPO,self.base,target)
        self.assertEqual(r["required_mode"],"FULL")
        self.assertIn("structural or non-Python change",r["reasons"])
    def test_dynamic_and_parse_failure(self):
        self.assertTrue(parse("x.py",b"getattr(obj,'x')")["uncertain"])
        self.assertEqual(parse("x.py",b"def bad(")["error"],"parse_failed")
    def test_paths_and_limits(self):
        self.index.build(REPO,self.root,self.base)
        with self.assertRaises(GuardError):self.index.extract(REPO,self.root,self.base,"../../etc/passwd","f")
        with self.assertRaises(GuardError):self.index.search(REPO,self.base,"f",limit=1000)

class ServiceTests(unittest.TestCase):
    def test_service_process(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=str(Path(tmp)/"db")
            scheduler=Scheduler(Ledger(db))
            gid=scheduler.create(REPO,SHA,"service",{"a":node(),"b":node("aggregate",deps=("a",))})
            other=scheduler.create("owner/other",SHA,"service",{"a":node()})
            subprocess.run([sys.executable,"-m","eggithub.service","--db",db,"--repo",REPO,"--once"],check=True,timeout=15)
            self.assertEqual(scheduler.status(REPO,gid)["state"],"SUCCEEDED")
            self.assertEqual(scheduler.status("owner/other",other)["nodes"][0]["state"],"QUEUED")
    def test_restart_expired_lease(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=str(Path(tmp)/"db")
            s=Scheduler(Ledger(db),lease_seconds=1)
            gid=s.create(REPO,SHA,"recover",{"a":node()})
            old=s.claim(REPO,gid)
            time.sleep(1.05)
            service=Service(Scheduler(Ledger(db),lease_seconds=1),[REPO])
            service.step()
            time.sleep(1.05)
            service.step()
            self.assertEqual(s.status(REPO,gid)["state"],"SUCCEEDED")
            self.assertFalse(s.finish(old,"SUCCEEDED",{},None,"stale"))
