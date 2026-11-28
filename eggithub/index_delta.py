"""Portable index delta for an immutable base snapshot.
Export: trusted parser worker, Git objects only. Apply: trusted operator, existing
verified database and independently observed target Git tree. No remote writes.
Parser version changes fail closed. No source code or credentials in the delta.
"""
import hashlib,json,time
from pathlib import Path
from .core import GuardError,require_sha,REPO
from .code_index import packed,sha,parse,MAX_FILE,git,VERSION
from .segmented import tree_batches,read_blobs,SEGMENT,MAX_BODY,MAX_FILES,MAX_DISK
from .state_backup import restore,digest_file
from .stored_index import StoredIndexReader
from .engineering_context import hex64,path_ok
from .durable import Ledger
MAX_DELTA=16*1024*1024
def trees(root,commit):
    require_sha(commit)
    return [list(row) for batch in tree_batches(root,commit) for row in batch]
def parse_changed(root,rows,multi):
    result=[];source_bytes=0
    for i in range(0,len(rows),SEGMENT):
        batch=rows[i:i+SEGMENT]
        pending=[];records=[]
        for path,mode,kind,blob,size in batch:
            status="PARSED"
            if mode not in ("100644","100755") or kind!="blob":status="NON_REGULAR"
            elif not(path.endswith(".py") or (multi and multi.supports(path))):status="UNSUPPORTED"
            elif not 0<=size<=MAX_FILE:status="OVERSIZE"
            else:pending.append((path,mode,kind,blob,size))
            records.append([path,mode,kind,blob,size,status,None,None])
        blobs=read_blobs(root,pending);source_bytes+=sum(map(len,blobs.values()))
        for r in records:
            if r[5]!="PARSED":continue
            try:
                if r[0].endswith(".py"):data=parse(r[0],blobs[r[3]]);data["language"]="python"
                else:data=multi.parse(r[0],blobs[r[3]])
            except (UnicodeError,RecursionError,GuardError):
                data={"language":"unknown","symbols":[],"imports":[],"calls":[],"uncertain":True,"error":"parser_budget_or_encoding"}
            body=packed(data)
            if len(body.encode())>MAX_BODY:r[5]="AST_OVERSIZE"
            else:r[6]=sha(body.encode());r[7]=body
        result.extend(records)
    return result,source_bytes
def export_delta(root,repo,base,target,multilingual=False):
    if not isinstance(repo,str) or not REPO.fullmatch(repo):raise GuardError("delta namespace")
    require_sha(base);require_sha(target)
    version=VERSION;multi=None
    if multilingual:
        from . import multilingual as multi
        version+="|multi-1|"+multi.versions()
    version+="|segmented-1"
    before={r[0]:r for r in trees(root,base)}
    after=trees(root,target)
    changed=[r for r in after if before.get(r[0])!=r]
    records,read=parse_changed(root,changed,multi)
    return {"schema":1,"repo":repo.lower(),"base":base,"target":target,
        "base_tree":git(root,"rev-parse",base+"^{tree}").decode().strip(),
        "target_tree":git(root,"rev-parse",target+"^{tree}").decode().strip(),
        "parser":version,"target_entries":after,"changed_records":records,"source_bytes_read":read,
        "deleted":sorted(set(before)-{r[0] for r in after}),"scope":"trusted parser output; AST metadata not independent attestation"}
