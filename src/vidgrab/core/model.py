"""Queue item and settings models shared by the ladder, report and (later) the GUI."""
from __future__ import annotations

import itertools
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

_ids = itertools.count(1)
_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}

QUEUED, RUNNING, DONE = "Queued", "Downloading", "Done"
PAUSED = "Paused"  # one row paused by the user: its tools are killed, the partial file kept; Resume re-queues it
MAX_CONCURRENCY, MAX_PER_SITE = 32, 16  # hard caps shared by the queue runner, the Settings dialog and the CLI
# Output layout (core/jellyfin.py): "movies" = each video in its own folder with a Jellyfin movie .nfo and pictures;
# "flat" = the same but every video straight in the output folder; "shows" = <Uploader>/Season <YYYY>/episode with
# episode .nfo files; "sites" = a plain folder per site, nothing else.
LAYOUT_MOVIES, LAYOUT_FLAT, LAYOUT_SHOWS, LAYOUT_SITES = "movies", "flat", "shows", "sites"
WORK_DIR, INCOMING_DIR = ".vidgrab", "incoming"  # hidden work folder in the output root; downloads are staged there
# --- Serve to a phone / browser (vidgrab/serve): where it listens, how it is secured, the sign-in ---
DEFAULT_SERVE_PORT = 2676
SERVE_LAN, SERVE_LOCAL = "lan", "local"   # where: this Wi-Fi or LAN / this PC only
TLS_SELFSIGNED, TLS_NONE = "selfsigned", "none"   # how: https with VidGrab's own certificate / http
SERVE_NETWORKS = (SERVE_LAN, SERVE_LOCAL)
SERVE_TLS_MODES = (TLS_SELFSIGNED, TLS_NONE)
SERVE_KEYS = ("serve_port", "serve_network", "serve_tls", "serve_user", "serve_password_hash", "serve_autostart")
SIDECARS = (".nfo", "-poster.jpg", "-fanart.jpg", "-thumb.jpg", "-poster.webp", "-fanart.webp", "-thumb.webp",
            "-poster.png", "-fanart.png", "-thumb.png", ".info.json")  # what the layouts write next to a video


def site_of(url: str) -> str:
    host = (urlsplit(url).hostname or "unknown").lower()
    return host[4:] if host.startswith("www.") else host


def sidecars_of(video: Path | str) -> list[Path]:
    """The .nfo, -thumb and .info.json that belong to a video (those that exist)."""
    base = str(Path(video).with_suffix(""))
    return [p for p in (Path(base + s) for s in SIDECARS) if p.is_file()]


def delete_files(paths: list[str]) -> tuple[int, list[str]]:
    """Permanently delete each real file (no Recycle Bin) and its sidecars. Returns (count deleted, [error strings])."""
    deleted, errors = 0, []
    for p in paths:
        if not p:
            continue
        fp = Path(p)
        try:
            if fp.is_file():
                fp.unlink()
                deleted += 1
                for sc in sidecars_of(fp):
                    sc.unlink(missing_ok=True)
        except OSError as e:
            errors.append(f"{fp.name}: {e}")
    return deleted, errors


def safe_name(name: str, max_len: int = 80) -> str:
    """Windows-safe single path component."""
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .") or "unknown"
    if s.split(".")[0].lower() in _RESERVED:
        s = "_" + s
    return s[:max_len]


def default_output_root() -> Path:
    return Path.home() / "Videos" / "VidGrab"


