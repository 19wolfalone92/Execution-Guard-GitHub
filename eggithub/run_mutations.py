"""Persistent fences for cancellation and failed-job rerun; no replay on ambiguity."""
import time
import re
import uuid
from .core import GuardError, positive_id, require_sha

class RunMutations:
    def __init__(self,api,ledger):
        self.api,self.ledger=api,ledger
        with ledger.tx() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS run_mutation (
                id TEXT PRIMARY KEY,repo TEXT NOT NULL,idem TEXT NOT NULL,run_id INTEGER NOT NULL,
                operation TEXT NOT NULL,attempt INTEGER NOT NULL,sha TEXT NOT NULL,
                state TEXT NOT NULL,updated REAL NOT NULL,detail TEXT NOT NULL,
                UNIQUE(repo,idem), UNIQUE(repo,run_id,operation,attempt))""")

    def get(self,repo,mutation_id):
        self.api.base(repo)
        with self.ledger.tx() as db:
            row=db.execute("SELECT * FROM run_mutation WHERE repo=? AND id=?",(repo.lower(),mutation_id)).fetchone()
            if not row: raise GuardError("mutation not found")
            return dict(row)

    def verify_run(self,repo,rid,sha):
        run=self.api.run(repo,rid)
        path=run.get("path")
        source=run.get("head_repository")
        if (run.get("id")!=rid or run.get("head_sha")!=sha or not isinstance(source,str)
            or source.lower()!=repo or run.get("event") not in ("push","workflow_dispatch")
            or not isinstance(path,str) or not path.startswith(".github/workflows/")):
            raise GuardError("run provenance denied")
        self.api.mutation_policy(repo,path[len(".github/workflows/"):].split("@",1)[0],run.get("head_branch"))
        return run

    def finish(self,row,state,detail):
        with self.ledger.tx() as db:
            cur=db.execute("UPDATE run_mutation SET state=?,updated=?,detail=? WHERE id=? AND state=? AND updated=?",
                (state,time.time(),detail,row["id"],row["state"],row["updated"]))
            if cur.rowcount!=1: raise GuardError("concurrent mutation reconciliation")
        return self.get(row["repo"],row["id"])

    def submit(self,repo,rid,operation,sha,attempt,idem):
        self.api.base(repo)
        repo=repo.lower()
        require_sha(sha)
        positive_id(rid)
        positive_id(attempt)
        if not self.api.allow_mutations or operation not in ("cancel","rerun-failed-jobs"):
            raise GuardError("operation denied")
        if not isinstance(idem,str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,64}",idem):
            raise GuardError("invalid idempotency key")
        def existing(db):
            row=db.execute("SELECT * FROM run_mutation WHERE repo=? AND idem=?",(repo,idem)).fetchone()
            if row:
                if (row["run_id"],row["operation"],row["attempt"],row["sha"])!=(rid,operation,attempt,sha):
                    raise GuardError("idempotency key conflict")
                return dict(row)
            row=db.execute("SELECT * FROM run_mutation WHERE repo=? AND run_id=? AND operation=? AND attempt=?",
                           (repo,rid,operation,attempt)).fetchone()
            if row: raise GuardError("run operation already fenced for attempt")
        with self.ledger.tx() as db:
            row=existing(db)
        if row: return row
        run=self.verify_run(repo,rid,sha)
        if run.get("run_attempt")!=attempt:
            raise GuardError("run attempt changed")
        if operation=="cancel" and run["status"] not in ("queued","in_progress","waiting","pending","requested"):
            raise GuardError("run not active")
        if operation=="rerun-failed-jobs" and (run["status"]!="completed" or run["conclusion"] not in ("failure","timed_out")):
            raise GuardError("run not eligible")
        with self.ledger.tx() as db:
            row=existing(db)
            if row: return row
            mid=str(uuid.uuid4())
            db.execute("INSERT INTO run_mutation VALUES (?,?,?,?,?,?,?,?,?,?)",
                       (mid,repo,idem,rid,operation,attempt,sha,"SEND_FENCED",time.time(),"send fence committed"))
        row=self.get(repo,mid)
        try:
            self.api.call("POST",self.api.base(repo)+"/actions/runs/"+str(rid)+"/"+operation,
                          expected=202 if operation=="cancel" else 201)
        except Exception:
            return self.finish(row,"UNKNOWN","ambiguous response; never replay")
        return self.finish(row,"ACCEPTED","API accepted; effect not verified")

    def reconcile(self,repo,mid):
        row=self.get(repo,mid)
        if row["state"] in ("EFFECT_OBSERVED","BLOCKED"):
            return row
        if row["state"]=="SEND_FENCED" and time.time()-row["updated"]<60:
            return row
        run=self.verify_run(row["repo"],row["run_id"],row["sha"])
        attempt=run.get("run_attempt")
        if type(attempt) is not int:
            return self.finish(row,"UNKNOWN","attempt unavailable")
        if row["operation"]=="cancel":
            if attempt==row["attempt"] and run["status"]=="completed" and run["conclusion"]=="cancelled":
                return self.finish(row,"EFFECT_OBSERVED","cancellation observed; causal attribution unverified")
            if attempt!=row["attempt"] or run["status"]=="completed":
                return self.finish(row,"BLOCKED","requested cancellation effect not observed")
        else:
            if attempt==row["attempt"]+1:
                return self.finish(row,"EFFECT_OBSERVED","next attempt observed; completion and causality unverified")
            if attempt>row["attempt"]+1:
                return self.finish(row,"BLOCKED","multiple attempts; ambiguous attribution")
        return self.finish(row,"UNKNOWN","effect not yet observed; no replay")
