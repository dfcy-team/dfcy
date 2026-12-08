"""Inherited flock descriptor guardian. Observation only; never starts or controls work."""
import hashlib
import json
import os
import stat


class GuardianError(ValueError):
    pass


MAX_PROCESS_CONFIG_BYTES = 1024 * 1024  # MAX_PAYLOAD + 512 KiB command allowance


def command_sha256_for_argv(entrypoint, arguments):
    """Hash the Docker ExecInspect ProcessConfig (string entrypoint, string argv)."""
    if (type(entrypoint) is not str or not entrypoint or type(arguments) is not list or
        len(arguments) > 256 or "\x00" in entrypoint or
        any(type(arg) is not str or "\x00" in arg for arg in arguments)):
        raise GuardianError('invalid_process_config_argv')
    raw = json.dumps({'entrypoint': entrypoint, 'arguments': arguments}, sort_keys=True,
                     separators=(',', ':'), ensure_ascii=False).encode('utf-8')
    if len(raw) > MAX_PROCESS_CONFIG_BYTES:
        raise GuardianError('process_config_argv_too_large')
    return hashlib.sha256(raw).hexdigest()


def _ticket(value):
    keys = {'version', 'plan_sha256', 'nonce', 'exec_id', 'container_id', 'image', 'command_sha256',
            'container_started_at', 'lock_witnesses'}
    if type(value) is not dict or set(value) != keys or type(value['version']) is not int or value['version'] != 1:
        raise GuardianError('invalid_ticket_fields')
    for k in ('plan_sha256', 'nonce', 'exec_id', 'command_sha256'):
        if type(value[k]) is not str or len(value[k]) != 64 or any(c not in '0123456789abcdef' for c in value[k]):
            raise GuardianError('invalid_ticket_' + k)
    if (type(value['container_id']) is not str or len(value['container_id']) != 64 or
        any(c not in '0123456789abcdef' for c in value['container_id']) or
        type(value['container_started_at']) is not str or not value['container_started_at']):
        raise GuardianError('invalid_ticket_container')
    image = value['image']
    if type(image) is not str or not image.startswith('sha256:') or len(image) != 71 or any(c not in '0123456789abcdef' for c in image[7:]):
        raise GuardianError('invalid_ticket_image')
    ws = value['lock_witnesses']
    if type(ws) is not list or len(ws) != 2:
        raise GuardianError('invalid_ticket_witnesses')
    paths=[]; identities=[]
    for w in ws:
        if (type(w) is not dict or set(w) != {'path','dev','ino'} or type(w['path']) is not str or
            not os.path.isabs(w['path']) or type(w['dev']) is not int or w['dev'] < 0 or
            type(w['ino']) is not int or w['ino'] <= 0):
            raise GuardianError('invalid_ticket_witness')
        paths.append(w['path']); identities.append((w['dev'],w['ino']))
    if paths[0] == paths[1] or identities[0] == identities[1]:
        raise GuardianError('duplicate_ticket_witness')
    return json.loads(json.dumps(value, sort_keys=True, separators=(',', ':')))


class ExecGuardian:
    """One bounded observation at a time; held descriptors are released only after ACK."""
    def __init__(self, ticket, fds, *, inspect_exec, inspect_container, read_armed, persist_terminal):
        self.ticket = _ticket(ticket)
        if type(fds) not in (list, tuple) or len(fds) != 2 or fds[0] == fds[1] or any(type(fd) is not int or fd < 0 for fd in fds):
            raise GuardianError('exactly_two_distinct_fds_required')
        if not all(callable(x) for x in (inspect_exec, inspect_container, read_armed, persist_terminal)):
            raise GuardianError('callbacks_required')
        self.fds = []
        try:
            for fd in fds:
                self.fds.append(os.dup(fd))
            for witness, fd in zip(self.ticket['lock_witnesses'], self.fds):
                pinned = os.fstat(fd)
                current = os.stat(witness['path'], follow_symlinks=False)
                if (not stat.S_ISREG(pinned.st_mode) or pinned.st_nlink != 1 or
                    not stat.S_ISREG(current.st_mode) or current.st_nlink != 1 or
                    (pinned.st_dev, pinned.st_ino) != (witness['dev'], witness['ino']) or
                    (current.st_dev, current.st_ino) != (witness['dev'], witness['ino'])):
                    raise GuardianError('fd_witness_mismatch')
        except BaseException:
            for fd in self.fds:
                os.close(fd)
            self.fds = []
            raise
        self.inspect_exec, self.inspect_container = inspect_exec, inspect_container
        self.read_armed, self.persist_terminal = read_armed, persist_terminal
        self.digest = hashlib.sha256(json.dumps(self.ticket, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        self.terminal = None
        self.released = False

    def _release(self):
        for fd in self.fds:
            os.close(fd)
        self.fds = []
        self.released = True

    def step(self):
        """Observe once. Any ambiguity/API failure retains locks; no elapsed-time release."""
        if self.released:
            return {'status': 'released', 'terminal': self.terminal}
        if self.terminal is not None:
            return {'status': 'terminal_persist_failed', 'terminal': self.terminal}
        try:
            armed = self.read_armed()
            if type(armed) is not dict or set(armed) != {'ticket_sha256'} or armed['ticket_sha256'] != self.digest:
                return {'status': 'unarmed_or_unknown'}
            ex = self.inspect_exec(self.ticket['exec_id'])
            co = self.inspect_container(self.ticket['container_id'])
            if type(ex) is not dict or type(co) is not dict:
                return {'status': 'unknown'}
            if ex.get('ID') != self.ticket['exec_id'] or ex.get('ContainerID') != self.ticket['container_id']:
                return {'status': 'wrong_exec'}
            running = ex.get('Running')
            code = ex.get('ExitCode')
            if type(running) is not bool or running or type(code) is not int:
                return {'status': 'unknown'}
            process = ex.get('ProcessConfig')
            if type(process) is not dict or type(process.get('entrypoint')) is not str or type(process.get('arguments')) is not list:
                return {'status': 'unknown'}
            if command_sha256_for_argv(process['entrypoint'], process['arguments']) != self.ticket['command_sha256']:
                return {'status': 'wrong_command'}
            state = co.get('State')
            if (co.get('Id') != self.ticket['container_id'] or co.get('Image') != self.ticket['image'] or
                type(state) is not dict or state.get('StartedAt') != self.ticket['container_started_at']):
                return {'status': 'wrong_container_generation'}
            terminal = {'ticket_sha256': self.digest, 'exec_id': self.ticket['exec_id'],
                        'container_id': self.ticket['container_id'], 'image': self.ticket['image'],
                        'container_started_at': self.ticket['container_started_at'],
                        'command_sha256': self.ticket['command_sha256'], 'exit_code': code}
            self.terminal = terminal
            ack = self.persist_terminal(terminal)
            if type(ack) is not str or len(ack) != 64 or any(c not in '0123456789abcdef' for c in ack):
                return {'status': 'terminal_persist_failed'}
            self._release()
            return {'status': 'released', 'terminal': terminal}
        except Exception:
            return {'status': 'unknown'}
