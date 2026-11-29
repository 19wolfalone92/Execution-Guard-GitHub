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
from .state_backup import restore,digest_file,derived_record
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
def git_tree_digest(entries):
    """Reconstruct Git tree SHA-1 from authenticated leaf metadata, no Git checkout."""
    root={}
    for path,mode,kind,blob,size in entries:
        require_sha(blob)
        if not path_ok(path) or mode not in {'100644','100755','120000','160000'} or kind!=('commit' if mode=='160000' else 'blob'):
            raise GuardError('invalid Git tree leaf')
        parts=path.split('/');node=root
        for name in parts[:-1]:
            child=node.setdefault(name,{})
            if not isinstance(child,dict):raise GuardError('Git path collision')
            node=child
        if parts[-1] in node:raise GuardError('Git path collision')
        node[parts[-1]]=(mode,blob)
    def walk(node,depth=0):
        if depth>64:raise GuardError('Git tree depth budget')
        data=bytearray()
        for name,v in sorted(node.items(),key=lambda x:x[0].encode()+(b'/' if isinstance(x[1],dict) else b'')):
            mode,blob=('40000',walk(v,depth+1)) if isinstance(v,dict) else v
            data.extend(mode.encode()+b' '+name.encode()+b'\0'+bytes.fromhex(blob))
        return hashlib.sha1(f'tree {len(data)}\0'.encode()+data).hexdigest()
    return walk(root)

def apply_delta(base_db,record,delta_path,expected_delta_sha,expected_commit,expected_tree,destination,psi_parser=None):
    """Apply to new file only. Operator must independently authenticate CI and Git tree.
    No unverified data is published to the current catalog."""
    require_sha(expected_commit);require_sha(expected_tree);hex64(expected_delta_sha)
    with open(delta_path,"rb") as f:raw=f.read(MAX_DELTA+1)
    if len(raw)>MAX_DELTA or sha(raw)!=expected_delta_sha:raise GuardError("delta digest or size")
    d=json.loads(raw)
    if d.get("schema")!=1 or d.get("repo")!=record["repo"] or d.get("base")!=record["commit"] or d.get("base_tree")!=record["git_tree"] or d.get("target")!=expected_commit or d.get("target_tree")!=expected_tree:raise GuardError("delta identity or parser mismatch")
    repo,base,version=record["repo"],record["commit"],record["parser"]
    parser=d.get('parser');mixed=version.split('|kotlin-psi-1:',1)
    if parser!=version and (len(mixed)!=2 or parser!=mixed[0]):raise GuardError('delta parser mismatch')
    if psi_parser is not None:
        from .psi_transport import TransportedPSI
        if len(mixed)!=2 or not isinstance(psi_parser,TransportedPSI) or psi_parser.repo!=repo or psi_parser.fingerprint!='kotlin-psi-1:'+mixed[1]:
            raise GuardError('PSI delta compiler identity mismatch')
    reader=StoredIndexReader(base_db,repo,base,version,record["db_sha256"])
    old={};old_psi=set()
    for path,item in reader.iterate(repo,base):
        body=packed(item["ast"]) if "ast" in item else None
        old[path]=[path,item["mode"],item["kind"],item["blob"],item["size"],item["status"],sha(body.encode()) if body is not None else None]
        if str(item.get('ast',{}).get('parser_fingerprint','')).startswith('kotlin-psi-1:'):old_psi.add(path)
    with reader.ledger.tx() as sql:
        if reader.state(reader.key(repo,base),sql)["root_digest"]!=record["root_digest"]:raise GuardError("base root mismatch")
    entries=d["target_entries"]
    if not isinstance(entries,list) or len(entries)>MAX_FILES:raise GuardError("delta entry budget")
    paths=set()
    for r in entries:
        if not isinstance(r,list) or len(r)!=5 or not path_ok(r[0]) or r[0] in paths or type(r[4]) is not int or r[4]<-1:raise GuardError("invalid target entry")
        require_sha(r[3]);paths.add(r[0])
    if [r[0] for r in entries]!=sorted(paths):raise GuardError("target ordering")
    if git_tree_digest(entries)!=expected_tree:raise GuardError('target Git tree digest mismatch')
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
    # Do not silently downgrade compiler-indexed files to Tree-sitter/OVERSIZE.
    # Removed paths are deliberately absent from the new snapshot; unchanged PSI
    # ASTs are reused verbatim. Every changed Kotlin file on a mixed index must
    # have a fresh verified compiler observation, including new files.
    psi_changed={p for p in new if p.endswith(('.kt','.kts'))} if len(mixed)==2 else set()
    if psi_changed:
        if psi_parser is None or set(psi_parser.rows)!=psi_changed:raise GuardError('changed Kotlin blobs require complete matching PSI delta')
        from .psi_migration import PSI_MAX_BODY
        for p in sorted(psi_changed):
            r=new[p]
            if r[1] not in ('100644','100755') or r[2]!='blob':raise GuardError('nonregular Kotlin delta')
            raw=psi_parser.read_blob(p,r[3],r[4]);ast=psi_parser.parse(repo,expected_commit,p,r[3],raw)
            if ast.get('parser_status')!='PSI_PRIMARY_OK':raise GuardError('Kotlin delta parse failure')
            for symbol in ast['symbols']:symbol['repository_id']=record.get('repository_id')
            body=packed(ast)
            if len(body.encode())>PSI_MAX_BODY:raise GuardError('PSI delta output budget')
            r[5:]=['PARSED',sha(body.encode()),body]
    elif psi_parser is not None:raise GuardError('unexpected PSI delta')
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
        return {**derived_record(record),"commit":expected_commit,"git_tree":expected_tree,"database":dest.name,"db_bytes":dest.stat().st_size,"db_sha256":h,
            "root_digest":root,"files":summary["files"],"parsed":summary["parsed"],"symbols":summary["symbols"],"parse_errors":summary["parse_errors"],
            "delta_sha256":expected_delta_sha,"delta_parsed":parsed,"delta_reused":reused,"delta_source_bytes":d["source_bytes_read"],"delta_changed_files":len(changed),
            "delta_deleted_files":len(d["deleted"]),"delta_psi_reparsed":len(psi_changed),"delta_psi_reused":len(old_psi - set(new) - set(d["deleted"])),"final_ref_check":"requires live recheck"}
    except BaseException:
        dest.unlink(missing_ok=True)
        raise
