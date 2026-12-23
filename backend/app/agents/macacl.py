"""The folders the backend and the Operator's user share, on macOS. It has no POSIX default ACLs, but its own
ACLs can be inherited: whatever is made inside gets the same two entries, for the backend's user and for the
folder's group (the Operator's), whatever the umask or the mode of the one who makes it."""

import ctypes
import os
from pathlib import Path

_EXTENDED = 0x100  # ACL_TYPE_EXTENDED
# Neither `delete` (of the shared folder itself) nor a change of its ACL or owner.
_RIGHTS = ("read,write,execute,append,delete_child,readattr,writeattr,readextattr,writeextattr,readsecurity")


def text(uid: int, gid: int) -> str:
    """The ACL as acl_from_text(3) reads it: the empty fields are the UUID and the name, found from the id."""
    flags = "allow,file_inherit,directory_inherit"
    return f"!#acl 1\nuser:::{uid}:{flags}:{_RIGHTS}\ngroup:::{gid}:{flags}:{_RIGHTS}\n"


def _libc() -> ctypes.CDLL:
    libc = ctypes.CDLL(None, use_errno=True)
    libc.acl_from_text.restype = libc.acl_get_link_np.restype = ctypes.c_void_p
    libc.acl_from_text.argtypes = [ctypes.c_char_p]
    libc.acl_get_link_np.argtypes = [ctypes.c_char_p, ctypes.c_int]
    libc.acl_set_fd_np.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_int]
    libc.acl_free.argtypes = [ctypes.c_void_p]
    return libc


def _failed(what: str) -> OSError:
    code = ctypes.get_errno()
    return OSError(code, f"{what}: {os.strerror(code)}")


def share(fd: int) -> None:
    """Sets the ACL on the open folder `fd`, so no link can lead it elsewhere. Raises OSError."""
    libc = _libc()
    acl = libc.acl_from_text(text(os.getuid(), os.fstat(fd).st_gid).encode())
    if not acl:
        raise _failed("acl_from_text")
    try:
        if libc.acl_set_fd_np(fd, acl, _EXTENDED):
            raise _failed("acl_set_fd_np")
    finally:
        libc.acl_free(acl)


def has_acl(folder: Path) -> bool:
    libc = _libc()
    acl = libc.acl_get_link_np(os.fsencode(folder), _EXTENDED)
    if acl:
        libc.acl_free(acl)
    return bool(acl)
