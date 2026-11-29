"""Clean-process defaults: cloud stays complete-batch, legacy dev stays explicit."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


@pytest.mark.parametrize('module,default',[
    ('config.settings.base',False),('config.settings.dev',False),
    ('config.settings.prod',True),('cloud_prod_settings',True),
    ('config.settings.demo_sync_service',True),('config.settings.local_live',False),
])
@pytest.mark.parametrize('override',[None,'0','1'])
def test_inventory_default_and_explicit_override_without_environment_or_network_leak(tmp_path,module,default,override):
    backend=Path(__file__).resolve().parents[1]
    # Actual cloud wrapper AST is a prod star-import and unrelated explicit
    # settings. This synthetic wrapper models inheritance, not private values.
    (tmp_path/'cloud_prod_settings.py').write_text('from config.settings.prod import *\nWAREHOUSE_BUSINESS_WRITE_ENABLED=False\n',encoding='utf-8')
    env={key:os.environ[key] for key in ('SYSTEMROOT','WINDIR','PATH','TEMP','TMP') if key in os.environ}
    env.update({
        'DJANGO_SECRET_KEY':'cloud583-synthetic-settings-only',
        'DJANGO_ALLOWED_HOSTS':'localhost',
        'DB_ENGINE':'django.db.backends.mysql','DB_NAME':'saas_collab_sync_synthetic',
        'DB_USER':'synthetic','DB_PASSWORD':'synthetic-only','DB_HOST':'127.0.0.1','DB_PORT':'3306',
        'LOCAL_LIVE_DATABASE_NAME':'saas_collab_sync_synthetic',
        'PYTHONDONTWRITEBYTECODE':'1',
    })
    if override is not None:env['INVENTORY_COMPLETE_BATCH_READS_ENABLED']=override
    code=f'''
import sys,socket,json,importlib
sys.path[:0]=[{str(tmp_path)!r},{str(backend)!r}]
def reject_network(*a,**kw):raise AssertionError('SETTINGS_IMPORT_MUST_NOT_CONNECT')
socket.socket.connect=reject_network
socket.socket.connect_ex=reject_network
socket.create_connection=reject_network
import dotenv
dotenv.load_dotenv=lambda *a,**kw:False
settings=importlib.import_module({module!r})
assert type(settings.INVENTORY_COMPLETE_BATCH_READS_ENABLED) is bool
print(json.dumps({{'complete_batch_reads':settings.INVENTORY_COMPLETE_BATCH_READS_ENABLED}}))
'''
    result=subprocess.run([sys.executable,'-I','-B','-c',code],cwd=tmp_path,env=env,
                          capture_output=True,text=True,timeout=20)
    assert result.returncode==0,result.stderr
    expected=default if override is None else override=='1'
    assert json.loads(result.stdout)=={'complete_batch_reads':expected}
