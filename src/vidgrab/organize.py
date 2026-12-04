"""Organize an output folder for Jellyfin (core/jellyfin.py), safely and re-runnably.

    python -m vidgrab.organize ROOT                  dry run: print the plan, write ROOT/.vidgrab/plan.csv, touch nothing
    python -m vidgrab.organize ROOT --apply          do it; append every old -> new path to ROOT/.vidgrab/manifest.csv
    python -m vidgrab.organize ROOT --undo           move everything the manifest lists back where it was
    python -m vidgrab.organize ROOT --urls LIST.csv  fetch .info.json + thumbnail (never the video) for files listed
                                                     as "path,url"; failures go to ROOT/.vidgrab/fetch-failures.csv
    --layout flat (default) | shows                  the target layout, see core/jellyfin.py

What happens to each video under ROOT (every folder except hidden ones and the system's):
  - already in the target layout: left alone; its .nfo is written if missing
  - flat: a real video goes straight into ROOT under its own name (a video filed under a show earlier gets its
    original name back, from the manifest) with a movie .nfo, -poster.jpg, -fanart.jpg and its .info.json;
    without metadata the file name is the title and the file's date the premiere date
  - shows: a real video goes under its uploader's show and its upload year; without metadata under _Unsorted
  - not a video (unreadable) or a preview clip (under 10 s and 2 MB): moved to .vidgrab/leftovers/, nothing deleted
  - a second copy of the same video (same id and size): moved to .vidgrab/leftovers/duplicates/
Originals are never deleted. The only files removed are ones this tool wrote itself (an old episode .nfo, a show's
tvshow.nfo / poster.jpg) once nothing refers to them any more. A run skips what an earlier run already did.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .core import bins, favorites, jellyfin as J, metadata
from .core.library import SKIP_SUFFIX, VIDEO_EXT
from .core.model import LAYOUT_FLAT, LAYOUT_SHOWS
from .sniff import probe

EXTRA_EXT = {".unknown_video", ".flv", ".wmv", ".mpg", ".mpeg", ".3gp", ".f4v", ".ogv"}
SYSTEM_DIRS = {"$RECYCLE.BIN", "System Volume Information"}
LEFTOVERS = "leftovers"
PREVIEW_S, PREVIEW_BYTES = 10, 2_000_000
MOVE, LEFTOVER, DUPLICATE, SKIP, NFO, REMOVED = "move", "leftover", "duplicate", "skip", "nfo", "removed"
SHOW_FILES = {"tvshow.nfo", "poster.jpg", "fanart.jpg"}  # what the shows layout writes per show folder
IMAGE_SUFFIXES = ("-thumb.jpg", ".jpg", ".jpeg", ".webp", ".png", "-thumb.webp", "-thumb.png", "-poster.jpg", ".avif", ".gif")


@dataclass
class Entry:
    path: Path
    rel: Path
    size: int
    mtime: datetime
    duration_s: float | None
    resolution: str
    info: dict | None
    info_json: Path | None
    thumb: Path | None
    vid: str
    extractor: str
    origin: str = ""           # the path the file had before an earlier run moved it (from the manifest), or ""
    action: str = ""
    why: str = ""
    dest: J.Destination | None = None   # shows layout
    dest_path: Path | None = None
    studio: str = ""
    when: datetime | None = None        # upload date (the file's date when unknown)

    @property
    def folder(self) -> str:
        return self.rel.parts[0] if len(self.rel.parts) > 1 else ""

    @property
    def source(self) -> str:
        if not self.info:
            return "file name"
        return "info+page" if self.info.get("vidgrab_page_fields") else "info"

    @property
    def in_shows(self) -> bool:
        return bool(J.EP_RE.match(self.path.stem) and J.SEASON_RE.match(self.path.parent.name))


def _log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def _walk(root: Path) -> list[Path]:
    out: list[Path] = []
    exts = VIDEO_EXT | EXTRA_EXT
    for dp, dns, fns in os.walk(root):
        dns[:] = sorted(d for d in dns if not d.startswith((".", "$")) and d not in SYSTEM_DIRS)
        for fn in sorted(fns):
            p = Path(dp) / fn
            if p.suffix.lower() in exts and not fn.lower().endswith(SKIP_SUFFIX):
                out.append(p)
    return out


def _sidecars(p: Path) -> tuple[Path | None, Path | None]:
    base = str(p.with_suffix(""))
    info = Path(base + ".info.json")
    thumb = next((c for c in (Path(base + e) for e in IMAGE_SUFFIXES) if c.is_file()), None)
    return (info if info.is_file() else None), thumb


def _nfo_of(p: Path) -> Path:
    return Path(str(p.with_suffix("")) + ".nfo")


def _load_info(p: Path | None) -> dict | None:
    if not p:
        return None
    try:
        d = json.loads(p.read_text(encoding="utf-8", errors="replace"))
        return d if isinstance(d, dict) and d else None
    except (OSError, ValueError):
        return None


def _manifest(root: Path) -> Path:
    return J.work_dir(root) / "manifest.csv"


def _manifest_rows(root: Path) -> list[dict]:
    p = _manifest(root)
    if not p.is_file():
        return []
    with p.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def _origins(root: Path) -> dict[str, str]:
    """new path (lower-cased) -> the path the file had first, following the manifest's moves."""
    first: dict[str, str] = {}
    for r in _manifest_rows(root):
        if r.get("action") not in (MOVE, LEFTOVER, DUPLICATE) or not r.get("old") or not r.get("new"):
            continue
        old, new = r["old"], r["new"]
        first[new.lower()] = first.pop(old.lower(), old)
    return first


