"""Select covered suites for a verified merge or one main commit; otherwise run full CI."""

import ast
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


def changed_files(event, *, push=False):
    if push:
        # Only accept the actual single-parent transition delivered by GitHub.
        if (event.get("ref") != "refs/heads/main" or event.get("forced") is not False
                or git("rev-parse", "HEAD").strip() != event.get("after")):
            return []
        expected = [event["before"]]
    else:
        pr = event["pull_request"]
        expected = [pr["base"]["sha"], pr["head"]["sha"]]
    # Compare the tested merge against its actual first parent, not a moving branch
    # or a paginated API. Treat renames as deletion + addition, including old paths.
    if git("log", "-1", "--format=%P").split() != expected:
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


FINGERPRINT = "backend/scripts/production_build_only.py"
MIGRATION = re.compile(r"backend/apps/([a-z_]+)/migrations/\d{4}_[a-z0-9_]+\.py")
SCHEMA_TEST = re.compile(r"(?:migration|production_build_only|data_scope|tenant_isolation)")


def new_link_table(source, module):
    """Recognize a single generated FK-only table without executing PR code."""
    tree = ast.parse(source)
    if not tree.body or not isinstance(tree.body[-1], ast.ClassDef):
        return None
    migration = tree.body[-1]
    if (any(not isinstance(n, (ast.Import, ast.ImportFrom)) for n in tree.body[:-1])
            or migration.name != "Migration" or migration.decorator_list or migration.keywords
            or [ast.unparse(b) for b in migration.bases] != ["migrations.Migration"]
            or len(migration.body) != 2):
        return None
    deps, ops = migration.body
    if not all(isinstance(n, ast.Assign) and len(n.targets) == 1
               and ast.unparse(n.targets[0]) == key and isinstance(n.value, ast.List)
               for n, key in ((deps, "dependencies"), (ops, "operations"))):
        return None
    allowed = {module, "tenants", "masterdata"}
    dependencies = ast.literal_eval(deps.value)
    if (not dependencies or {a for a, _ in dependencies} - allowed
            or module not in {a for a, _ in dependencies} or len(ops.value.elts) != 1):
        return None
    create = ops.value.elts[0]
    if not isinstance(create, ast.Call) or ast.unparse(create.func) != "migrations.CreateModel" or create.args:
        return None
    args = {kw.arg: kw.value for kw in create.keywords}
    if set(args) - {"name", "fields", "options"} or not isinstance(args.get("fields"), ast.List):
        return None
    if "options" in args:
        options = args["options"]
        if not isinstance(options, ast.Dict) or [ast.literal_eval(k) for k in options.keys] != ["constraints"]:
            return None
    calls = {"migrations.CreateModel", "models.BigAutoField", "models.ForeignKey", "models.UniqueConstraint"}
    if any(ast.unparse(n.func) not in calls for n in ast.walk(create) if isinstance(n, ast.Call)):
        return None
    refs = set()
    for field in args["fields"].elts:
        if not isinstance(field, ast.Tuple) or len(field.elts) != 2:
            return None
        key, item = field.elts
        if not isinstance(item, ast.Call):
            return None
        if ast.literal_eval(key) == "id" and ast.unparse(item.func) == "models.BigAutoField":
            continue
        if ast.unparse(item.func) != "models.ForeignKey" or item.args:
            return None
        kw = {k.arg: k.value for k in item.keywords}
        app, model = ast.literal_eval(kw["to"]).split(".")
        if app not in allowed or not re.fullmatch("[a-z0-9_]+", model):
            return None
        if app != module and (app, model) != ("tenants", "tenant"):
            if (app, model) != ("masterdata", "storemaster") or ast.literal_eval(kw["related_name"]) != "+":
                return None
        refs.add((app, model))
    name = ast.literal_eval(args["name"])
    if (not re.fullmatch("[A-Z][A-Za-z0-9]*", name) or ("tenants", "tenant") not in refs
            or not any(a == module for a, _ in refs) or len(refs) < 3):
        return None
    return name


