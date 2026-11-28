"""Persistent local DAG executor for a fixed set of deterministic, bounded operations."""
import hashlib
import json
import platform
import re
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from .cache import Cache, canonical, digest, cache_key
from .core import GuardError, require_sha
from .engines import dag_batches

KINDS={"sha256","verify_sha256","aggregate"}
TERMINAL={"SUCCEEDED","FAILED","BLOCKED","CANCELLED"}
NAME=re.compile(r"[A-Za-z0-9_-]{1,48}")

class Scheduler:
    def __init__(self,ledger,lease_seconds=30):
        if type(lease_seconds) is not int or not 1<=lease_seconds<=30: raise GuardError('invalid lease')
        self.lease_seconds=lease_seconds
        self.ledger=ledger
        self.cache=Cache(ledger)
        self.engine=digest([hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                            hashlib.sha256(Path(__file__).with_name("cache.py").read_bytes()).hexdigest(),
                            platform.python_version(),platform.machine(),platform.system()])
        with ledger.tx() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS graph (
              id TEXT PRIMARY KEY,repo TEXT NOT NULL,idem TEXT NOT NULL,sha TEXT NOT NULL,
              spec TEXT NOT NULL,signature TEXT NOT NULL,parallelism INTEGER NOT NULL,
              cancelled INTEGER NOT NULL DEFAULT 0,UNIQUE(repo,idem))""")
            db.execute("""CREATE TABLE IF NOT EXISTS graph_node (
              graph_id TEXT NOT NULL,name TEXT NOT NULL,kind TEXT NOT NULL,payload TEXT NOT NULL,
              deps TEXT NOT NULL,priority INTEGER NOT NULL,state TEXT NOT NULL,attempt INTEGER NOT NULL DEFAULT 0,
              fence INTEGER NOT NULL DEFAULT 0,lease REAL NOT NULL DEFAULT 0,ready_at REAL NOT NULL DEFAULT 0,
              result TEXT,cache_status TEXT,detail TEXT NOT NULL DEFAULT '',
              PRIMARY KEY(graph_id,name))""")
            db.execute("""CREATE TABLE IF NOT EXISTS graph_event (
              seq INTEGER PRIMARY KEY AUTOINCREMENT,graph_id TEXT NOT NULL,node TEXT NOT NULL,
              state TEXT NOT NULL,fence INTEGER NOT NULL,at REAL NOT NULL,detail TEXT NOT NULL)""")

    def create(self,repo,sha,idem,nodes,parallelism=2):
        require_sha(sha)
        if not isinstance(idem,str) or not NAME.fullmatch(idem) or not isinstance(nodes,dict) or not 1<=len(nodes)<=32:
            raise GuardError("invalid DAG or idempotency key")
        if type(parallelism) is not int or not 1<=parallelism<=4:
            raise GuardError("parallelism must be 1..4")
        graph={}
        for name,node in nodes.items():
            if not isinstance(name,str) or not NAME.fullmatch(name) or not isinstance(node,dict) or set(node)!={"kind","payload","deps","priority"}:
                raise GuardError("invalid node")
            kind,p,deps,priority=(node[x] for x in ("kind","payload","deps","priority"))
            if not isinstance(kind,str) or kind not in KINDS or not isinstance(p,dict) or not isinstance(deps,list) or type(priority) is not int or not 0<=priority<=9:
                raise GuardError("invalid node configuration")
            if len(deps)>32 or any(not isinstance(d,str) for d in deps) or len(set(deps))!=len(deps):
                raise GuardError("invalid dependencies")
            if kind=="aggregate":
                if p or not deps: raise GuardError("aggregate requires dependency results only")
            else:
                fields={"text"} if kind=="sha256" else {"text","expected"}
                if set(p)!=fields or not isinstance(p["text"],str) or len(p["text"].encode())>16384:
                    raise GuardError("invalid bounded computation payload")
                if kind=="verify_sha256" and (not isinstance(p["expected"],str) or not re.fullmatch(r"[a-f0-9]{64}",p["expected"])):
                    raise GuardError("expected SHA-256 required")
            graph[name]=deps
        dag_batches(graph,parallelism)
        spec=canonical(nodes).decode()
        if len(spec.encode())>131072: raise GuardError("graph byte budget")
        signature=digest([sha,nodes,parallelism])
        with self.ledger.tx() as db:
            old=db.execute("SELECT * FROM graph WHERE repo=? AND idem=?",(repo,idem)).fetchone()
            if old:
                if old["signature"]!=signature: raise GuardError("graph idempotency conflict")
                return old["id"]
            gid=str(uuid.uuid4())
            db.execute("INSERT INTO graph VALUES (?,?,?,?,?,?,?,0)",(gid,repo,idem,sha,spec,signature,parallelism))
            for name,node in nodes.items():
                db.execute("""INSERT INTO graph_node(graph_id,name,kind,payload,deps,priority,state)
                  VALUES (?,?,?,?,?,?,'QUEUED')""",(gid,name,node["kind"],canonical(node["payload"]).decode(),canonical(node["deps"]).decode(),node["priority"]))
                self.event(db,gid,name,"QUEUED",0,"created")
            return gid

    def graph(self,db,repo,gid):
        row=db.execute("SELECT * FROM graph WHERE repo=? AND id=?",(repo,gid)).fetchone()
        if not row: raise GuardError("graph not found in repository")
        return row

    def event(self,db,gid,name,state,fence,detail):
        db.execute("INSERT INTO graph_event(graph_id,node,state,fence,at,detail) VALUES (?,?,?,?,?,?)",(gid,name,state,fence,time.time(),detail))

    def status(self,repo,gid):
        with self.ledger.tx() as db:
            g=self.graph(db,repo,gid)
            rows=[dict(x) for x in db.execute("SELECT name,state,attempt,fence,result,cache_status,detail FROM graph_node WHERE graph_id=? ORDER BY name",(gid,))]
            for r in rows:
                if r["result"] is not None: r["result"]=json.loads(r["result"])
            states={r["state"] for r in rows}
            state=("SUCCEEDED" if states=={"SUCCEEDED"} else ("CANCELLED" if g["cancelled"] else "FAILED") if states<=TERMINAL else "RUNNING")
            return {"graph_id":gid,"repo":repo,"commit":g["sha"],"state":state,"nodes":rows,"scope":"local deterministic work only"}

    def claim(self,repo,gid):
        now=time.time()
        with self.ledger.tx() as db:
            g=self.graph(db,repo,gid)
            rows=[dict(x) for x in db.execute("SELECT * FROM graph_node WHERE graph_id=?",(gid,))]
            for r in rows:
                if r["state"]=="RUNNING" and r["lease"]<=now:
                    state="FAILED" if r["attempt"]>=2 else "QUEUED"
                    db.execute("UPDATE graph_node SET state=?,ready_at=?,detail=? WHERE graph_id=? AND name=?",
                               (state,now+1,"lease expired",gid,r["name"]))
                    self.event(db,gid,r["name"],state,r["fence"],"expired lease; deterministic work only")
                    r["state"]=state
                    r["ready_at"]=now+1
            states={r["name"]:r["state"] for r in rows}
            changed=True
            while changed:
                changed=False
                for r in rows:
                    if r["state"]=="QUEUED" and (g["cancelled"] or any(states[d] in {"FAILED","BLOCKED","CANCELLED"} for d in json.loads(r["deps"]))):
                        state="CANCELLED" if g["cancelled"] else "BLOCKED"
                        db.execute("UPDATE graph_node SET state=? WHERE graph_id=? AND name=?",(state,gid,r["name"]))
                        self.event(db,gid,r["name"],state,r["fence"],"cancel or dependency failure")
                        r["state"]=states[r["name"]]=state
                        changed=True
            if g["cancelled"] or sum(r["state"]=="RUNNING" for r in rows)>=g["parallelism"]: return None
            ready=[r for r in rows if r["state"]=="QUEUED" and r["ready_at"]<=now and all(states[d]=="SUCCEEDED" for d in json.loads(r["deps"]))]
            if not ready:return None
            r=sorted(ready,key=lambda x:(-x["priority"],x["name"]))[0]
            r["fence"]+=1
            r["attempt"]+=1
            db.execute("UPDATE graph_node SET state='RUNNING',attempt=?,fence=?,lease=? WHERE graph_id=? AND name=?",
                       (r["attempt"],r["fence"],now+self.lease_seconds,gid,r["name"]))
            self.event(db,gid,r["name"],"RUNNING",r["fence"],"claimed")
            r["inputs"]={x["name"]:json.loads(x["result"]) for x in rows if x["name"] in json.loads(r["deps"])}
            r["repo"],r["sha"]=repo,g["sha"]
            return r

    def finish(self,job,state,result,cache_status,detail):
        with self.ledger.tx() as db:
            g=self.graph(db,job["repo"],job["graph_id"])
            if g["cancelled"]: state,result,detail="CANCELLED",None,"graph cancelled"
            cur=db.execute("""UPDATE graph_node SET state=?,result=?,cache_status=?,detail=?,lease=0
                WHERE graph_id=? AND name=? AND fence=? AND state='RUNNING' AND lease>?""",
                (state,canonical(result).decode() if result is not None else None,cache_status,detail,
                 job["graph_id"],job["name"],job["fence"],time.time()))
            if cur.rowcount!=1:return False
            self.event(db,job["graph_id"],job["name"],state,job["fence"],detail)
            return True

    def execute(self,job):
        p=json.loads(job["payload"])
        identity={k:self.engine for k in ("tree","dependencies","configuration","toolchain","runtime","environment","tests","policy")}
        # Only pure, content-defined computations are reusable. Commit label is not CI provenance.
        key=cache_key(job["repo"],job["sha"],identity,job["kind"],[p,job["inputs"]])
        cache_status,result=self.cache.get(job["repo"],key)
        if cache_status!="HIT":
            if job["kind"]=="aggregate":
                result={"digest":digest(job["inputs"]),"dependencies":len(job["inputs"])}
            else:
                sha=hashlib.sha256(p["text"].encode()).hexdigest()
                if job["kind"]=="verify_sha256" and sha!=p["expected"]:
                    return self.finish(job,"FAILED",None,cache_status,"SHA-256 mismatch")
                result={"sha256":sha,"bytes":len(p["text"].encode())}
            self.cache.put(job["repo"],key,result)
        return self.finish(job,"SUCCEEDED",result,cache_status,"deterministic result verified")

    def tick(self,repo,gid):
        def worker():
            job=self.claim(repo,gid)
            if job:
                try: self.execute(job)
                except Exception: self.finish(job,"FAILED",None,None,"bounded computation failed")
            return bool(job)
        with self.ledger.tx() as db: width=self.graph(db,repo,gid)["parallelism"]
        # At most 32 rounds; bounded local work; no network calls or arbitrary commands.
        with ThreadPoolExecutor(max_workers=width) as pool:
            for _ in range(32):
                if not any(list(pool.map(lambda _:worker(),range(width)))):break
        return self.status(repo,gid)

    def cancel(self,repo,gid):
        with self.ledger.tx() as db:
            self.graph(db,repo,gid)
            db.execute("UPDATE graph SET cancelled=1 WHERE id=?",(gid,))
            rows=db.execute("SELECT name,fence FROM graph_node WHERE graph_id=? AND state IN ('QUEUED','RUNNING')",(gid,)).fetchall()
            for row in rows:
                db.execute("UPDATE graph_node SET state='CANCELLED',fence=fence+1,lease=0 WHERE graph_id=? AND name=?",(gid,row["name"]))
                self.event(db,gid,row["name"],"CANCELLED",row["fence"]+1,"cancelled; stale result fenced")
        return self.status(repo,gid)
