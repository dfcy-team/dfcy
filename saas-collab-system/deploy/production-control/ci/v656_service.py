"""Durable single-use systemd launcher for official V656 deploy/rollback requests."""
import hashlib
import base64
import json
import os
import pathlib
import re
import selectors
import stat
import subprocess
import tempfile
import time

P = pathlib.Path
BINDING = P("/opt/saas-collab/release-control/unified/ci-control/v656/runtime-binding.json")
MAX_STDOUT = 64 * 1024 * 1024
MAX_STDERR = 16 * 1024 * 1024
CLIENT_DEADLINE = 6600
UNIT = re.compile(r"saas-v656-official-[1-9][0-9]{0,19}-(deploy|rollback)\.service\Z")
SHA40 = re.compile(r"[0-9a-f]{40}\Z")
SHA64 = re.compile(r"[0-9a-f]{64}\Z")


def _safe_file(path, expected_sha):
    path = P(path)
    if not path.is_absolute() or path.resolve() != path:
        raise ValueError("runtime program path alias")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o022:
            raise ValueError("runtime program ownership/mode")
        digest = hashlib.sha256()
        while chunk := os.read(fd, 1024 * 1024):
            digest.update(chunk)
        if digest.hexdigest() != expected_sha:
            raise ValueError("runtime program digest")
    finally:
        os.close(fd)
    return path


def validate_binding(c, action, binding_path, binding_sha, token_bytes):
    if action not in ("deploy", "rollback"):
        raise ValueError("only deploy/rollback use durable services")
    if P(binding_path) != BINDING or not SHA64.fullmatch(binding_sha or ""):
        raise ValueError("fixed binding path and digest required")
    if type(c.get("official_run")) is not int or c["official_run"] <= 0 or c.get("attempt") != 1:
        raise ValueError("official run identity")
    if not SHA40.fullmatch(c.get("control_sha", "")) or not SHA64.fullmatch(c.get("manifest_sha256", "")):
        raise ValueError("control/manifest identity")
    if action == "deploy" and (not isinstance(token_bytes, bytes) or not 0 < len(token_bytes) <= 16384 or any(x in token_bytes for x in (b"\0", b"\n", b"\r"))):
        raise ValueError("bounded deploy token stdin required")
    if action == "rollback" and token_bytes not in (None, b""):
        raise ValueError("rollback does not accept registry token")
    program = c.get("runtime_program")
    expected = c.get("files", {}).get(program)
    if not program or not SHA64.fullmatch(expected or ""):
        raise ValueError("pinned runtime program missing")
    _safe_file(program, expected)
    return P(program)


def _systemctl_show(unit):
    props = ["LoadState", "ActiveState", "SubState", "InvocationID", "ExecMainCode", "ExecMainStatus", "Result", "MainPID"]
    result = subprocess.run(["systemctl", "show", unit, *("--property=" + p for p in props)],
                            check=False, capture_output=True, timeout=15)
    values = {}
    for line in result.stdout.decode("utf-8", "strict").splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            values[k] = v
    if result.returncode == 0:
        return values
    if result.returncode == 4 and values.get("LoadState") == "not-found":
        return values
    raise RuntimeError("systemd unit inspection failed")


class _UnitReference:
    """Keep a transient unit pinned in systemd until final receipt inspection."""
    def __init__(self, unit):
        import dbus
        self.bus = dbus.SystemBus()
        try:
            obj = self.bus.get_object("org.freedesktop.systemd1", "/org/freedesktop/systemd1")
            self.manager = dbus.Interface(obj, "org.freedesktop.systemd1.Manager")
            self.manager.RefUnit(unit)
            self.unit = unit
            self.closed = False
        except BaseException:
            self.bus.close()
            raise

    def close(self):
        if not self.closed:
            try:
                self.manager.UnrefUnit(self.unit)
            finally:
                self.bus.close()
                self.closed = True


def _send_token_bounded(token, write_chunk, wait_writable, timeout=60):
    deadline = time.monotonic() + timeout
    offset = 0
    while offset < len(token):
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not wait_writable(remaining):
            return False
        try:
            written = write_chunk(token[offset:])
        except BlockingIOError:
            continue
        if not isinstance(written, int) or written <= 0:
            return False
        offset += written
    return True


