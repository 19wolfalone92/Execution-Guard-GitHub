"""Operator-provisioned, verified index catalog and bounded context retrieval.
Catalog and database directory are trusted deployment inputs, never MCP parameters.
No Library API is presumed to exist on the server. No source code is executed.
"""
import base64,hashlib,json,re,stat,time,uuid
from pathlib import Path,PurePosixPath
from urllib.parse import quote
from .core import GuardError,REPO,require_sha,safe_branch
from .code_index import packed,sha,module,MAX_FILE
from .stored_index import StoredIndexReader
from .segmented import SEGMENT,MAX_FILES
from .governor import Governor
MAX_DB=512*1024*1024
MAX_CATALOG=128*1024
def hex64(s):
    if not isinstance(s,str) or not re.fullmatch(r"[a-f0-9]{64}",s):raise GuardError("invalid digest")
    return s
def path_ok(p):
    return isinstance(p,str) and 0<len(p.encode())<=1024 and not p.startswith("/") and "\\" not in p and not any(x in ("",".","..") for x in p.split("/")) and not any(ord(c)<32 for c in p)
def wire(v):return packed(v).encode("utf-8")
class IndexCatalog:
    def __init__(self,path,root,expected_digest,allowed):
        self.root=Path(root).resolve(strict=True)
        with open(path,"rb") as f:raw=f.read(MAX_CATALOG+1)
        if len(raw)>MAX_CATALOG or sha(raw)!=hex64(expected_digest):raise GuardError("catalog size or digest mismatch")
        try:doc=json.loads(raw)
        except (ValueError,RecursionError):raise GuardError("catalog format") from None
        rows=doc.get("projects") if isinstance(doc,dict) else None
        if not isinstance(rows,list) or not 1<=len(rows)<=64:raise GuardError("catalog project limit")
        self.records={};self.digest=expected_digest
        for r in rows:
            if not isinstance(r,dict):raise GuardError("invalid catalog record")
            repo=r.get("repo");rid=r.get("repository_id");branch=r.get("branch");commit=require_sha(r.get("commit"))
            if not isinstance(repo,str) or not REPO.fullmatch(repo) or type(rid)is not int or rid<1 or not safe_branch(branch):raise GuardError("invalid catalog identity")
            repo=repo.lower();key=(repo,branch)
            if key in self.records:raise GuardError("duplicate branch")
            if allowed.get(repo)!=(rid,branch):continue
            filename=r.get("database")
            if filename!=str(rid)+"-"+commit+".db":raise GuardError("database name mismatch")
            if type(r.get("db_bytes")) is not int or not 0<r["db_bytes"]<=MAX_DB:raise GuardError("database budget")
            hex64(r.get("db_sha256"));hex64(r.get("root_digest"));require_sha(r.get("git_tree"))
            parser=r.get("parser")
            if not isinstance(parser,str) or not 1<=len(parser)<=512:raise GuardError("parser identity")
            self.records[key]={**r,"repo":repo}
        if not self.records:raise GuardError("no authorized catalog records")
    def record(self,repo,branch,commit):
        require_sha(commit)
        if not isinstance(repo,str) or not safe_branch(branch):raise GuardError("invalid context target")
        r=self.records.get((repo.lower(),branch))
        if not r or r["commit"]!=commit:raise GuardError("catalog target missing or stale")
        return dict(r)
    def load(self,repo,branch,commit):
        r=self.record(repo,branch,commit)
        p=self.root/r["database"]
        try:s=p.lstat()
        except OSError:raise GuardError("index file absent") from None
        if any(Path(str(p)+ext).exists() for ext in ("-wal","-shm","-journal")):raise GuardError("unexpected database sidecar")
        if not stat.S_ISREG(s.st_mode) or p.resolve().parent!=self.root or s.st_size!=r["db_bytes"]:raise GuardError("index path or size mismatch")
        reader=StoredIndexReader(p,r["repo"],commit,r["parser"],r["db_sha256"])
        with reader.ledger.tx() as db:
            if reader.state(reader.key(r["repo"],commit),db)["root_digest"]!=r["root_digest"]:raise GuardError("index root mismatch")
        return r,reader
