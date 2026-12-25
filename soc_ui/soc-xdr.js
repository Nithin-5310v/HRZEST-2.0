/* SOC console -- "XDR" view: Extended Detection & Response across App, Endpoint/SIEM, Network/Firewall, and Identity.
 * All untrusted strings are rendered only as text nodes via SOC.h(). */
(function () {
  'use strict';
  const { h, fmt, api } = SOC;

  const whenShort = (ts) => ts ? h('span', { class: 'when', title: fmt.full(ts) }, fmt.ago(ts)) : null;

  SOC.register({
    id: 'xdr', label: 'XDR', title: 'Extended Detection & Response', icon: 'detections',
    async render(root, ctl) {
      const draw = async (initial) => {
        const d = await api.get('/socperson/api/xdr', { hours: SOC.hours }, !initial);
        const p = d.pillars || {};
        const app = p.app || {}, ep = p.endpoint || {}, net = p.network || {}, idn = p.identity || {};
        const frag = h('div', { class: 'stack' });

        frag.appendChild(SOC.callout(
          'XDR correlates telemetry across all four defensive layers: Application & WAF detections, Endpoint / SIEM collectors, Network & Edge firewalls, and Identity / Session risk.',
        ));

        frag.appendChild(h('div', { class: 'grid kpis' },
          SOC.kpi('App & WAF', fmt.n(app.events), fmt.n(app.high) + ' high · ' + fmt.n(app.detections) + ' detections', app.high ? 'high' : 'ok', '#/events', 'detections'),
          SOC.kpi('Endpoint / SIEM', fmt.n(ep.events), fmt.n(ep.hosts) + ' hosts · ' + fmt.n(ep.collectors) + ' collectors', ep.high ? 'high' : (ep.collectors ? 'info' : 'medium'), '#/siem', 'logs'),
          SOC.kpi('Network / Firewall', fmt.n(net.decisions), fmt.n(net.blocked) + ' blocked or challenged', net.blocked ? 'medium' : 'ok', '#/firewall', 'response'),
          SOC.kpi('Identity & Containment', fmt.n((idn.risky_sessions || 0) + (idn.locked_accounts || 0)),
            fmt.n(idn.risky_sessions) + ' risky sessions · ' + fmt.n(idn.locked_accounts) + ' lockouts · ' + fmt.n(idn.active_bans) + ' bans',
            (idn.risky_sessions || idn.locked_accounts) ? 'medium' : 'ok', '#/response', 'lock')
        ));

        const corrRows = d.correlated_ips || [];
        frag.appendChild(SOC.card('Cross-layer correlated sources (2+ telemetry layers)', SOC.table({
          empty: 'No source IP appeared across multiple layers in the selected window.',
          rows: corrRows, sortable: true, onRow: (r) => SOC.go('entity', { ip: r.ip }),
          columns: [
            { label: 'Source IP', key: 'ip', render: (r) => SOC.ipLink(r.ip) },
            { label: 'Layers', sort: (r) => r.layer_count, render: (r) => h('div', { class: 'row' }, (r.layers || []).map((l) => SOC.chip(l.toUpperCase(), l === 'firewall' ? 'bad' : l === 'siem' ? 'sev-medium' : 'plain'))) },
            { label: 'App', num: true, key: 'app_events' },
            { label: 'SIEM', num: true, key: 'siem_events' },
            { label: 'Firewall', num: true, key: 'fw_hits' },
            { label: 'Total', num: true, key: 'total' },
            { label: '', sort: false, render: (r) => SOC.can('analyst')
              ? h('button', { class: 'btn danger small', type: 'button', onclick: () => SOC.drawer.open('Ban ' + r.ip, SOC.banForm(r.ip, () => SOC.reload())) }, 'Ban')
              : null }
          ]
        })));

        const hostTable = SOC.table({
          empty: 'No endpoint hosts reported via SIEM/EDR collectors in this window.',
          rows: d.hosts || [], sortable: true,
          onRow: (r) => SOC.go('siem', { hours: SOC.hours, q: r.hostname }),
          columns: [
            { label: 'Host', key: 'hostname', cls: 'mono clip' },
            { label: 'Events', num: true, key: 'events' },
            { label: 'High', num: true, key: 'high' },
            { label: 'Last seen', sort: (r) => r.last_seen || '', render: (r) => whenShort(r.last_seen) }
          ]
        });

        const procCard = (d.processes && d.processes.length)
          ? SOC.bars(d.processes.map((pr) => ({ label: pr.process, value: pr.events, href: '#/siem?hours=' + SOC.hours + '&q=' + encodeURIComponent(pr.process) })))
          : SOC.empty('No process telemetry recorded in this window.');

        frag.appendChild(h('div', { class: 'grid cols-2' },
          SOC.card('Active endpoints / hosts (EDR & syslog)', hostTable, h('a', { href: '#/siem' }, 'Open SIEM')),
          SOC.card('Top processes / services', procCard)));

        root.textContent = '';
        root.appendChild(frag);
      };
      await draw(true);
      const refresh = SOC.serial(() => draw(false));
      ctl.poll(() => { if (!SOC.drawer.isOpen()) refresh(); }, 30000);
    }
  });
})();
