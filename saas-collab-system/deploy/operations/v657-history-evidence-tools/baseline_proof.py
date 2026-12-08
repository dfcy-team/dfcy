"""Independent verification of retained baseline execution lineage."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from baseline_bootstrap import ORDER

HEX=re.compile(r'^[0-9a-f]{64}$')
LIMIT=16384

def canonical(value):
    return json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False).encode()

def digest(raw): return hashlib.sha256(raw).hexdigest()

def _private_dir(path):
    p=Path(path)
    if not p.is_absolute() or p.resolve(strict=True)!=p: raise ValueError('unsafe_proof_root')
    s=os.stat(p,follow_symlinks=False)
    if not stat.S_ISDIR(s.st_mode) or s.st_mode&0o077 or s.st_uid!=os.geteuid(): raise ValueError('private_proof_root_required')
    return p

def _read(root,name):
    fd=os.open(root/name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    try:
        a=os.fstat(fd)
        if not stat.S_ISREG(a.st_mode) or a.st_nlink!=1 or a.st_size>LIMIT or a.st_uid!=os.geteuid() or a.st_mode&0o077: raise ValueError('unsafe_proof_file')
        raw=os.read(fd,LIMIT+1); b=os.fstat(fd); c=os.stat(root/name,follow_symlinks=False)
        ident=lambda s:(s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns,s.st_nlink)
        if len(raw)!=a.st_size or ident(a)!=ident(b) or ident(b)!=ident(c): raise ValueError('proof_changed')
        v=json.loads(raw.decode('utf-8'))
        if canonical(v)!=raw: raise ValueError('noncanonical_proof')
        return raw,v
    finally: os.close(fd)

def verify(root,manifest,entry,record):
    """Return True only when receipt hashes are backed by closed registry and guardian lineage."""
    try:
        if type(manifest)is not dict or type(entry)is not dict or type(record)is not dict: return False
        backend=manifest['backend']; env=record['envelope']; nonce=record['nonce']; eid=record['exec_id']
        if (manifest.get('registry_root')!=str(root) or not HEX.fullmatch(nonce) or not HEX.fullmatch(eid)
            or env.get('format')!='replenishment-baseline-exec.v1' or env.get('backend_id')!=backend['id']
            or env.get('application_image')!=backend['image'] or env.get('expected_generation')!=backend['generation']
            or env.get('capture_manifest_sha256')!=digest(canonical(manifest))
            or env.get('request',{}).get('scope')!=entry.get('scope') or env.get('request',{}).get('source_status')!=entry.get('source_status')
            or env.get('request',{}).get('inventory_sha256')!=manifest.get('inventory_sha256')
            or type(env.get('code_sha256')) is not dict or type(manifest.get('code_sha256')) is not dict
            or env.get('command_sha256')!=record.get('command_sha256')): return False
        req=env.get('request',{})
        app=manifest.get('application_files')
        if (type(app)is not dict or len(app)!=8 or req.get('application_files')!=app):return False
        children={n+'.py'for n in ORDER};required=children|{n+'.py'for n in('atomic_metadata','engine_client','exec_guardian','guardian_runtime')}
        if (env['code_sha256']!={k:manifest['code_sha256'][k]for k in required}
            or req.get('code_sha256')!={k:manifest['code_sha256'][k]for k in children}):return False
        if (req.get('nonce')!=nonce or type(req.get('request_sha256')) is not str
            or req['request_sha256']!=digest(canonical({k:v for k,v in req.items() if k!='request_sha256'}))): return False
        if (record.get('baseline') is None or record.get('source_status')!=entry.get('source_status')
            or record.get('inventory_sha256')!=manifest.get('inventory_sha256')
            or record.get('capture_manifest_sha256')!=digest(canonical(manifest))
            or record.get('execution_sha256')!=digest(canonical(env)) or record.get('request_sha256')!=env.get('request',{}).get('request_sha256')
            or record.get('read_only')is not True or record.get('migration_started')is not False
            or record.get('restore_verified')is not False): return False
        r=_private_dir(root); sr=_private_dir(r/('session-'+nonce))
        _,ticket=_read(sr,'guardian-ticket.json'); _,terminal=_read(sr,'guardian-terminal.json'); _,audit=_read(sr,'terminal-audit.json')
        _,result=_read(sr,'baseline-result.json')
        expected_result={'v':1,'kind':'baseline_result','request_sha256':record['request_sha256'],'nonce':nonce,
            'inventory_sha256':manifest['inventory_sha256'],'source_status':entry['source_status'],
            'baseline':record['baseline'],'read_only':True,'database_changed':False}
        if canonical(result)!=canonical(expected_result):return False
        _,archive=_read(r,'closed-'+nonce+'.json')
        if set(ticket)!={'version','plan_sha256','nonce','exec_id','container_id','image','container_started_at','command_sha256','lock_witnesses'}: return False
        if (type(ticket['version'])is not int or ticket['version']!=1 or ticket['nonce']!=nonce or ticket['exec_id']!=eid or ticket['container_id']!=backend['id']
            or ticket['image']!=backend['image'] or ticket['container_started_at']!=backend['generation'][0]
            or ticket['command_sha256']!=record['command_sha256'] or ticket['plan_sha256']!=record['execution_sha256']): return False
        tsha=digest(canonical(ticket)); termsha=digest(canonical(terminal))
        expected={'ticket_sha256':tsha,'exec_id':eid,'container_id':backend['id'],'image':backend['image'],
          'container_started_at':backend['generation'][0],'command_sha256':record['command_sha256'],'exit_code':0}
        if canonical(terminal)!=canonical(expected): return False
        if audit!={'exec_id':eid,'guardian_terminal_sha256':termsha,'plan_sha256':record['execution_sha256']}: return False
        stable={'ID':eid,'ContainerID':backend['id'],'Running':False,'ExitCode':0,'command_sha256':record['command_sha256']}
        if (type(archive.get('active_sha256')) is not str or not HEX.fullmatch(archive['active_sha256'])
            or type(archive.get('version')) is not int or type(archive.get('durable_audit_ack')) is not bool): return False
        if canonical(archive)!=canonical({'version':1,'outcome':'session_terminal','nonce':nonce,'active_sha256':archive.get('active_sha256'),
          'exec_witness':stable,'exec_witness_sha256':digest(canonical(stable)),'guardian_terminal_sha256':termsha,'durable_audit_ack':True}): return False
        return (record.get('terminal_receipt_sha256')==digest(canonical(archive)) and record.get('request_sha256')==env['request']['request_sha256'])
    except (OSError,ValueError,KeyError,TypeError,UnicodeError,json.JSONDecodeError): return False
