import tempfile,unittest,json,hashlib
from pathlib import Path
from eggithub.core import GuardError
from eggithub.durable import Ledger
from eggithub.segmented import SegmentedIndex
from eggithub.state_backup import backup
from eggithub.index_delta import export_delta,apply_delta
from eggithub.code_index import packed
from tests.test_segmented import make,commit,cmd,REPO
class DeltaTests(unittest.TestCase):
    def test_portable_incremental_matches_full(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t);root=p/"git";a=make(root,130);ix=SegmentedIndex(Ledger(p/"old"))
            v=ix.build(REPO,root,a);b=backup(ix.ledger,p/"base.db")
            record={"repo":REPO,"commit":a,"git_tree":cmd(root,"rev-parse",a+"^{tree}"),"parser":ix.version,"db_sha256":b["sha256"],"root_digest":v["root_digest"],"ciphertext":"old.cms","observed_head":a}
            (root/"p00001.py").write_text("def f00001():return 42\n");(root/"p00002.py").unlink();(root/"added.py").write_text("def added():return 7\n")
            target=commit(root);delta=export_delta(root,REPO,a,target)
            raw=packed(delta).encode();path=p/"delta.json";path.write_bytes(raw);h=hashlib.sha256(raw).hexdigest()
            tree=cmd(root,"rev-parse",target+"^{tree}")
            with self.assertRaises(GuardError):apply_delta(p/"base.db",record,path,"0"*64,target,tree,p/"bad.db")
            with self.assertRaises(GuardError):apply_delta(p/"base.db",record,path,h,target,"0"*40,p/"bad.db")
            # A self-consistent delta digest is insufficient: leaves must reconstruct the trusted Git tree.
            forged=json.loads(raw);forged['target_entries'][0][3]='f'*40
            forged_raw=packed(forged).encode();(p/'forged.json').write_bytes(forged_raw)
            with self.assertRaisesRegex(GuardError,'tree digest mismatch'):
                apply_delta(p/'base.db',record,p/'forged.json',hashlib.sha256(forged_raw).hexdigest(),target,tree,p/'bad.db')
            result=apply_delta(p/"base.db",record,path,h,target,tree,p/"new.db")
            self.assertNotIn('ciphertext',result)
            self.assertNotIn('observed_head',result)
            self.assertEqual(result['historical_transport_metadata']['values']['ciphertext'],'old.cms')
            cold=SegmentedIndex(Ledger(p/"cold.db")).build(REPO,root,target)
            self.assertEqual(result["root_digest"],cold["root_digest"])
            self.assertEqual((result["delta_parsed"],result["delta_reused"],result["delta_deleted_files"]),(2,128,1))
            self.assertEqual(result["delta_source_bytes"],len((root/"p00001.py").read_bytes())+len((root/"added.py").read_bytes()))
