# VidGrab

**Paste a pile of video links. Get the videos.**

VidGrab is a Windows app that takes any list of URLs — clean, messy, Google-wrapped, ad-stuffed — downloads every
video it can, files them neatly, and plays them in a built-in player. No accounts, no cloud, no AI. What happens on
your PC stays on your PC.

Hand it a messy list and it quietly does the boring part: unwrapping redirect links, skipping ads and GIFs, trying a
few download methods per link, and telling you in plain English when one genuinely can't be fetched. One blocked
video never stops the rest.

**[Download VidGrab for Windows](https://github.com/offport/VidGrab/releases/latest)** — unpack the zip and run `VidGrab.exe`. Nothing to install.

## See it

**During a run** — overall progress up top and every link with a live status.

![VidGrab during a run](docs/screens/during.png)

**When it's done** — each video shows its real size and resolution, each failure its reason.

![VidGrab after a run](docs/screens/after.png)

**Grid view** — the same queue as poster cards.

![VidGrab's grid view](docs/screens/grid.png)

## What you get

- 🎯 **Paste anything** — Add, Import a `.txt`, Paste, or drag links onto the window. It keeps the URLs and ignores the junk.
- 🪜 **It just tries** — a fixed sequence of download methods per link, stopping at the first that works; ads and GIFs are filtered out.
- ▶️ **A real player** — built in, with trick-play scrubbing, speed, loops, bookmarks and more (see below).
- 🖼️ **Three views** — a detailed **List**, a poster **Grid**, or **Canvas**: an infinite, zoomable wall of frames from your library.
- 📱 **Watch on your phone** — one click serves your library to a browser on your Wi-Fi (or just this PC), behind a sign-in, with a QR code to scan. Nothing can be downloaded from the page; you can star, rename and delete videos from it.
- 📺 **Watch on your TV** — the same page has a TV mode for a smart TV's browser or an Android box: sized for the screen, driven by the remote.
- 📡 **Cast to your TV** — right-click a finished video and send it to a smart TV (DLNA) or a Chromecast on your network; the PC, or your phone on the Serve page, is the remote.
- 📚 **Tidy library** — every video is filed with artwork and details, ready for [Jellyfin](https://jellyfin.org) out of the box.
- 🔒 **Private by default** — VidGrab is always incognito: it writes nothing to disk but the videos themselves, and there is no switch to turn that off. **Lock** (Ctrl+L) takes VidGrab's windows off the screen until you type the web page's user name and password; the downloads and the serving carry on untouched.
- 🙂 **Plain-English failures** — "Blocked: CAPTCHA", "Paywall/Login", "DRM"… never a cryptic stack trace.

## Install & run

### Download it

You need **Windows 10/11**, 64-bit. Nothing else.

1. Download the zip from the [latest release](https://github.com/offport/VidGrab/releases/latest) and unpack it anywhere.
2. Open the `VidGrab` folder and run `VidGrab.exe`. Keep the exe and the `_internal` folder together.

The app is not code-signed, so Windows may show "Windows protected your PC": choose **More info**, then **Run anyway**.

On first launch it fetches the official `yt-dlp` and `ffmpeg` (verified by checksum) into a `bin` folder beside it —
after that it only ever touches the pages and videos you ask for.

### Or build it yourself

You need **Python 3.12** as well (only to build — the finished app needs no Python).

```powershell
.\build.ps1          # sets up a venv, runs the tests, and builds dist\VidGrab\VidGrab.exe
```

Then run `dist\VidGrab\VidGrab.exe`.

> Prefer to run from source? After `build.ps1` has made the venv, use `.\.venv\Scripts\python -m vidgrab`.

## How to use it

1. **Add links** — click **Add URLs**, **Paste**, **Import .txt**, or drag a link / text file onto the window.
2. **It downloads** — they start right away. Pick a **Quality** in the top bar if you like (Best … 360p, or Audio only).
3. **Watch progress** — in **List**, **Grid** or **Canvas** view. Each row shows a thumbnail, title, website, status and size. Search, sort by any column, or filter by status, quality, duration or date (the **Filter** button, with removable chips).
4. **Play it** — double-click a finished video (next section).
5. **Find your files** — they land in `~\Videos\VidGrab\` by default, filed and ready for Jellyfin. Change the folder from the top-bar pill.

Right-click any row for Retry, Rename, Quality, Favorite ★, Play, Open folder, Copy URL, or Delete.

## The built-in player

Double-click a finished video (or press its ▶) to open VidGrab's player — a clean, dark, full-screen-capable window.

![VidGrab's built-in video player](docs/screens/player.png)

**Trick-play scrubbing** — hover or drag along the seek bar and a thumbnail of that exact moment pops up with its
timecode, so you can find the part you want before you jump to it.

![Trick-play thumbnail preview on the seek bar](docs/screens/player_scrub.png)

Everything it does:

- **Play / pause** — Space, `K`, or click the video
- **Skip** — `←` / `→` or `J` / `L` jump ±10 seconds
- **Scrub preview** — hover the seek bar for a thumbnail + time of that moment
- **Speed** — 0.25× to 4× from the speed button
- **Frame step** — `,` and `.` nudge one frame back / forward
- **A–B loop** — `[` sets the start, `]` the end, `\` clears — repeat any section
- **Bookmarks** — `B` drops a marker; jump back to it from the ⋮ menu
- **Chapters** — if the video has them, jump between them from the ⋮ menu
- **Aspect** — Fit / Fill / Stretch
- **Volume & mute** — `M`, the slider, and it remembers your level
- **Resume** — reopen a video in the same session and it picks up where you left off
- **Full screen** — `F` or double-click; the controls fade away and return on mouse-move
- **Pop-out** — a mini always-on-top window in the corner, to watch while you work

Can't play a file? Some codecs Windows has no decoder for. The player says so and offers **Open in system player** —
the download itself is fine.

## Watch on your phone

Click **SERVE** in the top bar: the Serve window opens with everything in one place. Press **START SERVING** and it
shows the link (click it, copy it, or point the phone's camera at the QR code), who is signed in, and a Stop button.
Open the link on your phone, sign in, and the queue is there as the same **Grid** you see on the desktop: the
Downloading / Queued / Done / Needs attention sections, the same cards (picture, quality and length badges, a
progress line while a download runs, the status chip), three card sizes on a phone (medium by default; the +/−
buttons or a pinch; a desktop browser gets the desktop's four), a trick-play preview when you hover a card with a
mouse, and on the phone a press-and-hold preview that opens where the video would resume and moves through its
frames as you slide your finger left or right (lift to keep that spot: the card then plays from it), plus the same
search, sort and filters (status, favorites, quality, length, date).

The **CANVAS** toggle shows the same infinite, draggable, pinch-zoomable wall of frames as the desktop (once you have
generated Canvas frames from the gear menu); tap a frame to play the video from that moment. Tap a finished video to
play it in a player that goes full screen properly on iPhone and Android.

The page has no download button and never shows a video's file path. It is not read-only: each video has a **more**
button (on a PC also a right click; on a TV, hold OK) to add it to your favorites, rename it or delete it. The PC
does the change, exactly as its own menu would; **Delete** removes the file from the PC's disk for good and asks
first. A long library opens at once: the page draws the first videos and more as you scroll, and shows a loading
ring until the PC's list arrives.

**Where are the videos?** If the output folder is not there, the page asks right after you sign in (and the folder
button in the tools row, or the button under an empty page, asks any time): type the path of a folder on the PC, or
browse the drives, and the videos in it appear. The sheet is the one place the page shows folder names on the PC; it
is only for a signed-in browser, like everything else.

- **Sign-in first.** In the Serve window choose a user name and a password (stored only as a salted hash); to change the password later, open Settings → Sign-in and type the current one and the new one twice (every phone then signs in again). Every
  page, picture and video needs a signed-in browser; a wrong password five times in a row locks that device out for a
  minute, then two, then four.
- **Where:** *Local network* (default: any device on this Wi-Fi or LAN, nothing from the internet; if a phone cannot
  connect, allow VidGrab in Windows Defender Firewall for private networks) or *This PC only* (to try the page in
  your own browser).
- **How:** *HTTPS with VidGrab's own certificate* (default; the phone warns once that it is not from a public
  authority, and the window shows its fingerprint so you can compare) or *HTTP* (not encrypted; the sign-in still
  applies).
- **Port 2676** unless you change it (the link ends in `:2676`); ports browsers refuse to open are rejected.
- **While serving**, the status bar shows the link and how many browsers are signed in; right-click **SERVING** for a
  quick menu (open, copy, sign everyone out, stop). New downloads appear on the phone within a second.
- Add the page to your phone's home screen and it opens like an app.

The serve set-up (sign-in, port, where, how, auto-start) is the one thing VidGrab remembers, so the phone keeps
working after a restart: it lives in `%LOCALAPPDATA%\VidGrab\serve.bin`, protected by Windows for your account, with
the password only as a salted hash. *Forget set-up…* in the Serve window removes it. The sessions live in memory and
end when you stop serving or quit.

## Watch on your TV

The page you open on your phone also runs on a television: a smart TV's own browser (Samsung, LG, Sony, Fire TV…) or
an Android / Google TV box. Open the same link there and sign in. A TV is recognised by its browser and gets **TV
mode** on its own; if yours is not, press the **TV** button in the tools row (or the *On a TV?* link on the sign-in
page), or add `?tv=1` to the link once. The choice is remembered on that device; `?tv=0` or the same button goes back.

- **Sized for the screen, not for its pixels.** The whole page scales with the screen's width, so a 720p, a 1080p and
  a 4K panel all show the same layout: four videos across by default. **−** / **+** change that (6, 5, 4 or 3
  across) and **A−** / **A+** change the size of everything, for a bigger screen or a sofa further away. A browser
  cannot know how many inches the panel is, so that last step is yours: on a 65 inch TV seen from about 3 m the
  default fits; nearer than that, try A−. Both are remembered on the TV.
- **The remote.** The arrows move a clearly framed focus between the videos and the buttons, **OK** presses,
  **Back** closes whatever is open (deep in the list it first returns to the top). Rest on a video for a moment and
  its frames play in place as a preview.
- **The player** takes the whole screen and has its own bar, since a remote cannot work a browser's video controls:
  **OK** plays / pauses, **◀ ▶** jump 10 seconds (hold to go faster) with a frame preview of where you will land,
  **▲ ▼** jump a minute, **Back** returns to the list on the video you started. The play, pause, rewind and
  fast-forward keys work too, and it resumes where you left off. A pointer remote (LG's, or a box whose browser
  shows a cursor) works as well: click the picture for the bar, click the bar to seek.
- **Canvas** works with the arrows: they move the wall one frame at a time and **OK** plays the framed moment.

Setting it up: the TV has to be on the same Wi-Fi or LAN as the PC, with *Local network* chosen in the Serve window
(and VidGrab allowed through Windows Defender Firewall for private networks). A TV browser has no camera for the QR
code, so type the link shown in the Serve window. With *HTTPS with VidGrab's own certificate* the TV warns once, as a
phone does; some TV browsers do not let you past that warning, and *HTTP* is then the one that works (the sign-in
still applies, but the connection is not encrypted, so keep it to your own network). Typing the password with a
remote is slow, but the TV stays signed in.

What plays depends on the TV's browser: MP4 (H.264 / AAC) plays everywhere; MKV, or HEVC / AV1 on an older set, may
not, and the player then says so. A current browser on an Android box plays the most; smart TVs from before about
2021 have browsers too old for the page. To push a video to the TV from the PC instead, see *Cast to your TV* below.

## Cast to your TV

No browser on the TV, no typing with a remote: right-click a finished video and pick **Cast to TV…** (or open *Cast
to a TV…* from the gear menu). The Cast window searches your network and lists what it finds:

- **DLNA** televisions: most smart TVs (Sony, Samsung, LG, Philips, Panasonic…) accept a video pushed to them.
- **Chromecast** devices: Chromecast sticks, and Android TV / Google TV boxes and sets.

Pick one, press **CAST**, and the video starts on the TV. The window is then the remote: play / pause, a time bar you
can drag, 10-second jumps, Stop, and the TV's own volume. Closing the window leaves the video playing; Stop or
quitting VidGrab ends it. Nothing extra is installed on the TV or the PC.

**From your phone.** The Serve page can do the same: open a video on the phone, tap the cast button at the top of the
player, and tap the TV. The PC sends the video (from the moment the phone was at); the phone is the remote, with the
same play / pause, time bar, volume and Stop, plus jumps of 10, 30 and 60 seconds either way and fast forward at
2×, 4× or 8×. Fast forward is a scan, as on a DVD player: the PC makes the TV jump ahead every second and a half, so
the picture skips rather than plays smoothly, and how well it keeps up depends on how fast the TV seeks. The cast
button in the page's tools row opens that remote again later, also for a cast started on the PC. Anyone signed in to
the page can start, drive or stop a cast.

- **Formats.** The TV plays the file as it is; VidGrab does not convert it. MP4 (H.264 / AAC) plays on nearly
  everything. A DLNA TV says which formats it takes, and the window warns before you cast one it does not list
  (MKV and WebM are the usual ones); a Chromecast simply reports that it could not play the file.
- **How the TV gets the video.** A TV cannot sign in to the Serve page, so a cast has its own way: while a cast
  runs, VidGrab opens one port on your home network that answers one request only: that video, under a long random
  link, to that TV's address. Anything else gets an empty "not found": no list, no other file. Stop, and the link is
  gone. Serving to a phone does not need to be on, and is not affected.
- **What that does not give.** The video crosses your home network unencrypted (every DLNA or Chromecast cast of a
  local file does), and the TV shows the video's name on screen. It only ever happens on a private home-network
  address, never over the internet. On a network you share with people you would not show the video to, use the
  browser page instead.
- **If the TV shows nothing**, Windows Defender Firewall is the usual reason: allow VidGrab on private networks
  (Windows asks the first time), or the TV cannot fetch the video. A TV that does not appear has to be on and on the
  same Wi-Fi or LAN; some need "Renderer" or casting allowed in their network settings.

## Private by default

VidGrab is always **incognito**: nothing is written to disk except the videos you download (and their Jellyfin
sidecars). No history, no settings file, no saved queue, no caches — temporary files live in one folder that's wiped
when you quit. There is no switch for it. The serve set-up is the only thing kept, and it has its own Forget button.

**Lock** (the LOCK pill, or Ctrl+L) hides every VidGrab window behind a sign-in screen that takes the web page's user
name and password, so set those up in the Serve window first. Nothing stops while it is locked: downloads run and
phones keep watching. It is a screen lock for someone walking past, not encryption.

![VidGrab's lock screen](docs/screens/lock.png)

It never bypasses CAPTCHAs, bot checks or DRM. When a site genuinely blocks a download, VidGrab reports it and moves on.

## Want the details?

The full technical story — the download ladder step by step, the Jellyfin library layout, the "organize an existing
folder" CLI, every setting, the privacy guarantees and their honest limits, and the code layout — lives in
**[ADVANCED.md](ADVANCED.md)**.

---

Built on [yt-dlp](https://github.com/yt-dlp/yt-dlp) and [ffmpeg](https://ffmpeg.org/). Fonts: Bebas Neue and Inter
(SIL Open Font License). Screenshots use [Big Buck Bunny](https://peach.blender.org/), [Sintel](https://durian.blender.org/)
and [Tears of Steel](https://mango.blender.org/) (© Blender Foundation, CC-BY 3.0).