def _entry(root: Path, p: Path, origins: dict[str, str]) -> Entry:
    info_json, thumb = _sidecars(p)
    info = _load_info(info_json)
    st = p.stat()
    pr = probe.verify_file(p, min_duration_s=1, allow_short=True)
    vid = str((info or {}).get("id") or "")
    if not vid:
        m = J._ID_SUFFIX.search(p.stem)
        vid = m.group(0).strip()[1:-1] if m else ""
    ex = str((info or {}).get("extractor_key") or (info or {}).get("extractor") or "")
    return Entry(p, p.relative_to(root), st.st_size, datetime.fromtimestamp(st.st_mtime),
                 pr.duration_s if pr.ok else None, pr.resolution if pr.ok else "", info, info_json, thumb, vid, ex,
                 origin=origins.get(str(p).lower(), ""))


def _studio_for(e: Entry, root: Path) -> str:
    url = str((e.info or {}).get("webpage_url") or "")
    if url:
        return J.site_label(url)
    folder = ""
    if e.origin:
        try:
            parts = Path(e.origin).relative_to(root).parts
            folder = parts[0] if len(parts) > 1 else ""
        except ValueError:
            folder = ""
    folder = folder or (e.folder if not e.in_shows else "")
    if folder and "." in folder:
        return J.site_label("https://" + folder)
    return folder if folder not in ("", J.UNSORTED) else ""


def _flat_name(e: Entry) -> str:
    """The name a video gets in the flat layout: the one it was downloaded with when the manifest knows it, else the
    episode title plus id for a video filed under a show, else its current name."""
    if e.origin:
        return Path(e.origin).name
    if e.in_shows:
        title = J.title_of(e.info, e.path) if e.info else J.title_from_name(e.path)
        return (f"{title} [{e.vid}]" if e.vid else title) + e.path.suffix.lower()
    return e.path.name


