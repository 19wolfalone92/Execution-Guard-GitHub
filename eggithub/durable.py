"""Persistent, fail-closed dispatch ledger; no automatic replay of ambiguous writes."""
import json
import sqlite3
import time
import uuid
import re
from contextlib import contextmanager
from urllib.parse import quote, urlencode
from .core import GuardError, require_sha, positive_id

TERMINAL = {"SUCCEEDED", "FAILED", "CANCELLED", "BLOCKED"}
STATES = set("CREATED VALIDATED QUEUED DISPATCHING DISPATCHED RUNNING VERIFYING SUCCEEDED FAILED CANCELLED INTERRUPTED RECOVERING BLOCKED UNKNOWN".split())
EDGES = {
    "CREATED": {"VALIDATED", "BLOCKED"}, "VALIDATED": {"QUEUED", "BLOCKED"},
    "QUEUED": {"DISPATCHING", "CANCELLED", "BLOCKED"},
    "DISPATCHING": {"DISPATCHED", "UNKNOWN", "RECOVERING"},
    "DISPATCHED": {"RECOVERING"}, "RUNNING": {"RECOVERING"},
    "UNKNOWN": {"RECOVERING"}, "INTERRUPTED": {"RECOVERING"},
    "RECOVERING": {"RECOVERING", "UNKNOWN", "DISPATCHED", "RUNNING", "VERIFYING", "FAILED", "CANCELLED", "BLOCKED"},
    "VERIFYING": {"SUCCEEDED", "FAILED", "BLOCKED", "RECOVERING"},
}

