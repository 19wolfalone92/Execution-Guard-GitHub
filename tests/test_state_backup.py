import tempfile,unittest,subprocess,sys
from pathlib import Path
from eggithub.durable import Ledger
from eggithub.governor import Governor
from eggithub.state_backup import backup,restore
from eggithub.core import GuardError
class BackupTests(unittest.TestCase):
    def test_existing_state_migration_backup_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);l=Ledger(root/"old.db")
            task=l.create("fixture/repo","restore-0001","qualification.yml","main","a"*40)
            # New tables must not lose the old dispatch record.
            g=Governor(l)
            g.reserve("fixture/repo","task0001","api",{"api_calls":1,"index_segments":0,"context_bytes":0})
            b=backup(l,root/"backup.db")
            restore(root/"backup.db",root/"restored.db",b["sha256"])
            recovered=Ledger(root/"restored.db")
            self.assertEqual(recovered.get("fixture/repo",task["id"]),task)
            self.assertEqual(Governor(recovered).status("fixture/repo")["used"]["api_calls"],1)
            with self.assertRaises(GuardError):restore(root/"backup.db",root/"restored.db",b["sha256"])
            with self.assertRaises(GuardError):restore(root/"backup.db",root/"bad.db","0"*64)
            self.assertFalse((root/"bad.db").exists())
    def test_two_independent_processes(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/"state.db";g=Governor(Ledger(db),global_slots=1,project_slots=1)
            script="""import sys
from eggithub.durable import Ledger
from eggithub.governor import Governor
from eggithub.core import GuardError
try:
 Governor(Ledger(sys.argv[1]),global_slots=1,project_slots=1).reserve("fixture/repo",sys.argv[2],"api",{"api_calls":1,"index_segments":0,"context_bytes":0})
except GuardError:sys.exit(3)
"""
            ps=[subprocess.Popen([sys.executable,"-c",script,str(db),"task000"+str(i)]) for i in range(2)]
            self.assertEqual(sorted(p.wait(timeout=15) for p in ps),[0,3])
            self.assertEqual(g.status("fixture/repo")["used"]["api_calls"],1)
