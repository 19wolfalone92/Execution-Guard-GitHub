import tempfile,unittest,subprocess
from pathlib import Path
from eggithub.core import GuardError
from eggithub.durable import Ledger
from eggithub.segmented import SegmentedIndex
from eggithub.governor import Governor
from eggithub.index_sync import Synchronizer
from eggithub.state_backup import backup,restore
from tests.test_segmented import make,commit
REPO="fixture/scalable"
class Source:
    def __init__(self,root,head):self.root,self.current=root,head;self.fetches=0;self.on_fetch=None
    def head(self,repo,rid,branch):
        if repo!=REPO or rid!=1 or branch not in {"main","feature"}:raise GuardError("source denied")
        return self.current
    def ancestor(self,repo,base,target):
        return subprocess.run(["git","-C",str(self.root),"merge-base","--is-ancestor",base,target],capture_output=True,check=False).returncode==0
    def materialize(self,repo,rid,branch,sha):
        self.fetches+=1
        if self.on_fetch:self.on_fetch()
        return self.root
class SyncTests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.root=Path(t.name)
        self.git=self.root/"git";self.a=make(self.git,130);self.db=self.root/"state.db"
        self.now=1000
        self.src=Source(self.git,self.a)
        self.open()
        self.sync.configure(REPO,1,"main",self.now+86400)
    def open(self):
        l=Ledger(self.db)
        self.ix=SegmentedIndex(l)
        g=Governor(l,global_limits={"api_calls":10000,"index_segments":10000,"context_bytes":4000000},
            project_limits={"api_calls":10000,"index_segments":10000,"context_bytes":4000000},clock=lambda:self.now)
        self.sync=Synchronizer(l,self.ix,self.src,g,clock=lambda:self.now)
    def test_incremental_rename_delete_restore(self):
        first=self.sync.tick(REPO,"main")
        self.assertEqual((first["state"],first["index"]["parsed"]),( "READY",130))
        self.now+=301;self.open()
        same=self.sync.tick(REPO,"main")
        self.assertEqual((same["work"],self.src.fetches),("UNCHANGED",1))
        (self.git/"p00001.py").write_text("def f00001(): return 42\n")
        (self.git/"p00002.py").unlink()
        (self.git/"p00003.py").rename(self.git/"renamed.py")
        (self.git/"added.py").write_text("def added():return 7\n")
        self.src.current=commit(self.git);self.now+=301
        new=self.sync.tick(REPO,"main")
        self.assertEqual((new["state"],new["index"]["parsed"],new["index"]["reused"]),("READY",3,127))
        self.assertEqual(new["head"],self.src.current)
        self.assertEqual(self.ix.search(REPO,new["head"],"f00002")["total"],0)
        self.assertEqual(self.ix.search(REPO,new["head"],"f00003")["items"][0]["path"],"renamed.py")
        b=backup(self.ix.ledger,self.root/"backup.db")
        self.db=self.root/"restored.db";restore(self.root/"backup.db",self.db,b["sha256"]);self.open()
        self.assertEqual(self.sync.status(REPO,"main")["head"],new["head"])
        self.assertEqual(self.ix.search(REPO,new["head"],"added")["total"],1)
        self.assertEqual(self.ix.extract(REPO,self.git,new["head"],"added.py","added")["source"],"def added():return 7\n")
    def test_revoke_fences(self):
        row=self.sync.claim(REPO,"main");self.sync.revoke(REPO,"main",1)
        with self.assertRaises(GuardError):self.sync.finish(row,error="stale")
        self.assertEqual(self.sync.tick(REPO,"main")["state"],"REVOKED")
        self.assertEqual(self.src.fetches,0)
    def test_expired_worker_and_recovery(self):
        row=self.sync.claim(REPO,"main");self.now+=601
        with self.assertRaises(GuardError):self.sync.finish(row,error="late")
        self.open();self.assertEqual(self.sync.tick(REPO,"main")["state"],"READY")
    def test_moved_head_not_published(self):
        def changed():
            (self.git/"new.py").write_text("pass\n")
            self.src.current=commit(self.git)
        self.src.on_fetch=changed
        r=self.sync.tick(REPO,"main")
        self.assertEqual(r["state"],"RETRY");self.assertIsNone(r["head"])
    def test_branch_isolation_and_expiry(self):
        self.sync.configure(REPO,1,"feature",self.now+10)
        self.assertEqual(self.sync.tick(REPO,"main")["state"],"READY")
        self.now+=11
        self.assertFalse(self.sync.status(REPO,"feature")["authorization_active"])
        self.assertIsNone(self.sync.tick(REPO,"feature")["head"])
        with self.assertRaises(GuardError):self.sync.status("other/repo","main")

    def test_non_fast_forward_does_not_replace_pointer(self):
        first=self.sync.tick(REPO,'main')
        (self.git/'new.py').write_text('pass\n');self.src.current=commit(self.git);self.now+=301
        new=self.sync.tick(REPO,'main');self.assertEqual(new['ancestry'],'FAST_FORWARD_VERIFIED')
        self.src.current=self.a;self.now+=301
        r=self.sync.tick(REPO,'main');self.assertEqual(r['state'],'BLOCKED');self.assertEqual(r['head'],new['head']);self.assertIn('non-fast-forward',r['error'])
