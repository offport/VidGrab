# VidGrab — the technical details

This is the in-depth companion to the [README](README.md). It covers how VidGrab actually works: the build, every
feature in full, the download ladder, the Jellyfin library layout, the player internals, incognito mode and its
honest limits, and the code layout.

VidGrab is deterministic and private: no AI, no accounts, no cloud services. The only network traffic is the pages
and videos you asked for, plus a one-time fetch of the official yt-dlp and ffmpeg binaries. Given a messy list (many
links are Google `/url?q=` wrappers, some sites are not supported by yt-dlp, some pages are full of ads and GIFs), it
works through a fixed **ladder** of methods per URL, stops at the first success, and reports every failure with a
plain-English reason. One blocked video never stops the queue.

## Build and run

Requirements: Windows 10/11, Python 3.12 available as `py -3.12` (only to build; the exe needs no Python).

```powershell
.\build.ps1            # creates/uses .venv (3.12), runs pytest, runs PyInstaller -> dist\VidGrab\VidGrab.exe
.\build.ps1 -SkipTests # same without the tests
```

Run `dist\VidGrab\VidGrab.exe`. On first start it downloads `yt-dlp.exe`, `ffmpeg.exe` and `ffprobe.exe` from their
official GitHub releases into a `bin` folder next to the exe, verifying them against the published SHA-256 sums, with
a progress dialog. The gear menu has **Update yt-dlp**.

From a checkout: `.\.venv\Scripts\python -m vidgrab` (GUI) or `.\.venv\Scripts\python -m vidgrab.cli URL... -o DIR`
(CLI). The GUI also accepts URLs or `.txt` files on the command line, `-o DIR`, `--quality 720p`, `--rate 2M` and
`--start`.

## Using it, in full

- **Add URLs** (a dialog, one URL per line), **Import .txt**, **Paste** from the clipboard, or drag links / `.txt`
  files onto the window. Paste and Import keep only what looks like a URL and silently ignore the rest; a toast reports
  how many URLs were accepted, how many duplicates were skipped and how many non-URL lines were ignored. Wrapped links
  are unwrapped; a link already in the list is dropped.
- **No duplicate downloads**: a video already in the output folder is not fetched again. yt-dlp keeps a
  `VidGrab-archive.txt` of what it downloaded (and its default skip covers a file already on disk), so a repeat is
  marked **Already saved** and points at the existing file. Turn it off with "Skip videos already in the output
  folder" in Settings.
- **Search** (top-right): a smart search that matches any part of the title, file name, site, link or metadata across
  the whole queue. **Sort**: click a column head to sort by it, click again to reverse (▲/▼) — including the
  **Website** and **Date** columns. **Filter**: the funnel on the Status head filters by Downloading / Queued / Done /
  Needs attention, or to favorites only; the Quality, Duration and Date heads narrow by resolution, length or when a
  video was downloaded.
- **Favorites**: right-click → Favorite stars a video. The list is written to `VidGrab-favorites.txt` in the output
  folder (never in the app or project files), so what you starred stays with your videos. A starred row shows a ★.
- **Start / Pause / Stop**. Added, pasted, imported or dropped links start downloading immediately by default (turn
  off "Start downloading as soon as links are added" in Settings to go back to pressing Start). Pause stops new
  downloads from starting; Stop kills the running tools. Rows added, retried or resumed while a batch runs join it at
  once. With "download smaller videos first" on (the default), the shortest known file goes next when a slot frees up.
- **Quality** (top bar): Best, 2160p … 360p or Audio only, applied to newly added URLs. The Add URLs dialog has the
  same choice, and right-click → **Quality** changes one row (it is re-queued unless it is already Done). Quality means
  *up to*: if the site does not offer that height, the best available below it is taken, otherwise the best overall. A
  download never fails because of quality, and the row shows what was actually saved, e.g. `1080p (asked 2160p)`. Some
  sites name their files by height but tell yt-dlp nothing (`…-1080p_60fps.mp4`), which would make "best" the 240p
  file; a small yt-dlp plugin shipped in `assets/yt-dlp-plugins` fills the height in from the name before the pick.
