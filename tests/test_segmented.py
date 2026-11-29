import tempfile,unittest,subprocess
from pathlib import Path
from eggithub.segmented import SegmentedIndex
from eggithub.core import GuardError
from eggithub.durable import Ledger
REPO="fixture/scalable"
def cmd(root,*args):
    return subprocess.check_output(["git","-C",str(root),*args],stderr=subprocess.DEVNULL,text=True).strip()
def make(root,n):
    root.mkdir();cmd(root,"init","-q");cmd(root,"config","user.name","Fixture");cmd(root,"config","user.email","fixture@example.invalid")
    for i in range(n):
        p=root/("p%05d.py"%i);p.write_text("def f%05d():\n    return %d\n"%(i,i))
    return commit(root)
def commit(root):
    cmd(root,"add",".");cmd(root,"commit","-qm","fixture");return cmd(root,"rev-parse","HEAD")
class SegmentedTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);self.root=Path(tmp.name)/"repo";self.db=Path(tmp.name)/"db"
        self.sha=make(self.root,130);self.ix=SegmentedIndex(Ledger(self.db))
    def test_partial_resume_and_publication(self):
        p=self.ix.build(REPO,self.root,self.sha,max_segments=1)
        self.assertEqual(p["state"],"BUILDING")
        with self.assertRaises(GuardError):self.ix.search(REPO,self.sha,"f")
        self.ix=SegmentedIndex(Ledger(self.db))
        r=self.ix.build(REPO,self.root,self.sha)
        self.assertEqual((r["files"],r["parsed"],r["reused"],r["resumed_segments"]),(130,66,64,1))
        self.assertEqual(self.ix.search(REPO,self.sha,"f")["total"],130)
        self.assertEqual(self.ix.extract(REPO,self.root,self.sha,"p00129.py","f00129")["source"],"def f00129():\n    return 129\n")
        w=self.ix.build(REPO,self.root,self.sha)
        self.assertEqual((w["parsed"],w["reused"],w["source_bytes_read"]),(0,130,0))
        with self.assertRaises(GuardError):self.ix.search("other/repo",self.sha,"f")
    def test_corruption(self):
        self.ix.build(REPO,self.root,self.sha)
        with self.ix.ledger.tx() as db:db.execute("UPDATE code_ast SET body='{}' WHERE path='p00001.py'")
        with self.assertRaises(GuardError):self.ix.search(REPO,self.sha,"f")
    def test_incremental(self):
        self.ix.build(REPO,self.root,self.sha)
        (self.root/"p00001.py").write_text("def f00001():\n    return 999\n")
        b=commit(self.root);r=self.ix.build(REPO,self.root,b)
        self.assertEqual((r["parsed"],r["reused"]),(1,129))
        self.assertEqual(self.ix.impact(REPO,self.sha,b)["changed"],["p00001.py"])
    def test_cross_segment_dependency(self):
        (self.root/"p00129.py").write_text("from p00001 import f00001\ndef end(): return f00001()\n")
        b=commit(self.root);self.ix.build(REPO,self.root,b)
        (self.root/"p00001.py").write_text("def f00001(): return 42\n")
        c=commit(self.root);self.ix.build(REPO,self.root,c)
        self.assertIn("p00129.py",self.ix.impact(REPO,b,c)["affected"])
