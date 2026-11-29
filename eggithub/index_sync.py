"""Operator-owned persistent index synchronization. Public GitHub sources only.
No checkout, source execution, GitHub writes, remote MCP exposure, or implicit authorization.
A published branch pointer is distinct from an immutable staged commit snapshot.
"""
import json,os,subprocess,time,hashlib
from pathlib import Path
from urllib.parse import quote
from .core import GuardError,REPO,require_sha,safe_branch
from .code_index import git
from .segmented import SegmentedIndex
from .governor import Governor

class PublicSource:
    def __init__(self,api,root):
        self.api=api
        self.root=Path(root).resolve()
        self.root.mkdir(mode=0o700,parents=True,exist_ok=True)
    def head(self,repo,rid,branch):
        base=self.api.base(repo)
        identity=self.api.call("GET",base)
        if identity.get("id")!=rid or identity.get("private") is not False or str(identity.get("full_name","")).lower()!=repo:
            raise GuardError("public repository identity not verified")
        ref=self.api.call("GET",base+"/git/ref/heads/"+quote(branch,safe="/"))
        if ref.get("ref")!="refs/heads/"+branch:raise GuardError("branch identity mismatch")
        return require_sha(ref.get("object",{}).get("sha"))
    def ancestor(self,repo,base,target):
        require_sha(base);require_sha(target)
        result=self.api.call('GET',self.api.base(repo)+'/compare/'+base+'...'+target)
        if result.get('base_commit',{}).get('sha')!=base:raise GuardError('ancestry base mismatch')
        merge=require_sha(result.get('merge_base_commit',{}).get('sha'))
        status=result.get('status')
        if status not in ('ahead','identical','behind','diverged'):raise GuardError('ancestry response invalid')
        return merge==base and status in ('ahead','identical') and result.get('behind_by')==0
    def materialize(self,repo,rid,branch,sha):
        require_sha(sha)
        if not REPO.fullmatch(repo) or not safe_branch(branch):raise GuardError("unsafe mirror identity")
        self.api.base(repo)
        # Separate mirrors for branches prevent concurrent FETCH_HEAD updates.
        root=self.root/(str(rid)+"-"+hashlib.sha256(branch.encode()).hexdigest()[:24])
        root.mkdir(mode=0o700,exist_ok=True)
        env={"PATH":os.environ["PATH"],"HOME":str(self.root),"GIT_CONFIG_NOSYSTEM":"1",
             "GIT_CONFIG_GLOBAL":"/dev/null","GIT_TERMINAL_PROMPT":"0","GIT_ASKPASS":"/bin/false","GIT_LFS_SKIP_SMUDGE":"1"}
        def run(*args):
            try:
                return subprocess.run(["git","-C",str(root),"-c","protocol.file.allow=never","-c","protocol.ext.allow=never",
                  "-c","core.hooksPath=/dev/null",*args],env=env,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                  check=True,timeout=90).stdout.decode().strip()
            except (OSError,subprocess.SubprocessError):raise GuardError("public mirror fetch failed") from None
        if not (root/"HEAD").exists():run("init","--bare","-q")
        # No auth tokens or headers passed to the subprocess.
        run("fetch","--depth=1","--no-tags","--no-recurse-submodules","https://github.com/"+repo+".git","refs/heads/"+branch)
        if run("rev-parse","FETCH_HEAD")!=sha:raise GuardError("branch moved during fetch")
        return root
