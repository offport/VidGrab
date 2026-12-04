"""Filing a finished download for Jellyfin, in one of two layouts.

Flat (the default): every video straight in the output folder under its own name, with
    <name>.nfo            a Jellyfin movie entry: title, plot, premiered (upload date), studio (the site), the uploader
                          as a person, the site's categories as genres, its tags, runtime, the original URL
    <name>-poster.jpg     the video's thumbnail (the card picture); <name>-fanart.jpg the same as backdrop
    <name>.info.json      yt-dlp's info, with the gaps the page filled
Point a Jellyfin "Movies" library at the folder: no shows, seasons, sites or uploaders, just the videos, each with
its details, and the search box finds them by title and by uploader.

Shows (optional): <root>/<Show>/Season <YYYY>/<Show> S<YYYY>E<NN> - <Title>.<ext> with episode .nfo, -thumb.jpg,
.info.json and tvshow.nfo / poster.jpg per show, where Show = uploader (else the site, else _Unsorted), Season = the
upload year and the episode number = the next free one in that season.

Everything VidGrab keeps for itself (staging, index, manifests) lives in the hidden <root>/.vidgrab folder: Jellyfin
ignores dot folders and so does the library scan.
"""
from __future__ import annotations

import html
import json
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from . import bins
from .model import INCOMING_DIR as INCOMING
from .model import WORK_DIR as WORK
from .model import safe_name, sidecars_of, site_of  # noqa: F401  (sidecars_of re-exported)

UNSORTED = "_Unsorted"
INDEX = "index.txt"        # <root>/.vidgrab/index.txt: "extractor<TAB>id<TAB>relative path" per filed video
NAME_MAX = 150             # whole file name, extension included
SHOW_MAX = 80
EP_RE = re.compile(r"^(?P<show>.+?) S(?P<season>\d{4})E(?P<ep>\d{2,4}) - (?P<title>.*)$")
SEASON_RE = re.compile(r"^Season (\d{4})$")
_WHO = ("uploader", "channel", "creator", "artist", "uploader_id", "channel_id")
# "uploader" values that are a page label, not a name (an extractor reading the wrong element); the next field is used
_NOT_A_NAME = {"creators", "creator", "unknown", "anonymous", "admin", "user", "guest", "n/a", "none", "null"}
_IMAGE_OK = (".jpg", ".jpeg", ".png", ".webp")
_SECOND_LEVEL = {"co", "com", "org", "net", "ac", "gov", "edu", "ne", "or"}
_JPEG, _PNG = b"\xff\xd8\xff", b"\x89PNG"


# --- folders ---------------------------------------------------------------------------------------------------
def work_dir(root: Path | str) -> Path:
    return Path(root) / WORK


def staging_dir(root: Path | str, item_id: int | str) -> Path:
    """Where one download is written before it is filed; created, inside the output root so filing is a rename."""
    p = work_dir(root) / INCOMING / f"item-{item_id}"
    p.mkdir(parents=True, exist_ok=True)
    return p


def clear_staging(root: Path | str, item_id: int | str) -> None:
    shutil.rmtree(work_dir(root) / INCOMING / f"item-{item_id}", ignore_errors=True)


# --- naming ----------------------------------------------------------------------------------------------------
def site_label(url: str) -> str:
    """'https://www.tube.example/v/1' -> 'Tube': the registered name of the site, capitalised, no TLD."""
    host = site_of(url or "")
    labels = [x for x in host.split(".") if x]
    if not labels or host == "unknown":
        return ""
    if all(x.isdigit() for x in labels) or ":" in host:  # an IP address: keep it whole
        return host
    name = labels[0] if len(labels) <= 2 else labels[-2]
    if len(labels) >= 3 and labels[-2] in _SECOND_LEVEL:
        name = labels[-3]
    return name[:1].upper() + name[1:]


def who(info: dict | None) -> str:
    """The uploader / channel named in a yt-dlp info dict ('' when it names none)."""
    info = info or {}
    for k in _WHO:
        v = info.get(k)
        if isinstance(v, str) and v.strip() and v.strip().lower() not in _NOT_A_NAME:
            return html.unescape(" ".join(v.split()))
    v = info.get("creators")
    if isinstance(v, list) and v and str(v[0]).strip():
        return " ".join(str(v[0]).split())
    return ""


