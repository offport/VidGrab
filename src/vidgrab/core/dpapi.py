"""Protect small secrets at rest with Windows DPAPI (CryptProtectData), user scope: only this Windows account on
this PC can read them back. No key to manage, nothing to install. Used for the serve sign-in store and the
self-signed certificate's private key. Elsewhere (tests on another OS) the bytes pass through unchanged, marked so.
"""
from __future__ import annotations

import base64
import ctypes
import json
import sys

_DESC = "VidGrab"
_FLAG_UI_FORBIDDEN = 0x01


def available() -> bool:
    return sys.platform == "win32"


if sys.platform == "win32":
    from ctypes import wintypes

    class _BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    _crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _crypt32.CryptProtectData.argtypes = [ctypes.POINTER(_BLOB), wintypes.LPCWSTR, ctypes.POINTER(_BLOB),
                                          ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_BLOB)]
    _crypt32.CryptProtectData.restype = wintypes.BOOL
    _crypt32.CryptUnprotectData.argtypes = [ctypes.POINTER(_BLOB), ctypes.POINTER(wintypes.LPWSTR),
                                            ctypes.POINTER(_BLOB), ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
                                            ctypes.POINTER(_BLOB)]
    _crypt32.CryptUnprotectData.restype = wintypes.BOOL
    _kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    _kernel32.LocalFree.restype = ctypes.c_void_p

    def _blob(data: bytes) -> _BLOB:
        buf = ctypes.create_string_buffer(data, len(data)) if data else ctypes.create_string_buffer(1)
        b = _BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        b._keep = buf  # the buffer must outlive the call
        return b

    def _dpapi_protect(data: bytes) -> bytes:
        out = _BLOB()
        if not _crypt32.CryptProtectData(ctypes.byref(_blob(data)), _DESC, None, None, None, _FLAG_UI_FORBIDDEN,
                                         ctypes.byref(out)):
            raise OSError(f"CryptProtectData failed (error {ctypes.get_last_error()})")
        try:
            return ctypes.string_at(out.pbData, out.cbData)
        finally:
            _kernel32.LocalFree(out.pbData)

    def _dpapi_unprotect(blob: bytes) -> bytes:
        out = _BLOB()
        if not _crypt32.CryptUnprotectData(ctypes.byref(_blob(blob)), None, None, None, None, _FLAG_UI_FORBIDDEN,
                                           ctypes.byref(out)):
            raise OSError(f"CryptUnprotectData failed (error {ctypes.get_last_error()}): the data was protected by "
                          "another Windows account or PC, or is damaged")
        try:
            return ctypes.string_at(out.pbData, out.cbData)
        finally:
            _kernel32.LocalFree(out.pbData)


def protect(data: bytes) -> bytes:
    """Bytes -> a self-describing protected file body (JSON: how it was protected + the payload, base64)."""
    if available():
        how, payload = "dpapi", _dpapi_protect(data)
    else:
        how, payload = "plain", data
    return json.dumps({"v": 1, "how": how, "data": base64.b64encode(payload).decode("ascii")}).encode("utf-8")


def unprotect(body: bytes) -> bytes:
    """The inverse of protect(). Raises OSError when the body is damaged or was protected by someone else."""
    try:
        d = json.loads(body.decode("utf-8"))
        how, payload = d["how"], base64.b64decode(d["data"])
    except (ValueError, KeyError, TypeError, UnicodeDecodeError) as e:
        raise OSError(f"not a protected VidGrab file: {e}") from None
    if how == "plain":
        return payload
    if how == "dpapi":
        if not available():
            raise OSError("this file was protected with Windows DPAPI and can only be read on Windows")
        return _dpapi_unprotect(payload)
    raise OSError(f"unknown protection '{how}'")
