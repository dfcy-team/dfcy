import importlib.util,pathlib,sys,types,decimal,os
import pytest
P=pathlib.Path(__file__).resolve().parents[1]/'ci/v629_data_verify.py';spec=importlib.util.spec_from_file_location('readonly629',P);m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
class Cursor:
 def __init__(self,connection):self.connection=connection
 def __enter__(self):return self
 def __exit__(self,*args):pass
 def execute(self,sql,*args):
  self.connection.sql.append(sql)
  if self.connection.reject_readonly and sql=='SET SESSION TRANSACTION READ ONLY':raise RuntimeError('read-only mode unavailable')
 def fetchall(self):return []
 def fetchone(self):
  if self.connection.sql[-1]=='SELECT DATABASE()':return ('production_fixture',)
  return ('utf8mb4','utf8mb4_0900_ai_ci')
class Native:
 def __init__(self,reject=False):self.sql=[];self.reject_readonly=reject;self.rolled_back=False
 def cursor(self,*args):return Cursor(self)
 def rollback(self):self.rolled_back=True
class Configured:
 def __init__(self,native):self.connection=native;self.connected=False
 def ensure_connection(self):self.connected=True

def configure(monkeypatch,reject=False):
 monkeypatch.setenv('DJANGO_SETTINGS_MODULE',os.environ.get('DJANGO_SETTINGS_MODULE','config.settings.dev'))
 native=Native(reject);configured=Configured(native);mysql=types.ModuleType('MySQLdb');cursors=types.ModuleType('MySQLdb.cursors');cursors.SSCursor=object();mysql.cursors=cursors;db=types.ModuleType('django.db');db.connection=configured
 monkeypatch.setitem(sys.modules,'MySQLdb',mysql);monkeypatch.setitem(sys.modules,'MySQLdb.cursors',cursors);monkeypatch.setitem(sys.modules,'django.db',db);return native,configured

def test_configured_connection_is_session_readonly_before_metadata_queries(monkeypatch):
 native,configured=configure(monkeypatch);m.snapshot();assert configured.connected and native.rolled_back
 assert native.sql[0]=='SET SESSION TRANSACTION READ ONLY'
 assert all(s.startswith('SELECT ')or s in ['SET SESSION TRANSACTION READ ONLY','START TRANSACTION WITH CONSISTENT SNAPSHOT']for s in native.sql)

def test_readonly_failure_aborts_before_any_metadata_or_data_read(monkeypatch):
 native,configured=configure(monkeypatch,True)
 with pytest.raises(RuntimeError):m.snapshot()
 assert native.sql==['SET SESSION TRANSACTION READ ONLY']

def test_hash_normalization_preserves_decimal_precision_and_binary_types():
 assert m.norm(decimal.Decimal('1.20'))=='1.20' and m.norm(b'\x00x')=={'bytes':'AHg='}
 assert m.digest([decimal.Decimal('1.20')])!=m.digest([decimal.Decimal('1.2')])

@pytest.mark.parametrize('database_name',['rehearsal','saas_collab_production'])
def test_foreign_keys_match_actual_database_without_rehearsal_assumption(database_name):
 row=['new_table','fk_ref','existing_table',database_name,'NO ACTION','NO ACTION']
 m.verify_foreign_key_rules([row],'new_table','fk_ref','existing_table',database_name)
 for index,value in [(3,'another_database'),(4,'CASCADE'),(5,'SET NULL')]:
  bad=list(row);bad[index]=value
  with pytest.raises(AssertionError):m.verify_foreign_key_rules([bad],'new_table','fk_ref','existing_table',database_name)

def test_snapshot_binds_actual_database_identity(monkeypatch):
 native,configured=configure(monkeypatch);result=m.snapshot();assert result['database_name']=='production_fixture'
 assert native.sql.index('SELECT DATABASE()')>native.sql.index('SET SESSION TRANSACTION READ ONLY')
