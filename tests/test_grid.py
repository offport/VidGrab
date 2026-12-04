"""Grid view layout (pure part): sections, wrapping and heights."""
from vidgrab.core.model import DONE, PAUSED, QUEUED, RUNNING, Item
from vidgrab.ui import grid as G


def _items():
    a, b, c, d, e = (Item(url=f"https://x.example/{n}") for n in range(5))
    a.status, b.status, c.status, d.status, e.status = RUNNING, QUEUED, DONE, "No video found", PAUSED
    return [a, b, c, d, e]


def test_sections_follow_status_and_keep_the_fixed_order():
    secs, _ = G.compute_layout(_items(), 1200)
    assert [s.title for s in secs] == ["Downloading", "Queued", "Done", "Needs attention"]
    assert len(secs[1].cards) == 2  # Queued + Paused


def test_cards_wrap_by_available_width():
    items = [Item(url=f"https://x.example/{n}") for n in range(7)]
    for it in items:
        it.status = DONE
    secs, h = G.compute_layout(items, 3 * (G.CARD_W + G.GAP) + 2 * G.PAD)
    xs = {r.left() for _, r in secs[0].cards}
    assert len(xs) == 3 and len(secs[0].cards) == 7
    rows = {r.top() for _, r in secs[0].cards}
    assert len(rows) == 3 and h > 3 * G.CARD_H


def test_narrow_width_still_gives_one_column_and_empty_sections_are_skipped():
    items = _items()[2:3]  # one Done row
    secs, h = G.compute_layout(items, 100)
    assert [s.title for s in secs] == ["Done"] and secs[0].cards[0][1].left() == G.PAD
    assert h >= G.SECTION_H + G.CARD_H
