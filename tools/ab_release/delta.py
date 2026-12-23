"""Trusted main only. Never checkout, import or build PR-controlled scripts."""
import base64
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

REPO = "dfcy-team/dfcy"
OWNERS = {"hxp592037545-rgb": "A", "2422808586-coder": "B"}
CHECKS = {
    "Repository safety and file guard", "Django and pytest",
    "Frontend build observation gate", "Docker Compose configuration",
    "RPA samples and required documents", "Repository safety and forbidden file guard",
    "Phase 3 Django, data quality, and pytest", "Frontend build without dependency lifecycle scripts",
    "Docker Compose placeholder configuration", "RPA samples and Phase 3 documents",
}


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def api(path):
    return json.loads(subprocess.check_output(["gh", "api", "repos/" + REPO + "/" + path], timeout=30))


def git(*args):
    return subprocess.check_output(["git", *args], timeout=45)


def scope(role, path):
    match = re.fullmatch(r"saas-collab-system/(backend/apps|frontend/src/views)/([A-Za-z0-9_]+)/([A-Za-z0-9_/.-]+)", path)
    require(match and role in ("A", "B"), "outside application roots")
    tree, module, leaf = match.groups()
    require(role == "A" or module == "influencers", "wrong owner")
    require(all(re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*", part)
                for part in leaf.split("/")), "unsafe path")
    require(leaf.endswith(".py" if tree == "backend/apps" else ".vue"), "file type")
    # Only the exact sales app name is exempt, never a management command or nested path.
    risk_path = leaf if tree == "backend/apps" and module == "sales_management" else path
    require(not re.search(r"migration|permission|settings|finance|payment|credential|management|accounts|auth|config|celery|__init__|models", risk_path, re.I), "independent risk review")


# Only this exact stack may use a dependency as diff origin. Never execute branch code.
PARENT='b2c36b15a473ca1eec62e009a8cf92d5aec97f84'
HEAD='1217e03b677a89f4fe4568c48b5cef0d09c9d5c3'
BRANCH='fix/tiktok-discount-429-20261218'
AUTHOR='hxp592037545-rgb'

def verify_chain(fetch,controller,role):
    def need(ok): require(ok,"dependency policy")
    need(re.fullmatch("[0-9a-f]{40}",controller) and role=='A' and OWNERS[AUTHOR]==role)
    need(fetch('git/ref/heads/main')['object']['sha']==controller)
    for n,head,base,ref in [(778,PARENT,'48c26e8551aa818283a0e3b68c334b673c930e56','fix/discount-live-reconciliation-20261212'),(779,HEAD,PARENT,BRANCH)]:
        pr=fetch('pulls/'+str(n))
        need(pr['number']==n and pr['user']['login']==AUTHOR and pr['state']=='open'
             and pr['draft'] is False and not pr['auto_merge']
             and all(pr[k]['repo']['full_name']==REPO for k in ('base','head'))
             and pr['head']['sha']==head and pr['base']['ref']==ref)
        if n==778:
            need(pr['head']['ref']==BRANCH and pr['base']['sha']==base and pr['changed_files']==3)
        else:
            need(pr['base']['sha']==base and pr['changed_files']==25 and pr['head']['ref']=='fix/discount-runtime-recovery-20261218')
        validate_checks(fetch, str(n), head, True)


def approval(n, head, *, application=False):
    pr = api("pulls/" + n)
    actor = pr["user"]["login"]
    require(actor in OWNERS and os.environ["GITHUB_ACTOR"] in (actor, "torreydy-doo"), "actor")
    require(pr["state"] == "open" and not pr["draft"] and not pr["auto_merge"]
            and pr["number"] == int(n) and pr["head"]["sha"] == head
            and all(pr[k]["repo"]["full_name"] == REPO for k in ("base", "head")), "PR drift")
    require(pr["base"]["ref"] == "main" and pr["base"]["sha"] == os.environ["GITHUB_SHA"], "parent review required")
    return actor, pr["changed_files"], validate_checks(api, n, head, application)


