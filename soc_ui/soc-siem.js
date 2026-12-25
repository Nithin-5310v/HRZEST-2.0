/* SOC console -- "SIEM" view (utils/siem_ingest.py, docs/SIEM.md).
 *
 * Normalized events from every SIEM collector (syslog forwards, the EDR
 * agent, file tails) in one place: totals by kind and severity, the busiest
 * rules, each collector's heartbeat -- so a quiet source reads as "not
 * reporting", never as a reassuring zero -- and a free-text hunt over the
 * message text with filter dropdowns.
 * Same rule as the rest of the console: recorded values (hostnames, account
 * names, log lines) are only ever rendered as text nodes. */
(function () {
  'use strict';
  const { h, fmt, api } = SOC;

  const KINDS = [['ssh', 'SSH'], ['auth', 'Auth'], ['windows', 'Windows'], ['firewall', 'Firewall'],
    ['vpn', 'VPN'], ['web', 'Web'], ['syslog', 'Syslog'], ['raw', 'Unparsed']];
  const CATEGORIES = [['auth_failure', 'Auth failure'], ['auth_success', 'Auth success'], ['firewall', 'Firewall'],
    ['priv', 'Privilege'], ['account', 'Account change'], ['session', 'Session'], ['web', 'Web'], ['other', 'Other']];
  const SEVERITIES = [['critical', 'Critical'], ['high', 'High'], ['medium', 'Medium'], ['low', 'Low'], ['info', 'Info']];
  const WINDOWS = [['1', '1 hour'], ['24', '24 hours'], ['168', '7 days'], ['720', '30 days']];
  const KIND_LABEL = Object.fromEntries(KINDS);
  const SEV_COLOR = { critical: '--critical', high: '--high', medium: '--medium', low: '--low', info: '--info' };
  const SEV_CLS = { critical: 'bad', high: 'high', medium: 'sev-medium', low: 'plain', info: 'ok' };
  const PAGE = 200;

  const select = (options, value, attrs) => {
    const s = h('select', Object.assign({ class: 'select' }, attrs || {}));
    options.forEach(([v, l]) => s.appendChild(h('option', { value: v, selected: String(v) === String(value) }, l)));
    return s;
  };
  const whenShort = (ts) => ts ? h('span', { class: 'when', title: fmt.full(ts) }, fmt.ago(ts)) : null;

  function eventDrawer(e) {
    let meta = null;
    try { meta = JSON.parse(e.meta || 'null'); } catch { /* stored truncated: fine */ }
    return h('div', { class: 'stack' }, SOC.kv([
      ['When', fmt.time(e.occurred_at)],
      ['Kind', KIND_LABEL[e.kind] || e.kind],
      ['Category', SOC.chip(e.category, 'plain')],
      ['Severity', SOC.chip(e.severity, SEV_CLS[e.severity] || 'plain')],
      ['Source', SOC.ipLink(e.src_ip)],
      ['Account', e.account],
      ['Host', e.hostname],
      ['Process', e.process],
      ['Rule', e.rule ? h('span', { class: 'mono' }, e.rule) : null],
      ['Line', h('span', { class: 'mono' }, e.message)],
      ['Extracted', meta ? SOC.kv(Object.keys(meta).map((k) => [k, String(meta[k])])) : null],
      ['Collector', e.collector]
    ]), (e.src_ip || e.account) && SOC.can('analyst')
      ? h('div', { class: 'row' },
        e.src_ip
          ? h('button', { class: 'btn danger', type: 'button', onclick: () => SOC.drawer.open('Ban ' + e.src_ip, SOC.banForm(e.src_ip, () => SOC.reload())) }, 'Ban this address')
          : null,
        h('a', { class: 'btn', href: '#/entity?' + (e.src_ip ? 'ip=' + encodeURIComponent(e.src_ip) : 'account=' + encodeURIComponent(e.account)) }, 'Look up'))
      : null);
  }

  function eventsTable(rows) {
    return SOC.table({
      empty: 'No collector events match these filters in the selected window.', rows, sortable: true,
      onRow: (e) => SOC.drawer.open('SIEM event', eventDrawer(e)),
      columns: [
        { label: 'When', sort: (e) => e.occurred_at || '', render: (e) => whenShort(e.occurred_at) },
        { label: 'Sev', key: 'severity', render: (e) => SOC.chip(e.severity, SEV_CLS[e.severity] || 'plain') },
        { label: 'Kind', key: 'kind', render: (e) => KIND_LABEL[e.kind] || e.kind },
        { label: 'Source', key: 'src_ip', render: (e) => SOC.ipLink(e.src_ip) },
        { label: 'Account', cls: 'clip', key: 'account' },
        { label: 'Host', cls: 'clip', key: 'hostname' },
        { label: 'Rule', cls: 'clip mono', key: 'rule' },
        { label: 'Line', cls: 'clip mono', key: 'message' }
      ]
    });
  }

  SOC.register({
    id: 'siem', label: 'SIEM', title: 'SIEM collectors', icon: 'logs',
    async render(root, ctl) {
      const p = ctl.params;
      const hours = WINDOWS.some(([v]) => v === p.hours) ? p.hours : '24';
      const kind = KINDS.some(([k]) => k === p.kind) ? p.kind : '';
      const category = CATEGORIES.some(([k]) => k === p.category) ? p.category : '';
      const severity = SEVERITIES.some(([k]) => k === p.severity) ? p.severity : '';
      const collector = typeof p.collector === 'string' ? p.collector : '';
      const q = typeof p.q === 'string' ? p.q : '';

      const draw = async (initial) => {
        // Refreshes are background requests (X-SOC-Poll): without the flag this
        // view's 30 s refresh counted as activity and the idle sign-out never came.
        const [o, ev] = await Promise.all([
          api.get('/socperson/api/siem', { hours }, !initial),
          api.get('/socperson/api/siem/events', { hours, kind, category, severity, collector, q }, !initial)
        ]);
        const frag = h('div');

        const win = select(WINDOWS, hours, { 'aria-label': 'Time window', onchange: (e2) => SOC.go('siem', Object.assign({}, p, { hours: e2.target.value })) });
        frag.appendChild(h('div', { class: 'filters' }, h('label', { class: 'note' }, 'Window '), win));

        if (!o.collectors.length) {
          frag.appendChild(SOC.callout('No collector has reported yet. Ship log lines to POST /webhooks/ingest/events (scripts/edr_agent/hrzest_edr_agent.py is a ready agent; syslog forwards and file tails work too). Until then this view shows only what is already recorded elsewhere.', 'warn'));
        } else {
          const stale = o.collectors.filter((c) => !c.last_seen || (Date.now() - new Date(c.last_seen).getTime()) > 30 * 60000);
          if (stale.length) frag.appendChild(SOC.callout(stale.map((c) => c.collector).join(', ') + ' stopped reporting. Nothing new is reaching the console from them.', 'warn'));
        }

        frag.appendChild(h('div', { class: 'grid kpis' }, [
          SOC.kpi('Events', fmt.n(o.total), 'Collector events in the selected window', o.total ? 'medium' : 'ok', '#/siem?hours=' + hours, 'logs'),
          ...KINDS.filter(([k]) => o.by_kind[k]).map(([k, l]) =>
            SOC.kpi(l, fmt.n(o.by_kind[k]), k + ' events from the collectors', k === 'raw' ? 'info' : 'medium',
              '#/siem?' + SOC.api.qs({ hours, kind: k }), 'logs')),
          ...Object.keys(o.by_severity || {}).filter((s) => o.by_severity[s] && s !== 'info').map((s) =>
            SOC.kpi(s[0].toUpperCase() + s.slice(1) + ' severity', fmt.n(o.by_severity[s]), 'Events at ' + s + ' severity',
              s === 'critical' || s === 'high' ? 'high' : 'medium', '#/siem?' + SOC.api.qs({ hours, severity: s }), 'alerts'))
        ]));

        frag.appendChild(h('div', { class: 'grid cols-21' },
          SOC.card('Busiest rules', o.top_rules.length
            ? SOC.bars(o.top_rules.map((r) => ({ label: r.rule, value: r.hits })))
            : SOC.empty('No parser rule matched in this window.')),
          SOC.card('Collectors', SOC.table({
            empty: 'Nothing has reported yet.', rows: o.collectors, sortable: true,
            onRow: (c) => SOC.go('siem', { hours, collector: c.collector }),
            columns: [
              { label: 'Collector', key: 'collector' },
              { label: 'Events (lifetime)', num: true, key: 'events_total', render: (c) => fmt.n(c.events_total) },
              { label: 'Last report', sort: (c) => c.last_seen || '', render: (c) => whenShort(c.last_seen) }
            ]
          }))));

        // A dropdown applies as soon as it changes, like the Window above.
        const applyFilters = () => SOC.go('siem', Object.assign({}, p, {
          kind: kindSel.value, category: catSel.value, severity: sevSel.value, q: qBox.value.trim()
        }));
        const kindSel = select([['', 'All kinds']].concat(KINDS), kind, { 'aria-label': 'Kind', onchange: applyFilters });
        const catSel = select([['', 'All categories']].concat(CATEGORIES), category, { 'aria-label': 'Category', onchange: applyFilters });
        const sevSel = select([['', 'All severities']].concat(SEVERITIES), severity, { 'aria-label': 'Severity', onchange: applyFilters });
        const qBox = h('input', { class: 'input', 'aria-label': 'Search lines', placeholder: 'Search line text…', value: q });
        const savedSiem = SOC.savedFilters('soc.filters.siem', () => ({
          kind: kindSel.value, category: catSel.value, severity: sevSel.value, q: qBox.value.trim()
        }), (f) => SOC.go('siem', Object.assign({}, p, f)));
        const filters = h('form', { class: 'filters', onsubmit: (e2) => { e2.preventDefault(); applyFilters(); } },
          kindSel, catSel, sevSel, qBox, h('button', { class: 'btn', type: 'submit' }, 'Hunt'));
        frag.appendChild(SOC.card('Collector events', h('div', null, savedSiem, filters, eventsTable(ev.events),
          ev.events.length >= PAGE ? h('p', { class: 'note' }, 'Showing the newest ' + PAGE + '. Narrow the filters to see older ones.') : null,
          SOC.can('analyst') && ev.events.length
            ? h('div', { class: 'row' }, h('a', { class: 'btn small', href: '/socperson/api/siem/events.csv?' + SOC.api.qs({ hours, kind, category, severity, collector, q }), download: true }, 'Export CSV'))
            : null)));

        root.textContent = ''; root.appendChild(frag);
      };
      await draw(true);
      const refresh = SOC.serial(() => draw(false));
      ctl.poll(() => { if (!SOC.drawer.isOpen()) refresh(); }, 30000);
    }
  });
})();
