/* VidGrab web on a television: a smart TV's browser or an Android box, driven by a remote from the sofa.
   Loaded in the <head> of both pages, before the stylesheet paints, so the page never flashes at phone size.

   Three things live here, all switched by one flag (the "tv" class on <html>):
   1. Is this a TV? The browser's name says so for most (Tizen, webOS, Android TV, Fire TV, ...); an Android box that
      calls itself a tablet is caught by having no touch screen. ?tv=1 / ?tv=0 on the link, or the TV button on the
      page, decide it by hand; the choice is kept on that device (vg.tv).
   2. The size. The stylesheet is in rem, so one number scales the whole page: the root font size. A TV page is laid
      out as a 960-unit-wide screen whatever the panel's pixels (1280, 1920, 3840 all look the same from the sofa),
      times a text size the viewer picks (vg.tvscale), because the browser cannot know how big the panel is or how
      far away the sofa stands.
   3. The remote. The arrow keys move the focus to the nearest control in that direction (spatial navigation), OK
      presses it. app.js says which layer is on top (VidTV.scope) and which keys it handles itself (VidTV.handles:
      the player, the frame wall). */
(function () {
  "use strict";
  var doc = document.documentElement;
  var BASE_W = 960;                       // the 10-foot layout's width in units (Android TV's own: 960 x 540)
  var SCALES = [0.85, 1, 1.15, 1.3, 1.5]; // the viewer's text sizes; 1 suits a 55-65 inch panel at about 3 m
  var DEFAULT_SCALE = 1;

  function get(key) { try { return localStorage.getItem(key); } catch (e) { return null; } }
  function put(key, v) { try { if (v == null) localStorage.removeItem(key); else localStorage.setItem(key, v); } catch (e) { /* private mode */ } }

  function detect() {
    var ua = navigator.userAgent || "";
    if (/SMART-TV|SmartTV|Tizen|Web0S|webOS|NetCast|HbbTV|BRAVIA|VIDAA|Android TV|GoogleTV|Google TV|CrKey|Roku|Viera|Opera TV|TV Safari|TV Bro/i.test(ua)) return true;
    if (/\bAFT[A-Z0-9]+\b|; ?TV[;)]/.test(ua)) return true;   // Fire TV's model names; "(Linux; Android 12; TV)"
    // an Android box that calls itself a tablet: Android, no touch screen, a wide screen lying on its side
    var touch = (navigator.maxTouchPoints || 0) > 0 || "ontouchstart" in window;
    return /Android/i.test(ua) && !touch && innerWidth >= 900 && innerWidth > innerHeight;
  }

  var m = /[?&]tv=([01])\b/.exec(location.search);
  if (m) put("vg.tv", m[1]);
  var pref = get("vg.tv");
  var scaleIdx = parseInt(get("vg.tvscale") || String(DEFAULT_SCALE), 10);
  if (isNaN(scaleIdx)) scaleIdx = DEFAULT_SCALE;

  var TV = {
    on: pref === "1" || (pref !== "0" && detect()),
    k: 1,                                  // how many pixels one layout unit is right now
    scale: Math.max(0, Math.min(SCALES.length - 1, scaleIdx)),
    scales: SCALES.length,
    scope: null,                           // app.js: () => the element the focus may move in (null: hands off)
    handles: null,                         // app.js: (keydown) => true when the page deals with that key itself
    apply: apply, set: set, setScale: setScale, move: move, ensure: ensure, focus: focusEl, isBack: isBack,
  };
  window.VidTV = TV;

  function apply() {
    if (!TV.on) { doc.classList.remove("tv"); doc.style.fontSize = ""; TV.k = 1; return; }
    var w = window.innerWidth || doc.clientWidth || BASE_W;
    TV.k = Math.max(1, w / BASE_W) * SCALES[TV.scale];
    doc.classList.add("tv");
    doc.style.fontSize = (16 * TV.k).toFixed(2) + "px";
    doc.style.setProperty("--k", String(TV.k));
  }
  function set(on) { put("vg.tv", on ? "1" : "0"); location.replace(location.pathname + location.hash); }   // the page starts over in the other mode
  function setScale(i) {
    TV.scale = Math.max(0, Math.min(SCALES.length - 1, i));
    put("vg.tvscale", String(TV.scale));
    apply();
  }
  apply();
  window.addEventListener("resize", apply);
  document.addEventListener("DOMContentLoaded", function () {
    apply();
    var t = document.getElementById("tvtoggle");          // the sign-in page's own switch
    if (t) {
      t.textContent = TV.on ? "TV mode is on · switch to the phone page" : "On a TV? Switch to TV mode";
      t.addEventListener("click", function () { set(!TV.on); });
    }
  });

  // ---- the remote's keys ---------------------------------------------------------------------------
  var DIRS = { ArrowLeft: "left", ArrowRight: "right", ArrowUp: "up", ArrowDown: "down", Left: "left", Right: "right", Up: "up", Down: "down" };
  var DIR_CODES = { 37: "left", 38: "up", 39: "right", 40: "down" };
  function isBack(e) {   // Esc, the browser's Back key, Samsung's (10009) and LG's (461) Return, Backspace outside a text field
    if (e.key === "Escape" || e.key === "GoBack" || e.key === "BrowserBack" || e.key === "XF86Back" || e.keyCode === 10009 || e.keyCode === 461) return true;
    return e.key === "Backspace" && !isText(e.target);
  }
  function isText(el) {
    if (!el || !el.tagName) return false;
    if (el.tagName === "TEXTAREA") return true;
    return el.tagName === "INPUT" && !/^(button|submit|checkbox|radio|range|file|reset|image|color)$/i.test(el.type || "text");
  }

  // ---- spatial navigation --------------------------------------------------------------------------
  var SEL = 'a[href], button, input, select, textarea, canvas[tabindex], [tabindex]:not([tabindex="-1"])';
  var lastEl = typeof WeakMap === "function" ? new WeakMap() : null;   // per layer: where the focus last was
  var lastPt = null;                                                   // ...and where on the screen, if that control is gone
  function shown(el) {
    if (!el || el.disabled || !el.getBoundingClientRect) return false;
    var r = el.getBoundingClientRect();
    return r.width >= 1 && r.height >= 1;
  }
  function root() { return TV.scope ? TV.scope() : document.body; }
  function items(rt) {
    var all = rt.querySelectorAll(SEL), out = [];
    for (var i = 0; i < all.length; i++) if (shown(all[i])) out.push(all[i]);
    return out;
  }
  function focusEl(el) {
    if (!el) return false;
    try { el.focus({ preventScroll: true }); } catch (e) { el.focus(); }
    var r = el.getBoundingClientRect(), top = 0, bar = document.getElementById("top");
    if (bar && !bar.contains(el)) top = Math.max(0, bar.getBoundingClientRect().bottom);
    // only a control that is not comfortably on the screen scrolls the page (a sticky bar's buttons never do)
    if (r.top < top + 4 || r.bottom > window.innerHeight - 4) { try { el.scrollIntoView({ block: "center", inline: "nearest" }); } catch (e) { el.scrollIntoView(); } }
    return true;
  }
  function restore(rt) {   // nothing focused in this layer: back to where it was, else the nearest thing, else the first
    var el = lastEl && lastEl.get(rt);
    if (el && rt.contains(el) && shown(el)) return focusEl(el);
    var list = items(rt), i, best = null, bd = Infinity;
    if (!list.length) return false;
    if (lastPt && lastPt.rt === rt) {
      for (i = 0; i < list.length; i++) {
        var r = list[i].getBoundingClientRect(), d = Math.abs((r.left + r.right) / 2 - lastPt.x) + Math.abs((r.top + r.bottom) / 2 - lastPt.y);
        if (d < bd) { bd = d; best = list[i]; }
      }
      return focusEl(best);
    }
    for (i = 0; i < list.length; i++) if (list[i].classList.contains("card")) return focusEl(list[i]);   // the videos first
    for (i = 0; i < list.length; i++) if (!isText(list[i])) return focusEl(list[i]);                      // a button before a field (no keyboard popping up)
    return focusEl(list[0]);
  }
  function inLayer(rt) {
    var cur = document.activeElement;
    return !!(cur && cur !== document.body && rt.contains(cur) && shown(cur));
  }
  function ensure() {   // the layer on top always has the focus: a remote has nothing else to point with
    if (!TV.on) return;
    var rt = root();
    if (rt && !inLayer(rt)) restore(rt);
  }
  function gap(a0, a1, b0, b1) { return b0 > a1 ? b0 - a1 : a0 > b1 ? a0 - b1 : 0; }
  function move(dir) {
    var rt = root();
    if (!rt) return false;
    if (!inLayer(rt)) return restore(rt);
    var cur = document.activeElement, a = cur.getBoundingClientRect(), list = items(rt);
    var horiz = dir === "left" || dir === "right", best = null, bs = Infinity;
    var acx = (a.left + a.right) / 2, acy = (a.top + a.bottom) / 2;
    for (var i = 0; i < list.length; i++) {
      var c = list[i];
      if (c === cur) continue;
      var b = c.getBoundingClientRect(), main, ortho;
      if (dir === "right") { if (b.left < acx || b.right <= a.right) continue; main = Math.max(0, b.left - a.right); }
      else if (dir === "left") { if (b.right > acx || b.left >= a.left) continue; main = Math.max(0, a.left - b.right); }
      else if (dir === "down") { if (b.top < acy || b.bottom <= a.bottom) continue; main = Math.max(0, b.top - a.bottom); }
      else { if (b.bottom > acy || b.top >= a.top) continue; main = Math.max(0, a.top - b.bottom); }
      if (horiz) {
        ortho = gap(a.top, a.bottom, b.top, b.bottom);
        if (ortho > 0) continue;                       // left and right stay on the row
        ortho = Math.abs((b.top + b.bottom) / 2 - acy) * 0.01;
      } else {
        ortho = gap(a.left, a.right, b.left, b.right) * 3 + Math.abs((b.left + b.right) / 2 - acx) * 0.01;
      }
      var s = main + ortho;
      if (s < bs) { bs = s; best = c; }
    }
    return best ? focusEl(best) : false;
  }
  function caretBlocks(el, dir) {   // in a text field, left and right first move the caret
    if (dir === "up" || dir === "down") return false;
    try {
      if (el.selectionStart == null) return false;
      return dir === "left" ? el.selectionEnd > 0 : el.selectionStart < el.value.length;
    } catch (e) { return false; }
  }
  document.addEventListener("focusin", function (e) {
    if (!TV.on || !lastEl) return;
    var rt = root();
    if (!rt || !rt.contains(e.target)) return;
    lastEl.set(rt, e.target);
    var r = e.target.getBoundingClientRect();
    lastPt = { rt: rt, x: (r.left + r.right) / 2, y: (r.top + r.bottom) / 2 };
  });
  document.addEventListener("keydown", function (e) {
    if (!TV.on || e.defaultPrevented || e.altKey || e.ctrlKey || e.metaKey) return;
    if (TV.handles && TV.handles(e)) return;
    var t = e.target, dir = DIRS[e.key] || DIR_CODES[e.keyCode];
    if (!dir) {
      if ((e.key === "Enter" || e.keyCode === 13) && t && t.tagName === "SELECT" && typeof t.showPicker === "function") {
        try { t.showPicker(); e.preventDefault(); } catch (err) { /* the browser opens it its own way */ }
      }
      return;
    }
    if (t && t.tagName === "TEXTAREA") return;          // the arrows belong to the text; Back leaves it
    if (isText(t) && caretBlocks(t, dir)) return;
    e.preventDefault();                                  // no page scroll, no <select> value change: the focus moves
    move(dir);
  });
  var ensureTimer = 0;
  function ensureSoon() { if (!TV.on) return; clearTimeout(ensureTimer); ensureTimer = setTimeout(ensure, 60); }
  document.addEventListener("keyup", ensureSoon);
  document.addEventListener("click", ensureSoon);
})();
