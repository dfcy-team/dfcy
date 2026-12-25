import copy,datetime,importlib.util,json,pathlib
import pytest
BASE=pathlib.Path(__file__).resolve().parents[1]
s=importlib.util.spec_from_file_location('v629_source_compose_gate',BASE/'ci/verify_v629_cumulative_source.py');gate=importlib.util.module_from_spec(s);s.loader.exec_module(gate)
IDENTITY=json.loads((BASE/'ci/v629-cumulative-source-identity.json').read_bytes())
def receipt():
 i=IDENTITY
 return {'status':'PASS','protected_files_sha256':i['preflight_protected_files_sha256'],'source_sha':i['source_sha'],'source_tree':i['source_tree'],'parent_sha':i['parent_sha'],'collector_sha256':i['preflight_collector_sha256'],'runtime_binding':copy.deepcopy(i['runtime_binding']),'runtime_images_match':True,'baseline_runtime_exit':0,'baseline_tables':i['backup']['tables'],'baseline_migration_nodes':i['backup']['migration_nodes'],'baseline_table_names_sha256':i['baseline_table_names_sha256'],'baseline_applied_nodes_sha256':i['baseline_applied_nodes_sha256'],'observed_at':datetime.datetime.now(datetime.timezone.utc).isoformat(),'compose_contract':copy.deepcopy(i['compose_contract_expected'])}
def test_actual_installed_network_contract_required():
 p=receipt();gate.verify_preflight(IDENTITY,p,datetime.datetime.now(datetime.timezone.utc))
 del p['compose_contract']
 with pytest.raises(AssertionError,match='Compose network/service'):gate.verify_preflight(IDENTITY,p,datetime.datetime.now(datetime.timezone.utc))
def test_undefined_historical_network_cannot_be_admitted():
 p=receipt();p['compose_contract']['network_key']='production-internal'
 with pytest.raises(AssertionError,match='Compose network/service'):gate.verify_preflight(IDENTITY,p,datetime.datetime.now(datetime.timezone.utc))
def test_wrong_project_network_or_queue_cannot_be_admitted():
 for key,value in [('project','other'),('network_name','other-net'),('queue','celery')]:
  p=receipt();p['compose_contract'][key]=value
  with pytest.raises(AssertionError,match='Compose network/service'):gate.verify_preflight(IDENTITY,p,datetime.datetime.now(datetime.timezone.utc))
def test_r4_service_uses_actual_existing_network_without_rewriting_old_file():
 import yaml
 old=(BASE/'production-inventory-reports-v629.yml').read_bytes();new=(BASE/'production-inventory-reports-v629-r4.yml').read_bytes()
 assert b'production-internal'in old
 assert yaml.safe_load(new)['services']['celery-inventory-reports']['networks']==['pilot-internal']
 assert IDENTITY['compose_contract_expected']=={'project':'application','network_key':'pilot-internal','network_name':'saas-pilot-network','inventory_service':'celery-inventory-reports','queue':'inventory-reports'}