def plan(root: Path | str, layout: str = LAYOUT_FLAT, workers: int = 6) -> list[Entry]:
    """Decide what to do with every video under root. Touches nothing."""
    root = Path(root)
    origins = _origins(root)
    paths = _walk(root)
    with ThreadPoolExecutor(max(1, workers)) as pool:
        entries = list(pool.map(lambda p: _entry(root, p, origins), paths))
    for e in entries:
        in_target = (e.path.parent == root) if layout == LAYOUT_FLAT else (
            e.in_shows and e.path.parent.parent.parent == root and e.path.parent.parent.name == J.EP_RE.match(e.path.stem).group("show"))
        if in_target:
            e.action, e.why = (SKIP, "already in place") if _nfo_of(e.path).is_file() else (NFO, "in place, .nfo missing")
            e.studio = _studio_for(e, root)
            e.when = J.when_of(e.info, e.mtime)
            continue
        if e.duration_s is None or not e.resolution:
            e.action, e.why = LEFTOVER, "not a playable video"
        elif e.duration_s < PREVIEW_S and e.size < PREVIEW_BYTES:
            e.action, e.why = LEFTOVER, f"a preview clip ({e.duration_s:.0f} s, {e.size // 1024} KB), not a video"
        if e.action:
            e.dest_path = root / J.WORK / LEFTOVERS / e.rel
            continue
        e.action = MOVE
        e.studio = _studio_for(e, root)
        e.when = J.when_of(e.info, e.mtime)
    # second copies (same id and size): the one with metadata is kept, then the one with a picture, then the first
    groups_by_id: dict[tuple[str, int], list[Entry]] = {}
    for e in entries:
        if e.action == MOVE and e.vid:
            groups_by_id.setdefault((e.vid, e.size), []).append(e)
    for copies in groups_by_id.values():
        if len(copies) < 2:
            continue
        keeper = max(copies, key=lambda x: (x.info is not None, x.thumb is not None, -copies.index(x)))
        for e in copies:
            if e is not keeper:
                e.action, e.why = DUPLICATE, f"same id and size as {keeper.rel}"
                e.dest_path = root / J.WORK / LEFTOVERS / "duplicates" / e.rel
    if layout == LAYOUT_SHOWS:
        # episode numbers: per show and season, existing numbers first, then the batch in upload order
        groups: dict[tuple[str, int], list[Entry]] = {}
        for e in entries:
            if e.action == MOVE:
                e.dest = J.destination(e.path, e.info, root, when=e.mtime, number=0)
                groups.setdefault((e.dest.show, e.dest.season), []).append(e)
        for (show, season), group in groups.items():
            n = J.next_number(root / show / f"Season {season}", show)
            for e in sorted(group, key=lambda x: (x.dest.when, x.vid, x.rel.name)):
                e.dest = J.destination(e.path, e.info, root, when=e.mtime, number=n, show=show)
                e.dest_path = e.dest.path(root)
                n = e.dest.number + 1
    else:
        taken = {p.name.lower() for p in root.iterdir() if p.is_file()}
        for e in sorted((x for x in entries if x.action == MOVE), key=lambda x: (x.when or x.mtime, x.rel.name)):
            name = _flat_name(e)
            dest = J.unique_path(root, name)
            n = 1
            while dest.name.lower() in taken:
                n += 1
                dest = root / f"{Path(name).stem} ({n}){Path(name).suffix}"
            taken.add(dest.name.lower())
            e.dest_path = dest
    return entries


# --- output ----------------------------------------------------------------------------------------------------
def _rel(root: Path, p: Path | None) -> str:
    if p is None:
        return ""
    try:
        return str(p.relative_to(root))
    except ValueError:
        return str(p)


def plan_rows(root: Path, entries: list[Entry]) -> list[dict]:
    rows = []
    for e in entries:
        d = e.dest
        rows.append({
            "action": e.action, "from": str(e.rel), "to": _rel(root, e.dest_path),
            "show": d.show if d else "", "season": d.season if d else "", "episode": d.number if d else "",
            "title": d.title if d else (J.title_of(e.info, e.dest_path or e.path) if e.action in (MOVE, NFO) else ""),
            "premiered": e.when.strftime("%Y-%m-%d") if e.when else "",
            "metadata": e.source if e.action in (MOVE, NFO) else "", "why": e.why,
            "size_mb": round(e.size / 1e6, 1), "duration_s": "" if e.duration_s is None else round(e.duration_s),
            "resolution": e.resolution, "id": e.vid, "extractor": e.extractor, "studio": e.studio,
        })
    return rows


def write_plan(root: Path, entries: list[Entry]) -> Path:
    wd = J.work_dir(root)
    wd.mkdir(parents=True, exist_ok=True)
    out = wd / "plan.csv"
    rows = plan_rows(root, entries)
    with out.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()) if rows else ["action"])
        w.writeheader()
        w.writerows(rows)
    return out


