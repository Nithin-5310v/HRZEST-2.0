/* SOC console -- core: DOM builder, API client, router, shell.
 *
 * Security rule for every file in this console: event data (paths, identifiers,
 * user agents, log lines) is attacker-controlled. It is only ever placed in the
 * page as text nodes (h() / textContent). There is no innerHTML and no inline
 * handler anywhere, so a hostile string cannot become markup or script. */
(function () {
  'use strict';

  var body = document.body;
  var store = {
    get: function (k, d) { try { var v = localStorage.getItem('soc.' + k); return v == null ? d : v; } catch (e) { return d; } },
    set: function (k, v) { try { localStorage.setItem('soc.' + k, v); } catch (e) { /* storage unavailable: fine */ } }
  };
  var RANK = { viewer: 1, analyst: 2, admin: 3 };

  var SOC = window.SOC = {
    user: body.dataset.user,
    role: body.dataset.role,
    idle: Number(body.dataset.idle) || 900,
    loki: body.dataset.loki === '1',
    hours: Number(store.get('hours', 24)) || 24,
    views: {},
    skew: 0,
    charts: [],
    timers: [],
    store: store,
    can: function (min) { return RANK[SOC.role] >= RANK[min]; }
  };

  /* ---------- DOM builder ---------- */
  function h(tag, attrs) {
    var el = document.createElement(tag);
    if (attrs) {
      Object.keys(attrs).forEach(function (k) {
        var v = attrs[k];
        if (v == null || v === false) return;
        if (k === 'class') el.className = v;
        else if (k === 'text') el.textContent = v;
        else if (k.slice(0, 2) === 'on' && typeof v === 'function') el.addEventListener(k.slice(2), v);
        else el.setAttribute(k, v === true ? '' : String(v));
      });
    }
    for (var i = 2; i < arguments.length; i++) append(el, arguments[i]);
    return el;
  }
  function append(el, kid) {
    if (kid == null || kid === false) return;
    if (Array.isArray(kid)) { kid.forEach(function (k) { append(el, k); }); return; }
    el.appendChild(kid && kid.nodeType ? kid : document.createTextNode(String(kid)));
  }
  var SVG = 'http://www.w3.org/2000/svg';
  var ICONS = {
    overview: 'M3 12l9-8 9 8M5 10v10h5v-6h4v6h5V10',
    alerts: 'M12 3l9 16H3L12 3zM12 10v4M12 17h.01',
    events: 'M4 6h16M4 12h16M4 18h10',
    entity: 'M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM21 21l-5-5',
    analysis: 'M7 3h8l4 4v14H7zM15 3v5h5M10 13h6M10 17h6',
    cases: 'M4 7h16v12H4zM9 7V4h6v3',
    response: 'M12 3l8 3v6c0 4.5-3.2 8.2-8 9-4.8-.8-8-4.5-8-9V6l8-3z',
    tenants: 'M3 21V8l9-5 9 5v13M9 21v-7h6v7',
    fraud: 'M12 2a7 7 0 0 1 7 7c0 5-7 13-7 13S5 14 5 9a7 7 0 0 1 7-7zM12 8v3M12 14h.01',
    detections: 'M12 2v4M12 18v4M2 12h4M18 12h4M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8z',
    integrity: 'M9 12l2 2 4-4M12 3l8 3v6c0 4.5-3.2 8.2-8 9-4.8-.8-8-4.5-8-9V6l8-3z',
    posture: 'M4 20V10M10 20V4M16 20v-7M22 20H2',
    logs: 'M4 5h16v14H4zM8 10l3 2-3 2M13 14h4',
    admin: 'M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM4 21a8 8 0 0 1 16 0',
    traffic: 'M3 12h4l3 7 4-14 3 7h4',
    health: 'M3 5h18v10H3zM8 21h8M12 15v6M7 10h2l1.5-3 2 6 1.5-3h3',
    responsetimes: 'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM12 7v5l3 2',
    // stat-tile icons
    error: 'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM9 9l6 6M15 9l-6 6',
    lock: 'M6 11h12v10H6zM8 11V7a4 4 0 0 1 8 0v4',
    target: 'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM12 7a5 5 0 1 0 0 10 5 5 0 0 0 0-10zM12 11a1 1 0 1 0 0 2 1 1 0 0 0 0-2z',
    globe: 'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM3 12h18M12 3c3 3.5 3 14.5 0 18M12 3c-3 3.5-3 14.5 0 18',
    ban: 'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM5.6 5.6l12.8 12.8',
    watch: 'M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12zM12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6z'
  };
  function icon(name) {
    var s = document.createElementNS(SVG, 'svg');
    s.setAttribute('width', '18'); s.setAttribute('height', '18'); s.setAttribute('viewBox', '0 0 24 24');
    s.setAttribute('fill', 'none'); s.setAttribute('stroke', 'currentColor'); s.setAttribute('stroke-width', '1.8');
    s.setAttribute('stroke-linecap', 'round'); s.setAttribute('stroke-linejoin', 'round'); s.setAttribute('aria-hidden', 'true');
    var p = document.createElementNS(SVG, 'path'); p.setAttribute('d', ICONS[name] || ICONS.events); s.appendChild(p);
    return s;
  }
  SOC.h = h; SOC.icon = icon;

  /* ---------- formatting ---------- */
  var fmt = SOC.fmt = {
    n: function (v) { return v == null ? '–' : Number(v).toLocaleString(); },
    bytes: function (b) {
      if (b == null) return '–';
      var u = ['B', 'KB', 'MB', 'GB'], i = 0, x = Number(b);
      while (x >= 1024 && i < u.length - 1) { x /= 1024; i++; }
      return (i ? x.toFixed(1) : x) + ' ' + u[i];
    },
    // Timestamps arrive as the database's own wall clock with no zone (UTC on
    // the live server). SOC.skew is the gap between that clock and this
    // browser (set from /pulse), so subtracting it gives the real moment,
    // which is then shown in the viewer's own time zone.
    instant: function (s) {
      if (!s) return NaN;
      var t = Date.parse(String(s).replace(' ', 'T').slice(0, 19) + 'Z');
      return isNaN(t) ? NaN : t - SOC.skew;
    },
    time: function (s) {
      if (!s) return '–';
      var t = fmt.instant(s);
      if (isNaN(t)) return String(s).replace('T', ' ').slice(0, 19);
      var d = new Date(t), p = function (n) { return (n < 10 ? '0' : '') + n; };
      return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate()) + ' ' + p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds());
    },
    // Hover text for a time: the same local time, to the second, with the zone it
    // is in -- never the server's raw clock, which disagreed with the cell.
    full: function (s) {
      var t = fmt.time(s);
      return t === '–' || isNaN(fmt.instant(s)) ? t : t + (fmt.zone ? ' ' + fmt.zone : '');
    },
    zone: (function () {
      try { return Intl.DateTimeFormat().resolvedOptions().timeZone || ''; } catch (e) { return ''; }
    }()),
    ago: function (s) {
      var t = fmt.instant(s);
      if (isNaN(t)) return '';
      var d = Math.max(0, (Date.now() - t) / 1000);
      if (d < 60) return Math.floor(d) + 's ago';
      if (d < 3600) return Math.floor(d / 60) + 'm ago';
      if (d < 86400) return Math.floor(d / 3600) + 'h ago';
      return Math.floor(d / 86400) + 'd ago';
    },
    pct: function (a, b) { return b ? Math.round(100 * a / b) + '%' : '0%'; }
  };

  /* ---------- API client ---------- */
  function qs(q) {
    if (!q) return '';
    var parts = [];
    Object.keys(q).forEach(function (k) {
      if (q[k] !== '' && q[k] != null) parts.push(encodeURIComponent(k) + '=' + encodeURIComponent(q[k]));
    });
    return parts.length ? '?' + parts.join('&') : '';
  }
  function csrf() { var m = document.querySelector('meta[name="csrf-token"]'); return m ? m.content : ''; }
  // poll: a background refresh, which must not count as activity for the idle
  // sign-out (X-SOC-Poll). shell: data for the page frame (pulse, badges, places,
  // the session check), not for the view on screen -- its success must not make a
  // view whose own refresh keeps failing look up to date.
  function request(method, url, payload, poll, shell) {
    var init = { method: method, credentials: 'same-origin', headers: { 'Accept': 'application/json' } };
    if (payload instanceof FormData) init.body = payload;
    else if (payload !== undefined) { init.headers['Content-Type'] = 'application/json'; init.body = JSON.stringify(payload); }
    if (method !== 'GET') init.headers['X-CSRF-Token'] = csrf();
    if (poll) init.headers['X-SOC-Poll'] = '1';
    var view = current, track = method === 'GET' && !shell;
    return fetch(url, init).then(function (res) {
      if (res.status === 401) { window.location.href = '/socperson/login'; var out = new Error('Signed out'); out.signedOut = true; throw out; }
      var json = (res.headers.get('content-type') || '').indexOf('json') >= 0;
      return (json ? res.json() : Promise.resolve(null)).then(function (data) {
        if (!res.ok || (data && data.ok === false)) {
          var e = new Error((data && data.msg) || ('Request failed (' + res.status + ')')); e.status = res.status; throw e;
        }
        if (method === 'GET') SOC.lastSync = Date.now();
        if (track) markView(view, url, true);
        return data;
      });
    }).catch(function (err) {
      if (track && !err.signedOut) markView(view, url, false);
      throw err;
    });
  }
  SOC.api = {
    get: function (u, q, poll, shell) { return request('GET', u + qs(q), undefined, poll, shell); },
    post: function (u, b) { return request('POST', u, b === undefined ? {} : b); },
    form: function (u, fd) { return request('POST', u, fd); },
    qs: qs
  };

  /* ---------- small components ---------- */
  var LEVEL_SEV = { CRITICAL: 'critical', ERROR: 'high', WARNING: 'medium', INFO: 'info' };
  SOC.chip = function (text, cls) { return h('span', { class: 'chip ' + (cls || 'plain') }, text); };
  SOC.sev = function (sev) { return SOC.chip(sev, 'sev-' + (sev || 'info')); };
  SOC.level = function (level) { return SOC.sev(LEVEL_SEV[level] || 'info'); };
  SOC.mitre = function (ids) {
    return (ids || []).filter(function (id) { return /^T\d{4}(\.\d{3})?$/.test(id); }).map(function (id) {
      return h('a', { class: 'chip mitre', target: '_blank', rel: 'noopener noreferrer', title: 'MITRE ATT&CK ' + id,
        href: 'https://attack.mitre.org/techniques/' + id.replace('.', '/') + '/' }, id);
    });
  };
  /* ---------- IP locations ----------
   * Approximate, from the GeoIP files on the server (utils/ip_geo.py): no address
   * is sent to an outside service. SOC.ipPlace() returns an empty span at once;
   * the addresses of everything rendered in the same pass go out in one
   * /socperson/api/geo request, and each answer is kept for the session. */
  var geo = { known: new Map(), waiting: new Map(), queue: new Set(), timer: null, off: false };
  var GEO_SCOPE = { loopback: 'this server', 'link-local': 'link-local', private: 'private network',
    shared: 'carrier NAT', multicast: 'multicast', reserved: 'reserved range' };
  SOC.geoText = function (g) {
    if (!g) return '';
    if (g.scope !== 'public') return GEO_SCOPE[g.scope] || '';
    return [g.city, g.country_code || g.country].filter(Boolean).join(', ') || g.org || 'location unknown';
  };
  SOC.geoTitle = function (g) {
    if (!g || g.scope !== 'public') return '';
    var lines = [[g.city, g.region, g.country].filter(Boolean).join(', ') || 'Location unknown'];
    if (g.asn || g.org) lines.push('Network: ' + [g.asn ? 'AS' + g.asn : '', g.org || ''].filter(Boolean).join(' '));
    lines.push('Approximate: from the GeoIP database on the server');
    return lines.join('\n');
  };
  function geoFill(el, g) {
    var text = SOC.geoText(g);
    el.textContent = text;
    el.title = SOC.geoTitle(g);
    el.hidden = !text;
  }
  function geoFlush() {
    geo.timer = null;
    var ips = Array.from(geo.queue);
    geo.queue.clear();
    for (var i = 0; i < ips.length; i += 50) send(ips.slice(i, i + 50));
    function send(chunk) {
      var settle = function (results) {
        chunk.forEach(function (ip) {
          var g = (results && results[ip]) || null;
          geo.known.set(ip, g);
          (geo.waiting.get(ip) || []).forEach(function (el) { geoFill(el, g); });
          geo.waiting.delete(ip);
        });
      };
      // Sent as a poll: filling in locations is not the analyst doing something.
      SOC.api.get('/socperson/api/geo', { ips: chunk.join(',') }, true, true).then(function (d) {
        if (!d.available) geo.off = true;
        settle(d.results);
      }, function () {
        // Leave these blank and unremembered: the next render asks again.
        chunk.forEach(function (ip) { geo.waiting.delete(ip); });
      });
    }
  }
  SOC.ipPlace = function (ip) {
    if (!ip || geo.off) return null;
    var el = h('span', { class: 'geo' });
    el.hidden = true;
    if (geo.known.has(ip)) { geoFill(el, geo.known.get(ip)); return el; }
    if (geo.known.size > 5000) geo.known.clear();
    if (!geo.waiting.has(ip)) { geo.waiting.set(ip, []); geo.queue.add(ip); }
    geo.waiting.get(ip).push(el);
    if (!geo.timer) geo.timer = setTimeout(geoFlush, 0);
    return el;
  };
  SOC.ipLink = function (ip) {
    if (!ip) return h('span', { class: 'muted' }, '–');
    var cp = h('button', { type: 'button', class: 'copy-ico', 'aria-label': 'Copy ' + ip, title: 'Copy ' + ip,
      onclick: function (e) { e.preventDefault(); e.stopPropagation(); SOC.copy(ip); } }, '⧉');
    return h('span', { class: 'ip' }, h('a', { class: 'mono', href: '#/entity?ip=' + encodeURIComponent(ip), title: 'Look up ' + ip }, ip),
      cp, SOC.ipPlace(ip));
  };
  SOC.idLink = function (id) {
    return id && id !== 'None' ? h('a', { href: '#/entity?identifier=' + encodeURIComponent(id), title: 'Look up ' + id }, id) : h('span', { class: 'muted' }, '–');
  };
  SOC.kpi = function (label, value, sub, cls, href, ico) {
    var kids = [ico ? h('span', { class: 'ico' }, icon(ico)) : null, h('div', { class: 'lbl' }, label), h('div', { class: 'val' }, value),
      sub ? h('div', { class: 'sub' }, sub) : null];
    return href
      ? h('a', { class: 'card kpi link ' + (cls || ''), href: href, title: 'What does this mean? Open the analyst brief' }, kids)
      : h('div', { class: 'card kpi ' + (cls || '') }, kids);
  };
  // Link to the analyst brief for one Overview slice (see utils/soc_playbooks.py).
  SOC.explainHref = function (kind, value) { return '#/explain' + SOC.api.qs({ kind: kind, value: value }); };
  SOC.card = function (title, content, actions) {
    return h('section', { class: 'card' },
      h('header', null, h('h3', null, title), h('span', { class: 'spacer' }), actions || null), content);
  };
  SOC.empty = function (msg) { return h('div', { class: 'empty' }, msg || 'Nothing to show.'); };
  SOC.skeleton = function () { return h('div', null, h('div', { class: 'skel' }), h('div', { class: 'skel' }), h('div', { class: 'skel' })); };
  SOC.callout = function (msg, kind) { return h('div', { class: 'callout ' + (kind || '') }, msg); };
  SOC.bars = function (items, opts) {
    opts = opts || {};
    var max = Math.max.apply(null, items.map(function (i) { return i.value; }).concat([1]));
    return h('div', { class: 'hbars' }, items.map(function (i) {
      var fill = h('i'); fill.style.width = Math.max(2, Math.round(100 * i.value / max)) + '%';
      return h('div', null, h('span', { class: 'lbl', title: i.label }, i.href ? h('a', { href: i.href }, i.label) : i.label),
        h('span', { class: 'bar ' + (i.cls || opts.cls || '') }, fill), h('span', { class: 'mono' }, fmt.n(i.value)));
    }));
  };
  SOC.table = function (o) {
    if (!o.rows || !o.rows.length) return SOC.empty(o.empty);
    var rowsData = o.rows.slice();
    var sortCol = null, sortDir = 1;
    var tbody = h('tbody');
    function makeRow(r) {
      var tr = h('tr', { class: o.onRow ? 'click' : '', tabindex: o.onRow ? '0' : null });
      o.columns.forEach(function (c) {
        var v = c.render ? c.render(r) : r[c.key];
        tr.appendChild(h('td', { class: (c.num ? 'num ' : '') + (c.cls || '') }, v == null || v === '' ? h('span', { class: 'muted' }, '–') : v));
      });
      if (o.onRow) {
        tr.addEventListener('click', function (e) { if (!e.target.closest('a,button,input,select')) o.onRow(r); });
        tr.addEventListener('keydown', function (e) { if (e.key === 'Enter' && e.target === tr) o.onRow(r); });
      }
      return tr;
    }
    function renderBody() {
      tbody.textContent = '';
      rowsData.forEach(function (r) { tbody.appendChild(makeRow(r)); });
    }
    function sortVal(c, r) {
      if (typeof c.sort === 'function') return c.sort(r);
      return c.key ? r[c.key] : '';
    }
    var ths = [];
    var head = h('tr', null, o.columns.map(function (c) {
      var canSort = c.sort !== false && (c.sort || (o.sortable && (c.key || typeof c.sort === 'function')));
      var th = h('th', { class: c.num ? 'num' : '' });
      ths.push({ th: th, col: c });
      if (!canSort) {
        if (c.headerNode) th.appendChild(c.headerNode);
        else th.textContent = c.label;
        return th;
      }
      var btn = h('button', { type: 'button', class: 'th-sort', onclick: function () {
        if (sortCol === c) sortDir = -sortDir;
        else { sortCol = c; sortDir = c.num ? -1 : 1; }
        rowsData.sort(function (a, b) {
          var va = sortVal(c, a), vb = sortVal(c, b);
          if (va == null && vb == null) return 0;
          if (va == null) return 1;
          if (vb == null) return -1;
          if (c.num || (typeof va === 'number' && typeof vb === 'number')) return (Number(va) - Number(vb)) * sortDir;
          return String(va).localeCompare(String(vb), undefined, { numeric: true, sensitivity: 'base' }) * sortDir;
        });
        ths.forEach(function (item) {
          if (item.col === c) item.th.setAttribute('aria-sort', sortDir === 1 ? 'ascending' : 'descending');
          else item.th.removeAttribute('aria-sort');
        });
        renderBody();
      } }, c.label, h('span', { class: 'sort-ind', 'aria-hidden': 'true' }));
      th.appendChild(btn);
      return th;
    }));
    renderBody();
    return h('div', { class: 'tbl-wrap' }, h('table', { class: 'tbl' }, h('thead', null, head), tbody));
  };
  SOC.seg = function (options, current, onChange) {
    var wrap = h('div', { class: 'seg', role: 'group' });
    options.forEach(function (o) {
      var b = h('button', { type: 'button', 'aria-pressed': String(o.value === current) }, o.label);
      b.addEventListener('click', function () {
        Array.prototype.forEach.call(wrap.children, function (x) { x.setAttribute('aria-pressed', 'false'); });
        b.setAttribute('aria-pressed', 'true'); onChange(o.value);
      });
      wrap.appendChild(b);
    });
    return wrap;
  };
  SOC.kv = function (pairs) {
    var dl = h('dl', { class: 'kv' });
    pairs.forEach(function (p) { if (p) { dl.appendChild(h('dt', null, p[0])); dl.appendChild(h('dd', null, p[1] == null || p[1] === '' ? h('span', { class: 'muted' }, '–') : p[1])); } });
    return dl;
  };
  SOC.pre = function (text) { return h('pre', { class: 'pre' }, text); };
  SOC.copy = function (text) {
    var done = function () { SOC.toast('Copied', 'good'); };
    if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(text).then(done, function () { SOC.toast('Copy failed', 'bad'); });
  };
  SOC.savedFilters = function (storageKey, getCurrent, onApply) {
    var load = function () {
      try { var p = JSON.parse(localStorage.getItem(storageKey) || '[]'); return Array.isArray(p) ? p : []; } catch (e) { return []; }
    };
    var persist = function (list) {
      try { localStorage.setItem(storageKey, JSON.stringify(list)); } catch (e) { /* storage unavailable */ }
    };
    var wrap = h('div', { class: 'saved-filters row' });
    var naming = false;
    function draw() {
      wrap.textContent = '';
      var list = load();
      list.forEach(function (f) {
        wrap.appendChild(h('span', { class: 'saved-pill' },
          h('button', { type: 'button', class: 'saved-pill-apply', onclick: function () { onApply(f.filters); } }, f.name),
          h('button', { type: 'button', class: 'saved-pill-del', 'aria-label': 'Delete saved filter ' + f.name, onclick: function () {
            persist(list.filter(function (x) { return x.name !== f.name; }));
            draw();
          } }, '×')));
      });
      if (naming) {
        var inp = h('input', { class: 'input saved-name-inp', type: 'text', maxlength: '30', placeholder: 'Name this view…', 'aria-label': 'Saved view name' });
        var save = function () {
          var name = inp.value.trim().slice(0, 30);
          if (!name) return;
          var next = list.filter(function (x) { return x.name !== name; }).concat([{ name: name, filters: getCurrent() }]).slice(-10);
          persist(next); naming = false; draw();
        };
        inp.addEventListener('keydown', function (e) {
          if (e.key === 'Enter') { e.preventDefault(); save(); }
          else if (e.key === 'Escape') { e.preventDefault(); naming = false; draw(); }
        });
        wrap.append(inp, h('button', { type: 'button', class: 'btn small', onclick: save }, 'Save'),
          h('button', { type: 'button', class: 'btn ghost small', onclick: function () { naming = false; draw(); } }, 'Cancel'));
        setTimeout(function () { inp.focus(); }, 0);
      } else {
        wrap.appendChild(h('button', { type: 'button', class: 'btn ghost small', onclick: function () { naming = true; draw(); } }, '★ Save view'));
      }
    }
    draw();
    return wrap;
  };
  SOC.download = function (name, text, type) {
    var a = h('a', { href: URL.createObjectURL(new Blob([text], { type: type || 'text/plain' })), download: name });
    document.body.appendChild(a); a.click(); a.remove();
  };

  /* ---------- toast, drawer ---------- */
  SOC.toast = function (msg, kind) {
    var t = h('div', { class: 'toast ' + (kind || ''), role: kind === 'bad' ? 'alert' : 'status' }, msg);
    document.getElementById('toasts').appendChild(t);
    setTimeout(function () { t.remove(); }, kind === 'bad' ? 7000 : 3500);
  };
  // Soft confirm / prompt -- in-page instead of window.confirm()/prompt(),
  // which show the browser's own "<host> says" box. Promise-based:
  // SOC.confirm(msg).then(ok => ...), SOC.prompt(msg).then(value|null => ...).
  function dialog(msg, opts) {
    return new Promise(function (resolve) {
      var prev = document.activeElement;
      var input = opts.input ? h('input', { class: 'input', type: opts.inputType || 'text', 'aria-label': msg }) : null;
      var cancel = h('button', { class: 'btn ghost', type: 'button' }, 'Cancel');
      var ok = h('button', { class: 'btn' + (opts.danger ? ' danger' : ''), type: 'button' }, opts.okText || 'OK');
      var box = h('div', { class: 'soc-dialog', role: 'alertdialog', 'aria-modal': 'true' },
        h('p', { class: 'soc-dialog-msg' }, msg), input, h('div', { class: 'row soc-dialog-actions' }, cancel, ok));
      var wrap = h('div', { class: 'soc-dialog-wrap' }, box);
      document.body.appendChild(wrap);
      var close = function (v) {
        document.removeEventListener('keydown', onKey, true);
        wrap.remove();
        if (prev && prev.focus) prev.focus();
        resolve(v);
      };
      var no = function () { close(input ? null : false); };
      var yes = function () { close(input ? input.value : true); };
      var onKey = function (e) {
        if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); no(); }
        else if (e.key === 'Enter' && (!input || document.activeElement === input)) { e.preventDefault(); yes(); }
      };
      cancel.addEventListener('click', no);
      ok.addEventListener('click', yes);
      wrap.addEventListener('click', function (e) { if (e.target === wrap) no(); });
      document.addEventListener('keydown', onKey, true);
      (input || ok).focus();
    });
  }
  SOC.confirm = function (msg, opts) { return dialog(msg, Object.assign({ danger: true }, opts || {})); };
  SOC.prompt = function (msg, opts) { return dialog(msg, Object.assign({ input: true }, opts || {})); };
  // `shown` moves on with every open and close. A drawer that fills in after a
  // request (an event, a case) keeps what open() returned and checks showing()
  // before filling, so a reply that arrives after the drawer was closed,
  // replaced, or left (route() closes it) can't reopen it over another view.
  var drawerEl = document.getElementById('drawer'), scrim = document.getElementById('scrim'), lastFocus = null, shown = 0;
  SOC.drawer = {
    open: function (title, node) {
      if (drawerEl.hidden) lastFocus = document.activeElement;   // not the drawer's own Close when it refills
      document.getElementById('drawerTitle').textContent = title;
      var b = document.getElementById('drawerBody'); b.textContent = ''; b.appendChild(node);
      drawerEl.hidden = false; scrim.hidden = false;
      document.getElementById('drawerClose').focus();
      return ++shown;
    },
    close: function () {
      shown++;
      drawerEl.hidden = true; scrim.hidden = true;
      if (lastFocus && lastFocus.focus) lastFocus.focus();
    },
    isOpen: function () { return !drawerEl.hidden; },
    showing: function (token) { return token === shown && !drawerEl.hidden; }
  };
  document.getElementById('drawerClose').addEventListener('click', SOC.drawer.close);
  scrim.addEventListener('click', SOC.drawer.close);
  document.addEventListener('keydown', function (e) {
    if (!SOC.drawer.isOpen()) return;
    if (e.key === 'Escape') { SOC.drawer.close(); return; }
    if (e.key === 'Tab') {   // keep focus inside the dialog
      var f = drawerEl.querySelectorAll('a[href],button:not([disabled]),input,select,textarea,[tabindex="0"]');
      if (!f.length) return;
      var first = f[0], last = f[f.length - 1];
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
    }
  });

  /* ---------- charts ---------- */
  SOC.cssVar = function (n) { return getComputedStyle(document.documentElement).getPropertyValue(n).trim(); };
  SOC.chart = function (canvas, config) {
    if (!window.Chart) return null;
    window.Chart.defaults.color = SOC.cssVar('--muted');
    window.Chart.defaults.borderColor = SOC.cssVar('--grid');
    window.Chart.defaults.font.family = getComputedStyle(document.body).fontFamily;
    config.options = config.options || {};
    config.options.maintainAspectRatio = false;
    // A view that redraws itself (Overview every 15 s, a wall screen all day) left
    // every earlier chart alive until the next navigation. Every view attaches its
    // canvas before drawing on it, so a chart whose canvas has left the page is
    // one an earlier redraw replaced.
    SOC.charts = SOC.charts.filter(function (old) {
      if (old.canvas && old.canvas.isConnected) return true;
      try { old.destroy(); } catch (e) { /* already gone */ }
      return false;
    });
    var c = new window.Chart(canvas, config);
    SOC.charts.push(c);
    return c;
  };
  // Wraps a view's redraw so a slow one is never overlapped: a refresh asked for
  // while one is running waits for it, then runs once. Overlapping requests each
  // held a worker and a database connection, and an older answer that finished
  // last painted over a newer one.
  SOC.serial = function (fn) {
    var running = false, again = false;
    function run() {
      if (running) { again = true; return; }
      running = true; again = false;
      Promise.resolve().then(fn).catch(function () { /* shown by the live tag */ }).then(function () {
        running = false;
        if (again) run();
      });
    }
    return run;
  };
  function destroyCharts() { SOC.charts.forEach(function (c) { try { c.destroy(); } catch (e) { /* already gone */ } }); SOC.charts = []; }

  /* ---------- router ---------- */
  var current = null, viewRoot = document.getElementById('view');
  var liveSubs = { events: [], pulse: [] };
  // The view on screen: when its own data last loaded, and which of its requests
  // failed last time. The live tag reads this, not the pulse, so a view whose
  // refresh keeps failing is never labelled live.
  var viewHealth = { ok: 0, failing: {} };
  function markView(view, url, ok) {
    if (view !== current || !view) return;     // a late answer for a view already left
    var key = url.split('?')[0];
    if (ok) { viewHealth.ok = Date.now(); delete viewHealth.failing[key]; }
    else viewHealth.failing[key] = true;
  }
  function parseHash() {
    var raw = (location.hash || '#/overview').replace(/^#\/?/, '');
    var parts = raw.split('?'), params = {};
    (parts[1] || '').split('&').forEach(function (kv) {
      if (!kv) return;
      var i = kv.indexOf('='), k = decodeURIComponent(kv.slice(0, i < 0 ? undefined : i));
      params[k] = i < 0 ? '' : decodeURIComponent(kv.slice(i + 1).replace(/\+/g, ' '));
    });
    return { name: parts[0] || 'overview', params: params };
  }
  SOC.go = function (name, params) {
    var hash = '#/' + name + SOC.api.qs(params);
    // Setting the address it already has fires no hashchange, so Filter / Look up
    // pressed again with the same values, or the tab you are on, used to do nothing.
    if (location.hash === hash) route();
    else location.hash = hash;
  };
  function clearTimers() { SOC.timers.forEach(clearInterval); SOC.timers = []; liveSubs = { events: [], pulse: [] }; }
  function route() {
    var r = parseHash(), view = SOC.views[r.name];
    if (!view || !SOC.can(view.min || 'viewer')) { SOC.go('overview'); return; }
    clearTimers(); destroyCharts();
    // Leaving a view closes its drawer. The first render waits for the pulse, and
    // Passkeys (side bar) works before it, so that one leaves an open drawer be.
    if (current && SOC.drawer.isOpen()) SOC.drawer.close();
    document.getElementById('title').textContent = view.title || view.label;
    document.title = (view.title || view.label) + ' · SOC';
    Array.prototype.forEach.call(document.querySelectorAll('#nav a'), function (a) {
      if (a.dataset.view === r.name) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
    });
    document.getElementById('side').classList.remove('open');
    document.getElementById('menuBtn').setAttribute('aria-expanded', 'false');
    // Each navigation renders into its own box. A view that is still awaiting its
    // data when you move on (e.g. Overview right after sign-in, then a quick click
    // to Events) used to finish later and paint itself over the new view, and hook
    // its polls and live-feed handlers onto it. Now its late writes land in a
    // detached box nobody sees, and its timers/subscriptions are refused.
    var me = current = { view: view, params: r.params };
    viewHealth = { ok: 0, failing: {} };
    var alive = function () { return current === me; };
    var root = document.createElement('div');
    root.appendChild(SOC.skeleton());
    viewRoot.textContent = ''; viewRoot.appendChild(root);
    var ctl = {
      params: r.params,
      alive: alive,
      poll: function (fn, ms) {
        if (!alive()) return;
        SOC.timers.push(setInterval(function () { if (!document.hidden && !SOC.paused && alive()) fn(); }, ms));
      },
      // Live feed: fn(events) when new security events arrive, fn(pulse) every few seconds.
      onEvents: function (fn) { if (alive()) liveSubs.events.push(fn); },
      onPulse: function (fn) { if (alive()) liveSubs.pulse.push(fn); }
    };
    Promise.resolve().then(function () { return view.render(root, ctl); }).then(function () {
      if (alive()) viewRoot.focus({ preventScroll: true });
    }).catch(function (err) {
      if (!alive()) return;
      root.textContent = '';
      var retry = h('button', { class: 'btn small', type: 'button' }, 'Retry');
      retry.addEventListener('click', route);
      root.appendChild(SOC.callout([(err && err.message) || 'Something went wrong. ', ' ', retry], 'bad'));
    });
  }
  SOC.reload = route;
  SOC.register = function (def) { SOC.views[def.id] = def; };

  /* ---------- shell ---------- */
  var GROUPS = [
    ['Monitor', ['overview', 'alerts', 'events', 'traffic', 'health', 'firewall', 'siem', 'xdr']],
    ['Investigate', ['entity', 'analysis', 'logs', 'cases', 'tools']],
    ['Respond', ['banreview', 'response', 'watchlist']],
    ['Assess', ['responsetimes', 'tenants', 'fraud', 'detections', 'integrity', 'posture']],
    ['Administer', ['admin']]
  ];
  function buildNav() {
    var nav = document.getElementById('nav'); nav.textContent = '';
    GROUPS.forEach(function (g) {
      var items = g[1].filter(function (id) { var v = SOC.views[id]; return v && SOC.can(v.min || 'viewer'); });
      if (!items.length) return;
      nav.appendChild(h('div', { class: 'sep' }, g[0]));
      items.forEach(function (id) {
        var v = SOC.views[id];
        nav.appendChild(h('a', { href: '#/' + id, 'data-view': id }, icon(v.icon || id), h('span', null, v.label), h('span', { class: 'count', id: 'badge-' + id, hidden: true })));
      });
    });
  }
  function setBadge(id, n) {
    var b = document.getElementById('badge-' + id);
    if (!b) return;
    b.hidden = !n; b.textContent = n > 99 ? '99+' : String(n);
  }
  function applyPulse(p) {
    var t = document.getElementById('threat');
    t.className = 'threat ' + p.threat.level;
    t.textContent = p.threat.level;
    t.title = p.threat.reasons.join('. ');
    var ts = Date.parse(String(p.now).replace(' ', 'T').slice(0, 19) + 'Z');
    if (!isNaN(ts)) SOC.skew = ts - Date.now();
    setBadge('alerts', p.alerts_new != null ? p.alerts_new : p.alerts_24h); setBadge('cases', p.open_cases);
    applyEngine(p.engine);
    applyOverdue(p.overdue);
    applyCertin(p.certin);
    SOC.pulse = p;
  }
  // Shown only when detection is not healthy: a quiet console must mean quiet
  // activity, not rules that stopped running (Detections has the details).
  var ENGINE_TAG = {
    stalled: ['Detections stopped', 'The detection engine has not run for a while: nothing is being detected. Open Detections.'],
    failing: ['Detection rules failing', 'Some detection rules failed in the latest run: those patterns are not being watched. Open Detections.'],
    never: ['Detections not run yet', 'No run of the detection engine is recorded. Open Detections.']
  };
  function applyEngine(e) {
    var tag = document.getElementById('engineTag');
    if (!tag) return;
    var m = ENGINE_TAG[(e && e.state) || ''];
    tag.className = 'threat engine ' + ((e && e.state) || '');
    tag.textContent = m ? m[0] : '';            // empty hides it (.threat:empty)
    tag.title = m ? m[1] : '';
  }
  // Shown only when something urgent waits past its target: critical alerts nobody
  // acknowledged, critical / high cases nobody responded to (utils/soc_response.py).
  function applyOverdue(o) {
    var tag = document.getElementById('slaTag');
    if (!tag) return;
    var n = o ? (o.alerts || 0) + (o.cases || 0) : 0;
    tag.className = 'threat engine overdue';
    tag.textContent = n ? n + ' overdue' : '';  // empty hides it (.threat:empty)
    tag.title = n ? [o.alerts ? o.alerts + ' critical alert' + (o.alerts === 1 ? '' : 's') + ' not acknowledged within ' + o.ack_minutes + ' minutes' : '',
      o.cases ? o.cases + ' urgent case' + (o.cases === 1 ? '' : 's') + ' nobody has responded to' : ''].filter(Boolean).join('; ') + '. Open Response times.' : '';
  }
  // Shown while a case marked reportable to CERT-In has not been reported: the
  // 6 hours run from when the incident was noticed (utils/soc_certin.py).
  function applyCertin(c) {
    var tag = document.getElementById('certinTag');
    if (!tag) return;
    var n = c ? c.pending || 0 : 0, left = c ? c.next_left_s : null;
    tag.className = 'threat engine certin' + (n && c.overdue ? ' overdue' : '');
    tag.href = n === 1 ? '#/cases?status=certin&open=' + c.case_id : '#/cases?status=certin';
    if (!n) { tag.textContent = ''; tag.title = ''; return; }    // empty hides it (.threat:empty)
    var short = function (s) { var m = Math.max(1, Math.floor(s / 60)); return m < 60 ? m + 'm' : Math.floor(m / 60) + 'h ' + (m % 60) + 'm'; };
    tag.textContent = c.overdue ? 'CERT-In report overdue' + (c.overdue > 1 ? ' (' + c.overdue + ')' : '') : 'CERT-In due in ' + short(left);
    tag.title = n + ' case' + (n === 1 ? '' : 's') + ' marked reportable to CERT-In and not yet reported' +
      (c.overdue ? ', ' + c.overdue + ' past the 6 hours' : '; the next is due in ' + short(left)) + '. Open Cases.';
  }
  SOC.refreshPulse = function (poll) {
    return SOC.api.get('/socperson/api/pulse', null, poll, true).then(applyPulse).catch(function () { /* transient */ });
  };

  /* ---------- live feed: Server-Sent Events from /socperson/api/stream ----------
   * Every response is short and ends with "retry: 5000", so the browser
   * reconnects every five seconds and sends the last event id it saw. It does not
   * count as activity for the idle sign-out. Closed while the tab is hidden; on a
   * refused connection it checks the session (a sign-out goes to the login page)
   * and tries again later; without EventSource it falls back to polling. */
  var stream = null, streamFailures = 0, fallbackTimer = null, seenIds = new Set();
  function notify(kind, payload) {
    if (SOC.paused && kind === 'events') return;
    liveSubs[kind].slice().forEach(function (fn) { try { fn(payload); } catch (e) { /* a view's own problem */ } });
  }
  function onStreamEvents(e) {
    var d;
    try { d = JSON.parse(e.data); } catch (x) { return; }
    var fresh = (d.events || []).filter(function (ev) { return !seenIds.has(ev.id); });
    fresh.forEach(function (ev) { seenIds.add(ev.id); });
    if (seenIds.size > 5000) seenIds = new Set(Array.from(seenIds).slice(-1000));
    if (fresh.length) notify('events', fresh);
  }
  function onStreamPulse(e) {
    var p;
    try { p = JSON.parse(e.data); } catch (x) { return; }
    streamFailures = 0;
    applyPulse(p);
    SOC.lastSync = Date.now();
    SOC.streaming = true;
    notify('pulse', p);
  }
  function stopStream() {
    if (stream) { stream.close(); stream = null; }
    SOC.streaming = false;
  }
  function startStream() {
    if (stream || document.hidden) return;
    if (!window.EventSource) {
      if (!fallbackTimer) fallbackTimer = setInterval(function () { if (!document.hidden) SOC.refreshPulse(true).then(function () { notify('pulse', SOC.pulse); }); }, 30000);
      return;
    }
    stream = new EventSource('/socperson/api/stream');
    stream.addEventListener('events', onStreamEvents);
    stream.addEventListener('pulse', onStreamPulse);
    stream.onerror = function () {
      if (!stream || stream.readyState !== 2) return;          // 2 = CLOSED; otherwise it is reconnecting by itself
      stopStream();
      streamFailures += 1;
      SOC.api.get('/socperson/api/me', null, true, true).then(function () {
        setTimeout(startStream, Math.min(60000, 5000 * streamFailures));
      }).catch(function () { setTimeout(startStream, 60000); });
    };
  }
  document.addEventListener('visibilitychange', function () { if (document.hidden) stopStream(); else startStream(); });

  function idleWatch() {
    var last = Date.now(), warned = false, bar = document.getElementById('idleWarn');
    ['mousemove', 'keydown', 'click', 'scroll', 'touchstart'].forEach(function (ev) {
      document.addEventListener(ev, function () { if (!warned) last = Date.now(); }, { passive: true });
    });
    document.getElementById('idleStay').addEventListener('click', function () {
      SOC.api.get('/socperson/api/me', null, false, true).then(function () { warned = false; last = Date.now(); bar.hidden = true; });
    });
    var leaving = false;
    setInterval(function () {
      var idle = (Date.now() - last) / 1000;
      if (idle >= SOC.idle) idleSignOut();
      else if (idle >= SOC.idle - 60) { warned = true; bar.hidden = false; }
    }, 5000);
    // End the session on the server, then show the sign-in page. Only opening
    // that page let a session the server still counted as fresh (its own clock
    // started a moment later) bounce straight back into the console.
    function idleSignOut() {
      if (leaving) return;
      leaving = true;
      var done = function () { window.location.href = '/socperson/login'; };
      fetch('/socperson/logout', { method: 'POST', credentials: 'same-origin', redirect: 'manual',
        headers: { 'X-CSRF-Token': csrf(), 'X-SOC-Poll': '1' } }).then(done, done);
    }
  }

  /* ---------- live indicator: how fresh is what is on screen ---------- */
  SOC.lastSync = 0;
  SOC.paused = false;
  var liveTickFn = null;
  SOC.togglePause = function (force) {
    SOC.paused = typeof force === 'boolean' ? force : !SOC.paused;
    var tag = document.getElementById('liveTag');
    if (tag) tag.setAttribute('aria-pressed', String(SOC.paused));
    if (liveTickFn) liveTickFn();
    SOC.toast(SOC.paused ? 'Live view updates paused' : 'Live view updates resumed', SOC.paused ? '' : 'good');
  };
  function liveWatch() {
    var tag = document.getElementById('liveTag'), txt = document.getElementById('liveText');
    if (!tag || !txt) return;
    var zone = fmt.zone;
    var about = 'Updates on its own while this tab is open. Click or press P to pause/resume. Times are in your time zone' + (zone ? ' (' + zone + ')' : '') + '.';
    var age = function (s) { return s < 5 ? 'just now' : s < 60 ? s + 's ago' : s < 3600 ? Math.floor(s / 60) + 'm ago' : Math.floor(s / 3600) + 'h ago'; };
    function tick() {
      if (SOC.paused) {
        tag.className = 'live paused';
        txt.textContent = 'Paused · click to resume';
        tag.title = 'Auto-refresh for the current view is paused (press P or click to resume). ' + about;
        return;
      }
      if (!SOC.lastSync) return;
      // A view whose own refresh failed is not live, however fresh the pulse is:
      // its numbers are from its last good load (or never loaded).
      var failing = Object.keys(viewHealth.failing).length > 0;
      if (failing) {
        tag.className = 'live stale';
        txt.textContent = viewHealth.ok ? 'Refresh failed · data from ' + age(Math.round((Date.now() - viewHealth.ok) / 1000)) : 'Refresh failed';
        tag.title = 'The latest refresh of this view failed; what is on screen is from its last successful load. ' +
          'It keeps retrying. ' + about;
        return;
      }
      var s = Math.round((Date.now() - SOC.lastSync) / 1000);
      var stale = s > 90 || document.hidden;
      tag.className = 'live' + (stale ? ' stale' : '');
      tag.title = about;
      txt.textContent = (stale ? 'Updated ' : 'Live · updated ') + age(s);
    }
    liveTickFn = tick;
    tag.addEventListener('click', function () { SOC.togglePause(); });
    setInterval(tick, 1000);
  }

  /* ---------- command palette & shortcuts ---------- */
  var paletteOpen = false;
  SOC.openPalette = function () {
    if (paletteOpen) return;
    paletteOpen = true;
    var prev = document.activeElement;
    var input = h('input', { class: 'input palette-input', type: 'search', placeholder: 'Jump to view, IP address, account, or event search…', 'aria-label': 'Quick jump' });
    var list = h('div', { class: 'palette-list', role: 'listbox' });
    var box = h('div', { class: 'palette', role: 'dialog', 'aria-modal': 'true', 'aria-label': 'Quick jump' },
      input, list, h('div', { class: 'palette-foot note' }, '↑↓ to navigate · Enter to open · Esc to close'));
    var wrap = h('div', { class: 'palette-wrap' }, box);
    document.body.appendChild(wrap);

    var items = [], active = 0, remote = { cases: [], ips: [], accounts: [] }, searchTimer = null, searchSeq = 0;
    var views = [];
    GROUPS.forEach(function (g) {
      g[1].forEach(function (id) {
        var v = SOC.views[id];
        if (v && SOC.can(v.min || 'viewer')) views.push({ group: g[0], id: id, label: v.label, title: v.title || v.label, icon: v.icon || id });
      });
    });
    var isIp = function (v) { return /^\d{1,3}(\.\d{1,3}){3}$/.test(v) || (v.indexOf(':') >= 0 && /^[0-9a-f:.]+$/i.test(v)); };

    function renderList() {
      var q = input.value.trim(), ql = q.toLowerCase();
      items = [];
      if (q) {
        if (isIp(q)) items.push({ label: 'Look up IP ' + q, meta: 'Entity', run: function () { SOC.go('entity', { ip: q }); } });
        else items.push({ label: 'Look up account "' + q + '"', meta: 'Entity', run: function () { SOC.go('entity', { identifier: q }); } });
        items.push({ label: 'Search events for "' + q + '"', meta: 'Events', run: function () { SOC.go('events', { q: q }); } });
        (remote.cases || []).forEach(function (c) {
          items.push({ label: 'Case #' + c.id + ': ' + c.title, meta: c.severity + ' · ' + c.status, icon: 'cases', run: function () { SOC.go('cases', { status: 'all', open: c.id }); } });
        });
        (remote.ips || []).forEach(function (p) {
          items.push({ label: p.ip + ' (' + fmt.n(p.events) + ' events' + (p.banned ? ', banned' : '') + ')', meta: 'IP', icon: 'globe', run: function () { SOC.go('entity', { ip: p.ip }); } });
        });
        (remote.accounts || []).forEach(function (a) {
          items.push({ label: a.identifier + ' (' + fmt.n(a.events) + ' events)', meta: 'Account', icon: 'admin', run: function () { SOC.go('entity', { identifier: a.identifier }); } });
        });
      }
      views.forEach(function (v) {
        if (!ql || v.label.toLowerCase().indexOf(ql) >= 0 || v.title.toLowerCase().indexOf(ql) >= 0 || v.group.toLowerCase().indexOf(ql) >= 0 || v.id.indexOf(ql) >= 0) {
          items.push({ label: v.label, meta: v.group, icon: v.icon, run: function () { SOC.go(v.id); } });
        }
      });
      if (active >= items.length) active = 0;
      list.textContent = '';
      if (!items.length) { list.appendChild(SOC.empty('No matching views or actions.')); return; }
      items.forEach(function (it, idx) {
        var btn = h('button', { type: 'button', class: 'palette-item', role: 'option', 'aria-selected': String(idx === active),
          onclick: function () { close(); it.run(); } },
          it.icon ? icon(it.icon) : icon('entity'),
          h('span', { class: 'palette-lbl' }, it.label),
          h('span', { class: 'palette-meta' }, it.meta));
        btn.addEventListener('mouseenter', function () { active = idx; highlight(); });
        list.appendChild(btn);
      });
    }
    function highlight() {
      Array.prototype.forEach.call(list.children, function (el, idx) {
        el.setAttribute('aria-selected', String(idx === active));
        if (idx === active && el.scrollIntoView) el.scrollIntoView({ block: 'nearest' });
      });
    }
    function close() {
      if (!paletteOpen) return;
      paletteOpen = false;
      if (searchTimer) clearTimeout(searchTimer);
      document.removeEventListener('keydown', onKey, true);
      wrap.remove();
      if (prev && prev.focus) prev.focus();
    }
    function onKey(e) {
      if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close(); }
      else if (e.key === 'ArrowDown') { e.preventDefault(); if (items.length) { active = (active + 1) % items.length; highlight(); } }
      else if (e.key === 'ArrowUp') { e.preventDefault(); if (items.length) { active = (active - 1 + items.length) % items.length; highlight(); } }
      else if (e.key === 'Enter' && items[active]) { e.preventDefault(); var fn = items[active].run; close(); fn(); }
    }
    input.addEventListener('input', function () {
      active = 0;
      var q = input.value.trim();
      if (searchTimer) clearTimeout(searchTimer);
      if (q.length < 2) { remote = { cases: [], ips: [], accounts: [] }; renderList(); return; }
      renderList();
      var mine = ++searchSeq;
      searchTimer = setTimeout(function () {
        SOC.api.get('/socperson/api/search', { q: q }, true, true).then(function (r) {
          if (mine !== searchSeq || !paletteOpen) return;
          remote = r || { cases: [], ips: [], accounts: [] };
          renderList();
        }).catch(function () { /* keep local results */ });
      }, 220);
    });
    wrap.addEventListener('click', function (e) { if (e.target === wrap) close(); });
    document.addEventListener('keydown', onKey, true);
    renderList();
    input.focus();
  };

  SOC.openShortcuts = function () {
    var rows = [
      ['Ctrl + K / ⌘ + K', 'Quick jump to any view, IP, or account'],
      ['/', 'Focus search / filter input on the current view'],
      ['R', 'Refresh the current view and pulse'],
      ['P', 'Pause or resume automatic live view updates'],
      ['?', 'Show this keyboard shortcuts reference'],
      ['Esc', 'Close open drawer, quick jump, or dialog']
    ];
    var grid = h('div', { class: 'shortcuts-grid' }, rows.map(function (r) {
      return h('div', { class: 'shortcut-row' }, h('kbd', null, r[0]), h('span', null, r[1]));
    }));
    SOC.drawer.open('Keyboard shortcuts', h('div', { class: 'stack' },
      h('p', { class: 'note' }, 'Shortcuts work anywhere outside text inputs and dialogs.'),
      grid));
  };

  SOC.start = function () {
    buildNav();
    var av = document.getElementById('avatar'); av.textContent = (SOC.user || '?').charAt(0).toUpperCase();
    document.getElementById('whoName').textContent = SOC.user; document.getElementById('whoRole').textContent = SOC.role;
    var sel = document.getElementById('windowSel'); sel.value = String(SOC.hours);
    if (sel.value !== String(SOC.hours)) { SOC.hours = 24; sel.value = '24'; }
    sel.addEventListener('change', function () { SOC.hours = Number(sel.value); store.set('hours', sel.value); route(); });
    var refreshBtn = document.getElementById('refreshBtn');
    refreshBtn.addEventListener('animationend', function () { refreshBtn.classList.remove('spinning'); });
    function triggerRefresh() {
      refreshBtn.classList.remove('spinning');
      void refreshBtn.offsetWidth;
      refreshBtn.classList.add('spinning');
      SOC.refreshPulse();
      route();
    }
    refreshBtn.addEventListener('click', triggerRefresh);
    var cmdBtn = document.getElementById('cmdBtn');
    if (cmdBtn) cmdBtn.addEventListener('click', SOC.openPalette);
    var helpBtn = document.getElementById('helpBtn');
    if (helpBtn) helpBtn.addEventListener('click', SOC.openShortcuts);
    document.addEventListener('keydown', function (e) {
      if ((e.ctrlKey || e.metaKey) && !e.altKey && (e.key === 'k' || e.key === 'K')) {
        e.preventDefault();
        SOC.openPalette();
        return;
      }
      if (e.ctrlKey || e.metaKey || e.altKey || SOC.drawer.isOpen() || paletteOpen) return;
      var tag = (e.target && e.target.tagName) || '';
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || (e.target && e.target.isContentEditable)) return;
      if (e.key === '/') {
        var inp = document.querySelector('#view input.input, #view input[type="search"], #view input[type="text"]');
        if (inp) { e.preventDefault(); inp.focus(); inp.select(); }
      } else if (e.key === 'r' || e.key === 'R') {
        e.preventDefault();
        triggerRefresh();
      } else if (e.key === 'p' || e.key === 'P') {
        e.preventDefault();
        SOC.togglePause();
      } else if (e.key === '?') {
        e.preventDefault();
        SOC.openShortcuts();
      }
    });
    document.getElementById('menuBtn').addEventListener('click', function () {
      var s = document.getElementById('side'); var open = s.classList.toggle('open');
      document.getElementById('menuBtn').setAttribute('aria-expanded', String(open));
    });
    document.getElementById('themeBtn').addEventListener('click', function () {
      var r = document.documentElement, next = r.dataset.theme === 'dark' ? 'light' : 'dark';
      r.dataset.theme = next; store.set('theme', next); route();
    });
    var saved = store.get('theme', null);
    if (saved === 'light' || saved === 'dark') document.documentElement.dataset.theme = saved;
    else if (window.matchMedia && window.matchMedia('(prefers-color-scheme: light)').matches) document.documentElement.dataset.theme = 'light';
    window.addEventListener('hashchange', route);
    SOC.refreshPulse().then(route);
    startStream();
    idleWatch(); liveWatch();
  };

  /* views register themselves in the files loaded after this one; start once all are in */
  window.addEventListener('load', function () { SOC.start(); });
})();
