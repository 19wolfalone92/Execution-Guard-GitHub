"""Bounded GitHub Actions API client. No generic request tool."""
import json
import re
import threading
from urllib.parse import quote, urlencode
from urllib.request import Request, HTTPRedirectHandler, build_opener
from urllib.error import HTTPError, URLError

class GuardError(RuntimeError):
    pass

REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*")
WORKFLOW = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*\.ya?ml")
SHA = re.compile(r"[0-9a-f]{40}")
MAX_BODY = 4 * 1024 * 1024

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

def http_transport(method, path, body, token):
    request = Request("https://api.github.com" + path, method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28", "Content-Type": "application/json",
                 "User-Agent": "execution-guard-github/0.1.0"})
    try:
        with build_opener(NoRedirect()).open(request, timeout=20) as response:
            raw = response.read(MAX_BODY + 1)
            if len(raw) > MAX_BODY:
                raise GuardError("GitHub response exceeds size limit")
            return response.status, json.loads(raw) if raw else {}
    except HTTPError as exc:
        # Do not echo server payloads or credentials.
        raise GuardError(f"GitHub HTTP {exc.code}") from None
    except (URLError, TimeoutError, ValueError):
        raise GuardError("GitHub transport or response error") from None

def positive_id(value):
    if type(value) is not int or not 1 <= value <= 2**63 - 1:
        raise GuardError("invalid run ID")
    return str(value)

def require_sha(value):
    if not isinstance(value, str) or not SHA.fullmatch(value):
        raise GuardError("expected full commit SHA")
    return value

def safe_branch(value):
    return (isinstance(value, str) and 0 < len(value) <= 150
            and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_./-]*", value)
            and ".." not in value and "//" not in value
            and not value.endswith(("/", ".", ".lock"))
            and all(not part.startswith(".") and not part.endswith(".lock")
                    for part in value.split("/")))

def select(record, keys):
    if not isinstance(record, dict):
        raise GuardError("unexpected GitHub response")
    return {key: record.get(key) for key in keys}

RUN_FIELDS = ("id", "status", "conclusion", "head_sha", "head_branch", "path",
              "run_attempt", "html_url", "created_at", "updated_at")

