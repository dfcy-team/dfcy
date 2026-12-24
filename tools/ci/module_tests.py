"""Select module suites only for a verified PR merge. Empty outputs mean full CI."""

import json
import os
import re
import subprocess
from pathlib import Path

ROOT = "saas-collab-system/"
# Django app -> UI/API names and related test families (including older names).
MODULES = {
    "alerts": "alert",
    "commerce": "order",
    "demo_sync": "demo_data_sync",
    "development": "competitor",
    "finance": "gcash ledger payment refund reconciliation",
    "influencers": "influencer bd outreach sample creator sample_fulfillment sample_import",
    "integrations": "integration affiliate tiktok lazada shopee jifeng feishu",
    "listings": "listing",
    "packing": "packaging",
    "pilot": "",
    "products": "product sku spu lifecycle",
    "purchasing": "purchase",
    "replenishment": "replenish",
    "reports": "report reporting bi analytics",
    "rpa": "",
    "sales_management": "sales gcash aftersales inventory board advertising",
    "shipping": "shipment",
    "suppliers": "supplier",
    "supply_chain": "supply freight",
    "workflows": "workflow",
}
# Common fixture words are useful in suite names, not as free-text references.
GENERIC = {"sample", "creator", "product", "order", "board", "alert", "purchase"}
RISK = re.compile(
    r"(^|[/_.-])(migration[s]?|models?|permissions?|scopes?|auth\w*|settings|signals|"
    r"middleware|credentials?|security|tasks|urls|apps\.py|conftest|__init__)([/_.-]|$)"
    r"|/management/",
    re.I,
)
SAFE_PATH = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*(/[a-zA-Z0-9_][a-zA-Z0-9_.-]*)*")
BACKEND_TEST = re.compile(r"backend/(?:.*/)?(?:tests|test_.+|.+_tests)\.py")
FRONTEND_TEST = re.compile(r"frontend/.*\.(?:spec|test)\.[cm]?[jt]sx?")


def git(*args):
    return subprocess.check_output(["git", *args], timeout=30).decode("utf-8")


def changed_files(event):
    pr = event["pull_request"]
    base, head = pr["base"]["sha"], pr["head"]["sha"]
    # Compare the tested merge against its actual first parent, not a moving branch
    # or a paginated API. Treat renames as deletion + addition, including old paths.
    if git("log", "-1", "--format=%P").split() != [base, head]:
        return []
    fields = git("diff", "--raw", "--no-renames", "-z", "HEAD^1", "HEAD", "--").split("\0")
    if fields.pop() or len(fields) % 2:
        return []
    paths = []
    for meta, path in zip(fields[::2], fields[1::2]):
        old, new, _, _, status = meta.split()
        if (old, new, status) not in {
            (":100644", "100644", "M"), (":000000", "100644", "A")
        }:
            return []
        paths.append(path)
    return paths


def normalized(text):
    return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", text).lower().replace("-", "_")


def module_for(path):
    match = re.fullmatch(r"backend/apps/([a-z_]+)/.+\.py", path)
    if match:
        return match[1]
    match = re.fullmatch(
        r"frontend/src/(?:views|components|composables|utils|stores)/([^/]+)/.+\.(?:vue|js|ts|css)",
        path,
    )
    if not match:
        match = re.fullmatch(r"frontend/src/api/([^/.]+)(?:/.*)?\.(?:js|ts)", path)
    if match:
        name = normalized(match[1])
        aliases = {"workflow": "workflows", "lifecycle": "products", "analytics": "reports"}
        return aliases.get(name, name)
    return None


def marker(names):
    return re.compile(r"(?<![a-z0-9])(?:" + "|".join(sorted(names)) + r")(?![a-z0-9])")


def select(changed, files, read):
    modules, tests = set(), set()
    for name in changed:
        if not name.startswith(ROOT) or not SAFE_PATH.fullmatch(name):
            return None
        path = name[len(ROOT):]
        if BACKEND_TEST.fullmatch(path) or FRONTEND_TEST.fullmatch(path):
            tests.add(path)
            if path.startswith(("backend/tests/", "frontend/tests/")):
                continue
        elif RISK.search(normalized(path)):
            return None
        module = module_for(path)
        if module not in MODULES:
            return None
        modules.add(module)
    if len(modules) != 1:
        return None

    module = modules.pop()
    family = {module, *MODULES[module].split()}
    filename, reference = marker(family), marker(family - GENERIC)
    suites = {"backend": [], "frontend": []}
    for path in sorted(files):
        if not (BACKEND_TEST.fullmatch(path) or FRONTEND_TEST.fullmatch(path)):
            continue
        if not filename.search(normalized(path)) and not reference.search(normalized(read(path))):
            continue
        if not SAFE_PATH.fullmatch(path):
            return None
        tests.discard(path)
        layer, relative = path.split("/", 1)
        suites[layer].append(relative)
    # A changed test outside the inferred family or no coverage on either side
    # makes the inference uncertain. Never pass an empty suite as success.
    if tests or not all(suites.values()):
        return None
    return module, suites


def plan():
    if os.environ.get("GITHUB_EVENT_NAME") != "pull_request":
        return None
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
    changed = changed_files(event)
    if not changed:
        return None
    paths = git("ls-files", "-z", "--", ROOT + "backend", ROOT + "frontend").split("\0")
    return select(
        changed,
        [p[len(ROOT):] for p in paths if p],
        lambda path: Path(ROOT, path).read_text(encoding="utf-8"),
    )


def main():
    try:
        result = plan()
    except (KeyError, ValueError, TypeError, OSError, subprocess.SubprocessError) as error:
        print(f"Cannot verify PR scope ({type(error).__name__}); running full suites.")
        result = None
    if not result:
        print("Full suites: not a single covered application module.")
        return
    module, suites = result
    print(f"Module: {module}; backend: {len(suites['backend'])}; frontend: {len(suites['frontend'])}")
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        for layer, files in suites.items():
            print(f"{layer}={' '.join(files)}", file=output)


if __name__ == "__main__":
    main()
