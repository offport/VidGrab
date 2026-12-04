"""Serve a folder of videos to a phone from a terminal (the GUI's Serve button does the same from the queue).

    python -m vidgrab.serve <folder> --user NAME --password PW [--port 2676]
    python -m vidgrab.serve <folder> --user NAME --password PW --network local --tls none   (local tests only)

By default HTTPS with a self-signed certificate made on the spot, on this PC's Wi-Fi/LAN address, like the app's
Serve window; --network picks the Wi-Fi/LAN address or this PC only, --tls the self-signed certificate or plain
http. Scans the folder like the app's library scan (ffprobe from ./bin), then serves until Ctrl+C. Nothing is
written except extracted poster frames, strips and the certificate into a temp folder that is removed on exit.
"""
from __future__ import annotations

import argparse
import sys
import tempfile
import time
from pathlib import Path

from ..core import auth, bins, library
from ..core.model import DEFAULT_SERVE_PORT, SERVE_LAN, SERVE_NETWORKS, SERVE_TLS_MODES, TLS_NONE, TLS_SELFSIGNED
from ..ui import paths
from .catalog import Catalog, snapshot
from .server import ServeConfig, VidGrabServer


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m vidgrab.serve")
    ap.add_argument("folder", help="the VidGrab output folder (or any folder of videos)")
    ap.add_argument("--user", required=True)
    ap.add_argument("--password", required=True)
    ap.add_argument("--port", type=int, default=DEFAULT_SERVE_PORT)
    ap.add_argument("--network", choices=SERVE_NETWORKS, default=SERVE_LAN,
                    help="where to listen: this Wi-Fi/LAN (default), or this PC only")
    ap.add_argument("--tls", choices=SERVE_TLS_MODES, default=TLS_SELFSIGNED,
                    help="https with a self-signed certificate (default), or plain http (none)")
    ap.add_argument("--insecure-http", action="store_true", help="same as --tls none")
    ap.add_argument("--all-networks", action="store_true", help="listen on every interface")
    ap.add_argument("--host", default=None, help="explicit bind address, e.g. 127.0.0.1")
    ap.add_argument("--no-probe", action="store_true", help="skip ffprobe: list every video file as playable")
    a = ap.parse_args(argv)

    root = Path(a.folder)
    if not root.is_dir():
        print(f"not a folder: {root}", file=sys.stderr)
        return 2
    if a.no_probe:
        from ..core.model import DONE, Item
        items = []
        for f in library.video_files(root):
            it = Item(url=f.resolve().as_uri())
            it.file, it.title, it.status = str(f), library.title_from(f), DONE
            rel = f.resolve().relative_to(root.resolve())
            it.site_name = rel.parts[0] if len(rel.parts) > 1 else root.name
            try:
                it.size_bytes = f.stat().st_size
            except OSError:
                pass
            items.append(it)
    else:
        items = library.scan(root, per_site_folder=True)
    from ..core.favorites import Favorites
    favs = Favorites(root)
    for it in items:
        favs.apply(it)
    catalog = Catalog(snapshot(items))
    tmp = Path(tempfile.mkdtemp(prefix="vidgrab-serve-"))
    ffmpeg = bins.tool("ffmpeg")
    tls_mode = TLS_NONE if a.insecure_http else a.tls
    network = "" if a.all_networks else a.network
    cfg = ServeConfig(web_dir=paths.assets_dir() / "web", fonts_dir=paths.fonts_dir(), user=a.user,
                      password_hash=auth.hash_password(a.password), port=a.port, network=network,
                      host=a.host,
                      cache_dir=tmp, strips_dir=tmp / "strips", ffmpeg=ffmpeg if ffmpeg.is_file() else None,
                      notes_path=root / "notes.txt", library_root=root)
    try:
        if tls_mode == TLS_SELFSIGNED:
            import socket
            from . import selfsigned
            from .server import bind_address, lan_ipv4
            ips = {bind_address(cfg), "127.0.0.1", lan_ipv4()} - {"", "0.0.0.0"}
            cert_pem, key_pem, fp, _ = selfsigned.load_or_create(tmp / "selfsigned", ["localhost", socket.gethostname()],
                                                                 sorted(ips))
            cfg.certfile, cfg.keyfile = selfsigned.write_pair(tmp / "certs", cert_pem, key_pem)
            print(f"self-signed certificate, SHA-256 {fp}", file=sys.stderr)
    except OSError as e:
        print(str(e), file=sys.stderr)
        return 1

    def on_event(kind: str, text: str) -> None:
        if kind != "access":
            print(f"[{kind}] {text}", file=sys.stderr)

    from ..cast.remote import Remote
    caster = Remote(autopoll=1.0)      # the page's Cast sheet: this PC sends a video to a TV on its network
    from .edits import FolderEditor
    srv = VidGrabServer(cfg, catalog, on_event, caster=caster, editor=FolderEditor(items, catalog, favs, snapshot))
    try:
        url = srv.start()
    except OSError as e:
        print(str(e), file=sys.stderr)
        return 1
    print(f"Serving {len(catalog)} video(s) at {url}  (Ctrl+C to stop)")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        caster.shutdown()
        srv.stop()
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