def show_name(info: dict | None, url: str = "") -> str:
    """Uploader / channel; else the site's name; else _Unsorted (nothing is known about the file)."""
    w = who(info)
    if w:
        return w
    return site_label(url or (info or {}).get("webpage_url") or "") or UNSORTED


def when_of(info: dict | None, fallback: datetime) -> datetime:
    """The upload date from the info (upload_date YYYYMMDD, timestamp, release_*), else the fallback."""
    info = info or {}
    for k in ("upload_date", "release_date"):
        v = str(info.get(k) or "").strip()
        if re.fullmatch(r"\d{8}", v):
            try:
                return datetime.strptime(v, "%Y%m%d")
            except ValueError:
                pass
    for k in ("timestamp", "release_timestamp"):
        v = info.get(k)
        if isinstance(v, (int, float)) and v > 0:
            try:
                return datetime.fromtimestamp(v, tz=timezone.utc).replace(tzinfo=None)
            except (OverflowError, OSError, ValueError):
                pass
    return fallback


_ID_SUFFIX = re.compile(r"\s*\[[^\[\]]{1,60}\]$")
_COPY_SUFFIX = re.compile(r"\s*\(\d+\)$")


def title_from_name(path: Path | str) -> str:
    """'Great Title [abc123] (2).mp4' -> 'Great Title' (the shape VidGrab's own file names have)."""
    stem = Path(path).stem
    m = EP_RE.match(stem)
    if m:
        return m.group("title").strip() or stem
    while True:  # " [id]" and " (n)" come in either order ("Title [id] (2)", "Title (1) [id]")
        cut = _COPY_SUFFIX.sub("", _ID_SUFFIX.sub("", stem)).strip()
        if cut == stem:
            break
        stem = cut
    return stem or Path(path).stem


def title_of(info: dict | None, path: Path | str) -> str:
    t = html.unescape(" ".join(str((info or {}).get("title") or "").split()))  # sites double-escape (&amp;#039;)
    return t or title_from_name(path)


def thumbnail_url(info: dict | None, skip: str = "") -> str:
    """The best thumbnail URL in an info dict that is a plain image (jpg/png/webp), the largest first; a URL whose
    format no converter here reads (avif) is skipped. '' when there is none."""
    info = info or {}
    cands = []
    for i, t in enumerate(info.get("thumbnails") or []):
        u = str((t or {}).get("url") or "") if isinstance(t, dict) else ""
        if u and u != skip:
            pref = (t.get("preference") or 0, t.get("width") or 0, t.get("height") or 0, i)
            cands.append((pref, u))
    main = str(info.get("thumbnail") or "")
    if main and main != skip:
        cands.append(((10 ** 6, 0, 0, -1), main))
    plain = [c for c in cands if c[1].split("?")[0].lower().endswith(_IMAGE_OK)]
    pick = sorted(plain or cands, key=lambda c: c[0], reverse=True)
    return pick[0][1] if pick else ""


def file_name(show: str, season: int, number: int, title: str, ext: str, max_len: int = NAME_MAX) -> str:
    """'<Show> S<YYYY>E<NN> - <Title>.<ext>', Windows-safe, at most max_len characters all told."""
    ext = ext.lstrip(".").lower()
    prefix = f"{safe_name(show, SHOW_MAX)} S{season:04d}E{number:02d} - "
    room = max_len - len(prefix) - len(ext) - 1
    t = safe_name(title, 999) if title.strip() else ""
    if len(t) > room:
        t = t[:max(room, 1)].rstrip(" .-_,;:")
    return f"{prefix}{t or 'Untitled'}.{ext}"


def used_numbers(season_dir: Path, show: str) -> set[int]:
    """Episode numbers already taken in a season folder (any file named in the layout for this show)."""
    out: set[int] = set()
    try:
        for f in Path(season_dir).iterdir():
            m = EP_RE.match(f.stem if f.suffix else f.name)
            if m and m.group("show") == show:
                out.add(int(m.group("ep")))
    except OSError:
        pass
    return out


def next_number(season_dir: Path, show: str) -> int:
    used = used_numbers(season_dir, show)
    return max(used) + 1 if used else 1


