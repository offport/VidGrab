"""DLNA / UPnP: find the televisions on the LAN that accept a video pushed to them, and drive one.

Finding: an SSDP M-SEARCH for MediaRenderer devices, sent from every adapter of this PC; each answer names a
description document, which names the device and its AVTransport (play, pause, seek, stop) and RenderingControl
(volume) services. Driving: SOAP calls to those services.

Everything read here comes from other devices on the network, so it is treated as untrusted: a description is only
fetched from the address that answered, on a private (home network) address, capped in size, refused if it carries a
DOCTYPE or an entity; a control URL that points anywhere but the device itself is dropped.
"""
from __future__ import annotations

import re
import socket
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from urllib.parse import urljoin, urlsplit
from xml.sax.saxutils import escape

from . import DLNA, IDLE, LOADING, PAUSED, PLAYING, CastError, Device, Status, fmt_time, parse_time
from .net import is_lan, local_ipv4s
from .stream import DLNA_FEATURES

SSDP_ADDR = ("239.255.255.250", 1900)
ST_RENDERER = "urn:schemas-upnp-org:device:MediaRenderer:1"
AVT = "urn:schemas-upnp-org:service:AVTransport:1"
RC = "urn:schemas-upnp-org:service:RenderingControl:1"
CM = "urn:schemas-upnp-org:service:ConnectionManager:1"
MAX_XML = 512 * 1024
TIMEOUT = 6.0
_NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # the LAN is never reached through a proxy
_STATES = {"PLAYING": PLAYING, "PAUSED_PLAYBACK": PAUSED, "PAUSED_RECORDING": PAUSED, "TRANSITIONING": LOADING,
           "STOPPED": IDLE, "NO_MEDIA_PRESENT": IDLE}
# UPnP error codes a TV answers with, in plain English
_ERRORS = {"701": "the TV was busy changing state", "704": "the TV says the format is not supported",
           "710": "the TV cannot seek in this video", "711": "that moment is outside the video",
           "714": "the TV says the format is not supported", "715": "the TV is busy with something else",
           "716": "the TV could not fetch the video from this PC (a firewall?)", "718": "the TV refused the request"}


# ------------------------------------------------------------------------------------------------ parsing
def _parse_xml(data: bytes) -> ET.Element | None:
    if len(data) > MAX_XML or b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        return None
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return None
    for el in root.iter():                       # drop the namespaces: devices disagree on prefixes, not on names
        if isinstance(el.tag, str) and "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]
    return root


def _text(el: ET.Element | None, tag: str) -> str:
    if el is None:
        return ""
    c = el.find(tag)
    return (c.text or "").strip() if c is not None else ""


def parse_description(data: bytes, location: str) -> Device | None:
    """The renderer a description document describes; None when it has no AVTransport or points off the device."""
    root = _parse_xml(data)
    if root is None:
        return None
    host = urlsplit(location).hostname or ""
    base = _text(root, "URLBase") or location
    if (urlsplit(base).hostname or "") != host:
        base = location
    for dev in root.iter("device"):
        if "MediaRenderer" not in _text(dev, "deviceType"):
            continue
        control = rendering = connection = ""
        sl = dev.find("serviceList")
        for svc in (sl.findall("service") if sl is not None else []):
            stype, url = _text(svc, "serviceType"), _text(svc, "controlURL")
            if not url:
                continue
            full = urljoin(base, url)
            parts = urlsplit(full)
            if parts.scheme != "http" or (parts.hostname or "") != host:     # control stays on the device itself
                continue
            if "AVTransport" in stype:
                control = full
            elif "RenderingControl" in stype:
                rendering = full
            elif "ConnectionManager" in stype:
                connection = full
        if control:
            name = _text(dev, "friendlyName") or _text(dev, "modelName") or host
            return Device(DLNA, name[:80], host, _text(dev, "modelName")[:80], control=control, rendering=rendering,
                          connection=connection)
    return None


