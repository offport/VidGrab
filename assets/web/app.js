/* VidGrab web: the desktop's Grid and Canvas views in a browser. Sections (Downloading / Queued / Done / Needs
   attention), the same cards (16:9 picture, quality + length badges, progress line, title, site, status chip), the
   zoom levels (three card sizes on a phone, the desktop's four widths on a wide screen), the hover (frame strip)
   preview and the press-and-hold preview you scrub by sliding a finger, the same search / sort / filters, the Notes,
   and the Canvas: an infinite, draggable, zoomable
   wall of frames from frames.json.
   The page never links to a file; the <video> gets /video/<id>, which streams with Range requests. A video can
   be starred, renamed and deleted from here (its actions sheet: the card's "more" button, a right click, or a
   held OK on a TV remote); the PC does it and the list follows.
   On a television (tv.js: a smart TV's browser, an Android box) the same page is scaled to the screen, the remote's
   arrows move the focus, and the player has its own on-screen bar: OK plays / pauses, left / right seek. */
(function () {
  "use strict";
  if (!Element.prototype.replaceChildren) {   // a browser from before 2020 (an older TV)
    Element.prototype.replaceChildren = DocumentFragment.prototype.replaceChildren = function () {
      while (this.lastChild) this.removeChild(this.lastChild);
      for (let i = 0; i < arguments.length; i++) this.appendChild(typeof arguments[i] === "string" ? document.createTextNode(arguments[i]) : arguments[i]);
    };
  }
  // tv.js decided before the page painted whether this is a television; the flag holds for the life of the page
  const TV = window.VidTV || { on: false, k: 1, scale: 1, scales: 1, set() {}, setScale() {}, ensure() {}, focus(e) { if (e) e.focus(); }, isBack: (e) => e.key === "Escape" };
  const K = () => (TV.on ? TV.k : 1);   // pixels per layout unit: 1 on a phone or a PC, the screen's width / 960 on a TV
  const $ = (id) => document.getElementById(id);
  const grid = $("grid"), empty = $("empty"), count = $("count"), q = $("q"), sortSel = $("sort"), sortDir = $("sortdir");
  const player = $("player"), video = $("video"), stage = $("stage"), ptitle = $("ptitle"), pmeta = $("pmeta"), perror = $("perror");
  const preview = $("preview"), pvframe = $("pvframe"), sheet = $("sheet"), filterbar = $("filterbar"), filterchips = $("filterchips");
  const toastEl = $("toast");
  const isIOS = /iP(hone|od|ad)/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);

  const SECTIONS = ["Downloading", "Queued", "Done", "Needs attention"];
  const ZOOM_WIDTHS = [188, 236, 300, 380];             // the desktop's four card widths (screens from 600 px)
  const PHONE_LEVELS = 3;                                // a phone has three card sizes: 3 / 2 / 1 columns
  const DEFAULT_ZOOM = 1;                                // the medium size on both
  const TV_COLS = [6, 5, 4, 3];                          // a TV's four card sizes: whole columns across the screen
  const TV_DEFAULT_ZOOM = 2;                             // four across, readable from the sofa
  const ZOOM_KEY = TV.on ? "vg.tvzoom" : "vg.gridzoom";  // the TV keeps its own size, apart from the phone's
  const TEXT_SORTS = new Set(["name", "status", "site"]); // text sorts start A-Z, numbers biggest-first (desktop rule)
  const ICONS = {   // the desktop's icon paths (viewBox 0 0 16 16)
    check: '<path d="M3 8.5l3.2 3L13 4.5"/>',
    down: '<path d="M8 2.5v8M4.5 7.5L8 11l3.5-3.5M3 13.5h10"/>',
    clock: '<circle cx="8" cy="8" r="5.5"/><path d="M8 5v3.2l2 1.3"/>',
    shield: '<path d="M8 2l5 2v4c0 3-2.2 4.8-5 6-2.8-1.2-5-3-5-6V4z"/><path d="M6 8l1.5 1.5L10 6.8"/>',
    lock: '<rect x="3.5" y="7" width="9" height="6.5" rx="1.2"/><path d="M5.5 7V5.2a2.5 2.5 0 015 0V7"/>',
    key: '<circle cx="5.5" cy="10.5" r="2.7"/><path d="M7.4 8.6L13 3M10.5 5.5l1.7 1.7"/>',
    xc: '<circle cx="8" cy="8" r="5.5"/><path d="M5.8 5.8l4.4 4.4M10.2 5.8l-4.4 4.4"/>',
    alert: '<path d="M8 2.5l6 11H2z"/><path d="M8 6.5v3M8 11.3v.2"/>',
    search: '<circle cx="7" cy="7" r="4.2"/><path d="M10.2 10.2L13.5 13.5"/>',
    globe: '<circle cx="8" cy="8" r="5.5"/><path d="M2.5 8h11M8 2.5c2 2 2 9 0 11M8 2.5c-2 2-2 9 0 11"/>',
    stop: '<rect x="4" y="4" width="8" height="8" rx="1"/>',
    pause: '<path d="M5.5 3.5v9M10.5 3.5v9"/>',
    play: '<path d="M5 3l8 5-8 5z" fill="currentColor"/>',
    more: '<circle cx="3.5" cy="8" r="1" fill="currentColor"/><circle cx="8" cy="8" r="1" fill="currentColor"/><circle cx="12.5" cy="8" r="1" fill="currentColor"/>',
    star: '<path d="M8 2.2l1.8 3.7 4 .6-2.9 2.8.7 4L8 11.4l-3.6 1.9.7-4L2.2 6.5l4-.6z"/>',
  };
  const DUR_LABELS = { "0_10": "0–10 min", "10_20": "10–20 min", "20_40": "20–40 min", "40_plus": "40+ min" };
  const DATE_LABELS = { today: "Today", week: "Newer than a week", month: "Newer than a month", year: "Newer than a year",
                        older_week: "Older than a week", older_month: "Older than a month", older_year: "Older than a year" };
  const CAT_LABELS = { downloading: "Downloading", queued: "Queued", done: "Done", attention: "Needs attention" };

  const state = {
    rows: [], active: false, hasNotes: true,
    scan: null,                                      // the PC reading its library: [checked, total] while it runs
    loaded: false, edit: false, limit: 0, viewKey: "",   // the first list is in; star / rename / delete offered; cards drawn so far
    q: "", terms: [], sort: "added", desc: true, fav: false, category: "all", qualityMin: 0, duration: "", date: "all",
    zoom: clampZoom(parseInt(localStorage.getItem(ZOOM_KEY) || String(TV.on ? TV_DEFAULT_ZOOM : DEFAULT_ZOOM), 10)),
    mode: localStorage.getItem("vg.mode") === "canvas" ? "canvas" : "grid",
    open: null, lastKeys: "", cards: new Map(),
  };
  function zoomLevels() { return TV.on ? TV_COLS.length : innerWidth >= 600 ? ZOOM_WIDTHS.length : PHONE_LEVELS; }
  function clampZoom(z) { return isNaN(z) ? DEFAULT_ZOOM : Math.max(0, Math.min(zoomLevels() - 1, z)); }

  // ---- helpers ------------------------------------------------------------------------------------
  function el(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
  function svg(name, size) { return '<svg viewBox="0 0 16 16" width="' + size + '" height="' + size + '" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + (ICONS[name] || ICONS.alert) + "</svg>"; }
  function fmtDur(s) {
    s = Math.round(s || 0);
    if (!s) return "";
    const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
    return h ? h + ":" + String(m).padStart(2, "0") + ":" + String(sec).padStart(2, "0") : m + ":" + String(sec).padStart(2, "0");
  }
  function parseTs(ts) {   // "h:mm:ss" or "m:ss" -> seconds
    const parts = String(ts || "").split(":").map(Number);
    if (!parts.length || parts.some(isNaN)) return 0;
    return parts.reduce((acc, v) => acc * 60 + v, 0);
  }
  function fmtSize(n) {
    if (!n) return "";
    const u = ["B", "KB", "MB", "GB", "TB"]; let i = 0;
    while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
    return (i >= 2 ? n.toFixed(1) : Math.round(n)) + " " + u[i];
  }
  function fmtDate(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    return isNaN(d) ? iso.slice(0, 10) : d.toLocaleDateString(undefined, { day: "numeric", month: "short", year: "2-digit" });
  }
  function heightOf(res) {
    if (!res) return 0;
    if (res.includes("x")) { const t = res.split("x").pop(); return /^\d+$/.test(t) ? +t : 0; }
    const m = /^(\d{3,4})p?$/.exec(res.trim()); return m ? +m[1] : 0;
  }
  function setCount(word, value) {   // "QUEUE · 12 of 34"; a phone's narrow top bar shows the number alone
    count.replaceChildren(el("span", "cword", word + " · "), document.createTextNode(String(value)));
  }
  let toastTimer = 0;
  function toast(text, ms) {
    toastEl.textContent = text; toastEl.hidden = false;
    clearTimeout(toastTimer); toastTimer = setTimeout(() => { toastEl.hidden = true; }, ms || 4000);
  }

  // ---- data ---------------------------------------------------------------------------------------
  let pollTimer = 0;
  async function load(silent) {
    let r;
    try { r = await fetch("/api/videos", { credentials: "same-origin", cache: "no-store" }); }
    catch (e) { if (!silent) { state.loaded = true; renderScan(); showEmpty("VidGrab is not reachable. Is it still serving?"); } schedulePoll(); return; }
    if (r.status === 401) { location.href = "/login"; return; }
    if (!r.ok) { if (!silent) { state.loaded = true; renderScan(); showEmpty("Could not load the videos (" + r.status + ")."); } schedulePoll(); return; }
    const data = await r.json();
    state.loaded = true; state.edit = !!data.edit;
    state.rows = data.rows || []; state.active = !!data.active;
    state.scan = Array.isArray(data.scan) && data.scan.length === 2 ? data.scan : null;
    state.hasNotes = data.notes !== false;
    $("notesbtn").hidden = !state.hasNotes;
    document.title = data.title || "VidGrab";
    render();
    renderScan();
    if (state.mode === "canvas") wallDraw();
    schedulePoll();
    if (!lib.loaded) { lib.loaded = true; loadLibrary(true); }   // once signed in: is the library where the page can see it?
  }
  function schedulePoll() {   // the desktop pushes a fresh queue every second; a phone asks often only while something moves
    clearTimeout(pollTimer);
    pollTimer = setTimeout(() => { if (!document.hidden && player.hidden) load(true); else schedulePoll(); },
                           state.scan ? 1000 : state.active ? 2000 : 20000);   // every second while the library is being read
  }
  // ---- the PC reading its library, its files being probed one by one: the
  // ring fills with the share checked, the count and the percentage under it, until every row is there
  const scanEl = $("scan"), ringEl = $("ring"), scanFill = $("scanfill"), RING = 2 * Math.PI * 52;
  function renderScan() {
    const s = state.scan;
    if (!state.loaded) {   // the page just opened: the ring turns until the PC's first list is here
      $("scanword").textContent = "LOADING"; $("scanpct").textContent = ""; $("scansub").textContent = "Asking the PC for your videos";
      ringEl.classList.add("spin"); scanFill.style.strokeDashoffset = ""; scanEl.hidden = false;
      return;
    }
    if (!s) { scanEl.hidden = true; return; }
    const done = Math.max(0, +s[0] || 0), total = Math.max(0, +s[1] || 0);
    const pct = total ? Math.min(100, Math.floor(done * 100 / total)) : 0;
    $("scanword").textContent = "LOADING";
    $("scanpct").textContent = total ? pct + "%" : "";
    $("scansub").textContent = total ? done + " of " + total + " video" + (total === 1 ? "" : "s") : "Listing the files on the PC";
    ringEl.classList.toggle("spin", !total);         // no total yet: the files are still being listed
    scanFill.style.strokeDashoffset = total ? String(RING * (1 - pct / 100)) : "";
    scanEl.hidden = false;
  }

  // ---- filtering + sorting (the desktop QueueModel's rules) ---------------------------------------
  function categoryOf(r) { return { "Downloading": "downloading", "Queued": "queued", "Done": "done", "Needs attention": "attention" }[r.section] || "attention"; }
  function inDateWindow(r) {
    if (state.date === "all") return true;
    const s = r.date; if (!s) return false;
    const dt = new Date(s); if (isNaN(dt)) return false;
    const now = new Date(), days = (now - dt) / 86400000;
    if (state.date === "today") return dt.toDateString() === now.toDateString();
    if (state.date.startsWith("older_")) { const n = { older_week: 7, older_month: 31, older_year: 366 }[state.date]; return n != null && days >= n; }
    const n = { week: 7, month: 31, year: 366 }[state.date]; return n != null && days < n;
  }
  function inDurationBucket(r) {
    if (!r.duration) return false;
    const m = r.duration / 60;
    return { "0_10": m < 10, "10_20": m >= 10 && m < 20, "20_40": m >= 20 && m < 40, "40_plus": m >= 40 }[state.duration] !== false;
  }
  function matches(r) {
    if (state.fav && !r.favorite) return false;
    if (state.category !== "all" && categoryOf(r) !== state.category) return false;
    if (state.qualityMin && heightOf(r.resolution) < state.qualityMin) return false;
    if (state.duration && !inDurationBucket(r)) return false;
    if (!inDateWindow(r)) return false;
    if (state.terms.length) { const t = r.search || ""; return state.terms.every((w) => t.includes(w)); }
    return true;
  }
  const SORT_KEYS = {
    name: (r) => r.title.toLowerCase(), status: (r) => r.status.toLowerCase(), progress: (r) => r.percent || 0,
    quality: (r) => heightOf(r.resolution), size: (r) => r.size || 0, length: (r) => r.duration || 0,
    date: (r) => r.date || "", site: (r) => (r.site || "").toLowerCase(),
  };
  function ordered(list) {
    const fn = SORT_KEYS[state.sort];
    if (!fn) return list;
    const cmp = (a, b) => { const x = fn(a), y = fn(b); return x < y ? -1 : x > y ? 1 : a.order - b.order; };
    return list.slice().sort(state.desc ? (a, b) => cmp(b, a) : cmp);
  }
  function hasFilters() { return !!(state.fav || state.category !== "all" || state.qualityMin || state.duration || state.date !== "all" || state.q); }
  function activeFilters() {
    const out = [];
    if (state.category !== "all") out.push(["category", CAT_LABELS[state.category]]);
    if (state.fav) out.push(["fav", "Favorites"]);
    if (state.qualityMin) out.push(["quality", "≥ " + state.qualityMin + "p"]);
    if (state.duration) out.push(["duration", DUR_LABELS[state.duration]]);
    if (state.date !== "all") out.push(["date", DATE_LABELS[state.date]]);
    return out;
  }
  function clearFilter(key) {
    ({ category: () => state.category = "all", fav: () => state.fav = false, quality: () => state.qualityMin = 0,
       duration: () => state.duration = "", date: () => state.date = "all" })[key]();
    render(); renderSheet();
  }
  function clearAll() { state.category = "all"; state.fav = false; state.qualityMin = 0; state.duration = ""; state.date = "all"; render(); renderSheet(); }

  // ---- rendering ----------------------------------------------------------------------------------
  function showEmpty(msg) { empty.textContent = msg; empty.hidden = false; grid.replaceChildren(); state.cards.clear(); state.lastKeys = ""; }
  function cardWidth() {
    if (TV.on) { const cols = TV_COLS[state.zoom]; return Math.floor((innerWidth - (64 + 20 * (cols - 1)) * K()) / cols); }   // the CSS lays the columns out; this sizes the placeholder letter
    if (innerWidth >= 600) return ZOOM_WIDTHS[state.zoom];
    const avail = innerWidth - 24;                       // phone: small / medium / large = 3 / 2 / 1 columns
    return [Math.floor((avail - 20) / 3), Math.floor((avail - 10) / 2), avail][state.zoom];
  }
  function applyZoom() {
    state.zoom = clampZoom(state.zoom);                  // a window that shrank to a phone has fewer levels
    document.documentElement.style.setProperty("--cw", cardWidth() + "px");
    document.documentElement.style.setProperty("--zoom", state.zoom);
    if (TV.on) document.documentElement.style.setProperty("--tvcols", TV_COLS[state.zoom]);
    $("zoomout").disabled = state.zoom === 0; $("zoomin").disabled = state.zoom === zoomLevels() - 1;
  }
  function setZoom(z) { z = clampZoom(z); if (z === state.zoom) return; state.zoom = z; localStorage.setItem(ZOOM_KEY, String(z)); applyZoom(); }

  function monogram(r) { const ch = [...(r.site || r.link || "")].find((c) => /[a-z0-9]/i.test(c)); return ch ? ch.toUpperCase() : ""; }

  function card(r) {
    const b = el("button", "card");
    b.type = "button"; b.dataset.id = r.id;
    const poster = el("div", "poster");
    const ph = el("div", "ph", monogram(r));
    if (!ph.textContent) ph.innerHTML = svg("play", 18);
    poster.appendChild(ph);
    if (r.picture !== false) {   // rows with nothing to show keep the monogram without asking
      const img = new Image();
      img.loading = "lazy"; img.decoding = "async"; img.alt = "";
      img.src = "/poster/" + r.id;
      img.addEventListener("load", () => { ph.hidden = true; });
      img.addEventListener("error", () => { img.remove(); });
      poster.appendChild(img);
    }
    poster.appendChild(el("span", "qb"));
    poster.appendChild(el("span", "dur"));
    const prog = el("div", "prog"); prog.appendChild(el("div", "bar")); poster.appendChild(prog);
    poster.appendChild(el("span", "star", "★"));
    const pv = el("div", "pv"); pv.hidden = true; pv.appendChild(el("div", "pvbar")); poster.appendChild(pv);
    const seen = el("div", "seen"); seen.appendChild(el("div", "bar")); poster.appendChild(seen);
    const play = el("div", "play"); play.innerHTML = svg("play", 18); poster.appendChild(play);
    const more = el("span", "more"); more.innerHTML = svg("more", 16); more.title = "More: favorite, rename, delete";
    more.addEventListener("click", (e) => { e.stopPropagation(); e.preventDefault(); openAct(b._row); });
    poster.appendChild(more);
    b.appendChild(poster);
    b.appendChild(el("div", "title"));
    b.appendChild(el("div", "meta"));
    const chip = el("div", "chip-s"); chip.appendChild(el("span", "ci")); chip.appendChild(el("span", "ct")); b.appendChild(chip);
    b.addEventListener("click", () => onCardClick(b._row));
    attachPreview(b);
    updateCard(b, r);
    return b;
  }
  function updateCard(b, r) {
    const prev = b._row; b._row = r;
    b.classList.toggle("playable", r.playable);
    b.setAttribute("aria-label", (r.playable ? "Play " : "") + r.title);
    b.title = r.title + "\n" + r.status + (r.reason ? ": " + r.reason : "") + (r.link ? "\n" + r.link : "");
    const qb = b.querySelector(".qb"); qb.textContent = r.quality || ""; qb.hidden = !r.quality;
    const dur = b.querySelector(".dur"); dur.textContent = fmtDur(r.duration); dur.hidden = !r.duration;
    const running = r.status === "Downloading" && r.percent > 0;
    const prog = b.querySelector(".prog"); prog.hidden = !running;
    prog.firstChild.style.width = Math.min(100, r.percent || 0) + "%";
    b.querySelector(".star").hidden = !r.favorite;
    const frac = r.playable ? resumeFrac(r, r.duration) : 0, seen = b.querySelector(".seen");   // how far this phone got
    seen.hidden = !(frac > 0.01); seen.firstChild.style.width = (frac * 100) + "%";
    const ph = b.querySelector(".ph"), mg = monogram(r);   // the placeholder letter follows the names switch
    if (mg) ph.textContent = mg; else if (!ph.querySelector("svg")) ph.innerHTML = svg("play", 18);
    b.querySelector(".title").textContent = r.title;
    let extra = r.size ? fmtSize(r.size) : "";
    if (running) extra = Math.round(r.percent) + "%" + (extra ? " · " + extra : "");
    b.querySelector(".meta").textContent = r.site + (extra ? " · " + extra : "");
    const chip = b.querySelector(".chip-s");
    if (!prev || prev.chip.state !== r.chip.state || prev.chip.text !== r.chip.text) {
      chip.className = "chip-s " + r.chip.state;
      chip.querySelector(".ci").innerHTML = svg(r.chip.icon, 12);
      chip.querySelector(".ct").textContent = r.chip.text;
    }
  }

  function render() {
    state.terms = state.q.split(/\s+/).filter(Boolean);
    if (state.mode === "canvas") { setCount("FRAMES", wall.frames.length); return; }
    const all = ordered(state.rows.filter(matches));
    setCount("VIDEOS", all.length === state.rows.length ? state.rows.length : all.length + " of " + state.rows.length);
    renderFilterBar();
    if (!all.length) {
      moreEl.hidden = true;
      if (!state.loaded) { empty.hidden = true; return; }   // the loading ring is up: no "empty" under it
      showEmpty(state.rows.length ? "Nothing matches. Clear a filter or change the search." : "No videos here yet. Add links in VidGrab on the PC and they show up here.");
      if (!state.rows.length) emptyAction();
      return;
    }
    empty.hidden = true;
    // pages: only the first cards are drawn; scrolling near the end draws the next page (a long library opens at once)
    const viewKey = [state.q, state.sort, state.desc, state.fav, state.category, state.qualityMin, state.duration, state.date].join("|");
    if (viewKey !== state.viewKey || !state.limit) { state.viewKey = viewKey; state.limit = PAGE; }
    const totals = new Map(SECTIONS.map((s) => [s, 0]));
    for (const r of all) { const k = totals.has(r.section) ? r.section : "Needs attention"; totals.set(k, totals.get(k) + 1); }
    const bySection = all.slice().sort((a, b) => SECTIONS.indexOf(totals.has(a.section) ? a.section : "Needs attention") - SECTIONS.indexOf(totals.has(b.section) ? b.section : "Needs attention"));
    const list = bySection.slice(0, state.limit);
    moreEl.hidden = list.length >= all.length;
    moreEl.textContent = list.length + " of " + all.length + " shown. Scroll for more.";
    const groups = new Map(SECTIONS.map((s) => [s, []]));
    for (const r of list) (groups.get(r.section) || groups.get("Needs attention")).push(r);
    const keys = SECTIONS.map((s) => s + ":" + groups.get(s).map((r) => r.id).join(",")).join("|");
    if (keys === state.lastKeys) {            // same cards in the same places: update in place (no flicker while downloading)
      for (const r of list) { const b = state.cards.get(r.id); if (b) updateCard(b, r); }
      return;
    }
    state.lastKeys = keys;
    const frag = document.createDocumentFragment();
    const seen = new Set();
    for (const name of SECTIONS) {
      const rows = groups.get(name);
      if (!rows.length) continue;
      const sec = el("section", "section");
      const h = el("h2", "sec", name); h.appendChild(el("span", "seccount", String(totals.get(name)))); sec.appendChild(h);
      const cards = el("div", "cards");
      for (const r of rows) {
        let b = state.cards.get(r.id);
        if (b) updateCard(b, r); else { b = card(r); state.cards.set(r.id, b); }
        seen.add(r.id);
        cards.appendChild(b);
      }
      sec.appendChild(cards);
      frag.appendChild(sec);
    }
    for (const id of [...state.cards.keys()]) if (!seen.has(id)) state.cards.delete(id);
    const focused = TV.on && document.activeElement && document.activeElement.classList.contains("card") ? document.activeElement : null;
    grid.replaceChildren(frag);
    if (focused && focused.isConnected) focused.focus({ preventScroll: true });   // moving a card in the page drops its focus
    if (TV.on && !state.tvStarted && player.hidden) { state.tvStarted = true; if (TV.scope() === document.body) TV.focus(grid.querySelector(".card")); }   // the page opens with the remote on the first video
    if (TV.on) TV.ensure();
    requestAnimationFrame(checkMore);
  }
  const PAGE = TV.on ? 48 : 60, moreEl = $("more");
  function checkMore() {   // the end of the drawn cards is near the screen: draw the next page
    if (state.mode !== "grid" || moreEl.hidden || !player.hidden) return;
    if (moreEl.getBoundingClientRect().top < innerHeight * 1.5) { state.limit += PAGE; render(); }
  }

  function renderFilterBar() {
    const f = activeFilters();
    filterbar.hidden = !f.length;
    filterchips.replaceChildren();
    for (const [key, label] of f) {
      const c = el("button", "fchip", label + "  ×"); c.type = "button"; c.title = "Remove this filter";
      c.addEventListener("click", () => clearFilter(key));
      filterchips.appendChild(c);
    }
    $("filterbtn").classList.toggle("on", hasFilters());
  }

  // ---- the filter sheet (the desktop's Filter menu) -----------------------------------------------
  function opt(dim, value, label, on, set) {
    const b = el("button", "chip" + (on ? " on" : ""), label); b.type = "button";
    b.addEventListener("click", () => { set(value); render(); renderSheet(); });
    return b;
  }
  function renderSheet() {
    const fill = (dim, items, current, set) => {
      const box = sheet.querySelector('[data-dim="' + dim + '"]'); box.replaceChildren();
      for (const [v, label] of items) box.appendChild(opt(dim, v, label, current === v, set));
    };
    fill("category", [["all", "All"], ["downloading", "Downloading"], ["queued", "Queued"], ["done", "Done"], ["attention", "Needs attention"]], state.category, (v) => state.category = v);
    fill("fav", [[false, "Everything"], [true, "★ Favorites only"]], state.fav, (v) => state.fav = v);
    fill("quality", [[0, "Any"], [360, "360p+"], [480, "480p+"], [720, "720p+"], [1080, "1080p+"], [1440, "1440p+"], [2160, "2160p+"]], state.qualityMin, (v) => state.qualityMin = v);
    fill("duration", [["", "Any length"], ["0_10", "0–10 min"], ["10_20", "10–20 min"], ["20_40", "20–40 min"], ["40_plus", "40+ min"]], state.duration, (v) => state.duration = v);
    fill("date", [["all", "Any time"], ["today", "Today"], ["week", "Newer than a week"], ["month", "Newer than a month"], ["year", "Newer than a year"],
                  ["older_week", "Older than a week"], ["older_month", "Older than a month"], ["older_year", "Older than a year"]], state.date, (v) => state.date = v);
  }
  function openSheet(open) { sheet.hidden = !open; $("filterbtn").setAttribute("aria-expanded", String(open)); if (open) renderSheet(); }

  // ---- hover preview with a mouse (the desktop's trick-play popup) --------------------------------
  const strips = new Map();        // id -> plan (with url) | null (none) | Promise
  let pvTimer = 0, pvAnim = 0, pvRow = null, pvIndex = 0;
  function stripFor(id) {
    if (strips.has(id)) return strips.get(id);
    const p = fetch("/api/strip/" + id, { credentials: "same-origin" }).then((r) => r.ok ? r.json() : null).catch(() => null)
      .then((plan) => { strips.set(id, plan); return plan; });
    strips.set(id, p);
    return p;
  }
  function placePreview(cardEl) {
    const r = cardEl.getBoundingClientRect();
    const w = Math.min(384 * K(), innerWidth - 16), h = Math.round(w * 216 / 384);
    preview.style.width = (w + 8) + "px"; pvframe.style.width = w + "px"; pvframe.style.height = h + "px";
    let x = Math.max(8, Math.min(innerWidth - w - 16, r.left + r.width / 2 - w / 2));
    let y = r.top - h - 16;
    if (y < 8) y = Math.min(innerHeight - h - 16, r.bottom + 8);
    preview.style.left = x + "px"; preview.style.top = y + "px";
    return { w, h };
  }
  function showPreview(cardEl) {
    const r = cardEl._row; if (!r || !r.playable) return;
    pvRow = r;
    const { w, h } = placePreview(cardEl);
    pvframe.style.backgroundImage = "url('/poster/" + r.id + "')";  // the poster at once; the animation when built
    pvframe.style.backgroundSize = "cover"; pvframe.style.backgroundPosition = "center";
    preview.hidden = false;
    Promise.resolve(stripFor(r.id)).then((plan) => {
      if (pvRow !== r || !plan) return;
      const sx = w / plan.w, sy = h / plan.h;
      pvframe.style.backgroundImage = "url('" + plan.url + "')";
      pvframe.style.backgroundSize = (plan.cols * plan.w * sx) + "px " + (plan.rows * plan.h * sy) + "px";
      pvIndex = 0;
      const tick = () => {
        const c = pvIndex % plan.cols, rr = Math.floor(pvIndex / plan.cols);
        pvframe.style.backgroundPosition = (-c * plan.w * sx) + "px " + (-rr * plan.h * sy) + "px";
        pvIndex = (pvIndex + 1) % plan.count;
      };
      tick();
      clearInterval(pvAnim);
      if (plan.count > 1) pvAnim = setInterval(tick, 150);
    });
  }
  function hidePreview() { clearTimeout(pvTimer); clearInterval(pvAnim); pvAnim = 0; pvRow = null; preview.hidden = true; }
  let inTimer = 0, inAnim = 0, inCard = null;
  function byKeys(b) { if (TV.on) return true; try { return b.matches(":focus-visible"); } catch (e) { return false; } }
  function showInline(b) {
    const r = b._row; if (!r || !r.playable || document.activeElement !== b) return;
    inCard = b;
    Promise.resolve(stripFor(r.id)).then((plan) => {
      if (inCard !== b || !plan || b._row !== r) return;
      const pv = b.querySelector(".pv"), bar = pv.firstChild;
      let i = Math.floor(resumeFrac(r, plan.duration || r.duration) * plan.count) % plan.count;
      pv.style.backgroundImage = "url('" + plan.url + "')";
      const tick = () => {
        const w = pv.clientWidth || b.clientWidth, h = pv.clientHeight || Math.round(w * 9 / 16);
        pv.style.backgroundSize = (plan.cols * w) + "px " + (plan.rows * h) + "px";
        pv.style.backgroundPosition = (-(i % plan.cols) * w) + "px " + (-Math.floor(i / plan.cols) * h) + "px";
        bar.style.width = ((i + 1) * 100 / plan.count) + "%";
        i = (i + 1) % plan.count;
      };
      pv.hidden = false; b.classList.add("previewing");
      tick();
      clearInterval(inAnim);
      if (plan.count > 1) inAnim = setInterval(tick, 420);
    });
  }
  function hideInline() {
    clearTimeout(inTimer); clearInterval(inAnim); inAnim = 0;
    if (inCard) { inCard.classList.remove("previewing"); const pv = inCard.querySelector(".pv"); pv.hidden = true; pv.style.backgroundImage = ""; }
    inCard = null;
  }
  function attachPreview(b) {
    b.addEventListener("focus", () => { hideInline(); if (byKeys(b)) inTimer = setTimeout(() => showInline(b), 650); });
    b.addEventListener("blur", hideInline);
    b.addEventListener("pointerenter", (e) => { if (e.pointerType !== "mouse") return; clearTimeout(pvTimer); pvTimer = setTimeout(() => showPreview(b), 260); });
    b.addEventListener("pointerleave", (e) => { if (e.pointerType !== "mouse") return; hidePreview(); });
    // touch: press and hold opens the frame preview at the video's kept spot; sliding the finger left / right then
    // moves through the frames from there; lifting the finger keeps the spot (the card plays from it) and closes
    // the preview. A finger that moves before the hold fires is scrolling.
    let holdTimer = 0, held = false, sx = 0, sy = 0, lx = 0;
    b.addEventListener("touchstart", (e) => {
      held = false; const t = e.touches[0]; if (!t) return;
      sx = lx = t.clientX; sy = t.clientY;
      clearTimeout(holdTimer);
      holdTimer = setTimeout(() => { held = showPeek(b._row, lx); }, HOLD_MS);
    }, { passive: true });
    b.addEventListener("touchmove", (e) => {
      const t = e.touches[0]; if (!t) return;
      lx = t.clientX;
      if (held) { e.preventDefault(); scrubTo(lx); return; }   // the page must not scroll under the preview
      if (Math.hypot(t.clientX - sx, t.clientY - sy) > 8) clearTimeout(holdTimer);
    }, { passive: false });
    const end = () => {
      clearTimeout(holdTimer);
      if (held) { held = false; keepSpot(); hidePeek(); b._skipClick = true; setTimeout(() => { b._skipClick = false; }, 400); }
    };
    b.addEventListener("touchend", end); b.addEventListener("touchcancel", end);
    b.addEventListener("contextmenu", (e) => {   // no "save image" callout; a mouse's right click opens the actions
      e.preventDefault();
      if (held || !peek.hidden || e.pointerType === "touch" || e.pointerType === "pen") return;
      openAct(b._row);
    });
  }

  // ---- press-and-hold preview (phones): the trick-play strip, scrubbed by sliding the finger ------------
  // The same sprite sheet the mouse hover cycles through (and the desktop's seek-bar thumbnails): one frame every
  // >= 2 s, at most 120 across the file, so every frame is on the phone once the sheet arrives and the scrub answers
  // instantly. The preview opens at the moment the video would resume from (the spot kept when it was last played
  // or scrubbed, else the start) and the finger moves it from there: right goes forward, left back, the bar's width
  // under the picture being the whole video, wherever on the screen the finger started. At a screen edge, where
  // the finger has no room left, the moment keeps going until the finger moves away. Lifting the finger keeps the
  // moment as the spot the card plays from, the same spot the player's own resume uses.
  const HOLD_MS = 400, EDGE_PX = 36, EDGE_PER_S = 0.12;   // at an edge: 12 % of the video a second
  const peek = $("peek"), peekFrame = $("peekframe"), peekBar = $("peekbar"), peekFill = $("peekfill"), peekKnob = $("peekknob");
  const peekName = $("peekname"), peekTime = $("peektime"), peekHint = $("peekhint");
  const PEEK_HINT = "Slide to scrub · lift to keep the spot · tap the card to play from it";
  const clamp01 = (v) => Math.max(0, Math.min(1, v));
  let peekRow = null, peekPlan = null, peekFrac = 0, peekIdx = -1, peekX = 0, peekMoved = false, edgeDir = 0, edgeTimer = 0;
  function peekDuration() { return (peekPlan && peekPlan.duration) || (peekRow && peekRow.duration) || 0; }
  function resumeFrac(r, dur) {   // where the player would start this video: the kept spot, else the start
    const pos = parseFloat(localStorage.getItem(posKey(r)) || "0");
    return dur > 0 && pos > 0 ? Math.min(1, pos / dur) : 0;
  }
  function peekSize() {
    const w = Math.min(innerWidth * 0.92, 640), h = Math.round(w * 9 / 16);
    peekFrame.style.width = w + "px"; peekFrame.style.height = h + "px";
    return { w, h };
  }
  function showPeek(r, x) {
    if (!r) return false;
    if (!r.playable) { toast(r.chip.text + (r.reason ? " — " + r.reason : ""), 3000); return false; }
    hidePreview();
    peekRow = r; peekPlan = null; peekIdx = -1;
    peekX = x; peekMoved = false; edgeDir = 0; peekFrac = resumeFrac(r, r.duration);
    peekName.textContent = r.title; peekTime.textContent = "";
    peekHint.textContent = "Loading frames…";
    peekFrame.style.backgroundImage = r.picture === false ? "none" : "url('/poster/" + r.id + "')";
    peekFrame.style.backgroundSize = "cover"; peekFrame.style.backgroundPosition = "center";
    peekSize();
    peek.hidden = false;
    try { if (navigator.vibrate) navigator.vibrate(12); } catch (e) { /* ignore */ }
    paintPeek();
    Promise.resolve(stripFor(r.id)).then((plan) => {
      if (peekRow !== r) return;
      if (!plan) { peekHint.textContent = "No frames for this video · lift to keep the spot · tap the card to play from it"; return; }
      peekPlan = plan; peekIdx = -1;
      if (!peekMoved) peekFrac = resumeFrac(r, peekDuration());   // the sheet knows the length better than the list
      peekHint.textContent = PEEK_HINT;
      const { w, h } = peekSize();
      peekFrame.style.backgroundImage = "url('" + plan.url + "')";
      peekFrame.style.backgroundSize = (plan.cols * w) + "px " + (plan.rows * h) + "px";   // the sheet scaled so one cell fills the frame
      peekShowFrame();
    });
    return true;
  }
  function scrubTo(x) {   // the finger's travel across the bar = how far the moment moves
    if (!peekRow) return;
    const b = peekBar.getBoundingClientRect();
    if (b.width > 0 && x !== peekX) { peekFrac = clamp01(peekFrac + (x - peekX) / b.width); peekMoved = true; }
    peekX = x;
    edgeRun(x >= innerWidth - EDGE_PX ? 1 : x <= EDGE_PX ? -1 : 0);
    paintPeek();
  }
  function edgeRun(dir) {   // the finger waiting at a screen edge: keep going that way until it leaves
    if (dir === edgeDir) return;
    edgeDir = dir; clearInterval(edgeTimer); edgeTimer = 0;
    if (dir) edgeTimer = setInterval(() => { peekFrac = clamp01(peekFrac + dir * EDGE_PER_S / 20); peekMoved = true; paintPeek(); }, 50);
  }
  function paintPeek() {
    peekFill.style.width = (peekFrac * 100) + "%"; peekKnob.style.left = (peekFrac * 100) + "%";
    peekShowFrame();
  }
  function keepSpot() {   // the finger lifted after a slide: that moment is now where the card plays from
    const r = peekRow, dur = peekDuration();
    if (!r || !dur || !peekMoved) return;
    const t = Math.min(peekFrac * dur, Math.max(0, dur - 1));
    if (t >= 1) localStorage.setItem(posKey(r), String(t)); else localStorage.removeItem(posKey(r));
  }
  function peekShowFrame() {
    const dur = peekDuration();
    peekTime.textContent = dur ? (fmtDur(peekFrac * dur) || "0:00") : "";
    if (!peekPlan) return;
    const i = Math.max(0, Math.min(peekPlan.count - 1, Math.floor(peekFrac * peekPlan.count)));
    if (i === peekIdx) return;
    peekIdx = i;
    const w = parseFloat(peekFrame.style.width), h = parseFloat(peekFrame.style.height);
    peekFrame.style.backgroundPosition = (-(i % peekPlan.cols) * w) + "px " + (-Math.floor(i / peekPlan.cols) * h) + "px";
  }
  function hidePeek() {
    if (peek.hidden) return;
    edgeRun(0);
    peekRow = null; peekPlan = null; peekIdx = -1;
    peek.hidden = true;
    peekFrame.style.backgroundImage = "none";
  }
  document.addEventListener("visibilitychange", () => { if (document.hidden) hidePeek(); });

  function onCardClick(r) {
    const b = state.cards.get(r.id);
    if (b && b._skipClick) return;
    hidePreview();
    hidePeek();
    hideInline();
    if (r.playable) { open(r, true); return; }
    toast(r.chip.text + (r.status === "Downloading" && r.percent ? " · " + Math.round(r.percent) + "%" : "") + (r.reason ? " — " + r.reason : ""), 5000);
  }
  addEventListener("scroll", () => { hidePreview(); hidePeek(); checkMore(); }, { passive: true });

  // ---- canvas: the desktop's infinite frame wall (ui/canvas.py) -----------------------------------
  const cwrap = $("canvaswrap"), cv = $("canvas"), ctx = cv.getContext("2d");
  const CW = 260, CH = 146, MIN_S = 0.2, MAX_S = 4;
  const wall = { all: [], frames: [], error: "", progress: null, ox: 40, oy: 40, s: 1, imgs: new Map(), raf: 0,
                 drag: null, moved: false, vx: 0, vy: 0, coast: 0, pointers: new Map(), pinch: null, pollTimer: 0, loaded: false };
  function cellIndex(col, row, n) { const h = (Math.imul(col, 73856093) ^ Math.imul(row, 19349663)) & 0x7fffffff; return h % n; }
  function wallApplyQuery() {
    const terms = state.q.split(/\s+/).filter(Boolean);
    wall.frames = terms.length ? wall.all.filter((f) => terms.every((t) => f.search.includes(t))) : wall.all.slice();
  }
  async function loadFrames(silent) {
    let r;
    try { r = await fetch("/api/frames", { credentials: "same-origin", cache: "no-store" }); }
    catch (e) { wall.error = "VidGrab is not reachable."; wallDraw(); return; }
    if (r.status === 401) { location.href = "/login"; return; }
    const d = await r.json().catch(() => ({ frames: [], error: "Could not read the frames." }));
    wall.all = d.frames || []; wall.error = d.error || ""; wall.progress = d.progress || null; wall.loaded = true;
    wallApplyQuery();
    render();
    wallDraw();
    clearTimeout(wall.pollTimer);
    if (wall.progress && state.mode === "canvas") wall.pollTimer = setTimeout(() => loadFrames(true), 3000);   // the ring moves
  }
  function wallSize() {
    const top = $("top").getBoundingClientRect().bottom + document.querySelector(".tools").getBoundingClientRect().height;
    cwrap.style.top = Math.round(Math.max(0, top)) + "px";
    const dpr = devicePixelRatio || 1, w = cv.clientWidth, h = cv.clientHeight;
    if (cv.width !== Math.round(w * dpr) || cv.height !== Math.round(h * dpr)) { cv.width = Math.round(w * dpr); cv.height = Math.round(h * dpr); }
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  }
  function wallImg(f) {
    let img = wall.imgs.get(f.frame);
    if (img) return img;
    img = new Image(); img.decoding = "async";
    img.onload = () => wallDraw(); img.onerror = () => { img._bad = true; };
    img.src = "/frame/" + encodeURIComponent(f.frame);
    wall.imgs.set(f.frame, img);
    return img;
  }
  function wallDraw() {
    if (state.mode !== "canvas") return;
    cancelAnimationFrame(wall.raf);
    wall.raf = requestAnimationFrame(() => {
      wallSize();
      const w = cv.clientWidth, h = cv.clientHeight, s = wall.s;
      ctx.fillStyle = "#141414"; ctx.fillRect(0, 0, w, h);
      if (!wall.frames.length) { wallDrawEmpty(w, h); return; }
      const n = wall.frames.length, showText = s >= 0.45 * K();
      const col0 = Math.floor((-wall.ox / s) / CW) - 1, row0 = Math.floor((-wall.oy / s) / CH) - 1;
      const col1 = Math.floor(((w - wall.ox) / s) / CW) + 1, row1 = Math.floor(((h - wall.oy) / s) / CH) + 1;
      for (let row = row0; row <= row1; row++) {
        for (let col = col0; col <= col1; col++) {
          const x = col * CW * s + wall.ox, y = row * CH * s + wall.oy, cw = CW * s, ch = CH * s;
          if (x > w || y > h || x + cw < 0 || y + ch < 0) continue;
          wallCard(wall.frames[cellIndex(col, row, n)], x, y, cw, ch, showText);
        }
      }
      if (TV.on && document.activeElement === cv) {   // a remote has no pointer: the moment in the middle is framed, OK plays it
        const c = wallCenterCell();
        ctx.strokeStyle = "#E50914"; ctx.lineWidth = 4 * K();
        ctx.strokeRect(c.col * CW * s + wall.ox, c.row * CH * s + wall.oy, CW * s, CH * s);
      }
    });
  }
  function wallCard(f, x, y, cw, ch, showText) {
    const img = wallImg(f);
    ctx.save();
    ctx.beginPath(); ctx.rect(x, y, cw, ch); ctx.clip();
    if (img.complete && img.naturalWidth && !img._bad) {
      const k = Math.max(cw / img.naturalWidth, ch / img.naturalHeight);     // cover-fit, like KeepAspectRatioByExpanding
      const dw = img.naturalWidth * k, dh = img.naturalHeight * k;
      ctx.drawImage(img, x + (cw - dw) / 2, y + (ch - dh) / 2, dw, dh);
      ctx.filter = "none";
    } else {
      ctx.fillStyle = "#222222"; ctx.fillRect(x, y, cw, ch);
      ctx.fillStyle = "#4A4A4A"; ctx.beginPath();
      ctx.moveTo(x + cw / 2 - 7, y + ch / 2 - 9); ctx.lineTo(x + cw / 2 + 9, y + ch / 2); ctx.lineTo(x + cw / 2 - 7, y + ch / 2 + 9); ctx.closePath(); ctx.fill();
    }
    if (showText) {
      const u = K();   // the lettering follows the screen (a TV), like everything the stylesheet draws
      ctx.fillStyle = "rgba(0,0,0,.59)"; ctx.fillRect(x, y + ch - 30 * u, cw, 30 * u);
      ctx.fillStyle = "#FFFFFF"; ctx.font = "600 " + (12 * u) + "px Inter, 'Segoe UI', sans-serif"; ctx.textBaseline = "middle";
      ctx.fillText(ellipsis(f.title || "video", cw - 16 * u), x + 8 * u, y + ch - 15 * u);
      if (f.ts) {
        ctx.font = "700 " + (10 * u) + "px Inter, 'Segoe UI', sans-serif";
        const bw = ctx.measureText(f.ts).width + 12 * u;
        ctx.fillStyle = "rgba(0,0,0,.67)"; ctx.fillRect(x + cw - bw - 6 * u, y + 6 * u, bw, 16 * u);
        ctx.fillStyle = "#FFFFFF"; ctx.fillText(f.ts, x + cw - bw, y + 14 * u);
      }
    }
    ctx.restore();
    ctx.strokeStyle = "#333333"; ctx.lineWidth = 1; ctx.strokeRect(x + 0.5, y + 0.5, cw - 1, ch - 1);
  }
  function ellipsis(text, maxW) {
    if (ctx.measureText(text).width <= maxW) return text;
    let lo = 0, hi = text.length;
    while (lo < hi) { const mid = (lo + hi + 1) >> 1; if (ctx.measureText(text.slice(0, mid) + "…").width <= maxW) lo = mid; else hi = mid - 1; }
    return text.slice(0, lo) + "…";
  }
  function wallDrawEmpty(w, h) {
    if (wall.progress) {   // the red ring with done/total while the desktop extracts frames
      const [done, total] = wall.progress, R = 54, cx = w / 2, cy = h / 2, frac = total ? done / total : 0;
      ctx.lineWidth = 7; ctx.strokeStyle = "#222222"; ctx.beginPath(); ctx.arc(cx, cy, R, 0, Math.PI * 2); ctx.stroke();
      ctx.strokeStyle = "#E50914"; ctx.lineCap = "round"; ctx.beginPath(); ctx.arc(cx, cy, R, -Math.PI / 2, -Math.PI / 2 + Math.PI * 2 * frac); ctx.stroke();
      if (total) { ctx.fillStyle = "#FFFFFF"; ctx.font = "700 20px Inter, 'Segoe UI', sans-serif"; ctx.textAlign = "center"; ctx.textBaseline = "middle"; ctx.fillText(done + "/" + total, cx, cy); ctx.textAlign = "left"; }
      return;
    }
    const msg = wall.loaded ? (wall.error || (state.q && wall.all.length ? "No frames match the search." : "No frames to show.")) : "Loading frames…";
    ctx.fillStyle = "#B3B3B3"; ctx.font = "13px Inter, 'Segoe UI', sans-serif"; ctx.textAlign = "center"; ctx.textBaseline = "middle";
    wrapText(msg, w - 48).forEach((line, i, arr) => ctx.fillText(line, w / 2, h / 2 + (i - (arr.length - 1) / 2) * 20));
    ctx.textAlign = "left";
  }
  function wrapText(text, maxW) {
    const words = text.split(" "), lines = []; let cur = "";
    for (const wd of words) { const t = cur ? cur + " " + wd : wd; if (ctx.measureText(t).width > maxW && cur) { lines.push(cur); cur = wd; } else cur = t; }
    if (cur) lines.push(cur);
    return lines;
  }
  function wallZoomAt(px, py, factor) {
    const ns = Math.max(MIN_S * K(), Math.min(MAX_S * K(), wall.s * factor));
    if (ns === wall.s) return;
    const wx = (px - wall.ox) / wall.s, wy = (py - wall.oy) / wall.s;   // keep the world point under the pointer fixed
    wall.s = ns; wall.ox = px - wx * ns; wall.oy = py - wy * ns;
    wallDraw();
  }
  function wallFrameAt(px, py) {
    if (!wall.frames.length) return null;
    const wx = (px - wall.ox) / wall.s, wy = (py - wall.oy) / wall.s;
    const col = Math.floor(wx / CW), row = Math.floor(wy / CH);
    return wall.frames[cellIndex(col, row, wall.frames.length)];
  }
  function wallCenterCell() {
    return { col: Math.floor(((cv.clientWidth / 2 - wall.ox) / wall.s) / CW), row: Math.floor(((cv.clientHeight / 2 - wall.oy) / wall.s) / CH) };
  }
  function wallKey(e) {   // the wall under a remote (or a keyboard): the arrows move one frame, OK plays the one in the middle
    const step = { ArrowLeft: [1, 0], ArrowRight: [-1, 0], ArrowUp: [0, 1], ArrowDown: [0, -1] }[e.key];
    if (step) { cancelAnimationFrame(wall.coast); wall.coast = 0; wall.ox += step[0] * CW * wall.s; wall.oy += step[1] * CH * wall.s; wallDraw(); return true; }
    if (e.key === "Enter") { const f = wallFrameAt(cv.clientWidth / 2, cv.clientHeight / 2); if (f) openFrame(f); return true; }
    if (e.key === "+" || e.key === "=" || e.key === "PageUp") { wallZoomAt(cv.clientWidth / 2, cv.clientHeight / 2, 1.25); return true; }
    if (e.key === "-" || e.key === "PageDown") { wallZoomAt(cv.clientWidth / 2, cv.clientHeight / 2, 0.8); return true; }
    if (TV.on && TV.isBack(e)) { $("modecanvas").focus(); return true; }   // Back leaves the wall for the buttons above it
    return false;
  }
  cv.addEventListener("focus", () => wallDraw()); cv.addEventListener("blur", () => wallDraw());
  function wallCoast() {
    wall.ox += wall.vx; wall.oy += wall.vy; wall.vx *= 0.92; wall.vy *= 0.92;
    wallDraw();
    if (Math.abs(wall.vx) < 0.5 && Math.abs(wall.vy) < 0.5) { cancelAnimationFrame(wall.coast); wall.coast = 0; return; }
    wall.coast = requestAnimationFrame(wallCoast);
  }
  cv.addEventListener("pointerdown", (e) => {
    try { cv.setPointerCapture(e.pointerId); } catch (err) { /* a pointer the browser does not track (synthetic) */ }
    wall.pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
    cancelAnimationFrame(wall.coast); wall.coast = 0;
    if (wall.pointers.size === 2) {
      const [a, b] = [...wall.pointers.values()];
      wall.pinch = { d: Math.hypot(a.x - b.x, a.y - b.y), s: wall.s }; wall.drag = null;
    } else {
      wall.drag = { x: e.clientX, y: e.clientY, px: e.clientX, py: e.clientY }; wall.moved = false; wall.vx = wall.vy = 0;
      cv.classList.add("dragging");
    }
  });
  cv.addEventListener("pointermove", (e) => {
    if (!wall.pointers.has(e.pointerId)) return;
    wall.pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
    if (wall.pinch && wall.pointers.size === 2) {
      const [a, b] = [...wall.pointers.values()];
      const d = Math.hypot(a.x - b.x, a.y - b.y);
      const rect = cv.getBoundingClientRect();
      wallZoomAt((a.x + b.x) / 2 - rect.left, (a.y + b.y) / 2 - rect.top, (wall.pinch.s * (d / wall.pinch.d)) / wall.s);
      wall.moved = true;
      return;
    }
    if (!wall.drag) return;
    const dx = e.clientX - wall.drag.x, dy = e.clientY - wall.drag.y;
    wall.ox += dx; wall.oy += dy; wall.vx = dx; wall.vy = dy;
    wall.drag.x = e.clientX; wall.drag.y = e.clientY;
    if (Math.abs(e.clientX - wall.drag.px) + Math.abs(e.clientY - wall.drag.py) > 4) wall.moved = true;
    wallDraw();
  });
  const wallUp = (e) => {
    if (!wall.pointers.has(e.pointerId)) return;
    wall.pointers.delete(e.pointerId);
    if (wall.pinch) { if (wall.pointers.size < 2) { wall.pinch = null; wall.drag = null; } return; }
    if (!wall.drag) return;
    const d = wall.drag; wall.drag = null;
    cv.classList.remove("dragging");
    if (!wall.moved) {                                      // a tap, not a drag: play that moment
      const rect = cv.getBoundingClientRect();
      const f = wallFrameAt(d.px - rect.left, d.py - rect.top);
      if (f) openFrame(f);
    } else if (Math.abs(wall.vx) > 1 || Math.abs(wall.vy) > 1) { wall.coast = requestAnimationFrame(wallCoast); }
  };
  cv.addEventListener("pointerup", wallUp); cv.addEventListener("pointercancel", wallUp);
  cv.addEventListener("wheel", (e) => { e.preventDefault(); const rect = cv.getBoundingClientRect(); wallZoomAt(e.clientX - rect.left, e.clientY - rect.top, Math.pow(1.2, -e.deltaY / 120)); }, { passive: false });
  cv.addEventListener("contextmenu", (e) => e.preventDefault());
  function openFrame(f) {
    const r = state.rows.find((x) => x.id === f.rowId);
    if (!r || !r.playable) { toast("That video is not in the queue right now (rescan the folder in VidGrab)."); return; }
    open(r, true, parseTs(f.ts));
  }
  function setMode(mode) {
    state.mode = mode === "canvas" ? "canvas" : "grid";
    localStorage.setItem("vg.mode", state.mode);
    document.body.classList.toggle("canvas", state.mode === "canvas");
    $("modegrid").classList.toggle("on", state.mode === "grid"); $("modegrid").setAttribute("aria-pressed", String(state.mode === "grid"));
    $("modecanvas").classList.toggle("on", state.mode === "canvas"); $("modecanvas").setAttribute("aria-pressed", String(state.mode === "canvas"));
    cwrap.hidden = state.mode !== "canvas";
    hidePreview(); hidePeek();
    if (state.mode === "canvas") { wall.ox = 40; wall.oy = 40; wall.s = K(); loadFrames(false); wallDraw(); }
    else { clearTimeout(wall.pollTimer); render(); }
  }
  $("modegrid").addEventListener("click", () => setMode("grid"));
  $("modecanvas").addEventListener("click", () => setMode("canvas"));

  // ---- notes (the desktop's Notes dialog, the same notes.txt) ------------------------------------
  const notes = { text: "", mtime: null, dirty: false, open: false, saving: false };
  const nt = $("notestext"), nstatus = $("notesstatus"), nreload = $("notesreload");
  async function openNotes() {
    $("notes").hidden = false; notes.open = true; document.body.style.overflow = "hidden";
    nstatus.textContent = "Loading…"; nreload.hidden = true; nt.disabled = true;
    try {
      const r = await fetch("/api/notes", { credentials: "same-origin", cache: "no-store" });
      if (r.status === 401) { location.href = "/login"; return; }
      const d = await r.json();
      if (!r.ok) { nstatus.textContent = d.error || ("Could not load (" + r.status + ")"); return; }
      notes.text = d.text; notes.mtime = d.mtime; notes.dirty = false;
      nt.value = d.text; nt.disabled = false; nstatus.textContent = ""; nt.focus();
    } catch (e) { nstatus.textContent = "VidGrab is not reachable."; }
  }
  async function saveNotes(evenIfClean) {
    // The save carries the mtime the text was based on; after a conflict notes.mtime is null, so the next Save
    // overwrites knowingly (the status line says so). Nothing else ever overwrites blindly.
    if (notes.saving || nt.disabled) return true;
    const text = nt.value;
    if (!notes.dirty && !evenIfClean) { nstatus.textContent = "Saved"; return true; }
    notes.saving = true; nstatus.textContent = "Saving…";
    try {
      const r = await fetch("/api/notes", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
                                           body: JSON.stringify({ text, mtime: notes.mtime }) });
      const d = await r.json().catch(() => ({}));
      if (r.status === 409) {
        notes.conflict = d; nstatus.textContent = "Changed on the PC meanwhile. Save again to overwrite, or load the PC's version.";
        nreload.hidden = false; notes.mtime = null;   // the next Save overwrites knowingly
        return false;
      }
      if (!r.ok) { nstatus.textContent = d.error || ("Save failed (" + r.status + ")"); return false; }
      notes.mtime = d.mtime; notes.text = text; notes.dirty = false; nreload.hidden = true;
      nstatus.textContent = "Saved"; setTimeout(() => { if (nstatus.textContent === "Saved") nstatus.textContent = ""; }, 1800);
      return true;
    } catch (e) { nstatus.textContent = "Save failed: VidGrab is not reachable."; return false; }
    finally { notes.saving = false; }
  }
  async function closeNotes() {
    if (notes.dirty && !nt.disabled) { const ok = await saveNotes(false); if (!ok) return; }   // like the desktop: never lose notes on close
    $("notes").hidden = true; notes.open = false; document.body.style.overflow = "";
  }
  nt.addEventListener("input", () => { notes.dirty = nt.value !== notes.text; if (notes.dirty) nstatus.textContent = "Unsaved changes"; });
  $("notesbtn").addEventListener("click", openNotes);
  $("notesclose").addEventListener("click", closeNotes);
  $("notessave").addEventListener("click", () => saveNotes(true));
  nreload.addEventListener("click", () => { if (notes.conflict) { nt.value = notes.conflict.text; notes.text = nt.value; notes.mtime = notes.conflict.mtime; notes.dirty = false; nreload.hidden = true; nstatus.textContent = "Loaded the PC's version"; } });
  $("notescopy").addEventListener("click", async () => {
    try { await navigator.clipboard.writeText(nt.value); nstatus.textContent = "Copied to clipboard"; }
    catch (e) { nt.select(); document.execCommand && document.execCommand("copy"); nstatus.textContent = "Copied"; }
    setTimeout(() => { if (nstatus.textContent.startsWith("Copied")) nstatus.textContent = ""; }, 1800);
  });
  addEventListener("pagehide", () => {   // leaving with unsaved notes: a best-effort save in the background
    if (notes.open && notes.dirty && !nt.disabled && navigator.sendBeacon) {
      navigator.sendBeacon("/api/notes", new Blob([JSON.stringify({ text: nt.value, mtime: notes.mtime })], { type: "application/json" }));
    }
  });

  // ---- where the videos are: the output folder on the PC (the desktop's folder button, for a phone).
  // /api/library says where things stand; the sheet comes up on its own after a sign-in when the folder is not
  // there ("chosen" false), once per browser session, and is always a tap away (the folder button in the tools
  // row, the button under an empty page). A change is asked of the PC; the rows follow on the next polls.
  const libEl = $("lib"), pickerEl = $("picker");
  const lib = { open: false, loaded: false, data: null, timer: 0, filled: false,
                seen: sessionStorage.getItem("vg.libseen") === "1" };
  const FOLDER_SVG = '<svg viewBox="0 0 16 16" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2 4.5A1.5 1.5 0 013.5 3h3l1.5 1.5h4.5A1.5 1.5 0 0114 6v6a1.5 1.5 0 01-1.5 1.5h-9A1.5 1.5 0 012 12z"/></svg>';
  const DRIVE_SVG = '<svg viewBox="0 0 16 16" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="2" y="4" width="12" height="8" rx="1.2"/><circle cx="11.5" cy="8" r="1"/><path d="M4.5 8h4"/></svg>';
  async function getJson(path) {
    try {
      const r = await fetch(path, { credentials: "same-origin", cache: "no-store" });
      if (r.status === 401) { location.href = "/login"; return null; }
      const d = await r.json().catch(() => ({}));
      return r.ok ? d : { error: d.error || ("Request failed (" + r.status + ").") };
    } catch (e) { return { error: "VidGrab is not reachable." }; }
  }
  async function postJson(path, obj) {
    try {
      const r = await fetch(path, { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" }, body: JSON.stringify(obj) });
      if (r.status === 401) { location.href = "/login"; return { ok: false, error: "sign in" }; }
      const d = await r.json().catch(() => ({}));
      return { ok: r.ok && d.ok !== false, error: d.error || (r.ok ? "" : "Request failed (" + r.status + ").") };
    } catch (e) { return { ok: false, error: "VidGrab is not reachable." }; }
  }
  function showErr(id, text) { const e = $(id); e.textContent = text; e.hidden = !text; }
  function hideErr(id) { $(id).hidden = true; }
  async function loadLibrary(auto) {
    const d = await getJson("/api/library");
    if (!d || d.error) { if (lib.open) libPoll(); return; }
    const hadData = !!lib.data;
    lib.data = d;
    $("libbtn").hidden = !d.available;
    if (!d.available) return;
    if (!hadData && !state.rows.length && state.mode === "grid") render();   // the empty page gets its button
    if (auto && !d.chosen && !lib.seen && !lib.open && player.hidden) openLib();
    if (lib.open) { renderLib(); libPoll(); }
  }
  function libPoll() {
    clearTimeout(lib.timer);
    if (!lib.open) return;
    lib.timer = setTimeout(() => loadLibrary(false), 6000);
  }
  function openLib() {
    hidePreview(); hidePeek();
    lib.open = true; lib.filled = false;
    libEl.hidden = false; document.body.style.overflow = "hidden";
    hideErr("foldererr");
    if (lib.data) renderLib();
    loadLibrary(false);
  }
  function closeLib() {
    if (!lib.open) return;
    closePicker();
    libEl.hidden = true; lib.open = false; document.body.style.overflow = "";
    clearTimeout(lib.timer);
    lib.seen = true; sessionStorage.setItem("vg.libseen", "1");   // once dismissed, not again until the page is reopened
  }
  function renderLib() {
    const d = lib.data; if (!d || !d.available) return;
    const n = d.videos || 0;
    const fc = $("foldercard");
    fc.classList.toggle("bad", !d.exists); fc.classList.toggle("on", d.exists && d.chosen);
    $("folderstate").textContent = d.exists ? "VIDEOS GO TO" : "FOLDER MISSING";
    $("foldermeta").textContent = d.folder;
    $("foldernote").textContent = !d.exists ? "This folder is not on the PC right now (a drive unplugged?). Pick another."
      : n + " video" + (n === 1 ? "" : "s") + " on this page.";
    if (!lib.filled) { $("folderpath").value = d.folder; lib.filled = true; }
  }
  function emptyAction() {   // nothing on the page at all: offer the sheet (the wrong folder?)
    const d = lib.data;
    if (!d || !d.available) return;
    const b = el("button", "chip emptyact", "Where are the videos?");
    b.type = "button";
    b.addEventListener("click", () => openLib());
    empty.appendChild(b);
  }
  async function useFolder() {
    hideErr("foldererr");
    const path = $("folderpath").value.trim();
    $("folderuse").disabled = true;
    const r = await postJson("/api/library/folder", { path });
    $("folderuse").disabled = false;
    if (!r.ok) { showErr("foldererr", r.error); return; }
    toast("Videos go to " + path, 5000);
    closeLib();
    setTimeout(() => load(false), 800);   // the PC's library scan is starting; the rows follow on the next polls
  }
  // the picker: a folder on the PC
  const picker = { path: "", parent: null, done: null };
  function openPicker(start, done) {
    picker.done = done;
    $("pickerhint").textContent = "Tap a folder to open it. Use this folder takes the one shown.";
    pickerEl.hidden = false;
    browse(start || "");
  }
  function closePicker() { pickerEl.hidden = true; picker.done = null; }
  function updatePickerUse() { $("pickeruse").disabled = !picker.path; }
  function brow(f) {
    const b = el("button", "brow " + f.kind);
    b.type = "button";
    const icon = el("span", "bi"); icon.innerHTML = f.kind === "drive" ? DRIVE_SVG : FOLDER_SVG;
    b.appendChild(icon); b.appendChild(el("span", "bn", f.name));
    b.addEventListener("click", () => browse(f.path));
    return b;
  }
  async function browse(path) {
    const list = $("pickerlist");
    list.replaceChildren(el("div", "bempty", "Loading…")); $("pickerstatus").textContent = "";
    updatePickerUse();
    const d = await getJson("/api/browse?path=" + encodeURIComponent(path));
    if (!d || d.error) { list.replaceChildren(el("div", "bempty", (d && d.error) || "Could not list the folder.")); return; }
    picker.path = d.path; picker.parent = d.parent;
    $("pickerpath").value = d.path; $("pickerhere").textContent = d.path || "This PC"; $("pickerup").disabled = d.parent == null;
    const frag = document.createDocumentFragment();
    for (const f of d.dirs || []) frag.appendChild(brow(f));
    if (!frag.childNodes.length) frag.appendChild(el("div", "bempty", "No folders inside. Use this folder takes this one."));
    list.replaceChildren(frag);
    $("pickerstatus").textContent = d.more ? "A long folder: only the first entries are listed. Type a path to go deeper." : "";
    updatePickerUse();
  }
  $("libbtn").addEventListener("click", () => openLib());
  $("libclose").addEventListener("click", closeLib);
  libEl.addEventListener("click", (e) => { if (e.target === libEl) closeLib(); });
  $("folderuse").addEventListener("click", useFolder);
  $("folderpath").addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); useFolder(); } });
  $("folderbrowse").addEventListener("click", () => openPicker($("folderpath").value.trim() || (lib.data && lib.data.folder) || "", (v) => { $("folderpath").value = v.path; hideErr("foldererr"); }));
  $("pickerclose").addEventListener("click", closePicker);
  $("pickercancel").addEventListener("click", closePicker);
  pickerEl.addEventListener("click", (e) => { if (e.target === pickerEl) closePicker(); });
  $("pickerup").addEventListener("click", () => browse(picker.parent || ""));
  $("pickergo").addEventListener("click", () => browse($("pickerpath").value.trim()));
  $("pickerpath").addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); browse($("pickerpath").value.trim()); } });
  $("pickeruse").addEventListener("click", () => {
    const done = picker.done, v = { path: picker.path };
    closePicker();
    if (done && v.path) done(v);
  });

  // ---- cast to a TV: the PC finds the televisions on its own network and sends them the video; this page only
  // picks (a video's cast button in the player, then a device) and is the remote: pause, seek, volume, stop. It
  // asks the PC where the TV is once a second while the sheet is open or something is being cast.
  const castEl = $("cast");
  const cast = { open: false, data: null, timer: 0, video: null, start: 0, dragging: false, volAt: 0, sig: "", asked: false };
  const TV_SVG = '<svg viewBox="0 0 16 16" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="1.8" y="3" width="12.4" height="8.2" rx="1.2"/><path d="M5.5 13.5h5"/></svg>';
  const CAST_WORDS = { playing: "PLAYING ON ", paused: "PAUSED ON ", loading: "LOADING ON ", idle: "STARTING ON " };
  function castSchedule() {
    clearTimeout(cast.timer);
    const d = cast.data;
    if (document.hidden || (d && !d.available)) return;
    if (cast.open || (d && (d.active || d.busy))) cast.timer = setTimeout(castLoad, 1000);
  }
  async function castLoad() {
    const d = await getJson("/api/cast");
    if (d && !d.error) { cast.data = d; castRender(); }
    castSchedule();
  }
  async function castSend(path, obj) {
    const r = await postJson(path, obj || {});
    if (!r.ok) toast(r.error || "The PC did not answer.", 3000);
    castLoad();
    return r.ok;
  }
  function castControl(action, value) { return castSend("/api/cast/control", { action: action, value: value }); }
  function castRender() {
    const d = cast.data || { available: false, devices: [] };
    $("castopen").hidden = $("castbtn").hidden = !d.available;
    $("castopen").classList.toggle("on", !!d.active);
    if (!d.available) return;
    const on = !!d.active, live = on && !d.busy;
    $("castcard").classList.toggle("on", on || !!d.busy);
    $("caststate").textContent = d.busy ? d.busy.toUpperCase() : on ? (d.speed > 1 && d.state !== "paused" ? d.speed + "× ON " : CAST_WORDS[d.state] || "ON ") + d.device.toUpperCase() : "NOT CASTING";
    $("casttitle").textContent = on ? d.title : "";
    $("castnote").textContent = d.note || (on || d.busy ? "" : "Nothing is being cast.");
    showErr("casterr", d.error || "");
    for (const id of ["casttoggle", "castpos"]) $(id).disabled = !live;
    for (const b of $("castjumps").children) b.disabled = !live;
    const speed = d.speed || 1;
    for (const b of $("castspeed").querySelectorAll("button")) {
      b.disabled = !live || d.state === "paused";
      b.setAttribute("aria-pressed", String(+b.dataset.speed === speed));
    }
    $("casttoggle").textContent = d.state === "paused" ? "Play" : "Pause";
    $("castvolrow").hidden = !(d.volume >= 0);
    if (!cast.dragging) {
      const pos = $("castpos");
      pos.max = String(Math.max(0, Math.floor(d.duration || 0)));
      pos.value = String(Math.floor(d.position || 0));
      $("castcur").textContent = fmtDur(d.position || 0) || "0:00";
    }
    $("castdur").textContent = fmtDur(d.duration || 0) || "0:00";
    if (d.volume >= 0 && Date.now() - cast.volAt > 2500) $("castvolume").value = String(d.volume);
    $("castsearch").disabled = !!d.searching;
    const v = cast.video;
    $("casthint").textContent = d.searching ? "The PC is searching its network…"
      : !d.devices.length ? "Nothing found. The TV has to be on, and on the same Wi-Fi or LAN as the PC."
      : v ? "Tap a device to play “" + v.title + "” on it."
      : "To play a video on a TV: open it here, then tap the cast button at the top of the player.";
    const sig = d.devices.map((x) => x.key).join("|") + "#" + d.device_key + "#" + (v ? v.id : "");
    if (sig === cast.sig) return;
    cast.sig = sig;
    const list = $("castlist");
    list.replaceChildren();
    for (const x of d.devices) {
      const b = el("button", "brow" + (x.key === d.device_key ? " sel" : ""));
      b.type = "button";
      const i = el("span", "bi"); i.innerHTML = TV_SVG;
      const n = el("span", "bn two", x.name);
      n.appendChild(el("span", "bsub", (x.kind === "chromecast" ? "Chromecast" : "Smart TV (DLNA)") + (x.model && x.name.indexOf(x.model) < 0 && x.model !== "MediaRenderer" ? " · " + x.model : "")));
      b.appendChild(i); b.appendChild(n);
      b.addEventListener("click", () => castTo(x));
      list.appendChild(b);
    }
  }
  function castTo(dev) {
    const v = cast.video;
    if (!v) { toast("Open a video first, then tap the cast button at the top of the player.", 3500); return; }
    if (!player.hidden && state.open === v) { savePos(); video.pause(); }   // the TV takes over from this phone
    castSend("/api/cast/play", { id: v.id, device: dev.key, start: cast.start });
  }
  function openCast(v, start) {
    try { if (document.fullscreenElement) document.exitFullscreen(); } catch (e) { /* ignore */ }
    cast.video = v || null; cast.start = start || 0; cast.open = true; cast.sig = "";
    castEl.hidden = false;
    castRender();
    castLoad().then(() => {   // nothing found yet: look, once per opening
      const d = cast.data;
      if (cast.open && d && d.available && !d.devices.length && !d.searching) castSend("/api/cast/search");
    });
    if (TV.on) TV.ensure();
  }
  function closeCast() { cast.open = false; castEl.hidden = true; castSchedule(); if (TV.on) TV.ensure(); }
  $("castopen").addEventListener("click", () => openCast(null, 0));
  $("castbtn").addEventListener("click", () => {
    const v = state.open;
    if (v) openCast(v, isFinite(video.currentTime) && video.currentTime > 5 ? Math.floor(video.currentTime) : 0);
  });
  $("castclose").addEventListener("click", closeCast);
  castEl.addEventListener("click", (e) => { if (e.target === castEl) closeCast(); });
  $("castsearch").addEventListener("click", () => castSend("/api/cast/search"));
  for (const b of $("castjumps").children) b.addEventListener("click", () => castControl("nudge", +b.dataset.jump));
  for (const b of $("castspeed").querySelectorAll("button")) b.addEventListener("click", () => castControl("speed", +b.dataset.speed));
  $("casttoggle").addEventListener("click", () => castControl("toggle"));
  $("caststop").addEventListener("click", () => castControl("stop"));
  $("castpos").addEventListener("input", () => { cast.dragging = true; $("castcur").textContent = fmtDur(+$("castpos").value) || "0:00"; });
  $("castpos").addEventListener("change", () => { castControl("seek", +$("castpos").value).then(() => { cast.dragging = false; }); });
  $("castvolume").addEventListener("input", () => { cast.volAt = Date.now(); });
  $("castvolume").addEventListener("change", () => { cast.volAt = Date.now(); castControl("volume", +$("castvolume").value); });
  document.addEventListener("visibilitychange", () => { if (!document.hidden) castLoad(); });
  castLoad();

  // ---- a video's actions: play, favorite, cast, rename, delete. The PC does the change (the same as its own menu
  // would) and answers when it is done; the list is then asked for again. Delete removes the file from the PC's disk
  // for good, so it is asked twice. Opened by the card's "more" button, a right click, M or the menu key on a
  // focused card, a held OK on a TV remote, and the player's own "more" button.
  const actEl = $("act");
  const act = { open: false, row: null, busy: false };
  function actShow(which) {
    $("actmain").hidden = which !== "main"; $("actrenamebox").hidden = which !== "rename"; $("actdeletebox").hidden = which !== "delete";
    hideErr("acterr");
    if (which === "rename") { const i = $("actname"); i.value = act.row.title; i.focus(); try { i.select(); } catch (e) { /* ignore */ } }
    if (TV.on) setTimeout(() => TV.ensure(), 0);
  }
  function openAct(r, which) {
    if (!r) return;
    hidePreview(); hidePeek(); hideInline();
    act.row = r; act.open = true; act.busy = false;
    $("acttitle").textContent = r.title;
    $("actmeta").textContent = [r.site, r.quality || r.resolution, fmtDur(r.duration), fmtSize(r.size), fmtDate(r.date)].filter(Boolean).join("  ·  ");
    $("actplay").hidden = !r.playable || state.open === r;
    $("actcast").hidden = !r.playable || !(cast.data && cast.data.available);
    $("actfav").hidden = !state.edit; $("actfavtext").textContent = r.favorite ? "Remove from favorites" : "Add to favorites";
    $("actfav").classList.toggle("on", !!r.favorite);
    $("actrename").hidden = !state.edit || !r.playable;
    $("actdelete").hidden = !state.edit;
    $("actdeletetext").textContent = r.playable ? "This deletes the file from the PC's disk for good. It does not go to the Recycle Bin."
      : "This takes it off the list on the PC" + (r.status === "Downloading" ? " (a running download has to be stopped there first)." : ".");
    $("actdeleteyes").textContent = r.playable ? "Delete for good" : "Remove from the list";
    actEl.hidden = false;
    actShow(which || "main");
  }
  function closeAct() { act.open = false; act.row = null; actEl.hidden = true; if (TV.on) TV.ensure(); }
  function sameRow(r) { return state.rows.find((x) => x.id === r.id) || r; }
  async function setFavorite(r, on) {   // at once on the screen; put back if the PC refuses
    if (!state.edit) return;
    r = sameRow(r);
    r.favorite = on; const b = state.cards.get(r.id); if (b) { updateCard(b, r); b.classList.add("pop"); setTimeout(() => b.classList.remove("pop"), 300); }
    paintPlayerFav();
    const res = await postJson("/api/video/favorite", { id: r.id, on: on });
    if (!res.ok) { r.favorite = !on; if (b) updateCard(b, r); paintPlayerFav(); toast(res.error || "The PC did not answer.", 4000); return; }
    toast(on ? "Added to favorites" : "Removed from favorites", 1800);
    load(true);
  }
  async function renameVideo() {
    const r = act.row, name = $("actname").value.trim();
    if (!r || act.busy) return;
    if (!name) { showErr("acterr", "Type a name first."); return; }
    if (name === r.title) { closeAct(); return; }
    act.busy = true; $("actnamesave").disabled = true;
    const res = await postJson("/api/video/rename", { id: r.id, name: name });
    act.busy = false; $("actnamesave").disabled = false;
    if (!res.ok) { showErr("acterr", res.error); return; }
    closeAct();
    toast("Renamed", 2500);
    await load(true);
    if (state.open && state.open.id === r.id) { state.open = sameRow(r); setPlayerText(state.open); }
  }
  async function deleteVideo() {
    const r = act.row;
    if (!r || act.busy) return;
    act.busy = true; $("actdeleteyes").disabled = true;
    if (state.open && state.open.id === r.id) { close(false); await new Promise((res) => setTimeout(res, 400)); }   // the PC must not be streaming the file it deletes
    localStorage.removeItem(posKey(r));
    const res = await postJson("/api/video/delete", { id: r.id });
    act.busy = false; $("actdeleteyes").disabled = false;
    if (!res.ok) { showErr("acterr", res.error); return; }
    closeAct();
    toast(r.playable ? "Deleted" : "Removed", 2500);
    strips.delete(r.id);
    load(true);
  }
  $("actclose").addEventListener("click", closeAct);
  actEl.addEventListener("click", (e) => { if (e.target === actEl) closeAct(); });
  $("actplay").addEventListener("click", () => { const r = act.row; closeAct(); if (r && r.playable) open(sameRow(r), true); });
  $("actfav").addEventListener("click", () => { const r = act.row; closeAct(); if (r) setFavorite(r, !r.favorite); });
  $("actcast").addEventListener("click", () => { const r = act.row; closeAct(); if (r) openCast(sameRow(r), 0); });
  $("actrename").addEventListener("click", () => actShow("rename"));
  $("actdelete").addEventListener("click", () => actShow("delete"));
  $("actnamesave").addEventListener("click", renameVideo);
  $("actname").addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); renameVideo(); } });
  $("actnamecancel").addEventListener("click", () => actShow("main"));
  $("actdeleteyes").addEventListener("click", deleteVideo);
  $("actdeleteno").addEventListener("click", () => actShow("main"));
  function paintPlayerFav() {
    const v = state.open; $("pfav").hidden = $("pmore").hidden = !v;
    if (!v) return;
    $("pfav").hidden = !state.edit;
    $("pfav").classList.toggle("on", !!v.favorite); $("pfav").setAttribute("aria-pressed", String(!!v.favorite));
  }
  $("pfav").addEventListener("click", () => { if (state.open) setFavorite(state.open, !state.open.favorite); });
  $("pmore").addEventListener("click", () => { if (state.open) { try { if (document.fullscreenElement) document.exitFullscreen(); } catch (e) { /* ignore */ } openAct(state.open); } });
  // a TV remote has no right click: OK held for half a second opens the actions, a short OK plays
  let okAt = 0, okCard = null, okTimer = 0;
  grid.addEventListener("keydown", (e) => {
    const b = e.target && e.target.classList && e.target.classList.contains("card") ? e.target : null;
    if (!b) return;
    if (TV.on && (e.key === "Enter" || e.keyCode === 13)) {
      e.preventDefault();
      if (e.repeat || okCard) return;
      okCard = b; okAt = Date.now();
      okTimer = setTimeout(() => { if (okCard === b) { okCard = null; openAct(b._row); } }, 550);
      return;
    }
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.key === "m" || e.key === "M" || e.key === "ContextMenu" || e.keyCode === 93) { e.preventDefault(); openAct(b._row); }
    else if (e.key === "f" || e.key === "F") { e.preventDefault(); setFavorite(b._row, !b._row.favorite); }
    else if (e.key === "F2" && state.edit && b._row.playable) { e.preventDefault(); openAct(b._row, "rename"); }
    else if (e.key === "Delete" && state.edit) { e.preventDefault(); openAct(b._row, "delete"); }
  });
  grid.addEventListener("keyup", (e) => {
    if (!TV.on || !(e.key === "Enter" || e.keyCode === 13) || !okCard) return;
    const b = okCard; okCard = null; clearTimeout(okTimer);
    if (b === e.target) onCardClick(b._row);
  });

  // ---- player -------------------------------------------------------------------------------------
  const posKey = (v) => "vg.pos." + v.id;
  let saveTimer = 0;
  function setPlayerText(v) {   // the player's title line and its facts, as the names switch wants them
    ptitle.textContent = v.title;
    pmeta.textContent = [v.site, v.resolution, fmtDur(v.duration), fmtSize(v.size)].filter(Boolean).join(" · ");
  }
  function open(v, push, startAt) {
    hidePreview(); hidePeek();
    state.open = v;
    setPlayerText(v);
    paintPlayerFav();
    perror.hidden = true;
    player.hidden = false;
    document.body.style.overflow = "hidden";
    if (push) history.pushState({ vg: v.id }, "", "#v" + v.id);
    video.src = "/video/" + v.id;
    video.load();
    if (TV.on) {   // the TV's own bar: the frames for the seek preview, the bar up for a moment, the whole screen
      osd.pending = null; osd.plan = null; osd.waiting = false;
      Promise.resolve(stripFor(v.id)).then((plan) => { if (state.open === v) osd.plan = plan; });
      osdShow();
      tvFull();
    }
    const resume = startAt > 0 ? startAt : parseFloat(localStorage.getItem(posKey(v)) || "0");   // a Canvas frame's moment wins
    const onMeta = () => {
      video.removeEventListener("loadedmetadata", onMeta);
      if (resume > 0 && isFinite(video.duration)) video.currentTime = Math.min(resume, Math.max(0, video.duration - 1));
    };
    video.addEventListener("loadedmetadata", onMeta);
    const p = video.play();
    if (p && p.catch) p.catch(() => { /* autoplay may need a tap; the native controls are there */ });
    video.focus({ preventScroll: true });
  }
  function close(fromHistory) {
    if (player.hidden) return;
    savePos();
    try { if (document.fullscreenElement) document.exitFullscreen(); } catch (e) { /* ignore */ }
    video.pause();
    video.removeAttribute("src");
    video.load();                      // stops the stream, frees the decoder
    player.hidden = true;
    document.body.style.overflow = "";
    const was = state.open;
    state.open = null;
    const wb = was && state.cards.get(was.id); if (wb && wb._row) updateCard(wb, wb._row);   // its watched line
    player.classList.remove("osd"); clearTimeout(osd.timer); clearTimeout(osd.seekTimer); osd.pending = null; osd.autoFs = false;
    if (TV.on) {   // the remote's focus goes back to where the video was started
      const b = was && state.cards.get(was.id);
      if (state.mode === "canvas") cv.focus(); else if (b && b.isConnected) TV.focus(b); else TV.ensure();
    }
    if (!fromHistory && history.state && history.state.vg) history.back();
    schedulePoll();
  }
  function savePos() {
    const v = state.open;
    if (!v || !isFinite(video.currentTime)) return;
    if (video.currentTime > 5 && isFinite(video.duration) && video.currentTime < video.duration - 10) localStorage.setItem(posKey(v), String(video.currentTime));
    else localStorage.removeItem(posKey(v));
  }
  function fullscreen() {
    // iPhone: only the <video> element itself can go full screen (the native player); everywhere else the stage.
    if (isIOS && typeof video.webkitEnterFullscreen === "function" && !document.fullscreenEnabled) {
      try { video.webkitEnterFullscreen(); } catch (e) { /* ignore */ }
      return;
    }
    const target = TV.on ? player : stage.requestFullscreen ? stage : video;   // a TV keeps its bar and title in view
    const req = target.requestFullscreen || target.webkitRequestFullscreen;
    if (!req) { if (video.webkitEnterFullscreen) video.webkitEnterFullscreen(); return; }
    const r = req.call(target);
    const lock = () => { try { if (screen.orientation && screen.orientation.lock && video.videoWidth > video.videoHeight) screen.orientation.lock("landscape").catch(() => {}); } catch (e) { /* unsupported */ } };
    if (r && r.then) r.then(lock).catch(() => {}); else lock();
  }
  document.addEventListener("fullscreenchange", () => {
    if (!document.fullscreenElement) { try { screen.orientation && screen.orientation.unlock && screen.orientation.unlock(); } catch (e) { /* ignore */ } }
    // a TV browser answers the remote's Back by leaving full screen itself: that Back meant "back to the list"
    if (!document.fullscreenElement && TV.on && osd.autoFs && !player.hidden) { osd.autoFs = false; close(false); }
  });

  // ---- the TV player's own bar (a remote cannot work a browser's video controls): the title on top, the time bar
  // with a frame preview while seeking at the bottom. Left / right do not seek at once: they move a pending moment
  // (10 s a press, faster while held) that the video jumps to when the keys rest, so a slow TV is not asked for
  // twenty seeks in a row. The bar fades after a few seconds of playing and stays while paused.
  const osd = { timer: 0, seekTimer: 0, pending: null, plan: null, held: 0, waiting: false, autoFs: false, mx: 0, my: 0 };
  const tvFill = $("tvfill"), tvKnob = $("tvknob"), tvCur = $("tvcur"), tvDur = $("tvdur"), tvState = $("tvstate"),
        tvThumb = $("tvthumb"), tvThumbImg = $("tvthumbimg"), tvBar = $("tvbar");
  if (TV.on) video.controls = false;
  function osdDur() { return isFinite(video.duration) && video.duration > 0 ? video.duration : (state.open && state.open.duration) || 0; }
  function osdShow() {
    if (!TV.on || player.hidden) return;
    player.classList.add("osd");
    osdPaint();
    clearTimeout(osd.timer);
    osd.timer = setTimeout(() => { if (!video.paused && osd.pending == null && !osd.waiting) player.classList.remove("osd"); }, 4000);
  }
  function osdPaint() {
    if (!TV.on || player.hidden) return;
    const dur = osdDur(), t = osd.pending != null ? osd.pending : (video.currentTime || 0), frac = dur ? clamp01(t / dur) : 0;
    tvFill.style.width = tvKnob.style.left = (frac * 100) + "%";
    tvCur.textContent = fmtDur(t) || "0:00"; tvDur.textContent = fmtDur(dur);
    const spin = osd.waiting && !video.paused && osd.pending == null, icon = spin ? "" : video.paused ? "pause" : "";
    tvState.classList.toggle("spin", spin);
    if (tvState._icon !== icon) { tvState._icon = icon; tvState.innerHTML = icon ? svg(icon, 40) : ""; }
    const plan = osd.plan;
    if (osd.pending == null || !plan || !dur) { tvThumb.hidden = true; return; }
    const w = Math.round(240 * K()), h = Math.round(w * plan.h / plan.w);   // the strip's frame nearest the pending moment
    const i = Math.max(0, Math.min(plan.count - 1, Math.floor(frac * plan.count)));
    tvThumbImg.style.width = w + "px"; tvThumbImg.style.height = h + "px";
    tvThumbImg.style.backgroundImage = "url('" + plan.url + "')";
    tvThumbImg.style.backgroundSize = (plan.cols * w) + "px " + (plan.rows * h) + "px";
    tvThumbImg.style.backgroundPosition = (-(i % plan.cols) * w) + "px " + (-Math.floor(i / plan.cols) * h) + "px";
    tvThumb.hidden = false;
    const bar = tvBar.getBoundingClientRect(), box = tvThumb.parentNode.getBoundingClientRect(), tw = tvThumb.offsetWidth;
    tvThumb.style.left = Math.max(8, Math.min(box.width - tw - 8, bar.left - box.left + frac * bar.width - tw / 2)) + "px";
  }
  function tvSeek(delta) {
    const dur = osdDur(); if (!dur) return;
    osd.pending = Math.max(0, Math.min(Math.max(0, dur - 1), (osd.pending != null ? osd.pending : video.currentTime) + delta));
    osdShow();
    clearTimeout(osd.seekTimer); osd.seekTimer = setTimeout(tvCommit, 500);
  }
  function tvCommit() {
    clearTimeout(osd.seekTimer);
    if (osd.pending == null) return;
    const t = osd.pending; osd.pending = null;
    try { video.currentTime = t; } catch (e) { /* not seekable yet */ }
    osdShow();
  }
  function tvPlay(on) { if (on) { const p = video.play(); if (p && p.catch) p.catch(() => {}); } else video.pause(); }
  function tvToggle() { tvCommit(); tvPlay(video.paused); osdShow(); }
  function tvFull() {
    const req = player.requestFullscreen || player.webkitRequestFullscreen;
    if (!req || document.fullscreenElement) return;
    try { const r = req.call(player); if (r && r.then) r.then(() => { osd.autoFs = true; }).catch(() => {}); } catch (e) { /* no full screen here */ }
  }
  function tvKey(e) {   // the remote in the player; true when the key was the player's
    const k = e.key, c = e.keyCode;
    if (TV.isBack(e) || k === "MediaStop" || c === 413) { close(false); return true; }
    if (k === "Enter" || k === " " || k === "k" || k === "MediaPlayPause" || c === 13 || c === 179 || c === 10252) { if (!e.repeat) tvToggle(); return true; }
    if (k === "MediaPlay" || c === 415) { tvCommit(); tvPlay(true); osdShow(); return true; }
    if (k === "MediaPause" || c === 19) { tvPlay(false); osdShow(); return true; }
    if (k === "f" || k === "F") { fullscreen(); return true; }
    osd.held = e.repeat ? osd.held + 1 : 0;
    const step = osd.held < 8 ? 10 : osd.held < 24 ? 30 : 60;   // a held key goes faster
    if (k === "ArrowLeft" || k === "j" || k === "MediaRewind" || c === 412) { tvSeek(-step); return true; }
    if (k === "ArrowRight" || k === "l" || k === "MediaFastForward" || c === 417) { tvSeek(step); return true; }
    if (k === "ArrowUp") { tvSeek(60); return true; }
    if (k === "ArrowDown") { tvSeek(-60); return true; }
    osdShow();
    return false;
  }
  for (const ev of ["play", "pause", "seeked", "durationchange"]) video.addEventListener(ev, osdShow);
  video.addEventListener("waiting", () => { osd.waiting = true; osdShow(); });
  for (const ev of ["playing", "canplay"]) video.addEventListener(ev, () => { if (osd.waiting) { osd.waiting = false; osdShow(); } });
  video.addEventListener("timeupdate", () => { if (player.classList.contains("osd")) osdPaint(); });
  // a pointer remote (LG's, or a box whose browser turns the arrows into a cursor): a click shows the bar, then plays / pauses
  stage.addEventListener("click", (e) => {
    if (!TV.on || player.hidden || tvBar.contains(e.target)) return;
    if (player.classList.contains("osd")) tvToggle(); else osdShow();
  });
  tvBar.addEventListener("click", (e) => {
    const r = tvBar.getBoundingClientRect(), dur = osdDur();
    if (dur && r.width) { osd.pending = clamp01((e.clientX - r.left) / r.width) * Math.max(0, dur - 1); tvCommit(); }
  });
  player.addEventListener("mousemove", (e) => {
    if (!TV.on || Math.abs(e.clientX - osd.mx) + Math.abs(e.clientY - osd.my) < 4) return;
    osd.mx = e.clientX; osd.my = e.clientY; osdShow();
  });
  video.addEventListener("timeupdate", () => { if (!saveTimer) saveTimer = setTimeout(() => { saveTimer = 0; savePos(); }, 3000); });
  video.addEventListener("pause", savePos);
  video.addEventListener("ended", () => { const v = state.open; if (v) localStorage.removeItem(posKey(v)); });
  video.addEventListener("error", () => {
    if (!state.open || !video.getAttribute("src")) return;
    const code = video.error && video.error.code;
    perror.textContent = code === 4 ? (TV.on ? "This TV's browser can't play this file's format. Another browser on the TV or the box may." : "This phone's browser can't play this file's format.")
      : "Playback failed (" + (code || "?") + ").";
    if (TV.on) osdShow();
    perror.hidden = false;
  });
  video.addEventListener("contextmenu", (e) => e.preventDefault());
  video.addEventListener("dblclick", fullscreen);
  $("back").addEventListener("click", () => close(false));
  $("fs").addEventListener("click", fullscreen);
  window.addEventListener("popstate", () => { if (!player.hidden) close(true); else if (location.hash.startsWith("#v")) openFromHash(); });
  window.addEventListener("pagehide", savePos);
  function openFromHash() {
    const m = /^#v(\d+)$/.exec(location.hash);
    if (!m) return;
    const v = state.rows.find((x) => x.id === +m[1]);
    if (v && v.playable) open(v, false);
  }

  // ---- controls -----------------------------------------------------------------------------------
  let qTimer = 0;
  q.addEventListener("input", () => {
    clearTimeout(qTimer);
    qTimer = setTimeout(() => {
      state.q = q.value.trim().toLowerCase();
      if (state.mode === "canvas") { wallApplyQuery(); wall.ox = 40; wall.oy = 40; wall.s = K(); render(); wallDraw(); }   // jump back so the matches are in view
      else render();
    }, 150);
  });
  sortSel.addEventListener("change", () => {
    state.sort = sortSel.value;
    state.desc = state.sort !== "added" && !TEXT_SORTS.has(state.sort);   // first pick: numbers biggest-first, text A-Z
    sortDir.textContent = state.desc ? "▼" : "▲"; sortDir.disabled = state.sort === "added";
    render();
  });
  sortDir.addEventListener("click", () => { state.desc = !state.desc; sortDir.textContent = state.desc ? "▼" : "▲"; render(); });
  sortDir.disabled = true;
  $("filterbtn").addEventListener("click", () => openSheet(sheet.hidden));
  $("sheetclose").addEventListener("click", () => openSheet(false));
  sheet.addEventListener("click", (e) => { if (e.target === sheet) openSheet(false); });
  $("clearall").addEventListener("click", clearAll);
  $("zoomin").addEventListener("click", () => setZoom(state.zoom + 1));
  $("zoomout").addEventListener("click", () => setZoom(state.zoom - 1));
  $("refresh").addEventListener("click", () => { load(false); if (state.mode === "canvas") loadFrames(false); });

  addEventListener("resize", () => { applyZoom(); if (state.mode === "canvas") wallDraw(); });
  addEventListener("wheel", (e) => { if (e.ctrlKey && state.mode === "grid") { e.preventDefault(); setZoom(state.zoom + (e.deltaY < 0 ? 1 : -1)); } }, { passive: false });
  document.addEventListener("keydown", (e) => {
    if (act.open) { if (TV.isBack(e)) { if ($("actmain").hidden) actShow("main"); else closeAct(); e.preventDefault(); } return; }
    if (cast.open) { if (TV.isBack(e)) { closeCast(); e.preventDefault(); } return; }   // on top of everything, the player too
    if (!player.hidden) {
      if (TV.on) { if (tvKey(e)) e.preventDefault(); return; }
      if (e.key === "Escape") { close(false); e.preventDefault(); }
      else if (e.key === "f" || e.key === "F") { fullscreen(); e.preventDefault(); }
      else if (e.key === " " || e.key === "k") { video.paused ? video.play() : video.pause(); e.preventDefault(); }
      else if (e.key === "ArrowLeft" || e.key === "j") { video.currentTime = Math.max(0, video.currentTime - 10); e.preventDefault(); }
      else if (e.key === "ArrowRight" || e.key === "l") { video.currentTime = Math.min(video.duration || 0, video.currentTime + 10); e.preventDefault(); }
      return;
    }
    const back = TV.isBack(e);   // Esc; on a TV also the remote's Back / Return
    if (notes.open) { if (back) { closeNotes(); e.preventDefault(); } return; }
    if (lib.open) { if (back) { if (!pickerEl.hidden) closePicker(); else closeLib(); e.preventDefault(); } return; }
    if (back && !sheet.hidden) { openSheet(false); e.preventDefault(); return; }
    if (state.mode === "canvas" && document.activeElement === cv && !e.ctrlKey && !e.metaKey && !e.altKey && wallKey(e)) { e.preventDefault(); return; }
    if (TV.on && back && state.mode === "grid" && scrollY > 10) {   // deep in the list: Back first returns to its top
      scrollTo(0, 0); TV.focus(grid.querySelector(".card")); e.preventDefault(); return;
    }
    if (state.mode === "grid" && (e.ctrlKey || e.metaKey) && (e.key === "=" || e.key === "+")) { e.preventDefault(); setZoom(state.zoom + 1); }
    else if (state.mode === "grid" && (e.ctrlKey || e.metaKey) && e.key === "-") { e.preventDefault(); setZoom(state.zoom - 1); }
  });
  // pinch on the grid = the desktop's Ctrl+wheel: one zoom step per gesture
  let pinch0 = 0, pinched = false;
  grid.addEventListener("touchstart", (e) => { if (e.touches.length === 2) { pinch0 = Math.hypot(e.touches[0].clientX - e.touches[1].clientX, e.touches[0].clientY - e.touches[1].clientY); pinched = false; } }, { passive: true });
  grid.addEventListener("touchmove", (e) => {
    if (e.touches.length !== 2 || pinched || !pinch0) return;
    const d = Math.hypot(e.touches[0].clientX - e.touches[1].clientX, e.touches[0].clientY - e.touches[1].clientY);
    if (d > pinch0 * 1.25) { pinched = true; setZoom(state.zoom + 1); } else if (d < pinch0 * 0.8) { pinched = true; setZoom(state.zoom - 1); }
  }, { passive: true });
  document.addEventListener("visibilitychange", () => { if (!document.hidden && player.hidden) { load(true); if (state.mode === "canvas") loadFrames(true); if (lib.open) loadLibrary(false); } });

  // ---- television: the mode switch (the page starts over in the other mode), the text size, and what tv.js needs
  // to know for the remote: which layer is on top, and when the keys are the page's own (the player, the wall)
  $("tvbtn").setAttribute("aria-pressed", String(TV.on));
  $("tvbtn").addEventListener("click", () => TV.set(!TV.on));
  function tvScaleButtons() { $("tvsmaller").disabled = TV.scale <= 0; $("tvbigger").disabled = TV.scale >= TV.scales - 1; }
  function tvScale(d) { TV.setScale(TV.scale + d); tvScaleButtons(); applyZoom(); if (state.mode === "canvas") wallDraw(); }
  $("tvsmaller").addEventListener("click", () => tvScale(-1));
  $("tvbigger").addEventListener("click", () => tvScale(1));
  tvScaleButtons();
  TV.scope = () => act.open ? actEl : cast.open ? castEl : !player.hidden ? null : !pickerEl.hidden ? pickerEl : lib.open ? libEl : notes.open ? $("notes") : !sheet.hidden ? sheet : document.body;
  TV.handles = () => !act.open && !cast.open && (!player.hidden || (state.mode === "canvas" && document.activeElement === cv));

  applyZoom();
  renderScan();
  setMode(state.mode);
  load(false).then(openFromHash);
})();
