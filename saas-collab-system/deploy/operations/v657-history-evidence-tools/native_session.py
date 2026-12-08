"""Single-attempt host exec lifecycle. No CLI, scheduler or retry policy."""
import hashlib
import copy
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import stat

from child_bootstrap import make_command
from controller import plan_sha256
from exec_guardian import command_sha256_for_argv
from exec_stream import ExecStream
from parent_session import ParentSession
from session_registry import SessionRegistry, canonical
from atomic_metadata import publish_noreplace


class NativeSessionError(RuntimeError):
    pass


def read_metadata(root,name):
    if name not in ('guardian-ready.json','guardian-terminal.json','terminal-audit.json'):raise NativeSessionError('read_name_forbidden')
    if root.resolve(strict=True)!=root:raise NativeSessionError('unsafe_session_root')
    fd=os.open(root/name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    try:
        before=os.fstat(fd)
        if not stat.S_ISREG(before.st_mode)or before.st_nlink!=1 or before.st_size>8192:
            raise NativeSessionError('unsafe_metadata')
        raw=os.read(fd,8193);after=os.fstat(fd);current=os.stat(root/name,follow_symlinks=False)
        identity=lambda s:(s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns,s.st_nlink)
        if len(raw)!=before.st_size or identity(before)!=identity(after)or identity(after)!=identity(current):
            raise NativeSessionError('metadata_changed')
        return raw
    finally:os.close(fd)


def publish(root, name, value, *, allow_identical_terminal=False):
    if name not in ('guardian-ticket.json', 'start-armed.json', 'start-observed.json', 'terminal-audit.json'):
        raise NativeSessionError('metadata_name_forbidden')
    if root.resolve(strict=True) != root or any(p.is_symlink() for p in (root,*root.parents)):
        raise NativeSessionError('unsafe_session_root')
    raw=canonical(value)
    if len(raw)>16384:raise NativeSessionError('metadata_bound')
    if allow_identical_terminal:
        if name!='terminal-audit.json':raise NativeSessionError('only_terminal_audit_idempotent')
        try:existing=read_metadata(root,name)
        except FileNotFoundError:pass
        else:
            if existing!=raw:raise NativeSessionError('terminal_audit_conflict')
            fd=os.open(root/name,os.O_RDONLY|os.O_NOFOLLOW)
            try:os.fsync(fd)
            finally:os.close(fd)
            fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
            try:os.fsync(fd)
            finally:os.close(fd)
            if read_metadata(root,name)!=raw:raise NativeSessionError('terminal_audit_changed')
            return hashlib.sha256(raw).hexdigest()
    fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    anchor=os.fstat(fd)
    def guard():
        actual=os.stat(root,follow_symlinks=False)
        return (actual.st_dev,actual.st_ino)==(anchor.st_dev,anchor.st_ino)and stat.S_ISDIR(actual.st_mode)
    try:publish_noreplace(fd,name,raw,guard)
    finally:os.close(fd)
    if (root/name).read_bytes()!=raw:raise NativeSessionError('metadata_readback_unknown')
    return hashlib.sha256(raw).hexdigest()


GUARDIAN_PROGRAM=r'''
import hashlib,json,os,socket,sys,types
payload=json.loads(sys.argv[1])
for name in ('atomic_metadata','engine_client','exec_guardian','guardian_runtime'):
 raw=payload['sources'][name].encode()
 if hashlib.sha256(raw).hexdigest()!=payload['hashes'][name+'.py']:raise ValueError('guardian_source_mismatch')
 if name in sys.modules:raise ValueError('module_collision')
 mod=types.ModuleType(name);sys.modules[name]=mod
 exec(compile(raw,'<pinned-guardian>/'+name+'.py','exec'),mod.__dict__)
channel=socket.socket(fileno=payload['channel_fd']);channel.settimeout(60)
def ready(sha):
 channel.sendall(sha.encode()+b'\n')
 ack=bytearray()
 while len(ack)<4:
  part=channel.recv(4-len(ack))
  if not part:raise ValueError('parent_ack_missing')
  ack.extend(part)
 if ack!=b'ACK\n':raise ValueError('parent_ack_invalid')
 channel.close()
sys.modules['guardian_runtime'].run_guardian(payload['ticket'],payload['fds'],payload['root'],sys.modules['engine_client'].EngineClient(),ready)
'''


class NativeSession:
    """Caller owns actual two host locks and approved admission/night guards.

    Unknown outcomes retain the global active marker. A guardian, once spawned,
    inherits the same OFDs and outlives the parent; never terminate it on timeout.
    The eventual service must use KillMode=process, never control-group.
    """
    def __init__(self, plan, nonce, root, locks, sources, guardian_sources, *,
                 guard, engine=None):
        self.plan,self.psha,self.nonce=copy.deepcopy(plan),plan_sha256(plan),nonce
        self.binding_sha=self.psha;self.backend_id=plan['backend_id'];self.image=plan['application_image']
        self.guardian_hashes=plan['code_sha256']
        if type(nonce)is not str or not re.fullmatch('[0-9a-f]{64}',nonce):raise NativeSessionError('invalid_nonce')
        if not callable(guard)or guard()is not True or locks.held()is not True:
            raise NativeSessionError('admission_lost')
        self.root=Path(root);self.locks,self.guard=locks,guard
        self.sources,self.guardian_sources=sources,guardian_sources
        self.command=make_command(plan,nonce,sources)
        if set(guardian_sources)!={'atomic_metadata','engine_client','exec_guardian','guardian_runtime'}:
            raise NativeSessionError('exact_guardian_sources_required')
        for name,raw in guardian_sources.items():
            if type(raw)is not bytes or len(raw)>65536 or hashlib.sha256(raw).hexdigest()!=self.guardian_hashes.get(name+'.py'):
                raise NativeSessionError('guardian_source_not_bound')
        if engine is None:
            from engine_client import EngineClient
            engine=EngineClient()
        self.engine=engine;self.attempted=False;self.start_attempted=False;self.exec_id=None
        self.process=None;self.stream=None;self.marker_sha=None
        self.registry=SessionRegistry(self.root,self.held)

    def _init_protected(self, binding, binding_sha, nonce, root, locks, sources,
                        guardian_sources, command, backend_id, image, guardian_hashes,
                        guard, engine=None):
        """Shared locked exec lifecycle state; caller owns and validates its binding."""
        self.plan=binding;self.psha=binding_sha;self.binding_sha=binding_sha;self.nonce=nonce
        self.root=Path(root);self.locks,self.guard=locks,guard
        self.backend_id,self.image=backend_id,image;self.guardian_hashes=guardian_hashes
        self.sources,self.guardian_sources=sources,guardian_sources;self.command=command
        if engine is None:
            from engine_client import EngineClient
            engine=EngineClient()
        self.engine=engine;self.attempted=False;self.start_attempted=False;self.exec_id=None
        self.process=None;self.stream=None;self.marker_sha=None
        self.registry=SessionRegistry(self.root,self.held)

    def held(self):return self.locks.held()is True

    def transport_guard(self):
        # New exec creation/start uses the admission cutoff. An already-started
        # session keeps its separate live guard for acknowledgements/draining.
        from database_guard import admission_window
        self._gate()
        return admission_window() is True

    def _gate(self):
        if not self.held()or self.guard()is not True or self._current_binding_sha()!=self.binding_sha:
            raise NativeSessionError('admission_lost')

    def _current_binding_sha(self):return plan_sha256(self.plan)

    def _container(self):
        ins=self.engine.inspect_container(self.backend_id)
        if (ins.get('Id')!=self.backend_id or ins.get('Image')!=self.image
            or ins.get('Name')!='/production-backend-1'or ins.get('State',{}).get('Running')is not True):
            raise NativeSessionError('backend_identity_changed')
        if hasattr(self,'generation')and ins['State']['StartedAt']!=self.generation:
            raise NativeSessionError('backend_generation_changed')
        return ins

    def prepare(self):
        if self.transport_guard() is not True:
            raise NativeSessionError('new_exec_admission_closed')
        if self.attempted:raise NativeSessionError('existing_attempt_no_retry')
        self.attempted=True;self._gate();ins=self._container();self.generation=ins['State']['StartedAt']
        self.marker_sha=self.registry.begin(self.psha,self.nonce,ins['Id'],ins['Image'],self.generation,self.command['command_sha256'])
        self.session_root=self.root/('session-'+self.nonce)
        self.session_root.mkdir(mode=0o700)
        self._gate();self._container()
        argv=self.command['command']
        created=self.engine._request('POST','/containers/'+ins['Id']+'/exec',
            {'Cmd':argv,'AttachStdin':True,'AttachStdout':True,'AttachStderr':True,'Tty':False},201)
        eid=created.get('Id')if type(created)is dict else None
        if type(eid)is not str or not re.fullmatch('[0-9a-f]{64}',eid):
            raise NativeSessionError('exec_create_unknown_do_not_retry')
        self.exec_id=eid
        self.marker_sha=self.registry.created(eid,self.marker_sha)
        observed=self.engine._request('GET','/exec/'+eid+'/json')
        pc=observed.get('ProcessConfig',{})
        if (observed.get('ID')!=eid or observed.get('ContainerID')!=ins['Id']or observed.get('Running')is not False
            or command_sha256_for_argv(pc.get('entrypoint'),pc.get('arguments'))!=self.command['command_sha256']):
            raise NativeSessionError('created_exec_identity_unproven')
        witnesses=[]
        if len(self.locks.fds)!=2 or len(self.locks.paths)!=2:raise NativeSessionError('two_lock_fds_required')
        for path,fd in zip(self.locks.paths,self.locks.fds):
            st=os.fstat(fd);witnesses.append({'path':str(path),'dev':st.st_dev,'ino':st.st_ino})
        self.ticket={'version':1,'plan_sha256':self.psha,'nonce':self.nonce,'exec_id':eid,'container_id':ins['Id'],
            'image':ins['Image'],'container_started_at':self.generation,'command_sha256':self.command['command_sha256'],'lock_witnesses':witnesses}
        self.ticket_sha=publish(self.session_root,'guardian-ticket.json',self.ticket)
        return {'exec_id':eid,'ticket_sha256':self.ticket_sha,'started':False}

    def start(self):
        if not self.exec_id or self.start_attempted:raise NativeSessionError('prepare_once_required')
        if self.transport_guard() is not True:
            raise NativeSessionError('new_exec_admission_closed')
        self.start_attempted=True
        self._gate();self._container()
        parent,child=socket.socketpair();parent.settimeout(60)
        payload={'sources':{n:v.decode()for n,v in self.guardian_sources.items()},'hashes':self.guardian_hashes,
            'ticket':self.ticket,'fds':list(self.locks.fds),'root':str(self.session_root),'channel_fd':child.fileno()}
        try:
            self.process=subprocess.Popen([sys.executable,'-I','-B','-c',GUARDIAN_PROGRAM,canonical(payload).decode()],
                pass_fds=(*self.locks.fds,child.fileno()),stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,start_new_session=True,close_fds=True)
            child.close();raw=bytearray()
            while len(raw)<65:
                part=parent.recv(65-len(raw))
                if not part:raise NativeSessionError('guardian_readiness_unknown')
                raw.extend(part)
            ready_raw=read_metadata(self.session_root,'guardian-ready.json');ready=json.loads(ready_raw)
            if raw!=hashlib.sha256(ready_raw).hexdigest().encode()+b'\n'or canonical(ready)!=ready_raw:
                raise NativeSessionError('guardian_readiness_mismatch')
            pid=self.process.pid
            if (ready['pid']!=pid or ready['ticket_sha256']!=self.ticket_sha
                or ready['starttime']!=Path('/proc/'+str(pid)+'/stat').read_text().rsplit(')',1)[1].split()[19]
                or ready['boot_id']!=Path('/proc/sys/kernel/random/boot_id').read_text().strip()):
                raise NativeSessionError('guardian_process_identity_changed')
            self.marker_sha=self.registry.guardian_ready(pid,ready['starttime'],hashlib.sha256(ready['boot_id'].encode()).hexdigest(),self.ticket_sha,
                hashlib.sha256(ready_raw).hexdigest(),self.marker_sha)
            parent.sendall(b'ACK\n')
            self._gate();self._container()
            self.marker_sha=self.registry.arm(self.marker_sha)
            publish(self.session_root,'start-armed.json',{'ticket_sha256':self.ticket_sha})
            self.stream=ExecStream(self.exec_id,timeout=getattr(self,'stream_timeout',30),
                start_guard=getattr(self,'transport_guard',None));self.stream.start()
            return self.stream
        finally:
            parent.close();child.close()  # Never kill/retry a guardian or exec here.

    def parent_session(self, segment, control_guard, journal_tail):
        if self.stream is None:raise NativeSessionError('attached_stream_required')
        session=ParentSession(self.plan,self.nonce,self.stream,segment,self.guard,control_guard,journal_tail)
        ready=session.read_ready()
        publish(self.session_root,'start-observed.json',{'ticket_sha256':self.ticket_sha,'exec_id':self.exec_id,'child_pid':ready['pid']})
        return session

    def close_terminal(self):
        """No elapsed-time fallback; guardian receipt + actual exact terminal only."""
        self._container()
        witness=self.engine._request('GET','/exec/'+self.exec_id+'/json')
        raw=read_metadata(self.session_root,'guardian-terminal.json');terminal=json.loads(raw)
        if canonical(terminal)!=raw:raise NativeSessionError('noncanonical_terminal')
        sha=hashlib.sha256(raw).hexdigest()
        publish(self.session_root,'terminal-audit.json',{'exec_id':self.exec_id,'guardian_terminal_sha256':sha,'plan_sha256':self.psha},allow_identical_terminal=True)
        return self.registry.close_session(witness,terminal,sha,True,self.marker_sha)

    @staticmethod
    def reconcile_archived_close(plan,nonce,root,locks):
        """Explicit metadata-only recovery, under both locks, with no new exec."""
        if locks.held()is not True:raise NativeSessionError('both_locks_required')
        registry=SessionRegistry(Path(root),locks.held,resume=True)
        try:
            marker,sha=registry.load()
            if (marker['nonce']!=nonce or marker['plan_sha256']!=plan_sha256(plan)
                or marker['container_id']!=plan['backend_id']or marker['image']!=plan['application_image']):
                raise NativeSessionError('reconciliation_plan_mismatch')
            raw=read_metadata(Path(root)/('session-'+nonce),'guardian-terminal.json')
            terminal=json.loads(raw)
            if canonical(terminal)!=raw:raise NativeSessionError('noncanonical_terminal')
            return registry.reconcile_archived_close(terminal,hashlib.sha256(raw).hexdigest(),sha)
        finally:registry.close_registry()
