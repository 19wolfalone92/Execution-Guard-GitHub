"""Fixed internal fixture builds; no user-supplied commands."""
import hashlib
import json
import os
import subprocess
import sys
import time
import zipapp
from pathlib import Path
from eggithub.engines import verify_zip
def run(args,cwd=None):
    start=time.perf_counter()
    p=subprocess.run(args,cwd=cwd,check=True,capture_output=True,text=True,timeout=60)
    return p.stdout,time.perf_counter()-start
def main():
    root=Path.cwd()
    out=root/"fixture-evidence"
    out.mkdir(exist_ok=True)
    sha=subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip()
    py=out/"fixture.pyz"
    start=time.perf_counter()
    zipapp.create_archive(root/"fixtures/python",py,compressed=True)
    build_time=time.perf_counter()-start
    digest=hashlib.sha256(py.read_bytes()).hexdigest()
    verify_zip(py.read_bytes(),digest)
    expected=hashlib.sha256(b"abc").hexdigest()
    assert run([sys.executable,str(py),"abc"])[0].strip()==expected
    assert run([sys.executable,str(py),""])[0].strip()==hashlib.sha256(b"").hexdigest()
    project=root/"fixtures/typescript"
    commands=["tsc","--target","ES2020","--module","commonjs","--strict","--incremental","--tsBuildInfoFile","dist/build.tsbuildinfo","--outDir","dist","engine.ts"]
    samples=[]
    for i in range(3):
        import shutil
        shutil.rmtree(project/"dist",ignore_errors=True)
        _,cold=run(commands,project)
        js=project/"dist/engine.js"
        first=hashlib.sha256(js.read_bytes()).hexdigest()
        _,warm=run(commands,project)
        assert hashlib.sha256(js.read_bytes()).hexdigest()==first
        run(["node","--test","engine.test.cjs"],project)
        samples.append({"iteration":i+1,"full_seconds":cold,"incremental_seconds":warm,"output_sha256":first})
    (out/"engine.js").write_bytes(js.read_bytes())
    report={"commit":sha,"run_id":os.environ.get("GITHUB_RUN_ID"),
            "python":{"version":sys.version.split()[0],"format":"zipapp","sha256":digest,"build_seconds":build_time,"tests":2},
            "typescript":{"compiler":run(["tsc","--version"])[0].strip(),"node":run(["node","--version"])[0].strip(),"tests":2,"samples":samples},
            "scope":"fixed local fixtures; not general project build adapters"}
    (out/"build-report.json").write_text(json.dumps(report,indent=2)+"\n")
    print("BUILD_REPORT="+json.dumps(report,separators=(",",":")))
if __name__=="__main__":main()
