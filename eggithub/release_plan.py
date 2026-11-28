"""Offline release preparation from operator-observed GitHub metadata.
No tag creation, draft publication or artifact upload. No arbitrary commands.
Checksums and run associations are not signed attestations.
"""
import hashlib,json,re,stat,zipfile
from pathlib import Path,PurePosixPath
from .core import GuardError,REPO,require_sha,safe_branch
from .engineering_context import hex64
from .state_backup import digest_file
from .code_index import packed,sha
MAX_ARCHIVE=128*1024*1024
def inspect_archive(path,expected):
    hex64(expected);path=Path(path);size=path.stat().st_size
    if not 0<size<=MAX_ARCHIVE or digest_file(path)!=expected:raise GuardError("artifact digest or size")
    total=0;seen=set()
    try:
        with zipfile.ZipFile(path) as z:
            rows=z.infolist()
            if len(rows)>2048:raise GuardError("artifact member count")
            for r in rows:
                name=r.filename;p=PurePosixPath(name);key=str(p).casefold();mode=r.external_attr>>16
                if not name or p.is_absolute() or ".." in p.parts or "\\" in name or ":" in name or key in seen or stat.S_ISLNK(mode) or r.flag_bits&1:raise GuardError("unsafe archive entry")
                seen.add(key);total+=r.file_size
                if total>256*1024*1024 or r.file_size>200*max(1,r.compress_size):raise GuardError("artifact expansion")
                with z.open(r) as f:
                    actual=0
                    for b in iter(lambda:f.read(1024*1024),b""):
                        actual+=len(b)
                        if actual>r.file_size:raise GuardError("entry expansion mismatch")
                    if actual!=r.file_size:raise GuardError("entry size mismatch")
            return {"sha256":expected,"bytes":size,"members":len(rows),"expanded_bytes":total,"crc":"PASS"}
    except (OSError,ValueError,RuntimeError,zipfile.BadZipFile,NotImplementedError) as e:
        if isinstance(e,GuardError):raise
        raise GuardError("archive verification failed") from None
def prepare(repo,rid,branch,commit,version,run,jobs,artifact,artifact_path,source_zip,source_digest,tag_available):
    if not isinstance(repo,str) or not REPO.fullmatch(repo) or type(rid)is not int or rid<=0 or not safe_branch(branch):raise GuardError("release target")
    require_sha(commit);hex64(source_digest)
    if not isinstance(version,str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9.-]{1,32})?",version):raise GuardError("version format")
    if tag_available is not True:raise GuardError("tag not verified available")
    if (run.get("head_sha")!=commit or run.get("head_branch")!=branch or str(run.get("head_repository","")).lower()!=repo.lower()
       or run.get("status")!="completed" or run.get("conclusion")!="success" or type(run.get("id")) is not int or type(run.get("run_attempt")) is not int):raise GuardError("run provenance")
    if not isinstance(jobs,list) or not 1<=len(jobs)<=50 or any(j.get("status")!="completed" or j.get("conclusion")!="success" or type(j.get("id")) is not int or j.get("run_id")!=run["id"] for j in jobs) or len({j["id"] for j in jobs})!=len(jobs):raise GuardError("job qualification")
    if artifact.get("expired") is not False or artifact.get("workflow_run",{}).get("id")!=run["id"] or artifact.get("workflow_run",{}).get("repository_id")!=rid or artifact.get("workflow_run",{}).get("head_sha")!=commit or type(artifact.get("id")) is not int:raise GuardError("artifact provenance")
    outer=inspect_archive(artifact_path,artifact.get("digest","").removeprefix("sha256:"))
    source=inspect_archive(source_zip,source_digest)
    with zipfile.ZipFile(artifact_path) as z:
        if "source.zip" not in z.namelist():raise GuardError("source attachment missing")
        h=hashlib.sha256()
        with z.open("source.zip") as f:
            for b in iter(lambda:f.read(1024*1024),b""):h.update(b)
        if h.hexdigest()!=source_digest:raise GuardError("source attachment mismatch")
    with zipfile.ZipFile(source_zip) as z:
        if z.comment.decode("ascii",errors="replace")!=commit:raise GuardError("source archive commit mismatch")
        if "eggithub/__init__.py" not in z.namelist() or z.getinfo("eggithub/__init__.py").file_size>4096:raise GuardError("version file absent")
        if z.read("eggithub/__init__.py").decode().strip()!='__version__ = "'+version+'"':raise GuardError("source version mismatch")
    plan={"state":"PREPARED_NOT_PUBLISHED","draft":True,"publication_approved":False,"repo":repo.lower(),"repository_id":rid,"branch":branch,"target_commitish":commit,
        "tag_name":"v"+version,"version":version,"run_id":run["id"],"run_attempt":run["run_attempt"],"job_ids":sorted(j["id"] for j in jobs),
        "artifact_id":artifact["id"],"artifact":outer,"source":source,"qualification_scope":"verified supplied run metadata and archive integrity; not independent attestation",
        "publication_gate":"separate explicit owner approval, recheck ref/tag and complete production gates"}
    return {**plan,"plan_sha256":sha(packed(plan).encode())}
