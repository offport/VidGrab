"""Thread-pool queue runner: concurrency 1-32, at most N (default 2) per site, pause/stop."""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

from ..core.model import DONE, MAX_CONCURRENCY, QUEUED, Item
from . import classify as C
from .engine import Context, process

ProcessFn = Callable[[Item, Context], Item]


class QueueRunner:
    def __init__(self, items: list[Item], ctx: Context, process_fn: ProcessFn = process,
                 on_finished: Callable[[list[Item]], None] | None = None):
        s = ctx.settings
        self.items = items
        self.ctx = ctx
        self.process_fn = process_fn
        self.on_finished = on_finished
        self.concurrency = max(1, min(MAX_CONCURRENCY, s.concurrency))
        self.per_site_default = max(1, s.per_site)
        self.site_limit: dict[str, int] = {}
        self.site_active: dict[str, int] = {}
        self.active = 0
        self.pending: list[Item] = []
        self.cv = threading.Condition()
        self.paused = threading.Event()
        self._thread: threading.Thread | None = None
        prev = ctx.on_rate_limited
        ctx.on_rate_limited = lambda site: (self._lower_site(site), prev and prev(site))

    # --- control ---
    def start(self) -> None:
        self._thread = threading.Thread(target=self._dispatch, name="vidgrab-queue", daemon=True)
        self._thread.start()

    def pause(self) -> None:
        self.paused.set()

    def resume(self) -> None:
        self.paused.clear()
        with self.cv:
            self.cv.notify_all()

    def stop(self) -> None:
        self.ctx.stop.set()
        self.resume()

    def wait(self, timeout: float | None = None) -> bool:
        if self._thread:
            self._thread.join(timeout)
            return not self._thread.is_alive()
        return True

    def run(self) -> list[Item]:
        self.start()
        self.wait()
        return self.items

    # --- internals ---
    def _lower_site(self, site: str) -> None:
        with self.cv:
            self.site_limit[site] = 1

    def _limit(self, site: str) -> int:
        return self.site_limit.get(site, self.per_site_default)

    def _order(self, pending: list[Item]) -> list[Item]:
        """Smallest first when enabled: known size, then known duration, then arrival order (stable sort)."""
        if not getattr(self.ctx.settings, "smallest_first", False):
            return pending

        def key(it: Item):
            if it.size_bytes:
                return (0, it.size_bytes)
            if it.duration_s:
                return (1, it.duration_s)
            return (2, 0)
        return sorted(pending, key=key)

    def _next(self, pending: list[Item]) -> Item | None:
        for it in self._order(pending):
            if self.site_active.get(it.site, 0) < self._limit(it.site):
                return it
        return None

    def add(self, items: list[Item]) -> None:
        """Enqueue rows while the run is going (Resume, Retry, URLs added mid-run)."""
        with self.cv:
            for it in items:
                if it not in self.items:
                    self.items.append(it)
                if it not in self.pending:
                    self.pending.append(it)
            self.cv.notify_all()

    def _work(self, item: Item) -> None:
        try:
            self.process_fn(item, self.ctx)
        except Exception as e:  # isolation even if a custom process_fn raises
            item.status, item.reason = C.FAILED, f"Failed: internal error ({type(e).__name__}: {e})"
            self.ctx._call(self.ctx.on_status, item)
        finally:
            with self.cv:
                self.active -= 1
                self.site_active[item.site] -= 1
                self.cv.notify_all()

    def _dispatch(self) -> None:
        with self.cv:
            self.pending = [i for i in self.items if i.status != DONE]  # resume skips Done items
        with ThreadPoolExecutor(max_workers=self.concurrency, thread_name_prefix="vidgrab-dl") as pool:
            with self.cv:
                # keep going while anything is queued or still running, so rows resumed, retried or added
                # meanwhile join this batch instead of waiting for the next Start
                while (self.pending or self.active > 0) and not self.ctx.stop.is_set():
                    nxt = None if self.paused.is_set() or self.active >= self.concurrency else self._next(self.pending)
                    if nxt is None:
                        self.cv.wait(0.5)
                        continue
                    self.pending.remove(nxt)
                    self.active += 1
                    self.site_active[nxt.site] = self.site_active.get(nxt.site, 0) + 1
                    pool.submit(self._work, nxt)
        for it in self.pending:  # stopped before they started
            if it.status == QUEUED:
                it.status, it.reason = "Stopped", "Stopped before it started."
        if self.on_finished:
            self.on_finished(self.items)


def summary(items: list[Item]) -> str:
    """e.g. '18 done · 2 Blocked: CAPTCHA · 1 DRM: intentionally unsupported'."""
    counts: dict[str, int] = {}
    for i in items:
        counts[i.status] = counts.get(i.status, 0) + 1
    order = sorted(counts, key=lambda k: (k != DONE, -counts[k]))
    return " · ".join(f"{counts[k]} {k.lower() if k == DONE else k}" for k in order)
