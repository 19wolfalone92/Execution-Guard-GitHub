import unittest,tempfile
from pathlib import Path
from tests.test_segmented import make,commit,cmd
from eggithub.large_files import classify,LIMIT
class LargeTests(unittest.TestCase):
    def test_stream_and_skip(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t)/"r";make(root,1)
            data=("x=1\n"*50000).encode();(root/"large.py").write_bytes(data)
            (root/"model.gguf").write_bytes(b"x"*200000)
            (root/"bad.py").write_bytes(b"x"*200000+b"\xff")
            sha=commit(root)
            def examine(p):
                blob=cmd(root,"rev-parse",sha+":"+p)
                return classify(root,p,blob,(root/p).stat().st_size)
            a=examine("large.py");self.assertEqual((a["bytes_read"],a["encoding"],a["newline_count"]),(200000,"utf-8",50000))
            self.assertEqual(examine("model.gguf")["bytes_read"],0)
            self.assertEqual(examine("bad.py")["encoding"],"not_strict_utf8_or_nul")
            self.assertEqual(classify(root,"x.py","a"*40,LIMIT+1)["reason"],"stream_budget")
