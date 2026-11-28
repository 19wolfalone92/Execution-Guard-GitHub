import tempfile,unittest,subprocess,gzip
from pathlib import Path
from eggithub.durable import Ledger
from eggithub.segmented import SegmentedIndex
from eggithub.stored_index import StoredIndexReader
from eggithub.state_backup import backup
from eggithub.index_transport import seal,openssl
from eggithub.core import GuardError
from tests.test_segmented import make,cmd
REPO="fixture/scalable"
class StoredTests(unittest.TestCase):
    def test_portable_and_ciphertext(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t);git=root/"repo";a=make(git,3);ix=SegmentedIndex(Ledger(root/"state.db"));r=ix.build(REPO,git,a)
            dest=root/"backup.db";b=backup(ix.ledger,dest)
            x=StoredIndexReader(dest,REPO,a,ix.version,b["sha256"])
            self.assertEqual(x.summary(REPO,a),ix.summary(REPO,a))
            self.assertEqual(x.relevant("f00001")["definition_count"],1)
            with self.assertRaises(GuardError):x.search("other/repo",a,"f")
            with self.assertRaises(GuardError):x.build(REPO,git,a)
            with self.assertRaises(GuardError):StoredIndexReader(dest,REPO,a,ix.version,"0"*64)
            cert=root/"cert.pem";key=root/"key.pem"
            openssl("req","-x509","-newkey","rsa:2048","-nodes","-days",1,"-keyout",key,"-out",cert,"-subj","/CN=qualification fixture")
            fp=openssl("x509","-in",cert,"-noout","-fingerprint","-sha256").decode().split("=")[-1].strip().replace(":","").lower()
            tree=cmd(git,"rev-parse",a+"^{tree}")
            with self.assertRaises(GuardError):seal(dest,cert,root/"out",REPO,1,"main",a,tree,ix.version,r["root_digest"],"0"*64)
            record=seal(dest,cert,root/"out",REPO,1,"main",a,tree,ix.version,r["root_digest"],fp)
            sealed=root/"out"/record["ciphertext"];decrypted=root/"dec.gz"
            openssl("cms","-decrypt","-binary","-inform","DER","-in",sealed,"-recip",cert,"-inkey",key,"-out",decrypted)
            self.assertEqual(gzip.decompress(decrypted.read_bytes()),dest.read_bytes())
            tampered=bytearray(sealed.read_bytes());tampered[-10]^=1;sealed.write_bytes(tampered)
            with self.assertRaises(GuardError):openssl("cms","-decrypt","-binary","-inform","DER","-in",sealed,"-recip",cert,"-inkey",key,"-out",decrypted)
