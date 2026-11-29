"""Authenticated historical fixture, outside the production migration graph."""
import atexit
from functools import lru_cache
from hashlib import sha256
from pathlib import Path,PurePosixPath
from tempfile import TemporaryDirectory
from zipfile import ZipFile

ZIP_SHA='f85b61c908cd48b35ba9a687e493236c1dfca9601d1665629b7d32544094ea08'
TREE_SHA='e6f22f9b7e5e839ecfff0cd1b3843a6b1d179713a681ea52e2b380decf71f7cb'

@lru_cache(maxsize=1)
def frozen_backend_root():
    archive=Path(__file__).parent/'fixtures/v583_frozen_migrations.zip'
    assert sha256(archive.read_bytes()).hexdigest()==ZIP_SHA
    with ZipFile(archive) as z:
        files={}
        for name in z.namelist():
            parts=PurePosixPath(name).parts
            if not (len(parts)==5 and parts[:2]==('backend','apps') and parts[3]=='migrations' and parts[-1].endswith('.py')):
                continue
            assert '..' not in parts and parts[-1].endswith('.py')
            relative='/'.join(parts[1:])
            assert relative not in files
            files[relative]=z.read(name)
    assert len(files)==571
    digest=sha256()
    for name,data in sorted(files.items()):
        digest.update(name.encode());digest.update(data.replace(b'\r\n',b'\n'))
    assert digest.hexdigest()==TREE_SHA
    temporary=TemporaryDirectory(prefix='cloud583-historical-fixture-')
    atexit.register(temporary.cleanup)
    root=Path(temporary.name)
    for name,data in files.items():
        path=root/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(data)
    return root
