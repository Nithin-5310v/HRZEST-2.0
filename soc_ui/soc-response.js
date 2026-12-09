/* SOC console -- "Response times" view (utils/soc_response.py).
 *
 * How fast alerts and cases are acknowledged and resolved, against targets per
 * severity, who acknowledges them, and what is overdue right now. Same rule as
 * the rest of the console: recorded values are only ever rendered as text. */
(function () {
  'use strict';
  const { h, fmt, api } = SOC;

  const WINDOW_LABEL = { 7: '7 days', 30: '30 days', 90: '90 days' };
  const SHOWN = 10;               // overdue alerts listed here; Alerts has them all
  const SEV_LABEL = { critical: 'Critical', high: 'High', medium: 'Medium', low: 'Low' };
  const ALERT_CLASS_NOTE = {
    critical: 'CRITICAL events, and detections that page',
    high: 'Other ERROR events (WAF blocks, injection attempts)',
    medium: 'Detections at WARNING'
  };

  // 42 s, 12 min, 3.5 h, 2.1 d
  const dur = (s) => {
    if (s == null) return '–';
    if (s < 60) return Math.round(s) + ' s';
    if (s < 3600) return Math.round(s / 60) + ' min';
    if (s < 86400) return (s / 3600).toFixed(s < 36000 ? 1 : 0) + ' h';
    return (s / 86400).toFixed(1) + ' d';
  };
  const pct = (p) => p == null ? '–' : p + '%';
  const tone = (p) => p == null ? 'info' : p >= 90 ? 'ok' : p >= 70 ? 'medium' : 'high';
  const onTime = (p, met, late) => p == null
    ? h('span', { class: 'muted' }, 'none due yet')
    : h('span', null, SOC.chip(pct(p), p >= 90 ? 'ok' : p >= 70 ? 'warn' : 'bad'), h('div', { class: 'note' }, met + ' on time, ' + late + ' late'));

  function statsTable(rows, empty, classNote) {
    return SOC.table({
      empty, rows,
      columns: [
        { label: 'Severity', render: (r) => h('span', null, SOC.sev(r.severity), classNote ? h('div', { class: 'note' }, classNote[r.severity]) : null) },
        { label: 'Raised', num: true, render: (r) => fmt.n(r.count) },
        { label: 'Acknowledged', num: true, render: (r) => fmt.n(r.acknowledged) },
        { label: 'Median to acknowledge', render: (r) => h('span', null, dur(r.ack_median_s), r.ack_p90_s != null ? h('div', { class: 'note' }, '90% within ' + dur(r.ack_p90_s)) : null) },
        { label: 'Target', render: (r) => dur(r.ack_target_s) },
        { label: 'On time', render: (r) => onTime(r.ack_within_pct, r.ack_met, r.ack_breached) },
        { label: 'Resolved', num: true, render: (r) => fmt.n(r.resolved) },
        { label: 'Median to resolve', render: (r) => h('span', null, dur(r.resolve_median_s), r.resolve_p90_s != null ? h('div', { class: 'note' }, '90% within ' + dur(r.resolve_p90_s)) : null) },
        { label: 'Target', render: (r) => dur(r.resolve_target_s) },
        { label: 'On time', render: (r) => onTime(r.resolve_within_pct, r.resolve_met, r.resolve_breached) }
      ]
    });
  }

  const late = (r, verb) => h('span', null, h('strong', null, dur(r.late_by_s) + ' late'), h('div', { class: 'note' }, 'to ' + verb));

  SOC.register({
    id: 'responsetimes', label: 'Response times', title: 'Response times', icon: 'responsetimes',
    async render(root, ctl) {
      const d = await api.get('/socperson/api/response-times', { days: ctl.params.days || '' });
      root.textContent = '';
      const out = h('div', { class: 'stack' });
      out.appendChild(h('div', { class: 'row' },
        SOC.seg(d.windows.map((w) => ({ value: String(w), label: 'Last ' + WINDOW_LABEL[w] })), String(d.days), (v) => SOC.go('responsetimes', { days: v }))));

      const oc = d.overdue.alert_counts, overdueAlerts = oc.critical + oc.high + oc.medium, overdueCases = d.overdue.cases.length;
      if (overdueAlerts || overdueCases) {
        out.appendChild(SOC.callout('Past their target now: ' + [
          overdueAlerts ? overdueAlerts + ' alert' + (overdueAlerts === 1 ? '' : 's') + (oc.critical ? ' (' + oc.critical + ' critical)' : '') : '',
          overdueCases ? overdueCases + ' case' + (overdueCases === 1 ? '' : 's') : ''].filter(Boolean).join(' and ') +
          '. They are listed below, most urgent first.', oc.critical ? 'bad' : 'warn'));
      }

      const a = d.alerts.total, c = d.cases.total;
      const crit = d.alerts.by_severity.find((r) => r.severity === 'critical');
      out.appendChild(h('div', { class: 'grid kpis' },
        SOC.kpi('Alerts acknowledged on time', pct(a.ack_within_pct), a.ack_met + ' of ' + (a.ack_met + a.ack_breached) + ' due', tone(a.ack_within_pct)),
        SOC.kpi('Critical: median to acknowledge', crit ? dur(crit.ack_median_s) : '–', crit ? 'target ' + dur(crit.ack_target_s) : 'no critical alerts', crit && crit.ack_median_s != null && crit.ack_median_s > crit.ack_target_s ? 'high' : 'info'),
        SOC.kpi('Alerts closed on time', pct(a.resolve_within_pct), a.resolve_met + ' of ' + (a.resolve_met + a.resolve_breached) + ' due', tone(a.resolve_within_pct)),
        SOC.kpi('Cases answered on time', pct(c.ack_within_pct), c.ack_met + ' of ' + (c.ack_met + c.ack_breached) + ' due', tone(c.ack_within_pct)),
        SOC.kpi('Overdue now', fmt.n(overdueAlerts + overdueCases), overdueAlerts + ' alerts, ' + overdueCases + ' cases', overdueAlerts + overdueCases ? 'high' : 'ok')));

      // Overdue now: the most urgent few here; all of them are in Alerts.
      const alertRows = d.overdue.alerts.slice(0, SHOWN);
      const overdueTable = SOC.table({
        empty: 'No alert is past its target.', rows: alertRows, onRow: (r) => SOC.openEvent(r.id),
        columns: [
          { label: 'Raised', render: (r) => h('span', { title: fmt.full(r.created_at) }, fmt.time(r.created_at), h('div', { class: 'note' }, fmt.ago(r.created_at))) },
          { label: 'Severity', render: (r) => SOC.sev(r.severity) },
          { label: 'Alert', cls: 'clip', render: (r) => h('span', null, h('strong', null, r.label), h('div', { class: 'note' }, r.message)) },
          { label: 'Source', render: (r) => r.ip ? SOC.ipLink(r.ip) : SOC.idLink(r.identifier) },
          { label: 'Status', render: (r) => r.status === 'new' ? SOC.chip('new', 'bad') : h('span', null, SOC.chip(r.status, 'plain'), r.acknowledged_by ? h('div', { class: 'note' }, 'by ' + r.acknowledged_by) : null) },
          { label: 'Late', render: (r) => late(r, r.late_for) }
        ]
      });
      out.appendChild(SOC.card('Alerts overdue now (raised in the last ' + d.overdue_days + ' days)', h('div', { class: 'stack' }, overdueTable,
        overdueAlerts > alertRows.length ? h('p', { class: 'note' }, 'The ' + alertRows.length + ' most urgent of ' + fmt.n(overdueAlerts) + '. Triage the rest in Alerts.') : null),
      alertRows.length ? h('a', { class: 'btn ghost small', href: '#/alerts?triage=new' }, 'Triage in Alerts') : null));
      out.appendChild(SOC.card('Cases overdue now', SOC.table({
        empty: 'No open case is past its target.', rows: d.overdue.cases,
        columns: [
          { label: 'Case', cls: 'clip', render: (r) => h('a', { href: '#/cases?open=' + r.id }, '#' + r.id + ' ' + r.title) },
          { label: 'Severity', render: (r) => SOC.sev(r.severity) },
          { label: 'Status', key: 'status' },
          { label: 'Assignee', render: (r) => r.assignee || h('span', { class: 'muted' }, 'nobody') },
          { label: 'Opened', render: (r) => h('span', null, fmt.ago(r.created_at), h('div', { class: 'note' }, 'by ' + r.created_by)) },
          { label: 'Late', render: (r) => late(r, r.late_for) }
        ]
      })));

      out.appendChild(SOC.card('Alerts raised in the last ' + WINDOW_LABEL[d.days], statsTable(d.alerts.by_severity, 'No alerts in this window.', ALERT_CLASS_NOTE)));
      out.appendChild(SOC.card('Cases opened in the last ' + WINDOW_LABEL[d.days], statsTable(d.cases.by_severity, 'No cases in this window.')));
      out.appendChild(SOC.card('Who acknowledges alerts', SOC.table({
        empty: 'Nobody acknowledged an alert in this window.', rows: d.alerts.by_analyst,
        columns: [{ label: 'Analyst', key: 'analyst' }, { label: 'Acknowledged', num: true, render: (r) => fmt.n(r.acknowledged) },
          { label: 'Median to acknowledge', render: (r) => dur(r.ack_median_s) }, { label: 'Closed', num: true, render: (r) => fmt.n(r.closed) }]
      })));
      const t = d.targets;
      out.appendChild(h('p', { class: 'note' }, 'Targets: acknowledge ' + ['critical', 'high', 'medium', 'low'].map((s) => SEV_LABEL[s].toLowerCase() + ' ' + dur(t[s].ack_minutes * 60)).join(', ') +
        '; resolve ' + ['critical', 'high', 'medium', 'low'].map((s) => SEV_LABEL[s].toLowerCase() + ' ' + dur(t[s].resolve_hours * 3600)).join(', ') +
        ' (SOC_SLA_ACK_MINUTES, SOC_SLA_RESOLVE_HOURS). An alert is acknowledged when someone acknowledges or closes it; a case is answered by the first change or note a person makes. ' +
        'Items still within their target are not counted as on time or late yet. Alerts triaged before response times were recorded count their last change as both.'));
      root.appendChild(out);
    }
  });
})();
