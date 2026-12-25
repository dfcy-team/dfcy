import importlib.util,pathlib,json,types,sys
import pytest
PATH=pathlib.Path(__file__).resolve().parents[1]/'ci/v629_locked_backup_gate.py'
spec=importlib.util.spec_from_file_location('gate629',PATH);gate=importlib.util.module_from_spec(spec);spec.loader.exec_module(gate)
BASE={'status':'FROZEN_REVIEWED','candidate_source':'a'*40,'backend_image':'ghcr.io/a/backend@sha256:'+'b'*64,'frontend_image':'ghcr.io/a/frontend@sha256:'+'c'*64,'redis_image':'redis@sha256:'+'f'*64,'migration_sha256':'d'*64,'manifest_sha256':'e'*64}
class Binding:
 def with_name(self,n):return self
 def is_symlink(self):return False
 def stat(self):return types.SimpleNamespace(st_uid=0,st_mode=0o100600)
 def read_bytes(self):return json.dumps(BASE).encode()
@pytest.mark.parametrize('changed',[None,'release-sha','backend-image','frontend-image','redis-image','migration-sha256','manifest-sha256'])
def test_candidate_contract_before_any_runtime_or_backup(monkeypatch,changed):
 monkeypatch.setattr(gate,'P',lambda _:Binding())
 def forbidden(*a,**k):raise RuntimeError('runtime/backup invoked during candidate-only verification')
 monkeypatch.setattr(gate,'verify',forbidden);monkeypatch.setattr(gate,'original_backup',forbidden)
 args=['gate','--check-candidate']
 for flag,key in [('release-sha','candidate_source'),('backend-image','backend_image'),('frontend-image','frontend_image'),('redis-image','redis_image'),('migration-sha256','migration_sha256'),('manifest-sha256','manifest_sha256')]:args+=['--'+flag,BASE[key] if flag!=changed else 'wrong']
 monkeypatch.setattr(sys,'argv',args)
 if changed:
  with pytest.raises(AssertionError):gate.main()
 else:assert gate.main()==0

def test_unreviewed_contract_rejected(monkeypatch):
 monkeypatch.setattr(gate,'P',lambda _:Binding());monkeypatch.setitem(BASE,'status','pending_final_freeze')
 args=['gate','--check-candidate']
 for f,k in [('release-sha','candidate_source'),('backend-image','backend_image'),('frontend-image','frontend_image'),('redis-image','redis_image'),('migration-sha256','migration_sha256'),('manifest-sha256','manifest_sha256')]:args+=['--'+f,BASE[k]]
 monkeypatch.setattr(sys,'argv',args)
 with pytest.raises(AssertionError):gate.main()
