"""Opt-in local service for already persisted deterministic graphs. No external writes."""
import argparse
import json
import os
import signal
import time
from .core import GuardError, REPO, GitHub, http_transport
from .reconcile_worker import ReconcileWorker
from .durable import Ledger
from .scheduler import Scheduler

class Service:
    def __init__(self,scheduler,repos,reconciler=None):
        self.scheduler=scheduler
        self.reconciler=reconciler
        self.repos=tuple(sorted(set(r.lower() for r in repos)))
        if not self.repos or len(self.repos)>8 or any(not REPO.fullmatch(r) for r in self.repos):raise GuardError("invalid service allowlist")
    def step(self):
        # Only previously persisted local graphs; never submit GitHub work.
        done=[]
        for repo in self.repos:
            if self.reconciler:self.reconciler.step(repo,1)
            with self.scheduler.ledger.tx() as db:
                rows=db.execute("""SELECT g.id FROM graph g WHERE g.repo=? AND g.cancelled=0 AND EXISTS
                  (SELECT 1 FROM graph_node n WHERE n.graph_id=g.id AND n.state IN ('QUEUED','RUNNING'))
                  ORDER BY g.rowid LIMIT 8""",(repo,)).fetchall()
            for row in rows:
                done.append(self.scheduler.tick(repo,row["id"]))
        return done
def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--db",required=True)
    parser.add_argument("--repo",action="append",required=True)
    parser.add_argument("--once",action="store_true")
    parser.add_argument("--reconcile-config",help="operator-controlled read-only GitHub policy JSON")
    args=parser.parse_args()
    ledger=Ledger(args.db)
    reconciler=None
    if args.reconcile_config:
        with open(args.reconcile_config,encoding="utf-8") as f:config=json.load(f)
        def read_only(method,path,body,token):
            if method!="GET":raise GuardError("service external write denied")
            return http_transport(method,path,body,token)
        api=GitHub(os.environ["EG_GITHUB_TOKEN"],config,read_only)
        reconciler=ReconcileWorker(api,ledger)
        for repo in args.repo:api.base(repo)
    service=Service(Scheduler(ledger),args.repo,reconciler)
    stopped=False
    def stop(*_):
        nonlocal stopped
        stopped=True
    signal.signal(signal.SIGTERM,stop);signal.signal(signal.SIGINT,stop)
    while not stopped:
        service.step()
        if args.once:return
        time.sleep(1)
if __name__=="__main__":main()