def print_plan(root: Path, entries: list[Entry], layout: str = LAYOUT_FLAT) -> None:
    root = Path(root)
    for e in entries:
        if e.action == SKIP:
            continue
        if e.action == MOVE:
            when = e.when.strftime("%Y-%m-%d") if e.when else "?"
            print(f"MOVE      {e.rel}\n       -> {_rel(root, e.dest_path)}   (premiered {when}, metadata: {e.source})")
        elif e.action == NFO:
            print(f"NFO       {e.rel}   ({e.why})")
        else:
            print(f"{e.action.upper():9} {e.rel}\n       -> {_rel(root, e.dest_path)}   ({e.why})")
    counts = {a: sum(1 for e in entries if e.action == a) for a in (MOVE, NFO, LEFTOVER, DUPLICATE, SKIP)}
    print()
    if layout == LAYOUT_SHOWS:
        shows: dict[str, dict] = {}
        for e in entries:
            if e.action == MOVE and e.dest is not None:
                s = shows.setdefault(e.dest.show, {"n": 0, "seasons": set()})
                s["n"] += 1
                s["seasons"].add(e.dest.season)
        print(f"{'show':40} {'videos':>6}  seasons")
        for show, s in sorted(shows.items(), key=lambda kv: (-kv[1]['n'], kv[0].lower())):
            print(f"{show[:40]:40} {s['n']:>6}  {', '.join(str(y) for y in sorted(s['seasons']))}")
        print()
        print(f"{counts[MOVE]} to file into {len(shows)} show(s) · {counts[NFO]} .nfo to write · {counts[LEFTOVER]} leftover(s) · "
              f"{counts[DUPLICATE]} duplicate(s) · {counts[SKIP]} already in place")
    else:
        froms: dict[str, int] = {}
        for e in entries:
            if e.action == MOVE:
                froms[e.folder or "."] = froms.get(e.folder or ".", 0) + 1
        print(f"{'from folder':40} {'videos':>6}")
        for k, v in sorted(froms.items(), key=lambda kv: (-kv[1], kv[0].lower())):
            print(f"{k[:40]:40} {v:>6}")
        print()
        with_meta = sum(1 for e in entries if e.action == MOVE and e.info)
        print(f"{counts[MOVE]} to move into {root} ({with_meta} with metadata, {counts[MOVE] - with_meta} with the file "
              f"name as title) · {counts[NFO]} .nfo to write · {counts[LEFTOVER]} leftover(s) · {counts[DUPLICATE]} "
              f"duplicate(s) · {counts[SKIP]} already in place")


# --- apply / undo ----------------------------------------------------------------------------------------------
def _append_manifest(root: Path, rows: list[dict]) -> None:
    p = _manifest(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    new = not p.exists() or p.stat().st_size == 0
    with p.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["time", "action", "old", "new", "extra"])
        if new:
            w.writeheader()
        w.writerows(rows)


def _move(src: Path, dest: Path) -> Path:
    final = J.unique_path(dest.parent, dest.name)
    final.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(final))
    return final


def _prune(root: Path, dirs: set[Path], now: str) -> tuple[list[Path], list[dict]]:
    """Remove the folders a run emptied, and show folders left with nothing but the files this tool wrote
    (tvshow.nfo, poster.jpg, fanart.jpg). Never the root or the work folder. Returns (removed dirs, manifest rows)."""
    gone: list[Path] = []
    rows: list[dict] = []
    todo: set[Path] = set()
    for d in dirs:
        for q in (d, d.parent):
            if q != root and q.is_dir() and J.WORK not in q.parts and root in q.parents:
                todo.add(q)
    for d in sorted(todo, key=lambda p: -len(p.parts)):
        try:
            left = list(d.iterdir())
            if any(q.is_dir() for q in left):
                continue
            if left and all(q.name in SHOW_FILES for q in left) and J.SEASON_RE.match(d.name) is None:
                for q in left:
                    q.unlink()
                    rows.append({"time": now, "action": REMOVED, "old": str(q), "new": "", "extra": "{}"})
                left = []
            if not left:
                d.rmdir()
                gone.append(d)
        except OSError:
            pass
    return gone, rows


