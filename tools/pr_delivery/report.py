"""Read-only release planning. Never check out a PR or create a deployable artifact."""
import collections
import json
import os
import re
import subprocess
import sys
from pathlib import PurePosixPath

ROOT = "saas-collab-system/"
ROUTES = {
    "review": "单独复核：权限、数据、配置、基础设施或未分类文件",
    "job": "任务：核对执行器、互斥、调度和回退",
    "web": "前端：隔离构建，验证静态资源及回退",
    "api": "后端：隔离测试，核对运行版本及兼容性",
    "tests": "测试：运行验证，不部署测试文件",
    "docs": "文档：保留审计，不部署文档",
}


def classify(item):
    path = item["filename"]
    p = PurePosixPath(path)
    if (item["status"] not in {"added", "modified"} or item.get("previous_filename")
            or p.is_absolute() or str(p) != path or ".." in p.parts or "\\" in path
            or any(not c.isprintable() for c in path) or not path.startswith(ROOT)):
        return "review"
    name = path[len(ROOT):].lower()
    if re.search(r"credential|permission|migration|settings|account|config|auth|finance|payment|"
                 r"secret|models|docker|workflow|deploy/|\.env|__init__|\.sql$", name):
        return "review"
    if name.startswith("docs/") and name.endswith((".md", ".rst")):
        return "docs"
    if name.startswith(("backend/tests/", "frontend/tests/")) or "/tests/" in name:
        return "tests" if name.endswith((".py", ".js", ".ts")) else "review"
    if name.startswith("frontend/src/") and name.endswith((".vue", ".js", ".ts", ".css")):
        return "web"
    if name.startswith("backend/apps/") and name.endswith(".py"):
        if re.search(r"worker|celery|task|management/commands|scheduler|collector", name):
            return "job"
        return "api"
    return "review"


def summary(pr, files):
    if not files or len(files) != pr["changed_files"] or len({x["filename"] for x in files}) != len(files):
        raise ValueError("Incomplete or duplicate PR file inventory")
    counts = collections.Counter(map(classify, files))
    lines = [
        f"### PR #{int(pr['number'])} · {pr['head']['sha'][:12]}",
        "仅用于规划，不代表批准、发布或验收。所有开发者及管理员使用同一分类规则。",
    ]
    if any(f["filename"].lower().endswith((".patch", ".diff")) for f in files):
        lines.append("- 源码补丁包：在目标版本副本验证正向应用和反向恢复，不直接执行附件。")
    if any(f["filename"].startswith(ROOT + "backend/apps/") and f["filename"].endswith(".py")
           and "/tests/" not in f["filename"] for f in files):
        lines.append("- 共享后端：核对 API 和各后台队列实际加载版本，不能只验网页。")
    if pr["draft"] or pr["base"]["ref"] != "main" or pr["head"]["repo"] is None or (
            pr["head"]["repo"]["id"] != pr["base"]["repo"]["id"]):
        lines.append("- 草稿、非 main 基线或外部来源：需复核。")
    for category, label in ROUTES.items():
        if counts[category]:
            lines.append(f"- {label}：{counts[category]}")
    if any(f["status"] != "modified" for f in files):
        lines.append("- 含新增、删除或改名，不能仅使用现有文件替换工具。")
    if len(set(counts) - {"tests", "docs"}) > 1:
        lines.append("- 跨类型变更需组合验证，准备一致的回退点。")
    return "\n".join(lines)


def request(endpoint):
    return json.loads(subprocess.check_output(
        ["gh", "api", endpoint], timeout=45, text=True, encoding="utf-8"
    ))


def inspect(repo, number, expected=None, read=request):
    url = f"repos/{repo}/pulls/{int(number)}"
    pr = read(url)
    if pr["state"] != "open" or (expected and pr["head"]["sha"] != expected):
        raise ValueError("Closed or stale PR")
    if not 0 < pr["changed_files"] <= 3000:
        raise ValueError("PR file inventory outside API limits")
    files = []
    for page in range(1, (pr["changed_files"] + 99) // 100 + 1):
        files.extend(read(f"{url}/files?per_page=100&page={page}"))
    latest = read(url)
    if latest["state"] != "open" or any(pr[k] != latest[k] for k in ("draft", "changed_files")) or any(
        pr[k][field] != latest[k][field] for k in ("head", "base") for field in ("sha", "ref")
    ):
        raise ValueError("PR changed during inspection")
    return summary(pr, files)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    print(inspect(os.environ["GITHUB_REPOSITORY"], sys.argv[1], os.getenv("EXPECTED_HEAD")))
