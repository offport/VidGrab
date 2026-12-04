"""Ladder step 4: pure-Python page sniff with ad/GIF protection.

Flow (see docs/PLAN.md "Download ladder" step 4 and "Ad / GIF protection"):
fetch the page -> detect walls (CAPTCHA / Cloudflare / login) -> collect candidates
(<video>/<source>, og:video, twitter:player:stream, JSON-LD, media regex, script blobs,
iframe embeds) -> reject ads/GIFs with a logged reason -> rank -> download (HTTP Range or
ffmpeg for HLS/DASH) -> verify with ffprobe -> move into the output folder.
"""
from .step import STEP_SNIFF, sniff

__all__ = ["STEP_SNIFF", "sniff"]
