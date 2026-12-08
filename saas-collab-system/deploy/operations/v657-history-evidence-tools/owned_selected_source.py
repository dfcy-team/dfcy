"""Validate and expose exactly one retained owned-v5 baseline."""
import copy, hashlib, importlib, json, re
from pathlib import Path

from owned_source_inputs import read_private, _source_version

INVENTORY_SHA256 = "5fb369c9aee1c1697d78aa11f73200bca068d2246d1b18f20cc7a5041fe0dc19"
SOURCE_FORMAT = "owned-per-job-source.v2"

def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()

def _check_guard(guard):
    if guard() is not True: raise ValueError("SOURCE_READ_GUARD_LOST")

def load_selected_source(root, freeze_sha256, job_id, guard):
    root=Path(root)
    if root.name=='source-v6':
        from owned_selected_v6_source import load_selected_v6_source
        return load_selected_v6_source(root,freeze_sha256,job_id,guard)
    if _source_version(root)!="5" or not re.fullmatch(r"[0-9a-f]{64}",str(freeze_sha256)) or not re.fullmatch(r"[0-9a-f]{32}",str(job_id)) or not callable(guard):
        raise ValueError("EXACT_SELECTED_SOURCE_CONTEXT_REQUIRED")
    _check_guard(guard)
    root_stat=root.stat()
    if root.resolve(strict=True)!=root or root_stat.st_uid!=__import__("os").geteuid() or root_stat.st_mode&0o077: raise ValueError("PRIVATE_SOURCE_ROOT_REQUIRED")
    root_identity=(root_stat.st_dev,root_stat.st_ino)
    freeze_raw=read_private(root/"host-freeze.json")
    if hashlib.sha256(freeze_raw).hexdigest()!=freeze_sha256: raise ValueError("SOURCE_FREEZE_CHANGED")
    freeze=json.loads(freeze_raw)
    if freeze.get("format")!="owned-source-dispatch-freeze.v1": raise ValueError("SOURCE_FREEZE_FORMAT")
    for name,pin in freeze.get("code_sha256",{}).items():
        if Path(name).name!=name or not name.endswith(".py"): raise ValueError("SOURCE_CODE_CHANGED")
        _check_guard(guard); code_raw=read_private(root/"code"/name)
        if hashlib.sha256(code_raw).hexdigest()!=pin: raise ValueError("SOURCE_CODE_CHANGED")
        module=__import__("sys").modules.get(name[:-3])
        if module is not None:
            module_path=getattr(module,"__file__",None)
            if not module_path or hashlib.sha256(Path(module_path).read_bytes()).hexdigest()!=pin: raise ValueError("MIXED_SOURCE_DEPENDENCY")
    expected={"capture-manifest.json","inventory.json","retained-index.json","compatibility.json","owned-retained-index.json","prior-v3-index.json"}
    if set(freeze.get("inputs_sha256",{}))!=expected: raise ValueError("SOURCE_INPUT_SET")
    docs={}
    for name,pin in freeze["inputs_sha256"].items():
        _check_guard(guard); raw=read_private(root/name)
        if hashlib.sha256(raw).hexdigest()!=pin: raise ValueError("SOURCE_INPUT_CHANGED")
        docs[name]=json.loads(raw)
    from materials import digest, scopes
    inventory=docs["inventory.json"]
    if digest(inventory)!=INVENTORY_SHA256 or len(inventory.get("jobs",[]))!=104 or inventory.get("total_rows")!=660343: raise ValueError("ORIGINAL_SOURCE_SCOPE_CHANGED")
    entries=scopes(inventory,allow_cancelled=False)
    selected=[e for e in entries if e["scope"]["job_id"]==job_id]
    if len(selected)!=1: raise ValueError("SELECTED_JOB_NOT_IN_ORIGINAL_INVENTORY")
    entry=selected[0]
    driver=importlib.import_module("owned_baseline_driver_v5")
    allowed={e["scope"]["job_id"] for e in entries}
    result=None; origin=None
    # Try only the selected entry in each pinned origin. Missing unrelated records are irrelevant.
    sources=[("legacy", "retained-index.json", "retained_index", "index_sha256", "legacy_root"),
             ("owned", "owned-retained-index.json", "owned_retained", "owned_index_pin", "owned_root"),
             ("prior-v3", "prior-v3-index.json", "prior_v3", "prior_v3_pin", "v3_root")]
    store_obj=object.__new__(driver.OwnedBaselineStore)
    store_obj.inventory_sha256=INVENTORY_SHA256; store_obj.allowed=allowed; store_obj.entries=selected
    store_obj.retained=importlib.import_module("retained_job_index").validate_index(docs["retained-index.json"],freeze["inputs_sha256"]["retained-index.json"],INVENTORY_SHA256,allowed)
    store_obj.index_sha256=freeze["inputs_sha256"]["retained-index.json"]
    oi=importlib.import_module("owned_retained_index")
    store_obj.owned_retained=oi.validate_index(docs["owned-retained-index.json"],freeze["inputs_sha256"]["owned-retained-index.json"],INVENTORY_SHA256,allowed,set(store_obj.retained["jobs"]))
    store_obj.owned_index_pin=freeze["inputs_sha256"]["owned-retained-index.json"]
    vi=importlib.import_module("owned_retained_v3_index")
    store_obj.prior_v3=vi.validate_index(docs["prior-v3-index.json"],freeze["inputs_sha256"]["prior-v3-index.json"],INVENTORY_SHA256,allowed,set(store_obj.retained["jobs"])|set(store_obj.owned_retained["jobs"]))
    store_obj.prior_v3_pin=freeze["inputs_sha256"]["prior-v3-index.json"]
    if sum(job_id in idx["jobs"] for idx in (store_obj.retained,store_obj.owned_retained,store_obj.prior_v3))!=1: raise ValueError("SELECTED_ORIGIN_MISSING_OR_CONFLICT")
    def pin():
        _check_guard(guard)
        now=root.stat()
        if root.resolve(strict=True)!=root or (now.st_dev,now.st_ino)!=root_identity or now.st_uid!=__import__("os").geteuid() or now.st_mode&0o077: raise ValueError("SOURCE_NAMESPACE_CHANGED")
        if hashlib.sha256(read_private(root/"host-freeze.json")).hexdigest()!=freeze_sha256: raise ValueError("SOURCE_FREEZE_CHANGED")
        for filename, expected_pin in freeze["inputs_sha256"].items():
            if hashlib.sha256(read_private(root/filename)).hexdigest()!=expected_pin: raise ValueError("SOURCE_INPUT_CHANGED")
        for filename, expected_pin in freeze["code_sha256"].items():
            if hashlib.sha256(read_private(root/"code"/filename)).hexdigest()!=expected_pin: raise ValueError("SOURCE_CODE_CHANGED")
        _check_guard(guard)
        return True
    store_obj.pin=pin
    store_obj.legacy_root=Path("/opt/saas-collab/production/.replenishment-history-generation2-v1/baseline-input/results")
    store_obj.owned_root=Path(store_obj.owned_retained["result_root"]);store_obj.v3_root=Path(store_obj.prior_v3["result_root"])
    store_obj.validated_record=lambda e: driver.OwnedBaselineStore.validated_record(store_obj,e)
    store_obj.close=lambda: None
    try:
        _check_guard(guard); record=store_obj.validated_record(entry); _check_guard(guard)
        result=record["baseline"]
        if result["scope"]!=entry["scope"] or result["rows"]!=entry["scope"]["rows"]: raise ValueError("SELECTED_BASELINE_SCOPE_MISMATCH")
        key=next(name for name,idx in (("legacy",store_obj.retained),("owned",store_obj.owned_retained),("prior-v3",store_obj.prior_v3)) if job_id in idx["jobs"])
        idx={"legacy":store_obj.retained,"owned":store_obj.owned_retained,"prior-v3":store_obj.prior_v3}[key]
        pin={"legacy":store_obj.index_sha256,"owned":store_obj.owned_index_pin,"prior-v3":store_obj.prior_v3_pin}[key]
        origin={"kind":key,"index_sha256":pin,"receipt_sha256":idx["jobs"][job_id]["receipt_sha256"],"result_root":idx["result_root"] if "result_root" in idx else str(store_obj.legacy_root)}
        jobs=[dict(source_status=entry["source_status"],scope=copy.deepcopy(entry["scope"]),rows=result["rows"],primary_keys_sha256=result["primary_keys_sha256"],immutable_sha256=result["immutable_sha256"],semantic_sha256=result["semantic_sha256"])]
        document=dict(format=SOURCE_FORMAT,inventory_sha256=INVENTORY_SHA256,original_jobs=104,original_rows=660343,rows=result["rows"],jobs=jobs,origin=origin,read_only=True,migration_started=False,restore_verified=False)
        document_sha=_digest(document)
        def collect():
            _check_guard(guard)
            again=store_obj.validated_record(entry)["baseline"]
            _check_guard(guard)
            if again!=result: raise ValueError("SELECTED_BASELINE_CHANGED")
            return copy.deepcopy(document)
        store_obj.collect=collect
        _check_guard(guard)
        capture=docs["capture-manifest.json"]
        proof_mod=importlib.import_module("owned_source_proof_v5")
        proof_mod.validate_manifest(capture)
        if capture.get("inventory_sha256")!=INVENTORY_SHA256: raise ValueError("CAPTURE_INVENTORY_MISMATCH")
        sources={n:read_private(root/"code"/n,65536) for n in capture["code_sha256"]}
        if any(hashlib.sha256(sources[n]).hexdigest()!=pin for n,pin in capture["code_sha256"].items()): raise ValueError("SOURCE_CHILD_CHANGED")
        _check_guard(guard)
        return dict(capture=capture,inventory=inventory,document=document,document_sha256=document_sha,baseline_sources=sources,store=store_obj,compatibility=docs["compatibility.json"],freeze_sha256=freeze_sha256,source_format=SOURCE_FORMAT)
    except BaseException:
        store_obj.close(); raise

