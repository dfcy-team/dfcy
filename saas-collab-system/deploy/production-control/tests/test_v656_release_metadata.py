import hashlib,importlib.util,json,pathlib,tempfile,unittest
p=pathlib.Path(__file__).parents[1]/'ci/prepare_v656_release_notes.py';spec=importlib.util.spec_from_file_location('v656_metadata',p);m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
class MetadataTests(unittest.TestCase):
 def setup_case(self,root):
  raw=p.with_name('v656-release-notes.json').read_bytes();old=(json.dumps(json.loads(raw)[1:],ensure_ascii=False,indent=2)+'\n').encode();self.assertEqual(m.sha(old),m.BASE_SHA)
  r=pathlib.Path(root);data=r/m.DATA;data.parent.mkdir(parents=True);data.write_bytes(old);(r/m.PUBLIC).parent.mkdir(parents=True)
  def git(*a):
   if a==('rev-parse','HEAD'):return m.SOURCE.encode()
   if a[0]=='show':return old
   if a[0]=='ls-tree':return b''
   if a==('diff','--name-only'):return b''if data.read_bytes()==old else m.DATA.encode()
   raise AssertionError(a)
  return raw,git,r
 def test_metadata_only_preserves86historical_entries_and_static_bytes(self):
  with tempfile.TemporaryDirectory()as d:
   raw,g,r=self.setup_case(d);out=m.apply_metadata(r,raw,g,artifact=True)
   self.assertEqual(out['historical_entries_preserved'],86)
   self.assertEqual((r/m.DATA).read_bytes(),raw);self.assertEqual((r/m.PUBLIC).read_bytes(),raw);self.assertEqual((r/'v656-release-notes.json').read_bytes(),raw)
 def test_same_metadata_is_idempotent(self):
  with tempfile.TemporaryDirectory()as d:
   raw,g,r=self.setup_case(d);m.apply_metadata(r,raw,g);self.assertEqual(m.apply_metadata(r,raw,g)['frontend_release_version'],'2.44.656')
 def test_unreviewed_metadata_bytes_refused(self):
  with tempfile.TemporaryDirectory()as d:
   raw,g,r=self.setup_case(d)
   with self.assertRaisesRegex(ValueError,'metadata bytes'):m.apply_metadata(r,raw+b' ',g)
 def test_foreign_static_file_not_overwritten(self):
  with tempfile.TemporaryDirectory()as d:
   raw,g,r=self.setup_case(d);f=r/m.PUBLIC;f.write_bytes(b'foreign')
   with self.assertRaisesRegex(ValueError,'foreign static'):m.apply_metadata(r,raw,g)
   self.assertEqual(f.read_bytes(),b'foreign')
 def test_other_tracked_changes_refused(self):
  with tempfile.TemporaryDirectory()as d:
   raw,g,r=self.setup_case(d)
   with self.assertRaisesRegex(ValueError,'working-tree'):m.apply_metadata(r,raw,lambda *a:b'other.py'if a==('diff','--name-only')else g(*a))
 def test_wrong_application_checkout_refused(self):
  with tempfile.TemporaryDirectory()as d:
   raw,g,r=self.setup_case(d)
   with self.assertRaisesRegex(ValueError,'checkout'):m.apply_metadata(r,raw,lambda *a:b'wrong'if a==('rev-parse','HEAD')else g(*a))
if __name__=='__main__':unittest.main()
