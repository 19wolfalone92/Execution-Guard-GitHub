"""Measure fixed fixture test selection and mutation sensitivity, never modify tracked sources."""
import csv,json,os,resource,subprocess,sys,tempfile,time
from pathlib import Path
from eggithub.test_selection import select_fixture
BASE={
"calc.py":"def add(a,b):\n    return a+b\n",
"formatting.py":"def fmt(n):\n    return str(n)\n",
"test_calc.py":"import unittest\nfrom calc import add\nclass Test(unittest.TestCase):\n    def test_add(self): self.assertEqual(add(2,3),5)\n    def test_negative(self): self.assertEqual(add(-1,1),0)\n",
"test_formatting.py":"import unittest\nfrom formatting import fmt\nclass Test(unittest.TestCase):\n    def test_fmt(self): self.assertEqual(fmt(5),'5')\n    def test_zero(self): self.assertEqual(fmt(0),'0')\n",
"test_integration.py":"import unittest\nfrom calc import add\nfrom formatting import fmt\nclass Test(unittest.TestCase):\n    def test_combined(self): self.assertEqual(fmt(add(2,3)),'5')\n"}
def run(root,changed,mode):
    start=time.perf_counter()
    plan=select_fixture(changed,mode)
    analysis=time.perf_counter()-start
    before=resource.getrusage(resource.RUSAGE_CHILDREN)
    p=subprocess.run([sys.executable,"-m","unittest",*plan["tests"]],cwd=root,capture_output=True,text=True,timeout=15,env={**os.environ,"PYTHONDONTWRITEBYTECODE":"1"})
    after=resource.getrusage(resource.RUSAGE_CHILDREN)
    import re
    count=re.search(r"Ran (\d+) tests?",p.stderr)
    assert count
    return {"requested":mode,"mode":plan["mode"],"tests":int(count.group(1)),
            "wall_seconds":time.perf_counter()-start,"analysis_seconds":analysis,
            "cpu_seconds":after.ru_utime+after.ru_stime-before.ru_utime-before.ru_stime,"passed":p.returncode==0}
def main():
    rows=[]
    for i in range(3):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for name,body in BASE.items():(root/name).write_text(body)
            for mode in ("FULL","QUICK","TARGETED"):
                r=run(root,["calc.py"],mode);assert r["passed"];rows.append({"iteration":i+1,"scenario":"baseline",**r})
            for name,mutant in (("calc.py","def add(a,b):\n    return a-b\n"),("formatting.py","def fmt(n):\n    return 'wrong'\n")):
                (root/name).write_text(mutant)
                for mode in ("FULL","QUICK","TARGETED"):
                    r=run(root,[name],mode);assert not r["passed"];rows.append({"iteration":i+1,"scenario":"mutation:"+name,**r})
                (root/name).write_text(BASE[name])
            for change in ("pyproject.toml","unknown.py","test_calc.py"):
                r=run(root,[change],"QUICK");assert r["mode"]=="FULL" and r["passed"];rows.append({"iteration":i+1,"scenario":"fallback:"+change,**r})
    result={"scope":"fixed local fixtures only, no production coverage claim","samples":rows,
            "mutations":2,"repetitions":3,"false_negatives_observed":0,"false_positives_observed":0}
    out=Path("evidence");out.mkdir(exist_ok=True)
    (out/"selection-experiment.json").write_text(json.dumps(result,indent=2)+"\n")
    with (out/"selection-experiment.csv").open("w",newline="") as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
    print("SELECTION_EXPERIMENT="+json.dumps({k:v for k,v in result.items() if k!="samples"},separators=(",",":")))
if __name__=="__main__":main()