class GitHub:
    def __init__(self, token, config, transport=http_transport):
        if not isinstance(token, str) or not token or any(c.isspace() for c in token):
            raise GuardError("missing or invalid credential")
        if not isinstance(config, dict) or type(config.get("allow_mutations", False)) is not bool:
            raise GuardError("invalid configuration")
        repos = config.get("repositories")
        if not isinstance(repos, dict) or not repos:
            raise GuardError("repository allowlist required")
        self.repos = {}
        for repo, policy in repos.items():
            if not isinstance(repo, str) or not REPO.fullmatch(repo):
                raise GuardError("invalid repository")
            if not isinstance(policy, dict) or not isinstance(policy.get("workflows"), dict):
                raise GuardError("invalid repository policy")
            workflows = {}
            for workflow, branches in policy["workflows"].items():
                if not isinstance(workflow, str) or not WORKFLOW.fullmatch(workflow) or not isinstance(branches, list) or not branches or not all(safe_branch(b) for b in branches):
                    raise GuardError("invalid workflow policy")
                workflows[workflow] = frozenset(branches)
            if repo.lower() in self.repos:
                raise GuardError("duplicate repository")
            self.repos[repo.lower()] = workflows
        self.token, self.transport = token, transport
        self.allow_mutations = config.get("allow_mutations", False)
        self.request_lock = threading.Lock()
        self.request_count = 0
        self.batch_lock = threading.Lock()
        self.batch_budget = None

    def base(self, repo):
        if not isinstance(repo, str) or not REPO.fullmatch(repo) or repo.lower() not in self.repos:
            raise GuardError("repository denied")
        return "/repos/" + repo.lower()

    def call(self, method, path, body=None, expected=200):
        with self.request_lock:
            self.request_count += 1
        status, result = self.transport(method, path, body, self.token)
        if status != expected:
            raise GuardError(f"unexpected GitHub HTTP {status}")
        return result

    def page(self, repo, suffix, key, fields, page=1, limit=20):
        if type(page) is not int or not 1 <= page <= 1000 or type(limit) is not int or not 1 <= limit <= 50:
            raise GuardError("invalid page or limit")
        result = self.call("GET", self.base(repo) + suffix + "?" + urlencode({"page": page, "per_page": limit}))
        if not isinstance(result, dict) or not isinstance(result.get(key), list):
            raise GuardError("unexpected collection response")
        items = [select(item, fields) for item in result[key]]
        return {"items": items, "total_count": result.get("total_count"), "page": page, "limit": limit}

    def runs(self, repo, page=1, limit=20):
        return self.page(repo, "/actions/runs", "workflow_runs", RUN_FIELDS, page, limit)

    def run(self, repo, run_id):
        raw = self.call("GET", self.base(repo) + "/actions/runs/" + positive_id(run_id))
        result = select(raw, RUN_FIELDS + ("event",))
        source = raw.get("head_repository")
        result["head_repository"] = source.get("full_name") if isinstance(source, dict) else None
        return result

    def jobs(self, repo, run_id, page=1, limit=20):
        return self.page(repo, "/actions/runs/" + positive_id(run_id) + "/jobs", "jobs",
                         ("id", "name", "status", "conclusion", "started_at", "completed_at", "html_url"), page, limit)

    def artifacts(self, repo, run_id, page=1, limit=20):
        return self.page(repo, "/actions/runs/" + positive_id(run_id) + "/artifacts", "artifacts",
                         ("id", "name", "size_in_bytes", "expired", "expires_at", "digest"), page, limit)

    def rate_limit(self):
        data = self.call("GET", "/rate_limit")
        resources = data.get("resources", {})
        return {key: select(value, ("limit", "remaining", "reset", "used"))
                for key, value in resources.items() if key in ("core", "search", "graphql")}

    def mutation_policy(self, repo, workflow, branch):
        self.base(repo)
        if not self.allow_mutations:
            raise GuardError("mutations disabled")
        if not isinstance(workflow, str) or not WORKFLOW.fullmatch(workflow) or not safe_branch(branch):
            raise GuardError("invalid workflow or branch")
        if branch not in self.repos[repo.lower()].get(workflow, ()):
            raise GuardError("workflow or branch denied")

    def dispatch(self, repo, workflow, branch, expected_sha):
        self.mutation_policy(repo, workflow, branch)
        require_sha(expected_sha)
        ref = self.call("GET", self.base(repo) + "/git/ref/heads/" + quote(branch, safe="/"))
        if not isinstance(ref, dict) or ref.get("ref") != "refs/heads/" + branch or not isinstance(ref.get("object"), dict) or ref["object"].get("sha") != expected_sha:
            raise GuardError("branch SHA changed or unavailable")
        self.call("POST", self.base(repo) + "/actions/workflows/" + quote(workflow, safe="") + "/dispatches",
                  {"ref": branch}, expected=204)
        return {"accepted": True, "completion_verified": False, "expected_sha": expected_sha, "atomic_ref_pin": False}

    def mutate_run(self, repo, run_id, operation, expected_sha):
        self.base(repo)
        if not self.allow_mutations:
            raise GuardError("mutations disabled")
        if operation not in ("cancel", "rerun-failed-jobs"):
            raise GuardError("operation denied")
        require_sha(expected_sha)
        run = self.run(repo, run_id)
        source = run.get("head_repository")
        if (not isinstance(source, str) or source.lower() != repo.lower()
                or run.get("event") not in ("push", "workflow_dispatch")
                or run.get("head_sha") != expected_sha):
            raise GuardError("run provenance or commit denied")
        path = run.get("path")
        # GitHub path is .github/workflows/name.yml, sometimes with @ref.
        prefix = ".github/workflows/"
        if not isinstance(path, str) or not path.startswith(prefix):
            raise GuardError("unknown run workflow")
        workflow = path[len(prefix):].split("@", 1)[0]
        self.mutation_policy(repo, workflow, run.get("head_branch"))
        if operation == "cancel" and run["status"] not in ("queued", "in_progress", "waiting", "pending", "requested"):
            raise GuardError("run not active")
        if operation == "rerun-failed-jobs" and (run["status"] != "completed" or run["conclusion"] not in ("failure", "timed_out")):
            raise GuardError("run not eligible for failed-job rerun")
        self.call("POST", self.base(repo) + "/actions/runs/" + positive_id(run_id) + "/" + operation,
                  expected=202 if operation == "cancel" else 201)
        return {"accepted": True, "completion_verified": False}
