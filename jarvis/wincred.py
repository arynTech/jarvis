"""Secretos en el Administrador de credenciales de Windows (el «Llavero» de Windows), con ctypes.

Credenciales genéricas a nombre del usuario: solo él las lee, y no quedan en ningún archivo de Jarvis.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes

_GENERIC = 1  # CRED_TYPE_GENERIC
_LOCAL_MACHINE = 2  # CRED_PERSIST_LOCAL_MACHINE: sigue ahí tras reiniciar, solo en este PC


class _Credential(ctypes.Structure):
    _fields_ = [
        ("Flags", wintypes.DWORD), ("Type", wintypes.DWORD), ("TargetName", wintypes.LPWSTR),
        ("Comment", wintypes.LPWSTR), ("LastWritten", wintypes.FILETIME),
        ("CredentialBlobSize", wintypes.DWORD), ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
        ("Persist", wintypes.DWORD), ("AttributeCount", wintypes.DWORD), ("Attributes", ctypes.c_void_p),
        ("TargetAlias", wintypes.LPWSTR), ("UserName", wintypes.LPWSTR),
    ]


_advapi = ctypes.WinDLL("advapi32", use_last_error=True)
_advapi.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                              ctypes.POINTER(ctypes.POINTER(_Credential))]
_advapi.CredReadW.restype = wintypes.BOOL
_advapi.CredWriteW.argtypes = [ctypes.POINTER(_Credential), wintypes.DWORD]
_advapi.CredWriteW.restype = wintypes.BOOL
_advapi.CredFree.argtypes = [ctypes.c_void_p]


def read(service: str) -> str:
    """El secreto guardado como `service` ("" si no está)."""
    ptr = ctypes.POINTER(_Credential)()
    if not _advapi.CredReadW(service, _GENERIC, 0, ctypes.byref(ptr)):
        return ""
    try:
        cred = ptr.contents
        return ctypes.string_at(cred.CredentialBlob, cred.CredentialBlobSize).decode("utf-8").strip()
    finally:
        _advapi.CredFree(ptr)


def write(service: str, secret: str) -> bool:
    """Guarda (o sustituye) el secreto `service`. True si Windows lo ha aceptado."""
    blob = secret.encode("utf-8")
    buf = (ctypes.c_ubyte * len(blob)).from_buffer_copy(blob)
    cred = _Credential(Type=_GENERIC, TargetName=service, CredentialBlobSize=len(blob),
                       CredentialBlob=ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte)),
                       Persist=_LOCAL_MACHINE, UserName="jarvis")
    return bool(_advapi.CredWriteW(ctypes.byref(cred), 0))