def _client(argv, token_bytes, unit, observe, timeout=CLIENT_DEADLINE):
    """Run only the systemd-run client; timeout kills this client, never the unit."""
    with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
        proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=stdout, stderr=stderr, close_fds=True)
        held = None
        invocation = ""
        def observe_and_retain():
            nonlocal held, invocation
            observed = observe(unit)
            current_id = observed.get("InvocationID", "")
            if current_id:
                if invocation and invocation != current_id:
                    raise RuntimeError("systemd invocation changed")
                invocation = current_id
                if held is None and observed.get("LoadState") == "loaded":
                    held = _UnitReference(unit)
            return observed
        try:
            if token_bytes:
                fd = proc.stdin.fileno()
                os.set_blocking(fd, False)
                with selectors.DefaultSelector() as writable:
                    writable.register(fd, selectors.EVENT_WRITE)
                    def wait_writable(remaining):
                        observe_and_retain()
                        return bool(writable.select(min(remaining, 0.5)))
                    sent = _send_token_bounded(token_bytes, lambda chunk: os.write(fd, chunk), wait_writable, 60)
                    if not sent:
                        return {"state": "unknown", "invocation_id": invocation, "_unit_ref": held}
            proc.stdin.close()
            deadline = time.monotonic() + timeout
            while proc.poll() is None:
                observe_and_retain()
                if os.fstat(stdout.fileno()).st_size > MAX_STDOUT or os.fstat(stderr.fileno()).st_size > MAX_STDERR:
                    proc.kill()
                    proc.wait()
                    return {"state": "unknown", "invocation_id": invocation, "_unit_ref": held}
                if time.monotonic() >= deadline:
                    proc.kill()
                    proc.wait()
                    return {"state": "unknown", "invocation_id": invocation, "_unit_ref": held}
                time.sleep(1)
            observe_and_retain()
            if os.fstat(stdout.fileno()).st_size > MAX_STDOUT or os.fstat(stderr.fileno()).st_size > MAX_STDERR:
                return {"state": "unknown", "invocation_id": invocation, "_unit_ref": held}
            stdout.seek(0)
            output = stdout.read(MAX_STDOUT + 1)
            try:
                stderr.seek(0)
                error_output = stderr.read(MAX_STDERR + 1)
            except OSError:
                error_output = None  # Missing diagnostics are not an empty stream.
            return {"state": "complete", "exit_code": proc.returncode, "invocation_id": invocation, "stdout": output, "stderr": error_output, "_unit_ref": held}
        except BaseException as exc:
            if held is not None:
                return {"state": "unknown", "invocation_id": invocation, "_unit_ref": held,
                        "error_type": type(exc).__name__}
            raise
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()


def _private_root(c):
    root = P(c["operation_root"])
    info = root.stat(follow_symlinks=False)
    if root.resolve() != root or not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError("private operation root")
    return root


def _receipt(root, action):
    path = root / ("runtime-switch-receipt.json" if action == "deploy" else "rollback-receipt.json")
    import importlib.util
    helper = P(__file__).with_name("v656_state.py")
    spec = importlib.util.spec_from_file_location("v656_state", helper)
    state = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(state)
    value = json.loads(state.private_read(path))
    return value


def _write_private(path, value):
    import importlib.util
    spec = importlib.util.spec_from_file_location("v656_state", P(__file__).with_name("v656_state.py"))
    state = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(state)
    state.write(path, json.dumps(value, sort_keys=True, separators=(",", ":")).encode(), exclusive=True)


def _stderr_diagnostics(error_output, token_bytes=None):
    if not isinstance(error_output, bytes) or len(error_output) > MAX_STDERR:
        raise RuntimeError("client diagnostic bound")
    sanitized = error_output.replace(token_bytes, b"[REDACTED_REGISTRY_TOKEN]") if token_bytes else error_output
    return {"stderr_sha256": hashlib.sha256(error_output).hexdigest(),
            "stderr_bytes": len(error_output),
            "stderr_redacted": sanitized != error_output,
            "stderr_tail_b64": base64.b64encode(sanitized[-256 * 1024:]).decode("ascii")}


