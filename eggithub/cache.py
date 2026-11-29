"""Bounded persistent cache for deterministic computations, never CI qualification."""
import hashlib
import json
import re
import time
from .core import GuardError, require_sha

FIELDS={"tree","dependencies","configuration","toolchain","runtime","environment","tests","policy"}
HEX=re.compile(r"[a-f0-9]{64}")
def canonical(value):
    return json.dumps(value,sort_keys=True,separators=(",",":"),ensure_ascii=False,allow_nan=False).encode()
def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()

def cache_key(repo,sha,identity,operation,inputs):
    require_sha(sha)
    if not isinstance(identity,dict) or set(identity)!=FIELDS or any(not isinstance(v,str) or not HEX.fullmatch(v) for v in identity.values()):
        raise GuardError("complete environment fingerprint required")
    return digest([repo.lower(),sha,identity,operation,inputs])

class Cache:
    def __init__(self,ledger):
        self.ledger=ledger
        with ledger.tx() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS computation_cache (
              repo TEXT NOT NULL,key TEXT NOT NULL,body BLOB NOT NULL,sha TEXT NOT NULL,
              created REAL NOT NULL,expires REAL NOT NULL,hits INTEGER NOT NULL DEFAULT 0,
              PRIMARY KEY(repo,key))""")
            db.execute("""CREATE TABLE IF NOT EXISTS cache_stats (
              repo TEXT PRIMARY KEY, hits INTEGER NOT NULL DEFAULT 0, misses INTEGER NOT NULL DEFAULT 0,
              corrupt INTEGER NOT NULL DEFAULT 0, expired INTEGER NOT NULL DEFAULT 0)""")

    def get(self,repo,key):
        with self.ledger.tx() as db:
            db.execute("INSERT OR IGNORE INTO cache_stats(repo) VALUES (?)",(repo,))
            row=db.execute("SELECT * FROM computation_cache WHERE repo=? AND key=?",(repo,key)).fetchone()
            status="MISS"
            value=None
            if row:
                if row["expires"]<=time.time(): status="EXPIRED"
                elif hashlib.sha256(row["body"]).hexdigest()!=row["sha"]: status="CORRUPT"
                else:
                    try:
                        value=json.loads(row["body"])
                        status="HIT"
                    except (ValueError,TypeError):
                        status="CORRUPT"
                if status!="HIT":
                    db.execute("DELETE FROM computation_cache WHERE repo=? AND key=?",(repo,key))
            if status=="HIT":
                db.execute("UPDATE computation_cache SET hits=hits+1 WHERE repo=? AND key=?",(repo,key))
                db.execute("UPDATE cache_stats SET hits=hits+1 WHERE repo=?",(repo,))
            else:
                db.execute("UPDATE cache_stats SET misses=misses+1,corrupt=corrupt+?,expired=expired+? WHERE repo=?",
                           (int(status=="CORRUPT"),int(status=="EXPIRED"),repo))
            return status,value

    def put(self,repo,key,result,ttl=86400):
        if not isinstance(key,str) or not HEX.fullmatch(key) or type(ttl) is not int or not 1<=ttl<=604800:
            raise GuardError("invalid cache key or retention")
        body=canonical(result)
        if len(body)>65536: raise GuardError("cache entry exceeds 64 KiB")
        sha=hashlib.sha256(body).hexdigest()
        now=time.time()
        with self.ledger.tx() as db:
            db.execute("DELETE FROM computation_cache WHERE repo=? AND expires<=?",(repo,now))
            row=db.execute("SELECT sha FROM computation_cache WHERE repo=? AND key=?",(repo,key)).fetchone()
            if row and row["sha"]!=sha: raise GuardError("non-deterministic cache result")
            db.execute("INSERT OR IGNORE INTO computation_cache VALUES (?,?,?,?,?,?,0)",(repo,key,body,sha,now,now+ttl))
            db.execute("""DELETE FROM computation_cache WHERE repo=? AND key IN (
              SELECT key FROM computation_cache WHERE repo=? ORDER BY created DESC,key DESC LIMIT -1 OFFSET 256)""",(repo,repo))
        return sha

    def stats(self,repo):
        with self.ledger.tx() as db:
            row=db.execute("SELECT * FROM cache_stats WHERE repo=?",(repo,)).fetchone()
            entries=db.execute("SELECT count(*) n,coalesce(sum(length(body)),0) bytes FROM computation_cache WHERE repo=? AND expires>?",(repo,time.time())).fetchone()
            return {**(dict(row) if row else {"repo":repo,"hits":0,"misses":0,"corrupt":0,"expired":0}),**dict(entries)}
