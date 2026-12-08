"""Durable single-active-session replay fence."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import secrets
from atomic_metadata import publish_noreplace

from exec_guardian import command_sha256_for_argv, GuardianError

ACTIVE = "active-session.json"
LIMIT = 16 * 1024
HEX = re.compile(r"^[0-9a-f]{64}$")


class SessionRegistryError(RuntimeError):
    pass


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def is_hex(value):
    return type(value) is str and HEX.fullmatch(value) is not None


class SessionRegistry:
    def __init__(self, root, guard, *, resume=False):
        p = Path(root)
        if not p.is_absolute() or p.resolve(strict=True) != p or not callable(guard) or type(resume) is not bool:
            raise SessionRegistryError("private absolute root and guard required")
        self.path, self.guard, self.poisoned = p, guard, False
        self.fd = os.open(p, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        st = os.fstat(self.fd)
        if not stat.S_ISDIR(st.st_mode) or st.st_mode & 0o077 or st.st_uid != os.geteuid():
            os.close(self.fd)
            raise SessionRegistryError("private root required")
        self.identity = st.st_dev, st.st_ino
        self.expected_sha256 = None
        try:
            raw = self._read()
        except FileNotFoundError:
            if resume:
                self.close_registry(); raise SessionRegistryError("resume requires marker")
            return
        except Exception:
            self.close_registry(); raise
        if not resume:
            self.close_registry(); raise SessionRegistryError("existing marker requires explicit resume")
        try:
            self._decode(raw)
            self._pin()
            fd = os.open(ACTIVE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self.fd)
            try: os.fsync(fd)
            finally: os.close(fd)
            self._pin(); os.fsync(self.fd); self._pin()
            if self._read() != raw: raise OSError("resume readback mismatch")
            self.expected_sha256 = digest(raw)
        except Exception as exc:
            self.poisoned = True; self.close_registry()
            raise SessionRegistryError("resume durability confirmation failed") from exc

    def _pin(self):
        if self.poisoned or self.guard() is not True:
            raise SessionRegistryError("poisoned registry or held guard missing")
        st = os.stat(self.path, follow_symlinks=False)
        if not stat.S_ISDIR(st.st_mode) or (st.st_dev, st.st_ino) != self.identity:
            raise SessionRegistryError("root identity changed")

    def _read(self, name=ACTIVE):
        self._pin()
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self.fd)
        try:
            a = os.fstat(fd)
            if not stat.S_ISREG(a.st_mode) or a.st_nlink != 1 or a.st_size > LIMIT:
                raise SessionRegistryError("unsafe metadata")
            raw = bytearray()
            while len(raw) <= LIMIT:
                b = os.read(fd, min(4096, LIMIT + 1 - len(raw)))
                if not b: break
                raw.extend(b)
            b, c = os.fstat(fd), os.stat(name, dir_fd=self.fd, follow_symlinks=False)
            ident = lambda x: (x.st_dev, x.st_ino, x.st_size, x.st_mtime_ns, x.st_ctime_ns, x.st_nlink)
            if len(raw) > LIMIT or len(raw) != a.st_size or ident(a) != ident(b) or ident(b) != ident(c):
                raise SessionRegistryError("metadata changed during read")
            return bytes(raw)
        finally: os.close(fd)

    def _decode(self, raw):
        v = json.loads(raw.decode("utf-8"))
        if type(v) is not dict or canonical(v) != raw or v.get("version") != 1:
            raise SessionRegistryError("invalid marker")
        return v

    def load(self):
        raw = self._read(); value = self._decode(raw)
        self.expected_sha256 = digest(raw)
        return value, self.expected_sha256

    def _create(self, name, raw):
        def guard():self._pin();return True
        publish_noreplace(self.fd,name,raw,guard)
        if self._read(name) != raw: raise OSError("readback mismatch")

    def begin(self, plan_sha256, nonce, container_id, image, started_at, command_sha256):
        self._pin()
        if self.expected_sha256 is not None: raise SessionRegistryError("active session exists")
        if not all(is_hex(x) for x in (plan_sha256, nonce, command_sha256)):
            raise SessionRegistryError("invalid digest or nonce")
        if not is_hex(container_id) or type(image)is not str or not re.fullmatch(r'sha256:[0-9a-f]{64}',image):
            raise SessionRegistryError('invalid container identity')
        if type(started_at) is not str or not started_at:
            raise SessionRegistryError("invalid container generation")
        if any(type(x) is not str or not x or len(x) > 1024 for x in (container_id, image, started_at)):
            raise SessionRegistryError("invalid container generation")
        value = {"version":1,"plan_sha256":plan_sha256,"nonce":nonce,"container_id":container_id,
                 "image":image,"started_at":started_at,"command_sha256":command_sha256,
                 "phase":"intent","exec_id":None,"guardian":None,"ticket_sha256":None,"ready_sha256":None}
        raw = canonical(value)
        try:
            self._create(ACTIVE, raw)
            self.expected_sha256 = digest(raw)
            return self.expected_sha256
        except Exception as exc:
            self.poisoned = True
            raise SessionRegistryError("begin outcome unknown; poisoned") from exc

    def _cas(self, expected, changes):
        if not is_hex(expected) or expected != self.expected_sha256:
            raise SessionRegistryError("stale predecessor")
        old = self._read(); value = self._decode(old)
        if digest(old) != expected: raise SessionRegistryError("marker changed")
        value.update(changes); raw = canonical(value)
        try:
            self._pin()
            if self._read() != old: raise OSError("predecessor changed")
            tmp = ".session-registry-"+secrets.token_hex(16)+".tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=self.fd)
            try:
                view=memoryview(raw)
                while view:
                    n=os.write(fd,view)
                    if n<=0: raise OSError("short write")
                    view=view[n:]
                self._pin(); os.fsync(fd)
            finally: os.close(fd)
            self._pin()
            if self._read() != old: raise OSError("predecessor changed")
            os.replace(tmp, ACTIVE, src_dir_fd=self.fd, dst_dir_fd=self.fd)
            self._pin(); os.fsync(self.fd); self._pin()
            if self._read() != raw: raise OSError("readback mismatch")
            self.expected_sha256 = digest(raw)
            return self.expected_sha256
        except Exception as exc:
            self.poisoned = True
            raise SessionRegistryError("transition outcome unknown; poisoned") from exc

    def created(self, exec_id, expected_sha256):
        if not is_hex(exec_id): raise SessionRegistryError("exec id must be 64 lowercase hex")
        if self._decode(self._read())["phase"] != "intent": raise SessionRegistryError("transition order")
        return self._cas(expected_sha256, {"phase":"created","exec_id":exec_id})

    def guardian_ready(self, pid, starttime, boot_id, ticket_sha256, ready_sha256, expected_sha256):
        if type(pid) is not int or pid <= 0 or type(starttime) is not str or not starttime.isdigit() or not all(is_hex(x) for x in (boot_id,ticket_sha256,ready_sha256)):
            raise SessionRegistryError("invalid guardian identity")
        m=self._decode(self._read())
        if m["phase"] != "created" or not m["exec_id"]: raise SessionRegistryError("transition order")
        return self._cas(expected_sha256, {"phase":"guardian_ready","guardian":{"pid":pid,"starttime":starttime,"boot_id":boot_id},"ticket_sha256":ticket_sha256,"ready_sha256":ready_sha256})

    def arm(self, expected_sha256):
        m=self._decode(self._read())
        if m["phase"] != "guardian_ready" or not m["guardian"]: raise SessionRegistryError("transition order")
        return self._cas(expected_sha256, {"phase":"armed"})

    def close_session(self, exec_witness, guardian_terminal, guardian_terminal_sha256, durable_audit_ack, expected_sha256):
        m=self._decode(self._read())
        if m["phase"] != "armed": raise SessionRegistryError("only armed session can close")
        if type(exec_witness) is not dict or exec_witness.get("ID") != m["exec_id"] or exec_witness.get("ContainerID") != m["container_id"] or exec_witness.get("Running") is not False or type(exec_witness.get("ExitCode")) is not int:
            raise SessionRegistryError("exact terminal exec witness required")
        code=exec_witness["ExitCode"]
        process=exec_witness.get("ProcessConfig")
        if type(process) is not dict or type(process.get("entrypoint")) is not str or type(process.get("arguments")) is not list:
            raise SessionRegistryError("exact ProcessConfig required")
        try:
            actual_command_sha256=command_sha256_for_argv(process["entrypoint"],process["arguments"])
        except GuardianError as exc:
            raise SessionRegistryError("invalid ProcessConfig") from exc
        if actual_command_sha256 != m["command_sha256"]:
            raise SessionRegistryError("exec command mismatch")
        expected={"ticket_sha256":m["ticket_sha256"],"exec_id":m["exec_id"],"container_id":m["container_id"],"image":m["image"],"container_started_at":m["started_at"],"command_sha256":actual_command_sha256,"exit_code":code}
        if type(guardian_terminal) is not dict or any(guardian_terminal.get(k)!=v for k,v in expected.items()):
            raise SessionRegistryError("guardian terminal mismatch")
        if not is_hex(guardian_terminal_sha256) or digest(canonical(guardian_terminal)) != guardian_terminal_sha256 or durable_audit_ack is not True:
            raise SessionRegistryError("durable guardian receipt required")
        if expected_sha256 != self.expected_sha256 or digest(self._read()) != expected_sha256:
            raise SessionRegistryError("stale active marker")
        old=self._read(); st=os.stat(ACTIVE,dir_fd=self.fd,follow_symlinks=False)
        stable_witness={"ID":m['exec_id'],"ContainerID":m['container_id'],"Running":False,"ExitCode":code,"command_sha256":actual_command_sha256}
        archive=canonical({"version":1,"outcome":"session_terminal","nonce":m["nonce"],"active_sha256":expected_sha256,
                           "exec_witness":stable_witness,
                           "exec_witness_sha256":digest(canonical(stable_witness)),
                           "guardian_terminal_sha256":guardian_terminal_sha256,"durable_audit_ack":True})
        try:
            archive_name="closed-"+m["nonce"]+".json"
            try:existing=self._read(archive_name)
            except FileNotFoundError:self._create(archive_name,archive)
            else:
                if existing!=archive:raise SessionRegistryError('closed archive conflict')
                fd=os.open(archive_name,os.O_RDONLY|os.O_NOFOLLOW,dir_fd=self.fd)
                try:os.fsync(fd)
                finally:os.close(fd)
                self._pin();os.fsync(self.fd);self._pin()
                if self._read(archive_name)!=archive:raise SessionRegistryError('closed archive changed')
            self._pin(); now=os.stat(ACTIVE,dir_fd=self.fd,follow_symlinks=False)
            if (st.st_dev,st.st_ino)!=(now.st_dev,now.st_ino) or self._read()!=old: raise OSError("active identity changed")
            os.unlink(ACTIVE,dir_fd=self.fd); self._pin(); os.fsync(self.fd); self._pin()
            self.expected_sha256=None
            return digest(archive)
        except Exception as exc:
            self.poisoned=True
            raise SessionRegistryError("close outcome unknown; registry poisoned") from exc

    def close(self, exec_witness, guardian_terminal, guardian_terminal_sha256, durable_audit_ack, expected_sha256):
        """Retire the active fence only after exact exec and durable guardian proofs."""
        return self.close_session(exec_witness, guardian_terminal, guardian_terminal_sha256,
                                  durable_audit_ack, expected_sha256)

    def reconcile_archived_close(self, guardian_terminal, terminal_sha256, expected_sha256):
        """Finish a previously proven close after exec GC; never create a proof.

        Requires an already durable exact archive and matching guardian receipt.
        It only retires the old fence; caller must reconcile business checkpoints
        separately before starting any new session.
        """
        old=self._read();m=self._decode(old)
        if m['phase']!='armed'or expected_sha256!=self.expected_sha256 or digest(old)!=expected_sha256:
            raise SessionRegistryError('armed exact predecessor required')
        name='closed-'+m['nonce']+'.json';raw=self._read(name);archive=self._decode(raw)
        stable=archive.get('exec_witness',{})
        code=stable.get('ExitCode')
        expected_stable={'ID':m['exec_id'],'ContainerID':m['container_id'],'Running':False,
                         'ExitCode':code,'command_sha256':m['command_sha256']}
        expected_archive={'version':1,'outcome':'session_terminal','nonce':m['nonce'],
            'active_sha256':expected_sha256,'exec_witness':expected_stable,
            'exec_witness_sha256':digest(canonical(expected_stable)),
            'guardian_terminal_sha256':terminal_sha256,'durable_audit_ack':True}
        expected_terminal={'ticket_sha256':m['ticket_sha256'],'exec_id':m['exec_id'],
            'container_id':m['container_id'],'image':m['image'],'container_started_at':m['started_at'],
            'command_sha256':m['command_sha256'],'exit_code':code}
        if (type(code)is not int or raw!=canonical(expected_archive) or type(guardian_terminal)is not dict
            or any(guardian_terminal.get(k)!=v for k,v in expected_terminal.items())
            or not is_hex(terminal_sha256)or digest(canonical(guardian_terminal))!=terminal_sha256):
            raise SessionRegistryError('existing archive and guardian proof mismatch')
        fd=os.open(name,os.O_RDONLY|os.O_NOFOLLOW,dir_fd=self.fd)
        try:os.fsync(fd)
        finally:os.close(fd)
        self._pin();os.fsync(self.fd);self._pin()
        if self._read(name)!=raw or self._read()!=old:raise SessionRegistryError('reconciliation predecessor drift')
        try:
            os.unlink(ACTIVE,dir_fd=self.fd);self._pin();os.fsync(self.fd);self._pin()
            self.expected_sha256=None
            return digest(raw)
        except Exception as exc:
            self.poisoned=True
            raise SessionRegistryError('archive retirement outcome unknown')from exc

    def close_registry(self):
        if getattr(self, "fd", None) is not None:
            os.close(self.fd); self.fd = None
