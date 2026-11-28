"""Resumable, segmented immutable Git index. One operator-owned SQLite volume.
No checkout or execution of indexed code. Published snapshots only; bounded pages.
"""
import hashlib
import json
import re
import subprocess
import time
import resource
from .core import GuardError,require_sha,REPO
from .code_index import CodeIndex,git,packed,sha,parse,MAX_FILE,module

SEGMENT=64
MAX_FILES=20000
MAX_TREE_BYTES=8*1024*1024
MAX_BODY=512*1024
MAX_DISK=1024*1024*1024
MAX_SEGMENT_BYTES=SEGMENT*MAX_FILE
def tree_batches(root,commit):
    # Stream NUL-delimited entries; at most 64 file descriptors held per batch.
    import tempfile
    with tempfile.TemporaryFile() as out:
        try:
            subprocess.run(["git","-C",str(root),"ls-tree","-r","-l","-z",commit],stdout=out,stderr=subprocess.DEVNULL,check=True,timeout=30)
        except (OSError,subprocess.SubprocessError):raise GuardError("tree enumeration failed") from None
        if out.tell()>MAX_TREE_BYTES:raise GuardError("tree byte budget")
        out.seek(0);tail=b"";batch=[];count=0
        while True:
            chunk=out.read(65536)
            if not chunk:break
            records=(tail+chunk).split(b"\0");tail=records.pop()
            for entry in records:
                meta,path=entry.split(b"\t",1)
                mode,kind,blob,size=meta.decode().split()
                path=path.decode("utf-8")
                count+=1
                if count>MAX_FILES or len(path.encode())>1024:raise GuardError("tree entry budget")
                require_sha(blob)
                batch.append((path,mode,kind,blob,int(size) if size!="-" else -1))
                if len(batch)==SEGMENT:yield batch;batch=[]
        if tail:raise GuardError("incomplete tree output")
        if batch:yield batch
def read_blobs(root,entries):
    sizes={blob:size for _,_,_,blob,size in entries}
    if not sizes:return {}
    if sum(sizes.values())>MAX_SEGMENT_BYTES:raise GuardError("blob batch budget")
    try:
        p=subprocess.run(["git","-C",str(root),"cat-file","--batch"],input=("\n".join(sizes)+"\n").encode(),capture_output=True,check=True,timeout=30)
    except (OSError,subprocess.SubprocessError):raise GuardError("blob batch failed") from None
    if len(p.stdout)>MAX_SEGMENT_BYTES+len(sizes)*128:raise GuardError("blob output budget")
    result={};pos=0
    for blob,size in sizes.items():
        end=p.stdout.index(b"\n",pos)
        header=p.stdout[pos:end].decode().split()
        if header!=[blob,"blob",str(size)]:raise GuardError("Git blob header mismatch")
        start=end+1;end=start+size
        data=p.stdout[start:end]
        if len(data)!=size or p.stdout[end:end+1]!=b"\n":raise GuardError("Git blob length mismatch")
        if hashlib.sha1(("blob "+str(size)+"\0").encode()+data).hexdigest()!=blob:raise GuardError("Git blob identity mismatch")
        result[blob]=data;pos=end+1
    if pos!=len(p.stdout):raise GuardError("unexpected Git batch output")
    return result