class Ledger:
    def __init__(self, path):
        if not path or path == ":memory:":
            raise GuardError("persistent database required")
        self.path = path
        with self.tx() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS dispatch_task (
                id TEXT PRIMARY KEY, repo TEXT NOT NULL, idem TEXT NOT NULL,
                spec TEXT NOT NULL, state TEXT NOT NULL, revision INTEGER NOT NULL,
                run_id INTEGER, updated REAL NOT NULL, detail TEXT NOT NULL,
                UNIQUE(repo,idem), UNIQUE(repo,run_id))""")
            db.execute("""CREATE TABLE IF NOT EXISTS dispatch_event (
                task_id TEXT NOT NULL, revision INTEGER NOT NULL,
                state TEXT NOT NULL, at REAL NOT NULL, detail TEXT NOT NULL,
                PRIMARY KEY(task_id,revision))""")

    @contextmanager
    def tx(self):
        db = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def create(self, repo, idem, workflow, branch, sha, *, authority=None):
        if not isinstance(idem,str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,64}",idem):
            raise GuardError("invalid idempotency key")
        spec = json.dumps([workflow,branch,sha], separators=(",",":"))
        if authority is not None and (not isinstance(authority,str) or not re.fullmatch(r"[a-f0-9-]{36}",authority)):
            raise GuardError("invalid dispatch authorization binding")
        with self.tx() as db:
            if authority is not None:
                db.execute("CREATE TABLE IF NOT EXISTS dispatch_guard(task_id TEXT PRIMARY KEY,authority TEXT NOT NULL)")
            row = db.execute("SELECT * FROM dispatch_task WHERE repo=? AND idem=?",(repo,idem)).fetchone()
            if row:
                if row["spec"] != spec:
                    raise GuardError("idempotency key conflicts with task specification")
                binding=None
                if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='dispatch_guard'").fetchone():
                    bound=db.execute("SELECT authority FROM dispatch_guard WHERE task_id=?",(row['id'],)).fetchone()
                    binding=bound['authority'] if bound else None
                if binding!=authority:raise GuardError("dispatch authorization binding conflict")
                return dict(row)
            task = str(uuid.uuid4())
            now = time.time()
            db.execute("INSERT INTO dispatch_task VALUES (?,?,?,?,?,0,NULL,?,?)",
                       (task,repo,idem,spec,"CREATED",now,"created"))
            db.execute("INSERT INTO dispatch_event VALUES (?,0,?,?,?)",(task,"CREATED",now,"created"))
            if authority is not None:db.execute("INSERT INTO dispatch_guard VALUES (?,?)",(task,authority))
            return dict(db.execute("SELECT * FROM dispatch_task WHERE id=?",(task,)).fetchone())

    def get(self, repo, task):
        with self.tx() as db:
            row = db.execute("SELECT * FROM dispatch_task WHERE repo=? AND id=?",(repo,task)).fetchone()
            if not row:
                raise GuardError("task not found in repository")
            return dict(row)

    def advance(self, row, state, detail, run_id=None, *, guard=None):
        if state not in EDGES.get(row["state"],set()):
            raise GuardError("invalid task transition")
        now = time.time()
        with self.tx() as db:
            if guard is not None:guard(db)
            try:
                cur = db.execute("""UPDATE dispatch_task SET state=?,revision=revision+1,
                    run_id=COALESCE(?,run_id),updated=?,detail=? WHERE id=? AND repo=? AND revision=?""",
                    (state,run_id,now,detail,row["id"],row["repo"],row["revision"]))
            except sqlite3.IntegrityError:
                raise GuardError("run already claimed") from None
            if cur.rowcount != 1:
                raise GuardError("concurrent state change; reread before continuing")
            db.execute("INSERT INTO dispatch_event VALUES (?,?,?,?,?)",
                       (row["id"],row["revision"]+1,state,now,detail))
            # A local expiry or ambiguous outcome cannot free an external run
            # slot. Only the correlated completed run, observed by reconciliation,
            # may close its durable reservation. VERIFYING means completed but
            # jobs/artifacts still require their own qualification.
            if row['state']=='RECOVERING' and state in {'VERIFYING','FAILED','CANCELLED'} and type(run_id) is int and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='gov_remote'").fetchone():
                db.execute("UPDATE gov_remote SET state='COMPLETED',run_id=?,completed=? WHERE task_id=? AND repo=? AND state='PENDING'",(run_id,now,row['id'],row['repo']))
            return dict(db.execute("SELECT * FROM dispatch_task WHERE id=?",(row["id"],)).fetchone())

    def history(self, repo, task):
        row = self.get(repo,task)
        with self.tx() as db:
            return [dict(x) for x in db.execute(
                "SELECT revision,state,at,detail FROM dispatch_event WHERE task_id=? ORDER BY revision DESC LIMIT 100",(row["id"],))]

class DurableDispatch:
    def __init__(self, api, ledger):
        self.api, self.ledger = api, ledger

    def submit(self, repo, workflow, branch, sha, idem, *, authority=None, send_guard=None):
        self.api.mutation_policy(repo,workflow,branch)
        require_sha(sha)
        repo = repo.lower()
        if (authority is None)!=(send_guard is None):raise GuardError("dispatch authorization binding required")
        row = self.ledger.create(repo,idem,workflow,branch,sha,authority=authority)
        # A committed DISPATCHING state is a permanent send fence, even after a crash.
        # Only the successful CAS claimant may send. Never reset this fence.
        if row["state"] == "CREATED":
            row = self.ledger.advance(row,"VALIDATED","policy and SHA syntax accepted")
        if row["state"] == "VALIDATED":
            row = self.ledger.advance(row,"QUEUED","ready for branch preflight")
        if row["state"] != "QUEUED":
            return row
        ref = self.api.call("GET",self.api.base(repo)+"/git/ref/heads/"+quote(branch,safe="/"))
        if ref.get("ref") != "refs/heads/"+branch or ref.get("object",{}).get("sha") != sha:
            return self.ledger.advance(row,"BLOCKED","branch SHA mismatch")
        row = self.ledger.advance(row,"DISPATCHING","send fence committed",guard=send_guard)
        try:
            self.api.call("POST",self.api.base(repo)+"/actions/workflows/"+quote(workflow,safe="")+"/dispatches",
                          {"ref":branch,"inputs":{"eg_task_id":row["id"],"eg_expected_sha":sha}},expected=204)
        except Exception:
            return self.ledger.advance(row,"UNKNOWN","dispatch outcome ambiguous; reconcile only")
        return self.ledger.advance(row,"DISPATCHED","API accepted; completion unverified")

    def get(self,repo,task):
        self.api.base(repo)
        return self.ledger.get(repo.lower(),task)

    def reconcile(self,repo,task):
        row = self.get(repo,task)
        repo = repo.lower()
        if row["state"] in TERMINAL or row["state"] in {"CREATED","VALIDATED","QUEUED"}:
            return row
        # Do not race a live dispatcher (transport has a 20s timeout).
        if row["state"] in {"DISPATCHING","RECOVERING"} and time.time()-row["updated"] < 60:
            return row
        row = self.ledger.advance(row,"RECOVERING","read-only reconciliation lease renewed")
        workflow,branch,sha = json.loads(row["spec"])
        # Exact correlation is a contract of the allowlisted workflow.
        # A bounded scan can miss a run; absence is never permission to resend.
        try:
            matches = []
            for page in range(1,6):
                query = urlencode({"branch":branch,"event":"workflow_dispatch","per_page":50,"page":page})
                data = self.api.call("GET",self.api.base(repo)+"/actions/workflows/"+quote(workflow,safe="")+"/runs?"+query)
                runs = data["workflow_runs"]
                matches.extend(r for r in runs if r.get("display_title") == "eg:"+task)
                if len(runs)<50: break
            if len(matches) != 1:
                return self.ledger.advance(row,"UNKNOWN","missing or nonunique correlation; no replay")
            rid = matches[0]["id"]
            positive_id(rid)
            run = self.api.run(repo,rid)
            if (run.get("head_repository","").lower()!=repo or run.get("head_sha")!=sha
                    or run.get("head_branch")!=branch or run.get("event")!="workflow_dispatch"
                    or run.get("path","").split("@",1)[0]!=".github/workflows/"+workflow
                    or run.get("id")!=rid or row["run_id"] not in (None,rid)):
                return self.ledger.advance(row,"BLOCKED","correlated run provenance mismatch")
        except Exception:
            return self.ledger.advance(row,"UNKNOWN","read failed; no replay")
        if run["status"] != "completed":
            return self.ledger.advance(row,"RUNNING","correlated run active",rid)
        if run["conclusion"] == "cancelled":
            return self.ledger.advance(row,"CANCELLED","GitHub reports cancellation",rid)
        if run["conclusion"] != "success":
            return self.ledger.advance(row,"FAILED","GitHub reports non-success",rid)
        row = self.ledger.advance(row,"VERIFYING","GitHub success; verifying job results",rid)
        try:
            jobs = self.api.jobs(repo,rid,1,50)
            if (not jobs["items"] or jobs["total_count"]!=len(jobs["items"])
                    or any(j["status"]!="completed" or j["conclusion"] not in ("success","skipped")
                           for j in jobs["items"])
                    or not any(j["conclusion"]=="success" for j in jobs["items"])):
                return self.ledger.advance(row,"BLOCKED","job verification incomplete")
        except Exception:
            return row
        return self.ledger.advance(row,"SUCCEEDED","workflow and jobs verified; artifacts not verified")
