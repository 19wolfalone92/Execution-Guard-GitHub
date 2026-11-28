"""Opt-in local service for already persisted deterministic graphs. No external writes."""
import argparse
import os
import signal
import time
from .core import GuardError, REPO
from .durable import Ledger
from .scheduler import Scheduler

class Service:
    def __init__(self,scheduler,repos):
        self.scheduler=scheduler
        self.repos=tuple(sorted(set(r.lower() for r in repos)))
        if not self.repos or len(self.repos)>8 or any(not REPO.fullmatch(r) for r in self.repos):raise GuardError("invalid service allowlist")
    def step(self):
        # Only previously persisted local graphs; never submit GitHub work.
        done=[]
        for repo in self.repos:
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
    args=parser.parse_args()
    service=Service(Scheduler(Ledger(args.db)),args.repo)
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
