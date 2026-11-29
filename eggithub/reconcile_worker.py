"""Bounded read-only reconciliation of existing durable dispatch records. Never resends."""
import time
from .core import GuardError
from .durable import DurableDispatch,TERMINAL
ACTIVE=("DISPATCHING","DISPATCHED","RUNNING","VERIFYING","UNKNOWN","RECOVERING","INTERRUPTED")
class ReconcileWorker:
    def __init__(self,api,ledger,clock=time.time,lease=90,max_attempts=12):
        if api.allow_mutations:raise GuardError("reconciliation worker must be read only")
        if not 60<=lease<=600 or not 1<=max_attempts<=32:raise GuardError("invalid reconciliation budget")
        self.api,self.ledger,self.clock,self.lease,self.max_attempts=api,ledger,clock,lease,max_attempts
        self.dispatch=DurableDispatch(api,ledger)
        with ledger.tx() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS reconcile_work(
                repo TEXT NOT NULL,task TEXT NOT NULL,attempt INTEGER NOT NULL,fence INTEGER NOT NULL,
                lease_until REAL NOT NULL,next_at REAL NOT NULL,state TEXT NOT NULL,detail TEXT NOT NULL,
                PRIMARY KEY(repo,task))""")
    def claim(self,repo):
        self.api.base(repo);repo=repo.lower();now=self.clock()
        with self.ledger.tx() as db:
            # At most eight candidates per invocation; never create or send a dispatch.
            q=",".join("?" for _ in ACTIVE)
            row=db.execute(f"""SELECT t.id,t.state,w.attempt,w.fence FROM dispatch_task t
                 LEFT JOIN reconcile_work w ON w.repo=t.repo AND w.task=t.id
                 WHERE t.repo=? AND t.state IN ({q}) AND
                 (w.task IS NULL OR (w.state='PENDING' AND w.next_at<=? AND w.lease_until<=?))
                 ORDER BY t.updated,t.id LIMIT 1""",(repo,*ACTIVE,now,now)).fetchone()
            if row is None:return None
            attempt=(row["attempt"] or 0)+1;fence=(row["fence"] or 0)+1
            if attempt>self.max_attempts:
                db.execute("UPDATE reconcile_work SET state='DEAD_LETTER',detail='retry budget exhausted' WHERE repo=? AND task=?",(repo,row["id"]))
                return None
            db.execute("""INSERT INTO reconcile_work VALUES(?,?,?,?,?,?,'PENDING','claimed')
                ON CONFLICT(repo,task) DO UPDATE SET attempt=excluded.attempt,fence=excluded.fence,
                lease_until=excluded.lease_until,next_at=excluded.next_at,detail='claimed'""",
                (repo,row["id"],attempt,fence,now+self.lease,now))
            return {"repo":repo,"task":row["id"],"attempt":attempt,"fence":fence}
    def finish(self,job,state,detail):
        now=self.clock()
        terminal=state in TERMINAL
        queue="DONE" if terminal else ("DEAD_LETTER" if job["attempt"]>=self.max_attempts else "PENDING")
        delay=min(60,2**min(job["attempt"],6))
        with self.ledger.tx() as db:
            cur=db.execute("""UPDATE reconcile_work SET lease_until=0,next_at=?,state=?,detail=?
                WHERE repo=? AND task=? AND fence=? AND state='PENDING' AND lease_until>?""",
                (now+delay,queue,detail,job["repo"],job["task"],job["fence"],now))
            return cur.rowcount==1
    def step(self,repo,limit=4):
        if type(limit) is not int or not 1<=limit<=8:raise GuardError("invalid reconciliation batch")
        results=[]
        for _ in range(limit):
            job=self.claim(repo)
            if job is None:break
            try:
                row=self.dispatch.reconcile(repo,job["task"])
                state=row["state"];detail="observed:"+state
            except Exception:
                state="UNKNOWN";detail="reconciliation read failed"
            accepted=self.finish(job,state,detail)
            results.append({"task":job["task"],"state":state,"queue_update":accepted})
        return results
    def status(self,repo,task):
        self.api.base(repo)
        with self.ledger.tx() as db:
            row=db.execute("SELECT * FROM reconcile_work WHERE repo=? AND task=?",(repo.lower(),task)).fetchone()
            return dict(row) if row else None
