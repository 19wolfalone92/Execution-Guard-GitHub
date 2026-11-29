"""Operator-only CLI. Use a protected local configuration and credential store.
No daemon installed or launched by this package. The serve command is finite and opt-in."""
import argparse,json,os,time
from .core import GitHub,GuardError
from .durable import Ledger
from .segmented import SegmentedIndex
from .index_sync import Synchronizer,PublicSource
def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db",required=True)
    p.add_argument("--mirror",required=True)
    p.add_argument("--config",required=True,help="trusted local GitHub read-only allowlist")
    p.add_argument("--repo",required=True)
    p.add_argument("--branch",required=True)
    sub=p.add_subparsers(dest="action",required=True)
    c=sub.add_parser("authorize")
    c.add_argument("--repository-id",required=True,type=int)
    c.add_argument("--seconds",required=True,type=int)
    c.add_argument("--expected-revision",type=int,default=0)
    q=sub.add_parser("revoke");q.add_argument("--expected-revision",required=True,type=int)
    sub.add_parser("status");sub.add_parser("tick")
    s=sub.add_parser("serve");s.add_argument("--seconds",required=True,type=int)
    a=p.parse_args()
    with open(a.config,encoding="utf-8") as f:config=json.load(f)
    api=GitHub(os.environ["EG_GITHUB_TOKEN"],config)
    if api.allow_mutations:raise GuardError("synchronization requires read-only configuration")
    api.base(a.repo)
    ledger=Ledger(a.db);index=SegmentedIndex(ledger,multilingual=True)
    sync=Synchronizer(ledger,index,PublicSource(api,a.mirror))
    if a.action=="authorize":
        if not 60<=a.seconds<=86400:raise GuardError("authorization duration 60..86400")
        result=sync.configure(a.repo,a.repository_id,a.branch,time.time()+a.seconds,a.expected_revision)
    elif a.action=="revoke":result=sync.revoke(a.repo,a.branch,a.expected_revision)
    elif a.action=="status":result=sync.status(a.repo,a.branch)
    elif a.action=="tick":result=sync.tick(a.repo,a.branch)
    else:
        if not 60<=a.seconds<=86400:raise GuardError("service duration 60..86400")
        end=time.monotonic()+a.seconds
        result=sync.status(a.repo,a.branch)
        while time.monotonic()<end and result["authorization_active"] and result["state"]!="BLOCKED":
            result=sync.tick(a.repo,a.branch)
            print(json.dumps(result),flush=True)
            wait=min(300,max(0,end-time.monotonic()))
            if wait<=0:break
            time.sleep(wait)
    print(json.dumps(result),flush=True)
if __name__=="__main__":main()