- **Rename**: right-click → **Rename…** renames a Done video and all of its Jellyfin sidecars (`.nfo`, posters,
  `.info.json`) together, with a two-phase collision check so nothing is overwritten.
- **Output folder** (the pill in the top bar, or Settings). Default `~\Videos\VidGrab\`. By default every download is
  saved straight into it as `<Title> [id].mp4` with a Jellyfin movie `.nfo`, `-poster.jpg`, `-fanart.jpg` and its
  `.info.json` next to it (see *Jellyfin library* below); Settings → Folder layout offers the shows tree or plain
  per-site folders instead.
- **Grid**: the LIST / GRID toggle in the queue header switches to poster cards (thumbnail, title, site, chip,
  progress line) grouped into Downloading, Queued, Done and Needs attention. Click selects, double-click plays,
  right-click opens the same row menu.
- **Rows**: a row that starts downloading moves to the top of the list, so the active ones are always in view. Each row
  shows a thumbnail, title, the source **link** (under the title) and **Website**, then a status chip and the value
  columns (method, progress, quality, size, duration, date, right-aligned) and the **Reason** text last. Hover shows a
  star (favorite), Open folder, Play and Delete. **Delete permanently removes the downloaded file from disk (no
  confirmation, no Recycle Bin) as well as the row.** Right-click: Retry, Rename…, Pause this download / Resume (one
  row; its partial file is kept and continued), Retry with Deep mode, Quality, Favorite, Play, Open
  folder, Copy URL, Delete. Tooltips show the final and the original (wrapped) source URL.
- **Live log**: open it from the gear menu (**Live log…**). It shows the unwrap steps, the ladder steps, the exact
  yt-dlp/ffmpeg command lines and every rejected candidate with its reason, and keeps updating while the run goes.
- **Settings**: folder, folder layout (Jellyfin flat / shows / one folder per site), filename template, default
  quality, cookies source (none / Chrome / Edge / Firefox / Brave / cookies.txt), concurrency 1-32 plus a per-site
  limit, step timeout, retries, proxy, rate limit, minimum duration, "allow short clips" and "download
  smaller videos first". Deep mode is off by default (see the ladder, step 5).
- **Export** (gear menu) writes `report.csv` and a re-importable `failed.txt`.
- **Library**: on start, and whenever the output folder changes, the videos already in that folder appear as rows. A
  file is Done only when ffprobe confirms a real video; a stub or a broken download shows as failed, never as Done.
  Read-only. The gear menu has **Rescan the output folder**. While the scan runs (one ffprobe per file, so a big or
  slow folder takes a while) the hero strip shows a progress bar with "n of m files checked", the status bar shows the
  same count, and the rows appear as they are found rather than all at the end. When the source URL was saved (in a
  `.info.json` or `.nfo` sidecar) it is recovered and shown, so a folder loaded back into VidGrab keeps its links.
- **Failure log**: every link that ends as failed or blocked is appended to `VidGrab-failed.txt` in the output folder
  with the time, the status and the plain-English reason. **Failure log…** in the gear menu shows it, can re-queue
  every link in it, open it in an editor or clear it; the file is also a valid "Import .txt" list. Settings can turn
  the log off.

## The player, in full

Double-click a Done row (or press its ▶) for the built-in player (`QMediaPlayer` + `QAudioOutput` + `QVideoWidget`,
red seek bar, dark theme).

| Action | How |
|---|---|
| Play / pause | Space, `K`, or click the video |
| Seek ±10 s | `←` / `→`, or `J` / `L` |
| Scrub preview | hover or drag the seek bar |
| Playback speed (0.25×–4×) | speed button |
| Frame step | `,` / `.` |
| A–B loop | `[` set A, `]` set B, `\` clear |
| Bookmark / jump | `B`, then the ⋮ menu |
| Chapters | ⋮ menu (when the file has them) |
| Aspect (Fit / Fill / Stretch) | ⋮ menu |
| Mute / volume | `M`, the slider |
| Full screen | `F`, or double-click the video |
| Pop-out mini player | ⋮ menu |
| Close | `Esc` |

- **Trick play**: hovering or dragging on the seek bar shows a thumbnail of that moment with its time. ffmpeg builds
  the thumbnail strip off the GUI thread into the session's temp folder, which is wiped on exit; until it is ready, or
  if ffmpeg cannot read the file, the bubble shows the time alone. The video surface is a native window on Windows, so
  the preview is drawn as a borderless floating tool-tip window rather than a child widget.
- **Chapters** come from the video's `.info.json` sidecar; **bookmarks**, the **remembered volume/mute**, and the
  **resume position** live in memory for the app session only and are never written to disk (incognito-friendly).
- **Unsupported codec**: if Windows has no decoder for the file, the player says so and offers **Open in system
  player**. The download itself is fine; only the built-in preview is limited.

## Serving to a phone or browser

The **SERVE** pill in the top bar starts a built-in HTTP server (`src/vidgrab/serve/`, plain `http.server`, no
third-party web framework) that hands a phone-friendly page to any browser that signs in. It is deliberately play-only:
the page has no download route, no file paths ever leave the PC (videos are addressed by their queue id), and the
`<video>` element carries `controlslist="nodownload"` with the context menu disabled. (A browser can always save
what it can play; the point is that the interface offers no such thing.)

- **The Serve window** (`ui/servedialog.py`, behind the SERVE pill and the gear menu, non-modal) holds everything:
  a status card (NOT SERVING / STARTING / SERVING, the link as a clickable label with Copy and Open, its QR code
  drawn from `segno`'s matrix by `ui/qr.py`, who is signed in, Start/Stop, Sign out every phone), then the set-up:
  where, how, port, sign-in, auto-start. Save applies it (restarting a running server when it changed); Start saves
  first. The Settings dialog no longer carries any of it.
- **Where** (`Settings.serve_network`, `ServeConfig.network`): `lan` binds the address the default route leaves
  from (`lan_ipv4()`, never 0.0.0.0); `local` binds 127.0.0.1. The link shows the bound address.
- **How** (`Settings.serve_tls`): `selfsigned` (`serve/selfsigned.py`, no third-party library) mints an RSA-2048 key
  and an X.509 v3 certificate by hand (SubjectAltName with every name and address the PC is known by, CA:FALSE,
  keyUsage, extendedKeyUsage serverAuth, 825-day validity: what iOS and Android require of a server certificate),
  signed sha256WithRSAEncryption, keeps the pair under `%LOCALAPPDATA%\VidGrab\serve` (the key DPAPI-protected) so a
  phone that accepted it once keeps accepting it, and re-makes it when it nears expiry or no longer covers the PC's
  addresses; the window shows the SHA-256 fingerprint. The server wraps its socket with that pair (TLS 1.2+; the
  handshake runs on the request thread so a bogus client never blocks accept). `none` is plain http (the cookie then
  has no `Secure`). If the PC has no Wi-Fi or LAN address, or the port is taken, the pill springs back with the
  reason and the fix.
- **Port 2676** by default (`DEFAULT_SERVE_PORT`); `server.port_problem()` refuses the ports browsers will not open
  (Chrome's and Firefox's unsafe-port lists). The terminal runner takes `--network` and `--tls` with the same values.
- **Sign-in.** One user name and password, set in the Serve window and stored as `pbkdf2_sha256$600000$salt$hash`
  (`core/auth.py`). The serve set-up (`SERVE_KEYS` in `core/model.py`) is kept in `%LOCALAPPDATA%\VidGrab\serve.bin`
  although VidGrab is incognito (`ui/store.py`: JSON protected with Windows DPAPI for the current account,
  `core/dpapi.py`, via `CryptProtectData` through ctypes), laid over the settings at launch;
  *Forget set-up…* removes it. A good password sets a `vg_session` cookie (random 256-bit token; `HttpOnly`,
  `SameSite=Strict`, 30 days of use).
  Sessions live in memory: stopping the server, *Sign out every phone*, or quitting ends them all. Five wrong
  passwords from one address impose a 60 s wait, doubling each further round; the password check always runs so timing
  reveals nothing about the user name. `POST`s are refused when their `Origin`/`Referer` is another host.
- **Routes.** `/` (the app) and `/login`; `/api/videos` (JSON: id, title, site, length, size, resolution, date,
  favorite, mime); `/poster/<id>` (the `-poster.jpg` sidecar, else one frame extracted with ffmpeg into the session
  temp folder, two at a time); `/video/<id>` with full `Range` support (`bytes=0-1` probes, open and suffix ranges,
  416 with `Content-Range: bytes */size`), `Accept-Ranges: bytes`, `Content-Disposition: inline`, streamed in 256 KB
  chunks and tolerant of a phone dropping the connection mid-seek; `/static/...` for the page's own css/js/fonts/icons
  (public, by exact file name only; like posters and strips they are cached with an ETag and revalidated on every
  load, so a phone never shows a stale page after an update nor another run's picture for a reused row id).
  Every response carries a CSP (`default-src 'self'`), `X-Frame-Options: DENY`,
  `nosniff` and `Referrer-Policy: same-origin` (not `no-referrer`: Chromium would then post `Origin: null`).
- **Casting** (`vidgrab/cast/`, standard library only): `dlna.py` finds MediaRenderers by SSDP on every adapter and
  drives one over SOAP (AVTransport: SetAVTransportURI with DIDL-Lite metadata, Play, Pause, Seek, Stop,
  GetTransportInfo / GetPositionInfo; RenderingControl for volume; ConnectionManager's sink list for the formats it
  takes). `chromecast.py` finds devices with one mDNS question and speaks Cast v2: TLS to port 8009, length-prefixed
  protobuf written by hand (seven fields), JSON on the connection / heartbeat / receiver / media channels, the
  Default Media Receiver (`CC1AD845`). `stream.py` is the hand-over: a plain-HTTP listener on the adapter that
  reaches the device, a system-picked port, serving `GET /c/<32 random bytes>/video.<ext>` with Range to that
  device's address only and an empty 404 to everything else; a new cast or Stop forgets the token and lets go of
  the file. `remote.py` runs one cast at a time on a worker thread (`ui/castdialog.py` is its window). What comes
  from the network is untrusted: descriptions only from the private address that answered, size-capped, DOCTYPE
  and entities refused, control URLs kept only on the device itself; "home network" is RFC 1918, spelled out. A
  Chromecast's certificate is not checked (there is no authority for it, and only the link is sent).
- **The page on a television** (`assets/web/tv.js`, loaded in the `<head>` of both pages before the stylesheet):
  decides whether the browser is a TV (its name: Tizen, webOS, Android TV, Fire TV…; or Android with no touch screen
  on a wide display; `?tv=1` / `?tv=0` and the TV button override it, kept in `vg.tv`), then sets the `tv` class and
  the root font size on `<html>`. `app.css` is written in rem throughout (1rem = 16 px off a TV, so a phone and a PC
  render exactly as before), so that one number scales everything: screen width / 960 times the viewer's text size
  (`vg.tvscale`). It also does the spatial navigation: an arrow key moves the focus to the nearest control in that
  direction inside the layer `app.js` names as on top (`VidTV.scope`), and leaves the keys alone where the page
  handles them itself (`VidTV.handles`: the player and the frame wall). In `app.js` the TV gets whole-column card
  sizes (`TV_COLS`, kept in `vg.tvzoom`), and a player bar of its own (`tvKey`, `tvSeek`: a pending moment committed
  when the keys rest, with the trick-play strip as its preview) in place of the browser's controls.
- **The page** (`assets/web/`): no framework; the desktop theme in CSS (Inter, Bebas Neue, `#141414`, red). It is
  the desktop **Grid view** (`ui/grid.py`) in a browser: the same sections in the same order (`core/status.py`
  `section_of`, shared), the same card anatomy (16:9 picture or the site-monogram placeholder, quality badge top-left,
  length badge bottom-right, the 3 px red progress line and `47% · 120 MB` meta while a download runs, title, site, and
  the status chip with the desktop's colours and icons from `core/status.py` `chip_for`), and the zoom levels: on a
  phone three card sizes (3 / 2 / 1 columns, medium by default), on a screen of 600 px or more the desktop's four
  widths (`ZOOM_WIDTHS` 188/236/300/380 px), via +/−, Ctrl+wheel, Ctrl+=/−, or a pinch, remembered per device. The
  GRID/CANVAS toggle and the search share the first tools row and sort, filter and zoom a second one, so the search
  box keeps its width on a phone. Hovering a card for 260 ms (mouse) shows the same floating trick-play preview as
  the desktop: the poster at once, then the frames of a sprite sheet cycling at 150 ms. On a phone, pressing and
  holding a finished card for 400 ms opens a centred preview built from that same sprite sheet (`/api/strip/<id>`:
  one frame every >= 2 s, at most 120 across the file). It opens at the moment the video would resume from (the
  spot kept in `localStorage` when it was last played or scrubbed, else the start) and sliding the finger moves it
  from there: right goes forward, left back, the width of the bar under the picture being the whole video, wherever
  on the screen the finger started (so a card at the right edge scrubs as well as one in the middle); at a screen
  edge, where the finger has no room left, the moment keeps going at 12 % of the video a second until the finger
  moves away; the timecode shows the moment. The poster stands in until the sheet arrives, and the page neither
  scrolls nor shows the browser's image callout meanwhile. Lifting the finger closes the preview and keeps the
  moment as the card's spot (the same key the player's resume uses), so tapping the card plays from it. The search, sort keys (queue order, date, length, size, quality, name, website, status,
  progress, with the desktop's first-click direction rule) and filters (status, favorites, quality floor, length
  buckets, newer/older-than date windows, shown as removable chips with Clear all) follow `ui/qmodel.py` rule for
  rule. The player uses the
  native `<video controls playsinline>` for smooth hardware playback and native scrubbing, its own full-screen button
  (`webkitEnterFullscreen` on iPhone, `requestFullscreen` + a landscape orientation lock elsewhere), remembers where you
  stopped (phone-side, `localStorage`), and the phone's back button closes it. Add to Home Screen works
  (`manifest.webmanifest`, icons).
