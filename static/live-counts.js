/* ==========================================================================
   HRzest - live counts and card-to-page navigation (static/live-counts.css)

     1. Card -> page   a dashboard card (a[data-card-nav]) presses in, a bar
                       runs along the top, a skeleton of the page covers the
                       content while it loads, and the card grows into the
                       page's header (.lc-vt-target): a cross-document view
                       transition where the browser has one, a moving copy
                       of the card elsewhere.
     2. Numbers        LiveCounts.set(el, n) rolls each changed digit into
                       place, makes the number glow and floats a "+1"/"-1"
                       beside it. A page's count ([data-live-count]) starts
                       from the number on the card that was clicked (it never
                       resets to 0), or counts up from 0.
     3. Live pages     a [data-live-page="20"] section with an id reloads
                       itself in the background every 20 s while the tab is
                       visible: the count rolls, new or changed rows
                       (tbody[data-live-rows] > tr[data-row-key]) slide in
                       highlighted, "Updated 10s ago" ticks
                       ([data-live-stamp]).

   CSP-safe: no inline style attributes -- only classes and
   el.style.setProperty. With prefers-reduced-motion the numbers and rows
   still update, without movement.
   ========================================================================== */
(function () {
  'use strict';
  var reduce = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  var FROM_KEY = 'hz-lc-from';
  var FROM_MAX_AGE = 15000;

  function num(text) {
    var n = parseInt(String(text == null ? '' : text).replace(/[^\d-]/g, ''), 10);
    return isFinite(n) ? n : null;
  }

  // ── 2. Rolling numbers ──────────────────────────────────────────────
  function lineHeight(el) {
    var cs = getComputedStyle(el);
    var lh = parseFloat(cs.lineHeight);
    return isFinite(lh) ? lh : parseFloat(cs.fontSize) * 1.2;
  }

  // el's own text is always the true value (screen readers, copy, tests);
  // during the roll it is transparent under an aria-hidden overlay.
  function roll(el, from, to) {
    var target = String(to);
    var old = el.querySelector('.lc-roll');
    if (old) old.remove();
    el.classList.remove('lc-rolling');
    el.textContent = target;
    if (reduce || from === null || from === to || !el.isConnected) return;
    var prev = String(Math.max(0, from));
    while (prev.length < target.length) prev = ' ' + prev;
    prev = prev.slice(-target.length);

    var h = lineHeight(el);
    var box = document.createElement('span');
    box.className = 'lc-roll';
    box.setAttribute('aria-hidden', 'true');
    box.style.setProperty('--lc-h', h + 'px');
    box.style.setProperty('color', getComputedStyle(el).color);
    var strips = [];
    for (var i = 0; i < target.length; i++) {
      var ch = target.charAt(i);
      var win = document.createElement('span');
      win.className = 'lc-win';
      if (!/\d/.test(ch)) {
        var plain = document.createElement('span');
        plain.textContent = ch;
        win.appendChild(plain);
        box.appendChild(win);
        continue;
      }
      var strip = document.createElement('span');
      strip.className = 'lc-strip';
      for (var d = 0; d <= 9; d++) {
        var s = document.createElement('span');
        s.textContent = String(d);
        strip.appendChild(s);
      }
      var start = /\d/.test(prev.charAt(i)) ? +prev.charAt(i) : 0;
      strip.style.setProperty('transform', 'translateY(' + (-start * 10) + '%)');
      strip.style.setProperty('transition-delay', ((target.length - 1 - i) * 70) + 'ms');
      strips.push([strip, +ch]);
      win.appendChild(strip);
      box.appendChild(win);
    }
    el.classList.add('lc-rolling');
    el.appendChild(box);
    void box.offsetWidth;                       // commit the start positions
    requestAnimationFrame(function () {
      strips.forEach(function (p) { p[0].style.setProperty('transform', 'translateY(' + (-p[1] * 10) + '%)'); });
    });
    setTimeout(function () {
      if (box.parentNode) box.remove();
      el.classList.remove('lc-rolling');
    }, 800 + target.length * 70);
  }

  function bubble(el, delta) {
    var host = el.closest('[data-card-nav], .lc-bubble-anchor') || el.parentElement;
    if (!host) return;
    host.classList.add('lc-bubble-host');
    var b = document.createElement('span');
    b.className = 'lc-bubble ' + (delta > 0 ? 'lc-pos' : 'lc-neg');
    b.setAttribute('aria-hidden', 'true');
    b.textContent = (delta > 0 ? '+' : '−') + Math.abs(delta);
    host.appendChild(b);
    setTimeout(function () { b.remove(); }, 1800);
  }

  // Show a new value: roll the digits, glow, "+N" bubble. -> true if changed.
  function set(el, value, opts) {
    if (!el) return false;
    var to = num(value);
    if (to === null) return false;
    var from = num(el.textContent);
    if (from === to) return false;
    roll(el, from, to);
    if (from === null || (opts && opts.quiet)) return true;
    el.classList.remove('lc-changed');
    void el.offsetWidth;
    el.classList.add('lc-changed');
    bubble(el, to - from);
    return true;
  }

  // ── 1. Card -> page ─────────────────────────────────────────────────
  var crossDocVT = 'CSSViewTransitionRule' in window;
  var made = [];

  function make(cls, parent) {
    var el = document.createElement('div');
    el.className = cls;
    el.setAttribute('aria-hidden', 'true');
    (parent || document.body).appendChild(el);
    made.push(el);
    return el;
  }

  function startBar() {
    var bar = make('lc-bar');
    void bar.offsetWidth;
    bar.classList.add('lc-run');
  }

  function contentRect() {
    var main = document.getElementById('main-content') || document.querySelector('.main') || document.body;
    var r = main.getBoundingClientRect();
    var top = Math.max(r.top, 0), left = Math.max(r.left, 0);
    return {top: top, left: left, width: Math.min(r.right, window.innerWidth) - left,
            height: window.innerHeight - top};
  }

  function skeleton() {
    var r = contentRect();
    var sk = make('lc-skel');
    sk.style.setProperty('top', r.top + 'px');
    sk.style.setProperty('left', r.left + 'px');
    sk.style.setProperty('width', r.width + 'px');
    sk.style.setProperty('height', r.height + 'px');
    ['lc-s-back', 'lc-s-title', 'lc-s-sub', 'lc-s-chip'].forEach(function (c) {
      var i = document.createElement('i'); i.className = c; sk.appendChild(i);
    });
    var rows = Math.max(3, Math.min(10, Math.floor((r.height - 180) / 52)));
    for (var n = 0; n < rows; n++) { var row = document.createElement('i'); row.className = 'lc-s-row'; sk.appendChild(row); }
    requestAnimationFrame(function () { sk.classList.add('lc-show'); });
    return sk;
  }

  function ghost(card) {
    var from = card.getBoundingClientRect();
    var r = contentRect();
    var g = card.cloneNode(true);
    g.removeAttribute('href');
    g.removeAttribute('id');
    g.querySelectorAll('[id]').forEach(function (n) { n.removeAttribute('id'); });
    g.classList.remove('lc-press', 'm-tilt', 'm-tilting');
    g.classList.add('lc-ghost');
    g.setAttribute('aria-hidden', 'true');
    g.style.setProperty('top', from.top + 'px');
    g.style.setProperty('left', from.left + 'px');
    g.style.setProperty('width', from.width + 'px');
    g.style.setProperty('height', from.height + 'px');
    document.body.appendChild(g);
    made.push(g);
    var tx = r.left + 32 - from.left, ty = r.top + 70 - from.top;
    var scale = Math.min(1.25, Math.max(.9, 300 / from.width));
    void g.offsetWidth;
    requestAnimationFrame(function () {
      g.style.setProperty('transform', 'translate(' + tx + 'px,' + ty + 'px) scale(' + scale + ')');
    });
  }

  function cleanup() {
    made.forEach(function (el) { if (el.parentNode) el.remove(); });
    made = [];
    document.querySelectorAll('.lc-press, .lc-vt-source').forEach(function (el) {
      el.classList.remove('lc-press', 'lc-vt-source');
    });
  }

  function onCardClick(ev) {
    var a = ev.target.closest && ev.target.closest('a[data-card-nav]');
    if (!a || ev.defaultPrevented || ev.button !== 0 || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return;
    if (a.target && a.target !== '_self') return;
    ev.preventDefault();
    var stat = a.querySelector('[data-live-stat]');
    try {
      sessionStorage.setItem(FROM_KEY, JSON.stringify({
        key: a.getAttribute('data-card-nav'), value: stat ? num(stat.textContent) : null, t: Date.now()}));
    } catch (e) { /* private mode: the page counts up from 0 instead */ }
    cleanup();
    startBar();
    a.classList.add('lc-press');
    if (!reduce) {
      skeleton();
      if (crossDocVT) a.classList.add('lc-vt-source');
      else ghost(a);
    }
    var href = a.href;
    setTimeout(function () { window.location.assign(href); }, reduce ? 0 : 140);
  }

  // Back/forward cache: the dashboard comes back exactly as it was left.
  window.addEventListener('pageshow', function (e) { if (e.persisted) cleanup(); });

  // ── Arrival: the page's count starts from the card's number ─────────
  function takeFrom(key) {
    var raw = null;
    try { raw = sessionStorage.getItem(FROM_KEY); } catch (e) { return null; }
    if (!raw) return null;
    try {
      var v = JSON.parse(raw);
      if (v && v.key === key && Date.now() - v.t < FROM_MAX_AGE) {
        sessionStorage.removeItem(FROM_KEY);
        return typeof v.value === 'number' ? v.value : null;
      }
    } catch (e) { /* ignore a bad entry */ }
    return null;
  }

  function arrive() {
    document.querySelectorAll('[data-live-count]').forEach(function (el) {
      var real = num(el.textContent);
      if (real === null) return;
      var from = takeFrom(el.getAttribute('data-live-count'));
      roll(el, from === null ? 0 : from, real);
    });
    if (reduce) return;
    document.querySelectorAll('tbody[data-live-rows]').forEach(function (body) {
      Array.prototype.slice.call(body.rows, 0, 16).forEach(function (tr, i) {
        tr.style.setProperty('--lc-d', (i * 35) + 'ms');
        tr.classList.add('lc-row-in');
      });
    });
  }

  // ── 3. Live pages ───────────────────────────────────────────────────
  function ago(t) {
    var s = Math.round((Date.now() - t) / 1000);
    return s < 5 ? 'Updated just now' : (s < 60 ? 'Updated ' + s + 's ago' : 'Updated ' + Math.round(s / 60) + 'm ago');
  }

  function addCsrf(root) {
    var meta = document.querySelector('meta[name="csrf-token"]');
    if (!meta) return;
    root.querySelectorAll('form').forEach(function (f) {
      if ((f.getAttribute('method') || '').toLowerCase() !== 'post' || f.querySelector('[name="_csrf_token"]')) return;
      var i = document.createElement('input');
      i.type = 'hidden'; i.name = '_csrf_token'; i.value = meta.content;
      f.insertBefore(i, f.firstChild);
    });
  }

  function swapRows(body, fresh) {
    var seen = {};
    Array.prototype.forEach.call(body.rows, function (tr) {
      var k = tr.getAttribute('data-row-key');
      if (k) seen[k] = true;
    });
    var nodes = Array.prototype.map.call(fresh.childNodes, function (n) { return document.importNode(n, true); });
    body.replaceChildren.apply(body, nodes);
    addCsrf(body);
    if (!Object.keys(seen).length) return;
    Array.prototype.forEach.call(body.rows, function (tr) {
      var k = tr.getAttribute('data-row-key');
      if (k && !seen[k]) tr.classList.add('lc-row-new');
    });
  }

  var snapshot = new WeakMap();     // tbody -> the server HTML it shows

  function livePage(sec) {
    var every = Math.max(10, num(sec.getAttribute('data-live-page')) || 20) * 1000;
    var last = Date.now();
    var busy = false;
    var stamps = sec.querySelectorAll('[data-live-stamp]');
    function tick() { stamps.forEach(function (s) { s.textContent = ago(last); }); }

    function refresh() {
      if (busy || document.hidden || !sec.id) return;
      busy = true;
      fetch(window.location.href, {credentials: 'same-origin', headers: {'X-Requested-With': 'hz-live'}})
        .then(function (res) {
          if (!res.ok || res.redirected) throw new Error('skip');
          return res.text();
        })
        .then(function (html) {
          // Parse into an inert <template>, not DOMParser: a DOMParser document
          // takes this page's CSP, and the fresh response's <style> nonces then
          // raise -- and report to /csp-report -- a violation every refresh.
          var tpl = document.createElement('template');
          tpl.innerHTML = html;
          var fresh = tpl.content.getElementById(sec.id);
          if (!fresh) return;
          // Leave a page alone while someone is typing in it or a dialog is open.
          var focus = document.activeElement;
          if (document.querySelector('dialog[open]') ||
              (focus && sec.contains(focus) && /^(INPUT|TEXTAREA|SELECT)$/.test(focus.tagName))) return;
          sec.querySelectorAll('[data-live-count]').forEach(function (el) {
            var f = fresh.querySelector('[data-live-count="' + el.getAttribute('data-live-count') + '"]');
            if (f) set(el, f.textContent);
          });
          sec.querySelectorAll('tbody[data-live-rows]').forEach(function (body, i) {
            var f = fresh.querySelectorAll('tbody[data-live-rows]')[i];
            if (f && f.innerHTML !== snapshot.get(body)) {
              swapRows(body, f);
              snapshot.set(body, f.innerHTML);
            }
          });
          last = Date.now();
          tick();
        })
        .catch(function () { /* offline or signed out: try again next time */ })
        .then(function () { busy = false; });
    }

    sec.querySelectorAll('tbody[data-live-rows]').forEach(function (body) {
      snapshot.set(body, body.innerHTML);
    });
    tick();
    setInterval(tick, 5000);
    setInterval(refresh, every);
    document.addEventListener('visibilitychange', function () {
      if (!document.hidden && Date.now() - last > every / 2) refresh();
    });
  }

  window.LiveCounts = {set: set, roll: roll, num: num};

  function ready(fn) {
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', fn);
    else fn();
  }
  document.addEventListener('click', onCardClick);
  ready(function () {
    // Live pages first: they keep the rows as the server sent them, before
    // arrive() adds its entrance classes.
    document.querySelectorAll('[data-live-page]').forEach(function (sec) {
      try { livePage(sec); } catch (e) { /* the page still works without it */ }
    });
    try { arrive(); } catch (e) { /* the numbers are already right */ }
  });
})();
