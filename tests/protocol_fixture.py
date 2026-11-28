"""Test-only MCP server launcher. All GitHub endpoints are simulated; no network."""
from eggithub import mcp_server as server
from eggithub.resources import ResourceMeter
from eggithub.core import GuardError
from urllib.parse import urlsplit
REPO="19wolfalone92/execution-guard-github"
SHA="a"*40
class Transport:
    def __init__(self):
        self.title=None
        self.cancelled=False
        self.rerun=False
        self.posts=0
    def run(self,rid):
        status,conclusion,attempt="completed","success",1
        if rid==8:status,conclusion=("completed","cancelled") if self.cancelled else ("in_progress",None)
        if rid==9:status,conclusion,attempt=("in_progress",None,2) if self.rerun else ("completed","failure",1)
        return {"id":rid,"status":status,"conclusion":conclusion,"run_attempt":attempt,"head_sha":SHA,
                "head_branch":"main","path":".github/workflows/qualification.yml","event":"workflow_dispatch",
                "head_repository":{"full_name":REPO},"display_title":self.title}
    def __call__(self,method,path,body,token):
        p=urlsplit(path).path
        if p=="/rate_limit":return 200,{"resources":{"core":{"remaining":500,"limit":500}}}
        if p=="/graphql":
            return 200,{"data":{"repository":{"databaseId":1475561872,"nameWithOwner":REPO,"isPrivate":False,"defaultBranchRef":{"name":"main"}},"rateLimit":{"remaining":500}}}
        prefix="/repos/"+REPO
        if not p.startswith(prefix+"/"):raise GuardError("mock unexpected repository")
        p=p[len(prefix):]
        if method=="POST":
            self.posts+=1
            if p=="/actions/workflows/qualification.yml/dispatches":
                self.title="eg:"+body["inputs"]["eg_task_id"];return 204,{}
            if p=="/actions/runs/8/cancel":self.cancelled=True;return 202,{}
            if p=="/actions/runs/9/rerun-failed-jobs":self.rerun=True;return 201,{}
            raise GuardError("mock unexpected write")
        if p=="/git/ref/heads/main":return 200,{"ref":"refs/heads/main","object":{"sha":SHA}}
        if p in ("/actions/runs","/actions/workflows/qualification.yml/runs"):
            return 200,{"workflow_runs":[self.run(7)],"total_count":1}
        if p=="/actions/workflows":return 200,{"workflows":[{"id":1,"name":"Qualification","path":".github/workflows/qualification.yml","state":"active"}],"total_count":1}
        if p=="/actions/runners":return 200,{"runners":[],"total_count":0}
        if p=="/actions/caches":return 200,{"actions_caches":[],"total_count":0}
        if p.endswith("/jobs"):return 200,{"jobs":[{"id":11,"name":"test","status":"completed","conclusion":"success"}],"total_count":1}
        if p.endswith("/artifacts"):return 200,{"artifacts":[{"id":12,"name":"evidence","size_in_bytes":3,"expired":False}],"total_count":1}
        if p.startswith("/actions/runs/"):return 200,self.run(int(p.rsplit("/",1)[1]))
        raise GuardError("mock unexpected path")
if __name__=="__main__":
    transport=Transport()
    server.ResourceMeter=lambda ledger=None:ResourceMeter(transport,ledger)
    server.fetch_job_log=lambda api,repo,run_id,job_id:"warning: fixture\nAssertionError: simulated"
    server.main()
