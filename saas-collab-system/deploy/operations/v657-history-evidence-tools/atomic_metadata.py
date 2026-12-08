"""Linux atomic no-replace publication of small, fully durable metadata."""
import ctypes
import errno
import os
import re
import secrets
import stat


def publish_noreplace(directory_fd, name, raw, guard, *, max_bytes=16384):
    if (type(name)is not str or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,180}',name)
        or type(max_bytes)is not int or not 0<max_bytes<=1024*1024
        or type(raw)is not bytes or len(raw)>max_bytes or not callable(guard)):
        raise ValueError('invalid_metadata_publication')
    directory=os.fstat(directory_fd)
    if not stat.S_ISDIR(directory.st_mode)or directory.st_mode&0o077 or directory.st_uid!=os.geteuid():
        raise ValueError('private_directory_required')
    libc=ctypes.CDLL(None,use_errno=True)
    rename=getattr(libc,'renameat2',None)
    if rename is None:raise OSError('atomic_no_replace_unavailable')
    rename.argtypes=(ctypes.c_int,ctypes.c_char_p,ctypes.c_int,ctypes.c_char_p,ctypes.c_uint)
    rename.restype=ctypes.c_int
    temporary='.metadata-'+secrets.token_hex(16)+'.tmp'
    if guard()is not True:raise ValueError('publication_guard_lost')
    fd=os.open(temporary,os.O_RDWR|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=directory_fd)
    renamed=False
    try:
        view=memoryview(raw)
        while view:
            n=os.write(fd,view)
            if n<=0:raise OSError('short_metadata_write')
            view=view[n:]
        os.fsync(fd)
        if guard()is not True:raise ValueError('publication_guard_lost')
        if rename(directory_fd,temporary.encode(),directory_fd,name.encode(),1)!=0:
            number=ctypes.get_errno()
            if number==errno.EEXIST:raise FileExistsError(number,'metadata_already_exists',name)
            raise OSError(number,'atomic_metadata_rename_failed')
        renamed=True;os.fsync(directory_fd)
        if guard()is not True:raise ValueError('publication_guard_lost')
        pinned=os.fstat(fd);current=os.stat(name,dir_fd=directory_fd,follow_symlinks=False)
        if (pinned.st_dev,pinned.st_ino,pinned.st_size,pinned.st_nlink)!=(current.st_dev,current.st_ino,len(raw),1):
            raise OSError('published_metadata_identity_changed')
        os.lseek(fd,0,os.SEEK_SET)
        if os.read(fd,max_bytes+1)!=raw:raise OSError('metadata_readback_failed')
    finally:
        os.close(fd)
        if not renamed and guard()is True:
            try:os.unlink(temporary,dir_fd=directory_fd)
            except FileNotFoundError:pass
