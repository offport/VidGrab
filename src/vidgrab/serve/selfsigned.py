"""A self-signed HTTPS certificate for this PC, made without any third-party library.

RSA-2048 key (probable primes via Miller-Rabin, `secrets` randomness), an X.509 v3 certificate DER-encoded by hand
(subject = this PC, SubjectAltName with every name and address the server may be reached at, CA:FALSE,
keyUsage digitalSignature+keyEncipherment, extendedKeyUsage serverAuth: what iOS and Android require of a server
certificate), signed sha256WithRSAEncryption (PKCS#1 v1.5). OpenSSL (Python's `ssl`) does the TLS; this only mints
the two PEM files it loads.

The pair is kept under %LOCALAPPDATA%\\VidGrab\\serve (the key protected with DPAPI, core/dpapi.py) and reused, so a
phone that accepted the certificate once keeps accepting it; it is re-made when it is about to expire or when the PC
gains a name or address it does not cover. Validity is capped at 825 days (Apple refuses longer).
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import ipaddress
import json
import math
import secrets
from pathlib import Path

from ..core import dpapi

DAYS = 825                   # the longest validity iOS 13+ accepts for a server certificate
RENEW_BEFORE_DAYS = 30       # re-make the pair this close to its expiry
CERT_FILE, KEY_FILE, META_FILE = "selfsigned.crt", "selfsigned.key.bin", "selfsigned.json"

# ---------------------------------------------------------------- RSA
_SMALL_PRIMES = [p for p in range(3, 2000, 2) if all(p % q for q in range(3, int(p ** 0.5) + 1, 2))]


def _probable_prime(n: int, rounds: int = 48) -> bool:
    if n < 2:
        return False
    for p in _SMALL_PRIMES:
        if n % p == 0:
            return n == p
    d, r = n - 1, 0
    while d % 2 == 0:
        d //= 2
        r += 1
    for _ in range(rounds):
        a = secrets.randbelow(n - 3) + 2
        x = pow(a, d, n)
        if x in (1, n - 1):
            continue
        for _ in range(r - 1):
            x = pow(x, 2, n)
            if x == n - 1:
                break
        else:
            return False
    return True


def _prime(bits: int) -> int:
    while True:
        c = secrets.randbits(bits) | (1 << (bits - 1)) | (1 << (bits - 2)) | 1   # top two bits set: n is exactly 2*bits
        if _probable_prime(c):
            return c


def rsa_keypair(bits: int = 2048, e: int = 65537) -> tuple[int, int, int, int, int]:
    """(n, e, d, p, q) for a fresh RSA key of exactly `bits` bits."""
    while True:
        p, q = _prime(bits // 2), _prime(bits // 2)
        if p == q:
            continue
        n = p * q
        phi = (p - 1) * (q - 1)
        if n.bit_length() != bits or math.gcd(e, phi) != 1:
            continue
        return n, e, pow(e, -1, phi), p, q


# ---------------------------------------------------------------- DER
def _len(n: int) -> bytes:
    if n < 0x80:
        return bytes([n])
    b = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(b)]) + b


def _tlv(tag: int, body: bytes) -> bytes:
    return bytes([tag]) + _len(len(body)) + body


def _seq(*parts: bytes) -> bytes:
    return _tlv(0x30, b"".join(parts))


def _set(*parts: bytes) -> bytes:
    return _tlv(0x31, b"".join(parts))


def _int(n: int) -> bytes:
    return _tlv(0x02, n.to_bytes((n.bit_length() + 8) // 8, "big"))   # one spare bit: never read as negative


def _oid(s: str) -> bytes:
    parts = [int(x) for x in s.split(".")]
    body = bytearray([40 * parts[0] + parts[1]])
    for v in parts[2:]:
        enc = [v & 0x7F]
        v >>= 7
        while v:
            enc.append(0x80 | (v & 0x7F))
            v >>= 7
        body += bytes(reversed(enc))
    return _tlv(0x06, bytes(body))


def _bitstr(b: bytes, unused: int = 0) -> bytes:
    return _tlv(0x03, bytes([unused]) + b)


def _octets(b: bytes) -> bytes:
    return _tlv(0x04, b)


def _utf8(s: str) -> bytes:
    return _tlv(0x0C, s.encode("utf-8"))


def _bool(v: bool) -> bytes:
    return _tlv(0x01, b"\xff" if v else b"\x00")


def _utctime(t: dt.datetime) -> bytes:
    return _tlv(0x17, t.strftime("%y%m%d%H%M%SZ").encode("ascii"))


def _ctx(n: int, body: bytes, constructed: bool = True) -> bytes:
    return _tlv((0xA0 if constructed else 0x80) | n, body)


_NULL = b"\x05\x00"
_OID_RSA, _OID_SHA256_RSA = "1.2.840.113549.1.1.1", "1.2.840.113549.1.1.11"
_OID_CN, _OID_O = "2.5.4.3", "2.5.4.10"
_OID_SAN, _OID_BASIC, _OID_KU, _OID_EKU, _OID_SERVER_AUTH = "2.5.29.17", "2.5.29.19", "2.5.29.15", "2.5.29.37", "1.3.6.1.5.5.7.3.1"
_DIGESTINFO_SHA256 = bytes.fromhex("3031300d060960864801650304020105000420")


def _pkcs1_sign(data: bytes, n: int, d: int) -> bytes:
    k = (n.bit_length() + 7) // 8
    t = _DIGESTINFO_SHA256 + hashlib.sha256(data).digest()
    em = b"\x00\x01" + b"\xff" * (k - len(t) - 3) + b"\x00" + t
    return pow(int.from_bytes(em, "big"), d, n).to_bytes(k, "big")


def _pem(label: str, der: bytes) -> bytes:
    b64 = base64.b64encode(der).decode("ascii")
    lines = "\n".join(b64[i:i + 64] for i in range(0, len(b64), 64))
    return f"-----BEGIN {label}-----\n{lines}\n-----END {label}-----\n".encode("ascii")


def _idna_ok(name: str) -> bool:
    try:
        return bool(name.encode("idna"))
    except UnicodeError:
        return False


def _san(names: list[str], ips: list[str]) -> bytes:
    parts = [_ctx(2, n.encode("idna"), constructed=False) for n in names]
    parts += [_ctx(7, ipaddress.ip_address(ip).packed, constructed=False) for ip in ips]
    return _seq(*parts)


def generate(names: list[str], ips: list[str], common_name: str = "", days: int = DAYS,
             key: tuple[int, int, int, int, int] | None = None) -> tuple[bytes, bytes, str, dt.datetime]:
    """Mint a certificate for these DNS names and IP addresses.
    Returns (certificate PEM, private key PEM, SHA-256 fingerprint 'AB:CD:…', not-after)."""
    names = [n.strip().rstrip(".").lower() for n in names if n and n.strip()]
    names = [n for n in names if _idna_ok(n)]
    ips = [str(ipaddress.ip_address(i)) for i in ips if i]
    if not names and not ips:
        raise ValueError("a certificate needs at least one name or address")
    n, e, d, p, q = key or rsa_keypair()
    now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    not_before, not_after = now - dt.timedelta(days=1), now + dt.timedelta(days=min(days, DAYS))
    cn = (common_name or (names[0] if names else ips[0]))[:64]
    subject = _seq(_set(_seq(_oid(_OID_CN), _utf8(cn))), _set(_seq(_oid(_OID_O), _utf8("VidGrab"))))
    spki = _seq(_seq(_oid(_OID_RSA), _NULL), _bitstr(_seq(_int(n), _int(e))))
    exts = _seq(
        _seq(_oid(_OID_BASIC), _bool(True), _octets(_seq())),                          # CA:FALSE, critical
        _seq(_oid(_OID_KU), _bool(True), _octets(_bitstr(b"\xa0", unused=5))),       # digitalSignature + keyEncipherment
        _seq(_oid(_OID_EKU), _octets(_seq(_oid(_OID_SERVER_AUTH)))),                  # a TLS server certificate
        _seq(_oid(_OID_SAN), _octets(_san(names, ips))),
    )
    alg = _seq(_oid(_OID_SHA256_RSA), _NULL)
    tbs = _seq(_ctx(0, _int(2)), _int(secrets.randbits(126) | 1), alg, subject,
               _seq(_utctime(not_before), _utctime(not_after)), subject, spki, _ctx(3, exts))
    cert_der = _seq(tbs, alg, _bitstr(_pkcs1_sign(tbs, n, d)))
    key_der = _seq(_int(0), _int(n), _int(e), _int(d), _int(p), _int(q), _int(d % (p - 1)), _int(d % (q - 1)),
                   _int(pow(q, -1, p)))
    return _pem("CERTIFICATE", cert_der), _pem("RSA PRIVATE KEY", key_der), fingerprint(cert_der), not_after


def fingerprint(cert: bytes) -> str:
    """SHA-256 of the certificate (PEM or DER), as browsers show it: 'AB:CD:…'."""
    if cert.startswith(b"-----"):
        body = b"".join(ln for ln in cert.splitlines() if ln and not ln.startswith(b"-----"))
        cert = base64.b64decode(body)
    h = hashlib.sha256(cert).hexdigest().upper()
    return ":".join(h[i:i + 2] for i in range(0, len(h), 2))


# ---------------------------------------------------------------- the kept pair
def load_or_create(store_dir: Path | str, names: list[str], ips: list[str]) -> tuple[bytes, bytes, str, bool]:
    """The kept certificate and key for this PC if they still cover `names`/`ips` and are not about to expire,
    else a fresh pair (covering the old names/addresses too) written in their place.
    Returns (certificate PEM, key PEM, fingerprint, made_now)."""
    store = Path(store_dir)
    cert_p, key_p, meta_p = store / CERT_FILE, store / KEY_FILE, store / META_FILE
    want_names = sorted({n.strip().rstrip(".").lower() for n in names if n and n.strip()})
    want_ips = sorted({str(ipaddress.ip_address(i)) for i in ips if i})
    old_names: list[str] = []
    old_ips: list[str] = []
    if cert_p.is_file() and key_p.is_file() and meta_p.is_file():
        try:
            meta = json.loads(meta_p.read_text(encoding="utf-8"))
            old_names, old_ips = list(meta.get("names", [])), list(meta.get("ips", []))
            not_after = dt.datetime.fromisoformat(meta["not_after"])
            fresh = not_after - dt.datetime.now(dt.timezone.utc) > dt.timedelta(days=RENEW_BEFORE_DAYS)
            if fresh and set(want_names) <= set(old_names) and set(want_ips) <= set(old_ips):
                return cert_p.read_bytes(), dpapi.unprotect(key_p.read_bytes()), str(meta.get("fingerprint", "")), False
        except (OSError, ValueError, KeyError, TypeError):
            pass   # unreadable or protected by another account: make a new pair
    all_names = sorted(set(want_names) | set(old_names))
    all_ips = sorted(set(want_ips) | set(old_ips))
    cert_pem, key_pem, fp, not_after = generate(all_names, all_ips)
    store.mkdir(parents=True, exist_ok=True)
    cert_p.write_bytes(cert_pem)
    key_p.write_bytes(dpapi.protect(key_pem))
    meta_p.write_text(json.dumps({"names": all_names, "ips": all_ips, "not_after": not_after.isoformat(),
                                  "fingerprint": fp, "made": dt.datetime.now(dt.timezone.utc).isoformat()}, indent=1),
                      encoding="utf-8")
    return cert_pem, key_pem, fp, True


def write_pair(out_dir: Path | str, cert_pem: bytes, key_pem: bytes) -> tuple[Path, Path]:
    """Put the pair where `ssl` can load it (the session temp folder, wiped on exit). Returns (certfile, keyfile)."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    cert, key = out / "selfsigned.crt", out / "selfsigned.key"
    cert.write_bytes(cert_pem)
    key.write_bytes(key_pem)
    return cert, key


def forget(store_dir: Path | str) -> None:
    """Remove the kept pair (the next start mints a new one, which phones must accept again)."""
    for name in (CERT_FILE, KEY_FILE, META_FILE):
        try:
            (Path(store_dir) / name).unlink(missing_ok=True)
        except OSError:
            pass