def apply(root: Path | str, entries: list[Entry], layout: str = LAYOUT_FLAT, fetch_art: bool = True,
          proxy: str | None = None, log=_log) -> dict:
    root = Path(root)
    rows: list[dict] = []
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    fav = favorites.Favorites(root)
    renamed: dict[str, str] = {}
    touched: set[Path] = set()
    done = {MOVE: 0, NFO: 0, LEFTOVER: 0, DUPLICATE: 0}
    errors: list[str] = []
    for e in entries:
        try:
            if e.action in (MOVE, NFO):
                keep = e.action == NFO
                old_nfo = _nfo_of(e.path) if not keep and _nfo_of(e.path).is_file() else None
                if layout == LAYOUT_SHOWS:
                    placed = J.place(e.path, e.info, root, thumb=e.thumb, info_json=e.info_json, when=e.mtime,
                                     number=e.dest.number if e.dest else None, show=e.dest.show if e.dest else "",
                                     studio=e.studio, extractor=e.extractor, vid=e.vid, duration_s=e.duration_s,
                                     fetch_art=fetch_art, proxy=proxy, keep_place=keep)
                else:
                    placed = J.place_flat(e.path, e.info, root, name=e.dest_path.name if e.dest_path else None,
                                          thumb=e.thumb, info_json=e.info_json, when=e.mtime, studio=e.studio,
                                          extractor=e.extractor, vid=e.vid, duration_s=e.duration_s,
                                          fetch_art=fetch_art, proxy=proxy, keep_place=keep)
                if old_nfo is not None and old_nfo.is_file() and old_nfo.resolve() != placed.nfo.resolve():
                    old_nfo.unlink()  # the episode entry of the old name, written by an earlier run
                images = [str(q) for q in J.sidecars_of(placed.video) if q.suffix.lower() != ".nfo"
                          and not q.name.lower().endswith(".info.json")]
                extra = {"nfo": str(placed.nfo), "nfo_old": str(old_nfo) if old_nfo else "",
                         "thumb_old": str(e.thumb) if e.thumb else "", "images_new": images,
                         "info_old": str(e.info_json) if e.info_json else "",
                         "info_new": str(placed.info_json) if placed.info_json else ""}
                rows.append({"time": now, "action": e.action, "old": str(e.path), "new": str(placed.video),
                             "extra": json.dumps(extra)})
                if not keep:
                    renamed[e.path.name] = placed.video.name
                    touched.add(e.path.parent)
                    log(f"filed  {e.rel}  ->  {_rel(root, placed.video)}")
                done[e.action] += 1
            elif e.action in (LEFTOVER, DUPLICATE) and e.dest_path is not None:
                final = _move(e.path, e.dest_path)
                moved = {}
                for sc in [e.info_json, e.thumb] + ([_nfo_of(e.path)] if _nfo_of(e.path).is_file() else []):
                    if sc and sc.is_file():
                        moved[str(sc)] = str(_move(sc, final.parent / sc.name))
                rows.append({"time": now, "action": e.action, "old": str(e.path), "new": str(final),
                             "extra": json.dumps({"sidecars": moved, "why": e.why})})
                touched.add(e.path.parent)
                done[e.action] += 1
                log(f"{e.action:9} {e.rel}  ->  {_rel(root, final)}  ({e.why})")
        except Exception as ex:  # one file must not stop the run
            errors.append(f"{e.rel}: {type(ex).__name__}: {ex}")
            log(f"ERROR  {e.rel}: {type(ex).__name__}: {ex}")
    pruned, prune_rows = _prune(root, touched, now)
    rows += prune_rows
    if rows:
        _append_manifest(root, rows)
    if renamed and fav.path.is_file():  # starred videos keep their star under the new name
        for old, new in renamed.items():
            fav.rename(old, new)
    return {"done": done, "errors": errors, "pruned": pruned, "manifest": _manifest(root)}


