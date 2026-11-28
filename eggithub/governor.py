"""Shared-volume admission control. Reservations are charged before work, including crashes.
This is not a distributed cloud quota service and does not measure billed runner time."""
import json,re,time,uuid
from contextlib import contextmanager
from .core import GuardError,REPO
METRICS=("api_calls","index_segments","context_bytes")
DEFAULT_GLOBAL={"api_calls":1200,"index_segments":1600,"context_bytes":16*1024*1024}
DEFAULT_PROJECT={"api_calls":400,"index_segments":400,"context_bytes":4*1024*1024}
class Governor:
    def __init__(self,ledger,global_limits=None,project_limits=None,global_slots=4,project_slots=2,clock=time.time):
        self.ledger,self.clock=ledger,clock
        self.global_limits=self.validate(global_limits or DEFAULT_GLOBAL)
        self.project_limits=self.validate(project_limits or DEFAULT_PROJECT)
        if type(global_slots)is not int or type(project_slots)is not int or not 1<=project_slots<=global_slots<=16:raise GuardError("invalid concurrency policy")
        self.global_slots,self.project_slots=global_slots,project_slots
        self.policy=json.dumps([self.global_limits,self.project_limits,global_slots,project_slots],sort_keys=True)
        with ledger.tx() as db:
            db.execute("CREATE TABLE IF NOT EXISTS gov_policy(id INTEGER PRIMARY KEY CHECK(id=1),body TEXT NOT NULL)")
            db.execute("INSERT OR IGNORE INTO gov_policy VALUES(1,?)",(self.policy,))
            if db.execute("SELECT body FROM gov_policy WHERE id=1").fetchone()[0]!=self.policy:raise GuardError("governor policy conflict")
            db.execute("""CREATE TABLE IF NOT EXISTS gov_res(id TEXT PRIMARY KEY,repo TEXT,task TEXT,operation TEXT,window INTEGER,expires REAL,state TEXT,
                requested TEXT,actual TEXT,UNIQUE(repo,task,operation))""")
            db.execute("CREATE INDEX IF NOT EXISTS gov_window ON gov_res(window,repo,state)")
            # Separate remote-run slots from local leases so reconciliation can
            # proceed even while all remote slots are occupied. No TTL release.
            db.execute("""CREATE TABLE IF NOT EXISTS gov_remote(task_id TEXT PRIMARY KEY,repo TEXT NOT NULL,
                authority TEXT NOT NULL,state TEXT NOT NULL,created REAL NOT NULL,run_id INTEGER,completed REAL)""")
    def hold_remote(self,db,repo,authority,task_id):
        """Called in the same transaction as the durable dispatch send fence."""
        repo=repo.lower();now=self.clock()
        row=db.execute("SELECT d.repo,d.state,g.authority FROM dispatch_task d JOIN dispatch_guard g ON d.id=g.task_id WHERE d.id=?",(task_id,)).fetchone()
        if not row or (row['repo'],row['state'],row['authority'])!=(repo,'QUEUED',authority):raise GuardError('remote reservation dispatch binding')
        if db.execute("SELECT count(*) FROM gov_remote WHERE state='PENDING'").fetchone()[0]>=self.global_slots:raise GuardError('remote global concurrency exhausted')
        if db.execute("SELECT count(*) FROM gov_remote WHERE state='PENDING' AND repo=?",(repo,)).fetchone()[0]>=self.project_slots:raise GuardError('remote project concurrency exhausted')
        if db.execute('SELECT 1 FROM gov_remote WHERE task_id=?',(task_id,)).fetchone():raise GuardError('remote reservation duplicate')
        db.execute("INSERT INTO gov_remote VALUES(?,?,?,'PENDING',?,NULL,NULL)",(task_id,repo,authority,now))
    @staticmethod
    def validate(values):
        if not isinstance(values,dict) or set(values)!=set(METRICS) or any(type(x)is not int or not 0<=x<=2**31 for x in values.values()):raise GuardError("invalid resource vector")
        return dict(values)
    def cleanup(self,db,now):
        # Expired reservations retain their full budget charge. Never infer work did not happen.
        db.execute("UPDATE gov_res SET state='EXPIRED' WHERE state='ACTIVE' AND expires<=?",(now,))
    def sums(self,db,window,repo=None):
        rows=db.execute("SELECT requested,actual,state FROM gov_res WHERE window=?"+(" AND repo=?" if repo else ""),(window,repo) if repo else (window,))
        total=dict.fromkeys(METRICS,0)
        for row in rows:
            value=json.loads(row["actual"] if row["state"]=="SETTLED" else row["requested"])
            for k in METRICS:total[k]+=value[k]
        return total
    def reserve(self,repo,task,operation,resources,ttl=240):
        if not isinstance(repo,str) or not REPO.fullmatch(repo):raise GuardError("invalid governor namespace")
        repo=repo.lower()
        if not isinstance(task,str) or not re.fullmatch(r"[a-zA-Z0-9_-]{8,80}",task):raise GuardError("invalid task identifier")
        if operation not in {"index","batch","snapshot","api"}:raise GuardError("unapproved operation")
        if type(ttl)is not int or not 10<=ttl<=900:raise GuardError("invalid lease")
        request=self.validate(resources);now=self.clock();window=int(now//86400)
        with self.ledger.tx() as db:
            self.cleanup(db,now)
            if db.execute("SELECT 1 FROM gov_res WHERE repo=? AND task=? AND operation=?",(repo,task,operation)).fetchone():raise GuardError("reservation already exists; no duplicate work")
            if db.execute("SELECT count(*) FROM gov_res WHERE state='ACTIVE'").fetchone()[0]>=self.global_slots:raise GuardError("global concurrency exhausted")
            if db.execute("SELECT count(*) FROM gov_res WHERE state='ACTIVE' AND repo=?",(repo,)).fetchone()[0]>=self.project_slots:raise GuardError("project concurrency exhausted")
            for scope,limits in ((None,self.global_limits),(repo,self.project_limits)):
                used=self.sums(db,window,scope)
                if any(used[k]+request[k]>limits[k] for k in METRICS):raise GuardError("resource budget exhausted; wait for next UTC window")
            key=str(uuid.uuid4())
            db.execute("INSERT INTO gov_res VALUES(?,?,?,?,?,?,'ACTIVE',?,NULL)",(key,repo,task,operation,window,now+ttl,json.dumps(request,sort_keys=True)))
            return key
    def settle(self,repo,key,actual):
        actual=self.validate(actual);now=self.clock()
        with self.ledger.tx() as db:
            self.cleanup(db,now)
            row=db.execute("SELECT * FROM gov_res WHERE id=? AND repo=?",(key,repo.lower())).fetchone()
            if not row or row["state"]!="ACTIVE":raise GuardError("reservation absent, stale or already settled")
            request=json.loads(row["requested"])
            if any(actual[k]>request[k] for k in METRICS):raise GuardError("actual exceeds reserved budget; full reservation retained")
            db.execute("UPDATE gov_res SET state='SETTLED',actual=? WHERE id=?",(json.dumps(actual,sort_keys=True),key))
    def status(self,repo):
        if not isinstance(repo,str) or not REPO.fullmatch(repo):raise GuardError("invalid governor namespace")
        now=self.clock();window=int(now//86400)
        with self.ledger.tx() as db:
            self.cleanup(db,now)
            return {"window":window,"repo":repo.lower(),"used":self.sums(db,window,repo.lower()),"limits":self.project_limits,
                    "global_used":self.sums(db,window),"global_limits":self.global_limits,
                    "remote_pending":db.execute("SELECT count(*) FROM gov_remote WHERE state='PENDING' AND repo=?",(repo.lower(),)).fetchone()[0],
                    "global_remote_pending":db.execute("SELECT count(*) FROM gov_remote WHERE state='PENDING'").fetchone()[0],"scope":"single shared SQLite volume; admission units, not billing"}
