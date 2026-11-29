"""Durable GitHub push hint intake. The event is never an authority for current HEAD.
No deployed webhook endpoint. Validated events only wake an already-authorized sync.
"""
import hashlib,hmac,json,re,time
from .core import GuardError,REPO,require_sha
class PushInbox:
    def __init__(self,ledger,secret,clock=time.time):
        if not isinstance(secret,bytes) or not 32<=len(secret)<=256:raise GuardError("operator webhook secret")
        self.ledger,self.secret,self.clock=ledger,secret,clock
        with ledger.tx() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS index_push_inbox(repo TEXT,branch TEXT,delivery TEXT,digest TEXT,
             before_sha TEXT,after_sha TEXT,forced INTEGER,deleted INTEGER,received REAL,PRIMARY KEY(repo,branch,delivery))""")
    def accept(self,body,signature,delivery,event):
        if type(body)is not bytes or not 1<=len(body)<=65536 or event!="push" or not isinstance(delivery,str) or not re.fullmatch(r"[A-Za-z0-9-]{8,80}",delivery):raise GuardError("invalid push envelope")
        expected="sha256="+hmac.new(self.secret,body,hashlib.sha256).hexdigest()
        if not isinstance(signature,str) or len(signature)!=71 or not hmac.compare_digest(signature,expected):raise GuardError("webhook signature denied")
        try:
            p=json.loads(body);r=p["repository"];repo=r["full_name"].lower();rid=r["id"];ref=p["ref"]
            if not REPO.fullmatch(repo) or type(rid)is not int or not ref.startswith("refs/heads/"):raise ValueError()
            branch=ref[len("refs/heads/"):];before=require_sha(p["before"]);after=require_sha(p["after"])
            forced=p["forced"];deleted=p["deleted"]
            if type(forced)is not bool or type(deleted)is not bool or deleted!=(after=="0"*40):raise ValueError()
        except (ValueError,TypeError,KeyError,AttributeError,RecursionError):raise GuardError("invalid push body") from None
        digest=hashlib.sha256(body).hexdigest();now=self.clock()
        with self.ledger.tx() as db:
            sync=db.execute("SELECT * FROM index_sync WHERE repo=? AND branch=?",(repo,branch)).fetchone()
            if not sync or sync["rid"]!=rid or not sync["enabled"] or sync["expires"]<=now:raise GuardError("sync authorization denied")
            old=db.execute("SELECT digest FROM index_push_inbox WHERE repo=? AND branch=? AND delivery=?",(repo,branch,delivery)).fetchone()
            if old:
                if old["digest"]!=digest:raise GuardError("delivery conflict")
                return {"status":"DUPLICATE","repo":repo,"branch":branch,"delivery":delivery}
            if db.execute("SELECT count(*) FROM index_push_inbox WHERE repo=? AND branch=?",(repo,branch)).fetchone()[0]>=4096:raise GuardError("webhook inbox retention budget")
            db.execute("INSERT INTO index_push_inbox VALUES(?,?,?,?,?,?,?,?,?)",(repo,branch,delivery,digest,before,after,int(forced),int(deleted),now))
            # Out-of-order or missed events cannot regress an immutable pointer.
            # A running worker is not interrupted; subsequent scheduled reconciliation handles the hint.
            if sync["lease"]<=now and sync["state"]!="BLOCKED":db.execute("UPDATE index_sync SET due=min(due,?) WHERE repo=? AND branch=?",(now,repo,branch))
        return {"status":"HINT_ACCEPTED","repo":repo,"branch":branch,"delivery":delivery,
                "force_push_hint":forced,"deleted_hint":deleted,"authority":"live HEAD required; event not applied as snapshot"}
