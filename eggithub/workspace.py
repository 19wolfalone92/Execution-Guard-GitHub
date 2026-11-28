"""Durable owner-scoped engineering context workspace.
Read-context and operator-granted gateway scopes share the same state machine.
Operator creates task scope; the worker cannot change repository, branch, commit or budget.
"""
import json,re,time,uuid
from .core import GuardError,REPO,require_sha,safe_branch
from .code_index import packed,sha
from .engineering_context import hex64
STAGES=("CREATED","VALIDATED","RESTORING","READY","ANALYZING","VERIFYING","SUCCEEDED")
TERMINAL={"SUCCEEDED","PARTIAL","FAILED","BLOCKED","CANCELLED"}
def identifier(s):
    if not isinstance(s,str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}",s):raise GuardError("invalid workspace identifier")
    return s
class Workspaces:
    def __init__(self,ledger,owner,clock=time.time):
        self.ledger,self.owner,self.clock=ledger,identifier(owner),clock
        with ledger.tx() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS eng_workspace(
                id TEXT PRIMARY KEY,owner TEXT NOT NULL,repo TEXT NOT NULL,task TEXT NOT NULL,
                spec TEXT NOT NULL,state TEXT NOT NULL,revision INTEGER NOT NULL,fence INTEGER NOT NULL,
                lease REAL NOT NULL,attempts INTEGER NOT NULL,expires REAL NOT NULL,result TEXT,
                UNIQUE(owner,repo,task))""")
            db.execute("""CREATE TABLE IF NOT EXISTS eng_event(id TEXT NOT NULL,revision INTEGER NOT NULL,state TEXT NOT NULL,at REAL NOT NULL,detail TEXT NOT NULL,PRIMARY KEY(id,revision))""")
            db.execute("""CREATE TABLE IF NOT EXISTS eng_fact(owner TEXT,repo TEXT,branch TEXT,commit_sha TEXT,id TEXT,body TEXT,digest TEXT,at REAL,PRIMARY KEY(owner,repo,branch,id))""")
    def create(self,repo,rid,branch,commit,task,names,budget,expires,*,scope=None):
        if not isinstance(repo,str) or not REPO.fullmatch(repo) or type(rid)is not int or rid<=0 or not safe_branch(branch):raise GuardError("workspace target")
        require_sha(commit);identifier(task)
        if not isinstance(names,list) or not 1<=len(names)<=8 or any(not isinstance(x,str) or not 1<=len(x)<=128 for x in names):raise GuardError("workspace symbols")
        if type(budget)is not int or not 4096<=budget<=49152 or type(expires) not in (int,float) or not self.clock()<expires<=self.clock()+86400:raise GuardError("workspace authorization")
        repo=repo.lower();spec={"repository_id":rid,"branch":branch,"commit":commit,"symbols":names,"budget":budget,
            "operations":["READ_CONTEXT"],"mandatory_tests":"FULL","authorization_expires":expires}
        if scope is not None:
            if not isinstance(scope,dict) or set(scope)!={"mode","params","max_api_calls","catalog_sha256"}:raise GuardError("gateway scope schema")
            spec.update(operations=[scope["mode"]],gateway=scope)
        spec=packed(spec)
        with self.ledger.tx() as db:
            row=db.execute("SELECT * FROM eng_workspace WHERE owner=? AND repo=? AND task=?",(self.owner,repo,task)).fetchone()
            if row:
                if row["spec"]!=spec:raise GuardError("workspace idempotency conflict")
                return dict(row)
            if db.execute("SELECT count(*) FROM eng_workspace WHERE owner=?",(self.owner,)).fetchone()[0]>=1000:raise GuardError("workspace retention budget")
            wid=str(uuid.uuid4())
            db.execute("INSERT INTO eng_workspace VALUES(?,?,?,?,?,'CREATED',0,0,0,0,?,NULL)",(wid,self.owner,repo,task,spec,expires))
            db.execute("INSERT INTO eng_event VALUES(?,0,'CREATED',?,'operator scope registered')",(wid,self.clock()))
        return self.get(repo,wid)
    def row(self,db,repo,wid):
        if not isinstance(repo,str) or not REPO.fullmatch(repo):raise GuardError("workspace repository")
        row=db.execute("SELECT * FROM eng_workspace WHERE id=? AND owner=? AND repo=?",(identifier(wid),self.owner,repo.lower())).fetchone()
        if not row:raise GuardError("workspace absent in owner/project namespace")
        return dict(row)
    def get(self,repo,wid):
        with self.ledger.tx() as db:return self.row(db,repo,wid)
    def event(self,db,row,state,detail,**fields):
        revision=row["revision"]+1
        values={"state":state,"revision":revision,**fields}
        cur=db.execute("UPDATE eng_workspace SET "+",".join(k+"=?" for k in values)+" WHERE id=? AND revision=?",(*values.values(),row["id"],row["revision"]))
        if cur.rowcount!=1:raise GuardError("workspace transition CAS")
        db.execute("INSERT INTO eng_event VALUES(?,?,?,?,?)",(row["id"],revision,state,self.clock(),detail))
        return self.row(db,row["repo"],row["id"])
    def claim(self,repo,wid,expected_revision=None):
        with self.ledger.tx() as db:
            r=self.row(db,repo,wid);now=self.clock()
            if expected_revision is not None and (type(expected_revision)is not int or r["revision"]!=expected_revision):raise GuardError("workspace claim CAS")
            if r["state"] in TERMINAL:return None
            if r["expires"]<=now:return self.event(db,r,"BLOCKED","authorization expired",fence=r["fence"]+1,lease=0)
            if r["lease"]>now:return None
            if r["attempts"]>=3:return self.event(db,r,"BLOCKED","attempt limit",fence=r["fence"]+1,lease=0)
            state="VALIDATED" if r["state"]=="CREATED" else "RECOVERING"
            return self.event(db,r,state,"claim",fence=r["fence"]+1,lease=min(now+180,r["expires"]),attempts=r["attempts"]+1)
    def advance(self,repo,wid,fence,revision,state,detail,result=None):
        with self.ledger.tx() as db:
            r=self.row(db,repo,wid);now=self.clock()
            if r["fence"]!=fence or r["revision"]!=revision or r["lease"]<=now or r["expires"]<=now or r["state"] in TERMINAL:
                raise GuardError("stale, expired or revoked worker")
            allowed={"VALIDATED":{"RESTORING"},"RECOVERING":{"RESTORING"},"RESTORING":{"READY"},"READY":{"ANALYZING"},
                "ANALYZING":{"VERIFYING"},"VERIFYING":{"SUCCEEDED"}}
            if state not in allowed.get(r["state"],set())|{"FAILED","BLOCKED","PARTIAL"}:raise GuardError("workspace transition denied")
            extra={}
            if state=="SUCCEEDED" or (state in {"PARTIAL","FAILED","BLOCKED"} and result is not None):
                spec=json.loads(r["spec"])
                if "gateway" in spec and (not isinstance(result,dict) or result.get("operation_status")!=state or result.get("mode")!=spec["gateway"]["mode"]):raise GuardError("gateway evidence status")
                if not isinstance(result,dict) or result.get("commit")!=spec["commit"] or result.get("repository_id")!=spec["repository_id"] or result.get("repo")!=r["repo"] or result.get("branch")!=spec["branch"]:raise GuardError("workspace result identity")
                if result.get("unchanged") is not False or hex64(result.get("digest"))!=sha(packed({k:v for k,v in result.items() if k not in {"digest","unchanged"}}).encode()):raise GuardError("workspace result digest")
                body=packed(result)
                if len(body.encode())>spec["budget"]:raise GuardError("workspace result budget")
                extra["result"]=body
            elif result is not None:raise GuardError("only verified terminal result is stored")
            if state in TERMINAL:extra["lease"]=0
            return self.event(db,r,state,identifier(detail),**extra)
    def cancel(self,repo,wid,expected_revision):
        with self.ledger.tx() as db:
            r=self.row(db,repo,wid)
            if type(expected_revision)is not int or expected_revision!=r["revision"] or r["state"] in TERMINAL:raise GuardError("workspace revocation CAS")
            return self.event(db,r,"CANCELLED","authorization revoked",fence=r["fence"]+1,lease=0)
    def history(self,repo,wid):
        with self.ledger.tx() as db:
            self.row(db,repo,wid)
            return [dict(x) for x in db.execute("SELECT revision,state,at,detail FROM eng_event WHERE id=? ORDER BY revision",(wid,))]
    def run(self,repo,wid,context):
        initial=self.get(repo,wid)
        if json.loads(initial["spec"]).get("operations")!=["READ_CONTEXT"] or "gateway" in json.loads(initial["spec"]):raise GuardError("use authorized gateway")
        r=self.claim(repo,wid)
        if r is None or r["state"] in TERMINAL:return self.get(repo,wid)
        spec=json.loads(r["spec"]);f=r["fence"]
        def step(state,detail,result=None):
            nonlocal r
            r=self.advance(repo,wid,f,r["revision"],state,detail,result)
        try:
            step("RESTORING","catalog-check")
            record=context.catalog.record(repo,spec["branch"],spec["commit"])
            if record["repository_id"]!=spec["repository_id"]:raise GuardError("workspace repository identity")
            step("READY","scope-matched");step("ANALYZING","context-read")
            value=context.get(repo,spec["branch"],spec["commit"],spec["symbols"],budget=spec["budget"])
            step("VERIFYING","context-returned")
            step("SUCCEEDED","read-context-verified",value)
        except GuardError:
            step("BLOCKED","context-or-authorization-failed")
        return r
    def add_fact(self,repo,branch,commit,fact_id,status,level,source,evidence,statement):
        # Operator assertions, not a truth oracle. No hidden reasoning or credentials.
        if not isinstance(repo,str) or not REPO.fullmatch(repo) or not safe_branch(branch):raise GuardError("fact namespace")
        require_sha(commit);identifier(fact_id)
        if status not in {"VERIFIED","OBSERVED","REPORTED","HYPOTHESIS","STALE","SUPERSEDED"} or type(level)is not int or not 0<=level<=7:raise GuardError("fact classification")
        if not all(isinstance(s,str) and 1<=len(s)<=1024 for s in (source,evidence,statement)):raise GuardError("fact bounds")
        if status=="VERIFIED" and level<1:raise GuardError("verified fact requires explicit verification level")
        body=packed({"status":status,"verification_level":level,"source":source,"evidence":evidence,"statement":statement})
        digest=sha(body.encode());repo=repo.lower()
        with self.ledger.tx() as db:
            existing=db.execute("SELECT commit_sha,digest FROM eng_fact WHERE owner=? AND repo=? AND branch=? AND id=?",(self.owner,repo,branch,fact_id)).fetchone()
            if existing:
                if existing["commit_sha"]!=commit or existing["digest"]!=digest:raise GuardError("immutable fact conflict")
                return digest
            if db.execute("SELECT count(*) FROM eng_fact WHERE owner=? AND repo=? AND branch=?",(self.owner,repo,branch)).fetchone()[0]>=1000:raise GuardError("fact retention budget")
            db.execute("INSERT INTO eng_fact VALUES(?,?,?,?,?,?,?,?)",(self.owner,repo,branch,commit,fact_id,body,digest,self.clock()))
        return digest
    def facts(self,repo,branch,commit):
        require_sha(commit)
        if not isinstance(repo,str) or not REPO.fullmatch(repo) or not safe_branch(branch):raise GuardError("fact namespace")
        with self.ledger.tx() as db:
            rows=db.execute("SELECT * FROM eng_fact WHERE owner=? AND repo=? AND branch=? ORDER BY at DESC,id LIMIT 50",(self.owner,repo.lower(),branch)).fetchall()
            out=[]
            for r in rows:
                if sha(r["body"].encode())!=r["digest"]:raise GuardError("fact integrity")
                out.append({"id":r["id"],"commit":r["commit_sha"],"at":r["at"],"digest":r["digest"],**json.loads(r["body"]),
                    "freshness":"pinned_commit" if r["commit_sha"]==commit else "STALE"})
            return out
