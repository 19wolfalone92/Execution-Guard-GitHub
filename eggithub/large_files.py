"""Bounded streaming classification of oversized Git text blobs.
No raw content returned, no archive expansion, no binary model parsing."""
import codecs,hashlib,subprocess,time,os,selectors
from pathlib import PurePosixPath
from .core import GuardError,require_sha
TEXT={".py",".kt",".kts",".java",".js",".mjs",".cjs",".ts",".tsx",".xml",".json",".yaml",".yml",".sql",".gradle",".md",".txt",".csv",".jsonl"}
BINARY={".apk",".aab",".jar",".zip",".gz",".tar",".7z",".bin",".pt",".pth",".gguf",".safetensors",".onnx",".parquet",".png",".jpg",".webp",".mp4",".wav"}
DATA={".csv",".jsonl",".parquet"}
LIMIT=8*1024*1024
def classify(root,path,blob,size):
    require_sha(blob)
    if type(size)is not int or size<0:raise GuardError("invalid size")
    ext=PurePosixPath(path).suffix.lower()
    result={"path":path,"blob":blob,"size":size,"classification":"dataset_candidate" if ext in DATA else "binary_or_archive_candidate" if ext in BINARY else "text_candidate" if ext in TEXT else "unknown",
        "classification_basis":"extension only","streamed":False,"bytes_read":0,"encoding":"unknown","syntax_complete":False}
    if ext not in TEXT or size>LIMIT:
        result["reason"]="non_text_or_unknown" if ext not in TEXT else "stream_budget";return result
    h=hashlib.sha1(("blob "+str(size)+"\0").encode());decoder=codecs.getincrementaldecoder("utf-8")("strict")
    valid=True;lines=0;n=0;started=time.monotonic()
    try:
        p=subprocess.Popen(["git","-C",str(root),"cat-file","blob",blob],stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
        try:
            # File size is bounded by verified tree metadata; stream at most size+1 bytes.
            with selectors.DefaultSelector() as selector:
                selector.register(p.stdout,selectors.EVENT_READ)
                while True:
                    remaining=30-(time.monotonic()-started)
                    if remaining<=0 or not selector.select(remaining):raise GuardError("large blob deadline")
                    data=os.read(p.stdout.fileno(),65536)
                    if not data:break
                    n+=len(data)
                    if n>size or time.monotonic()-started>30:raise GuardError("large blob budget exceeded")
                    h.update(data);lines+=data.count(b"\n")
                    if valid:
                        try:
                            decoder.decode(data)
                            if b"\0" in data:valid=False
                        except UnicodeError:valid=False
            if valid:
                try:decoder.decode(b"",final=True)
                except UnicodeError:valid=False
            if p.wait(timeout=5)!=0 or n!=size or h.hexdigest()!=blob:raise GuardError("large blob identity mismatch")
        finally:
            if p.poll() is None:p.kill();p.wait()
            p.stdout.close()
    except (OSError,subprocess.SubprocessError):raise GuardError("large blob read failed") from None
    result.update(streamed=True,bytes_read=n,encoding="utf-8" if valid else "not_strict_utf8_or_nul",
                  newline_count=lines,reason="metadata_only; full AST exceeds configured source limit")
    return result