- **Canvas.** The GRID / CANVAS toggle switches to the desktop's frame wall, drawn on a `<canvas>`: the same 260x146
  flush cells on an unbounded (col, row) grid, each cell mapped deterministically to one frame of `frames.json`, so
  dragging into new territory keeps revealing the manifest; drag to pan with momentum, wheel or pinch to zoom about
  the pointer (0.2x–4x), the title band and timestamp badge above 0.45x, the shared search filtering frames by title,
  file name, genre and site (every word, any order) and jumping back to the start; a tap plays the video from that
  frame's moment. `/api/frames` serves the manifest with every frame tied to its queue row by id (no `videoFile` or
  `frameFile` paths leave the PC) and the extraction progress, which the page shows as the red ring while *Generate
  Canvas frames* runs on the desktop; `/frame/<name>` serves the pictures from `.vidgrab-frames/` by file name only.
- **Trick-play strips.** `/api/strip/<id>` builds (once, two at a time, into the session temp folder) the same sprite
  sheet the desktop's hover preview uses, with the plan from `core/strips.py` (one frame per >= 2 s, at most 120,
  384x216 cells, 10 columns), and answers its geometry; `/strip/<id>` serves the sheet.
- **Notes.** `/api/notes` reads and `POST /api/notes` saves `<output folder>/notes.txt`, the file the desktop's Notes
  button edits (`serve/notes.py`: atomic write, 1 MB cap). A save carries the modification time it was based on; when
  the file changed meanwhile (the desktop saved) the server answers 409 with the current text and the page offers to
  load it or overwrite knowingly. Closing the panel saves, like the desktop dialog; leaving the page with unsaved
  text sends a best-effort save (`sendBeacon`).
