"""Add exact compatibility checks to the existing read-only child program."""
import base64,hashlib,json
from compatibility_contract import compare_contract

def make_program(base_program,schema_source,contract_source,expected):
    if compare_contract(expected,expected)['status']!='compatible':raise ValueError('expected_contract_invalid')
    if type(base_program)is not str:raise ValueError('program_required')
    for source in (schema_source,contract_source):
        if type(source)is not bytes or not 0<len(source)<=65536:raise ValueError('helper_source_bound')
    first=' with transaction.atomic():\n'
    before="  phase='capture';ops="
    after="  if guard.held()is not True or reader.alive()is not True:raise ValueError('baseline_owner_lost')"
    if any(base_program.count(marker)!=1 for marker in(first,before,after)):raise ValueError('original_program_shape_changed')
    blocks=[]
    for name,raw in(('_owned_schema',schema_source),('_owned_compatibility',contract_source)):
        encoded=base64.b64encode(raw).decode();pin=hashlib.sha256(raw).hexdigest()
        blocks.append(" _raw=base64.b64decode("+repr(encoded)+",validate=True)\n"
            " if hashlib.sha256(_raw).hexdigest()!="+repr(pin)+":raise ValueError('compatibility_helper_changed')\n"
            " "+name+"=types.ModuleType("+repr(name)+")\n"
            " exec(compile(_raw,"+repr(name)+",'exec'),"+name+".__dict__)\n")
    setup=''.join(blocks)+" _expected_compatibility=json.loads("+repr(json.dumps(expected,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False))+")\n"
    setup+=""" def _compatibility_guard():
  return guard.held()is True and reader.alive()is True and window()is True and time.monotonic()<deadline
 def _check_compatibility():
  schema=_owned_schema.collect_schema(connection,_compatibility_guard)
  hashes={}
  for relative in _expected_compatibility['code_sha256']:
   p=pathlib.Path('/app')/relative
   if p.resolve(strict=True)!=p or p.stat().st_size>1048576:raise ValueError('compatibility_source_path')
   hashes[relative]=hashlib.sha256(p.read_bytes()).hexdigest()
  from django.conf import settings
  aliases={k:getattr(settings,k,None)for k in _expected_compatibility['aliases']}
  actual=_owned_compatibility.make_contract(schema,hashes,aliases)
  if _owned_compatibility.compare_contract(_expected_compatibility,actual)['status']!='compatible':raise ValueError('program_or_schema_incompatible')
"""
    program=base_program.replace(first,setup+first)
    program=program.replace(before,"  _check_compatibility()\n"+before)
    program=program.replace(after,"  _check_compatibility()\n"+after)
    compile(program,'owned-baseline-child','exec')
    return program