def link_scope(changed, added, read, previous):
    candidates = [p for p in changed if MIGRATION.fullmatch(p)]
    if len(candidates) != 1 or candidates[0] not in added:
        return None
    path = candidates[0]
    module = MIGRATION.fullmatch(path)[1]
    models = f"backend/apps/{module}/models.py"
    if module not in MODULES or models not in changed or models in added:
        return None
    name = new_link_table(read(path), module)
    if not name:
        return None
    old, new = ast.parse(previous(models)), ast.parse(read(models))
    extra = [n for n in new.body if isinstance(n, ast.ClassDef) and n.name == name]
    if (len(extra) != 1 or extra[0].decorator_list or extra[0].keywords
            or [ast.unparse(b) for b in extra[0].bases] != ["TenantValidatedModel"]
            or any(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name != "clean"
                   for n in ast.walk(extra[0]))):
        return None
    new.body.remove(extra[0])
    if ast.dump(old) != ast.dump(new) or any(getattr(n, "name", None) == name for n in old.body):
        return None
    if FINGERPRINT in changed:
        line = r'^MIGRATION_SHA = "[0-9a-f]{64}"$'
        before = re.subn(line, "", previous(FINGERPRINT), flags=re.M)
        after = re.subn(line, "", read(FINGERPRINT), flags=re.M)
        if before != after or before[1] != 1:
            return None
    return module, {path, models, FINGERPRINT}


def direct_consumers(module, changed, files, read):
    # Include the suites of callers outside this app, even when their tests
    # reference only their own service and never mention the changed model.
    prefix = ROOT + "backend/apps/" + module + "/"
    sources = {name[len(prefix):-3].replace("/", ".") for name in changed
               if name.startswith(prefix) and name.endswith(".py") and "/migrations/" not in name}
    imports = re.compile(rf"\b(?:from|import)\s+apps\.{module}(?:\.([\w.]+))?\b")
    consumers = {}
    for path in files:
        match = re.fullmatch(r"backend/apps/([a-z_]+)/.+\.py", path)
        if (not match or match[1] == module or "/migrations/" in path
                or BACKEND_TEST.fullmatch(path)):
            continue
        if any(not m[1] or m[1] in sources for m in imports.finditer(read(path))):
            consumers.setdefault(match[1], set()).add(Path(path).stem)
    return consumers


def select(changed, files, read, *, link=None):
    modules, tests = set(), set()
    for name in changed:
        if not name.startswith(ROOT) or not SAFE_PATH.fullmatch(name):
            return None
        path = name[len(ROOT):]
        if link and path in link[1]:
            modules.add(link[0])
            continue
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
    consumers = direct_consumers(module, changed, files, read) if link else {}
    if consumers.keys() - MODULES.keys():
        return None
    related = {app: (marker({app, *sources}), marker({app + r"\." + source for source in sources}))
               for app, sources in consumers.items()}
    uncovered = set(consumers)
    covered = set()
    suites = {"backend": [], "frontend": []}
    for path in sorted(files):
        if not (BACKEND_TEST.fullmatch(path) or FRONTEND_TEST.fullmatch(path)):
            continue
        schema_test = link and path.startswith("backend/") and SCHEMA_TEST.search(path)
        label = normalized(path)
        contents = normalized(read(path)) if related or not filename.search(label) else ""
        hits = {app for app, (suite, source) in related.items()
                if suite.search(label) or source.search(contents)}
        if path.startswith("backend/"):
            uncovered.difference_update(hits)
        own = filename.search(label) or reference.search(contents)
        if not schema_test and not hits and not own:
            continue
        if not SAFE_PATH.fullmatch(path):
            return None
        tests.discard(path)
        layer, relative = path.split("/", 1)
        if own:
            covered.add(layer)
        suites[layer].append(relative)
    # A changed test outside the inferred family or no coverage on either side
    # makes the inference uncertain. Never pass an empty suite as success.
    if tests or uncovered or covered != {"frontend", "backend"}:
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
    kind = os.environ.get("GITHUB_EVENT_NAME")
    if kind not in ("pull_request", "push"):
        return None
    if kind == "push" and os.environ.get("GITHUB_REF") != "refs/heads/main":
        return None
    if not os.environ.get("GITHUB_EVENT_PATH"):
        return None
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
    changed = verified_scope(changed_files(event, push=kind == "push"))
    if not changed:
        return None
    paths = git("ls-files", "-z", "--", ROOT + "backend", ROOT + "frontend").split("\0")
    def read(path):
        return Path(ROOT, path).read_text(encoding="utf-8")

    relative = [p[len(ROOT):] for p in changed if p.startswith(ROOT)]
    link = None
    if any(MIGRATION.fullmatch(p) for p in relative):
        added = git("diff", "--name-only", "-z", "--no-renames", "--diff-filter=A", "HEAD^1", "HEAD", "--")
        link = link_scope(relative, {p[len(ROOT):] for p in added.split("\0") if p.startswith(ROOT)},
                          read, lambda p: git("show", "HEAD^1:" + ROOT + p))
    return select(changed, [p[len(ROOT):] for p in paths if p], read, link=link)


def main():
    try:
        result = plan()
    except (KeyError, ValueError, SyntaxError, TypeError, OSError, subprocess.SubprocessError) as error:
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
