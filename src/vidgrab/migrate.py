"""Restructure a flat Jellyfin library into the movie-folder layout.

Each video sitting directly in the output root is moved, with every sidecar that shares its name (.nfo,
-poster.jpg, -fanart.jpg, .info.json, ...), into its own <root>/<stem>/ sub-folder. Videos that are already in a
sub-folder are left alone, so running it again is safe and incremental.

Reversible: every file move is recorded in <root>/.vidgrab/migrate-<stamp>.json, and undo() puts them back.
The Canvas manifest (<root>/frames.json) is rewritten so its videoFile paths point at the new locations - not a
single frame is re-extracted (the JPGs under .vidgrab-frames never move).

    python -m vidgrab.migrate <library>            # dry run: prints counts only, changes nothing
    python -m vidgrab.migrate <library> --apply    # do it

Confidentiality: nothing here prints a file name, title or path - only counts.
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

from .core import library
from .core.model import WORK_DIR, sidecars_of

MANIFEST_GLOB = "migrate-*.json"


@dataclass
class Move:
    video_old_rel: str
    video_new_rel: str
    files: list[tuple[Path, Path]] = field(default_factory=list)  # (src, dest) for the video + its sidecars


def plan(root: str | Path) -> list[Move]:
    """The flat videos sitting directly in <root> that should move into their own sub-folder (videos already in a
    sub-folder are skipped). Pure: touches nothing."""
    root = Path(root).resolve()
    moves: list[Move] = []
    for v in library.video_files(root):
        if v.parent.resolve() != root:
            continue  # already inside a sub-folder - leave it
        target = root / v.stem
        files = [(v, target / v.name)]
        files += [(sc, target / sc.name) for sc in sidecars_of(v)]
        moves.append(Move(v.name, f"{v.stem}/{v.name}", files))
    return moves


def _rel(root: Path, p: Path) -> str:
    try:
        return p.resolve().relative_to(root).as_posix()
    except (OSError, ValueError):
        return p.name


def _rewrite_frames(root: Path, vmap: dict[str, str], log: Callable[[str], None]) -> int:
    """Point frames.json's videoFile entries at their new paths (vmap: old rel -> new rel). Frame JPGs don't move."""
    fj = root / "frames.json"
    if not fj.is_file():
        return 0
    try:
        data = json.loads(fj.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    changed = 0
    for e in data if isinstance(data, list) else []:
        if isinstance(e, dict) and e.get("videoFile") in vmap:
            e["videoFile"] = vmap[e["videoFile"]]
            changed += 1
    if changed:
        try:
            tmp = root / "frames.json.tmp"
            tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
            tmp.replace(fj)
            log(f"frames.json: {changed} frame path(s) updated")
        except OSError:
            return 0
    return changed


def migrate(root: str | Path, apply: bool = False, log: Callable[[str], None] = print,
            is_cancelled: Callable[[], bool] = lambda: False) -> dict:
    """Move every flat video + its sidecars into its own folder. apply=False is a dry run (counts only, no changes).
    Returns {videos, moved, files, skipped, frames}. Never overwrites: a video whose destination already holds a
    same-named file is skipped untouched."""
    root = Path(root).resolve()
    moves = plan(root)
    moved_pairs: list[tuple[str, str]] = []  # (old rel, new rel) of every file actually moved, for the manifest
    vmap: dict[str, str] = {}
    moved_videos = skipped = 0
    for mv in moves:
        if is_cancelled():
            break
        clash = [d for (s, d) in mv.files if d.exists() and d.resolve() != s.resolve()]
        if clash:
            skipped += 1
            continue
        if not apply:
            moved_videos += 1
            continue
        target = (root / mv.video_new_rel).parent
        done_here: list[tuple[Path, Path]] = []
        try:
            target.mkdir(parents=True, exist_ok=True)
            for s, d in mv.files:
                if s.resolve() != d.resolve():
                    s.rename(d)  # same volume -> atomic
                    done_here.append((s, d))
        except OSError:
            for s, d in reversed(done_here):  # roll this video back, leave the rest of the run intact
                try:
                    d.rename(s)
                except OSError:
                    pass
            skipped += 1
            log("a video was skipped (move error, rolled back)")
            continue
        for s, d in done_here:
            moved_pairs.append((_rel(root, s), _rel(root, d)))
        vmap[mv.video_old_rel] = mv.video_new_rel
        moved_videos += 1

    frames = 0
    if apply and moved_pairs:
        frames = _rewrite_frames(root, vmap, log)
        try:
            wd = root / WORK_DIR
            wd.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            (wd / f"migrate-{stamp}.json").write_text(
                json.dumps({"when": stamp, "moves": moved_pairs, "frames_rewritten": frames}, indent=1),
                encoding="utf-8")
        except OSError:
            log("WARNING: could not write the undo manifest")
    return {"videos": len(moves), "moved": moved_videos, "files": len(moved_pairs), "skipped": skipped,
            "frames": frames}


def undo(root: str | Path, manifest: str | Path, log: Callable[[str], None] = print) -> int:
    """Reverse a migration from its manifest: move every file back and update frames.json. Returns files restored."""
    root = Path(root).resolve()
    data = json.loads(Path(manifest).read_text(encoding="utf-8"))
    pairs = data.get("moves", [])
    vmap = {}
    restored = 0
    for old_rel, new_rel in reversed(pairs):
        src, dst = root / new_rel, root / old_rel
        if src.exists() and not dst.exists():
            try:
                dst.parent.mkdir(parents=True, exist_ok=True)
                src.rename(dst)
                restored += 1
                if src.suffix.lower() in library.VIDEO_EXT:
                    vmap[new_rel] = old_rel
            except OSError:
                pass
    # drop the now-empty movie folders and point frames.json back
    for _, new_rel in pairs:
        d = (root / new_rel).parent
        try:
            if d != root and d.is_dir() and not any(d.iterdir()):
                d.rmdir()
        except OSError:
            pass
    _rewrite_frames(root, vmap, log)
    return restored


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(prog="vidgrab.migrate", description="Restructure a flat library into movie folders.")
    ap.add_argument("library", help="the library root (the videos' output folder)")
    ap.add_argument("--apply", action="store_true", help="actually move files (omit for a dry run)")
    ap.add_argument("--undo", help="path to a migrate-*.json manifest to reverse instead")
    a = ap.parse_args(argv)
    root = Path(a.library)
    if not root.is_dir():
        print("ERROR: library folder not available")
        return 2
    if a.undo:
        n = undo(root, a.undo)
        print(f"undo: {n} file(s) restored")
        return 0
    res = migrate(root, apply=a.apply)
    print(("APPLIED" if a.apply else "DRY RUN") + ":",
          f"{res['moved']} video(s) -> own folders, {res['files']} file(s) moved, "
          f"{res['skipped']} skipped, {res['frames']} frame path(s) updated"
          f" (of {res['videos']} flat video(s) found)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
