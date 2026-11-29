import unittest
from eggithub.core import GitHub, GuardError

REPO = "owner/project"
SHA = "a" * 40
REF = {"ref":"refs/heads/main", "object":{"sha":SHA}}
PROVENANCE = {"head_repository":{"full_name":REPO}, "event":"workflow_dispatch", "head_sha":SHA}
CFG = {"repositories": {REPO: {"workflows": {"ci.yml": ["main"]}}}, "allow_mutations": True}

class Fake:
    def __init__(self):
        self.calls = []
        self.responses = []
    def __call__(self, method, path, body, token):
        self.calls.append((method, path, body))
        return self.responses.pop(0)

class CoreTests(unittest.TestCase):
    def setUp(self):
        self.fake = Fake()
        self.api = GitHub("test-token", CFG, self.fake)

    def denied(self, fn, *args):
        with self.assertRaises(GuardError):
            fn(*args)

    def test_isolation(self):
        for repo in ["owner/other", "owner/project/../other", "owner/project?x=1", "https://api.github.com"]:
            self.denied(self.api.runs, repo)
        self.assertEqual(self.fake.calls, [])

    def test_pagination_validation(self):
        for page, limit in [(0, 20), (1, 51), (True, 20), (1, -1)]:
            self.denied(self.api.runs, REPO, page, limit)
        self.assertEqual(self.fake.calls, [])

    def test_runs_projection(self):
        self.fake.responses = [(200, {"workflow_runs":[{"id": 7, "status":"completed", "secret":"hidden"}], "total_count":1})]
        result = self.api.runs(REPO)
        self.assertEqual(result["items"][0]["id"], 7)
        self.assertNotIn("secret", result["items"][0])
        self.assertEqual(self.fake.calls[0][1], "/repos/owner/project/actions/runs?page=1&per_page=20")

    def test_dispatch(self):
        self.fake.responses = [(200,REF),(204,{})]
        result = self.api.dispatch(REPO,"ci.yml","main",SHA)
        self.assertEqual(result, {"accepted":True,"completion_verified":False,"expected_sha":SHA,"atomic_ref_pin":False})
        self.assertEqual(self.fake.calls, [("GET","/repos/owner/project/git/ref/heads/main",None),("POST","/repos/owner/project/actions/workflows/ci.yml/dispatches",{"ref":"main"})])

    def test_readonly(self):
        api = GitHub("test-token", {**CFG,"allow_mutations":False}, self.fake)
        self.denied(api.dispatch,REPO,"ci.yml","main",SHA)
        self.denied(api.mutate_run,REPO,1,"cancel",SHA)
        self.assertEqual(self.fake.calls, [])

    def test_denied_dispatch(self):
        for workflow, branch in [("other.yml","main"), ("ci.yml","dev"), ("../ci.yml","main"), ("ci.yml","main?x=1")]:
            self.denied(self.api.dispatch,REPO,workflow,branch,SHA)
        self.assertEqual(self.fake.calls, [])

    def test_bad_ids(self):
        for value in [True,0,-1,"1",2**63]:
            self.denied(self.api.run,REPO,value)
        self.assertEqual(self.fake.calls, [])

    def test_cancel(self):
        self.fake.responses = [(200,{**PROVENANCE,"path":".github/workflows/ci.yml","head_branch":"main","status":"in_progress"}),(202,{})]
        self.assertTrue(self.api.mutate_run(REPO,8,"cancel",SHA)["accepted"])
        self.assertEqual(self.fake.calls[-1],("POST","/repos/owner/project/actions/runs/8/cancel",None))

    def test_wrong_workflow_run(self):
        self.fake.responses = [(200,{**PROVENANCE,"path":".github/workflows/other.yml","head_branch":"main","status":"in_progress"})]
        self.denied(self.api.mutate_run,REPO,8,"cancel",SHA)
        self.assertEqual(len(self.fake.calls),1)

    def test_completed_cancel(self):
        self.fake.responses = [(200,{**PROVENANCE,"path":".github/workflows/ci.yml","head_branch":"main","status":"completed"})]
        self.denied(self.api.mutate_run,REPO,8,"cancel",SHA)
        self.assertEqual(len(self.fake.calls),1)

    def test_rerun(self):
        self.fake.responses = [(200,{**PROVENANCE,"path":".github/workflows/ci.yml","head_branch":"main","status":"completed","conclusion":"failure"}),(201,{})]
        self.assertTrue(self.api.mutate_run(REPO,8,"rerun-failed-jobs",SHA)["accepted"])

    def test_no_retry_write(self):
        self.fake.responses = [(200,REF),(403,{})]
        self.denied(self.api.dispatch,REPO,"ci.yml","main",SHA)
        self.assertEqual(len(self.fake.calls),2)

    def test_dispatch_sha_mismatch(self):
        self.fake.responses = [(200,REF)]
        self.denied(self.api.dispatch,REPO,"ci.yml","main","b"*40)
        self.assertEqual(len(self.fake.calls),1)

    def test_dispatch_invalid_sha(self):
        self.denied(self.api.dispatch,REPO,"ci.yml","main","a")
        self.assertEqual(self.fake.calls,[])

    def test_untrusted_run_provenance(self):
        for overrides in [{"head_repository":{"full_name":"other/project"}},{"event":"pull_request"},{"head_sha":"b"*40},{"head_repository":None}]:
            with self.subTest(overrides=overrides):
                self.fake.calls.clear()
                self.fake.responses = [(200,{**PROVENANCE,"path":".github/workflows/ci.yml","head_branch":"main","status":"in_progress",**overrides})]
                self.denied(self.api.mutate_run,REPO,8,"cancel",SHA)
                self.assertEqual(len(self.fake.calls),1)

    def test_jobs_artifacts(self):
        self.fake.responses = [(200,{"jobs":[{"id":2,"name":"test"}],"total_count":1}),
                               (200,{"artifacts":[{"id":3,"digest":"sha256:example"}],"total_count":1})]
        self.assertEqual(self.api.jobs(REPO,1)["items"][0]["id"],2)
        self.assertEqual(self.api.artifacts(REPO,1)["items"][0]["digest"],"sha256:example")

    def test_rate_limit(self):
        self.fake.responses = [(200,{"resources":{"core":{"remaining":10},"other":{"remaining":1}}})]
        self.assertEqual(self.api.rate_limit()["core"]["remaining"],10)

    def test_invalid_config(self):
        for config in [{}, {**CFG,"allow_mutations":"true"}, {"repositories":{"owner/project":{"workflows":{"ci.yml":["../main"]}}}}]:
            self.denied(GitHub,"test-token",config,self.fake)

if __name__ == "__main__":
    unittest.main()