def live_identity(api,r):
    base=api.base(r["repo"])
    obj=api.call("GET",base)
    if obj.get("id")!=r["repository_id"] or str(obj.get("full_name","")).lower()!=r["repo"] or obj.get("private") is not False:
        raise GuardError("repository identity or public-read policy denied")
def check_head(api,r):
    ref=api.call("GET",api.base(r["repo"])+"/git/ref/heads/"+quote(r["branch"],safe="/"))
    if ref.get("ref")!="refs/heads/"+r["branch"] or ref.get("object",{}).get("sha")!=r["commit"]:raise GuardError("branch moved; synchronization required")
def snippet(api,r,d,offset=0):
    path=d["path"]
    if not path_ok(path):raise GuardError("unsafe indexed path")
    psi=d.get("provenance")=="official Kotlin PSI syntax" and str(d.get("parser_fingerprint", "")).startswith("kotlin-psi-1:")
    source_limit=2*1024*1024 if psi else MAX_FILE
    # For verified PSI ranges use the immutable Git blob endpoint, including files
    # above the Contents API inline-data limit. The enclosing catalog is trusted;
    # actual bytes are still checked against the indexed Git blob below.
    if psi:
        require_sha(d["blob"])
        data=api.call("GET",api.base(r["repo"])+"/git/blobs/"+d["blob"])
    else:
        data=api.call("GET",api.base(r["repo"])+"/contents/"+quote(path,safe="/")+"?ref="+r["commit"])
    if (not psi and data.get("type")!="file") or data.get("sha")!=d["blob"] or data.get("encoding")!="base64" or type(data.get("size")) is not int or not 0<=data["size"]<=source_limit:
        raise GuardError("source identity or budget")
    encoded=data.get("content")
    if not isinstance(encoded,str) or len(encoded)>2*source_limit:raise GuardError("source encoding budget")
    try:raw=base64.b64decode("".join(encoded.split()),validate=True)
    except (ValueError,TypeError):raise GuardError("source encoding") from None
    if len(raw)!=data["size"] or hashlib.sha1(("blob "+str(len(raw))+"\0").encode()+raw).hexdigest()!=d["blob"]:raise GuardError("source blob mismatch")
    if "start_byte" in d:
        a,b=d["start_byte"],d["end_byte"]
        if not 0<=a<b<=len(raw):raise GuardError("invalid byte range")
        fragment=raw[a:b]
    else:
        lines=raw.decode("utf-8").splitlines(keepends=True)
        a,b=d["start"],d["end"]
        if not 1<=a<=b<=len(lines):raise GuardError("invalid line range")
        fragment="".join(lines[a-1:b]).encode("utf-8")
    if type(offset)is not int or not 0<=offset<len(fragment):raise GuardError("invalid symbol offset")
    if not psi and (offset or len(fragment)>8192):raise GuardError("symbol exceeds snippet budget")
    # UTF-8 safe window inside the authenticated symbol range. Never accept a raw
    # arbitrary blob offset. The returned continuation is relative to the symbol.
    if fragment[offset]&0xc0==0x80:raise GuardError("offset splits UTF-8 character")
    end=min(len(fragment),offset+8192)
    while end<len(fragment) and fragment[end]&0xc0==0x80:end-=1
    body=fragment[offset:end].decode("utf-8")
    return {"path":path,"blob":d["blob"],"name":d["name"],"symbol_id":d.get("symbol_id"),"source":body,"source_bytes":len(raw),"symbol_bytes":len(fragment),"offset":offset,"next_offset":end if end<len(fragment) else None,"complete":offset==0 and end==len(fragment),"untrusted_source":True}