@dataclass
class Settings:
    output_root: Path = field(default_factory=default_output_root)
    per_site_folder: bool = True  # the "sites" layout: <root>/<site>/ instead of <root>/
    layout: str = LAYOUT_MOVIES  # movies: each video in its own folder with a movie .nfo (Jellyfin); flat; shows; sites
    # download name; title and id are both length-capped so the staging path stays under Windows' 260-char
    # MAX_PATH (some sites' %(id)s is a long title-slug). With the shows layout the file is renamed on filing.
    template: str = "%(title).100s [%(id).50s].%(ext)s"
    max_height: int | None = None  # None = best
    audio_only: bool = False
    cookies_browser: str | None = None  # chrome / edge / firefox / brave
    cookies_file: str | None = None
    step_timeout: int = 120
    rate_limit_backoff: int = 30
    concurrency: int = 12
    per_site: int = 6
    proxy: str | None = None
    rate_limit: str | None = None  # yt-dlp -r value, e.g. "2M"
    min_duration_s: int = 30  # sniffed files shorter than this are treated as ads/GIFs
    allow_short: bool = False  # True = keep short clips (skips the min_duration_s check)
    retries: int = 1  # automatic re-runs of a row that ends as Failed/Timeout (GUI)
    smallest_first: bool = True  # dispatch order: known size asc, then known duration asc, then arrival order
    failure_log: bool = True  # keep VidGrab-failed.txt (links that failed and why) in the output folder
    autostart_on_add: bool = True  # start downloading the moment links are added, without waiting for Start
    skip_existing: bool = True  # don't re-download a video already in the output folder (yt-dlp download archive)
    deep_mode: bool = False  # last-resort: run a headless browser, let the page's JS load the player, capture the request
    deep_timeout_s: int = 45  # how long the headless capture waits for the player to fetch its video
    grid_zoom: int = 1  # grid card-size level, 0..3 (index into the grid's ZOOM_WIDTHS)
    # --- Serve to a phone / browser: the built-in web server (vidgrab/serve). Play only, never download. These
    # six are the one thing VidGrab keeps between runs: %LOCALAPPDATA%\VidGrab\serve.bin (ui/store.py, DPAPI-protected).
    serve_port: int = DEFAULT_SERVE_PORT  # the link ends in :<port>
    serve_network: str = SERVE_LAN  # where it listens: this Wi-Fi or LAN / this PC only
    serve_tls: str = TLS_SELFSIGNED  # HTTPS with VidGrab's own self-signed certificate / http
    serve_user: str = ""  # the sign-in name a browser must give; empty = serving is not set up yet
    serve_password_hash: str = ""  # salted PBKDF2 hash (core/auth.py); the password itself is never stored
    serve_autostart: bool = False  # start serving when VidGrab opens

    def out_dir(self, url: str) -> Path:
        root = Path(self.output_root)
        return root / safe_name(site_of(url)) if self.per_site_folder else root

    @property
    def filing(self) -> bool:
        """True when downloads are filed for Jellyfin (staged with their sidecars first, then placed with an .nfo)."""
        return self.layout in (LAYOUT_MOVIES, LAYOUT_FLAT, LAYOUT_SHOWS)

    def staging_dir(self, item_id: int | str) -> Path:
        return Path(self.output_root) / WORK_DIR / INCOMING_DIR / f"item-{item_id}"

    def download_dir(self, url: str, item_id: int | str) -> Path:
        """Where a step writes its file: the staging folder when filing, else the (per-site) output folder."""
        return self.staging_dir(item_id) if self.filing else self.out_dir(url)


@dataclass
class Item:
    url: str
    original_url: str = ""
    id: int = field(default_factory=lambda: next(_ids))
    status: str = QUEUED
    reason: str = ""
    method: str = ""
    file: str = ""
    size_bytes: int = 0
    duration_s: float | None = None
    resolution: str = ""
    thumbnail: str = ""  # og:image or yt-dlp thumbnail URL, held in memory only
    title: str = ""  # from a yt-dlp metadata probe or the page; the GUI falls back to the URL
    quality: str = ""  # per-item quality label ('Best', '1080p', 'Audio only'); '' = Settings default
    attempts: int = 0  # how many times the ladder ran for this row (GUI retries)
    started: str = ""
    finished: str = ""
    percent: float = 0.0
    speed: float | None = None
    eta: int | None = None
    log: list[str] = field(default_factory=list, repr=False)
    site_name: str = ""  # library rows: the folder the file sits in (their url is a file:// URI)
    favorite: bool = False  # starred by the user; persisted in the output folder, not the app (see core/favorites.py)
    deep: bool = field(default=False, repr=False, compare=False)  # transient: force a Deep-mode (headless) retry for this row

    @property
    def site(self) -> str:
        return self.site_name or site_of(self.url)

    def to_dict(self) -> dict:
        d = asdict(self)
        d.pop("log")
        return d
