/* SOC console -- rule suppressions (utils/soc_suppressions.py).
 *
 * Silence one detection rule for one address, range, account, or the exact
 * finding an alert came from, for 1, 7 or 30 days, with a reason. Offered
 * from a detection's event drawer ("Silence") and listed on Detections with
 * how many alerts each one held back. Same rule as the rest of the console:
 * recorded values and analysts' reasons are only ever rendered as text nodes. */
(function () {
  'use strict';
  const { h, fmt, api } = SOC;

  const DAYS = [['1', '1 day'], ['7', '7 days'], ['30', '30 days']];
  const KIND_LABEL = { key: 'this finding', ip: 'address', cidr: 'range', account: 'account' };
  const isAddress = (v) => /^\d{1,3}(\.\d{1,3}){3}$/.test(v || '') || ((v || '').includes(':') && /^[0-9a-f:.]+$/i.test(v));

  const select = (options, value, attrs) => {
    const s = h('select', Object.assign({ class: 'select' }, attrs || {}));
    options.forEach(([v, l]) => s.appendChild(h('option', { value: v, selected: String(v) === String(value) }, l)));
    return s;
  };
  const field = (label, control, id) => h('div', { class: 'field' }, h('label', { for: id }, label), control);
  const left = (ts) => {
    const d = (fmt.instant(ts) - Date.now()) / 1000;
    if (isNaN(d)) return '';
    if (d < 3600) return 'in ' + Math.max(1, Math.floor(d / 60)) + 'm';
    if (d < 86400) return 'in ' + Math.floor(d / 3600) + 'h';
    return 'in ' + Math.floor(d / 86400) + 'd';
  };

  /* seed: {rule, key, label, ip, identifier} from an alert, or {} to start blank.
   * `rules` is the list the API offers ([{name, label}]). */
  SOC.silenceForm = function (seed, rules, done) {
    seed = seed || {};
    if (seed.rule && !(rules || []).some((r) => r.name === seed.rule)) {
      return SOC.callout('This rule cannot be silenced. For a watchlist alert, change or remove the watch instead.', 'warn');
    }
    const rule = select((rules || []).map((r) => [r.name, r.label]), seed.rule || '', { id: 'sRule' });
    if (seed.rule) rule.disabled = true;
    // What to silence: the alert's own finding when it has one, else its address or account.
    const choices = [];
    if (seed.key) choices.push({ value: 'key', label: 'This finding', target: seed.label || seed.key });
    if (seed.ip) choices.push({ value: 'ip', label: 'Address', target: seed.ip });
    if (seed.identifier && seed.identifier !== seed.ip && !isAddress(seed.identifier)) choices.push({ value: 'account', label: 'Account', target: seed.identifier });
    choices.push({ value: 'other', label: 'Other', target: '' });
    let choice = choices[0].value;
    const other = h('input', { class: 'input mono', id: 'sTarget', maxlength: '150', placeholder: 'Address, range (CIDR) or account' });
    const otherRow = field('Address, range or account', other, 'sTarget');
    const help = h('p', { class: 'note' });
    const HELP = {
      key: 'Only this exact finding (the same address, account or record the rule keyed on). The rule still fires for anything else.',
      ip: 'This rule stays quiet for this address. Every other rule still fires for it.',
      account: 'This rule stays quiet for this account. Every other rule still fires for it.',
      other: 'An address, a range of at most /16, or an account name. Only this rule is silenced.'
    };
    const setChoice = (v) => { choice = v; otherRow.hidden = v !== 'other'; help.textContent = HELP[v]; };
    const reason = h('input', { class: 'input', id: 'sReason', maxlength: '240', required: true,
      placeholder: 'Why it is safe (e.g. "customer office, confirmed by phone")' });
    const days = select(DAYS, '7', { id: 'sDays' });
    setChoice(choice);
    return h('form', { class: 'stack', onsubmit: (e) => {
      e.preventDefault();
      const c = choices.find((x) => x.value === choice);
      const body = { rule: rule.value, reason: reason.value, days: Number(days.value) };
      if (choice === 'key') { body.key = seed.key; body.label = c.target; } else body.target = choice === 'other' ? other.value : c.target;
      api.post('/socperson/api/suppressions', body)
        .then((r) => { SOC.toast(r.message || 'Silenced', 'good'); SOC.drawer.close(); if (done) done(); })
        .catch((err) => SOC.toast(err.message, 'bad'));
    } },
      h('p', { class: 'note' }, 'For an alert you have checked and expect to keep firing (a customer office, a scheduled export, an authorised scanner). Each alert it holds back is counted on Detections.'),
      field('Rule', rule, 'sRule'),
      h('div', { class: 'field' }, h('span', { class: 'lbl' }, 'Silence it for'),
        SOC.seg(choices.map((c) => ({ value: c.value, label: c.target ? c.label + ': ' + c.target : c.label })), choice, setChoice), help),
      otherRow, field('Reason', reason, 'sReason'), field('For', days, 'sDays'),
      h('button', { class: 'btn', type: 'submit' }, 'Silence'));
  };

  // Open the form for one alert (its event, from the drawer).
  SOC.silenceAlert = function (e) {
    api.get('/socperson/api/suppressions').then((s) => {
      const rule = e.event_type.replace(/^detection\./, '');
      SOC.drawer.open('Silence: ' + e.label, SOC.silenceForm({ rule, key: e.extra && e.extra.detection_key, label: e.identifier || e.ip,
        ip: e.ip, identifier: e.identifier }, s.rules, () => SOC.openEvent(e.id)));
    }).catch((err) => SOC.toast(err.message, 'bad'));
  };

  function remove(x, done) {
    SOC.confirm('Let "' + x.rule_label + '" alert for ' + x.label + ' again?', { okText: 'Remove', danger: false }).then((ok) => {
      if (!ok) return;
      api.post(`/socperson/api/suppressions/${x.id}/remove`)
        .then((r) => { SOC.toast(r.message || 'Removed', 'good'); if (done) done(); })
        .catch((err) => SOC.toast(err.message, 'bad'));
    });
  }

  /* The Suppressions card on Detections. `s` is /api/suppressions. */
  SOC.suppressionsCard = function (s, done) {
    const analyst = SOC.can('analyst');
    const add = analyst ? h('button', { class: 'btn small', type: 'button', onclick: () => SOC.drawer.open('Silence a rule', SOC.silenceForm({}, s.rules, done)) }, 'Silence a rule') : null;
    const columns = [
      { label: 'Rule', render: (x) => h('strong', null, x.rule_label) },
      { label: 'Silenced for', render: (x) => h('span', null, h('span', { class: x.kind === 'account' ? '' : 'mono' }, x.label), h('div', { class: 'note' }, KIND_LABEL[x.kind] || x.kind)) },
      { label: 'Reason', cls: 'clip', key: 'reason' },
      { label: 'Held back', num: true, render: (x) => h('span', { title: x.last_detail || '' }, fmt.n(x.held_back), x.last_held_at ? h('div', { class: 'note' }, 'last ' + fmt.ago(x.last_held_at)) : null) },
      { label: 'Added', render: (x) => h('span', null, x.added_by, h('div', { class: 'note', title: fmt.full(x.added_at) }, fmt.ago(x.added_at))) },
      { label: 'Until', render: (x) => x.status === 'active'
        ? h('span', { title: fmt.full(x.expires_at) }, left(x.expires_at))
        : h('span', null, SOC.chip(x.status, 'plain'), h('div', { class: 'note' }, x.status === 'removed' ? 'by ' + x.removed_by : fmt.ago(x.expires_at))) }
    ];
    if (analyst) columns.push({ label: '', render: (x) => x.status === 'active' ? h('button', { class: 'btn ghost small', type: 'button', onclick: () => remove(x, done) }, 'Remove') : null });
    return SOC.card('Suppressions (' + s.active + ' active)', h('div', { class: 'stack' },
      h('p', { class: 'note' }, 'A suppression silences one rule for one address, account or finding until it expires. The rule still fires for everything else, and every other rule still fires for it.'),
      SOC.table({ empty: 'No rule is silenced.', rows: s.suppressions, columns })), add);
  };
})();
