"""The LAN side of casting: this PC's addresses, and which of them a given device is reached from."""
from __future__ import annotations

import ipaddress
import socket


# RFC 1918, spelled out: ipaddress's is_private also counts documentation and benchmark ranges
_HOME = tuple(ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


def local_ipv4s() -> list[str]:
    """This PC's own IPv4 addresses on every adapter (no loopback), the default route's first."""
    out: list[str] = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("192.0.2.1", 9))          # TEST-NET: only picks the outbound interface, sends nothing
            out.append(s.getsockname()[0])
        finally:
            s.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip not in out:
                out.append(ip)
    except OSError:
        pass
    return [ip for ip in out if not ip.startswith("127.")]


def route_to(host: str) -> str:
    """The address of this PC that `host` is reached from (the adapter Windows would use); '' when there is none."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect((host, 9))
            return s.getsockname()[0]
        finally:
            s.close()
    except OSError:
        return ""


def is_lan(host: str) -> bool:
    """A private (home network) IPv4 address: the only kind a cast ever talks to or serves."""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.version == 4 and any(ip in n for n in _HOME)
