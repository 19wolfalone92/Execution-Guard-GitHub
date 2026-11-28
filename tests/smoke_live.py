"""Read-only live GitHub API test with ephemeral CI credential."""
import os
from eggithub.core import GitHub

def main():
    repo = os.environ["GITHUB_REPOSITORY"]
    api = GitHub(os.environ["EG_GITHUB_TOKEN"], {"repositories":{repo:{"workflows":{}}}})
    runs = api.runs(repo, limit=1)
    assert isinstance(runs["items"],list) and runs["total_count"] >= 1
    assert isinstance(api.rate_limit()["core"]["remaining"],int)
    run_id = int(os.environ["GITHUB_RUN_ID"])
    run = api.run(repo,run_id)
    assert run["id"] == run_id
    assert isinstance(api.jobs(repo,run_id)["items"],list)
    assert isinstance(api.artifacts(repo,run_id)["items"],list)
    print("Live read-only REST: runs, run, jobs, artifacts, rate limits: 5/5")

if __name__ == "__main__":
    main()
