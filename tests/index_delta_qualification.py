"""Export only changed own-project AST metadata for the owner to apply to Library backup."""
import json,os,subprocess
from pathlib import Path
from eggithub.index_delta import export_delta
from eggithub.code_index import packed,sha
BASE="8c5606811e744be9162732af3ced466f51295964"
REPO="19wolfalone92/execution-guard-github"
def main():
    if os.environ.get("GITHUB_REPOSITORY","").lower()!=REPO:raise RuntimeError("qualification repo denied")
    target=subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip()
    env={"PATH":os.environ["PATH"],"HOME":os.environ["RUNNER_TEMP"],"GIT_CONFIG_NOSYSTEM":"1","GIT_CONFIG_GLOBAL":"/dev/null","GIT_TERMINAL_PROMPT":"0","GIT_ASKPASS":"/bin/false","GIT_LFS_SKIP_SMUDGE":"1"}
    subprocess.run(["git","-c","core.hooksPath=/dev/null","fetch","--no-tags","--depth=1","--no-recurse-submodules","https://github.com/"+REPO+".git",BASE],env=env,check=True,timeout=90,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    d=export_delta(".",REPO,BASE,target,multilingual=True)
    raw=packed(d).encode();Path("evidence/own-index-delta.json").write_bytes(raw)
    print("INDEX_DELTA="+json.dumps({k:v for k,v in d.items() if k not in ("target_entries","changed_records")}|{"entries":len(d["target_entries"]),"changed":len(d["changed_records"]),"sha256":sha(raw)},separators=(",",":")))
if __name__=="__main__":main()