- **Catalog.** Every queue row, in queue order, with the facts above; the GUI pushes a fresh snapshot once a second
  while serving (plus the thumbnails it fetched for rows that have no file yet, memory only), so progress, new
  downloads, stars and deletes reach the phone, which polls every 2 s while something is downloading or queued and
  every 20 s otherwise (and when it comes back to the foreground), updating cards in place. Only Done rows with a
  file are playable; `/video/<id>` answers 404 for the rest. Changing the port, reach or sign-in in Settings restarts a
  running server.
- **From a terminal:** `python -m vidgrab.serve <folder> --user NAME --password PW [--port N] [--network
  lan|local] [--tls selfsigned|none]` scans the folder like the library scan and serves it until
  Ctrl+C.
- **Where the videos are** (`serve/library.py`, `ui/remote.py`, the page's `#lib` sheet). After a sign-in the page
  asks `/api/library`; when `chosen` is false (the output folder is not on the PC) the sheet comes up, once per
  browser session (`sessionStorage` `vg.libseen`), and it is always behind the folder button in the tools row and
  the button under an empty page. It shows the current folder, a path field and Browse… over `/api/browse?path=`,
  which lists a folder's sub-folders only (never files; hidden and system entries left out, the drives with their
  labels at the top, 600 entries at most). `POST /api/library/folder {path}` goes to a `LibraryBridge` the app hands
  the server (`ServeState.library`): the GUI's `RemoteLibrary` checks the request on the server thread, queues it to
  the GUI thread through `Signals.remote`, and `MainWindow._on_remote` does what the folder button does. The
  terminal runner hands no bridge, so there `/api/library` answers `{"available": false}` and the page never shows
  the sheet. This sheet is the one place the page shows folder names on the PC, to the signed-in user only.
