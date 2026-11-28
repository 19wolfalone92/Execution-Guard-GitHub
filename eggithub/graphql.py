"""Fixed read-only GraphQL query; no arbitrary GraphQL execution."""
from .core import GuardError
QUERY = """query RepoIdentity($owner:String!,$name:String!){
  repository(owner:$owner,name:$name){databaseId nameWithOwner isPrivate defaultBranchRef{name}}
  rateLimit{cost remaining resetAt}
}"""
def repository_identity(api,repo):
    api.base(repo)
    owner,name=repo.split("/")
    data=api.call("POST","/graphql",{"query":QUERY,"variables":{"owner":owner,"name":name}})
    if not isinstance(data,dict) or data.get("errors") or not isinstance(data.get("data"),dict):
        raise GuardError("GraphQL response denied or incomplete")
    out=data["data"]
    r=out.get("repository")
    if not isinstance(r,dict) or not isinstance(r.get("nameWithOwner"),str) or r["nameWithOwner"].lower()!=repo.lower():
        raise GuardError("repository identity mismatch")
    if type(r.get("databaseId")) is not int or type(r.get("isPrivate")) is not bool:
        raise GuardError("GraphQL identity incomplete")
    return {"repository_id":r["databaseId"],"repository":r["nameWithOwner"],"private":r["isPrivate"],
            "default_branch":(r.get("defaultBranchRef") or {}).get("name"),"rate_limit":out.get("rateLimit")}
