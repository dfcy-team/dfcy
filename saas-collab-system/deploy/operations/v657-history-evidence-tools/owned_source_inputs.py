"""Load the exact completed v3 source bundle, preserving all three origins.

This function reads metadata only. It neither finalizes missing baselines nor
starts an exec. The caller must verify its own package before importing here.
"""
import hashlib,json,os,re,stat,sys
from pathlib import Path

def _source_version(root):
    root=Path(root)
    if not re.fullmatch('/opt/saas-collab/production/operations/owned-history-worker-v1/[0-9a-f]{32}/source-v[345]',root.as_posix()):
        raise ValueError('EXACT_OWNED_SOURCE_CONTEXT_REQUIRED')
    return root.name[-1]

def _required_inputs(version):
    if version not in ('3','4','5'):raise ValueError('EXACT_OWNED_SOURCE_CONTEXT_REQUIRED')
    required={'capture-manifest.json','inventory.json','retained-index.json','compatibility.json','owned-retained-index.json'}
    if version in ('4','5'):required.add('prior-v3-index.json')
    return required

def _driver_module(version):
    if version not in ('3','4','5'):raise ValueError('EXACT_OWNED_SOURCE_CONTEXT_REQUIRED')
    return 'owned_baseline_driver_v'+version

def read_private(path,limit=1048576):
    path=Path(path)
    if path.resolve(strict=True)!=path:raise ValueError('SOURCE_PATH_CHANGED')
    parent=path.parent.stat()
    if parent.st_uid!=os.geteuid()or parent.st_mode&0o077:raise ValueError('PRIVATE_PARENT_REQUIRED')
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    try:
        a=os.fstat(fd)
        if not stat.S_ISREG(a.st_mode)or a.st_uid!=os.geteuid()or a.st_nlink!=1 or a.st_mode&0o077 or not 0<a.st_size<=limit:raise ValueError('SOURCE_FILE_BOUND_OR_PERMISSIONS')
        raw=os.read(fd,limit+1);b=os.fstat(fd);c=path.stat()
        identity=lambda x:(x.st_dev,x.st_ino,x.st_size,x.st_mtime_ns,x.st_ctime_ns)
        if len(raw)!=a.st_size or identity(a)!=identity(b)or identity(b)!=identity(c):raise ValueError('SOURCE_FILE_CHANGED')
        return raw
    finally:os.close(fd)

def load_completed_source(root,freeze_sha256,guard):
    root=Path(root)
    version=_source_version(root)
    if type(freeze_sha256)is not str or re.fullmatch('[0-9a-f]{64}',freeze_sha256)is None or not callable(guard):raise ValueError('EXACT_OWNED_SOURCE_CONTEXT_REQUIRED')
    if guard()is not True:raise ValueError('SOURCE_READ_GUARD_LOST')
    raw=read_private(root/'host-freeze.json')
    if hashlib.sha256(raw).hexdigest()!=freeze_sha256:raise ValueError('SOURCE_FREEZE_CHANGED')
    freeze=json.loads(raw)
    if freeze.get('format')!='owned-source-dispatch-freeze.v1':raise ValueError('SOURCE_FREEZE_FORMAT')
    for name,pin in freeze['code_sha256'].items():
        if Path(name).name!=name or not name.endswith('.py')or hashlib.sha256(read_private(root/'code'/name)).hexdigest()!=pin:raise ValueError('SOURCE_CODE_CHANGED')
        # Shared dependencies already imported by the writer must be the same
        # pinned bytes, rather than an older module remaining in sys.modules.
        module=sys.modules.get(name[:-3])
        if module is not None:
            path=getattr(module,'__file__',None)
            if not path or hashlib.sha256(Path(path).read_bytes()).hexdigest()!=pin:raise ValueError('MIXED_SOURCE_DEPENDENCY')
    required=_required_inputs(version)
    if set(freeze['inputs_sha256'])!=required:raise ValueError('SOURCE_INPUT_SET')
    docs={}
    for name,pin in freeze['inputs_sha256'].items():
        raw=read_private(root/name)
        if hashlib.sha256(raw).hexdigest()!=pin:raise ValueError('SOURCE_INPUT_CHANGED')
        docs[name]=json.loads(raw)
    from importlib import import_module
    OwnedBaselineStore=import_module(_driver_module(version)).OwnedBaselineStore
    from materials import digest
    capture=docs['capture-manifest.json'];inventory=docs['inventory.json']
    from owned_job_plan import INVENTORY_SHA256
    if capture['inventory_sha256']!=INVENTORY_SHA256 or digest(inventory)!=INVENTORY_SHA256 or len(inventory['jobs'])!=104 or inventory['total_rows']!=660343:raise ValueError('ORIGINAL_SOURCE_SCOPE_CHANGED')
    extra=dict(prior_v3_doc=docs['prior-v3-index.json'],prior_v3_pin=freeze['inputs_sha256']['prior-v3-index.json'])if version in ('4','5')else{}
    store=OwnedBaselineStore(root/'results',inventory,INVENTORY_SHA256,guard,manifest=capture,execution_root=capture['registry_root'],retained_index=docs['retained-index.json'],index_sha256=freeze['inputs_sha256']['retained-index.json'],legacy_root='/opt/saas-collab/production/.replenishment-history-generation2-v1/baseline-input/results',owned_index_doc=docs['owned-retained-index.json'],owned_index_pin=freeze['inputs_sha256']['owned-retained-index.json'],**extra)
    try:
        document=store.collect();raw=read_private(root/'results'/'source-baselines.json');document_sha=digest(document)
        if hashlib.sha256(raw).hexdigest()!=document_sha or json.loads(raw)!=document or len(document['jobs'])!=104 or document['rows']!=660343:raise ValueError('FINALIZED_104_SOURCE_DOCUMENT_REQUIRED')
        sources={n:read_private(root/'code'/n,65536)for n in capture['code_sha256']}
        if any(hashlib.sha256(sources[n]).hexdigest()!=pin for n,pin in capture['code_sha256'].items())or guard()is not True:raise ValueError('SOURCE_CHILD_OR_GUARD_CHANGED')
        return dict(capture=capture,inventory=inventory,document=document,document_sha256=document_sha,baseline_sources=sources,store=store,compatibility=docs['compatibility.json'],freeze_sha256=freeze_sha256)
    except BaseException:
        store.close();raise
