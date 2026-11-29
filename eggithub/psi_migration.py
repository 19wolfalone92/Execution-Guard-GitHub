"""Offline atomic PSI migration of one verified immutable index snapshot.
Only explicitly selected Kotlin files are reparsed; old snapshot remains intact.
No network calls, arbitrary commands, or writes to target repositories.
"""
import hashlib, json, os, tempfile, time
from pathlib import Path
from .core import GuardError
from .code_index import packed, sha
from .segmented import SEGMENT, MAX_DISK
# Explicit per-file bound for richer PSI metadata; general Tree-sitter AST limit unchanged.
PSI_MAX_BODY=4*1024*1024
from .state_backup import restore, digest_file, check, derived_record
from .stored_index import StoredIndexReader
from .durable import Ledger

def migrate(record, source, destination, parser, read_blob, paths):
    start=time.monotonic(); dest=Path(destination); source=Path(source)
    if dest.exists() or dest.resolve()==source.resolve():raise GuardError('migration requires new destination')
    repo,commit,old=record['repo'],record['commit'],record['parser']
    # A helper rebuild can change its bytecode fingerprint while retaining the
    # exact compiler distribution. Replace that identity, never append nested
    # PSI identities or silently label old helper output as the new parser.
    base, marker, prior_helper = old.partition('|kotlin-psi-1:')
    version=base+'|'+parser.fingerprint
    if len(version)>512:raise GuardError('parser fingerprint budget')
    if not isinstance(paths,(set,list,tuple)) or not paths or len(paths)>256 or len(set(paths))!=len(paths):raise GuardError('migration selection budget')
    selected=set(paths)
    if any(not isinstance(p,str) or not p.endswith(('.kt','.kts')) for p in selected):raise GuardError('Kotlin paths required')
    reader=StoredIndexReader(source,repo,commit,old,record['db_sha256'])
    if marker:
        if '|kotlin-psi-1:' in prior_helper:
            raise GuardError('ambiguous prior PSI identity')
        old_fp='kotlin-psi-1:'+prior_helper
        if old_fp.rsplit(':',1)[0]!=parser.fingerprint.rsplit(':',1)[0]:
            raise GuardError('compiler distribution change requires separate qualification')
        previous_psi={p for p,item in reader.iterate(repo,commit)
                      if item.get('ast',{}).get('parser_fingerprint','').startswith('kotlin-psi-1:')}
        if not previous_psi.issubset(selected):
            raise GuardError('helper migration must refresh every prior PSI record')
    with reader.ledger.tx() as db:
        if reader.state(reader.key(repo,commit),db)['root_digest']!=record['root_digest']:raise GuardError('source root mismatch')
    old_summary=reader.summary(repo,commit)
    with tempfile.TemporaryDirectory(prefix='.psi-migration-',dir=dest.parent) as tmp:
        candidate=Path(tmp)/dest.name
        restore(source,candidate,record['db_sha256']); ledger=Ledger(candidate)
        key=(repo.lower(),commit,version); prior=(repo.lower(),commit,old)
        manifest=hashlib.sha256(); found=set(); changed=0; reused=0; history=[]
        with ledger.tx() as db:
            db.execute('CREATE TABLE IF NOT EXISTS psi_migration(repo TEXT,sha TEXT,version TEXT,path TEXT,old_status TEXT,old_error TEXT,new_status TEXT,blob TEXT,PRIMARY KEY(repo,sha,version,path))')
            db.execute("INSERT INTO seg_snap VALUES(?,?,?,'BUILDING',0,NULL)",key)
            for part in range((old_summary['files']+SEGMENT-1)//SEGMENT):
                rows=[]
                for r in reader.rows(db,prior,part):
                    path,mode,kind,blob,size,status,digest=(r[k] for k in ('path','mode','kind','blob','size','status','body_digest'))
                    body=r['body'] if status=='PARSED' else None
                    if path in selected:
                        if mode not in ('100644','100755') or kind!='blob':raise GuardError('nonregular source')
                        raw=read_blob(path,blob,size)
                        if len(raw)!=size:raise GuardError('source size mismatch')
                        data=parser.parse(repo,commit,path,blob,raw)
                        for symbol in data['symbols']:symbol['repository_id']=record.get('repository_id')
                        old_error=json.loads(body).get('error') if body else None
                        if data['parser_status']=='PSI_PRIMARY_OK' and old_error:data['parser_status']='PSI_FALLBACK_OK'
                        new_status=data['parser_status']; body=packed(data)
                        if len(body.encode())>PSI_MAX_BODY:raise GuardError('migrated AST exceeds budget')
                        db.execute('INSERT INTO psi_migration VALUES(?,?,?,?,?,?,?,?)',(*key,path,status,old_error,new_status,blob))
                        history.append({'path':path,'blob':blob,'old_status':status,'old_error':old_error,'new_status':new_status,'symbols':len(data['symbols'])})
                        status='PARSED';digest=sha(body.encode());found.add(path);changed+=1
                    elif body is not None:reused+=1
                    if status=='PARSED':
                        if body is None or sha(body.encode())!=digest:raise GuardError('AST integrity')
                        db.execute('INSERT INTO code_ast VALUES(?,?,?,?,?,?)',(repo.lower(),path,blob,version,body,digest))
                    db.execute('INSERT INTO seg_file VALUES(?,?,?,?,?,?,?,?,?,?,?)',(*key,path,part,blob,mode,kind,size,status,digest))
                    rows.append([path,mode,kind,blob,size,status,digest])
                pd=sha(packed(sorted(rows)).encode());manifest.update(bytes.fromhex(pd))
                db.execute('INSERT INTO seg_part VALUES(?,?,?,?,?,?)',(*key,part,pd,len(rows)))
                if db.execute('PRAGMA page_count').fetchone()[0]*db.execute('PRAGMA page_size').fetchone()[0]>MAX_DISK:raise GuardError('migration disk budget')
            if selected!=found:raise GuardError('missing selected Kotlin source')
            root=manifest.hexdigest();db.execute("UPDATE seg_snap SET state='READY',total=?,root_digest=? WHERE repo=? AND sha=? AND version=?",(old_summary['files'],root,*key))
        # Flush SQLite WAL before hashing and publishing a single portable DB.
        import sqlite3
        from contextlib import closing
        with closing(sqlite3.connect(candidate)) as db:
            if db.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()[0]!=0:raise GuardError('migration checkpoint busy')
            db.execute('PRAGMA journal_mode=DELETE')
        check(candidate); digest=digest_file(candidate)
        new_reader=StoredIndexReader(candidate,repo,commit,version,digest)
        summary=new_reader.summary(repo,commit)
        old_reader=StoredIndexReader(candidate,repo,commit,old,digest)
        if old_reader.summary(repo,commit)!=old_summary:raise GuardError('old snapshot changed')
        if digest_file(source)!=record['db_sha256']:raise GuardError('original database changed')
        with open(candidate,'rb') as f:os.fsync(f.fileno())
        os.link(candidate,dest)
    return {**derived_record(record),'schema':2,'parser':version,'database':dest.name,'db_bytes':dest.stat().st_size,'db_sha256':digest,'root_digest':root,'files':summary['files'],'parsed':summary['parsed'],'symbols':summary['symbols'],'parse_errors':summary['parse_errors'],'migration':{'schema':1,'previous_parser':old,'reparsed':changed,'reused':reused,'history':history,'seconds':time.monotonic()-start},'scope':'PSI syntax for selected files; other ASTs reused; semantic bindings unresolved'}
