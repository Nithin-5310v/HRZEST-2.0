/* SOC console -- "Watchlist" view (utils/soc_watchlist.py).
 *
 * Addresses, ranges and accounts an analyst wants to hear about the moment
 * they are active again: the detection engine raises an alert (or pages, if
 * the entry says so) for any activity it records for them, until the entry
 * expires. Same rule as the rest of the console: recorded values and
 * analysts' reasons are only ever rendered as text nodes. */
(function () {
  'use strict';
  const { h, fmt, api } = SOC;

  const KIND_LABEL = { ip: 'Address', cidr: 'Range', account: 'Account' };
  const STATUS_CLS = { active: 'ok', expired: 'plain', removed: 'plain' };
  const DAYS = [['1', '1 day'], ['7', '7 days'], ['30', '30 days'], ['90', '90 days']];

  const select = (options, value, attrs) => {
    const s = h('select', Object.assign({ class: 'select' }, attrs || {}));
    options.forEach(([v, l]) => s.appendChild(h('option', { value: v, selected: String(v) === String(value) }, l)));
    return s;
  };
  const field = (label, control, id, note) => h('div', { class: 'field' }, h('label', { for: id }, label), control,
    note ? h('p', { class: 'note' }, note) : null);
  // How long an active entry has left: "in 6d", "in 5h", "in 12m".
  const left = (ts) => {
    const d = (fmt.instant(ts) - Date.now()) / 1000;
    if (isNaN(d)) return '';
    if (d < 3600) return 'in ' + Math.max(1, Math.floor(d / 60)) + 'm';
    if (d < 86400) return 'in ' + Math.floor(d / 3600) + 'h';
    return 'in ' + Math.floor(d / 86400) + 'd';
  };
  const until = (ts) => ts ? h('span', { title: fmt.full(ts) }, left(ts), h('div', { class: 'note' }, fmt.time(ts).slice(0, 10))) : null;
  const target = (e) => e.kind === 'account'
    ? h('span', null, SOC.idLink(e.value), e.company ? h('div', { class: 'note' }, 'at ' + e.company) : null)
    : e.kind === 'ip' ? SOC.ipLink(e.value) : h('span', { class: 'mono' }, e.value);

  /* The add / change form. `seed` pre-fills the target (from Lookup) or a whole
   * entry (Change). Exposed so Lookup can offer "Watch". */
  SOC.watchForm = function (seed, done) {
    seed = typeof seed === 'string' ? { value: seed } : (seed || {});
    const tgt = h('input', { class: 'input mono', id: 'wTarget', maxlength: '150', required: true, value: seed.value || '',
      placeholder: '203.0.113.7, 203.0.113.0/24, or an account (email, username, employee ID)' });
    const company = h('input', { class: 'input', id: 'wCompany', maxlength: '63', value: seed.company || '',
      placeholder: 'Optional: company URL name, for an employee ID used in several companies' });
    const reason = h('input', { class: 'input', id: 'wReason', maxlength: '240', required: true, value: seed.reason || '',
      placeholder: 'Why? (shown with every alert, e.g. "source of case 42")' });
    const days = select(DAYS, '7', { id: 'wDays' });
    let level = seed.level || 'WARNING';
    const help = h('p', { class: 'note' });
    const HELP = {
      WARNING: 'Any activity shows as an alert in Alerts (at most one per entry every few minutes, counting everything since the last).',
      ERROR: 'Any activity pages on-call and opens a case, like the most serious detections. Use it for an attacker you expect back.'
    };
    const setLevel = (v) => { level = v; help.textContent = HELP[v]; };
    setLevel(level);
    const companyRow = field('Company', company, 'wCompany');
    const looksLikeAddress = (v) => /^[0-9.]+(\/\d+)?$/.test(v) || (v.includes(':') && /^[0-9a-f:.]+(\/\d+)?$/i.test(v));
    const syncCompany = () => { companyRow.hidden = looksLikeAddress(tgt.value.trim()); };
    tgt.addEventListener('input', syncCompany);
    syncCompany();
    return h('form', { class: 'stack', onsubmit: (e) => {
      e.preventDefault();
      api.post('/socperson/api/watchlist', { target: tgt.value, reason: reason.value, days: Number(days.value), level,
        company: companyRow.hidden ? '' : company.value })
        .then((r) => { SOC.toast(r.message || 'Watching', 'good'); SOC.drawer.close(); if (done) done(); })
        .catch((err) => SOC.toast(err.message, 'bad'));
    } },
      h('p', { class: 'note' }, 'The detection engine checks every few minutes for anything the platform records about it: sign-ins (failed or not), blocked requests, changes made by the account. Detections and the console\'s own use are not counted.'),
      field('Watch', tgt, 'wTarget'), companyRow, field('Reason', reason, 'wReason'), field('For', days, 'wDays'),
      h('div', { class: 'field' }, h('span', { class: 'lbl' }, 'When it is active'),
        SOC.seg([{ value: 'WARNING', label: 'Alert' }, { value: 'ERROR', label: 'Page on-call' }], level, setLevel), help),
      h('button', { class: 'btn', type: 'submit' }, seed.id ? 'Save' : 'Watch'));
  };

  function remove(e) {
    SOC.confirm('Stop watching ' + e.value + '?', { okText: 'Remove', danger: false }).then((ok) => {
      if (!ok) return;
      api.post(`/socperson/api/watchlist/${e.id}/remove`)
        .then((r) => { SOC.toast(r.message || 'Removed', 'good'); SOC.reload(); })
        .catch((err) => SOC.toast(err.message, 'bad'));
    });
  }

  SOC.register({
    id: 'watchlist', label: 'Watchlist', title: 'Watchlist', icon: 'watch',
    async render(root) {
      const d = await api.get('/socperson/api/watchlist');
      root.textContent = '';
      const analyst = SOC.can('analyst');
      const add = analyst ? h('button', { class: 'btn', type: 'button', onclick: () => SOC.drawer.open('Watch', SOC.watchForm('', () => SOC.reload())) }, 'Watch something') : null;
      root.appendChild(h('div', { class: 'row' },
        h('p', { class: 'muted' }, d.active + ' of at most ' + d.max_active + ' entries active. Any activity raises an alert, at most once per entry every ' + d.alert_minutes + ' minutes, counting everything since the last.'),
        h('span', { class: 'spacer' }), add));
      const columns = [
        { label: 'Watching', render: target },
        { label: 'Kind', render: (e) => KIND_LABEL[e.kind] || e.kind },
        { label: 'When active', render: (e) => SOC.chip(e.level === 'ERROR' ? 'pages' : 'alert', e.level === 'ERROR' ? 'sev-high' : 'sev-medium') },
        { label: 'Reason', cls: 'clip', key: 'reason' },
        { label: 'Alerts', num: true, render: (e) => fmt.n(e.alerts) },
        { label: 'Last alert', render: (e) => e.last_alert
          ? h('a', { href: '#/events' + api.qs({ event_type: 'detection.watchlist_hit', q: 'watchlist (#' + e.id + ')' }), title: fmt.full(e.last_alert) }, fmt.ago(e.last_alert))
          : null },
        { label: 'Added', render: (e) => h('span', null, e.added_by, h('div', { class: 'note', title: fmt.full(e.added_at) }, fmt.ago(e.added_at))) },
        { label: 'Until', render: (e) => e.status === 'active' ? until(e.expires_at)
          : h('span', null, SOC.chip(e.status, STATUS_CLS[e.status]), h('div', { class: 'note' }, e.status === 'removed' ? 'by ' + e.removed_by + ', ' + fmt.ago(e.removed_at) : fmt.ago(e.expires_at))) }
      ];
      if (analyst) {
        columns.push({ label: '', render: (e) => h('div', { class: 'row' },
          h('button', { class: 'btn ghost small', type: 'button', onclick: () => SOC.drawer.open((e.status === 'active' ? 'Change: ' : 'Watch again: ') + e.value, SOC.watchForm(e, () => SOC.reload())) }, e.status === 'active' ? 'Change' : 'Watch again'),
          e.status === 'active' ? h('button', { class: 'btn ghost small', type: 'button', onclick: () => remove(e) }, 'Remove') : null) });
      }
      root.appendChild(SOC.table({
        empty: 'Nothing is being watched. Add the source of an incident, or an account that was taken over, to hear about it the moment it is active again.',
        rows: d.entries, columns
      }));
    }
  });
})();