def apply_delta(base_db,record,delta_path,expected_delta_sha,expected_commit,expected_tree,destination):
    """Apply to new file only. Operator must independently authenticate CI and Git tree.
    No unverified data is published to the current catalog."""
    require_sha(expected_commit);require_sha(expected_tree);hex64(expected_delta_sha)
    with open(delta_path,"rb") as f:raw=f.read(MAX_DELTA+1)
    if len(raw)>MAX_DELTA or sha(raw)!=expected_delta_sha:raise GuardError("delta digest or size")
    d=json.loads(raw)
    if d.get("schema")!=1 or d.get("repo")!=record["repo"] or d.get("base")!=record["commit"] or d.get("base_tree")!=record["git_tree"] or d.get("target")!=expected_commit or d.get("target_tree")!=expected_tree or d.get("parser")!=record["parser"]:raise GuardError("delta identity or parser mismatch")
    repo,base,version=record["repo"],record["commit"],record["parser"]
    reader=StoredIndexReader(base_db,repo,base,version,record["db_sha256"])
    old={}
    for path,item in reader.iterate(repo,base):
        body=packed(item["ast"]) if "ast" in item else None
        old[path]=[path,item["mode"],item["kind"],item["blob"],item["size"],item["status"],sha(body.encode()) if body is not None else None]
    with reader.ledger.tx() as sql:
        if reader.state(reader.key(repo,base),sql)["root_digest"]!=record["root_digest"]:raise GuardError("base root mismatch")
    entries=d["target_entries"]
    if not isinstance(entries,list) or len(entries)>MAX_FILES:raise GuardError("delta entry budget")
    paths=set()
    for r in entries:
        if not isinstance(r,list) or len(r)!=5 or not path_ok(r[0]) or r[0] in paths or type(r[4]) is not int or r[4]<-1:raise GuardError("invalid target entry")
        require_sha(r[3]);paths.add(r[0])
    if [r[0] for r in entries]!=sorted(paths):raise GuardError("target ordering")
    changed=d["changed_records"]
    if not isinstance(changed,list) or len(changed)>len(entries):raise GuardError("delta changed budget")
    new={}
    for r in changed:
        if not isinstance(r,list) or len(r)!=8 or r[0] in new or r[5] not in {"PARSED","NON_REGULAR","UNSUPPORTED","OVERSIZE","AST_OVERSIZE"}:raise GuardError("invalid changed record")
        if r[5]=="PARSED":
            if not isinstance(r[7],str) or len(r[7].encode())>MAX_BODY or sha(r[7].encode())!=r[6]:raise GuardError("changed AST digest")
            ast=json.loads(r[7])
            if not isinstance(ast,dict) or not all(isinstance(ast.get(k),list) for k in ("symbols","imports","calls")):raise GuardError("invalid AST structure")
        elif r[6] is not None or r[7] is not None:raise GuardError("unexpected skipped AST")
        new[r[0]]=r
    expected={r[0] for r in entries if r[0] not in old or old[r[0]][:5]!=r}
    if set(new)!=expected or d["deleted"]!=sorted(set(old)-paths):raise GuardError("delta completeness")
    if any(new[r[0]][:5]!=r for r in entries if r[0] in new):raise GuardError("delta tree mismatch")
    dest=Path(destination)
    restore(base_db,dest,record["db_sha256"])
    key=(repo,expected_commit,version)
    try:
        ledger=Ledger(dest);manifest=hashlib.sha256()
        with ledger.tx() as sql:
            if sql.execute("SELECT 1 FROM seg_snap WHERE repo=? AND sha=? AND version=?",key).fetchone():raise GuardError("target already exists")
            sql.execute("INSERT INTO seg_snap VALUES(?,?,?,'BUILDING',0,NULL)",key)
            reused=parsed=0
            for i in range(0,len(entries),SEGMENT):
                batch=entries[i:i+SEGMENT];records=[]
                for entry in batch:
                    path=entry[0]
                    if path in new:
                        r=new[path]
                        if r[5]=="PARSED":
                            sql.execute("INSERT OR REPLACE INTO code_ast VALUES(?,?,?,?,?,?)",(repo,path,r[3],version,r[7],r[6]))
                            parsed+=1
                        item=r[:7]
                    else:
                        item=old[path];reused+=item[5]=="PARSED"
                    sql.execute("INSERT INTO seg_file VALUES(?,?,?,?,?,?,?,?,?,?,?)",(*key,path,i//SEGMENT,*item[3:4],item[1],item[2],item[4],item[5],item[6]))
                    records.append(item)
                digest=sha(packed(sorted(records)).encode());manifest.update(bytes.fromhex(digest))
                sql.execute("INSERT INTO seg_part VALUES(?,?,?,?,?,?)",(*key,i//SEGMENT,digest,len(records)))
            if sql.execute("PRAGMA page_count").fetchone()[0]*sql.execute("PRAGMA page_size").fetchone()[0]>MAX_DISK:raise GuardError("index disk budget")
            root=manifest.hexdigest()
            sql.execute("UPDATE seg_snap SET state='READY',total=?,root_digest=? WHERE repo=? AND sha=? AND version=?",(len(entries),root,*key))
        h=digest_file(dest);updated=StoredIndexReader(dest,repo,expected_commit,version,h)
        summary=updated.summary(repo,expected_commit)
        return {**record,"commit":expected_commit,"git_tree":expected_tree,"database":dest.name,"db_bytes":dest.stat().st_size,"db_sha256":h,
            "root_digest":root,"files":summary["files"],"parsed":summary["parsed"],"symbols":summary["symbols"],"parse_errors":summary["parse_errors"],
            "delta_sha256":expected_delta_sha,"delta_parsed":parsed,"delta_reused":reused,"delta_source_bytes":d["source_bytes_read"],"delta_changed_files":len(changed),
            "delta_deleted_files":len(d["deleted"]),"final_ref_check":"requires live recheck"}
    except BaseException:
        dest.unlink(missing_ok=True)
        raise
