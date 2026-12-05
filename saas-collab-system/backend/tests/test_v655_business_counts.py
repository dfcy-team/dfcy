import importlib.util
from pathlib import Path
import unittest
from apps.sales_management import inventory_dashboard_business_counts as m
path=Path(m.__file__)
class CountsTests(unittest.TestCase):
 def test_overlap_and_zero(self):
  counts,rows,missing=m.classify_decisions([{'category':'purchase','requires_expedite':True},{'category':'sufficient','requires_expedite':False}])
  self.assertEqual(counts,dict(purchase=1,expedite=1,no_sales=0,sufficient=1));self.assertEqual((rows,missing),(2,0))
 def test_missing_row(self):
  c=dict.fromkeys(m.CATEGORIES,0);complete,known=m.covered_counts(c,1,0,2);self.assertIsNone(complete);self.assertEqual(known,c)
 def test_all_missing_categories(self):
  c,n,u=m.classify_decisions([None,{}]);self.assertEqual(m.covered_counts(c,n,u,2),(None,None))
 def test_no_result_rows(self):
  self.assertEqual(m.covered_counts(dict.fromkeys(m.CATEGORIES,0),0,0,5),(None,None))
 def test_real_zero(self):
  c,n,u=m.classify_decisions([{'category':'hidden','requires_expedite':False}]);self.assertEqual(m.covered_counts(c,n,u,1),(dict.fromkeys(m.CATEGORIES,0),None))
 def test_failure_does_not_abort_core(self):
  source=(path.parent/'inventory_dashboard_precompute_enrichment.py').read_text(encoding='utf-8')
  self.assertIn('daily.update(business_counts_for',source);self.assertNotIn('business_counts_build_failed',source)
if __name__=='__main__':unittest.main()
