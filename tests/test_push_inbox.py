import tempfile,unittest,json,hmac,hashlib
from pathlib import Path
from eggithub.durable import Ledger
from eggithub.segmented import SegmentedIndex
from eggithub.index_sync import Synchronizer
from eggithub.push_inbox import PushInbox
from eggithub.core import GuardError
class InboxTests(unittest.TestCase):
    def test_hmac_replay_order_revocation(self):
        with tempfile.TemporaryDirectory() as t:
            l=Ledger(Path(t)/"db");clock=lambda:1000
            s=Synchronizer(l,SegmentedIndex(l),None,clock=clock)
            s.configure("fixture/repo",1,"main",2000)
            secret=b"x"*32;i=PushInbox(l,secret,clock)
            p={"repository":{"full_name":"fixture/repo","id":1},"ref":"refs/heads/main","before":"a"*40,"after":"b"*40,"forced":False,"deleted":False}
            def send(payload,key="delivery-1",sig=None):
                b=json.dumps(payload).encode()
                return i.accept(b,sig or "sha256="+hmac.new(secret,b,hashlib.sha256).hexdigest(),key,"push")
            self.assertEqual(send(p)["status"],"HINT_ACCEPTED")
            self.assertEqual(send(p)["status"],"DUPLICATE")
            with self.assertRaises(GuardError):send({**p,"after":"c"*40})
            with self.assertRaises(GuardError):send(p,"delivery-2","sha256="+"0"*64)
            self.assertEqual(send({**p,"before":"b"*40,"after":"a"*40,"forced":True},"delivery-3")["status"],"HINT_ACCEPTED")
            self.assertIsNone(s.status("fixture/repo","main")["head"])
            s.revoke("fixture/repo","main",1)
            with self.assertRaises(GuardError):send(p,"delivery-4")