# --- NFO files -------------------------------------------------------------------------------------------------
@dataclass
class Episode:
    show: str
    season: int
    number: int
    title: str
    aired: str = ""          # YYYY-MM-DD
    plot: str = ""
    studio: str = ""
    url: str = ""
    extractor: str = ""
    vid: str = ""
    runtime_min: int | None = None
    added: str = ""          # YYYY-MM-DD HH:MM:SS, when VidGrab saved it


def _xml(el: ET.Element) -> str:
    ET.indent(el, space="  ")
    return '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n' + ET.tostring(el, encoding="unicode") + "\n"


def _sub(parent: ET.Element, tag: str, text, **attrs) -> None:
    if text is None or text == "":
        return
    e = ET.SubElement(parent, tag, **attrs)
    e.text = str(text)


def episode_nfo(ep: Episode) -> str:
    root = ET.Element("episodedetails")
    _sub(root, "title", ep.title)
    _sub(root, "showtitle", ep.show)
    _sub(root, "season", ep.season)
    _sub(root, "episode", ep.number)
    _sub(root, "plot", ep.plot)
    _sub(root, "aired", ep.aired)
    _sub(root, "studio", ep.studio)
    _sub(root, "runtime", ep.runtime_min)
    if ep.vid:
        _sub(root, "uniqueid", f"{ep.extractor}:{ep.vid}" if ep.extractor else ep.vid, type="vidgrab", default="true")
    if ep.url:
        _sub(root, "uniqueid", ep.url, type="url", default="false" if ep.vid else "true")
    _sub(root, "dateadded", ep.added)
    _sub(root, "lockdata", "true")
    return _xml(root)


def tvshow_nfo(show: str, plot: str, studio: str) -> str:
    root = ET.Element("tvshow")
    _sub(root, "title", show)
    _sub(root, "plot", plot)
    _sub(root, "studio", studio)
    _sub(root, "lockdata", "true")
    return _xml(root)


def show_plot(show: str, studio: str) -> str:
    if show == UNSORTED:
        return "Videos saved without metadata: the file name is the title and the file's date is the air date."
    if studio and studio != show:
        return f"Videos by {show} on {studio}."
    return f"Videos from {show}." if show else ""


# --- images ----------------------------------------------------------------------------------------------------
def _kind(path: Path) -> str:
    try:
        with open(path, "rb") as f:
            head = f.read(12)
    except OSError:
        return ""
    if head.startswith(_JPEG):
        return "jpg"
    if head.startswith(_PNG):
        return "png"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    return ""


def to_jpg(src: Path, dest_jpg: Path, keep: bool = False) -> Path | None:
    """Put an image at dest_jpg: a JPEG is moved (copied with keep), anything else is converted with ffmpeg; if
    ffmpeg is not there the file is moved with its own extension. Returns the path written, None when nothing was."""
    src, dest_jpg = Path(src), Path(dest_jpg)
    if not src.is_file():
        return None
    dest_jpg.parent.mkdir(parents=True, exist_ok=True)
    kind = _kind(src)
    if kind == "jpg":
        (shutil.copy2 if keep else shutil.move)(str(src), str(dest_jpg))
        return dest_jpg
    try:
        ff = bins.tool("ffmpeg")
        ok = Path(ff).is_file()
    except Exception:
        ok = False
    if ok:
        cmd = [str(ff), "-hide_banner", "-nostdin", "-loglevel", "error", "-y", "-i", str(src),
               "-frames:v", "1", "-q:v", "2", str(dest_jpg)]
        try:
            r = subprocess.run(cmd, capture_output=True, timeout=60,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.SubprocessError):
            r = None
        if r is not None and r.returncode == 0 and dest_jpg.is_file():
            if not keep:
                src.unlink(missing_ok=True)
            return dest_jpg
    alt = dest_jpg.with_suffix("." + (kind or src.suffix.lstrip(".").lower() or "img"))
    (shutil.copy2 if keep else shutil.move)(str(src), str(alt))
    return alt