# ------------------------------------------------------------------------------------------------ discovery
def _search(bind_ip: str, timeout: float) -> dict[str, str]:
    """{description URL: the address that answered} for the MediaRenderers reached from one adapter."""
    msg = ("M-SEARCH * HTTP/1.1\r\n" f"HOST: {SSDP_ADDR[0]}:{SSDP_ADDR[1]}\r\n" 'MAN: "ssdp:discover"\r\n'
           "MX: 2\r\n" f"ST: {ST_RENDERER}\r\n\r\n").encode("ascii")
    found: dict[str, str] = {}
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    except OSError:
        return found
    try:
        s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        s.bind((bind_ip, 0))
        s.settimeout(0.4)
        for _ in range(2):                       # UDP: say it twice
            s.sendto(msg, SSDP_ADDR)
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                data, addr = s.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            m = re.search(rb"^location:\s*(\S+)\s*$", data, re.I | re.M)
            if m:
                found[m.group(1).decode("ascii", "replace")] = addr[0]
    except OSError:
        pass
    finally:
        s.close()
    return found


def _http(url: str, data: bytes | None = None, headers: dict | None = None, timeout: float = TIMEOUT) -> bytes:
    req = urllib.request.Request(url, data=data, headers=headers or {}, method="POST" if data is not None else "GET")
    with _NO_PROXY.open(req, timeout=timeout) as r:
        return r.read(MAX_XML + 1)


def describe(location: str, answered_from: str) -> Device | None:
    parts = urlsplit(location)
    host = parts.hostname or ""
    if parts.scheme != "http" or host != answered_from or not is_lan(host):
        return None
    try:
        dev = parse_description(_http(location, timeout=4.0), location)
    except (OSError, ValueError):
        return None
    if dev is not None:
        dev.sinks = _sinks(dev)
    return dev


def discover(timeout: float = 3.0) -> list[Device]:
    import threading
    locs: dict[str, str] = {}
    lock = threading.Lock()

    def one(ip: str) -> None:
        got = _search(ip, timeout)
        with lock:
            locs.update(got)

    threads = [threading.Thread(target=one, args=(ip,), daemon=True) for ip in local_ipv4s()]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout + 2)
    out, seen = [], set()
    for loc, addr in locs.items():
        dev = describe(loc, addr)
        if dev is not None and dev.control not in seen:
            seen.add(dev.control)
            out.append(dev)
    return out


# ------------------------------------------------------------------------------------------------ SOAP
def soap(url: str, service: str, action: str, args: dict | None = None, timeout: float = TIMEOUT) -> dict[str, str]:
    """One UPnP action; the out-arguments by name. A CastError names what the device answered, in plain English."""
    body = "".join(f"<{k}>{escape(str(v))}</{k}>" for k, v in (args or {}).items())
    envelope = ('<?xml version="1.0" encoding="utf-8"?>'
                '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
                's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
                f'<u:{action} xmlns:u="{service}">{body}</u:{action}></s:Body></s:Envelope>').encode("utf-8")
    headers = {"Content-Type": 'text/xml; charset="utf-8"', "SOAPACTION": f'"{service}#{action}"',
               "Connection": "close"}
    try:
        raw = _http(url, envelope, headers, timeout)
    except urllib.error.HTTPError as e:
        try:
            detail = e.read(MAX_XML)
        except OSError:
            detail = b""
        root = _parse_xml(detail)
        code = ""
        if root is not None:
            for el in root.iter("errorCode"):
                code = (el.text or "").strip()
        why = _ERRORS.get(code) or (f"the TV answered with error {code}" if code else f"the TV answered {e.code}")
        err = CastError(why[0].upper() + why[1:] + ".")
        err.code = code                                       # type: ignore[attr-defined]
        raise err from e
    except (OSError, ValueError) as e:
        raise CastError("The TV did not answer. Is it still on, and on the same network?") from e
    root = _parse_xml(raw)
    out: dict[str, str] = {}
    if root is not None:
        for el in root.iter(f"{action}Response"):
            for child in el:
                out[child.tag] = child.text or ""
    return out