def select_context(reader,names,paths,limit=24):
    if not isinstance(names,list) or not 1<=len(names)<=8 or any(not isinstance(n,str) or not 1<=len(n)<=128 for n in names):raise GuardError("symbol query budget")
    if not isinstance(paths,list) or len(paths)>8 or any(not path_ok(p) for p in paths):raise GuardError("path query budget")
    keys={n.casefold() for n in names};short={n.rsplit(".",1)[-1].casefold() for n in names}
    defs=[];refs=[];imports={};files={};tests=[];configs=[];errors=[];totals={"definitions":0,"references":0,"tests":0,"configs":0,"parse_errors":0,"skips":0,"files":0,"source_bytes":0}
    def add(items,value,count):
        totals[count]+=1
        if len(items)<limit:items.append(value)
    selected=set(paths);deadline=time.monotonic()+20;metadata_bytes=0
    for p,item in reader.iterate(reader.repo,reader.commit):
        if time.monotonic()>deadline:raise GuardError("context scan deadline")
        totals["files"]+=1
        if item["size"]>=0:totals["source_bytes"]+=item["size"]
        a=item.get("ast",{})
        if not a:totals["skips"]+=1
        if a.get("error"):add(errors,{"path":p,"error":a["error"]},"parse_errors")
        files[p]=(item["blob"],item["size"])
        imports[p]=[x for x in a.get("imports",[]) if isinstance(x,str)][:256]
        metadata_bytes+=len(p.encode())+sum(len(x.encode()) for x in imports[p])
        if metadata_bytes>8*1024*1024:raise GuardError("context metadata budget")
        for s in a.get("symbols",[]):
            if s["name"].casefold() in keys or s.get("qualified_name",s["name"]).casefold() in keys or s["name"].rsplit(".",1)[-1].casefold() in short:
                add(defs,{"path":p,"blob":item["blob"],**s},"definitions")
                if len(selected)<64:selected.add(p)
        for c in a.get("calls",[]):
            if c.get("name","").rsplit(".",1)[-1].casefold() in short:
                add(refs,{"path":p,"blob":item["blob"],"line":c.get("line"),"caller":c.get("caller")},"references")
    if any(p not in files for p in paths):raise GuardError("requested path absent")
    # Conservative candidate graph: Python module-prefix imports and explicit
    # class/module name tokens in imports. No same-package clique or semantic claim.
    targets={module(p):p for p in selected if p.endswith(".py")}
    stems={PurePosixPath(p).stem.casefold() for p in selected}
    direct=[];reverse=[];edge_count=0
    for p,specs in imports.items():
        if time.monotonic()>deadline:raise GuardError("context graph deadline")
        for spec in specs:
            tokens=set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*",spec.casefold()))
            matched=bool(stems.intersection(tokens)) or any(spec==m or spec.startswith(m+".") for m in targets)
            if matched and p not in selected:
                edge_count+=1
                if len(reverse)<limit and p not in reverse:reverse.append(p)
            if p in selected and len(direct)<limit:
                direct.append({"path":p,"import":spec})
        parts=PurePosixPath(p).parts
        is_test=any(x.lower() in {"test","tests","androidtest"} for x in parts) or PurePosixPath(p).name.startswith("test_") or "test" in PurePosixPath(p).stem.lower()
        if is_test and (p in reverse or p in selected or any(s in PurePosixPath(p).stem.lower() for s in stems if len(s)>=4)):add(tests,p,"tests")
        if PurePosixPath(p).name in {"AndroidManifest.xml","build.gradle","build.gradle.kts","settings.gradle","settings.gradle.kts","pyproject.toml","package.json","requirements.txt"}:
            add(configs,p,"configs")
    return {"definitions":defs,"candidate_references":refs,"direct_imports":direct,"reverse_candidates":reverse,"candidate_tests":tests,
        "configuration":configs,"parse_errors":errors,"counts":totals,"candidate_edge_count":edge_count,
        "required_tests":"FULL","limitations":["syntax candidates only; not compiler binding","results capped; counts retain omissions","missing source, tests and dynamic dependencies require FULL regression"]}
