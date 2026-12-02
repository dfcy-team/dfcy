import ast,unittest,types,sys
from decimal import Decimal
from pathlib import Path
p=Path(__file__).parent
node=next(n for n in ast.parse((p.parent/'apps/supply_chain/logistics.py').read_text(encoding='utf-8')).body if isinstance(n,ast.FunctionDef) and n.name=='_cancellable_batch')
class Q:
 def __init__(self,rows):self.rows=rows
 def exists(self):return bool(self.rows)
 def filter(self,**kw):return Q([r for r in self.rows if all((getattr(r,k[:-8],None) is None)==v if k.endswith('__isnull') else getattr(r,k,None)==v for k,v in kw.items())])
 def exclude(self,**kw):return Q([r for r in self.rows if not all((getattr(r,k[:-8],None) is None)==v if k.endswith('__isnull') else getattr(r,k,None)==v for k,v in kw.items())])
 def select_related(self,*a):return self
 def __iter__(self):return iter(self.rows)
class Tests(unittest.TestCase):
 def setUp(self):
  self.obj=types.SimpleNamespace(status='active',stage='arrived_warehouse',pk=1,_meta=types.SimpleNamespace(related_objects=[]))
  self.rows=[types.SimpleNamespace(batch=self.obj,status='cancelled',stock_receipt_ref='',confirmed_at=None,_meta=types.SimpleNamespace(related_objects=[]))]
  self.fees=[];self.stock=[]
  models={'FeeRecord':types.SimpleNamespace(objects=Q(self.fees)),'InternalStockReceipt':types.SimpleNamespace(objects=Q(self.stock)),'InboundNotificationOutbox':types.SimpleNamespace(objects=Q([]))}
  sys.modules['django.apps']=types.SimpleNamespace(apps=types.SimpleNamespace(get_model=lambda app,n:models[n]))
  ns={'ValidationError':ValueError,'Decimal':Decimal,'InboundOrder':types.SimpleNamespace(objects=Q(self.rows)),'_editable_members':lambda o:None}
  exec(compile(ast.Module(body=[node],type_ignores=[]),'candidate','exec'),ns);self.fn=ns['_cancellable_batch']
 def test_safe(self):self.fn(self.obj)
 def test_draft(self):
  self.rows[0].status='draft'
  with self.assertRaises(ValueError):self.fn(self.obj)
 def test_posted(self):
  self.rows[0].stock_receipt_ref='posted'
  with self.assertRaises(ValueError):self.fn(self.obj)
 def test_fee(self):
  self.fees.append(types.SimpleNamespace(batch=self.obj,current_revision=types.SimpleNamespace(amount=Decimal('51800'),item_breakdown=[])))
  with self.assertRaises(ValueError):self.fn(self.obj)
 def test_zero_revision(self):
  self.fees.append(types.SimpleNamespace(batch=self.obj,current_revision=types.SimpleNamespace(amount=Decimal('0'),item_breakdown=[])));self.fn(self.obj)
 def test_cancelled(self):
  self.obj.status='cancelled'
  with self.assertRaises(ValueError):self.fn(self.obj)
 def test_unmarked(self):self.rows.clear();self.obj.stage='unmarked';self.fn(self.obj)
 def test_unknown_dependency(self):
  m=type('FutureLedger',(),{'objects':Q([types.SimpleNamespace(batch_id=1)])})
  self.obj._meta.related_objects=[types.SimpleNamespace(related_model=m,field=types.SimpleNamespace(attname='batch_id'))]
  with self.assertRaises(ValueError):self.fn(self.obj)
if __name__ == "__main__": unittest.main()
