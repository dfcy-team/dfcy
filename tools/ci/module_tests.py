"""Select covered suites for a verified PR merge. Empty outputs mean full CI."""

import hashlib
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
    "influencers": "influencer bd outreach sample creator sample_fulfillment sample_import target_invites",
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
    if len(modules) > 1 and all(p.startswith(ROOT + "frontend/src/views/") for p in changed):
        # Only independent page paths may combine scopes. Require both suites
        # for each module, not just coverage somewhere in the union.
        combined = {"frontend": set(), "backend": set()}
        for name in sorted(modules):
            group = [p for p in changed if module_for(p[len(ROOT):]) == name]
            scoped = select(group, files, read)
            if not scoped:
                return None
            for layer, paths in scoped[1].items():
                combined[layer].update(paths)
        return "+".join(sorted(modules)), {k: sorted(v) for k, v in combined.items()}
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


# Only this reviewed, read-only timer template belongs to the outreach suite.
# Any changed unit, collector or new operation must get full verification.
TIMER = ROOT + "operations/target-invites/"
TIMER_INPUTS = {
    TIMER + "refresh.py": "9e971fab96221653759fbb08ea4f1e4befe6f689a58b5f4ed3ffa41b919def14",
    TIMER + "saas-target-invites.service": "cec4b3f5427b42ab4811635e84b488662d8b7695547b144b0bc56bd11cdf5e7c",
    TIMER + "saas-target-invites.timer": "308a0efb78a15b374366867d6a79b0fc6148881b6f647c063ac9798ac508c952",
}
COLLECTOR = ROOT + "backend/apps/influencers/target_invites.py"


def verified_scope(changed):
    if set(changed) != TIMER_INPUTS.keys():
        return changed
    for path, expected in {**TIMER_INPUTS, COLLECTOR: "a03718e7269b88506336378c871f9760b1d5622c81d0120d39ba5002d1343f46"}.items():
        source = Path(path)
        if source.is_symlink() or hashlib.sha256(source.read_bytes()).hexdigest() != expected:
            return []
    return [COLLECTOR, ROOT + "backend/tests/test_target_invites.py"]


def plan():
    if os.environ.get("GITHUB_EVENT_NAME") != "pull_request":
        return None
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
    changed = verified_scope(changed_files(event))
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
        print("Full suites: scope or coverage could not be verified.")
        return
    module, suites = result
    print(f"Module: {module}; backend: {len(suites['backend'])}; frontend: {len(suites['frontend'])}")
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        for layer, files in suites.items():
            print(f"{layer}={' '.join(files)}", file=output)


if __name__ == "__main__":
    main()
