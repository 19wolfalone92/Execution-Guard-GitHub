"""Download only a permitted run's completed job logs through GitHub's documented redirect."""
from urllib.parse import urlsplit
from urllib.request import Request,build_opener
from urllib.error import HTTPError,URLError
from .core import GuardError,NoRedirect,positive_id

MAX_LOG=262144
def fetch_job_log(api,repo,run_id,job_id):
    positive_id(run_id)
    positive_id(job_id)
    # Verify job association with the allowed repository/run before requesting bytes.
    jobs=api.jobs(repo,run_id,1,50)
    if not any(j["id"]==job_id and j["status"]=="completed" for j in jobs["items"]):
        raise GuardError("completed job not found on bounded first page")
    path=api.base(repo)+"/actions/jobs/"+str(job_id)+"/logs"
    opener=build_opener(NoRedirect())
    headers={"Authorization":"Bearer "+api.token,"Accept":"application/vnd.github+json",
             "X-GitHub-Api-Version":"2022-11-28","User-Agent":"execution-guard-github/0.3"}
    try:
        try:
            with opener.open(Request("https://api.github.com"+path,headers=headers),timeout=15) as response:
                raw=response.read(MAX_LOG+1)
        except HTTPError as exc:
            if exc.code!=302: raise GuardError(f"GitHub log HTTP {exc.code}") from None
            location=exc.headers.get("Location","")
            u=urlsplit(location)
            host=u.hostname or ""
            if (u.scheme!="https" or u.username or u.password or u.port not in (None,443)
                or not (host.endswith(".blob.core.windows.net") or host.endswith(".actions.githubusercontent.com"))):
                raise GuardError("log redirect host denied") from None
            # Explicitly omit Authorization; never follow second redirects or log signed URLs.
            with opener.open(Request(location,headers={"User-Agent":"execution-guard-github/0.3"}),timeout=15) as response:
                raw=response.read(MAX_LOG+1)
        if len(raw)>MAX_LOG: raise GuardError("log size exceeds 256 KiB")
        return raw.decode("utf-8",errors="strict")
    except (HTTPError,URLError,TimeoutError,UnicodeError,ValueError):
        raise GuardError("log download failed") from None
