import ctypes as c
from ctypes import wintypes as w

# Stable Credential Manager identifier shared with earlier installations.
TARGET = "Rockadelic Song Factory/YouTube Data API"
GENERIC = 1
LOCAL_MACHINE = 2
NOT_FOUND = 1168


class Credential(c.Structure):
    _fields_ = [
        ("Flags", w.DWORD), ("Type", w.DWORD), ("TargetName", w.LPWSTR),
        ("Comment", w.LPWSTR), ("LastWritten", w.FILETIME),
        ("CredentialBlobSize", w.DWORD), ("CredentialBlob", c.POINTER(w.BYTE)),
        ("Persist", w.DWORD), ("AttributeCount", w.DWORD), ("Attributes", c.c_void_p),
        ("TargetAlias", w.LPWSTR), ("UserName", w.LPWSTR),
    ]


credential_ptr = c.POINTER(Credential)
api = c.WinDLL("advapi32", use_last_error=True)
api.CredReadW.argtypes = (w.LPCWSTR, w.DWORD, w.DWORD, c.POINTER(credential_ptr))
api.CredWriteW.argtypes = (credential_ptr, w.DWORD)
api.CredDeleteW.argtypes = (w.LPCWSTR, w.DWORD, w.DWORD)
api.CredFree.argtypes = (c.c_void_p,)
api.CredFree.restype = None
api.CredReadW.restype = api.CredWriteW.restype = api.CredDeleteW.restype = w.BOOL


def load_key():
    result = credential_ptr()
    if not api.CredReadW(TARGET, GENERIC, 0, c.byref(result)):
        error = c.get_last_error()
        if error == NOT_FOUND:
            return ""
        raise c.WinError(error)
    try:
        item = result.contents
        return c.string_at(item.CredentialBlob, item.CredentialBlobSize).decode("utf-8")
    finally:
        api.CredFree(result)


def save_key(key):
    if not key:
        if not api.CredDeleteW(TARGET, GENERIC, 0):
            error = c.get_last_error()
            if error != NOT_FOUND:
                raise c.WinError(error)
        return
    encoded = key.encode("utf-8")
    blob = (w.BYTE * len(encoded)).from_buffer_copy(encoded)
    item = Credential(Type=GENERIC, TargetName=TARGET, CredentialBlobSize=len(encoded),
                      CredentialBlob=blob, Persist=LOCAL_MACHINE)
    if not api.CredWriteW(c.byref(item), 0):
        raise c.WinError(c.get_last_error())