def execute(c, action, binding_path, binding_sha, token_bytes=None, *, runner=None, systemctl=None, timeout=CLIENT_DEADLINE):
    """Launch exactly once and return only a fully bound durable runtime receipt."""
    program_sha = c.get("files", {}).get(c.get("runtime_program"))
    program = validate_binding(c, action, binding_path, binding_sha, token_bytes)
    root = _private_root(c)
    unit = f"saas-v656-official-{c['official_run']}-{action}.service"
    if not UNIT.fullmatch(unit):
        raise ValueError("unit identity")
    systemctl = systemctl or _systemctl_show
    current = systemctl(unit)
    if current.get("LoadState") != "not-found":
        raise RuntimeError("official unit already exists or state is unknown; no retry")
    intent_path = root / f"official-{action}-launch-request.json"
    record = {"status": "LAUNCH_REQUESTED", "unit": unit, "action": action,
              "official_run_id": c["official_run"], "attempt": 1,
              "source_sha": c["source"], "control_sha": c["control_sha"],
              "manifest_sha256": c["manifest_sha256"], "binding_sha256": binding_sha,
              "runtime_program_sha256": program_sha}
    _write_private(intent_path, record)
    argv = ["systemd-run", "--unit=" + unit, "--service-type=exec", "--property=UMask=0077",
            "--property=RuntimeMaxSec=7200", "--property=TimeoutStopSec=infinity", "--property=KillMode=process",
            "--property=SendSIGKILL=no", "--property=OOMScoreAdjust=-500", "--pipe", "--wait",
            "/usr/bin/python3", "-I", "-B", str(program), action, "--binding", str(BINDING),
            "--binding-sha256", binding_sha]
    if action == "deploy":
        argv.append("--registry-token-stdin")
    if runner is None:
        runner = _client
    try:
        outcome = runner(argv, token_bytes, unit, systemctl, timeout=timeout)
    except BaseException as exc:
        outcome = {"state": "unknown", "error_type": type(exc).__name__}
    unit_ref = outcome.pop("_unit_ref", None)
    try:
        observed = systemctl(unit)
        invocation = outcome.get("invocation_id") or observed.get("InvocationID", "")
        original_invocation = outcome.get("invocation_id", "")
        terminal = {"status": "CLIENT_EXIT_OBSERVED" if outcome.get("state") == "complete" else "CLIENT_OUTCOME_UNKNOWN",
                    "unit": unit, "invocation_id": invocation, "client_exit_code": outcome.get("exit_code"),
                    "load_state": observed.get("LoadState"), "active_state": observed.get("ActiveState"),
                    "sub_state": observed.get("SubState"), "exec_main_code": observed.get("ExecMainCode"),
                    "exec_main_status": observed.get("ExecMainStatus"), "result": observed.get("Result"),
                    "main_pid": observed.get("MainPID"), "official_run_id": c["official_run"],
                    "source_sha": c["source"], "control_sha": c["control_sha"],
                    "manifest_sha256": c["manifest_sha256"], "binding_sha256": binding_sha}
        _write_private(root / f"official-{action}-terminal-observation.json", terminal)
        if outcome.get("state") == "complete":
            try:
                diagnostic = {"official_run_id": c["official_run"], "action": action,
                              "control_sha": c["control_sha"], "manifest_sha256": c["manifest_sha256"],
                              "binding_sha256": binding_sha, "unit": unit, "invocation_id": invocation,
                              **_stderr_diagnostics(outcome.get("stderr", b""), token_bytes)}
                _write_private(root / f"official-{action}-client-diagnostics.json", diagnostic)
            except Exception:
                # Optional private diagnostics cannot override the authoritative
                # terminal state and exact runtime receipt, on success or failure.
                pass
        if outcome.get("state") != "complete" or outcome.get("exit_code") != 0 or not invocation:
            raise RuntimeError("official systemd operation failed or remains unknown; no retry")
        if original_invocation and observed.get("InvocationID") != original_invocation:
            raise RuntimeError("systemd invocation identity changed; no retry")
        if (observed.get("LoadState") != "loaded" or observed.get("ActiveState") != "inactive"
                or observed.get("ExecMainCode") not in ("1", 1) or observed.get("ExecMainStatus") not in ("0", 0)
                or observed.get("Result") != "success" or observed.get("MainPID") not in ("0", 0)):
            raise RuntimeError("official unit terminal state not verified; no retry")
        receipt = _receipt(root, action)
        expected_status = "RUNTIME_SWITCHED_PENDING_DATA_UI_LEDGER" if action == "deploy" else "PARENT_APPLICATION_RESTORED_NO_REVERSE_MIGRATION"
        for key, value in (("status", expected_status), ("official_run", c["official_run"]), ("source", c["source"]),
                           ("control_sha", c["control_sha"]), ("manifest_sha256", c["manifest_sha256"])):
            if receipt.get(key) != value:
                raise RuntimeError("durable runtime receipt identity mismatch; no retry")
        receipt["systemd_unit"] = unit
        receipt["systemd_invocation_id"] = invocation
        return receipt
    finally:
        if unit_ref is not None:
            unit_ref.close()