class EngineeringContext:
    def __init__(self,api,ledger,catalog,governor=None):
        self.api,self.catalog=api,catalog
        self.governor=governor or Governor(ledger)
    def get(self,repo,branch,commit,names,paths=None,budget=16384,include_source=False,previous=None,source_symbol_id=None,source_offset=0):
        if type(budget)is not int or not 4096<=budget<=49152 or type(include_source)is not bool:raise GuardError("context budget")
        if previous is not None:hex64(previous)
        if source_symbol_id is not None:hex64(source_symbol_id)
        if type(source_offset)is not int or source_offset<0 or source_offset>2*1024*1024 or (source_offset and not source_symbol_id) or (source_symbol_id and not include_source):raise GuardError("invalid source continuation")
        r=self.catalog.record(repo,branch,commit);self.api.base(repo)
        files=r.get("files",MAX_FILES)
        if type(files)is not int or not 0<=files<=MAX_FILES:raise GuardError("catalog file count")
        segments=(files+SEGMENT-1)//SEGMENT
        res=self.governor.reserve(repo,uuid.uuid4().hex,"snapshot",{"api_calls":5 if include_source else 3,"index_segments":segments,"context_bytes":budget},ttl=180)
        calls=0
        # On failure the reservation remains charged until expiry, so no free retries.
        live_identity(self.api,r);calls+=1
        check_head(self.api,r);calls+=1
        r,reader=self.catalog.load(repo,branch,commit)
        with reader.ledger.tx() as db:
            actual_files=reader.state(reader.key(repo,commit),db)["total"]
        if type(actual_files)is not int or not 0<=actual_files<=files:raise GuardError("catalog file count exceeds reservation")
        result=select_context(reader,names,paths or [])
        if result["counts"]["files"]!=actual_files:raise GuardError("context file count mismatch")
        result.update(repo=r["repo"],repository_id=r["repository_id"],branch=branch,commit=commit,
            catalog_sha256=self.catalog.digest,index_root=r["root_digest"],freshness="head verified before and after read",
            source_snippets=[],source_failures=[],evidence="operator supplied verified index; live GitHub repository and branch check")
        if include_source:
            seen=set()
            definitions=result["definitions"]
            if source_symbol_id:
                definitions=[d for d in definitions if d.get("symbol_id")==source_symbol_id]
                if len(definitions)!=1:raise GuardError("requested symbol not in selected context")
            for d in definitions:
                k=(d["path"],d.get("symbol_id",d["name"]))
                if k in seen:continue
                if len(seen)>=2:break
                seen.add(k);calls+=1
                try:result["source_snippets"].append(snippet(self.api,r,d,source_offset))
                except (GuardError,UnicodeError,ValueError):result["source_failures"].append({"path":d["path"],"name":d["name"],"reason":"source unavailable, ambiguous or exceeds budget"})
        check_head(self.api,r);calls+=1
        # Keep all uncertainty counts and policy; remove only optional detail with explicit count.
        result["budget_omissions"]={}
        sections=("source_snippets","candidate_references","reverse_candidates","direct_imports","configuration","candidate_tests","definitions","parse_errors")
        while len(wire(result))+512>budget:
            k=next((x for x in sections if result[x]),None)
            if k is None:raise GuardError("mandatory context exceeds budget")
            result[k].pop();result["budget_omissions"][k]=result["budget_omissions"].get(k,0)+1
        digest=sha(wire(result))
        if previous==digest:
            out={k:result[k] for k in ("repo","repository_id","branch","commit","index_root","freshness","counts","required_tests","limitations","budget_omissions","source_failures")}
            out.update(digest=digest,unchanged=True,full_bytes=len(wire(result)))
        else:out={**result,"digest":digest,"unchanged":False}
        actual=len(wire(out))
        if actual>budget:raise GuardError("response budget")
        self.governor.settle(repo,res,{"api_calls":calls,"index_segments":(actual_files+SEGMENT-1)//SEGMENT,"context_bytes":actual})
        return out
