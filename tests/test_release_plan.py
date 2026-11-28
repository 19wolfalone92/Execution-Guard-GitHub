import hashlib,tempfile,unittest,zipfile
from pathlib import Path
from eggithub.release_plan import prepare,inspect_archive
from eggithub.core import GuardError
class ReleaseTests(unittest.TestCase):
    def test_draft_plan_and_negative(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t);commit="a"*40;version="1.2.3"
            source=p/"source.zip";outer=p/"artifact.zip"
            with zipfile.ZipFile(source,"w") as z:
                z.comment=commit.encode();z.writestr("eggithub/__init__.py",'__version__ = "'+version+'"\n')
            with zipfile.ZipFile(outer,"w") as z:z.write(source,"source.zip")
            h=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()
            run={"id":1,"head_sha":commit,"head_branch":"main","head_repository":"fixture/repo","status":"completed","conclusion":"success","run_attempt":1}
            jobs=[{"id":2,"run_id":1,"status":"completed","conclusion":"success"}]
            art={"id":3,"expired":False,"digest":"sha256:"+h(outer),"workflow_run":{"id":1,"repository_id":1,"head_sha":commit}}
            args=("fixture/repo",1,"main",commit,version,run,jobs,art,outer,source,h(source),True)
            result=prepare(*args);self.assertEqual(result["state"],"PREPARED_NOT_PUBLISHED");self.assertFalse(result["publication_approved"])
            with self.assertRaises(GuardError):prepare(*args[:-1],False)
            with self.assertRaises(GuardError):prepare(*args[:4],"1.2.4",*args[5:])
            with self.assertRaises(GuardError):prepare(*args[:6],[{"id":2,"status":"completed","conclusion":"failure"}],*args[7:])
            with self.assertRaises(GuardError):prepare(*args[:7],{**art,"workflow_run":{**art["workflow_run"],"head_sha":"b"*40}},*args[8:])
    def test_zip_path_and_expansion(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)/"bad.zip"
            with zipfile.ZipFile(p,"w") as z:z.writestr("../escape","bad")
            with self.assertRaises(GuardError):inspect_archive(p,hashlib.sha256(p.read_bytes()).hexdigest())
            with zipfile.ZipFile(p,"w",compression=zipfile.ZIP_DEFLATED) as z:z.writestr("bomb","0"*1000000)
            with self.assertRaises(GuardError):inspect_archive(p,hashlib.sha256(p.read_bytes()).hexdigest())