def undo(root: Path | str, log=_log) -> dict:
    """Move every manifest entry back (newest first) and remove the files this tool wrote for them."""
    root = Path(root)
    p = _manifest(root)
    if not p.is_file():
        return {"undone": 0, "errors": ["no manifest"]}
    rows = _manifest_rows(root)
    undone, errors = 0, []
    emptied: set[Path] = set()
    for r in reversed(rows):
        try:
            extra = json.loads(r.get("extra") or "{}")
        except ValueError:
            extra = {}
        old, new = Path(r["old"]), Path(r["new"] or r["old"])
        try:
            if r["action"] in (MOVE, LEFTOVER, DUPLICATE) and new.is_file() and not (old.exists() and old != new):
                if old != new:
                    old.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(new), str(old))
                    emptied.add(new.parent)
                for k_new, k_old in (("thumb_new", "thumb_old"), ("info_new", "info_old")):
                    a, b = extra.get(k_new), extra.get(k_old)
                    if a and Path(a).is_file() and Path(a) != Path(b or ""):
                        if b:
                            Path(b).parent.mkdir(parents=True, exist_ok=True)
                            shutil.move(a, b)
                        else:
                            Path(a).unlink()
                for a in extra.get("images_new") or []:
                    if Path(a).is_file():
                        if extra.get("thumb_old") and not Path(extra["thumb_old"]).exists() and a.lower().endswith(
                                ("-poster.jpg", "-thumb.jpg", "-poster.webp", "-thumb.webp", "-poster.png", "-thumb.png")):
                            Path(extra["thumb_old"]).parent.mkdir(parents=True, exist_ok=True)
                            shutil.move(a, extra["thumb_old"])
                        else:
                            Path(a).unlink()
                for a, b in (extra.get("sidecars") or {}).items():
                    if Path(b).is_file() and not Path(a).exists():
                        shutil.move(b, a)
                undone += 1
                log(f"back   {_rel(root, new)}  ->  {_rel(root, old)}")
            if extra.get("nfo") and Path(extra["nfo"]).is_file() and r["action"] in (MOVE, NFO):
                Path(extra["nfo"]).unlink()
                emptied.add(Path(extra["nfo"]).parent)
        except OSError as ex:
            errors.append(f"{new}: {ex}")
    _prune(root, emptied, datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    try:
        p.rename(p.with_name(f"manifest-undone-{datetime.now():%Y%m%d-%H%M%S}.csv"))
    except OSError:
        pass
    return {"undone": undone, "errors": errors}


# --- metadata fetch (no video) ---------------------------------------------------------------------------------
def fetch_one(root: Path, path: Path, url: str, proxy: str | None = None, timeout: int = 120) -> str:
    """Write <stem>.info.json and <stem>.jpg next to an existing video from its page URL. Returns '' or the error."""
    if not path.is_file():
        return "file missing"
    if Path(str(path.with_suffix("")) + ".info.json").is_file():
        return ""
    stem = path.stem.replace("%", "%%")
    base = [str(bins.tool("yt-dlp")), "--ignore-config", "--no-cache-dir", "--no-plugin-dirs", "--no-playlist",
            "--no-warnings", "--no-progress", "--skip-download", "--write-info-json", "--write-thumbnail",
            "--convert-thumbnails", "jpg", "--ffmpeg-location", str(bins.bin_dir()), "--encoding", "utf-8",
            "--windows-filenames", "-P", f"home:{path.parent}", "-o", f"{stem}.%(ext)s"]
    if proxy:
        base += ["--proxy", proxy]
    err = ""
    for extra in ([], ["--impersonate", "chrome"]):
        try:
            r = subprocess.run(base + extra + ["--", url], capture_output=True, text=True, timeout=timeout,
                               encoding="utf-8", errors="replace", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired:
            err = "timeout"
            continue
        if r.returncode == 0:
            err = ""
            break
        lines = [l for l in (r.stderr + r.stdout).splitlines() if l.startswith("ERROR")]
        err = (lines[-1] if lines else f"yt-dlp exit {r.returncode}")[:200]
        if not any(k in err for k in ("403", "Cloudflare", "429", "Forbidden", "Unsupported URL", "Unable to download")):
            break
    info_p = Path(str(path.with_suffix("")) + ".info.json")
    info = _load_info(info_p if info_p.is_file() else None)
    if info is None:
        # yt-dlp has no extractor for this page: the page itself may still name title, uploader and date
        pg = metadata.PageMeta()
        try:
            from .sniff import fetch as F
            got = F.fetch_page(url, F.origin_of(url), timeout=20, session=F.new_session(proxy))
            if not got.error and got.ok and got.content_type.startswith(("text/html", "application/xhtml")):
                pg = metadata.from_html(got.text, got.url)
        except Exception:
            pass
        if not pg:
            return err or "the page gave no metadata"
        info = {"id": path.stem[path.stem.rfind("[") + 1:-1] if path.stem.endswith("]") else path.stem,
                "extractor": "page", "extractor_key": "page", "webpage_url": url}
        metadata.fill(info, pg)
        info_p.write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
        err = ""
    else:
        info.setdefault("webpage_url", url)
        if metadata.enrich(info, url, proxy):
            info_p.write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    if not any(Path(str(path.with_suffix("")) + e).is_file() for e in (".jpg", ".webp", ".png")):
        alt = J.thumbnail_url(info)  # a plain image (yt-dlp may have left an .avif that ffmpeg could not convert)
        if alt:
            metadata.download_image(alt, Path(str(path.with_suffix("")) + ".jpg"), url, proxy)
    return err


def read_url_list(csv_path: Path) -> list[tuple[str, str]]:
    pairs = []
    with Path(csv_path).open(encoding="utf-8-sig", newline="") as f:
        for row in csv.reader(f):
            if len(row) < 2 or not row[1].strip().lower().startswith(("http://", "https://")):
                continue
            pairs.append((row[0].strip(), row[1].strip()))
    return pairs


def fetch_all(root: Path | str, pairs: list[tuple[str, str]], proxy: str | None = None, workers: int = 3,
              log=_log) -> dict:
    root = Path(root)
    failures: list[tuple[str, str, str]] = []
    ok = 0

    def one(pair):
        rel, url = pair
        p = Path(rel) if Path(rel).is_absolute() else root / rel
        try:
            return rel, url, fetch_one(root, p, url, proxy)
        except Exception as ex:
            return rel, url, f"{type(ex).__name__}: {ex}"

    with ThreadPoolExecutor(max(1, workers)) as pool:
        for rel, url, err in pool.map(one, pairs):
            if err:
                failures.append((rel, url, err))
                log(f"FAILED {rel}: {err}")
            else:
                ok += 1
                log(f"ok     {rel}")
    if failures:
        fp = J.work_dir(root) / "fetch-failures.csv"
        fp.parent.mkdir(parents=True, exist_ok=True)
        with fp.open("w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(["path", "url", "error"])
            w.writerows(failures)
    return {"ok": ok, "failed": len(failures)}


# --- CLI -------------------------------------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="vidgrab.organize", description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("root", type=Path, help="the output folder (the Jellyfin library folder)")
    ap.add_argument("--apply", action="store_true", help="do it (default: dry run)")
    ap.add_argument("--undo", action="store_true", help="move everything in the manifest back")
    ap.add_argument("--layout", choices=[LAYOUT_FLAT, LAYOUT_SHOWS], default=LAYOUT_FLAT,
                    help="flat: every video in the folder with a movie .nfo (default); shows: Uploader/Season/episode")
    ap.add_argument("--urls", type=Path, help="CSV of 'path,url': fetch metadata + thumbnail for these files first")
    ap.add_argument("--no-art", action="store_true", help="do not fetch pictures over the network")
    ap.add_argument("--proxy")
    ap.add_argument("--workers", type=int, default=3, help="parallel metadata fetches")
    a = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    root = a.root.resolve()
    if not root.is_dir():
        ap.error(f"{root} is not a folder")
    if a.undo:
        r = undo(root)
        print(f"undone: {r['undone']}" + (f" · errors: {len(r['errors'])}" if r["errors"] else ""))
        return 1 if r["errors"] else 0
    if a.urls:
        pairs = read_url_list(a.urls)
        r = fetch_all(root, pairs, a.proxy, a.workers)
        print(f"metadata fetched for {r['ok']} file(s), {r['failed']} failed" +
              (f" (see {J.work_dir(root) / 'fetch-failures.csv'})" if r["failed"] else ""))
    entries = plan(root, a.layout)
    out = write_plan(root, entries)
    if not a.apply:
        print_plan(root, entries, a.layout)
        print(f"\nDry run: nothing was moved. The full plan is in {out}. Add --apply to do it.")
        return 0
    r = apply(root, entries, a.layout, fetch_art=not a.no_art, proxy=a.proxy)
    d = r["done"]
    print(f"filed {d[MOVE]} · nfo written {d[NFO]} · leftovers {d[LEFTOVER]} · duplicates {d[DUPLICATE]} · "
          f"empty folders removed {len(r['pruned'])} · manifest {r['manifest']}")
    for err in r["errors"]:
        print("ERROR", err)
    return 1 if r["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