- **The library being read.** `/api/videos` carries `scan` (`[checked, total]` while the desktop's library scan
  runs, from `MainWindow._lib_scan` through the catalog meta, else `null`). The page polls every second meanwhile
  and shows a LOADING… progress ring over the grid, with the count and the percentage, until the scan ends.
- **Events.** Sign-ins, wrong passwords, lockouts, refused peers and the sheet's requests surface as toasts;
  individual requests are not logged.

## Jellyfin library

With the default **Folder layout: Flat library**, the output folder is a Jellyfin "Movies" library with no
sub-folders at all: every video sits in the folder itself, and next to it

```
<output>\<Title> [id].mp4
<output>\<Title> [id].nfo            title, description, upload date (premiered), site (studio), uploader (as a
                                     person), the site's categories (genres) and tags, runtime, the original URL
<output>\<Title> [id]-poster.jpg     the video's thumbnail, shown on the card; -fanart.jpg the same as backdrop
<output>\<Title> [id].info.json      yt-dlp's info, with the gaps the page filled
```

- Open a video in Jellyfin and the details are there; the search box finds it by title and by uploader (people). An
  uploader or date that yt-dlp's info lacks is read from the page itself (schema.org / Open Graph tags), with no
  site-specific code. A file with no metadata at all gets the file name as title and the file's date as premiere date.
  Everything is written with `lockdata`: point a Jellyfin **Movies** library at the output folder, keep the NFO reader
  on and turn off the internet metadata providers for it. In the library's view settings, *Thumb* shows the landscape
  pictures uncropped.
