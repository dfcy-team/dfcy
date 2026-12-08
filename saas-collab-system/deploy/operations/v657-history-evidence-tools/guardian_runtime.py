"""Native guardian loop; only inspect Engine state and persist small metadata."""
import hashlib
import json
import os
from pathlib import Path
import stat
import time

from exec_guardian import ExecGuardian, command_sha256_for_argv
from atomic_metadata import publish_noreplace


class GuardianRuntimeError(RuntimeError):
    pass


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


class PrivateMetadata:
    """Fixed small filenames in a pinned, already-created private operation root."""
    def __init__(self, root):
        p = Path(root)
        if not p.is_absolute() or p.resolve(strict=True) != p:
            raise GuardianRuntimeError('private_root_required')
        self.path = p
        self.fd = os.open(p, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        s = os.fstat(self.fd)
        if s.st_mode & 0o077 or s.st_uid != os.geteuid():
            os.close(self.fd)
            raise GuardianRuntimeError('private_root_permissions')
        self.identity = (s.st_dev, s.st_ino)

    def pin(self):
        s = os.stat(self.path, follow_symlinks=False)
        if not stat.S_ISDIR(s.st_mode) or (s.st_dev, s.st_ino) != self.identity:
            raise GuardianRuntimeError('private_root_changed')

    def _read_record(self, name):
        self.pin()
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self.fd)
        except FileNotFoundError:
            return None
        try:
            before = os.fstat(fd)
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size > 4096:
                raise GuardianRuntimeError('unsafe_arm_record')
            raw = os.read(fd, 4097)
            after = os.fstat(fd)
            current = os.stat(name, dir_fd=self.fd, follow_symlinks=False)
            identity = lambda s: (s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns,s.st_nlink)
            if len(raw) != before.st_size or identity(before) != identity(after) or identity(after) != identity(current):
                raise GuardianRuntimeError('arm_record_changed')
            value = json.loads(raw)
            if canonical(value) != raw:
                raise GuardianRuntimeError('noncanonical_arm_record')
            return value
        finally:
            os.close(fd)

    def read_armed(self):
        return self._read_record('start-armed.json')

    def read_started(self):
        return self._read_record('start-observed.json')

    def start_authorization(self, ticket, engine=None):
        observed=self.read_started()
        if observed is None and engine is not None:
            # Actual Docker proof: completed exec retains a positive assigned PID;
            # freshly created exec has PID0/ExitCode=null. Never infer from time.
            ex=engine._request('GET','/exec/'+ticket['exec_id']+'/json')
            co=engine.inspect_container(ticket['container_id'])
            pc=ex.get('ProcessConfig',{})
            if (ex.get('ID')==ticket['exec_id']and ex.get('ContainerID')==ticket['container_id']
                and ex.get('Running')is False and type(ex.get('Pid'))is int and ex['Pid']>0
                and type(ex.get('ExitCode'))is int and co.get('Id')==ticket['container_id']
                and co.get('Image')==ticket['image']and co.get('State',{}).get('StartedAt')==ticket['container_started_at']
                and command_sha256_for_argv(pc.get('entrypoint'),pc.get('arguments'))==ticket['command_sha256']):
                return self.read_armed()
            return None
        if (type(observed)is not dict or set(observed)!={'ticket_sha256','exec_id','child_pid'}
            or observed['ticket_sha256']!=hashlib.sha256(canonical(ticket)).hexdigest()
            or observed['exec_id']!=ticket['exec_id']or type(observed['child_pid'])is not int
            or observed['child_pid']<=0):
            return None
        return self.read_armed()

    def publish(self, name, value):
        if name not in ('guardian-ready.json','guardian-terminal.json'):
            raise GuardianRuntimeError('metadata_name_forbidden')
        self.pin()
        raw = canonical(value)
        if len(raw) > 8192:
            raise GuardianRuntimeError('metadata_too_large')
        def guard():self.pin();return True
        publish_noreplace(self.fd,name,raw,guard)
        self.pin()
        check = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self.fd)
        try:
            st = os.fstat(check)
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                raise GuardianRuntimeError('unsafe_metadata_readback')
            observed = os.read(check, 8193)
            path_st = os.stat(name, dir_fd=self.fd, follow_symlinks=False)
            if (not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or observed != raw or
                    (st.st_dev,st.st_ino,st.st_size) != (path_st.st_dev,path_st.st_ino,path_st.st_size)):
                raise GuardianRuntimeError('metadata_readback_unknown')
        finally:
            os.close(check)
        return hashlib.sha256(raw).hexdigest()


def run_guardian(ticket, inherited_fds, root, engine, ready_ack, *, poll=time.sleep):
    """Own inherited descriptors; retain locks on all unknown outcomes, without retrying work.

    Parent must pin this code, create the exact exec first, persist its ticket, and
    await ready_ack after fsync before arming/start. KillMode=process is required.
    This helper does not create/start/kill execs and never proves business success.
    """
    metadata = PrivateMetadata(root)
    guardian = ExecGuardian(ticket, inherited_fds,
        inspect_exec=lambda eid: engine._request('GET', '/exec/' + eid + '/json'),
        inspect_container=engine.inspect_container, read_armed=lambda:metadata.start_authorization(ticket,engine),
        persist_terminal=lambda terminal: metadata.publish('guardian-terminal.json', terminal))
    # ExecGuardian now owns duplicate OFDs. Do not leave originals holding locks
    # after guardian terminal release, and never issue LOCK_UN on shared OFDs.
    for fd in inherited_fds:
        os.close(fd)
    ready = {'ticket_sha256':guardian.digest,'pid':os.getpid(),
        'starttime':Path('/proc/self/stat').read_text().rsplit(')',1)[1].split()[19],
        'boot_id':Path('/proc/sys/kernel/random/boot_id').read_text().strip()}
    try:
        sha = metadata.publish('guardian-ready.json', ready)
        ready_ack(sha)  # A visible file alone is not the parent's durability ACK.
    except Exception:
        # A failed readiness channel cannot justify releasing inherited locks.
        pass
    while True:
        result = guardian.step()
        if result['status'] == 'released':
            os.close(metadata.fd)
            return result
        poll(5)

