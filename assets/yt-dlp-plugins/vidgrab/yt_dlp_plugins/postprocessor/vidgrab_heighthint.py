"""VidGrab's yt-dlp plugin: fill in a format's height from its name when the extractor left it unknown.

Loaded by every yt-dlp run VidGrab starts (--plugin-dirs <this tree> --use-postprocessor
VidGrabHeightHint:when=pre_process). It is plain Python that yt-dlp.exe imports; it is not part of the
VidGrab package and must not import anything from it.

Why: some sites' extractors return formats whose height is None although the file name carries it
('...-1080p_60fps.mp4' where the site's extractor only reads '-1080p.mp4'). yt-dlp ranks an unknown
resolution below any known one, so "best" hands over the 240p file next to a 1080p one. yt-dlp sorts the
formats before the pre_process hook runs, so after filling in the heights the list is sorted again; the
format selector ('best', 'height<=720') then sees the real heights.

Only the heights video sites actually use are recognised, and only as a whole token ('720p', not '1720p'
or '720px'); 'WxH' in a name gives both width and height. A known height is never changed.
"""
import re

from yt_dlp.postprocessor.common import PostProcessor

_TAG = re.compile(r'(?<![0-9])(144|240|360|480|540|720|1080|1440|2160|4320)[pP](?![0-9A-Za-z])')
_DIMS = re.compile(r'(?<![0-9])([1-9][0-9]{2,3})[xX]([1-9][0-9]{2,3})(?![0-9])')


def hint(text):
    """(width, height) read from a format id, note or URL; (None, None) when it carries no resolution."""
    if not text:
        return None, None
    m = _DIMS.search(text)
    if m and 144 <= int(m.group(2)) <= 4320:
        return int(m.group(1)), int(m.group(2))
    hits = [int(x) for x in _TAG.findall(text)]
    return (None, max(hits)) if hits else (None, None)


def fill_heights(formats):
    """Set height (and width when the name has it) on the formats that lack one; returns how many were filled."""
    filled = 0
    for f in formats or []:
        if f.get('height') or f.get('vcodec') == 'none':
            continue
        for text in (f.get('format_id'), f.get('format_note'), f.get('url')):
            w, h = hint(text)
            if h:
                f['height'] = h
                if w and not f.get('width'):
                    f['width'] = w
                f['resolution'] = f'{f["width"]}x{h}' if f.get('width') else f'{h}p'
                filled += 1
                break
    return filled


class VidGrabHeightHintPP(PostProcessor):
    def run(self, info):
        n = fill_heights(info.get('formats'))
        if n:
            self.to_screen(f'Filled in the height of {n} format(s) from their names')
            self._downloader.sort_formats(info)  # yt-dlp sorted before this hook ran; sort again with real heights
        return [], info