- **Shows** (Settings → Folder layout) is the alternative tree `<Uploader>\Season <YYYY>\<Uploader> S<YYYY>E<NN> -
  <Title>.mp4` with episode `.nfo` files, `tvshow.nfo` and `poster.jpg` per uploader (site name when no uploader is
  known, `_Unsorted` without metadata), for a Jellyfin "Shows" library.
- VidGrab's own files live in the hidden `<output>\.vidgrab\` folder (downloads are staged in `incoming\` and placed
  with a same-drive rename; `index.txt` maps ids to placed videos so "Already saved" can point at the file). Jellyfin
  ignores dot folders, and so does the library scan.
- **An existing folder**: `python -m vidgrab.organize <output>` prints what would move (dry run; the plan is also
  written to `.vidgrab\plan.csv`); `--apply` does it and keeps an undoable manifest (`--undo`); `--layout shows`
  builds the tree instead; `--urls list.csv` first fetches `.info.json` + thumbnail (never the video) for files listed
  as `path,url`. Preview clips and second copies go to `.vidgrab\leftovers\`; originals are never deleted; a re-run
  skips what is already in place.

## The ladder, in plain English

Every URL gets these attempts in order; the first one that produces a real video wins and the rest are skipped.

1. **yt-dlp direct.** The standard downloader with the site's own extractor, best video+audio up to the chosen height,
   merged to mp4. Every file yt-dlp produces goes through the same ffprobe gate as a sniffed file, so an HTML error
   saved as `.mp4`, a still frame or an ad-length stub is discarded and the ladder goes on. If the site answers 403 or
   a Cloudflare page, the request is retried once with yt-dlp's browser TLS impersonation (`--impersonate chrome`): no
   challenge is solved, it only avoids "not a browser" fingerprint blocks.
2. **yt-dlp with your browser cookies.** Only if a cookies source is set in Settings *and* an earlier step hit a login,
   paywall, CAPTCHA or Cloudflare wall. Cookies are read from a temporary copy and never changed, and the request also
   carries a browser fingerprint. This reuses the `cf_clearance` cookie your own browser earned by passing the
   challenge once; VidGrab still never solves a challenge itself, so a site you have not cleared in your browser stays
   blocked and is reported.
3. **yt-dlp generic.** yt-dlp's generic page extractor, for sites it has no dedicated support for. If the file it finds
   looks like an ad (too short, no real video stream) it is discarded and step 4 runs.
4. **Page sniff.** VidGrab fetches the page itself and collects every media candidate (`<video>`/`<source>`, og:video,
   JSON-LD, player scripts, iframe embeds such as YouTube/Vimeo/… which are re-run through steps 1-3). It then
   **rejects ads and GIFs** (known ad networks, VAST/VMAP tags, `/ads/` paths, GIF/animated-webp, tiny or
   autoplaying-muted-looping players, anything inside ad/sponsor/promo containers) and ranks the rest. The best mp4
   goes through a resumable HTTP download; HLS/DASH manifests go through ffmpeg (ad-marked segments skipped). Every
   file is checked with ffprobe: a real video stream, at least 30 s by default (configurable), not a single frame.
   **Reddit** posts, including over-18 posts that are viewable without logging in, use Reddit's public post JSON with
   the same age click-through a browser does (no account).
5. **Deep mode** (off by default; Settings, or right-click a failed row → Retry with Deep mode): the page is
   loaded in an off-screen browser in its own process, its scripts run, and the media requests it makes are
   recorded and fed back to the checks of step 4. The profile is off the record; no CAPTCHA, bot check or DRM is
   touched, so a site that refuses to play under automation is simply reported.

If everything fails, the row gets one of: `Blocked: CAPTCHA`, `Blocked: Cloudflare`, `Rate-limited`, `Geo-blocked`,
`Paywall/Login`, `Gone`, `Not available yet`, `DRM: intentionally unsupported`, `Timeout`, `No video found`, or
`Failed` with the last error line. The reason is in the Reason column, the tooltip, the log and `report.csv`.

**VidGrab never bypasses CAPTCHA, bot checks or DRM.** It reports them and moves on.

Some sites embed the real player source in a JavaScript config (`mediaDefinitions`) or behind a "watch on X" link
rather than an iframe. Step 4 reads both: it parses `mediaDefinitions` and follows a marked embed anchor (resolving
the redirect to the true page), which is how player-config pages and hand-off/share-link pages download. A site whose
stream URL is assembled by obfuscated client script and signed per session cannot be fetched without running that
script; those are reported, not downloaded.

## The lock

**Lock** (the LOCK pill, the gear menu, or Ctrl+L; `ui/lockscreen.py`) hides every VidGrab window and shows a sign-in
screen that takes the Serve user name and password (the same PBKDF2 hash, `core/auth.py`), so it needs that sign-in
to exist; without one VidGrab says so and opens the Serve window. Nothing stops while it is locked: downloads, the
server and a running cast carry on. Wrong passwords are slowed down the way the web sign-in is. It is a screen lock
against someone walking past, not encryption: the videos on disk are ordinary files.

## Incognito (always on) and its limits

One deliberate exception: the failure log (`VidGrab-failed.txt`, above) is written into the output folder because it
is something you asked for; switch it off in Settings if you do not want it.

Always:

- Nothing is written to disk except the videos you download and, with the Jellyfin layouts, their `.nfo`, pictures and
  `.info.json` next to them: no queue file, no settings, no log files, no QSettings or registry entries, no thumbnail
  cache (the app's own thumbnails live in memory only).
- All temporary data (yt-dlp parts, HLS segments, copied cookie databases) lives in one private folder under `%TEMP%`
  (`vidgrab-*`) that is wiped on exit and, after a crash, on the next launch.
- yt-dlp runs with `--no-cache-dir` and writes no side files; browser cookies are never modified.
- File dialogs are Qt's own, so Windows does not add the chosen folders to its Recent items / OpenSave MRU.
- Reddit's `over18=1` cookie exists only in memory for the request.

Incognito is the only mode: there is no switch and no `--no-incognito` flag, so settings changed in the Settings
dialog last until you quit. A `settings.json` or `queue.json` an older version left under `%LOCALAPPDATA%\VidGrab`
is removed at start. The one thing kept is the serve set-up (`serve.bin` and the self-signed pair, above).

**Honest limit:** Windows itself still records that `VidGrab.exe` ran (Prefetch, and possibly UserAssist/BAM entries).
The app cannot prevent that without administrator rights. The downloaded videos stay in the folder you chose, and the
sites you download from see your requests as usual.

## Code layout

```
src/vidgrab/core     urls (unwrap/normalise/dedup), model, privacy (private session), bins (bootstrap), quality,
                     jellyfin (flat and show layouts, .nfo files), metadata (what a page says), library (scan + rename)
