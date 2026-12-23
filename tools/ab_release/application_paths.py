"""Application source classification only; never grants deployment authorization."""
import re

def classify(path):
    if not isinstance(path,str) or len(path)>512 or not path.startswith('saas-collab-system/'):
        raise ValueError('application root')
    name=path.split('/',1)[1]
    if any(not re.fullmatch('[A-Za-z0-9_][A-Za-z0-9_.-]*',part) for part in name.split('/')):
        raise ValueError('unsafe path')
    if re.fullmatch(r'(?:backend/tests/.+\.py|backend/apps/[a-z][a-z0-9_]*/(?:tests/.+|tests|test_\w+)\.py|frontend/tests/.+\.(?:js|ts|mjs)|docs/.+\.md)',name):
        return 'evidence'
    if re.fullmatch(r'backend/apps/[a-z][a-z0-9_]*/(?:[a-zA-Z0-9_]+/)*[a-zA-Z0-9_]+\.(?:py|json)',name) and '/migrations/' not in name:
        return 'backend'
    if re.fullmatch(r'frontend/src/(?:views|components|api|utils|stores|composables)/.+\.(?:js|ts|mjs|vue|css)',name):
        return 'frontend'
    raise ValueError('non-application change needs separate adapter')
