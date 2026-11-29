"""Measured process-local transport counters; no claim of billed usage."""
import json
import re
import threading
import time
from .core import http_transport

class ResourceMeter:
    def __init__(self,transport=http_transport,ledger=None):
        self.transport=transport
        self.lock=threading.Lock()
        self.requests=0
        self.errors=0
        self.elapsed=0.0
        self.json_bytes=0
        self.ledger=ledger
        self.accounting_failures=0
        if ledger:
            with ledger.tx() as db:
                db.execute('''CREATE TABLE IF NOT EXISTS api_accounting(repo TEXT PRIMARY KEY, calls INTEGER NOT NULL, errors INTEGER NOT NULL, seconds REAL NOT NULL, bytes INTEGER NOT NULL)''')

    def __call__(self,method,path,body,token):
        start=time.perf_counter()
        error=False
        size=0
        try:
            status,data=self.transport(method,path,body,token)
            size=len(json.dumps(data,separators=(",",":"),ensure_ascii=False).encode())
            error=status>=400
            return status,data
        except Exception:
            error=True
            raise
        finally:
            elapsed=time.perf_counter()-start
            if self.ledger:
                match=re.match(r'/repos/([^/]+/[^/?]+)(?:/|$)',path)
                namespace=match.group(1).lower() if match else '__global__'
                if path=='/graphql' and isinstance(body,dict):
                    variables=body.get('variables',{})
                    if isinstance(variables,dict) and all(isinstance(variables.get(k),str) for k in ('owner','name')):
                        namespace=(variables['owner']+'/'+variables['name']).lower()
                try:
                    with self.ledger.tx() as db:
                        db.execute('''INSERT INTO api_accounting VALUES (?,?,?,?,?) ON CONFLICT(repo) DO UPDATE SET calls=calls+excluded.calls,errors=errors+excluded.errors,seconds=seconds+excluded.seconds,bytes=bytes+excluded.bytes''',(namespace,1,int(error),elapsed,size))
                except Exception:
                    with self.lock: self.accounting_failures+=1
            with self.lock:
                self.requests+=1
                self.errors+=int(error)
                self.elapsed+=elapsed
                self.json_bytes+=size

    def snapshot(self):
        with self.lock:
            return {"api_calls":self.requests,"api_errors":self.errors,
                    "transport_seconds":round(self.elapsed,6),"decoded_json_bytes":self.json_bytes,
                    "scope":"process_local_not_billing","accounting_failures":self.accounting_failures}

    def persistent_snapshot(self,repo):
        if not self.ledger: raise RuntimeError("persistent accounting disabled")
        with self.ledger.tx() as db:
            row=db.execute("SELECT calls,errors,seconds,bytes FROM api_accounting WHERE repo=?",(repo.lower(),)).fetchone()
        with self.lock: failures=self.accounting_failures
        return {**(dict(row) if row else {"calls":0,"errors":0,"seconds":0,"bytes":0}),
                "scope":"repository_json_transport_not_billing","current_process_accounting_failures":failures}
