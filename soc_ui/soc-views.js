/* SOC console -- views. See soc-core.js for the rule that applies to this whole
 * file: untrusted data is rendered only as text nodes. */
(function () {
  'use strict';
  const { h, fmt, api } = SOC;

  const FAMILIES = [
    ['auth', 'Authentication'], ['access', 'Access control'], ['waf', 'Web application firewall'], ['honeypot', 'Honeypot / deception'],
    ['ratelimit', 'Rate limiting'], ['session', 'Session security'], ['detection', 'Correlation detections'], ['audit', 'Audit integrity'],
    ['data', 'Sensitive data access'], ['privacy', 'Privacy & consent'], ['billing', 'Payments & webhooks'], ['attendance', 'Attendance integrity'],
    ['device', 'Device posture'], ['admin', 'Administrative activity'], ['validation', 'Input validation'], ['app', 'Application health'], ['frontend', 'Browser telemetry'],
    ['soc', 'SOC console'], ['other', 'Other']
  ];
  const DURATIONS = [['60', '1 hour'], ['1440', '24 hours'], ['10080', '7 days'], ['43200', '30 days'], ['0', 'Until lifted']];
  const LEVELS = ['CRITICAL', 'ERROR', 'WARNING', 'INFO'];

  const select = (options, value, attrs) => {
    const s = h('select', Object.assign({ class: 'select' }, attrs || {}));
    options.forEach(([v, l]) => s.appendChild(h('option', { value: v, selected: String(v) === String(value) }, l)));
    return s;
  };
  const field = (label, control, id) => h('div', { class: 'field' }, h('label', { for: id }, label), control);
  const when = (ts) => ts ? h('span', { class: 'when', title: fmt.full(ts) }, fmt.time(ts), h('div', { class: 'note' }, fmt.ago(ts))) : null;
  // For the Overview's half-width cards: "10m ago", exact time on hover, so the
  // row's Ban button fits instead of sitting past the card's edge.
  const whenShort = (ts) => ts ? h('span', { class: 'when', title: fmt.full(ts) }, fmt.ago(ts)) : null;
  const act = (p, ok) => p.then((r) => { if (ok) SOC.toast(ok, 'good'); return r; }).catch((e) => { SOC.toast(e.message, 'bad'); throw e; });
  const needs = (role) => SOC.can(role);

  // Alert triage: new (nobody has it) -> acknowledged (someone is on it) -> closed.
  const TRIAGE = { new: ['new', 'bad'], acknowledged: ['acknowledged', 'sev-medium'], closed: ['closed', 'ok'] };
  SOC.triage = (ids, status, note, done) => api.post('/socperson/api/alerts/triage', { ids, status, note })
    .then((r) => { SOC.toast(r.message, 'good'); SOC.refreshPulse(); if (done) done(r); })
    .catch((e) => SOC.toast(e.message, 'bad'));
  // In a list: the status and the one next step (Acknowledge -> Close -> Reopen), so a
  // row stays two lines. In the event drawer (all=true): every step, and who and when.
  const NEXT = { new: ['Acknowledge', 'acknowledged'], acknowledged: ['Close', 'closed'], closed: ['Reopen', 'new'] };
  const triageCell = (e, done, all) => {
    const t = e.triage || { status: 'new' };
    const [text, cls] = TRIAGE[t.status] || TRIAGE.new;
    const box = h('div', { class: 'row' }, SOC.chip(text, cls));
    if (t.by) box.appendChild(h('span', { class: 'note', title: (t.note ? t.note + ' · ' : '') + fmt.full(t.at) }, all ? t.by + ' · ' + fmt.ago(t.at) : t.by));
    if (needs('analyst')) {
      const btn = (label, status) => h('button', { class: 'btn ghost small', type: 'button',
        onclick: () => SOC.triage([e.id], status, null, done) }, label);
      if (!all) box.appendChild(btn(...(NEXT[t.status] || NEXT.new)));
      else {
        if (t.status === 'new') box.appendChild(btn('Acknowledge', 'acknowledged'));
        box.appendChild(t.status === 'closed' ? btn('Reopen', 'new') : btn('Close', 'closed'));
      }
    }
    return box;
  };

  // A ban count missing some companies says so: those lists could not be read
  // (timeout, busy database), so the real number may be higher.
  const unread = (n) => 'at least: ' + n + (n === 1 ? ' company list' : ' company lists') + ' could not be read';

  // "Right now" on the Overview: fixed 1 h / 24 h numbers from the live feed
  // (utils/live_feed.py), redrawn in place every few seconds.
  function liveStrip(box, p) {
    const k = p && p.kpis;
    box.textContent = '';
    box.appendChild(h('p', { class: 'note' }, h('strong', null, 'Right now'),
      SOC.streaming ? ' · updates every 5 seconds' : ' · updates every 30 seconds'));
    if (!k) { box.appendChild(SOC.skeleton()); return; }
    const d = k.denied_1h;
    const denied = d.source === 'never' ? ['–', 'No telemetry recorded yet']
      : d.source === 'offline' ? [fmt.n(d.s401) + ' / ' + fmt.n(d.s403), 'Source offline since ' + fmt.time(d.last_write)]
        : [fmt.n(d.s401) + ' / ' + fmt.n(d.s403), 'not signed in / forbidden'];
    box.appendChild(h('div', { class: 'grid kpis' },
      SOC.kpi('Failed sign-ins (1 h)', fmt.n(k.failed_logins_1h), fmt.n(k.failed_logins_24h) + ' in 24 h · ' + fmt.n(k.lockouts_24h) + ' lockouts',
        k.failed_logins_1h > 20 ? 'medium' : 'info', SOC.explainHref('kpi', 'failed_logins'), 'lock'),
      SOC.kpi('Alerts (1 h)', fmt.n(k.alerts_1h), fmt.n(k.alerts_24h) + ' in 24 h', k.alerts_1h ? 'high' : 'ok', '#/alerts', 'alerts'),
      SOC.kpi('401 / 403 (1 h)', denied[0], denied[1], d.source !== 'ok' ? 'info' : d.s401 + d.s403 > 100 ? 'medium' : 'ok', '#/traffic', 'traffic'),
      SOC.kpi('Blocked IPs', fmt.n(k.blocked_ips), k.blocked_ips_unread ? unread(k.blocked_ips_unread)
        : k.blocked_ips_testing ? '+' + fmt.n(k.blocked_ips_testing) + ' on your test addresses' : 'banned now',
        k.blocked_ips_unread ? 'medium' : 'info', '#/response', 'ban'),
      SOC.kpi('Open cases', fmt.n(p.open_cases), 'open, investigating or contained', p.open_cases ? 'medium' : 'ok', '#/cases', 'cases'),
      SOC.kpi('Signed in', k.signed_in ? fmt.n(k.signed_in.count) : '–',
        k.signed_in && k.signed_in.errors ? k.signed_in.errors + ' compan' + (k.signed_in.errors === 1 ? 'y' : 'ies') + ' could not be read' : 'company sessions now',
        'info', '#/response?tab=signedin', 'admin')));
  }

  /* ============ shared: event detail drawer, ban form, case form ============ */
  SOC.banForm = function (ip, done) {
    const reason = h('input', { class: 'input', id: 'banReason', maxlength: '240', placeholder: 'Why? (shown in the ban list and audit trail)', required: true });
    const dur = select(DURATIONS, '1440', { id: 'banDur' });
    const form = h('form', { class: 'stack', onsubmit: async (e) => {
      e.preventDefault();
      if (!(await SOC.confirm('Ban ' + ip + '? Visitors from this address will be refused, except devices that have signed in here before.', { okText: 'Ban' }))) return;
      act(api.post('/socperson/api/bans', { ip, reason: reason.value, minutes: Number(dur.value) }), ip + ' banned')
        .then(() => { SOC.drawer.close(); SOC.refreshPulse(); if (done) done(); }).catch(() => {});
    } },
      h('p', null, 'Ban ', h('strong', { class: 'mono' }, ip), SOC.ipPlace(ip), ' at the application layer. Private, shared and never-ban addresses are refused.'),
      field('Reason', reason, 'banReason'), field('Duration', dur, 'banDur'),
      h('button', { class: 'btn danger', type: 'submit' }, 'Ban address'));
    return form;
  };

  // One device (browser or app install) by the device id the app gave it: blocks
  // that person without touching anyone else behind the same office address.
  SOC.deviceBanForm = function (dev, done) {
    const reason = h('input', { class: 'input', id: 'dbReason', maxlength: '240', placeholder: 'Why? (shown in the ban list and audit trail)', required: true });
    const dur = select(DURATIONS, '1440', { id: 'dbDur' });
    return h('form', { class: 'stack', onsubmit: async (e) => {
      e.preventDefault();
      if (!(await SOC.confirm('Block device ' + dev.device.slice(0, 8) + '? Only this device is refused; others at the same address keep working.', { okText: 'Block' }))) return;
      act(api.post('/socperson/api/bans/device', { device: dev.device, reason: reason.value, minutes: Number(dur.value) }), 'Device blocked')
        .then(() => { SOC.drawer.close(); SOC.refreshPulse(); if (done) done(); }).catch(() => {});
    } },
      h('p', null, 'Block device ', h('strong', { class: 'mono', title: dev.device }, dev.device.slice(0, 8)),
        dev.account ? [' (', dev.account, ')'] : null, dev.browser ? [', ', dev.browser] : null,
        '. The app refuses it on every address; the network address itself stays open.'),
      field('Reason', reason, 'dbReason'), field('Duration', dur, 'dbDur'),
      h('button', { class: 'btn danger', type: 'submit' }, 'Block device'));
  };

  function deviceCell(id) {
    return id ? h('span', { class: 'mono', title: id }, id.slice(0, 8)) : '–';
  }

  SOC.caseForm = function (seed, done) {
    const title = h('input', { class: 'input', id: 'cTitle', maxlength: '200', value: seed.title || '', required: true });
    const sev = select(['critical', 'high', 'medium', 'low', 'info'].map((s) => [s, s]), seed.severity || 'medium', { id: 'cSev' });
    const sum = h('textarea', { class: 'textarea', id: 'cSum', maxlength: '5000' }, seed.summary || '');
    return h('form', { class: 'stack', onsubmit: (e) => {
      e.preventDefault();
      act(api.post('/socperson/api/cases', { title: title.value, severity: sev.value, summary: sum.value, source_type: seed.source_type || 'manual', source_event_id: seed.source_event_id || null }), 'Case saved')
        .then((r) => { SOC.drawer.close(); SOC.refreshPulse(); if (done) done(r.id); else SOC.go('cases'); }).catch(() => {});
    } },
      field('Title', title, 'cTitle'), field('Severity', sev, 'cSev'), field('Summary', sum, 'cSum'),
      h('button', { class: 'btn', type: 'submit' }, 'Create case'));
  };

  const eventRowLite = (e) => h('li', null,
    h('div', { class: 'row' }, SOC.level(e.level), h('a', { href: '#', onclick: (ev) => { ev.preventDefault(); SOC.openEvent(e.id); } }, e.label),
      h('span', { class: 'spacer' }), h('span', { class: 'note' }, fmt.time(e.created_at))),
    // Two lines at most: one 400-character traversal path used to fill the Overview.
    // The whole request is in the tooltip and in the event's drawer.
    e.path ? h('div', { class: 'mono note wrap clamp2', title: (e.method || '') + ' ' + e.path }, (e.method || '') + ' ' + e.path) : null);

  SOC.openEvent = function (id) {
    const token = SOC.drawer.open('Event #' + id, SOC.skeleton());
    api.get('/socperson/api/events/' + id).then(({ event: e }) => {
      if (!SOC.drawer.showing(token)) return;      // closed or left while it loaded
      const box = h('div', { class: 'stack' });
      box.appendChild(h('div', { class: 'row' }, SOC.level(e.level), SOC.chip(e.family_label || e.family, 'plain'), SOC.mitre(e.mitre)));
      box.appendChild(h('p', null, e.message));
      box.appendChild(SOC.kv([
        ['Time', fmt.time(e.created_at) + (fmt.ago(e.created_at) ? '  (' + fmt.ago(e.created_at) + ')' : '')],
        ['Event type', h('span', { class: 'mono' }, e.event_type)],
        ['Source IP', e.ip ? [SOC.ipLink(e.ip), e.banned ? SOC.chip(' banned', 'bad') : null, e.protected ? SOC.chip(' shared/private', 'plain') : null] : null],
        ['Account', SOC.idLink(e.identifier)],
        ['Request', e.path ? h('span', { class: 'mono' }, (e.method || '') + ' ' + e.path) : null],
        ['Company', e.tenant],
        ['McCumber Cube', e.mccumber ? h('span', { class: 'row' },
          SOC.chip(e.mccumber.state, 'plain'),
          SOC.chip(e.mccumber.property, 'plain'),
          SOC.chip(e.mccumber.countermeasure, 'plain')) : null],
        ['Status', e.alert && e.triage ? triageCell(e, () => SOC.openEvent(e.id), true) : null],
        ['Chain hash', e.chain && e.chain.row_hash ? h('span', { class: 'mono', title: e.chain.row_hash }, e.chain.row_hash.slice(0, 16) + '…') : null]
      ]));
      if (e.mitre_detail && e.mitre_detail.length) {
        box.appendChild(SOC.card('ATT&CK', h('ul', { class: 'list' }, e.mitre_detail.map((m) =>
          h('li', null, SOC.mitre([m.id]), ' ', m.name)))));
      }
      if (e.extra && Object.keys(e.extra).length) box.appendChild(SOC.card('Fields', SOC.pre(JSON.stringify(e.extra, null, 2))));

      const actions = h('div', { class: 'row' });
      if (e.ip) {
        actions.appendChild(h('a', { class: 'btn ghost small', href: '#/events?ip=' + encodeURIComponent(e.ip) }, 'Events from this IP'));
        actions.appendChild(h('a', { class: 'btn ghost small', href: '#/entity?ip=' + encodeURIComponent(e.ip) }, 'Profile'));
        if (needs('analyst') && !e.banned && !e.protected) {
          actions.appendChild(h('button', { class: 'btn danger small', type: 'button', onclick: () => SOC.drawer.open('Ban ' + e.ip, SOC.banForm(e.ip, () => SOC.reload())) }, 'Ban IP'));
        }
      }
      if (e.identifier && e.identifier !== 'None') actions.appendChild(h('a', { class: 'btn ghost small', href: '#/events?identifier=' + encodeURIComponent(e.identifier) }, 'Events for account'));
      actions.appendChild(h('a', { class: 'btn ghost small', href: SOC.explainHref('event_type', e.event_type) }, 'What does this mean?'));
      if (needs('analyst') && SOC.silenceAlert && e.event_type.startsWith('detection.') && e.event_type !== 'detection.watchlist_hit') {
        actions.appendChild(h('button', { class: 'btn ghost small', type: 'button', onclick: () => SOC.silenceAlert(e) }, 'Silence…'));
      }
      if (needs('analyst')) {
        const existing = (e.cases || [])[0];
        actions.appendChild(existing
          ? h('a', { class: 'btn ghost small', href: '#/cases?open=' + existing.id }, 'Case #' + existing.id + ' (' + existing.status + ')')
          : h('button', { class: 'btn small', type: 'button', onclick: () => SOC.drawer.open('New case', SOC.caseForm({ title: e.label + (e.ip ? ' from ' + e.ip : ''), severity: e.severity, summary: e.message, source_type: 'event', source_event_id: e.id }, (cid) => SOC.go('cases', { open: cid }))) }, 'Open case'));
      }
      box.appendChild(actions);
      [['Same source IP (±24h)', e.related.same_ip], ['Same account (±24h)', e.related.same_identifier]].forEach(([t, list]) => {
        if (list && list.length) box.appendChild(SOC.card(t, h('ul', { class: 'list' }, list.map(eventRowLite))));
      });
      SOC.drawer.open('Event #' + id, box);
    }).catch((err) => SOC.drawer.showing(token) && SOC.drawer.open('Event #' + id, SOC.callout(err.message, 'bad')));
  };

  /* ============ overview ============ */
  function needsAttentionCard(d, pulse) {
    const p = pulse || {};
    const ov = p.overdue || {};
    const eng = p.engine || {};
    const cert = p.certin || {};
    const chips = [];
    if (ov.alerts) chips.push(h('a', { class: 'chip bad', href: '#/responsetimes' }, fmt.n(ov.alerts) + ' critical alert' + (ov.alerts === 1 ? '' : 's') + ' past SLA'));
    if (ov.cases) chips.push(h('a', { class: 'chip bad', href: '#/responsetimes' }, fmt.n(ov.cases) + ' urgent case' + (ov.cases === 1 ? '' : 's') + ' past SLA'));
    if (cert.overdue) chips.push(h('a', { class: 'chip bad', href: '#/cases?status=certin' }, fmt.n(cert.overdue) + ' CERT-In overdue'));
    else if (cert.pending) chips.push(h('a', { class: 'chip sev-medium', href: '#/cases?status=certin' }, fmt.n(cert.pending) + ' CERT-In pending'));
    if (eng.state === 'stalled' || eng.state === 'failing' || eng.state === 'never') {
      chips.push(h('a', { class: 'chip sev-medium', href: '#/detections' }, 'Detection engine: ' + eng.state));
    }
    if (p.alerts_new) chips.push(h('a', { class: 'chip sev-medium', href: '#/alerts?triage=new' }, fmt.n(p.alerts_new) + ' new alert' + (p.alerts_new === 1 ? '' : 's')));
    if (d.kpi && d.kpi.lockouts) chips.push(h('a', { class: 'chip plain', href: '#/response?tab=lockouts' }, fmt.n(d.kpi.lockouts) + ' lockout' + (d.kpi.lockouts === 1 ? '' : 's')));
    if (!chips.length) {
      return SOC.card('Needs attention', SOC.callout('Nothing needs an immediate response right now.', 'good'));
    }
    return SOC.card('Needs attention', h('div', { class: 'stack' },
      h('div', { class: 'row' }, chips),
      (d.recent_alerts && d.recent_alerts.length)
        ? h('ul', { class: 'list' }, d.recent_alerts.slice(0, 4).map(eventRowLite))
        : null), h('a', { href: '#/alerts?triage=new' }, 'Triage alerts'));
  }

  SOC.register({
    id: 'overview', label: 'Overview', title: 'Overview',
    async render(root, ctl) {
      const strip = h('section', { class: 'live-strip', 'aria-live': 'off' });
      liveStrip(strip, SOC.pulse);
      ctl.onPulse((p) => liveStrip(strip, p));
      const draw = async (initial) => {
        const d = await api.get('/socperson/api/overview', { hours: SOC.hours }, !initial);
        const k = d.kpi, frag = h('div'), ex = SOC.explainHref;
        frag.appendChild(strip);
        // Same tone as the header badge: orange for high, red only for critical.
        const tone = { normal: 'good', elevated: 'warn', high: 'high', critical: 'bad' }[d.threat.level] || 'warn';
        frag.appendChild(h('div', { class: 'callout banner ' + tone },
          h('span', { class: 'banner-ico' }, SOC.icon(d.threat.level === 'normal' ? 'integrity' : 'alerts')),
          h('div', null, h('strong', null, 'Threat level: ', h('span', { class: 'cap' }, d.threat.level)), h('div', null, d.threat.reasons.join('. ') + '.'))));
        frag.appendChild(needsAttentionCard(d, SOC.pulse));
        if (d.proxy_hint) {
          frag.appendChild(SOC.callout(['Most recorded events come from a private address (', h('span', { class: 'mono' }, d.proxy_ip || ''),
            '). The app is seeing its proxy or container gateway instead of the real visitors, and the console leaves the server\'s own addresses out, ',
            'so the numbers below look quieter than they are. Set TRUSTED_PROXY_HOPS to the number of proxies in front of the app (see Posture).'], 'warn'));
        }
        const x = d.excluded || {};
        const left = [[x.server, 'the server\'s own traffic'], [x.console, 'this console\'s own use'], [x.testing, 'your listed testing']]
          .filter(([n]) => n).map(([n, what]) => fmt.n(n) + ' from ' + what);
        frag.appendChild(h('p', { class: 'note' }, 'Genuine activity only. ' + (left.length
          ? 'Left out of every number and list: ' + left.join(', ') + '. '
          : '') + 'Click any number, area, event type or technique for an analyst brief: what it means, who is involved, what to check and how to respond.'));
        frag.appendChild(h('div', { class: 'grid kpis' },
          SOC.kpi('Events', fmt.n(k.events), 'last ' + d.hours + 'h', 'info', ex('kpi', 'events'), 'events'),
          SOC.kpi('Critical', fmt.n(k.critical), '', k.critical ? 'critical' : 'ok', ex('kpi', 'critical'), 'alerts'),
          SOC.kpi('Errors', fmt.n(k.error), 'page-level', k.error ? 'high' : 'ok', ex('kpi', 'errors'), 'error'),
          SOC.kpi('Detections', fmt.n(k.detections), 'correlation rules', k.detections ? 'high' : 'ok', ex('kpi', 'detections'), 'detections'),
          SOC.kpi('Failed logins', fmt.n(k.failed_logins), fmt.n(k.lockouts) + ' lockouts', k.failed_logins > 50 ? 'medium' : 'info', ex('kpi', 'failed_logins'), 'lock'),
          SOC.kpi('WAF blocks', fmt.n(k.waf_blocks), '', k.waf_blocks ? 'medium' : 'ok', ex('kpi', 'waf_blocks'), 'response'),
          SOC.kpi('Honeypot hits', fmt.n(k.honeypot_hits), '', k.honeypot_hits ? 'medium' : 'ok', ex('kpi', 'honeypot_hits'), 'target'),
          SOC.kpi('Unique IPs', fmt.n(k.unique_ips), 'internet sources', 'info', ex('kpi', 'unique_ips'), 'globe'),
          SOC.kpi('Active bans', fmt.n(d.active_bans), d.active_bans_unread ? unread(d.active_bans_unread)
            : d.active_bans_testing ? '+' + fmt.n(d.active_bans_testing) + ' on your test addresses' : '', d.active_bans_unread ? 'medium' : 'info', '#/response', 'ban'),
          SOC.kpi('Open cases', fmt.n(d.cases.open), '', d.cases.open ? 'medium' : 'ok', '#/cases', 'cases')));

        const canvas = h('canvas', { role: 'img', 'aria-label': 'Events over time by severity' });
        frag.appendChild(h('div', { class: 'grid cols-21' },
          SOC.card('Events over time', h('div', { class: 'chart' }, canvas)),
          SOC.card('By area', d.families.length ? SOC.bars(d.families.map((f) => ({ label: f.label, value: f.count, href: ex('family', f.family) }))) : SOC.empty('No events in this window.'))));

        const ipTable = SOC.table({
          empty: 'No source addresses in this window.', rows: d.top_ips, sortable: true, onRow: (r) => SOC.go('entity', { ip: r.ip }),
          columns: [
            { label: 'Source IP', key: 'ip', render: (r) => SOC.ipLink(r.ip) },
            { label: 'Events', num: true, key: 'events' }, { label: 'High', num: true, key: 'high' },
            { label: 'Kinds', num: true, key: 'types' }, { label: 'Last', sort: (r) => r.last || '', render: (r) => whenShort(r.last) },
            { label: '', sort: false, render: (r) => r.banned ? SOC.chip('banned', 'bad') : r.protected ? SOC.chip('shared', 'plain')
              : (needs('analyst') ? h('button', { class: 'btn danger small', type: 'button', onclick: () => SOC.drawer.open('Ban ' + r.ip, SOC.banForm(r.ip, () => SOC.reload())) }, 'Ban') : null) }
          ]
        });
        const idTable = SOC.table({
          empty: 'No accounts in this window.', rows: d.top_identifiers, sortable: true, onRow: (r) => SOC.go('entity', { identifier: r.identifier }),
          columns: [{ label: 'Account', key: 'identifier', render: (r) => SOC.idLink(r.identifier) }, { label: 'Events', num: true, key: 'events' },
            { label: 'IPs', num: true, key: 'ips' }, { label: 'Last', sort: (r) => r.last || '', render: (r) => whenShort(r.last) }]
        });
        frag.appendChild(h('div', { class: 'grid cols-2' }, SOC.card('Most active sources', ipTable), SOC.card('Most active accounts', idTable)));

        const alerts = d.recent_alerts.length
          ? h('ul', { class: 'list' }, d.recent_alerts.map(eventRowLite)) : SOC.empty('No alerts in this window.');
        const tech = d.techniques.length
          ? h('div', { class: 'row' }, d.techniques.map((t) => h('span', { class: 'row' }, SOC.mitre([t.id]),
              h('a', { href: ex('technique', t.id), title: 'Analyst brief for ' + t.id }, t.name), h('span', { class: 'note' }, '×' + fmt.n(t.count)))))
          : SOC.empty('No ATT&CK-mapped activity.');
        const types = d.top_event_types.length
          ? SOC.bars(d.top_event_types.map((t) => ({ label: t.label, value: t.count, href: ex('event_type', t.event_type) })))
          : SOC.empty('No events in this window.');
        frag.appendChild(h('div', { class: 'grid cols-2' },
          SOC.card('Latest alerts', alerts, h('a', { href: '#/alerts' }, 'All alerts')),
          SOC.card('Top event types', types)));
        const sb = d.severity_breakdown || { critical: k.critical, error: k.error, warning: k.warning || 0, info: Math.max(0, k.events - k.critical - k.error - (k.warning || 0)) };
        const sevTotal = (sb.critical || 0) + (sb.error || 0) + (sb.warning || 0) + (sb.info || 0);
        const sevCanvas = sevTotal ? h('canvas', { role: 'img', 'aria-label': 'Events by severity' }) : null;
        const age = (d.cases && d.cases.open_by_age) || {};
        const ageBars = d.cases && d.cases.open
          ? SOC.bars([
            { label: 'Under 1 day', value: age.lt1d || 0, cls: 'ok' },
            { label: '1–3 days', value: age.d1to3 || 0, cls: 'info' },
            { label: '3–7 days', value: age.d3to7 || 0, cls: 'medium' },
            { label: 'Over 7 days', value: age.gt7d || 0, cls: 'critical' }
          ])
          : SOC.empty('No open cases.');
        const fpRate = d.cases && d.cases.false_positive_rate != null ? Math.round(d.cases.false_positive_rate * 100) + '%' : '–';
        const ratio = d.cases && d.cases.total ? Math.round(k.events / d.cases.total) + ':1' : '–';
        frag.appendChild(h('div', { class: 'grid cols-2' },
          SOC.card('Events by severity', sevCanvas ? h('div', { class: 'chart' }, sevCanvas) : SOC.empty('No events in this window.')),
          SOC.card('Open case backlog & triage quality', h('div', { class: 'stack' },
            ageBars,
            h('div', { class: 'row' },
              SOC.chip('False positive rate: ' + fpRate, 'plain'),
              SOC.chip('Event-to-case ratio: ' + ratio, 'plain'))),
          h('a', { href: '#/responsetimes' }, 'Response times'))));
        frag.appendChild(SOC.card('MITRE ATT&CK techniques observed', tech));

        root.textContent = ''; root.appendChild(frag);
        const lv = (n) => d.timeline.map((p) => p[n]);
        const label = (t) => (d.bucket === '1 day' ? fmt.time(t).slice(5, 10) : fmt.time(t).slice(5, 16));
        SOC.chart(canvas, {
          type: 'bar',
          data: { labels: d.timeline.map((p) => label(p.t)), datasets: [
            { label: 'Critical', data: lv('CRITICAL'), backgroundColor: SOC.cssVar('--critical') },
            { label: 'Error', data: lv('ERROR'), backgroundColor: SOC.cssVar('--high') },
            { label: 'Warning', data: lv('WARNING'), backgroundColor: SOC.cssVar('--medium') },
            { label: 'Info', data: lv('INFO'), backgroundColor: SOC.cssVar('--info') }]
            .map((ds) => Object.assign(ds, { borderRadius: 3, borderSkipped: false, barPercentage: 0.78, categoryPercentage: 0.9 })) },
          options: { scales: { x: { stacked: true, grid: { display: false }, ticks: { maxTicksLimit: 8, maxRotation: 0, autoSkip: true } },
            y: { stacked: true, beginAtZero: true, border: { display: false }, ticks: { precision: 0 } } },
            interaction: { mode: 'index', intersect: false },
            plugins: { legend: { position: 'bottom', labels: { usePointStyle: true, pointStyle: 'rectRounded', boxWidth: 8, boxHeight: 8, padding: 16 } } } }
        });
        if (sevCanvas) {
          SOC.chart(sevCanvas, {
            type: 'doughnut',
            data: {
              labels: ['Critical', 'Error', 'Warning', 'Info'],
              datasets: [{ data: [sb.critical || 0, sb.error || 0, sb.warning || 0, sb.info || 0],
                backgroundColor: [SOC.cssVar('--critical'), SOC.cssVar('--high'), SOC.cssVar('--medium'), SOC.cssVar('--info')],
                borderWidth: 0 }]
            },
            options: { cutout: '62%', plugins: { legend: { position: 'bottom', labels: { usePointStyle: true, pointStyle: 'circle', boxWidth: 8, boxHeight: 8, padding: 14 } } } }
          });
        }
      };
      await draw(true);
      // The 15 s poll and new events (the feed delivers a batch every few seconds)
      // share one refresh, never two at once.
      const refresh = SOC.serial(() => draw(false));
      ctl.poll(() => { if (!SOC.drawer.isOpen()) refresh(); }, 15000);
      ctl.onEvents(() => { if (!SOC.drawer.isOpen()) refresh(); });
    }
  });

  /* ============ events + alerts ============ */
  function eventsView(id, label, alertsOnly) {
    SOC.register({
      id, label, title: label,
      async render(root, ctl) {
        const p = ctl.params;
        const state = { q: p.q || '', level: p.level || '', family: p.family || '', ip: p.ip || '', identifier: p.identifier || '', tenant: p.tenant || '', event_type: p.event_type || '' };
        // Alerts open on the ones nobody has closed; Events have no triage.
        if (alertsOnly) state.triage = ['new', 'open', 'acknowledged', 'closed', 'all'].includes(p.triage) ? p.triage : 'open';
        let loaded = [], selectedIds = new Set();
        const bulkBox = h('div', { class: 'row' });
        const out = h('div'), tableBox = h('div'), more = h('div', { class: 'row' }), newBar = h('div');
        let cursor = null, shown = 0, topId = 0;

        const query = (extra) => Object.assign({}, state, { hours: SOC.hours, alerts: alertsOnly ? '1' : '',
          triage: alertsOnly && state.triage !== 'all' ? state.triage : '' }, extra || {});
        const csvLink = needs('analyst') ? h('a', { class: 'btn ghost', href: '/socperson/api/events.csv' + api.qs(query()), download: '' }, 'Export CSV') : null;
        const sync = () => {
          history.replaceState(null, '', '#/' + id + api.qs(state));
          if (csvLink) csvLink.href = '/socperson/api/events.csv' + api.qs(query());
        };
        const load = async (reset) => {
          if (reset) { cursor = null; shown = 0; selectedIds.clear(); newBar.textContent = ''; tableBox.textContent = ''; tableBox.appendChild(SOC.skeleton()); }
          const d = await api.get('/socperson/api/events', query({ cursor }));
          if (reset) { tableBox.textContent = ''; topId = d.events.length ? d.events[0].id : 0; loaded = []; }
          loaded = loaded.concat(d.events);
          drawBulk();
          if (reset && !d.events.length) { tableBox.appendChild(SOC.empty('No events match these filters in the selected window.')); more.textContent = ''; return; }
          if (reset || !tableBox.firstChild) tableBox.appendChild(table(d.events));
          else tableBox.querySelector('tbody').append(...rows(d.events));
          shown += d.events.length; cursor = d.next_cursor;
          more.textContent = '';
          more.appendChild(h('span', { class: 'note' }, 'Showing ' + fmt.n(shown) + (cursor ? '+' : '') + ' events'));
          if (cursor) more.appendChild(h('button', { class: 'btn ghost small', type: 'button', onclick: () => load(false).catch((e) => SOC.toast(e.message, 'bad')) }, 'Load more'));
        };
        const selectAllBox = alertsOnly && needs('analyst')
          ? h('input', { type: 'checkbox', 'aria-label': 'Select all shown alerts', onchange: (e) => {
            const on = e.target.checked;
            loaded.forEach((ev) => { if (on) selectedIds.add(ev.id); else selectedIds.delete(ev.id); });
            Array.prototype.forEach.call(tableBox.querySelectorAll('tbody input.row-chk'), (c) => { c.checked = on; });
            drawBulk();
          } })
          : null;
        const cols = [
          { label: 'Time', render: (e) => when(e.created_at) },
          { label: 'Severity', render: (e) => SOC.level(e.level) },
          { label: 'Event', render: (e) => [e.label, h('div', { class: 'mono note' }, e.event_type)] },
          { label: 'Source', render: (e) => SOC.ipLink(e.ip) },
          { label: 'Account', render: (e) => SOC.idLink(e.identifier) },
          { label: 'Request', cls: 'clip mono', render: (e) => e.path ? (e.method || '') + ' ' + e.path : null },
          { label: 'ATT&CK', render: (e) => SOC.mitre(e.mitre.slice(0, 2)) },
          { label: 'Case', render: (e) => e.case ? h('a', { href: '#/cases?open=' + e.case.id }, '#' + e.case.id) : null }
        ];
        if (alertsOnly) cols.splice(1, 0, { label: 'Status', render: (e) => triageCell(e, () => load(true)) });
        if (alertsOnly && needs('analyst')) {
          cols.unshift({ label: '', cls: 'chk-cell', headerNode: selectAllBox, render: (e) => h('input', {
            type: 'checkbox', class: 'row-chk', 'aria-label': 'Select alert #' + e.id, checked: selectedIds.has(e.id),
            onchange: (ev) => {
              if (ev.target.checked) selectedIds.add(e.id);
              else { selectedIds.delete(e.id); if (selectAllBox) selectAllBox.checked = false; }
              drawBulk();
            }
          }) });
        }
        // Acknowledge every new alert on screen at once (after a burst, one at a time is no use),
        // or bulk-triage specifically selected alerts.
        const drawBulk = () => {
          bulkBox.textContent = '';
          if (!alertsOnly || !needs('analyst')) return;
          const sel = Array.from(selectedIds);
          if (sel.length) {
            bulkBox.append(
              h('button', { class: 'btn small', type: 'button', onclick: () => SOC.triage(sel.slice(0, 200), 'acknowledged', null, () => load(true)) },
                'Acknowledge selected (' + fmt.n(Math.min(sel.length, 200)) + ')'),
              h('button', { class: 'btn ghost small', type: 'button', onclick: () => SOC.triage(sel.slice(0, 200), 'closed', null, () => load(true)) },
                'Close selected (' + fmt.n(Math.min(sel.length, 200)) + ')')
            );
            return;
          }
          const fresh = loaded.filter((e) => e.triage && e.triage.status === 'new').map((e) => e.id);
          if (!fresh.length) return;
          bulkBox.appendChild(h('button', { class: 'btn small', type: 'button', onclick: () => SOC.triage(fresh.slice(0, 200), 'acknowledged', null, () => load(true)) },
            'Acknowledge the ' + fmt.n(Math.min(fresh.length, 200)) + ' new alert' + (fresh.length === 1 ? '' : 's') + ' shown'));
        };
        const table = (events) => SOC.table({ columns: cols, rows: events, onRow: (e) => SOC.openEvent(e.id) });
        const rows = (events) => Array.from(table(events).querySelectorAll('tbody tr'));

        const qBox = h('input', { class: 'input', type: 'search', 'aria-label': 'Search events', placeholder: 'Search message, account, path, type, fields, or an exact IP…', value: state.q });
        // The dropdowns apply as soon as they change (they used to wait for Search, so
        // picking a level looked like it did nothing); the text boxes still wait for Enter.
        const fam = select([['', 'All areas']].concat(FAMILIES), state.family, { 'aria-label': 'Area', onchange: () => apply() });
        const lvl = select([['', 'All levels']].concat(LEVELS.map((l) => [l, l[0] + l.slice(1).toLowerCase()])), state.level, { 'aria-label': 'Level', onchange: () => apply() });
        const ipBox = h('input', { class: 'input', 'aria-label': 'Source IP', placeholder: 'Source IP', value: state.ip });
        const idBox = h('input', { class: 'input', 'aria-label': 'Account', placeholder: 'Account', value: state.identifier });
        const tnBox = h('input', { class: 'input', 'aria-label': 'Tenant slug', placeholder: 'Tenant', value: state.tenant });
        // event_type arrives only from links (e.g. a lookup's "What it did" bars) and has no
        // input of its own, so show it as a removable chip instead of filtering invisibly.
        const typeChip = h('span', { class: 'row' });
        const drawType = () => {
          typeChip.textContent = '';
          if (!state.event_type) return;
          typeChip.append(SOC.chip('type: ' + state.event_type, 'plain'),
            h('button', { class: 'btn ghost small', type: 'button', 'aria-label': 'Remove event type filter', onclick: () => { state.event_type = ''; drawType(); apply(); } }, '×'));
        };
        drawType();
        const apply = () => {
          Object.assign(state, { q: qBox.value.trim(), family: fam.value, level: lvl.value, ip: ipBox.value.trim(), identifier: idBox.value.trim(), tenant: tnBox.value.trim().toLowerCase() });
          sync(); load(true).catch((e) => SOC.toast(e.message, 'bad'));
        };
        const filters = h('form', { class: 'filters', onsubmit: (e) => { e.preventDefault(); apply(); } },
          qBox, fam, lvl, ipBox, idBox, tnBox, typeChip, h('button', { class: 'btn', type: 'submit' }, 'Search'),
          h('button', { class: 'btn ghost', type: 'button', onclick: () => { [qBox, ipBox, idBox, tnBox].forEach((i) => { i.value = ''; }); fam.value = ''; lvl.value = ''; state.event_type = ''; drawType(); apply(); } }, 'Clear'),
          csvLink);
        const savedBar = SOC.savedFilters('soc.filters.' + id, () => Object.assign({}, state), (f) => {
          Object.assign(state, f);
          qBox.value = state.q || ''; fam.value = state.family || ''; lvl.value = state.level || '';
          ipBox.value = state.ip || ''; idBox.value = state.identifier || ''; tnBox.value = state.tenant || '';
          drawType(); sync(); load(true).catch((e) => SOC.toast(e.message, 'bad'));
        });
        const triageSeg = alertsOnly ? SOC.seg([['open', 'Not closed'], ['new', 'New'], ['acknowledged', 'Acknowledged'], ['closed', 'Closed'], ['all', 'All']]
          .map(([value, label]) => ({ value, label })), state.triage, (v) => { state.triage = v; sync(); load(true).catch((e) => SOC.toast(e.message, 'bad')); }) : '';
        out.append(alertsOnly ? SOC.callout('Alerts are correlation detections plus anything logged at ERROR or CRITICAL (the same bar that pages on-call). '
          + 'Acknowledge an alert when you take it and close it when it is handled; the badge counts the new ones from the last 7 days. '
          + 'An ERROR-level detection also opens a case.') : '',
          alertsOnly ? h('div', { class: 'row' }, triageSeg, bulkBox) : '', savedBar, filters, newBar, tableBox, more);
        root.textContent = ''; root.appendChild(out);
        await load(true);
        // Live list: when the live feed brings new events (and every 30 s as a fallback),
        // count what arrived after the newest row on screen that matches these filters
        // and offer to show it -- never reshuffle the list under an analyst who is reading it.
        const checkNew = () => {
          if (SOC.drawer.isOpen()) return;
          api.get('/socperson/api/events', query({ since: topId, limit: 200 }), true).then((d) => {
            const n = d.events.length;
            newBar.textContent = '';
            if (!n) return;
            const what = (alertsOnly ? 'alert' : 'event') + (n === 1 ? '' : 's');
            newBar.appendChild(SOC.callout([h('strong', null, (d.next_cursor ? '200+' : fmt.n(n)) + ' new ' + what + ' since this list loaded. '),
              h('button', { class: 'btn small', type: 'button', onclick: () => load(true).catch((e) => SOC.toast(e.message, 'bad')) }, 'Show them')],
              alertsOnly ? 'bad' : 'warn'));
          }).catch(() => { /* transient; next tick retries */ });
        };
        ctl.poll(checkNew, 30000);
        ctl.onEvents(checkNew);
      }
    });
  }
  eventsView('alerts', 'Alerts', true);
  eventsView('events', 'Events', false);

  /* ============ analyst brief (Overview drill-down) ============ */
  SOC.register({
    id: 'explain', label: 'Analyst brief', title: 'Analyst brief',
    async render(root, ctl) {
      const p = ctl.params;
      const d = (await api.get('/socperson/api/brief', { kind: p.kind, value: p.value, hours: SOC.hours })).brief;
      const s = d.stats, ex = SOC.explainHref;
      document.getElementById('title').textContent = d.title;
      document.title = d.title + ' · SOC';
      root.textContent = '';
      const out = h('div', { class: 'stack' });

      const trend = s.previous === 0 ? (s.events ? 'new in this window' : 'none in the previous ' + d.hours + 'h either')
        : (s.change_pct > 0 ? '↑ ' : s.change_pct < 0 ? '↓ ' : '') + Math.abs(s.change_pct) + '% vs previous ' + d.hours + 'h (' + fmt.n(s.previous) + ')';
      out.append(
        h('div', { class: 'row brief-head' }, h('a', { href: '#/overview' }, '← Overview'), h('span', { class: 'spacer' }),
          // null = no matching event types, so there is nothing to open (an empty
          // filter would list every event instead).
          d.events_filter ? h('a', { class: 'btn ghost small', href: '#/events' + api.qs(d.events_filter) }, 'Open these events') : null),
        h('div', null, h('h2', null, d.title), h('div', { class: 'note' }, (d.subtitle ? d.subtitle + ' · ' : '') + 'last ' + d.hours + ' hours'),
          d.mitre.length ? h('div', { class: 'row' }, d.mitre.map((m) => h('span', { class: 'row' }, SOC.mitre([m.id]), h('span', { class: 'note' }, m.name)))) : null),
        h('div', { class: 'grid kpis' },
          SOC.kpi('Events', fmt.n(s.events), trend, s.change_pct > 50 || (s.previous === 0 && s.events) ? 'high' : 'info'),
          SOC.kpi('Source IPs', fmt.n(s.unique_ips), '', 'info'), SOC.kpi('Accounts', fmt.n(s.accounts), '', 'info'),
          SOC.kpi('First seen', s.first ? fmt.time(s.first).slice(5, 16) : '–', fmt.ago(s.first), 'info'),
          SOC.kpi('Last seen', s.last ? fmt.time(s.last).slice(5, 16) : '–', fmt.ago(s.last), 'info')),
        SOC.card('What this means', h('div', { class: 'brief-text' },
          h('p', null, h('strong', null, 'What it is'), d.what), h('p', null, h('strong', null, 'Why it matters'), d.why))),
        h('div', { class: 'grid cols-2' },
          SOC.card('What to check', h('ol', { class: 'steps' }, d.check.map((c) => h('li', null, c)))),
          SOC.card('Recommended response', h('ol', { class: 'steps' }, d.respond.map((c) => h('li', null, c))))));

      if (!s.events) { out.appendChild(SOC.empty('Nothing matched in the selected window. Widen the time window (top bar) to look further back.')); root.appendChild(out); return; }

      out.appendChild(SOC.card('Who is involved: source addresses', SOC.table({
        empty: 'No source addresses recorded.', rows: d.sources, onRow: (r) => SOC.go('entity', { ip: r.ip }),
        columns: [
          { label: 'Source IP', render: (r) => SOC.ipLink(r.ip) },
          { label: 'Events', num: true, key: 'events' }, { label: 'Kinds', num: true, key: 'types' }, { label: 'Accounts', num: true, key: 'accounts' },
          { label: 'Last', render: (r) => when(r.last) },
          { label: '', render: (r) => r.banned ? SOC.chip('banned', 'bad') : r.protected ? SOC.chip('shared', 'plain')
            : (needs('analyst') ? h('button', { class: 'btn danger small', type: 'button', onclick: () => SOC.drawer.open('Ban ' + r.ip, SOC.banForm(r.ip, () => SOC.reload())) }, 'Ban') : null) }]
      })));
      out.appendChild(SOC.card('Accounts involved', SOC.table({ empty: 'No accounts recorded.', rows: d.accounts, onRow: (r) => SOC.go('entity', { identifier: r.identifier }),
        columns: [{ label: 'Account', render: (r) => SOC.idLink(r.identifier) }, { label: 'Events', num: true, key: 'events' }, { label: 'IPs', num: true, key: 'ips' }, { label: 'Last', render: (r) => when(r.last) }] })));
      out.appendChild(h('div', { class: 'grid cols-2' },
        SOC.card('Made up of these event types', SOC.bars(d.types.map((t) => ({ label: t.label, value: t.count, href: d.kind === 'event_type' ? null : ex('event_type', t.event_type) })))),
        SOC.card('Targeted paths', d.paths.length ? SOC.table({ rows: d.paths, columns: [{ label: 'Path', cls: 'mono clip', key: 'path' }, { label: 'Hits', num: true, key: 'count' }] }) : SOC.empty('No request paths recorded.'))));
      out.appendChild(SOC.card('Recent examples', SOC.table({
        rows: d.recent, onRow: (e) => SOC.openEvent(e.id),
        columns: [{ label: 'Time', render: (e) => when(e.created_at) }, { label: 'Severity', render: (e) => SOC.level(e.level) }, { label: 'Event', key: 'label' },
          { label: 'Source', render: (e) => SOC.ipLink(e.ip) }, { label: 'Account', render: (e) => SOC.idLink(e.identifier) }, { label: 'Detail', cls: 'clip', key: 'message' }]
      }), h('a', { href: '#/events' + api.qs(d.events_filter) }, 'All of them')));
      root.appendChild(out);
    }
  });

  // The IP lookup's Location card: an estimate from the GeoIP files on the
  // server (utils/ip_geo.py), with which database said so and how old it is.
  function locationCard(g, st) {
    st = st || { available: false, databases: [], attribution: [] };
    if (!st.available) {
      return SOC.card('Location', h('p', { class: 'muted' },
        'No GeoIP database is installed on the server, so no locations are shown. scripts/update_geoip.sh installs one (docs/SOC.md, "IP locations").'));
    }
    let body;
    if (!g) body = SOC.empty('No location for this address.');
    else if (g.scope !== 'public') body = h('p', null, 'Not a public internet address (' + SOC.geoText(g) + '), so it has no location.');
    else if (!g.country && !g.city && !g.asn && !g.org) body = h('p', null, 'The GeoIP database has no entry for this address.');
    else {
      body = SOC.kv([
        ['Place', [g.city, g.region, g.country].filter(Boolean).join(', ') || 'Not in the database'],
        ['Coordinates', g.latitude != null && g.longitude != null
          ? h('span', { class: 'mono' }, g.latitude.toFixed(3) + ', ' + g.longitude.toFixed(3) + (g.accuracy_km ? '  (within ' + g.accuracy_km + ' km)' : '')) : null],
        ['Network', g.asn || g.org ? [g.asn ? 'AS' + g.asn : '', g.org || ''].filter(Boolean).join(' ') : null],
        ['Address block', g.network ? h('span', { class: 'mono' }, g.network) : null]
      ]);
    }
    const stale = st.databases.filter((db) => db.stale);
    return SOC.card('Location', h('div', { class: 'stack' }, body,
      stale.length ? SOC.callout('The GeoIP data is ' + Math.max(...stale.map((db) => db.age_days)) + ' days old; scripts/update_geoip.sh refreshes it.', 'warn') : null,
      h('p', { class: 'note' }, 'Approximate. Mobile, VPN and cloud addresses show where the network is registered, not where the person is. From ',
        st.databases.map((db, i) => [i ? ', ' : '', db.type + ' (built ' + db.built + ')']), '. ',
        st.attribution.map((a, i) => [i ? ' · ' : '', h('a', { href: a.url, target: '_blank', rel: 'noopener noreferrer' }, a.text)]))));
  }

  /* ============ entity lookup ============ */
  SOC.register({
    id: 'entity', label: 'Lookup', title: 'IP & account lookup', icon: 'entity',
    async render(root, ctl) {
      const p = ctl.params;
      const kind = p.identifier ? 'identifier' : 'ip';
      const value = p.identifier || p.ip || '';
      // Empty "Look up" now says what is missing (required), and the dropdowns re-run the
      // lookup when there is something to look up; both used to do nothing.
      const kindSel = select([['ip', 'IP address'], ['identifier', 'Account']], kind, { 'aria-label': 'Lookup type', onchange: () => box.value.trim() && go() });
      const box = h('input', { class: 'input', 'aria-label': 'Value', placeholder: 'IP address, or account (email, username, ID)', value, required: true });
      const days = select([['7', '7 days'], ['30', '30 days'], ['90', '90 days']], p.days || '30', { 'aria-label': 'Look-back', onchange: () => box.value.trim() && go() });
      // An email or user name looked up as "IP address" (the default) went to the IP
      // endpoint and came back "Request failed (400)": look up what was typed as an account.
      const isIp = (v) => /^\d{1,3}(\.\d{1,3}){3}$/.test(v) || (v.includes(':') && /^[0-9a-f:.]+$/i.test(v));
      const go = () => {
        const v = box.value.trim();
        if (!v) { box.reportValidity(); return; }
        if (kindSel.value === 'ip' && !isIp(v)) kindSel.value = 'identifier';
        SOC.go('entity', { [kindSel.value]: v, days: days.value });
      };
      const bar = h('form', { class: 'filters', onsubmit: (e) => { e.preventDefault(); go(); } }, kindSel, box, days, h('button', { class: 'btn', type: 'submit' }, 'Look up'));
      root.textContent = ''; root.appendChild(bar);
      if (!value) { root.appendChild(SOC.empty('Enter an IP address or an account identifier to see everything the platform recorded about it.')); return; }
      const res = await api.get(kind === 'ip' ? '/socperson/api/entity/ip/' + encodeURIComponent(value) : '/socperson/api/entity/identifier',
        kind === 'ip' ? { days: days.value } : { value, days: days.value });
      const d = res.entity;
      const out = h('div', { class: 'stack' });
      const title = h('div', { class: 'row' }, h('h2', { class: 'mono' }, d.value),
        kind === 'ip' && res.geo ? h('span', { class: 'muted', title: SOC.geoTitle(res.geo) }, SOC.geoText(res.geo)) : null,
        d.ban ? SOC.chip('banned', 'bad') : null, d.protected ? SOC.chip('shared / private', 'plain') : null,
        (res.watch || []).length ? h('a', { href: '#/watchlist', class: 'chip sev-medium', title: res.watch.map((w) => w.value + ': ' + w.reason).join(' · ') }, 'watched') : null);
      const acts = h('div', { class: 'row' });
      if (kind === 'ip' && needs('analyst')) {
        if (d.ban) acts.appendChild(h('button', { class: 'btn ghost small', type: 'button', onclick: () => {
          // Inside a range ban the range is what is lifted: lifting the address alone did nothing.
          const target = d.ban.range || d.value;
          SOC.confirm('Lift the ban on ' + target + (d.ban.range ? ' (every address in that range)' : '') + (d.ban.company ? ' in ' + d.ban.company + '\'s list' : '') + '?', { danger: false }).then((ok) => ok && act(api.post('/socperson/api/bans/remove', { ip: target, tenant_id: d.ban.tenant_id }), 'Ban lifted').then(() => SOC.reload()).catch(() => {}));
        } }, 'Lift ban'));
        else if (!d.protected) acts.appendChild(h('button', { class: 'btn danger small', type: 'button', onclick: () => SOC.drawer.open('Ban ' + d.value, SOC.banForm(d.value, () => SOC.reload())) }, 'Ban IP'));
      }
      if (needs('analyst') && SOC.watchForm && !(res.watch || []).some((w) => w.value === d.value)) acts.appendChild(h('button', { class: 'btn ghost small', type: 'button', onclick: () => SOC.drawer.open('Watch ' + d.value, SOC.watchForm(d.value, () => SOC.reload())) }, 'Watch'));
      if (needs('analyst')) acts.appendChild(h('button', { class: 'btn small', type: 'button', onclick: () => SOC.drawer.open('New case', SOC.caseForm({ title: 'Investigate ' + d.value, severity: d.high_severity ? 'high' : 'medium', summary: d.events + ' events in ' + d.days + ' days', source_type: kind === 'ip' ? 'ip' : 'manual' })) }, 'Open case'));
      acts.appendChild(h('a', { class: 'btn ghost small', href: '#/events?' + (kind === 'ip' ? 'ip=' : 'identifier=') + encodeURIComponent(d.value) }, 'All events'));
      out.append(title, acts);
      if (kind === 'ip') out.appendChild(locationCard(res.geo, res.geo_status));
      if (d.excluded) out.appendChild(SOC.callout(d.excluded, 'warn'));
      if (d.ban) out.appendChild(SOC.callout((d.ban.range ? 'Banned as part of the range ' + d.ban.range + ' by ' : d.ban.company ? 'Banned in ' + d.ban.company + '\'s own list' + (d.ban.other_companies ? ' (and ' + d.ban.other_companies + ' other compan' + (d.ban.other_companies === 1 ? 'y' : 'ies') + ')' : '') + ' by ' : 'Banned by ') + (d.ban.by || 'unknown') + ' on ' + fmt.time(d.ban.at) + ' — ' + (d.ban.reason || 'no reason recorded') + (d.ban.expires ? ' (until ' + fmt.time(d.ban.expires) + ')' : ' (until lifted)'), 'bad'));
      out.appendChild(h('div', { class: 'grid kpis' },
        SOC.kpi('Events', fmt.n(d.events), 'last ' + d.days + ' days', 'info'), SOC.kpi('High severity', fmt.n(d.high_severity), '', d.high_severity ? 'high' : 'ok'),
        SOC.kpi('Kinds of event', fmt.n(d.event_types), '', 'info'), SOC.kpi('First seen', d.first_seen ? fmt.time(d.first_seen).slice(5, 16) : '–', fmt.ago(d.first_seen), 'info'),
        SOC.kpi('Last seen', d.last_seen ? fmt.time(d.last_seen).slice(5, 16) : '–', fmt.ago(d.last_seen), 'info')));
      if (kind === 'ip') {
        const devices = d.devices || [];
        out.appendChild(SOC.card('Devices at this address (signed in)', devices.length ? SOC.table({
          rows: devices,
          columns: [{ label: 'Device', render: (r) => deviceCell(r.device) }, { label: 'Account', cls: 'clip', key: 'account' },
            { label: 'Browser', key: 'browser' }, { label: 'First seen', render: (r) => when(r.first_seen) }, { label: 'Last seen', render: (r) => when(r.last_seen) },
            { label: '', render: (r) => r.banned ? SOC.chip('blocked', 'bad') : needs('analyst') ? h('button', { class: 'btn danger small', type: 'button', onclick: () => SOC.drawer.open('Block device', SOC.deviceBanForm(r, () => SOC.reload())) }, 'Block device') : null }]
        }) : SOC.empty('No signed-in device recorded at this address in the window. Everyone in an office shares its public address; each device that signs in is listed here separately.')));
      }
      if (!d.events) { out.appendChild(SOC.empty('The platform has recorded nothing for this value in the window.')); root.appendChild(out); return; }
      out.appendChild(h('div', { class: 'grid cols-2' },
        SOC.card('What it did', SOC.bars(d.types.map((t) => ({ label: t.label, value: t.count, href: '#/events?event_type=' + encodeURIComponent(t.event_type) + '&' + (kind === 'ip' ? 'ip=' : 'identifier=') + encodeURIComponent(d.value) })))),
        SOC.card(kind === 'ip' ? 'Accounts it touched' : 'Addresses it used', d.other.length
          ? SOC.table({ rows: d.other, columns: [{ label: kind === 'ip' ? 'Account' : 'IP', render: (r) => kind === 'ip' ? SOC.idLink(r.value) : SOC.ipLink(r.value) }, { label: 'Events', num: true, key: 'count' }] })
          : SOC.empty('None recorded.'))));
      out.appendChild(h('div', { class: 'grid cols-2' },
        SOC.card('Paths requested', d.paths.length ? SOC.table({ rows: d.paths, columns: [{ label: 'Path', cls: 'mono clip', key: 'path' }, { label: 'Hits', num: true, key: 'count' }] }) : SOC.empty('None recorded.')),
        SOC.card('ATT&CK techniques', d.techniques.length ? h('ul', { class: 'list' }, d.techniques.map((t) => h('li', null, SOC.mitre([t.id]), ' ', t.name))) : SOC.empty('No ATT&CK-mapped activity.'))));
      out.appendChild(SOC.card('Recent events', SOC.table({
        rows: d.recent, onRow: (e) => SOC.openEvent(e.id),
        columns: [{ label: 'Time', render: (e) => when(e.created_at) }, { label: 'Severity', render: (e) => SOC.level(e.level) }, { label: 'Event', key: 'label' },
          { label: 'Request', cls: 'mono clip', render: (e) => e.path ? (e.method || '') + ' ' + e.path : null }]
      })));
      root.appendChild(out);
    }
  });

  /* ============ cases ============ */
  function openCase(id) {
    const token = SOC.drawer.open('Case #' + id, SOC.skeleton());
    Promise.all([api.get('/socperson/api/cases/' + id), api.get('/socperson/api/assignees')]).then(([{ case: c, certin }, { assignees }]) => {
      if (!SOC.drawer.showing(token)) return;      // closed or left while it loaded
      const box = h('div', { class: 'stack' });
      const status = select([['open', 'Open'], ['investigating', 'Investigating'], ['contained', 'Contained'], ['resolved', 'Resolved'], ['false_positive', 'False positive']], c.status, { id: 'cStatus' });
      const sev = select(['critical', 'high', 'medium', 'low', 'info'].map((s) => [s, s]), c.severity, { id: 'cSev2' });
      // Pick from real analysts; keep a former assignee visible so saving other fields does not fail.
      const people = assignees.slice();
      if (c.assignee && people.indexOf(c.assignee) < 0) people.unshift(c.assignee);
      const who = select([['', 'Unassigned']].concat(people.map((u) => [u, u + (u === SOC.user ? ' (me)' : '') + (assignees.indexOf(u) < 0 ? ' (inactive)' : '')])), c.assignee || '', { id: 'cWho' });
      const res = h('textarea', { class: 'textarea', id: 'cRes', maxlength: '5000' }, c.resolution || '');
      const editable = needs('analyst');
      [status, sev, who, res].forEach((x) => { x.disabled = !editable; });
      box.appendChild(h('div', { class: 'row' }, h('h3', null, c.title), SOC.sev(c.severity)));
      if (c.summary) box.appendChild(h('p', null, c.summary));
      box.appendChild(SOC.kv([['Created', fmt.time(c.created_at) + ' by ' + c.created_by], ['Updated', fmt.time(c.updated_at)], ['Source', c.source_type + (c.source_event_id ? ' · event #' + c.source_event_id : '')]]));
      const caseBtns = h('div', { class: 'row' });
      if (c.source_event_id) caseBtns.appendChild(h('button', { class: 'btn ghost small', type: 'button', onclick: () => SOC.openEvent(c.source_event_id) }, 'View source event'));
      if (editable) caseBtns.appendChild(h('a', { class: 'btn ghost small', href: '/socperson/api/cases/' + id + '/evidence', download: '' }, 'Export SHA-256 evidence'));
      const copilotOut = h('div');
      caseBtns.appendChild(h('button', { class: 'btn ghost small', type: 'button', onclick: (e) => {
        const b = e.currentTarget; b.disabled = true; b.textContent = 'Analyzing…';
        api.get('/socperson/api/cases/' + id + '/copilot').then(({ analysis: a }) => {
          copilotOut.textContent = '';
          copilotOut.appendChild(SOC.card('SOC Copilot (offline triage)', h('div', { class: 'stack' },
            h('p', null, a.summary),
            a.mitre_techniques && a.mitre_techniques.length ? h('div', { class: 'row' }, a.mitre_techniques.map((m) => SOC.mitre([m.id]))) : null,
            h('ul', { class: 'list' }, (a.recommendations || []).map((r) =>
              h('li', { class: 'copilot-rec' }, r.action, r.requires_approval ? [' ', SOC.chip('approval required', 'sev-medium')] : null))),
            h('p', { class: 'note' }, a.safety_notice))));
        }).catch((err) => SOC.toast(err.message, 'bad')).finally(() => { b.disabled = false; b.textContent = 'Analyze with Copilot'; });
      } }, 'Analyze with Copilot'));
      box.append(caseBtns, copilotOut);
      const form = h('form', { class: 'stack', onsubmit: (e) => {
        e.preventDefault();
        const body = { status: status.value, severity: sev.value, resolution: res.value };
        if (who.value !== (c.assignee || '')) body.assignee = who.value;      // only send a real change
        act(api.post('/socperson/api/cases/' + id, body), 'Case updated')
          .then(() => { SOC.refreshPulse(); openCase(id); }).catch(() => {});
      } }, field('Status', status, 'cStatus'), field('Severity', sev, 'cSev2'), field('Assignee', who, 'cWho'), field('Resolution / findings', res, 'cRes'),
        editable ? h('button', { class: 'btn', type: 'submit' }, 'Save changes') : null);
      // CERT-In (soc-certin.js): a running 6-hour clock goes above the form, where it is seen first.
      const certCard = SOC.certinCard(c, certin, () => openCase(id));
      if (c.certin) box.appendChild(certCard);
      box.appendChild(form);
      if (!c.certin) box.appendChild(certCard);
      const note = h('textarea', { class: 'textarea', id: 'cNote', maxlength: '5000', placeholder: 'Add an investigation note…' });
      box.appendChild(SOC.card('Timeline', h('div', { class: 'stack' },
        c.notes.length ? h('ul', { class: 'list' }, c.notes.map((n) => h('li', null, h('div', { class: 'note' }, n.author + ' · ' + fmt.time(n.created_at)), h('div', null, n.body)))) : SOC.empty('No notes yet.'),
        editable ? h('form', { class: 'stack', onsubmit: (e) => {
          e.preventDefault();
          act(api.post('/socperson/api/cases/' + id + '/notes', { body: note.value }), 'Note added').then(() => openCase(id)).catch(() => {});
        } }, note, h('button', { class: 'btn small', type: 'submit' }, 'Add note')) : null)));
      SOC.drawer.open('Case #' + id, box);
    }).catch((err) => SOC.drawer.showing(token) && SOC.drawer.open('Case #' + id, SOC.callout(err.message, 'bad')));
  }
  SOC.register({
    id: 'cases', label: 'Cases', title: 'Cases',
    async render(root, ctl) {
      const mode = ctl.params.status || 'open';
      const d = await api.get('/socperson/api/cases', mode === 'mine' ? { status: 'open', assignee: SOC.user } : { status: mode === 'all' ? '' : mode });
      const top = h('div', { class: 'row' },
        SOC.seg([{ value: 'mine', label: 'My open cases' }, { value: 'open', label: 'Open' }, { value: 'certin', label: 'CERT-In' }, { value: 'resolved', label: 'Resolved' }, { value: 'false_positive', label: 'False positive' }, { value: 'all', label: 'All' }], mode, (v) => SOC.go('cases', { status: v })),
        h('span', { class: 'spacer' }),
        needs('analyst') ? h('button', { class: 'btn', type: 'button', onclick: () => SOC.drawer.open('New case', SOC.caseForm({}, (cid) => openCase(cid))) }, 'New case') : null);
      const qBox = h('input', { class: 'input', type: 'search', 'aria-label': 'Filter cases', placeholder: 'Filter by #id, title, assignee, or source…' });
      const sevSel = select([['', 'All severities'], ['critical', 'Critical'], ['high', 'High'], ['medium', 'Medium'], ['low', 'Low'], ['info', 'Info']], '', { 'aria-label': 'Filter severity' });
      const countLbl = h('span', { class: 'note' });
      const tableBox = h('div');
      const renderCases = () => {
        const q = qBox.value.trim().toLowerCase(), sv = sevSel.value;
        const rows = d.cases.filter((c) => {
          if (sv && c.severity !== sv) return false;
          if (!q) return true;
          const hay = ('#' + c.id + ' ' + (c.title || '') + ' ' + (c.assignee || '') + ' ' + (c.source_type || '')).toLowerCase();
          return hay.indexOf(q) >= 0;
        });
        countLbl.textContent = rows.length === d.cases.length ? fmt.n(d.cases.length) + ' cases' : fmt.n(rows.length) + ' of ' + fmt.n(d.cases.length) + ' cases';
        tableBox.textContent = '';
        tableBox.appendChild(SOC.table({
          empty: d.cases.length ? 'No cases match these filters.' : (mode === 'mine' ? 'No open cases are assigned to you.' : mode === 'certin' ? 'No case is marked reportable to CERT-In. Mark one from its drawer.' : 'No cases here. Open one from an alert, event or lookup.'),
          rows, sortable: true, onRow: (c) => openCase(c.id),
          columns: [{ label: '#', num: true, key: 'id' }, { label: 'Title', cls: 'clip', key: 'title' }, { label: 'Severity', key: 'severity', render: (c) => SOC.sev(c.severity) },
            { label: 'Status', key: 'status', render: (c) => [SOC.chip(c.status.replace('_', ' '), 'plain'), c.certin ? [' ', SOC.certinChip(c)] : null] }, { label: 'Assignee', key: 'assignee' },
            { label: 'Updated', sort: (c) => c.updated_at || '', render: (c) => when(c.updated_at) }, { label: 'Source', key: 'source_type', render: (c) => c.source_type + (c.source_event_id ? ' #' + c.source_event_id : '') }]
        }));
      };
      const savedCases = SOC.savedFilters('soc.filters.cases', () => ({ q: qBox.value, severity: sevSel.value }), (f) => {
        qBox.value = f.q || ''; sevSel.value = f.severity || ''; renderCases();
      });
      qBox.addEventListener('input', renderCases);
      sevSel.addEventListener('change', renderCases);
      root.textContent = '';
      root.append(top, savedCases, h('div', { class: 'filters' }, qBox, sevSel, countLbl), tableBox);
      renderCases();
      if (ctl.params.open) openCase(Number(ctl.params.open));
    }
  });

  /* ============ locked accounts: investigate, then unlock ============ */
  const KINDS = { admin: 'Admin', hr: 'HR', manager: 'Manager', employee: 'Employee' };
  const accountKind = (a) => !a.account ? SOC.chip('no such account', 'warn')
    : [KINDS[a.account] || a.account, a.active === false ? [' ', SOC.chip('deactivated', 'plain')] : null];
  const minsLeft = (s) => Math.max(1, Math.ceil(s / 60)) + ' min left';
  const lockState = (a) => a.locked ? SOC.chip('locked · ' + minsLeft(a.seconds_left), 'bad')
    : h('span', { title: 'The lock has run out, but the failures are still counted: the next wrong password locks it again.' }, SOC.chip('re-locks on next wrong password', 'warn'));

  // The unlock form: the reason is required and goes into the audit trail.
  function unlockForm(a, done) {
    const reason = h('input', { class: 'input', id: 'unlockReason', maxlength: '240', required: true,
      placeholder: 'Why is it safe? e.g. confirmed with the person by phone; failures from their usual address' });
    return h('form', { class: 'stack', onsubmit: async (e) => {
      e.preventDefault();
      if (!(await SOC.confirm('Unlock ' + a.identifier + ' at ' + a.company + '? Their failed sign-ins are cleared on the website and in the app. ' +
        'The password does not change.', { okText: 'Unlock', danger: false }))) return;
      act(api.post('/socperson/api/lockouts/unlock', { tenant_id: a.tenant_id, identifier: a.identifier, reason: reason.value }), a.identifier + ' unlocked')
        .then(() => { SOC.drawer.close(); if (done) done(); }).catch(() => {});
    } },
      field('Reason for unlocking (kept in the audit trail)', reason, 'unlockReason'),
      h('div', { class: 'row' }, h('button', { class: 'btn', type: 'submit' }, 'Unlock account')),
      h('p', { class: 'note' }, 'If someone else may know the password, do not just unlock: ask the company to reset it, or ban the addresses instead.'));
  }

  // What to check before unlocking: where the failed sign-ins came from, and
  // whether the account has signed in from those addresses before.
  function openLockout(a, done) {
    const token = SOC.drawer.open('Locked account · ' + a.identifier, SOC.skeleton());
    api.get('/socperson/api/lockouts/evidence', { tenant_id: a.tenant_id, identifier: a.identifier }).then(({ evidence: e }) => {
      if (!SOC.drawer.showing(token)) return;      // closed or left while it loaded
      const box = h('div', { class: 'stack' });
      box.appendChild(SOC.kv([['Company', e.company], ['Account', h('span', { class: 'mono' }, e.identifier)], ['Kind', accountKind(e)]].concat(
        e.places.length ? e.places.map((p) => [p.label, fmt.n(p.failed) + ' failed in a row · ' + (p.locked ? 'locked, ' + minsLeft(p.seconds_left) : 'lock run out, re-locks on next wrong password')])
          : [['State', 'No lockout or failed sign-ins on record now (signed in since, or already unlocked).']])));
      if (!e.account) box.appendChild(SOC.callout('No account here signs in with this name. Someone typed a name that does not exist; there is nobody to unlock.', 'warn'));
      box.appendChild(h('h3', null, 'Failed sign-ins in the last ' + e.days + ' days, by address'));
      if (e.look_alikes) {
        box.appendChild(SOC.callout('The event log keeps sign-in names masked (' + e.masked + '). ' + e.look_alikes + ' other name' + (e.look_alikes === 1 ? '' : 's') +
          ' in this company ' + (e.look_alikes === 1 ? 'masks' : 'mask') + ' the same way, so some of these failures may be theirs.', 'warn'));
      }
      box.appendChild(SOC.table({
        empty: 'The event log has no failed sign-ins for this account in that time.', rows: e.addresses,
        columns: [{ label: 'From', render: (r) => [SOC.ipLink(r.ip), r.scope ? [' ', SOC.chip(r.scope === 'test' ? 'your testing' : 'internal', 'plain')] : null] },
          { label: 'Failures', num: true, key: 'failures' },
          { label: 'Signed in from here before?', render: (r) => r.known_since ? h('span', { title: 'First signed in from here ' + fmt.time(r.known_since) }, SOC.chip('yes', 'ok'))
            : SOC.chip('never', 'bad') },
          // Only worth a column when the account has failures in both places.
          e.places.length > 1 ? { label: 'Where', render: (r) => r.places.join(', ') } : null,
          { label: 'Last failure', render: (r) => when(r.last) }].filter(Boolean)
      }));
      box.appendChild(h('p', { class: 'note' }, fmt.n(e.failures) + (e.capped ? '+' : '') + ' failed sign-ins recorded. The account has signed in successfully from ' +
        fmt.n(e.known_addresses) + ' address' + (e.known_addresses === 1 ? '' : 'es') + ' before. Failures from an address it has used before point to the person themselves; ' +
        'many failures from new addresses point to someone guessing.'));
      if (needs('analyst') && e.places.length) box.appendChild(unlockForm(a, done));
      SOC.drawer.open('Locked account · ' + a.identifier, box);
    }).catch((err) => { if (SOC.drawer.showing(token)) SOC.drawer.open('Locked account', SOC.callout(err.message, 'bad')); });
  }

  async function renderLockouts(root) {
    const d = await api.get('/socperson/api/lockouts');
    root.appendChild(SOC.callout('Company accounts locked by wrong passwords: ' + d.max_attempts + ' in a row locks one for 15 minutes. Only a successful sign-in resets ' +
      'the count, so once the lock runs out the next wrong password locks it again; those stay listed for ' + d.recent_days + ' days. Open an account to see where ' +
      'its failed sign-ins came from, then unlock it if they were the person’s own. Unlocking clears its failures on the website and in the app; the password does not change.'));
    root.appendChild(h('p', { class: 'note' }, fmt.n(d.locked_now) + ' locked now, ' + fmt.n(d.total - d.locked_now) + ' waiting to re-lock' +
      (d.total > d.accounts.length ? '; showing ' + fmt.n(d.accounts.length) : '') + '.'));
    root.appendChild(SOC.table({
      empty: 'No account is locked out.', rows: d.accounts, sortable: true, onRow: (a) => openLockout(a, SOC.reload),
      columns: [{ label: 'Tenant', key: 'company' },
        { label: 'Account', key: 'identifier', render: (a) => [h('span', { class: 'mono' }, a.identifier), a.testing ? [' ', SOC.chip('your testing', 'plain')] : null] },
        { label: 'Kind', key: 'account', render: accountKind }, { label: 'Where', sort: false, render: (a) => a.places.map((p) => p.label).join(', ') },
        { label: 'Failed', num: true, key: 'failed' }, { label: 'State', sort: (a) => a.locked ? 1 : 0, render: lockState }, { label: 'Last attempt', sort: (a) => a.last_attempt || '', render: (a) => when(a.last_attempt) },
        { label: '', sort: false, render: (a) => h('button', { class: 'btn ghost small', type: 'button', onclick: () => openLockout(a, SOC.reload) },
          needs('analyst') ? 'Investigate & unlock' : 'Investigate') }]
    }));
    if (d.errors && d.errors.length) root.appendChild(h('p', { class: 'note' }, d.errors.length + ' tenant(s) could not be read.'));
  }

  /* ============ response: bans + risky sessions + locked accounts ============ */
  SOC.register({
    id: 'response', label: 'Response', title: 'Response actions',
    async render(root, ctl) {
      const tab = ctl.params.tab || 'bans';
      const tabs = h('div', { class: 'tabs', role: 'tablist' }, [['bans', 'IP bans'], ['locked', 'Locked accounts'], ['signedin', 'Signed in'], ['sessions', 'Risky sessions']].map(([k, l]) =>
        h('button', { role: 'tab', 'aria-selected': String(tab === k), onclick: () => SOC.go('response', { tab: k }) }, l)));
      root.textContent = ''; root.appendChild(tabs);
      if (tab === 'locked') {
        await renderLockouts(root);
        return;
      }
      if (tab === 'signedin') {
        const d = await api.get('/socperson/api/signed_in');
        const dur = (s) => (s < 90 ? 'just now' : s < 3600 ? Math.round(s / 60) + ' min ago' : Math.floor(s / 3600) + ' h ' + Math.round((s % 3600) / 60) + ' min ago');
        root.appendChild(SOC.callout('Every signed-in company session right now, across tenants: not logged out, within the 8-hour limit and used ' +
          'within the company\'s idle timeout. Revoking ends it on its very next request. Your test accounts and companies are left out.'));
        if (needs('admin')) {
          root.appendChild(h('div', { class: 'row' }, h('button', { class: 'btn danger', type: 'button', onclick: async () => {
            if (!(await SOC.confirm('Sign out everyone in every company? Every browser session and app sign-in made before now ends on its next request, ' +
              'and people have to sign in again. Your console session is not affected.', { okText: 'Sign out everyone' }))) return;
            act(api.post('/socperson/api/sessions/sign_out_everyone', {}), 'Everyone is signed out').then(() => SOC.reload()).catch(() => {});
          } }, 'Sign out everyone')));
        }
        if (d.signed_out_everyone) {
          root.appendChild(h('p', { class: 'note' }, 'Everyone was last signed out ' + fmt.time(d.signed_out_everyone.at) + ' (' + fmt.ago(d.signed_out_everyone.at) + ') by ' + (d.signed_out_everyone.by || 'unknown') + '.'));
        }
        root.appendChild(h('p', { class: 'note' }, fmt.n(d.total) + ' signed in' + (d.total > d.sessions.length ? '; showing the ' + fmt.n(d.sessions.length) + ' most recently active' : '') + '.'));
        root.appendChild(SOC.table({
          empty: 'Nobody is signed in right now.', rows: d.sessions,
          columns: [{ label: 'Tenant', key: 'company' }, { label: 'Account', render: (s) => SOC.idLink(s.identifier) }, { label: 'Type', key: 'type' },
            { label: 'Browser', key: 'browser' }, { label: 'Network', render: (s) => h('span', { class: 'mono' }, s.network || '') },
            { label: 'Signed in', render: (s) => dur(s.started_seconds_ago) }, { label: 'Last active', render: (s) => dur(s.active_seconds_ago) },
            { label: '', render: (s) => needs('analyst') && s.sid ? h('button', { class: 'btn danger small', type: 'button', onclick: () => {
              SOC.confirm('Revoke this session for ' + s.identifier + '?').then((ok) => ok && act(api.post('/socperson/api/sessions/revoke', { tenant_id: s.tenant_id, sid: s.sid }), 'Session revoked').then(() => SOC.reload()).catch(() => {}));
            } }, 'Revoke') : null }]
        }));
        if (d.errors && d.errors.length) root.appendChild(h('p', { class: 'note' }, d.errors.length + ' tenant(s) could not be read.'));
        return;
      }
      if (tab === 'sessions') {
        const d = await api.get('/socperson/api/sessions');
        root.appendChild(SOC.callout('Sessions the risk engine has scored or flagged, across tenants. Revoking marks a session compromised; the app refuses it on its very next request.'));
        if (d.total > d.sessions.length) root.appendChild(h('p', { class: 'note' }, 'Showing the newest ' + fmt.n(d.sessions.length) + ' of ' + fmt.n(d.total) + ' risky sessions.'));
        root.appendChild(SOC.table({
          empty: 'No risky sessions right now.', rows: d.sessions,
          columns: [{ label: 'Tenant', key: 'company' }, { label: 'Account', render: (s) => SOC.idLink(s.identifier) }, { label: 'Type', key: 'type' },
            { label: 'Score', num: true, key: 'score' }, { label: 'Status', render: (s) => SOC.chip(s.status, s.status === 'compromised' ? 'bad' : 'plain') },
            { label: 'Reason', cls: 'clip', key: 'reason' }, { label: 'Updated', render: (s) => when(s.updated_at) },
            { label: '', render: (s) => needs('analyst') && s.status !== 'compromised' && s.sid ? h('button', { class: 'btn danger small', type: 'button', onclick: () => {
              SOC.confirm('Revoke this session for ' + s.identifier + '?').then((ok) => ok && act(api.post('/socperson/api/sessions/revoke', { tenant_id: s.tenant_id, sid: s.sid }), 'Session revoked').then(() => SOC.reload()).catch(() => {}));
            } }, 'Revoke') : null }]
        }));
        if (d.errors && d.errors.length) root.appendChild(h('p', { class: 'note' }, d.errors.length + ' tenant(s) could not be read.'));
        return;
      }
      const d = await api.get('/socperson/api/bans');
      if (needs('analyst')) {
        const ip = h('input', { class: 'input', id: 'nbIp', placeholder: 'IP address or range (203.0.113.0/24)', required: true, 'aria-label': 'IP address or CIDR range' });
        const why = h('input', { class: 'input', id: 'nbWhy', placeholder: 'Reason', required: true, maxlength: '240', 'aria-label': 'Reason' });
        const dur = select(DURATIONS, '1440', { 'aria-label': 'Duration' });
        root.appendChild(h('form', { class: 'filters', onsubmit: async (e) => {
          e.preventDefault();
          if (!(await SOC.confirm('Ban ' + ip.value.trim() + '?', { okText: 'Ban' }))) return;
          act(api.post('/socperson/api/bans', { ip: ip.value.trim(), reason: why.value, minutes: Number(dur.value) }), 'Banned').then(() => SOC.reload()).catch(() => {});
        } }, ip, why, dur, h('button', { class: 'btn danger', type: 'submit' }, 'Ban')));
      }
      const shownActive = d.bans.filter((b) => b.active && !b.testing).length;
      if (d.active_total > shownActive) root.appendChild(h('p', { class: 'note' }, 'Showing ' + fmt.n(shownActive) + ' of ' + fmt.n(d.active_total) + ' active bans.'));
      if (d.testing_active) root.appendChild(h('p', { class: 'note' }, fmt.n(d.testing_active) + ' active ban' + (d.testing_active === 1 ? ' is' : 's are') + ' on your own test addresses (SOC_TEST_CIDRS): listed so you can lift them, marked "your testing", and not counted as attacks stopped.'));
      root.appendChild(SOC.table({
        empty: 'No bans recorded.', rows: d.bans,
        columns: [{ label: 'IP', render: (b) => SOC.ipLink(b.ip) }, { label: 'Status', render: (b) => [SOC.chip(b.active ? 'active' : 'expired', b.active ? 'bad' : 'plain'), b.testing ? SOC.chip('your testing', 'plain') : null] },
          { label: 'Scope', render: (b) => b.tenant_id == null ? 'Platform' : h('span', { title: 'Older ban stored in this company’s own list; still enforced on its pages' }, b.company) },
          { label: 'Reason', cls: 'clip', key: 'reason' }, { label: 'By', key: 'by' }, { label: 'Since', render: (b) => when(b.at) },
          { label: 'Until', render: (b) => b.expires ? fmt.time(b.expires) : 'until lifted' },
          { label: '', render: (b) => needs('analyst') && b.active ? h('button', { class: 'btn ghost small', type: 'button', onclick: () => {
            const where = b.tenant_id == null ? '' : ' for ' + b.company;
            SOC.confirm('Lift the ban on ' + b.ip + where + '?', { danger: false }).then((ok) => ok && act(api.post('/socperson/api/bans/remove', { ip: b.ip, tenant_id: b.tenant_id }), 'Ban lifted').then(() => SOC.reload()).catch(() => {}));
          } }, 'Lift') : null }]
      }));
      root.appendChild(h('p', { class: 'note' }, 'An IP ban does not refuse devices that have signed in from that address before, so the rest of an office behind one public IP keeps working. Addresses several signed-in accounts share are never sent to the host firewall or Cloudflare, which see addresses only.'));
      const devices = d.devices || [];
      root.appendChild(SOC.card('Blocked devices', devices.length ? SOC.table({
        rows: devices,
        columns: [{ label: 'Device', render: (b) => deviceCell(b.device) }, { label: 'Network IP', render: (b) => b.ip ? SOC.ipLink(b.ip) : '–' },
          { label: 'Account', cls: 'clip', render: (b) => b.account || '–' }, { label: 'Browser', render: (b) => b.browser || '–' },
          { label: 'Status', render: (b) => SOC.chip(b.active ? 'active' : 'expired', b.active ? 'bad' : 'plain') },
          { label: 'Reason', cls: 'clip', key: 'reason' }, { label: 'By', key: 'by' }, { label: 'Since', render: (b) => when(b.at) },
          { label: 'Until', render: (b) => b.expires ? fmt.time(b.expires) : 'until lifted' },
          { label: '', render: (b) => needs('analyst') && b.active ? h('button', { class: 'btn ghost small', type: 'button', onclick: () => {
            SOC.confirm('Lift the ban on device ' + b.device.slice(0, 8) + '?', { danger: false }).then((ok) => ok && act(api.post('/socperson/api/bans/device/remove', { device: b.device }), 'Ban lifted').then(() => SOC.reload()).catch(() => {}));
          } }, 'Lift') : null }]
      }) : SOC.empty('No device bans. A device that keeps tripping the firewall or the rate limits after signing in is blocked on its own, without its address.')));
      if (d.errors && d.errors.length) root.appendChild(h('p', { class: 'note' }, d.errors.length + ' tenant(s) could not be read.'));
    }
  });

  /* ============ tenants ============ */
  SOC.register({
    id: 'tenants', label: 'Tenants', title: 'Tenant activity',
    async render(root) {
      const d = await api.get('/socperson/api/tenants', { hours: SOC.hours });
      root.textContent = '';
      root.append(SOC.callout(d.note), h('div', { class: 'stack' }), SOC.table({
        empty: 'No tenants.', rows: d.tenants,
        columns: [{ label: 'Company', key: 'company' }, { label: 'Slug', render: (t) => h('a', { class: 'mono', href: '#/events?tenant=' + encodeURIComponent(t.slug) }, t.slug) },
          { label: 'Status', render: (t) => SOC.chip(t.status, t.status === 'active' ? 'ok' : 'bad') }, { label: 'Billing', key: 'billing_state' },
          { label: 'Events', num: true, key: 'events' },
          { label: 'Alerts', num: true, render: (t) => t.alerts ? h('a', { class: 'mono', href: '#/alerts?tenant=' + encodeURIComponent(t.slug) }, fmt.n(t.alerts)) : '0' },
          { label: 'Dup. signups', num: true, key: 'duplicate_alerts' }]
      }), h('p', { class: 'note' }, 'Counts as recorded in the selected window, most alerts first. Dup. signups = unacknowledged alerts that this company\'s signup matched an existing company.'));
    }
  });

  /* ============ attendance integrity (fraud) ============ */
  SOC.register({
    id: 'fraud', label: 'Attendance fraud', title: 'Attendance integrity', icon: 'fraud',
    async render(root, ctl) {
      const days = ctl.params.days || '7';
      const d = await api.get('/socperson/api/attendance', { days });
      const t = d.totals;
      root.textContent = '';
      root.append(SOC.seg([{ value: '1', label: '24 h' }, { value: '7', label: '7 days' }, { value: '30', label: '30 days' }], days, (v) => SOC.go('fraud', { days: v })),
        h('div', { class: 'stack' }),
        t.testing ? h('p', { class: 'note' }, fmt.n(t.testing) + ' punch' + (t.testing === 1 ? '' : 'es') + ' by your own testing (SOC_TEST_ACCOUNTS / SOC_TEST_CIDRS) left out.') : null,
        h('div', { class: 'grid kpis' }, SOC.kpi('Punches', fmt.n(t.punches), '', 'info'), SOC.kpi('Rejected', fmt.n(t.rejected), fmt.pct(t.rejected, t.punches), t.rejected ? 'high' : 'ok'),
          SOC.kpi('Mock location', fmt.n(t.mock_location), '', t.mock_location ? 'medium' : 'ok'), SOC.kpi('Flagged', fmt.n(t.flagged), fmt.pct(t.flagged, t.punches), t.flagged ? 'medium' : 'ok')),
        h('div', { class: 'grid cols-21' },
          SOC.card('By tenant', SOC.table({ empty: 'No punch evidence in this window.', rows: d.tenants,
            columns: [{ label: 'Company', key: 'company' }, { label: 'Punches', num: true, key: 'punches' }, { label: 'Rejected', num: true, key: 'rejected' },
              { label: 'Mock GPS', num: true, key: 'mock_location' }, { label: 'Flagged', num: true, key: 'flagged' }, { label: 'Liveness', num: true, key: 'liveness_issues' }] })),
          SOC.card('Why punches were flagged', d.flags.length ? SOC.bars(d.flags.map((f) => ({ label: f.flag, value: f.count }))) : SOC.empty('No flags.'))));
      if (d.errors && d.errors.length) root.appendChild(h('p', { class: 'note' }, d.errors.length + ' tenant(s) could not be read.'));
    }
  });

  /* ============ detections ============ */
  // Is the engine running, and every rule in it? "No detections" means nothing
  // only if the rules ran (utils/soc_queries.engine_status).
  const ENGINE_STATES = { ok: ['Running', 'ok'], failing: ['Rules failing', 'warn'], stalled: ['Stopped', 'bad'],
    never: ['No run recorded', 'warn'], unknown: ['Unknown', 'plain'] };
  const ago = (s) => s == null ? '' : s < 60 ? s + 's ago' : s < 3600 ? Math.floor(s / 60) + ' min ago'
    : s < 86400 ? Math.floor(s / 3600) + ' h ago' : Math.floor(s / 86400) + ' d ago';
  const ms = (n) => n >= 1000 ? (n / 1000).toFixed(1) + ' s' : fmt.n(n) + ' ms';
  const places = (list) => list.length <= 3 ? list.join(', ') : list.slice(0, 3).join(', ') + ' and ' + (list.length - 3) + ' more';
  const span = (m) => m >= 1440 && m % 1440 === 0 ? (m / 1440) + (m === 1440 ? ' day' : ' days')
    : m >= 120 && m % 60 === 0 ? (m / 60) + ' h' : m + ' min';
  function engineCard(e) {
    e = e || { state: 'unknown' };
    const [label, tone] = ENGINE_STATES[e.state] || ENGINE_STATES.unknown;
    const body = h('div', { class: 'stack' });
    body.appendChild(h('div', { class: 'row' }, SOC.chip(label, tone),
      e.last_run ? h('span', null, 'Last run ' + ago(e.age_seconds) + ', took ' + ms(e.duration_ms) + ': ' + fmt.n(e.rules_run) +
        ' rule checks in ' + fmt.n(e.scopes) + ' place' + (e.scopes === 1 ? '' : 's') + ', ' + fmt.n(e.findings) + ' finding' + (e.findings === 1 ? '' : 's') + '.') : null));
    if (e.day) {
      const missed = Math.max(0, e.day.expected_runs - e.day.runs);
      body.appendChild(h('div', { class: 'note' }, 'Last 24 h: ' + fmt.n(e.day.runs) + ' runs (every ' + e.interval_minutes + ' min' +
        (missed > 1 ? ', about ' + fmt.n(missed) + ' missed' : '') + '), ' + fmt.n(e.day.failed_runs) + ' with failures, slowest ' + ms(e.day.slowest_ms) + ', ' + fmt.n(e.day.findings) + ' findings.'));
    }
    if (e.state === 'stalled') {
      body.appendChild(SOC.callout('No run for ' + ago(e.age_seconds).replace(' ago', '') + '; it should run every ' + e.interval_minutes +
        ' minutes. Nothing is being detected: the scheduler, or the app worker running it, has stopped. Check the app service and its log for "security_detections".', 'bad'));
    } else if (e.state === 'never') {
      body.appendChild(SOC.callout('No run recorded. After a deploy the first run comes within ' + e.interval_minutes +
        ' minutes; if this stays, the scheduler is not running and nothing is being detected.', 'warn'));
    }
    if (e.failures && e.failures.length) {
      body.appendChild(SOC.callout('These rules could not run in the latest run, so the patterns they look for are not being watched. The other rules ran.', 'warn'));
      body.appendChild(SOC.table({ rows: e.failures, columns: [
        { label: 'Rule', render: (f) => h('strong', null, f.label) },
        { label: 'Where', render: (f) => places(f.scopes || []) },
        { label: 'Error', cls: 'clip', render: (f) => h('span', { class: 'mono' }, f.error || '') }] }));
    }
    return SOC.card('Detection engine', body);
  }

  SOC.register({
    id: 'detections', label: 'Detections', title: 'Detection rules',
    async render(root) {
      const [d, s] = await Promise.all([api.get('/socperson/api/detections', { hours: Math.max(SOC.hours, 24) }),
        api.get('/socperson/api/suppressions')]);
      root.textContent = '';
      const silenced = {};
      s.suppressions.forEach((x) => { if (x.status === 'active') silenced[x.rule] = (silenced[x.rule] || 0) + 1; });
      root.append(engineCard(d.engine), h('div', { class: 'stack' }),
        SOC.suppressionsCard ? SOC.suppressionsCard(s, () => SOC.reload()) : null, h('div', { class: 'stack' }),
        SOC.card('Rule catalogue', SOC.table({
        rows: d.rules,
        columns: [{ label: 'Rule', render: (r) => [h('strong', null, r.label), h('div', { class: 'note' }, r.meaning),
          silenced[r.name] ? SOC.chip('silenced for ' + silenced[r.name] + ' target' + (silenced[r.name] === 1 ? '' : 's'), 'warn') : null] }, { label: 'Level', render: (r) => SOC.level(r.level) },
          { label: 'Scope', key: 'scope' }, { label: 'Cooldown', render: (r) => span(r.cooldown_minutes) },
          { label: 'Thresholds', render: (r) => r.thresholds.length ? h('span', { class: 'mono' }, r.thresholds.join(' / ')) : null },
          { label: 'ATT&CK', render: (r) => SOC.mitre(r.mitre.map((m) => m.id)) },
          { label: 'Last fired', render: (r) => r.last_fired ? when(r.last_fired) : h('span', { class: 'muted' }, 'not in ' + d.history_days + ' days') },
          { label: 'Fired (' + d.history_days + ' d)', num: true, key: 'times_fired' },
          { label: 'Case outcomes', render: (r) => {
            const o = r.case_outcomes;
            if (!o) return h('span', { class: 'muted' }, 'no cases');
            const closed = o.confirmed + o.false_positive;
            return [h('div', null, fmt.n(o.cases) + ' case' + (o.cases === 1 ? '' : 's') + ': ' + o.confirmed + ' confirmed, ' + o.false_positive + ' false positive' + (o.open ? ', ' + o.open + ' open' : '')),
              closed ? h('div', { class: 'note' }, o.fp_rate + '% false positive') : null,
              o.needs_tuning ? SOC.chip('Tune this rule', 'warn') : null];
          } }]
      })), h('p', { class: 'note' }, 'Case outcomes count cases opened from each rule\'s alerts. Close cases as Resolved or False positive so this shows which rules are noisy; a rule is flagged for tuning once at least 3 of its cases are closed and half or more were false positives.'),
      h('div', { class: 'stack' }), SOC.card('Recent firings (' + d.hours + ' h)', SOC.table({
        empty: 'No detections fired in this window.', rows: d.events, onRow: (e) => SOC.openEvent(e.id),
        columns: [{ label: 'Time', render: (e) => when(e.created_at) }, { label: 'Rule', key: 'label' }, { label: 'Severity', render: (e) => SOC.level(e.level) }, { label: 'Detail', cls: 'clip', key: 'message' },
          { label: 'Key', render: (e) => e.identifier ? SOC.idLink(e.identifier) : null }]
      })));
    }
  });

  /* ============ audit integrity ============ */
  SOC.register({
    id: 'integrity', label: 'Audit integrity', title: 'Audit-log integrity',
    async render(root) {
      const last = await api.get('/socperson/api/integrity');
      const out = h('div', { class: 'stack' });
      const result = h('div');
      const show = (report, at, by) => {
        result.textContent = '';
        if (!report) { result.appendChild(SOC.empty('No verification on record yet.')); return; }
        const ok = report.ok === true;
        result.appendChild(h('div', { class: 'callout ' + (ok ? '' : 'bad') }, h('strong', null, ok ? 'Chain verified. ' : 'Chain problem detected. '), 'Checked ' + fmt.time(at) + (by ? ' by ' + by : '') + '.'));
        if (!ok) result.appendChild(SOC.callout('Treat this as a possible tamper. Preserve the database, compare the head with the off-box anchors in Loki, and open a case.', 'bad'));
        result.appendChild(SOC.kv(Object.keys(report).filter((k) => typeof report[k] !== 'object' || report[k] === null).map((k) => [k.replace(/_/g, ' '), String(report[k])])));
        Object.keys(report).filter((k) => Array.isArray(report[k]) && report[k].length).forEach((k) => {
          result.appendChild(SOC.card(k.replace(/_/g, ' '), SOC.pre(JSON.stringify(report[k], null, 2))));
        });
      };
      out.append(SOC.callout('Every security event is hash-chained at insert time (migrations/audit_integrity.py). Verification recomputes the chain end to end; any edited, deleted or reordered row breaks it. Anchors are shipped off-box so a database owner cannot rewrite history unnoticed.'),
        needs('analyst') ? h('button', { class: 'btn', type: 'button', id: 'runVerify', onclick: (e) => {
          const b = e.currentTarget; b.disabled = true; b.textContent = 'Verifying…';
          act(api.post('/socperson/api/integrity/verify'), 'Verification finished').then((r) => {
            show(r.report, r.at, r.by);
            // The audit write failed: this result exists only on this screen.
            if (r.stored === false) result.prepend(SOC.callout('This result could not be saved to the SOC audit log, so it will not appear after a reload. Copy it now if you need it.', 'warn'));
          }).catch(() => {}).finally(() => { b.disabled = false; b.textContent = 'Verify now'; });
        } }, 'Verify now') : null, result);
      show(last.report, last.at, last.by);
      root.textContent = ''; root.appendChild(out);
    }
  });

  /* ============ posture ============ */
  SOC.register({
    id: 'posture', label: 'Posture', title: 'Security posture',
    async render(root) {
      const [d, ch] = await Promise.all([
        api.get('/socperson/api/posture'),
        api.get('/socperson/api/alert-channels').catch(() => null)
      ]);
      const s = d.summary;
      const chCard = ch ? SOC.card('Alert channels', h('div', { class: 'stack' },
        h('div', { class: 'channel-row' },
          h('span', null, 'Webhook (' + (ch.webhook.platform || 'discord') + ')'),
          ch.webhook.configured ? SOC.chip(ch.webhook.signed ? 'configured · signed' : 'configured', 'ok') : SOC.chip('not set up', 'plain')),
        h('div', { class: 'channel-row' },
          h('span', null, 'Email alerts'),
          ch.email.configured ? SOC.chip(ch.email.recipients + ' recipient(s)', 'ok') : SOC.chip('not set up', 'plain')),
        h('p', { class: 'note' }, 'Out-of-band channels fire on ERROR/CRITICAL events. Admins can trigger a harmless test alert.')),
        needs('admin') ? h('button', { class: 'btn small', type: 'button', onclick: (e) => {
          const b = e.currentTarget; b.disabled = true; b.textContent = 'Sending…';
          act(api.post('/socperson/api/alert-channels/test'), 'Test alert sent').catch(() => {}).finally(() => { b.disabled = false; b.textContent = 'Send test alert'; });
        } }, 'Send test alert') : null) : null;
      let mcAxis = null, mcVal = null;
      const controlsBox = h('div');
      const mcCardBox = h('div');
      const renderControls = () => {
        const list = d.checks.filter((c) => !mcAxis || (c.mccumber && c.mccumber[mcAxis] === mcVal));
        controlsBox.textContent = '';
        controlsBox.appendChild(SOC.card('Controls' + (mcAxis ? ' · ' + mcVal : ''),
          list.length
            ? h('ul', { class: 'list' }, list.map((c) =>
              h('li', null,
                h('div', { class: 'row' },
                  SOC.chip(c.status, c.status === 'pass' ? 'ok' : c.status === 'fail' ? 'bad' : 'plain'),
                  h('strong', null, c.title),
                  h('span', { class: 'spacer' }),
                  c.mccumber ? h('span', { class: 'row' },
                    SOC.chip(c.mccumber.state, 'plain'),
                    SOC.chip(c.mccumber.property, 'plain'),
                    SOC.chip(c.mccumber.countermeasure, 'plain')) : null),
                h('div', null, c.detail),
                c.fix && c.status !== 'pass' ? h('div', { class: 'note' }, 'Fix: ' + c.fix) : null)))
            : SOC.empty('No controls match this McCumber Cube filter.'),
          mcAxis ? h('button', { class: 'btn ghost small', type: 'button', onclick: () => { mcAxis = null; mcVal = null; renderMcCumber(); renderControls(); } }, 'Show all') : null));
      };
      const renderMcCumber = () => {
        mcCardBox.textContent = '';
        if (!d.mccumber) return;
        const dims = [
          ['Information states', 'state', 'states', [['transmission', 'Transmission'], ['storage', 'Storage'], ['processing', 'Processing']]],
          ['Security properties (CIA)', 'property', 'properties', [['confidentiality', 'Confidentiality'], ['integrity', 'Integrity'], ['availability', 'Availability']]],
          ['Countermeasures', 'countermeasure', 'countermeasures', [['technology', 'Technology'], ['policy', 'Policy & Practice'], ['human', 'Human Factors']]]
        ];
        mcCardBox.appendChild(SOC.card('McCumber Cube security matrix', h('div', { class: 'mc-grid' }, dims.map(([title, axis, bucket, items]) =>
          h('div', { class: 'mc-col' },
            h('h4', { class: 'mc-title' }, title),
            items.map(([k, lbl]) => {
              const st = (d.mccumber[bucket] && d.mccumber[bucket][k]) || { total: 0, pass: 0, warn: 0, fail: 0 };
              const active = mcAxis === axis && mcVal === k;
              return h('button', {
                type: 'button',
                class: 'mc-cell' + (active ? ' active' : ''),
                'aria-pressed': String(active),
                onclick: () => {
                  if (active) { mcAxis = null; mcVal = null; } else { mcAxis = axis; mcVal = k; }
                  renderMcCumber(); renderControls();
                }
              },
              h('span', { class: 'mc-lbl' }, lbl),
              h('span', { class: 'row' },
                SOC.chip(st.pass + '/' + st.total + ' pass', st.fail ? 'bad' : st.warn ? 'sev-medium' : 'ok')));
            }))))));
      };
      renderMcCumber();
      renderControls();
      root.textContent = '';
      root.append(h('div', { class: 'grid kpis' }, SOC.kpi('Failing', s.fail, '', s.fail ? 'critical' : 'ok'), SOC.kpi('Needs attention', s.warn, '', s.warn ? 'medium' : 'ok'),
        SOC.kpi('Passing', s.pass, '', 'ok'), SOC.kpi('Informational', s.info, '', 'info')),
        SOC.callout('Checks read live configuration mapped across the 3D McCumber Cube (Information States × Security Properties × Countermeasures). Click any cell to filter controls.'),
        mcCardBox,
        chCard,
        controlsBox);
    }
  });

  /* ============ Loki logs (optional) ============ */
  // Registered only when LOKI_URL is set: without a Loki there is nothing to search,
  // so the tab is left out of the menu and #/logs falls back to Overview.
  if (SOC.loki) SOC.register({
    id: 'logs', label: 'Logs (Loki)', title: 'Log search', icon: 'logs', min: 'analyst',
    async render(root, ctl) {
      root.textContent = '';
      // Both log pipelines (observability/promtail, observability/alloy) label every line
      // app="hrms"; neither sets `job`, so the old default {job=~".+"} matched nothing.
      const q = h('input', { class: 'input', 'aria-label': 'LogQL query', value: ctl.params.q || '{app="hrms"} |= "security_event"' });
      const mins = select([['15', '15 min'], ['60', '1 hour'], ['360', '6 hours'], ['1440', '24 hours']], ctl.params.m || '60', { 'aria-label': 'Range' });
      const out = h('div');
      // Loki's timestamps are real instants (nanoseconds), not the database's wall clock,
      // so no SOC.skew here; shown with the date, in this browser's time zone like every other view.
      const stamp = (ns) => {
        const d = new Date(ns / 1e6), p = (n) => String(n).padStart(2, '0');
        return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate()) + ' ' + p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds());
      };
      const run = () => {
        out.textContent = ''; out.appendChild(SOC.skeleton());
        api.post('/socperson/api/loki/query', { query: q.value, minutes: Number(mins.value), limit: 300 }).then((r) => {
          out.textContent = '';
          if (!r.lines.length) { out.appendChild(SOC.empty('No log lines matched.')); return; }
          out.appendChild(h('div', { class: 'pre' }, r.lines.map((l) => stamp(l.ts) + '  ' + l.line).join('\n')));
          out.appendChild(h('p', { class: 'note' }, r.lines.length + ' lines, newest first.'));
        }).catch((e) => { out.textContent = ''; out.appendChild(SOC.callout(e.message, 'bad')); });
      };
      root.append(h('form', { class: 'filters', onsubmit: (e) => { e.preventDefault(); run(); } }, q, mins, h('button', { class: 'btn', type: 'submit' }, 'Run')),
        SOC.callout('LogQL, read-only, last 24 hours at most, 300 lines. Results appear as plain text. ' +
          'Every line is labelled app="hrms", env, level and (on security events) security_event; filter other fields with | json, ' +
          'e.g. {app="hrms"} | json | ip="203.0.113.9".'), out);
    }
  });

  /* ============ administration ============ */
  SOC.register({
    id: 'admin', label: 'Users & audit', title: 'Administration', min: 'admin',
    async render(root, ctl) {
      const tab = ctl.params.tab || 'users';
      root.textContent = '';
      root.appendChild(h('div', { class: 'tabs', role: 'tablist' }, [['users', 'SOC users'], ['audit', 'Audit trail']].map(([k, l]) =>
        h('button', { role: 'tab', 'aria-selected': String(tab === k), onclick: () => SOC.go('admin', { tab: k }) }, l))));
      if (tab === 'audit') {
        const rows = [];
        const box = h('div'), more = h('div', { class: 'row' });
        const load = async (before) => {
          const d = await api.get('/socperson/api/audit', { before });
          rows.push(...d.entries);
          box.textContent = ''; box.appendChild(SOC.table({ rows, columns: [{ label: 'Time', render: (r) => when(r.at) }, { label: 'Actor', key: 'actor' }, { label: 'Action', key: 'action' }, { label: 'Target', cls: 'clip', key: 'target' }, { label: 'Detail', cls: 'clip', key: 'detail' }, { label: 'IP', render: (r) => SOC.ipLink(r.ip) }] }));
          more.textContent = '';
          if (d.next_before) more.appendChild(h('button', { class: 'btn ghost small', type: 'button', onclick: () => load(d.next_before).catch((e) => SOC.toast(e.message, 'bad')) }, 'Older'));
        };
        root.append(SOC.callout('Append-only: the database rejects any update or delete of these rows.'), box, more);
        await load();
        return;
      }
      const d = await api.get('/socperson/api/users');
      // Who may sign in (and as which role) is SOC_LOGIN_EMAILS on the server; this
      // view shows the accounts and keeps the emergency switches.
      const tableBox = h('div');
      const call = (id, body, msg) => act(api.post('/socperson/api/users/' + id, body), msg);
      const table = (users) => {
        tableBox.textContent = '';
        tableBox.appendChild(SOC.table({ rows: users, columns: [
          { label: 'User', render: (x) => [x.username, x.email && x.email !== x.username ? h('div', { class: 'note mono' }, x.email) : null] },
          { label: 'Role', key: 'role' },
          { label: 'Access', render: (x) => !x.listed ? SOC.chip('not listed', 'plain') : !x.active ? SOC.chip('disabled', 'bad') : x.is_locked ? SOC.chip('locked', 'bad') : SOC.chip('active', 'ok') },
          { label: 'Password', render: (x) => x.has_password ? SOC.chip('set', 'ok') : SOC.chip('not set yet', 'plain') },
          { label: 'Passkeys', num: true, render: (x) => fmt.n(x.passkeys || 0) },
          { label: 'Last sign-in', render: (x) => x.last_login_at ? [fmt.time(x.last_login_at), h('div', { class: 'note mono' }, x.last_login_ip || '')] : null },
          { label: '', render: (x) => h('div', { class: 'row' },
            x.username === SOC.user ? null      // you cannot disable yourself (the server refuses it)
              : h('button', { class: 'btn ghost small', type: 'button', onclick: () => call(x.id, { action: x.active ? 'deactivate' : 'activate' }, x.active ? 'Disabled' : 'Enabled').then(refresh).catch(() => {}) }, x.active ? 'Disable' : 'Enable'),
            h('button', { class: 'btn ghost small', type: 'button', onclick: () => call(x.id, { action: 'unlock' }, 'Unlocked').then(refresh).catch(() => {}) }, 'Unlock'),
            x.has_password && x.username !== SOC.user ? h('button', { class: 'btn ghost small', type: 'button', onclick: async () => {
              if (await SOC.confirm('Reset ' + x.username + '\'s password and sign them out everywhere? They will set a new password at their next sign-in, after the emailed code.')) call(x.id, { action: 'reset_password' }, 'Password reset').then(refresh).catch(() => {});
            } }, 'Reset password') : null,
            x.passkeys ? h('button', { class: 'btn ghost small', type: 'button', onclick: async () => {
              if (await SOC.confirm('Remove all ' + x.passkeys + ' of ' + x.username + '\'s passkeys? Use this for a lost or stolen device. They sign in with the emailed code and password until they add a new one.')) call(x.id, { action: 'remove_passkeys' }, 'Passkeys removed').then(refresh).catch(() => {});
            } }, 'Remove passkeys') : null) }
        ] }));
      };
      const refresh = () => api.get('/socperson/api/users').then((n) => table(n.users));
      root.append(SOC.callout('Sign-in is an emailed one-time code followed by the person\'s password, which they set at their first sign-in, or a passkey the person added (Passkeys, under their name). ' +
        'To add or remove someone, or change a role, edit SOC_LOGIN_EMAILS on the server and restart; removing an address ends that person\'s session at once. ' +
        'Disable is the immediate switch for an account. Reset password is for a forgotten or leaked password.'), tableBox);
      table(d.users);
    }
  });
})();
