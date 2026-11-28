"""Real repository full/warm index and symbol extraction. No source body in report."""
import csv,json,os,subprocess,tempfile,time
from pathlib import Path
from eggithub.code_index import CodeIndex
from eggithub.durable import Ledger
def main():
    root=Path.cwd()
    repo=os.environ["GITHUB_REPOSITORY"].lower()
    commit=subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip()
    samples=[]
    for i in range(3):
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/"index.db"
            for mode in ("cold","warm_after_reopen"):
                idx=CodeIndex(Ledger(db))
                r=idx.build(repo,root,commit)
                if mode=="warm_after_reopen":assert r["parsed"]==0 and r["reused"]>0
                samples.append({"iteration":i+1,"mode":mode,**r,"db_bytes":db.stat().st_size})
            s=idx.extract(repo,root,commit,"eggithub/code_index.py","CodeIndex.search")
            assert "def search(" in s["source"]
    result={"samples":samples,"symbol":{"source_bytes":s["source_bytes"],"snippet_bytes":s["snippet_bytes"],"approx_token_method":"ceil UTF-8 bytes / 4"},"scope":"Python AST; local Git object reads; no remote API savings measured"}
    Path("evidence").mkdir(exist_ok=True)
    Path("evidence/index-experiment.json").write_text(json.dumps(result,indent=2)+"\n")
    with open("evidence/index-experiment.csv","w",newline="") as f:
        w=csv.DictWriter(f,fieldnames=list(samples[0]));w.writeheader();w.writerows(samples)
    print("INDEX_EXPERIMENT="+json.dumps(result,separators=(",",":")))
if __name__=="__main__":main()