def validate_checks(fetch, n, head, application):
    reviews = fetch("pulls/" + n + "/reviews?per_page=100")
    require(len(reviews) < 100, "review overflow")
    last = {r["user"]["login"]: r for r in reviews if r["state"] != "COMMENTED"}
    r = last.get("torreydy-doo", {})
    require(not any(v["state"] == "CHANGES_REQUESTED" for v in last.values()), "approval")
    if not application:
        require(r.get("state") == "APPROVED" and r["commit_id"] == head, "approval")
    runs = fetch("commits/" + head + "/check-runs?per_page=100")
    checks = runs["check_runs"]
    require(len(checks) == runs["total_count"] and CHECKS <= {x["name"] for x in checks}
            and all(x["app"]["slug"] == "github-actions" and x["head_sha"] == head
                    and x["conclusion"] == "success" for x in checks), "checks")
    status = fetch("commits/" + head + "/status")
    require(not status["total_count"] or status["state"] == "success", "status")
    return None if application else r["id"]


def package(n, head, application=False):
    if application:
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from application_paths import classify
    require(re.fullmatch("[1-9][0-9]{0,7}", n) and re.fullmatch("[0-9a-f]{40}", head), "input")
    def check():
        if application and n=="779" and head==HEAD:
            require(os.environ["GITHUB_ACTOR"]==AUTHOR, "actor")
            verify_chain(api,os.environ["GITHUB_SHA"],"A")
            root="48c26e8551aa818283a0e3b68c334b673c930e56"
            require(git("merge-base",root,PARENT).decode().strip()==root,"parent ancestry")
            return AUTHOR,25,None,PARENT
        policy = {"application": True} if application else {}
        return (*approval(n,head,**policy),os.environ["GITHUB_SHA"])
    actor, count, review, origin = check()
    base = os.environ["GITHUB_SHA"]
    require(git("rev-parse", "HEAD").decode().strip() == base, "controller")
    require(git("merge-base", origin, head).decode().strip() == origin, "refresh branch")
    changes = git("diff", "--no-renames", "--raw", "--no-abbrev", "-z", origin, head).split(b"\0")
    require(0 < count <= 100 and len(changes) == 2 * count + 1, "incomplete diff")
    files = {}
    size = 0
    for i in range(0, count * 2, 2):
        path = changes[i+1].decode()
        if application:
            kind = classify(path)
        else:
            scope(OWNERS[actor], path)
        before, after, old, new, action = changes[i].decode().split()
        addition = application and (before,after,action,old)==(":000000","100644","A","0"*40)
        require(addition or (before, after, action) == (":100644", "100644", "M"), "regular files only")
        blobs = []
        for oid in (old, new):
            if addition and oid==old:
                blobs.append(None)
                continue
            length=int(git("cat-file", "-s", oid))
            require(not application or length<=2097152, "file size")
            size += length
            require(size <= 8388608, "size")
            raw = git("cat-file", "blob", oid)
            require(b"\0" not in raw, "binary")
            blobs.append(hashlib.sha256(raw).hexdigest())
        files[path] = dict(before=blobs[0], after=blobs[1], content=base64.b64encode(raw).decode())
        if application:
            files[path].update(kind=kind,action=action)
    if application:
        require(any(row['kind']!='evidence' for row in files.values()), "no runtime changes")
    require(check() == (actor, count, review, origin), "approval drift")
    return dict(schema=2 if application else 1, repo=REPO, pr=int(n), head=head, base=base, author=actor,
                review=review, run=os.environ["GITHUB_RUN_ID"], files=files, **({"dependency":origin} if origin!=base else {}))


if __name__ == "__main__":
    record = package(os.environ["PR"], os.environ["HEAD_SHA"], os.environ.get("APPLICATION_BUNDLE")=="true")
    with Path("reviewed-delta.json").open("x", encoding="utf8") as out:
        json.dump(record, out, sort_keys=True)
