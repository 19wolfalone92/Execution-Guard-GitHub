"""Encrypt index-only backups for one-time transport to the owner.
RSA-OAEP SHA256 and AES-256-GCM via OpenSSL CMS; private key never on CI runner.
This is not a permanent key management service or an independent attestation."""
import gzip,os,re,shutil,subprocess,tempfile
from pathlib import Path
from .core import GuardError,require_sha,REPO,safe_branch
from .state_backup import digest_file,check
from .stored_index import StoredIndexReader
MAX_DB=512*1024*1024
MAX_COMPRESSED=64*1024*1024
def openssl(*args):
    try:return subprocess.run(["openssl",*map(str,args)],check=True,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=120).stdout
    except (OSError,subprocess.SubprocessError):raise GuardError("OpenSSL operation failed") from None
def seal(db,cert,outdir,repo,rid,branch,commit,tree,parser,root_digest,expected_fingerprint):
    if not REPO.fullmatch(repo) or not safe_branch(branch) or type(rid)is not int or rid<=0:raise GuardError("invalid export identity")
    require_sha(commit);require_sha(tree)
    if not re.fullmatch(r"[a-f0-9]{64}",root_digest):raise GuardError("invalid root digest")
    fp=openssl("x509","-in",cert,"-noout","-fingerprint","-sha256").decode().split("=",1)[-1].strip().replace(":","").lower()
    if fp!=expected_fingerprint:raise GuardError("recipient certificate mismatch")
    openssl("x509","-in",cert,"-noout","-checkend",0)
    db=Path(db);outdir=Path(outdir);outdir.mkdir(parents=True,exist_ok=True)
    size=db.stat().st_size
    if not 0<size<=MAX_DB:raise GuardError("database transport size limit")
    digest=digest_file(db);reader=StoredIndexReader(db,repo,commit,parser,digest)
    # Strictly index-only database; prohibit any credentials, task rows or foreign project entries.
    with reader.ledger.tx() as sql:
        allowed={"dispatch_task","dispatch_event","code_snapshot_v2","code_ast","seg_snap","seg_part","seg_file"}
        tables={x[0] for x in sql.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if tables!=allowed:raise GuardError("unexpected database schema for index-only export")
        for table in ("dispatch_task","dispatch_event","code_snapshot_v2"):
            if sql.execute("SELECT count(*) FROM "+table).fetchone()[0]:raise GuardError("non-index state in export")
        for table in ("code_ast","seg_snap","seg_part","seg_file"):
            if sql.execute("SELECT count(*) FROM "+table+" WHERE repo<>?",(repo.lower(),)).fetchone()[0]:raise GuardError("foreign repository in export")
        snap=reader.state((repo.lower(),commit,parser),sql)
        if snap["root_digest"]!=root_digest:raise GuardError("root digest mismatch")
    reader.summary(repo,commit)
    name=str(rid)+"-"+commit+".cms"
    target=outdir/name
    if target.exists():raise GuardError("transport destination exists")
    with tempfile.TemporaryDirectory() as tmp:
        tmp=Path(tmp);compressed=tmp/"index.db.gz";sealed=tmp/"index.cms"
        with db.open("rb") as src,gzip.open(compressed,"wb",compresslevel=6) as dst:shutil.copyfileobj(src,dst,1024*1024)
        if compressed.stat().st_size>MAX_COMPRESSED:raise GuardError("compressed transport budget")
        openssl("cms","-encrypt","-binary","-aes-256-gcm","-outform","DER","-in",compressed,"-out",sealed,
                "-recip",cert,"-keyopt","rsa_padding_mode:oaep","-keyopt","rsa_oaep_md:sha256")
        if sealed.stat().st_size>MAX_COMPRESSED+16384:raise GuardError("ciphertext budget")
        # Only ciphertext is written to the public transport directory.
        with target.open("xb") as dst,sealed.open("rb") as src:shutil.copyfileobj(src,dst,1024*1024)
    return {"schema":1,"repo":repo.lower(),"repository_id":rid,"branch":branch,"commit":commit,"git_tree":tree,
            "parser":parser,"root_digest":root_digest,"db_bytes":size,"db_sha256":digest,"ciphertext":name,
            "ciphertext_bytes":target.stat().st_size,"ciphertext_sha256":digest_file(target),"recipient_sha256":fp,
            "scope":"index-only backup; encrypted transport, not signed attestation"}
