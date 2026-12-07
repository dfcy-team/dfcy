import pathlib,sys,types,unittest
from unittest.mock import patch
if sys.platform=="win32":sys.modules.setdefault("fcntl",types.SimpleNamespace())
p=pathlib.Path(__file__).parents[1]/'ci/v656_runtime.py'
import importlib.util
sp=importlib.util.spec_from_file_location('v656_runtime_registry_test',p)
m=importlib.util.module_from_spec(sp);sp.loader.exec_module(m)

class RegistryIdentityTests(unittest.TestCase):
 def test_valid_actor_must_be_frozen_and_bound(self):
  self.assertEqual(m.validate_registry_identity({'registry_user':'release-bot'},{'registry_user':'release-bot'}),'release-bot')

 def test_missing_invalid_or_mismatched_user_rejected_before_docker(self):
  cases=[({}, {'registry_user':'release-bot'}),
         ({'registry_user':'bad user'}, {'registry_user':'bad user'}),
         ({'registry_user':'release-bot'}, {'registry_user':'other'})]
  for manifest,binding in cases:
   with self.subTest(manifest=manifest,binding=binding),patch.object(m,'run') as docker:
    with self.assertRaises(ValueError):m.validate_registry_identity(manifest,binding)
    docker.assert_not_called()

if __name__=='__main__':unittest.main()
