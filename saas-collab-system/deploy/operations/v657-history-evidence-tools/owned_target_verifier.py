"""One-shot, read-only native target baseline verification for a frozen plan."""
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import time

from baseline_bootstrap import ORDER
from owned_target_baseline_session import OwnedTargetBaselineSession, TARGET_LOCK_PATHS
from baseline_proof import verify as verify_execution
from atomic_metadata import publish_noreplace
from exec_guardian import command_sha256_for_argv

HEX = re.compile(r'^[0-9a-f]{64}$')
GUARDIAN = ('atomic_metadata', 'engine_client', 'exec_guardian', 'guardian_runtime')
REGISTRY = '/opt/saas-collab/production/.replenishment-owned-migration-v1/target-verification'


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def digest(value):
    return hashlib.sha256(value).hexdigest()


def _private_dir(path):
    p = Path(path)
    if not p.is_absolute() or p.resolve(strict=True) != p:
        raise ValueError('unsafe_target_registry')
    s = os.stat(p, follow_symlinks=False)
    if not stat.S_ISDIR(s.st_mode) or s.st_mode & 0o077 or s.st_uid != os.geteuid():
        raise ValueError('private_target_registry_required')
    return p


class OwnedTargetVerifier:
    """Callable HostRuntime independent_verify(entry, nonce) implementation.

    Caller owns two real host locks and supplies a guard that rechecks admission,
    resource headroom, and both locks throughout the native lifecycle.
    """
    def __init__(self, plan, capture_manifest, sources, locks, engine, *, guard, expected_compatibility, schema_source, contract_source):
        from controller import validate_plan, plan_sha256
        validate_plan(plan)
        if type(capture_manifest) is not dict:
            raise ValueError('capture_manifest_required')
        required = {'format','inventory_sha256','backend','code_sha256','application_files','allow_cancelled','registry_root','execution_contract','compatibility_sha256','lock_paths'}
        if set(capture_manifest) != required or capture_manifest['format'] != 'replenishment-owned-target-host.v1':
            raise ValueError('capture_manifest_shape')
        b = capture_manifest['backend']
        if (b.get('id') != plan['backend_id'] or b.get('image') != plan['application_image']
            or capture_manifest['inventory_sha256'] != plan['inventory_sha256']
            or capture_manifest['registry_root'] != REGISTRY or capture_manifest['lock_paths'] != list(TARGET_LOCK_PATHS)
            or capture_manifest['allow_cancelled'] is not False):
            raise ValueError('capture_manifest_plan_binding')
        if type(sources) is not dict or type(capture_manifest['code_sha256']) is not dict:
            raise ValueError('exact_source_map_required')
        hashes = capture_manifest['code_sha256']
        needed = {n + '.py' for n in (*ORDER, *GUARDIAN)}
        if set(hashes) != needed or set(sources) != needed:
            raise ValueError('exact_baseline_source_map_required')
        for name, raw in sources.items():
            if (type(raw) is not bytes or len(raw) > 65536 or digest(raw) != hashes[name]
                    or plan['code_sha256'].get(name) != hashes[name]):
                raise ValueError('source_bytes_hash_mismatch')
        app = capture_manifest['application_files']
        if type(app) is not dict or len(app) != 8:
            raise ValueError('application_file_map_required')
        if not callable(guard) or not callable(getattr(locks, 'held', None)) or tuple(getattr(locks, 'paths', ())) != TARGET_LOCK_PATHS or engine is None:
            raise ValueError('original_write_locks_guard_engine_required')
        from owned_target_proof import validate_target_manifest
        validate_target_manifest(capture_manifest)
        from compatibility_contract import compare_contract
        if compare_contract(expected_compatibility,expected_compatibility).get('status')!='compatible' or expected_compatibility['digest']!=capture_manifest['compatibility_sha256']:
            raise ValueError('compatibility_manifest_binding_mismatch')
        from owned_worker_contract import validate_spec
        validate_spec(capture_manifest['execution_contract'])
        self.expected_compatibility=copy.deepcopy(expected_compatibility); self.schema_source=schema_source; self.contract_source=contract_source
        self.plan = copy.deepcopy(plan)
        self.plan_sha256 = plan_sha256(plan)
        self.manifest = copy.deepcopy(capture_manifest)
        self.sources = dict(sources)
        self.locks, self.engine, self.guard = locks, engine, guard
        self.root = _private_dir(Path(REGISTRY))
        self.used = set()

    def __call__(self, entry, nonce):
        from controller import _valid_proof
        if entry not in self.plan['jobs'] or type(nonce) is not str or not HEX.fullmatch(nonce):
            raise ValueError('plan_entry_or_nonce_invalid')
        if nonce in self.used:
            raise ValueError('target_attempt_already_used')
        self.used.add(nonce)
        if not self.guard() is True or self.locks.held() is not True:
            raise ValueError('target_admission_lost')
        source = {'scope': copy.deepcopy(entry['scope']), 'rows': entry['scope']['rows'],
                  'primary_keys_sha256': entry['primary_keys_sha256'],
                  'immutable_sha256': entry['immutable_sha256'],
                  'semantic_sha256': entry['semantic_sha256']}
        child = {n + '.py': self.sources[n + '.py'] for n in ORDER}
        guardian = {n: self.sources[n + '.py'] for n in GUARDIAN}
        session = OwnedTargetBaselineSession(entry['scope'], entry['source_status'], self.manifest['inventory_sha256'],
            nonce, self.root, self.locks, child, self.manifest['code_sha256'], guardian,
            backend_id=self.manifest['backend']['id'], image=self.manifest['backend']['image'],
            guard=self.guard, expected_generation=self.manifest['backend']['generation'],
            capture_manifest_sha256=digest(canonical(self.manifest)),
            application_files=self.manifest['application_files'], engine=self.engine, allow_cancelled=False, owned_spec=self.manifest['execution_contract'], expected_compatibility=self.expected_compatibility, schema_source=self.schema_source, contract_source=self.contract_source)
        failure = self.root / 'failure.json'
        pending = self.root / 'pending-job.json'
        if failure.exists() or pending.exists():
            session.registry.close_registry()
            raise ValueError('target_prior_attempt_requires_reconciliation')
        result = None
        try:
            session.prepare(); session.start(); result = session.read_result()
            raw = canonical(result)
            d = os.open(session.session_root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try: publish_noreplace(d, 'baseline-result.json', raw, self.guard)
            finally: os.close(d)
            deadline = time.monotonic() + 120
            while time.monotonic() < deadline:
                w = self.engine._request('GET', '/exec/' + session.exec_id + '/json')
                if w.get('ID') != session.exec_id or w.get('ContainerID') != self.manifest['backend']['id']:
                    raise ValueError('target_exec_identity_mismatch')
                if w.get('Running') is False and type(w.get('ExitCode')) is int:
                    if w['ExitCode'] != 0: raise ValueError('target_exec_nonzero_exit')
                    try: terminal_sha = session.close_terminal(); break
                    except FileNotFoundError: pass
                time.sleep(1)
            else: raise ValueError('target_terminal_unavailable')
            actual = result['baseline']
            if actual != source:
                domains = [name for name in ('scope', 'rows', 'primary_keys_sha256',
                           'immutable_sha256', 'semantic_sha256') if actual.get(name) != source.get(name)]
                classification = ('business_columns_changed_since_source_snapshot'
                                  if domains == ['immutable_sha256'] else 'scoped_state_changed')
                mismatch = {'format': 'replenishment-target-verification.v1', 'plan_sha256': self.plan_sha256,
                    'job_id': entry['scope']['job_id'], 'nonce': nonce, 'status': 'mismatch',
                    'read_only': True, 'verification_database_changed': False, 'restore_verified': False,
                    'mismatch_domains': domains, 'classification': classification,
                    'data_loss_inferred': False,
                    'source_baseline': source, 'target_baseline': actual,
                    'execution_sha256': session.psha, 'request_sha256': session.request['request_sha256'],
                    'terminal_receipt_sha256': terminal_sha}
                fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                try: publish_noreplace(fd, 'target-' + entry['scope']['job_id'] + '-' + nonce + '.json', canonical(mismatch), self.guard)
                finally: os.close(fd)
                raise ValueError('target_baseline_mismatch')
            record = {'format': 'replenishment-source-baseline-receipt.v1', 'baseline': actual, 'capture_manifest_sha256': digest(canonical(self.manifest)),
                'command_sha256': session.command['command_sha256'], 'envelope': session.envelope,
                'exec_id': session.exec_id, 'execution_sha256': session.psha, 'inventory_sha256': self.manifest['inventory_sha256'],
                'nonce': nonce, 'read_only': True, 'request_sha256': session.request['request_sha256'],
                'restore_verified': False, 'source_status': entry['source_status'],
                'terminal_receipt_sha256': terminal_sha, 'migration_started': False}
            from owned_target_proof import verify_target
            if verify_target(self.root, self.manifest, entry, record, verify_execution, lambda root, nonce: __import__('baseline_proof')._read(Path(root)/ ('session-'+nonce), 'guardian-ticket.json')[1]) is not True:
                raise ValueError('target_retained_lineage_unverified')
            proof = {'plan_sha256': self.plan_sha256, 'job_id': entry['scope']['job_id'],
                'status': 'verified', 'source_rows': source['rows'], 'target_rows': actual['rows'],
                'schema_diff_count': 0, 'constraint_violations': 0, 'mismatched_chunks': 0,
                'primary_keys_sha256': actual['primary_keys_sha256'], 'immutable_sha256': actual['immutable_sha256'],
                'semantic_sha256': actual['semantic_sha256'], 'read_only': True}
            if not _valid_proof(proof, self.plan, entry): raise ValueError('target_proof_rejected')
            receipt = {'format': 'replenishment-target-verification.v1', 'plan_sha256': self.plan_sha256,
                'job_id': entry['scope']['job_id'], 'nonce': nonce, 'read_only': True,
                'verification_database_changed': False, 'restore_verified': False,
                'source_baseline': source, 'target_baseline': actual, 'proof': proof,
                'execution_sha256': session.psha, 'request_sha256': session.request['request_sha256'],
                'terminal_receipt_sha256': terminal_sha}
            fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try: publish_noreplace(fd, 'target-' + entry['scope']['job_id'] + '-' + nonce + '.json', canonical(receipt), self.guard)
            finally: os.close(fd)
            return proof
        except BaseException as error:
            # The native registry's pending marker and guardian remain authoritative.
            try:
                diagnostic_guard = self.guard() is True
            except Exception:
                diagnostic_guard = False
            if diagnostic_guard:
                try:
                    fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                    try:
                        publish_noreplace(fd, 'failure.json', canonical({
                            'format': 'replenishment-target-failure.v1',
                            'plan_sha256': self.plan_sha256,
                            'job_id': entry['scope']['job_id'], 'nonce': nonce,
                            'exec_id': session.exec_id,
                            'error_type': type(error).__name__,
                            'automatic_retry': False, 'read_only': True}), self.guard)
                    finally:
                        os.close(fd)
                except (OSError, ValueError):
                    pass  # Preserve the primary failure and native/controller fences.
            raise
        finally:
            try:
                if getattr(session,'stream',None)is not None:session.stream.close()
            finally:
                session.registry.close_registry()
