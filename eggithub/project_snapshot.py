"""Compact, evidence-linked project observations. Never represents a stored ref as current."""
import hashlib,json,time
from .core import GuardError,require_sha,safe_branch
from .graphql import repository_identity
from .code_index import packed,sha
class ProjectSnapshots:
    def __init__(self,api,ledger):
        self.api,self.ledger=api,ledger
        with ledger.tx() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS project_snapshot(repo TEXT,branch TEXT,digest TEXT,body TEXT,observed REAL,
             PRIMARY KEY(repo,branch,digest))""")
    def collect(self,repo,branch,expected_sha,previous=None):
        self.api.base(repo);repo=repo.lower();require_sha(expected_sha)
        if not safe_branch(branch):raise GuardError("invalid snapshot branch")
        if previous is not None and (not isinstance(previous,str) or len(previous)!=64 or any(c not in "0123456789abcdef" for c in previous)):raise GuardError("invalid previous digest")
        from urllib.parse import quote
        refpath=self.api.base(repo)+"/git/ref/heads/"+quote(branch,safe="/")
        def verify_ref():
            ref=self.api.call("GET",refpath)
            if ref.get("ref")!="refs/heads/"+branch or ref.get("object",{}).get("sha")!=expected_sha:raise GuardError("branch changed; snapshot not published")
        verify_ref()
        result={"repo":repo,"branch":branch,"commit":expected_sha,"sections":{},"scope":"bounded live observations, not full CI qualification"}
        for name,fn in (("identity",lambda:repository_identity(self.api,repo)),("recent_runs",lambda:self.api.runs(repo,1,20))):
            try:
                data=fn()
                if name=="recent_runs":
                    runs=[r for r in data["items"] if r.get("head_sha")==expected_sha and r.get("head_branch")==branch]
                    data={"items":runs,"complete":False,"searched_page":1,"limit":20}
                if name=="identity":
                    # Quota is volatile telemetry, not a change to repository identity.
                    data={k:v for k,v in data.items() if k!="rate_limit"}
                result["sections"][name]={"status":"PASS","data":data}
            except Exception:
                result["sections"][name]={"status":"FAIL","reason":"read failed"}
        verify_ref()
        body=packed(result);digest=sha(body.encode())
        if len(body.encode())>65536:raise GuardError("snapshot response budget")
        with self.ledger.tx() as db:
            old=None
            if previous:
                row=db.execute("SELECT body FROM project_snapshot WHERE repo=? AND branch=? AND digest=?",(repo,branch,previous)).fetchone()
                if row and sha(row["body"].encode())==previous:old=json.loads(row["body"])
            db.execute("INSERT OR REPLACE INTO project_snapshot VALUES(?,?,?,?,?)",(repo,branch,digest,body,time.time()))
            db.execute("""DELETE FROM project_snapshot WHERE repo=? AND branch=? AND digest NOT IN
              (SELECT digest FROM project_snapshot WHERE repo=? AND branch=? ORDER BY observed DESC,digest LIMIT 20)""",(repo,branch,repo,branch))
        if old is not None:
            delta={k:v for k,v in result["sections"].items() if old["sections"].get(k)!=v}
            return {"repo":repo,"branch":branch,"commit":expected_sha,"digest":digest,"previous":previous,"changed_sections":delta,
                "same_snapshot":digest==previous,"full_bytes":len(body.encode()),"scope":result["scope"]}
        return {**result,"digest":digest,"full_bytes":len(body.encode())}