src/vidgrab/ladder   engine (steps 1-3 + wiring), classify (blockers), queue (thread pool), proc (timeouts, tree kill)
src/vidgrab/sniff    step 4: fetch, walls, candidates, embeds, adfilter, rank, manifest, download, probe
src/vidgrab/sites    reddit (public post JSON, no account)
src/vidgrab/report   report.csv + failed.txt
src/vidgrab/serve    the phone/browser server: server (routes, sign-in, Range streaming, notes, the network modes),
                     catalog (every row, the grid's facts), posters (sidecar / frame / strip), notes, library (the
                     phone's "Where are the videos?" sheet: folder browsing, the bridge the GUI implements in
                     ui/remote.py), tls, selfsigned (VidGrab's own certificate, made without any library);
                     core/auth.py holds the password hash + sessions, core/dpapi.py protects serve.bin and the key;
                     core/status.py (chips, sections) and core/strips.py (trick-play plan) are shared with the
                     desktop views; assets/web/ is the page; ui/servedialog.py is the Serve window, ui/qr.py its code
src/vidgrab/cast     casting to a TV: dlna, chromecast (Cast v2), stream (the one-file link), remote (one cast at a
                     time, off the GUI thread); ui/castdialog.py is the Cast window
src/vidgrab/organize.py  CLI: organize an existing folder for Jellyfin (dry run / apply / undo / fetch metadata)
src/vidgrab/ui       PySide6 GUI (theme.py holds the tokens), player, hero strip, trick play, lockscreen (the
                     lock), store (serve.bin, the only state kept)
tests/               lean pytest suite (pytest -q)
build.ps1, VidGrab.spec, run_vidgrab.py
```

Fonts: Bebas Neue and Inter (SIL Open Font License, see `assets/fonts/`). Ad host list sources are credited in
`data/ad_domains.txt`.
