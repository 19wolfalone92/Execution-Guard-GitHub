"""Compare identical real unit suites with 1 vs 2 workers, not synthetic load."""
import concurrent.futures
import json
import os
import re
import resource
import subprocess
import sys
import time
from pathlib import Path

GROUPS=(("tests.test_core",),("tests.test_durable","tests.test_resources","tests.test_v03","tests.test_live_helpers","tests.test_persistence","tests.test_code_index","tests.test_selection","tests.test_reconcile_worker","tests.test_segmented","tests.test_governor","tests.test_state_backup","tests.test_index_sync","tests.test_large_files","tests.test_stored_index","tests.test_workspace","tests.test_index_delta","tests.test_release_plan","tests.test_push_inbox"))

def run_group(group):
    start=time.perf_counter()
    p=subprocess.run([sys.executable,"-m","unittest","-v",*group],
                     capture_output=True,text=True,timeout=60)
    match=re.search(r"Ran (\d+) tests?",p.stderr)
    print(p.stderr,flush=True)
    if p.returncode or not match: raise RuntimeError("unit suite failed")
    return {"modules":list(group),"tests":int(match.group(1)),"wall_seconds":time.perf_counter()-start}

def measure(workers):
    start=time.perf_counter()
    before=resource.getrusage(resource.RUSAGE_CHILDREN)
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        groups=list(pool.map(run_group,GROUPS))
    after=resource.getrusage(resource.RUSAGE_CHILDREN)
    return {"workers":workers,"wall_seconds":time.perf_counter()-start,
            "child_cpu_seconds":after.ru_utime+after.ru_stime-before.ru_utime-before.ru_stime,
            "groups":groups,"tests":sum(g["tests"] for g in groups)}

def main():
    sequential=measure(1)
    parallel=measure(2)
    if sequential["tests"]!=parallel["tests"]: raise RuntimeError("workload mismatch")
    result={"source_commit":subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip(),
            "run_id":os.environ.get("GITHUB_RUN_ID"),"cpu_count":os.cpu_count(),
            "sequential":sequential,"parallel":parallel,
            "wall_speedup":sequential["wall_seconds"]/parallel["wall_seconds"],
            "scope":"single runner, real unit suites, one measurement; not billed minutes"}
    Path("evidence").mkdir(exist_ok=True)
    Path("evidence/benchmark.json").write_text(json.dumps(result,indent=2)+"\n")
    print("BENCHMARK_JSON="+json.dumps(result,separators=(",",":")),flush=True)

if __name__=="__main__": main()
