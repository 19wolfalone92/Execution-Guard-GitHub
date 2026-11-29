"""Operator-only SQLite online backup and offline restore validation.
No MCP path or arbitrary filesystem access. State may contain private engineering data.
"""
import hashlib,os,sqlite3,tempfile
from contextlib import closing
from pathlib import Path
from .core import GuardError
def derived_record(record):
    """Retain identity without relabelling old transport or HEAD observations.

    A new database digest does not authenticate a previous encrypted archive.
    The caller supplies new snapshot fields; the original catalog stays intact.
    """
    stale={'ciphertext','ciphertext_bytes','ciphertext_sha256','recipient_sha256',
           'observed_head','head_check_date','snapshot_verified_at','final_ref_check','scope'}
    result={k:v for k,v in record.items() if k not in stale}
    transport={k:record[k] for k in stale if k in record and k.startswith(('ciphertext','recipient'))}
    if transport:
        result['historical_transport_metadata']={'values':transport,'scope':'retained historical metadata; not authenticated for this derived database'}
    return result
def digest_file(path):
    h=hashlib.sha256()
    with open(path,"rb") as f:
        for chunk in iter(lambda:f.read(1024*1024),b""):h.update(chunk)
    return h.hexdigest()
def check(path):
    # URI read-only; integrity check does not prove application-level authenticity.
    conn=sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True,timeout=5)
    try:
        if conn.execute("PRAGMA integrity_check").fetchall()!=[("ok",)]:raise GuardError("database integrity failed")
        if not {"dispatch_task","dispatch_event"}.issubset({r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}):raise GuardError("missing core schema")
    finally:conn.close()
def backup(ledger,destination):
    target=Path(destination)
    if target.exists() or target.resolve()==Path(ledger.path).resolve():raise GuardError("backup destination exists")
    # Same directory, atomic no-clobber publication via hard link.
    fd,tmp=tempfile.mkstemp(prefix=".eg-backup-",dir=target.parent);os.close(fd)
    try:
        with closing(sqlite3.connect(Path(ledger.path).resolve().as_uri()+"?mode=ro",uri=True,timeout=5)) as src:
            with closing(sqlite3.connect(tmp)) as dst:
                src.backup(dst,pages=128,sleep=.01)
        check(tmp)
        h=digest_file(tmp)
        with open(tmp,"rb") as f:os.fsync(f.fileno())
        os.link(tmp,target)
        return {"sha256":h,"bytes":target.stat().st_size,"scope":"SQLite online backup, operator controlled"}
    finally:Path(tmp).unlink(missing_ok=True)
def restore(source,destination,expected_sha):
    src=Path(source);dst=Path(destination)
    if dst.exists() or src.resolve()==dst.resolve():raise GuardError("restore requires new database path")
    check(src)
    if digest_file(src)!=expected_sha:raise GuardError("backup digest mismatch")
    # Copy to a temporary file before publication; verify the copied content too.
    fd,tmp=tempfile.mkstemp(prefix=".eg-restore-",dir=dst.parent)
    try:
        with os.fdopen(fd,"wb") as out,src.open("rb") as inp:
            for chunk in iter(lambda:inp.read(1024*1024),b""):out.write(chunk)
            out.flush();os.fsync(out.fileno())
        if digest_file(tmp)!=expected_sha:raise GuardError("restore digest mismatch")
        check(tmp);os.link(tmp,dst)
        return {"sha256":expected_sha,"bytes":dst.stat().st_size,"scope":"offline restore to new path only"}
    finally:Path(tmp).unlink(missing_ok=True)
