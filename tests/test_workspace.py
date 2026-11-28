import tempfile,unittest,json,hashlib,base64
from pathlib import Path
from eggithub.core import GitHub,GuardError
from eggithub.durable import Ledger
from eggithub.segmented import SegmentedIndex
from eggithub.state_backup import backup
from eggithub.engineering_context import IndexCatalog,EngineeringContext,wire
from eggithub.workspace import Workspaces
from tests.test_segmented import make,cmd,commit,REPO
class Fixture:
    def __init__(self,t):
        self.root=Path(t);self.git=self.root/"git";make(self.git,10)
        (self.git/"test_p00001.py").write_text("from p00001 import f00001\ndef test_f(): return f00001()\n")
        self.head=commit(self.git);self.live=self.head
        ix=SegmentedIndex(Ledger(self.root/"ix.db"));v=ix.build(REPO,self.git,self.head)
        self.path=self.root/("1-"+self.head+".db");b=backup(ix.ledger,self.path)
        self.record={"repo":REPO,"repository_id":1,"branch":"main","commit":self.head,"git_tree":cmd(self.git,"rev-parse",self.head+"^{tree}"),
            "parser":ix.version,"database":self.path.name,"db_bytes":b["bytes"],"db_sha256":b["sha256"],"root_digest":v["root_digest"],"files":v["files"]}
        self.catalog_path=self.root/"catalog.json"
        self.catalog_path.write_bytes(wire({"projects":[self.record]}))
        self.digest=hashlib.sha256(self.catalog_path.read_bytes()).hexdigest()
        self.catalog=IndexCatalog(self.catalog_path,self.root,self.digest,{REPO:(1,"main")})
        self.api=GitHub("fixture",{"repositories":{REPO:{"workflows":{}}}},self.transport)
        self.ledger=Ledger(self.root/"workspace.db")
        self.context=EngineeringContext(self.api,self.ledger,self.catalog)
        self.corrupt=False
    def transport(self,method,path,body,token):
        if method!="GET":raise GuardError("write denied")
        prefix="/repos/"+REPO
        if path==prefix:return 200,{"id":1,"full_name":REPO,"private":False}
        if path==prefix+"/git/ref/heads/main":return 200,{"ref":"refs/heads/main","object":{"sha":self.live}}
        if path.startswith(prefix+"/contents/"):
            p=path.split("/contents/")[1].split("?")[0];raw=(self.git/p).read_bytes()
            return 200,{"type":"file","sha":cmd(self.git,"rev-parse",self.head+":"+p),"encoding":"base64",
                "size":len(raw),"content":base64.b64encode(b"x"*len(raw) if self.corrupt else raw).decode()}
        raise GuardError("unexpected path")
class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.f=Fixture(t.name)
        self.now=1000;self.w=Workspaces(self.f.ledger,"fixture-owner",lambda:self.now)
    def create(self,task="task"):
        return self.w.create(REPO,1,"main",self.f.head,task,["f00001"],8192,self.now+3600)
    def test_context_delta_and_source(self):
        f=self.f;r=f.context.get(REPO,"main",f.head,["f00001"],include_source=True,budget=8192)
        self.assertIn("test_p00001.py",r["candidate_tests"])
        self.assertIn("def f00001",r["source_snippets"][0]["source"])
        self.assertEqual(r["required_tests"],"FULL")
        d=f.context.get(REPO,"main",f.head,["f00001"],include_source=True,budget=8192,previous=r["digest"])
        self.assertTrue(d["unchanged"]);self.assertLess(len(wire(d)),len(wire(r)))
    def test_stale_and_wrong_scope(self):
        f=self.f;f.live="f"*40
        with self.assertRaises(GuardError):f.context.get(REPO,"main",f.head,["f00001"])
        with self.assertRaises(GuardError):f.context.get("other/repo","main",f.head,["f00001"])
        with self.assertRaises(GuardError):f.catalog.load(REPO,"other",f.head)
    def test_catalog_tampering(self):
        f=self.f
        with self.assertRaises(GuardError):IndexCatalog(f.catalog_path,f.root,"0"*64,{REPO:(1,"main")})
        f.path.write_bytes(f.path.read_bytes()+b"x")
        with self.assertRaises(GuardError):f.catalog.load(REPO,"main",f.head)
    def test_blob_tampering(self):
        f=self.f;f.corrupt=True
        r=f.context.get(REPO,"main",f.head,["f00001"],include_source=True)
        self.assertEqual(r["source_snippets"],[]);self.assertTrue(r["source_failures"])
    def test_recover_workspace(self):
        f=self.f;r=self.create();wid=r["id"]
        claim=self.w.claim(REPO,wid);self.assertEqual(claim["state"],"VALIDATED")
        self.assertIsNone(self.w.claim(REPO,wid))
        self.now+=181;self.w=Workspaces(Ledger(f.ledger.path),"fixture-owner",lambda:self.now)
        out=self.w.run(REPO,wid,f.context)
        self.assertEqual(out["state"],"SUCCEEDED")
        self.assertEqual(json.loads(out["result"])["commit"],f.head)
        self.assertIn("RECOVERING",[x["state"] for x in self.w.history(REPO,wid)])
        with self.assertRaises(GuardError):self.w.advance(REPO,wid,claim["fence"],claim["revision"],"RESTORING","stale")
        with self.assertRaises(GuardError):Workspaces(f.ledger,"other-owner").get(REPO,wid)
    def test_cancel_and_expiry(self):
        r=self.create();c=self.w.claim(REPO,r["id"]);self.w.cancel(REPO,r["id"],c["revision"])
        with self.assertRaises(GuardError):self.w.advance(REPO,r["id"],c["fence"],c["revision"],"RESTORING","revoked")
        self.assertEqual(self.w.run(REPO,r["id"],self.f.context)["state"],"CANCELLED")
        r=self.create("other-task");self.now+=3601
        self.assertEqual(self.w.run(REPO,r["id"],self.f.context)["state"],"BLOCKED")
    def test_fact_isolation(self):
        f=self.f
        self.w.add_fact(REPO,"main",f.head,"f1","OBSERVED",1,"test","fixture","observed result")
        self.assertEqual(self.w.facts(REPO,"main",f.head)[0]["freshness"],"pinned_commit")
        self.assertEqual(self.w.facts(REPO,"main","f"*40)[0]["freshness"],"STALE")
        self.assertEqual(Workspaces(f.ledger,"other-owner").facts(REPO,"main",f.head),[])
        with self.assertRaises(GuardError):self.w.add_fact(REPO,"main",f.head,"f1","VERIFIED",1,"test","fixture","changed")