class Synchronizer:
    def __init__(self,ledger,index,source,governor=None,clock=time.time):
        self.ledger,self.index,self.source=ledger,index,source
        self.governor=governor or Governor(ledger)
        self.clock=clock
        with ledger.tx() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS index_sync(
                repo TEXT,branch TEXT,rid INTEGER,expires REAL,enabled INTEGER,revision INTEGER,
                fence INTEGER,lease REAL,due REAL,attempts INTEGER,state TEXT,head TEXT,tree TEXT,
                parser TEXT,digest TEXT,verified REAL,error TEXT,PRIMARY KEY(repo,branch))""")
    def key(self,repo,branch):
        if not isinstance(repo,str) or not REPO.fullmatch(repo) or not safe_branch(branch):raise GuardError("invalid sync target")
        return repo.lower(),branch
    def configure(self,repo,rid,branch,expires,expected_revision=0):
        """Operator authorization only; expiry maximum 24h. Renew explicitly, never automatically."""
        key=self.key(repo,branch);now=self.clock()
        if type(rid)is not int or rid<=0 or type(expires) not in (int,float) or not now<expires<=now+86400:
            raise GuardError("invalid sync authorization")
        if type(expected_revision)is not int or expected_revision<0:raise GuardError("invalid revision")
        with self.ledger.tx() as db:
            old=db.execute("SELECT * FROM index_sync WHERE repo=? AND branch=?",key).fetchone()
            if old:
                if old["revision"]!=expected_revision or old["rid"]!=rid:raise GuardError("sync configuration CAS or identity mismatch")
                if old["lease"]>now:raise GuardError("prior worker lease remains active")
                db.execute("""UPDATE index_sync SET expires=?,enabled=1,revision=revision+1,fence=fence+1,
                 lease=0,due=?,attempts=0,state='QUEUED',error=NULL WHERE repo=? AND branch=?""",(expires,now,*key))
            elif expected_revision==0:
                db.execute("INSERT INTO index_sync VALUES(?,?,?,?,1,1,0,0,?,0,'QUEUED',NULL,NULL,NULL,NULL,NULL,NULL)",(*key,rid,expires,now))
            else:raise GuardError("sync configuration missing")
        return self.status(*key)
    def revoke(self,repo,branch,expected_revision):
        key=self.key(repo,branch)
        with self.ledger.tx() as db:
            cur=db.execute("""UPDATE index_sync SET enabled=0,revision=revision+1,fence=fence+1,
               state='REVOKED' WHERE repo=? AND branch=? AND revision=?""",(*key,expected_revision))
            if cur.rowcount!=1:raise GuardError("sync revocation CAS failed")
        return self.status(*key)
    def status(self,repo,branch):
        key=self.key(repo,branch)
        with self.ledger.tx() as db:
            row=db.execute("SELECT * FROM index_sync WHERE repo=? AND branch=?",key).fetchone()
            if not row:raise GuardError("sync target absent")
            out=dict(row)
        out["authorization_active"]=bool(out["enabled"] and out["expires"]>self.clock())
        out["freshness"]="last_verified_only; live head check required"
        return out
    def claim(self,repo,branch):
        key=self.key(repo,branch);now=self.clock()
        with self.ledger.tx() as db:
            row=db.execute("SELECT * FROM index_sync WHERE repo=? AND branch=?",key).fetchone()
            if not row:raise GuardError("sync target absent")
            if not row["enabled"] or row["expires"]<=now or row["lease"]>now or row["due"]>now or row["state"]=="BLOCKED":
                return None
            if row["attempts"]>=3:
                db.execute("UPDATE index_sync SET state='BLOCKED',error='retry limit' WHERE repo=? AND branch=?",key)
                return None
            db.execute("""UPDATE index_sync SET fence=fence+1,lease=?,state='RUNNING',attempts=attempts+1
                 WHERE repo=? AND branch=?""",(now+600,*key))
            return dict(db.execute("SELECT * FROM index_sync WHERE repo=? AND branch=?",key).fetchone())
    def finish(self,row,head=None,tree=None,digest=None,error=None,blocked=False,deferred=False):
        now=self.clock();key=(row["repo"],row["branch"])
        with self.ledger.tx() as db:
            current=db.execute("SELECT * FROM index_sync WHERE repo=? AND branch=?",key).fetchone()
            if current["fence"]!=row["fence"] or not current["enabled"] or current["expires"]<=now or current["lease"]<=now:
                raise GuardError("stale or revoked synchronization worker")
            if error is not None:
                state="DEFERRED" if deferred else "BLOCKED" if blocked or row["attempts"]>=3 else "RETRY"
                db.execute("UPDATE index_sync SET state=?,lease=0,due=?,error=?,attempts=? WHERE repo=? AND branch=?",
                  (state,now+min(3600,300*2**(row["attempts"]-1)),error,max(0,row["attempts"]-1) if deferred else row["attempts"],*key))
            else:
                require_sha(head);require_sha(tree)
                snapshot=db.execute("SELECT state,root_digest FROM seg_snap WHERE repo=? AND sha=? AND version=?",
                     (row["repo"],head,self.index.version)).fetchone()
                if not snapshot or snapshot["state"]!="READY" or snapshot["root_digest"]!=digest:raise GuardError("index publication not verified")
                db.execute("""UPDATE index_sync SET state='READY',lease=0,due=?,attempts=0,head=?,tree=?,
                 parser=?,digest=?,verified=?,error=NULL WHERE repo=? AND branch=?""",
                 (now+300,head,tree,self.index.version,digest,now,*key))
        return self.status(*key)
    def tick(self,repo,branch):
        row=self.claim(repo,branch)
        if row is None:return self.status(repo,branch)
        repo=row["repo"];branch=row["branch"];rid=row["rid"]
        task="sync-"+str(row["fence"])+"-"+hashlib.sha256(branch.encode()).hexdigest()[:16]
        def reservation(suffix,operation,calls,segments):
            return self.governor.reserve(repo,task+suffix,operation,
                {"api_calls":calls,"index_segments":segments,"context_bytes":65536},ttl=900)
        def settle(token,calls,segments,context=0):
            self.governor.settle(repo,token,{"api_calls":calls,"index_segments":segments,"context_bytes":context})
        try:
            token=reservation("-head","api",2,0)
        except GuardError:
            return self.finish(row,error="resource admission denied",deferred=True)
        try:
            head=self.source.head(repo,rid,branch)
            settle(token,2,0)
        except Exception:
            return self.finish(row,error="head lookup failed")
        unchanged=head==row["head"] and row["parser"]==self.index.version
        verify_ancestry=row["head"] is not None and row["head"]!=head
        calls=2+int(verify_ancestry)
        try:
            token=reservation("-check","api" if unchanged else "index",calls,0 if unchanged else 313)
        except GuardError:
            return self.finish(row,error="resource admission denied",deferred=True)
        try:
            if unchanged:
                if self.source.head(repo,rid,branch)!=head:raise GuardError("branch moved during check")
                settle(token,2,0,65536)
                out=self.finish(row,head,row["tree"],row["digest"])
                return {**out,"work":"UNCHANGED","parsed":0,"source_bytes_read":0}
            if verify_ancestry and not self.source.ancestor(repo,row['head'],head):
                settle(token,1,0)
                return self.finish(row,error='non-fast-forward update; explicit operator review required',blocked=True)
            root=self.source.materialize(repo,rid,branch,head)
            tree=require_sha(git(root,"rev-parse",head+"^{tree}").decode().strip())
            result=self.index.build(repo,root,head)
            if result["state"]!="READY":raise GuardError("index incomplete")
            summary=self.index.summary(repo,head)
            if summary["files"]!=result["files"]:raise GuardError("index count mismatch")
            if self.source.head(repo,rid,branch)!=head:raise GuardError("branch moved before publication")
            settle(token,calls,result["processed_segments"]+result["resumed_segments"],65536)
            out=self.finish(row,head,tree,result["root_digest"])
            return {**out,"work":"INDEXED","index":result,"summary":summary,
                    "ancestry":"FAST_FORWARD_VERIFIED" if verify_ancestry else "INITIAL_OR_SAME_HEAD"}
        except Exception:
            return self.finish(row,error="synchronization failed or source moved")
