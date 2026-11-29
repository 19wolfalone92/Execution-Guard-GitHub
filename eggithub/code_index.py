"""Bounded Python AST index of explicitly configured local Git objects, never worktree files."""
import ast
import hashlib
import json
import re
import subprocess
import sys
import time
from pathlib import PurePosixPath
from .core import GuardError, require_sha

VERSION="py-ast-2:"+sys.version.split()[0]
MAX_FILES=512
MAX_BYTES=4*1024*1024
MAX_FILE=128*1024
def sha(data): return hashlib.sha256(data).hexdigest()
def packed(value): return json.dumps(value,sort_keys=True,separators=(",",":"),ensure_ascii=False)
def git(root,*args):
    try:
        p=subprocess.run(["git","-C",str(root),*args],capture_output=True,check=True,timeout=10)
        if len(p.stdout)>MAX_BYTES: raise GuardError("Git output budget exceeded")
        return p.stdout
    except (subprocess.SubprocessError,OSError): raise GuardError("Git object read failed") from None
def module(path):
    return path.removesuffix(".py").removesuffix("/__init__").replace("/",".")
def parse(path,raw):
    try:
        text=raw.decode("utf-8")
        tree=ast.parse(text,filename=path)
    except (UnicodeError,SyntaxError,RecursionError,ValueError):
        return {"symbols":[],"imports":[],"calls":[],"uncertain":True,"error":"parse_failed"}
    symbols=[]; imports=set(); calls=[]; uncertain=False
    class Visitor(ast.NodeVisitor):
        def __init__(self):self.stack=[]
        def definition(self,n,kind):
            name=".".join(self.stack+[n.name])
            symbols.append({"name":name,"kind":kind,"start":min([n.lineno]+[x.lineno for x in n.decorator_list]),"end":n.end_lineno,
                            "branches":sum(isinstance(x,(ast.If,ast.For,ast.While,ast.Try,ast.Match,ast.BoolOp)) for x in ast.walk(n))})
            self.stack.append(n.name);self.generic_visit(n);self.stack.pop()
        def visit_ClassDef(self,n):self.definition(n,"class")
        def visit_FunctionDef(self,n):self.definition(n,"function")
        visit_AsyncFunctionDef=visit_FunctionDef
        def visit_Import(self,n):
            imports.update(x.name for x in n.names)
        def visit_ImportFrom(self,n):
            base=n.module or ""
            if n.level:
                pkg=module(path).split(".")
                if not path.endswith("/__init__.py"):pkg=pkg[:-1]
                if n.level>len(pkg): return
                base=".".join(pkg[:len(pkg)-n.level+1]+([base] if base else []))
            if base:imports.add(base)
            for x in n.names:
                if base and x.name!="*":imports.add(base+"."+x.name)
        def visit_Call(self,n):
            nonlocal uncertain
            if isinstance(n.func,ast.Name):
                name=n.func.id
                if name in {"getattr","setattr","eval","exec","__import__","globals","locals","import_module"}:uncertain=True
            elif isinstance(n.func,ast.Attribute):
                name=n.func.attr
                if name in {"import_module","getattr","exec_module"}:uncertain=True
            else:
                name="<dynamic>";uncertain=True
            calls.append({"name":name,"line":n.lineno,"caller":".".join(self.stack)})
            self.generic_visit(n)
    try: Visitor().visit(tree)
    except RecursionError:return {"symbols":[],"imports":[],"calls":[],"uncertain":True,"error":"depth_limit"}
    return {"symbols":symbols,"imports":sorted(imports),"calls":calls,"uncertain":uncertain,"error":None}