def channel_images(info: dict | None, out_dir: Path, timeout: int = 45,
                   proxy: str | None = None) -> tuple[Path | None, Path | None]:
    """(poster, fanart) for the uploader's channel when yt-dlp can fetch its avatar / banner (some sites expose
    them as the channel page's thumbnails); (None, None) otherwise. Best effort, bounded by the timeout."""
    info = info or {}
    url = info.get("channel_url") or info.get("uploader_url") or ""
    if not url:
        return None, None
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        exe = bins.tool("yt-dlp")
    except Exception:
        return None, None
    cmd = [str(exe), "--ignore-config", "--no-cache-dir", "--no-plugin-dirs", "--no-warnings", "--quiet",
           "--skip-download", "--playlist-items", "0", "--write-all-thumbnails", "--convert-thumbnails", "jpg",
           "--ffmpeg-location", str(bins.bin_dir()), "-P", f"home:{out_dir}",
           "-o", "pl_thumbnail:channel.%(ext)s", "-o", "channel.%(ext)s", "--encoding", "utf-8"]
    if proxy:
        cmd += ["--proxy", proxy]
    try:
        subprocess.run(cmd + ["--", url], capture_output=True, timeout=timeout,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        pass
    files = sorted(p for p in out_dir.glob("channel*") if p.is_file() and p.stat().st_size > 0)
    if not files:
        return None, None
    poster = next((p for p in files if "avatar" in p.name.lower()), None)
    fanart = next((p for p in files if "banner" in p.name.lower()), None)
    if poster is None and fanart is None:
        poster = files[0]
    elif poster is None:
        poster = next((p for p in files if p is not fanart), None)
    return poster, fanart


# --- index -----------------------------------------------------------------------------------------------------
def index_add(root: Path | str, extractor: str, vid: str, path: Path | str) -> None:
    if not vid:
        return
    try:
        rel = Path(path).resolve().relative_to(Path(root).resolve())
    except (OSError, ValueError):
        rel = Path(path)
    try:
        wd = work_dir(root)
        wd.mkdir(parents=True, exist_ok=True)
        with (wd / INDEX).open("a", encoding="utf-8") as f:
            f.write(f"{extractor or '-'}\t{vid}\t{rel}\n")
    except OSError:
        pass


def index_find(root: Path | str, vid: str, extractor: str = "") -> Path | None:
    """The filed video for an id (the newest line wins), or None."""
    p = work_dir(root) / INDEX
    found = None
    try:
        for ln in p.read_text(encoding="utf-8", errors="replace").splitlines():
            parts = ln.rstrip("\n").split("\t", 2)
            if len(parts) == 3 and parts[1] == vid and (not extractor or parts[0] in ("-", extractor)):
                found = Path(root) / parts[2]
    except OSError:
        return None
    return found if found and found.is_file() else None


# --- placing ---------------------------------------------------------------------------------------------------
@dataclass
class Placed:
    video: Path
    nfo: Path
    thumb: Path | None            # the -thumb.jpg (shows) or the -poster.jpg (flat) written, if any
    info_json: Path | None
    show: str = ""
    season: int = 0
    number: int = 0
    show_dir: Path | None = None
    new_show: bool = False


@dataclass
class Destination:
    show: str          # folder-safe show name
    season: int
    number: int
    title: str
    name: str          # file name
    when: datetime
    url: str

    def path(self, root: Path | str) -> Path:
        return Path(root) / self.show / f"Season {self.season}" / self.name


def _mtime(video: Path) -> datetime:
    try:
        return datetime.fromtimestamp(video.stat().st_mtime)
    except OSError:
        return datetime.now()


def destination(video: Path | str, info: dict | None, root: Path | str, *, url: str = "",
                when: datetime | None = None, number: int | None = None, show: str = "") -> Destination:
    """Where a video goes in the shows layout, without touching anything (the organizer's dry run uses this too)."""
    video = Path(video)
    info = info or {}
    url = url or str(info.get("webpage_url") or info.get("original_url") or "")
    when = when_of(info, when or _mtime(video))
    show = safe_name(show or (show_name(info, url) if (info or url) else UNSORTED), SHOW_MAX)
    season = when.year
    season_dir = Path(root) / show / f"Season {season}"
    if number is None:
        number = next_number(season_dir, show)
    title = title_of(info, video)
    name = file_name(show, season, number, title, video.suffix)
    while (season_dir / name).exists() and (season_dir / name) != video:  # never overwrite
        number += 1
        name = file_name(show, season, number, title, video.suffix)
    return Destination(show, season, number, title, name, when, url)


def in_place(video: Path | str, info: dict | None, when: datetime | None = None) -> Destination:
    """The Destination a video already filed in the shows layout has (its own folder and name are kept)."""
    video = Path(video)
    info = info or {}
    m = EP_RE.match(video.stem)
    sm = SEASON_RE.match(video.parent.name)
    when = when_of(info, when or _mtime(video))
    show = m.group("show") if m else video.parent.parent.name
    season = int(sm.group(1)) if sm else when.year
    number = int(m.group("ep")) if m else 1
    title = m.group("title").strip() if m and m.group("title").strip() else title_of(info, video)
    url = str(info.get("webpage_url") or info.get("original_url") or "")
    return Destination(show, season, number, title, video.name, when, url)


def unique_path(folder: Path, name: str, keep: Path | None = None) -> Path:
    """folder/name, or folder/name (2), (3)... when that file exists and is not `keep` itself. Never overwrites."""
    dest = Path(folder) / name
    n = 1
    while dest.exists() and (keep is None or dest.resolve() != Path(keep).resolve()):
        n += 1
        dest = Path(folder) / f"{Path(name).stem} ({n}){Path(name).suffix}"
    return dest


# shared pieces of both placers
def _runtime(duration_s: float | None, info: dict) -> int | None:
    dur = duration_s if duration_s is not None else info.get("duration")
    try:
        return int(round(float(dur) / 60)) if dur else None
    except (TypeError, ValueError):
        return None


def _plot(info: dict, url: str) -> str:
    plot = html.unescape(" ".join(str(info.get("description") or "").split("\r"))).strip()
    return plot or (f"Source: {url}" if url else "")


def _write_info(info: dict, base: Path, info_json: Path | str | None, url: str) -> Path | None:
    """The merged .info.json next to the video (the staged one is removed once rewritten)."""
    if not info:
        return None
    info.setdefault("webpage_url", url)
    out = Path(str(base) + ".info.json")
    try:
        out.write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
        if info_json and Path(info_json).is_file() and Path(info_json).resolve() != out.resolve():
            Path(info_json).unlink(missing_ok=True)
        return out
    except OSError:
        return None


def _picture(thumb: Path | str | None, dest_jpg: Path, info: dict, root: Path, url: str, proxy: str | None,
             fetch: bool, tag: str) -> Path | None:
    """dest_jpg from the thumbnail file that came with the download; when none came, or one in a format nothing
    here converts, one more try with a plain-image thumbnail URL from the info."""
    out: Path | None = None
    if thumb:
        try:
            out = to_jpg(Path(thumb), dest_jpg)
        except OSError:
            out = None
    if (out is None or out.suffix.lower() not in _IMAGE_OK) and fetch:
        from .metadata import download_image  # lazy: core.metadata pulls in bs4
        alt = thumbnail_url(info, skip=str(info.get("thumbnail") or "") if out is not None else "")
        got = download_image(alt, work_dir(root) / INCOMING / f"thumb-{safe_name(tag, 60)}.img", url, proxy) if alt else None
        if got is not None:
            try:
                better = to_jpg(got, dest_jpg)
                if better is not None and better.suffix.lower() in _IMAGE_OK:
                    if out is not None and out != better:
                        out.unlink(missing_ok=True)
                    out = better
            except OSError:
                pass
            got.unlink(missing_ok=True)
    return out


def place(video: Path | str, info: dict | None, root: Path | str, *, url: str = "", thumb: Path | str | None = None,
          info_json: Path | str | None = None, when: datetime | None = None, number: int | None = None,
          show: str = "", studio: str = "", extractor: str = "", vid: str = "", duration_s: float | None = None,
          poster: Path | str | None = None, fanart: Path | str | None = None, fetch_art: bool = True,
          proxy: str | None = None, keep_place: bool = False) -> Placed:
    """Shows layout: move the video into <root>/<Show>/Season <YYYY>/ under its episode name and write the episode
    .nfo, the -thumb.jpg, the merged .info.json, and (for a new show) tvshow.nfo, poster.jpg, fanart.jpg. The video is
    moved first and everything else is best effort, so a failure after the move leaves a playable, well-named file.
    keep_place=True writes the sidecars for a video already in the layout without moving it."""
    video, root = Path(video), Path(root)
    info = dict(info or {})
    when = when or _mtime(video)
    if keep_place:
        d = in_place(video, info, when)
        dest = video
    else:
        d = destination(video, info, root, url=url, when=when, number=number, show=show)
        dest = d.path(root)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest != video:
        shutil.move(str(video), str(dest))
    base = dest.with_suffix("")
    extractor = extractor or str(info.get("extractor_key") or info.get("extractor") or "")
    vid = vid or str(info.get("id") or "")
    studio = studio or site_label(d.url) or ""
    show_dir = dest.parent.parent
    new_show = not (show_dir / "tvshow.nfo").is_file()

    thumb_out = _picture(thumb, Path(str(base) + "-thumb.jpg"), info, root, d.url, proxy, fetch_art, vid or str(d.number))
    info_out = _write_info(info, base, info_json, d.url)
    ep = Episode(show=d.show, season=d.season, number=d.number, title=d.title, aired=d.when.strftime("%Y-%m-%d"),
                 plot=_plot(info, d.url), studio=studio, url=d.url, extractor=extractor, vid=vid,
                 runtime_min=_runtime(duration_s, info), added=when.strftime("%Y-%m-%d %H:%M:%S"))
    nfo = Path(str(base) + ".nfo")
    nfo.write_text(episode_nfo(ep), encoding="utf-8")

    # the show
    if new_show:
        try:
            (show_dir / "tvshow.nfo").write_text(tvshow_nfo(d.show, show_plot(d.show, studio), studio), encoding="utf-8")
        except OSError:
            pass
    art_poster, art_fanart = (Path(poster) if poster else None), (Path(fanart) if fanart else None)
    if not (show_dir / "poster.jpg").is_file() and art_poster is None and fetch_art and d.show != UNSORTED:
        try:
            art_poster, got_fanart = channel_images(info, work_dir(root) / INCOMING / f"art-{d.show}", proxy=proxy)
            art_fanart = art_fanart or got_fanart
        except Exception:
            art_poster = None
    try:
        if not (show_dir / "poster.jpg").is_file():
            if art_poster is not None:
                to_jpg(art_poster, show_dir / "poster.jpg", keep=False)
            elif thumb_out is not None and d.show != UNSORTED:
                to_jpg(thumb_out, show_dir / "poster.jpg", keep=True)  # the first episode's picture stands in
        if art_fanart is not None and not (show_dir / "fanart.jpg").is_file():
            to_jpg(art_fanart, show_dir / "fanart.jpg", keep=False)
    except OSError:
        pass
    shutil.rmtree(work_dir(root) / INCOMING / f"art-{d.show}", ignore_errors=True)
    index_add(root, extractor, vid, dest)
    return Placed(dest, nfo, thumb_out, info_out, d.show, d.season, d.number, show_dir, new_show)


# --- the flat layout: a Jellyfin movie entry per video --------------------------------------------------------
@dataclass
class Movie:
    title: str
    plot: str = ""
    tagline: str = ""
    premiered: str = ""      # YYYY-MM-DD, the upload date (the file's date when unknown)
    studio: str = ""         # the site
    uploader: str = ""       # shown as a person, so the search box finds it
    cast: list[str] = field(default_factory=list)
    genres: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    url: str = ""
    extractor: str = ""
    vid: str = ""
    runtime_min: int | None = None
    added: str = ""          # YYYY-MM-DD HH:MM:SS, when VidGrab saved it (Jellyfin's "date added")


def _names(values, limit: int) -> list[str]:
    out: list[str] = []
    for v in values or []:
        name = v.get("name") if isinstance(v, dict) else v
        name = html.unescape(" ".join(str(name or "").split()))
        if name and name not in out:
            out.append(name[:80])
        if len(out) >= limit:
            break
    return out


def movie_of(info: dict | None, title: str, aired: datetime, studio: str, url: str, extractor: str, vid: str,
             runtime_min: int | None, added: datetime) -> Movie:
    info = info or {}
    up = who(info)
    tags = _names(info.get("tags"), 30)
    if studio and studio not in tags:
        tags.append(studio)
    tagline = f"Uploaded by {up} to {studio}" if up and studio else (f"Uploaded by {up}" if up else (f"From {studio}" if studio else ""))
    return Movie(title=title, plot=_plot(info, url), tagline=tagline, premiered=aired.strftime("%Y-%m-%d"), studio=studio,
                 uploader=up, cast=_names(info.get("cast"), 20), genres=_names(info.get("categories"), 12), tags=tags,
                 url=url, extractor=extractor, vid=vid, runtime_min=runtime_min, added=added.strftime("%Y-%m-%d %H:%M:%S"))


def movie_nfo(m: Movie) -> str:
    root = ET.Element("movie")
    _sub(root, "title", m.title)
    _sub(root, "tagline", m.tagline)
    _sub(root, "plot", m.plot)
    _sub(root, "premiered", m.premiered)
    _sub(root, "year", m.premiered[:4] if m.premiered else "")
    _sub(root, "runtime", m.runtime_min)
    _sub(root, "studio", m.studio)
    for g in m.genres:
        _sub(root, "genre", g)
    for t in m.tags:
        _sub(root, "tag", t)
    if m.uploader:
        a = ET.SubElement(root, "actor")
        _sub(a, "name", m.uploader)
        _sub(a, "role", "Uploader")
        _sub(a, "type", "Actor")
    for c in m.cast:
        if c == m.uploader:
            continue
        a = ET.SubElement(root, "actor")
        _sub(a, "name", c)
        _sub(a, "role", "Performer")
        _sub(a, "type", "Actor")
    if m.vid:
        _sub(root, "uniqueid", f"{m.extractor}:{m.vid}" if m.extractor else m.vid, type="vidgrab", default="true")
    if m.url:
        _sub(root, "uniqueid", m.url, type="url", default="false" if m.vid else "true")
    _sub(root, "dateadded", m.added)
    _sub(root, "lockdata", "true")
    return _xml(root)


def place_flat(video: Path | str, info: dict | None, root: Path | str, *, name: str | None = None, url: str = "",
               thumb: Path | str | None = None, info_json: Path | str | None = None, when: datetime | None = None,
               studio: str = "", extractor: str = "", vid: str = "", duration_s: float | None = None,
               proxy: str | None = None, fetch_art: bool = True, keep_place: bool = False,
               folder: bool = False) -> Placed:
    """Flat / movie-folder layout: the video goes into <root> under its own name (or `name`), with <name>.nfo (a
    Jellyfin movie entry), <name>-poster.jpg and <name>-fanart.jpg from its thumbnail, and the merged
    <name>.info.json. folder=True puts the video and all those sidecars in their own <root>/<name>/ sub-folder (the
    Jellyfin "movie in its own folder" layout) instead of straight in <root>. keep_place=True writes the sidecars
    for a video already in place without moving it. Never overwrites."""
    video, root = Path(video), Path(root)
    info = dict(info or {})
    url = url or str(info.get("webpage_url") or info.get("original_url") or "")
    when = when or _mtime(video)
    aired = when_of(info, when)
    if keep_place:
        dest = video
    else:
        wanted = Path(name or video.name)
        ext = (wanted.suffix or video.suffix).lower()
        stem = safe_name(wanted.stem, NAME_MAX - len(ext))
        target_dir = (root / stem) if folder else root   # movie-folder layout: each video in its own sub-folder
        dest = unique_path(target_dir, stem + ext, keep=video)
        target_dir.mkdir(parents=True, exist_ok=True)
        if dest.resolve() != video.resolve():
            shutil.move(str(video), str(dest))
    base = dest.with_suffix("")
    extractor = extractor or str(info.get("extractor_key") or info.get("extractor") or "")
    vid = vid or str(info.get("id") or "")
    studio = studio or site_label(url) or ""

    poster = _picture(thumb, Path(str(base) + "-poster.jpg"), info, root, url, proxy, fetch_art, vid or base.name)
    if poster is not None and poster.suffix.lower() in _IMAGE_OK:
        try:
            shutil.copy2(poster, Path(str(base) + "-fanart" + poster.suffix.lower()))  # the backdrop behind the details
        except OSError:
            pass
    info_out = _write_info(info, base, info_json, url)
    m = movie_of(info, title_of(info, dest), aired, studio, url, extractor, vid, _runtime(duration_s, info), when)
    nfo = Path(str(base) + ".nfo")
    nfo.write_text(movie_nfo(m), encoding="utf-8")
    index_add(root, extractor, vid, dest)
    return Placed(dest, nfo, poster, info_out)