class SegmentedIndex(CodeIndex):
    def __init__(self,ledger,multilingual=False):
        super().__init__(ledger,multilingual)
        self.version+="|segmented-1"
        with ledger.tx() as db:
            db.execute("CREATE TABLE IF NOT EXISTS seg_snap(repo TEXT,sha TEXT,version TEXT,state TEXT,total INTEGER,root_digest TEXT,PRIMARY KEY(repo,sha,version))")
            db.execute("CREATE TABLE IF NOT EXISTS seg_part(repo TEXT,sha TEXT,version TEXT,part INTEGER,digest TEXT,n INTEGER,PRIMARY KEY(repo,sha,version,part))")
            db.execute("""CREATE TABLE IF NOT EXISTS seg_file(repo TEXT,sha TEXT,version TEXT,path TEXT,part INTEGER,blob TEXT,mode TEXT,kind TEXT,size INTEGER,
              status TEXT,body_digest TEXT,PRIMARY KEY(repo,sha,version,path))""")
            db.execute("CREATE INDEX IF NOT EXISTS seg_file_part ON seg_file(repo,sha,version,part)")
    def key(self,repo,commit):
        if not isinstance(repo,str) or not REPO.fullmatch(repo):raise GuardError("invalid index namespace")
        require_sha(commit)
        return (repo.lower(),commit,self.version)
    def state(self,key,db):
        r=db.execute("SELECT * FROM seg_snap WHERE repo=? AND sha=? AND version=?",key).fetchone()
        if not r or r["state"]!="READY":raise GuardError("snapshot not published")
        return r
    def rows(self,db,key,part):
        return db.execute("""SELECT f.*,a.body,a.digest FROM seg_file f LEFT JOIN code_ast a ON
         a.repo=f.repo AND a.path=f.path AND a.blob=f.blob AND a.version=f.version
         WHERE f.repo=? AND f.sha=? AND f.version=? AND f.part=? ORDER BY f.path""",(*key,part))
    def check_part(self,db,key,part,expected=None):
        meta=db.execute("SELECT * FROM seg_part WHERE repo=? AND sha=? AND version=? AND part=?",(*key,part)).fetchone()
        if meta is None:return None
        records=[]
        for r in self.rows(db,key,part):
            if r["status"]=="PARSED" and (r["body"] is None or r["digest"]!=r["body_digest"] or sha(r["body"].encode())!=r["body_digest"]):raise GuardError("segment AST integrity failure")
            records.append([r[x] for x in ("path","mode","kind","blob","size","status","body_digest")])
        if len(records)!=meta["n"] or sha(packed(records).encode())!=meta["digest"]:raise GuardError("segment integrity failure")
        if expected is not None and [tuple(x[:5]) for x in records]!=sorted(expected):raise GuardError("segment tree mismatch")
        return meta["digest"]
    def build(self,repo,root,commit,max_segments=None):
        key=self.key(repo,commit);repo=key[0]
        if max_segments is not None and (type(max_segments)is not int or not 1<=max_segments<=400):raise GuardError("invalid segment allowance")
        if git(root,"rev-parse","--verify",commit+"^{commit}").decode().strip()!=commit:raise GuardError("commit mismatch")
        start=time.perf_counter();cpu=time.process_time();parsed=reused=read=processed=resumed=total=0
        manifest=hashlib.sha256()
        with self.ledger.tx() as db:
            db.execute("INSERT OR IGNORE INTO seg_snap VALUES (?,?,?,'BUILDING',0,NULL)",key)
        for part,batch in enumerate(tree_batches(root,commit)):
            if time.perf_counter()-start>180:raise GuardError("index time budget; resume allowed")
            with self.ledger.tx() as db:
                prior=self.check_part(db,key,part,batch)
                if prior:
                    resumed+=1
                    reused+=db.execute("SELECT count(*) FROM seg_file WHERE repo=? AND sha=? AND version=? AND part=? AND status='PARSED'",(*key,part)).fetchone()[0]
                    manifest.update(bytes.fromhex(prior));total+=len(batch);continue
                if max_segments is not None and processed>=max_segments:
                    return {"commit":commit,"state":"BUILDING","processed_segments":processed,"resumed_segments":resumed,"files":total,
                        "parsed":parsed,"reused":reused,"source_bytes_read":read,"wall_seconds":time.perf_counter()-start,
                        "cpu_seconds":time.process_time()-cpu,"peak_rss_kib":resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                        "parser":self.version,"root_digest":None,"scope":"bounded segmented syntax; not compiler semantic binding"}
                # Each segment is atomically committed; concurrent builders serialize through Ledger.
                missing=[];items=[]
                for path,mode,kind,blob,size in batch:
                    status="PARSED"
                    if mode not in ("100644","100755") or kind!="blob":status="NON_REGULAR"
                    elif not(path.endswith(".py") or (self.multi and self.multi.supports(path))):status="UNSUPPORTED"
                    elif not 0<=size<=MAX_FILE:status="OVERSIZE"
                    digest=None
                    if status=="PARSED":
                        row=db.execute("SELECT body,digest FROM code_ast WHERE repo=? AND path=? AND blob=? AND version=?",(repo,path,blob,self.version)).fetchone()
                        if row and sha(row["body"].encode())==row["digest"]:digest=row["digest"];reused+=1
                        else:missing.append((path,mode,kind,blob,size))
                    items.append([path,mode,kind,blob,size,status,digest])
                blobs=read_blobs(root,missing);read+=sum(map(len,blobs.values()))
                for row in items:
                    path,mode,kind,blob,size,status,digest=row
                    if status=="PARSED" and digest is None:
                        raw=blobs[blob]
                        try:
                            if path.endswith(".py"):
                                data=parse(path,raw);data["language"]="python"
                            else:data=self.multi.parse(path,raw)
                        except (UnicodeError,RecursionError,GuardError):
                            data={"language":"unknown","symbols":[],"imports":[],"calls":[],"uncertain":True,"error":"parser_budget_or_encoding"}
                        body=packed(data)
                        if len(body.encode())>MAX_BODY:
                            row[5]="AST_OVERSIZE"
                        else:
                            digest=sha(body.encode());row[6]=digest
                            db.execute("INSERT OR REPLACE INTO code_ast VALUES(?,?,?,?,?,?)",(repo,path,blob,self.version,body,digest))
                            parsed+=1
                    db.execute("INSERT INTO seg_file VALUES(?,?,?,?,?,?,?,?,?,?,?)",(*key,path,part,blob,mode,kind,size,row[5],row[6]))
                digest=sha(packed(sorted(items)).encode())
                db.execute("INSERT INTO seg_part VALUES(?,?,?,?,?,?)",(*key,part,digest,len(batch)))
                if db.execute("PRAGMA page_count").fetchone()[0]*db.execute("PRAGMA page_size").fetchone()[0]>MAX_DISK:raise GuardError("index disk budget")
            manifest.update(bytes.fromhex(digest));total+=len(batch);processed+=1
        with self.ledger.tx() as db:
            actual=db.execute("SELECT count(*) FROM seg_file WHERE repo=? AND sha=? AND version=?",key).fetchone()[0]
            if actual!=total:raise GuardError("snapshot entry count mismatch")
            digest=manifest.hexdigest()
            current=db.execute("SELECT state,root_digest FROM seg_snap WHERE repo=? AND sha=? AND version=?",key).fetchone()
            if current["state"]=="READY" and current["root_digest"]!=digest:raise GuardError("snapshot root mismatch")
            db.execute("UPDATE seg_snap SET state='READY',total=?,root_digest=? WHERE repo=? AND sha=? AND version=?",(total,digest,*key))
        return {"commit":commit,"state":"READY","files":total,"parsed":parsed,"reused":reused,"source_bytes_read":read,"processed_segments":processed,"resumed_segments":resumed,
                "wall_seconds":time.perf_counter()-start,"cpu_seconds":time.process_time()-cpu,"peak_rss_kib":resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                "parser":self.version,"root_digest":digest,"scope":"bounded segmented syntax; not compiler semantic binding"}
    def iterate(self,repo,commit):
        key=self.key(repo,commit)
        with self.ledger.tx() as db:
            snap=self.state(key,db);manifest=hashlib.sha256();count=0
            for part in range((snap["total"]+SEGMENT-1)//SEGMENT):
                digest=self.check_part(db,key,part)
                if digest is None:raise GuardError("missing segment")
                manifest.update(bytes.fromhex(digest))
                for r in self.rows(db,key,part):
                    item={x:r[x] for x in ("blob","mode","kind","size","status")}
                    if r["status"]=="PARSED":item["ast"]=json.loads(r["body"]);item["parsed"]=True
                    count+=1;yield r["path"],item
            if count!=snap["total"] or manifest.hexdigest()!=snap["root_digest"]:raise GuardError("snapshot root mismatch")
    def summary(self,repo,commit):
        stats={"files":0,"parsed":0,"symbols":0,"parse_errors":0,"imports":0,"skips":{},"languages":{}}
        for path,item in self.iterate(repo,commit):
            stats["files"]+=1
            if "ast" not in item:
                s=item["status"];stats["skips"][s]=stats["skips"].get(s,0)+1;continue
            a=item["ast"];lang=a.get("language","python");stats["languages"][lang]=stats["languages"].get(lang,0)+1
            stats["parsed"]+=1;stats["symbols"]+=len(a.get("symbols",[]));stats["imports"]+=len(a.get("imports",[]));stats["parse_errors"]+=bool(a.get("error"))
        return {"repo":repo.lower(),"commit":commit,**stats,"scope":"syntax only; import count is not resolved graph"}
    def search(self,repo,commit,name,offset=0,limit=20):
        if not isinstance(name,str) or not 1<=len(name)<=128 or type(offset)is not int or offset<0 or type(limit)is not int or not 1<=limit<=50:raise GuardError("invalid symbol query")
        items=[];total=0
        for path,item in self.iterate(repo,commit):
            for s in item.get("ast",{}).get("symbols",[]):
                if name.casefold() in s.get("qualified_name",s["name"]).casefold():
                    if offset<=total<offset+limit:items.append({"path":path,"blob":item["blob"],**s})
                    total+=1
        return {"commit":commit,"total":total,"items":items,"next_offset":offset+limit if offset+limit<total else None}
    def extract(self,repo,root,commit,path,name):
        selected=None
        for p,item in self.iterate(repo,commit):
            if p==path:selected=item
        if not selected:raise GuardError("path absent")
        matches=[s for s in selected.get("ast",{}).get("symbols",[]) if s["name"]==name]
        if len(matches)!=1:raise GuardError("symbol missing or ambiguous")
        s=matches[0]
        raw=read_blobs(root,[(path,selected["mode"],"blob",selected["blob"],selected["size"])])[selected["blob"]]
        snippet=raw[s["start_byte"]:s["end_byte"]].decode() if "start_byte" in s else "".join(raw.decode().splitlines(keepends=True)[s["start"]-1:s["end"]])
        if len(snippet.encode())>16384:raise GuardError("symbol response budget")
        return {"commit":commit,"path":path,"blob":selected["blob"],"symbol":s,"source":snippet,"source_bytes":len(raw),"snippet_bytes":len(snippet.encode()),"untrusted_source":True}
    def load(self,repo,commit):
        # Legacy consumers may request a small complete manifest; never materialize large AST sets.
        result={}
        for path,item in self.iterate(repo,commit):
            if len(result)>=512:raise GuardError("use paginated segmented retrieval")
            result[path]=item
        return result
    def impact(self,repo,base,target):
        # Keep only path metadata and bounded import prefixes, not AST bodies.
        def compact(commit):
            files={};imports={}
            for path,item in self.iterate(repo,commit):
                files[path]=(item["blob"],item["mode"])
                if path.endswith(".py"):imports[path]=item.get("ast",{}).get("imports",[])
            return files,imports
        a,ai=compact(base);b,bi=compact(target)
        changed=sorted(p for p in set(a)|set(b) if a.get(p)!=b.get(p))
        reverse={}
        for imports in (ai,bi):
            mods={module(p):p for p in imports}
            for p,specs in imports.items():
                for spec in specs:
                    parts=spec.split(".")
                    for i in range(1,len(parts)+1):
                        src=mods.get(".".join(parts[:i]))
                        if src:reverse.setdefault(src,set()).add(p)
        affected=set(changed);todo=list(changed)
        while todo:
            for p in reverse.get(todo.pop(),()):
                if p not in affected:affected.add(p);todo.append(p)
        return {"base":base,"target":target,"changed":changed[:200],"changed_count":len(changed),"affected":sorted(affected)[:200],"affected_count":len(affected),
                "candidate_tests":sorted(p for p in affected if p.startswith("tests/"))[:100],"required_mode":"FULL",
                "confidence":"partial Python candidate graph; non-Python cross-segment binding unresolved","reasons":["mandatory FULL; incomplete static dependency model"]}