class CodeIndex:
    def __init__(self,ledger,multilingual=False):
        self.ledger=ledger
        self.multi=None
        self.version=VERSION
        if multilingual:
            from . import multilingual as multi
            self.multi=multi
            self.version=VERSION+"|multi-1|"+multi.versions()
        with ledger.tx() as db:
            db.execute("CREATE TABLE IF NOT EXISTS code_snapshot_v2(repo TEXT,commit_sha TEXT,version TEXT,manifest TEXT,digest TEXT,PRIMARY KEY(repo,commit_sha,version))")
            db.execute("CREATE TABLE IF NOT EXISTS code_ast(repo TEXT,path TEXT,blob TEXT,version TEXT,body TEXT,digest TEXT,PRIMARY KEY(repo,path,blob,version))")
    def build(self,repo,root,commit):
        require_sha(commit)
        if git(root,"rev-parse","--verify",commit+"^{commit}").decode().strip()!=commit:raise GuardError("commit mismatch")
        start=time.perf_counter();cpu=time.process_time()
        tree=git(root,"ls-tree","-r","-z",commit)
        files={}
        for entry in tree.split(b"\0"):
            if not entry:continue
            meta,path=entry.split(b"\t",1)
            mode,kind,blob=meta.decode().split()
            path=path.decode("utf-8")
            if len(path)>512 or len(files)>=MAX_FILES:raise GuardError("tree budget")
            files[path]={"blob":blob,"mode":mode,"kind":kind}
        parsed=reused=total=ast_bytes=0
        with self.ledger.tx() as db:
            for path,item in files.items():
                if (not path.endswith(".py") and not (self.multi and self.multi.supports(path))) or item["mode"] not in ("100644","100755"):continue
                blob=item["blob"]
                if not re.fullmatch(r"[a-f0-9]{40}",blob):raise GuardError("unsupported Git object hash")
                row=db.execute("SELECT body,digest FROM code_ast WHERE repo=? AND path=? AND blob=? AND version=?",(repo,path,blob,self.version)).fetchone()
                if row and sha(row["body"].encode())==row["digest"]:
                    reused+=1; data=json.loads(row["body"])
                else:
                    size=int(git(root,"cat-file","-s",blob))
                    if size>MAX_FILE or total+size>MAX_BYTES:raise GuardError("source budget exceeded")
                    raw=git(root,"cat-file","blob",blob);total+=len(raw)
                    if len(raw)!=size:raise GuardError("object size mismatch")
                    if path.endswith(".py"):
                        data=parse(path,raw)
                        data["language"]="python"
                    else:
                        try:data=self.multi.parse(path,raw)
                        except UnicodeError:data={"symbols":[],"imports":[],"calls":[],"uncertain":True,"error":"invalid_utf8","language":"unknown"}
                    parsed+=1
                    body=packed(data)
                    if len(body.encode())>MAX_FILE*4:raise GuardError("AST budget exceeded")
                    db.execute("INSERT OR REPLACE INTO code_ast VALUES (?,?,?,?,?,?)",(repo,path,blob,self.version,body,sha(body.encode())))
                ast_bytes+=len(packed(data).encode())
                if ast_bytes>8*MAX_BYTES:raise GuardError("total AST budget exceeded")
                item["parsed"]=True
            manifest=packed(files)
            db.execute("INSERT OR REPLACE INTO code_snapshot_v2 VALUES (?,?,?,?,?)",(repo,commit,self.version,manifest,sha(manifest.encode())))
        return {"commit":commit,"files":len(files),"parsed":parsed,"reused":reused,"source_bytes_read":total,
                "wall_seconds":time.perf_counter()-start,"cpu_seconds":time.process_time()-cpu,"parser":self.version,
                "scope":"Python AST plus optional pinned syntax parsers; unresolved bindings" if self.multi else "Python AST; other Git paths indexed by metadata only"}
    def load(self,repo,commit):
        require_sha(commit)
        with self.ledger.tx() as db:
            row=db.execute("SELECT manifest,digest FROM code_snapshot_v2 WHERE repo=? AND commit_sha=? AND version=?",(repo,commit,self.version)).fetchone()
            if not row:raise GuardError("snapshot not found")
            if sha(row["manifest"].encode())!=row["digest"]:raise GuardError("snapshot integrity failure")
            manifest=json.loads(row["manifest"])
            for path,item in manifest.items():
                if not item.get("parsed"):continue
                rec=db.execute("SELECT body,digest FROM code_ast WHERE repo=? AND path=? AND blob=? AND version=?",(repo,path,item["blob"],self.version)).fetchone()
                if not rec or sha(rec["body"].encode())!=rec["digest"]:raise GuardError("index integrity failure")
                item["ast"]=json.loads(rec["body"])
            return manifest
    def search(self,repo,commit,name,offset=0,limit=20):
        if not isinstance(name,str) or not 1<=len(name)<=128 or type(offset) is not int or offset<0 or type(limit) is not int or not 1<=limit<=50:raise GuardError("invalid symbol query")
        items=[]
        for path,item in sorted(self.load(repo,commit).items()):
            for symbol in item.get("ast",{}).get("symbols",[]):
                if name.casefold() in symbol["name"].casefold():items.append({"path":path,"blob":item["blob"],**symbol})
        return {"commit":commit,"total":len(items),"items":items[offset:offset+limit],"next_offset":offset+limit if offset+limit<len(items) else None}
    def extract(self,repo,root,commit,path,name):
        item=self.load(repo,commit).get(path,{})
        matches=[s for s in item.get("ast",{}).get("symbols",[]) if s["name"]==name]
        if len(matches)!=1:raise GuardError("symbol missing or ambiguous")
        s=matches[0]
        raw=git(root,"cat-file","blob",item["blob"])
        lines=raw.decode("utf-8").splitlines(keepends=True)
        snippet=raw[s["start_byte"]:s["end_byte"]].decode("utf-8") if "start_byte" in s else "".join(lines[s["start"]-1:s["end"]])
        if len(snippet.encode())>16384:raise GuardError("symbol exceeds response budget")
        return {"commit":commit,"path":path,"blob":item["blob"],"symbol":s,"source":snippet,
                "source_bytes":len(raw),"snippet_bytes":len(snippet.encode()),"untrusted_source":True}
    def impact(self,repo,base,target):
        old,new=self.load(repo,base),self.load(repo,target)
        changed=sorted(p for p in set(old)|set(new) if old.get(p,{}).get("blob")!=new.get(p,{}).get("blob") or old.get(p,{}).get("mode")!=new.get(p,{}).get("mode"))
        reverse={}
        for snapshot in (old,new):
            mods={module(p):p for p,x in snapshot.items() if "ast" in x}
            for p,x in snapshot.items():
                for imp in x.get("ast",{}).get("imports",[]):
                    for m,source in mods.items():
                        if imp==m or imp.startswith(m+"."):reverse.setdefault(source,set()).add(p)
        candidates=set()
        if self.multi:
            for snapshot in (old,new):
                for src,dependent,kind in self.multi.candidate_edges(snapshot):
                    reverse.setdefault(src,set()).add(dependent)
                    candidates.add((src,dependent,kind))
        affected=set(changed)
        pending=list(changed)
        while pending:
            for p in reverse.get(pending.pop(),()):
                if p not in affected:affected.add(p);pending.append(p)
        tests=sorted(p for p in new if re.fullmatch(r"tests/(?:test_[A-Za-z0-9_]+)\.py",p))
        targeted=sorted(set(tests)&affected)
        reasons=[]
        if changed:reasons.append("production coverage mapping not qualified")
        if any(p not in old or p not in new or not p.endswith(".py") for p in changed):reasons.append("structural or non-Python change")
        if any(x.get("ast",{}).get("uncertain") or x.get("ast",{}).get("error") for x in new.values() if x.get("parsed")):reasons.append("dynamic or incomplete analysis")
        if changed and not targeted:reasons.append("no proven test mapping")
        # No production project has an approved coverage policy yet. Always full for release.
        return {"base":base,"target":target,"changed":changed,"affected":sorted(affected),"candidate_tests":targeted,
                "required_mode":"FULL","reasons":reasons+["production qualification requires full regression; static graph is incomplete"],
                "confidence":"heuristic","all_test_modules":tests,"candidate_edge_count":len(candidates)}