def _sinks(dev: Device) -> tuple:
    """The MIME types the device says it plays (its ConnectionManager's sink list); () when it does not say."""
    if not dev.connection:
        return ()
    try:
        sink = soap(dev.connection, CM, "GetProtocolInfo", timeout=3.0).get("Sink", "")
    except CastError:
        return ()
    types = {p.split(":")[2].lower() for p in sink.split(",") if p.count(":") >= 3 and p.startswith("http-get")}
    return tuple(sorted(t for t in types if "/" in t))


def didl(url: str, title: str, mime: str, size: int = 0, duration: float = 0.0) -> str:
    """The metadata a renderer wants with the link: what it is, how big, how long (many refuse a bare URL)."""
    res = f'protocolInfo="http-get:*:{escape(mime)}:{DLNA_FEATURES}"'
    if size > 0:
        res += f' size="{int(size)}"'
    if duration > 0:
        res += f' duration="{fmt_time(duration)}.000"'
    cls = "object.item.audioItem.musicTrack" if mime.startswith("audio/") else "object.item.videoItem"
    return ('<DIDL-Lite xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/" '
            'xmlns:dlna="urn:schemas-dlna-org:metadata-1-0/">'
            f'<item id="0" parentID="-1" restricted="1"><dc:title>{escape(title or "Video")}</dc:title>'
            f"<upnp:class>{cls}</upnp:class><res {res}>{escape(url)}</res></item></DIDL-Lite>")


# ------------------------------------------------------------------------------------------------ the remote
class DlnaSession:
    def __init__(self, device: Device):
        self.device = device
        self._last = Status()

    def _avt(self, action: str, **args) -> dict[str, str]:
        return soap(self.device.control, AVT, action, {"InstanceID": 0, **args})

    def play(self, url: str, title: str, mime: str, size: int = 0, duration: float = 0.0, start: float = 0.0) -> None:
        try:
            self._avt("Stop")                    # a TV that is playing something refuses a new link until stopped
        except CastError:
            pass
        self._avt("SetAVTransportURI", CurrentURI=url, CurrentURIMetaData=didl(url, title, mime, size, duration))
        last: CastError | None = None
        for _ in range(6):                       # right after a new link some TVs are "transitioning" for a moment
            try:
                self._avt("Play", Speed=1)
                last = None
                break
            except CastError as e:
                last = e
                if getattr(e, "code", "") not in ("701", "705", "715"):
                    break
                time.sleep(0.5)
        if last is not None:
            raise last
        if start > 1:
            for _ in range(10):                  # a seek is only taken once the TV has started playing
                time.sleep(0.5)
                try:
                    if self.status().state == PLAYING:
                        self.seek(start)
                        break
                except CastError:
                    pass

    def pause(self) -> None:
        self._avt("Pause")

    def resume(self) -> None:
        self._avt("Play", Speed=1)

    def seek(self, seconds: float) -> None:
        self._avt("Seek", Unit="REL_TIME", Target=fmt_time(seconds))

    def stop(self) -> None:
        try:
            self._avt("Stop")
        except CastError:
            pass

    def set_volume(self, percent: int) -> None:
        if self.device.rendering:
            soap(self.device.rendering, RC, "SetVolume",
                 {"InstanceID": 0, "Channel": "Master", "DesiredVolume": max(0, min(100, int(percent)))})

    def status(self) -> Status:
        info = self._avt("GetTransportInfo")
        st = Status(state=_STATES.get(info.get("CurrentTransportState", "").upper(), IDLE))
        if info.get("CurrentTransportStatus", "OK").upper() == "ERROR_OCCURRED":
            st.error = "The TV reported a playback error (it may not play this file's format)."
        try:
            pos = self._avt("GetPositionInfo")
            st.position, st.duration = parse_time(pos.get("RelTime", "")), parse_time(pos.get("TrackDuration", ""))
        except CastError:
            pass
        if self.device.rendering:
            try:
                v = soap(self.device.rendering, RC, "GetVolume", {"InstanceID": 0, "Channel": "Master"}, timeout=3.0)
                st.volume = max(0, min(100, int(v.get("CurrentVolume", "-1"))))
            except (CastError, ValueError):
                pass
        self._last = st
        return st

    def close(self) -> None:
        pass
