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
 def fetchone(self):return ('utf8mb4','utf8mb4_0900_ai_ci')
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
