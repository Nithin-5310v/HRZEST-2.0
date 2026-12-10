/* SOC console -- CERT-In 6-hour reporting on a case (utils/soc_certin.py).
 *
 * The CERT-In Directions of 28 April 2022 require the incidents in their
 * Annexure I to be reported within 6 hours of noticing them. A case marked
 * reportable shows the time left in its drawer, on Cases and in the header;
 * an analyst records when and how it was reported and exports the details to
 * send. A personal-data flag carries the DPDP note: that deadline is not
 * verified here, so the console does not count down to it.
 *
 * Times go to the server as "seconds ago" from this browser's clock, the same
 * clock every timestamp is shown on (SOC.fmt.instant). Case text is only ever
 * rendered as text nodes. */
(function () {
  'use strict';
  const { h, fmt, api } = SOC;
  const HOUR = 3600;

  const pad = (n) => (n < 10 ? '0' : '') + n;
  const localInput = (ms) => {
    const d = new Date(ms);
    return d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate()) + 'T' + pad(d.getHours()) + ':' + pad(d.getMinutes());
  };
  // A datetime-local input -> seconds before now (a minute ahead counts as now).
  const secondsAgo = (input) => {
    const t = new Date(input.value).getTime();
    if (isNaN(t)) return null;
    const s = Math.round((Date.now() - t) / 1000);
    return s < 0 && s > -120 ? 0 : s;
  };
  const timeInput = (id, ms, maxBackDays) => h('input', { class: 'input', type: 'datetime-local', id: id, required: true,
    value: localInput(ms), max: localInput(Date.now() + 60000), min: localInput(Date.now() - maxBackDays * 86400000) });
  const dur = (s) => {
    let m = Math.floor(Math.abs(s) / 60);
    if (m < 60) return m + ' min';
    let hrs = Math.floor(m / 60); m %= 60;
    if (hrs < 48) return hrs + ' h' + (m ? ' ' + m + ' min' : '');
    const d = Math.floor(hrs / 24); hrs %= 24;
    return d + ' d' + (hrs ? ' ' + hrs + ' h' : '');
  };
  const select = (options, value, attrs) => {
    const s = h('select', Object.assign({ class: 'select' }, attrs || {}));
    options.forEach(([v, l]) => s.appendChild(h('option', { value: v, selected: String(v) === String(value) }, l)));
    return s;
  };
  const field = (label, control, id) => h('div', { class: 'field' }, h('label', { for: id }, label), control);
  const post = (url, body, ok, done) => api.post(url, body)
    .then((r) => { SOC.toast(r.message || ok, 'good'); SOC.refreshPulse(); done(); })
    .catch((err) => SOC.toast(err.message, 'bad'));

  // Where the clock stands now, from the browser's clock.
  function standing(cert) {
    if (cert.reported_at) {
      return cert.state === 'on_time'
        ? { text: 'Reported to CERT-In ' + dur(cert.taken_s) + ' after noticing: within the 6 hours', tone: 'good' }
        : { text: 'Reported to CERT-In ' + dur(cert.taken_s) + ' after noticing: ' + dur(cert.taken_s - 6 * HOUR) + ' past the 6 hours', tone: 'warn' };
    }
    const left = (fmt.instant(cert.due_at) - Date.now()) / 1000;
    if (isNaN(left)) return { text: 'Report to CERT-In due', tone: 'warn' };
    return left > 0
      ? { text: 'Report to CERT-In due in ' + dur(left), tone: left < HOUR ? 'bad' : 'warn' }
      : { text: 'Report to CERT-In overdue by ' + dur(left), tone: 'bad' };
  }
  // A line that keeps counting while it is on screen.
  function clockLine(cert) {
    const el = h('div', { class: 'certin-clock', role: 'status' });
    const update = () => { const s = standing(cert); el.textContent = s.text; el.className = 'certin-clock ' + s.tone; };
    update();
    if (!cert.reported_at) {
      const timer = setInterval(() => { if (!el.isConnected) { clearInterval(timer); return; } update(); }, 30000);
    }
    return el;
  }

  // For the Cases list: one chip, or nothing for a case that is not reportable.
  SOC.certinChip = function (c) {
    const cert = c && c.certin;
    if (!cert) return null;
    if (cert.reported_at) return SOC.chip(cert.state === 'on_time' ? 'CERT-In reported' : 'CERT-In reported late', cert.state === 'on_time' ? 'ok' : 'warn');
    const left = (fmt.instant(cert.due_at) - Date.now()) / 1000;
    return left > 0 ? SOC.chip('CERT-In due ' + dur(left), left < HOUR ? 'bad' : 'warn') : SOC.chip('CERT-In overdue', 'bad');
  };

  function markForm(id, cert, meta, c, done) {
    const type = select([['', 'Choose the incident type…']].concat(meta.types.map((t) => [t.no, t.code + '. ' + t.label])),
      cert ? cert.type : '', { id: 'ctType', required: true });
    const noticed = timeInput('ctNoticed', cert ? fmt.instant(cert.noticed_at) : Date.now(), meta.max_back_days);
    const personal = h('input', { type: 'checkbox', id: 'ctPersonal', checked: c.personal_data });
    return h('form', { class: 'stack', onsubmit: (e) => {
      e.preventDefault();
      const ago = secondsAgo(noticed);
      if (ago == null || ago < 0) { SOC.toast('Say when it was noticed: now or earlier.', 'bad'); return; }
      post(`/socperson/api/cases/${id}/certin`, { type: Number(type.value), noticed_ago_s: ago, personal_data: personal.checked },
        'Saved', done);
    } },
      field('Incident type (CERT-In Directions, Annexure I)', type, 'ctType'),
      field('Noticed at (the 6 hours run from here)', noticed, 'ctNoticed'),
      h('label', { class: 'check', for: 'ctPersonal' }, personal, h('span', null, 'Personal data is involved',
        h('span', { class: 'note' }, ' ' + meta.dpdp_note))),
      h('button', { class: 'btn', type: 'submit' }, cert ? 'Save' : 'Start the 6-hour clock'));
  }

  function reportForm(id, cert, meta, done) {
    const when = timeInput('crWhen', cert.reported_at ? fmt.instant(cert.reported_at) : Date.now(), meta.max_back_days);
    const LABEL = { email: 'Email', phone: 'Phone', fax: 'Fax', other: 'Another way' };
    const channel = select(meta.channels.map((ch) => [ch, LABEL[ch] || ch]), cert.channel || 'email', { id: 'crChannel' });
    const ref = h('input', { class: 'input', id: 'crRef', maxlength: '120', value: cert.reference || '',
      placeholder: 'CERT-In acknowledgement or ticket number, if any' });
    return h('form', { class: 'stack', onsubmit: (e) => {
      e.preventDefault();
      const ago = secondsAgo(when);
      if (ago == null || ago < 0) { SOC.toast('Say when it was reported: now or earlier.', 'bad'); return; }
      post(`/socperson/api/cases/${id}/certin/reported`, { reported_ago_s: ago, channel: channel.value, reference: ref.value },
        'Recorded', done);
    } },
      field('Reported at', when, 'crWhen'), field('How', channel, 'crChannel'), field('Reference', ref, 'crRef'),
      h('button', { class: 'btn', type: 'submit' }, cert.reported_at ? 'Save the correction' : 'Record as reported'));
  }

  function clearForm(id, done) {
    const reason = h('input', { class: 'input', id: 'ccReason', maxlength: '500', required: true,
      placeholder: 'Why it is not reportable (e.g. "no Annexure I incident: blocked scan")' });
    return h('form', { class: 'stack', onsubmit: (e) => {
      e.preventDefault();
      post(`/socperson/api/cases/${id}/certin/clear`, { reason: reason.value }, 'Saved', done);
    } }, field('Reason', reason, 'ccReason'), h('button', { class: 'btn ghost', type: 'submit' }, 'Not reportable'));
  }

  function exportReport(id, how) {
    api.get(`/socperson/api/cases/${id}/certin/report`)
      .then((r) => { if (how === 'copy') SOC.copy(r.text); else SOC.download(r.filename, r.text, 'text/plain'); })
      .catch((err) => SOC.toast(err.message, 'bad'));
  }

  /* The CERT-In card of a case drawer. `c` is the case (with c.certin), `meta`
   * what the API offers (types, contact, form), `done` reopens the drawer. */
  SOC.certinCard = function (c, meta, done) {
    const cert = c.certin, id = c.id, editable = SOC.can('analyst');
    const panel = h('div', { class: 'stack' });
    const show = (form) => { panel.textContent = ''; panel.appendChild(form); };
    const body = h('div', { class: 'stack' });
    if (!cert) {
      body.appendChild(h('p', { class: 'note' }, 'Not marked reportable. Incidents in Annexure I of CERT-In’s Directions (unauthorised access, data breach or leak, ransomware, DoS, defacement and more) must be reported within ' + meta.deadline_hours + ' hours of noticing them.'));
      if (c.personal_data) body.appendChild(SOC.callout('Personal data is involved. ' + meta.dpdp_note, 'warn'));
      if (editable) {
        body.appendChild(h('div', { class: 'row' },
          h('button', { class: 'btn small', type: 'button', onclick: () => show(markForm(id, null, meta, c, done)) }, 'Mark reportable to CERT-In…')));
        body.appendChild(panel);
      }
      return SOC.card('CERT-In report', body);
    }
    body.appendChild(clockLine(cert));
    body.appendChild(SOC.kv([
      ['Incident type', cert.code + '. ' + cert.label],
      ['Noticed', h('span', { title: fmt.full(cert.noticed_at) }, fmt.time(cert.noticed_at))],
      ['Due by', h('span', { title: fmt.full(cert.due_at) }, fmt.time(cert.due_at))],
      ['Reported', cert.reported_at ? fmt.time(cert.reported_at) + ' by ' + cert.channel + (cert.reference ? ' (ref ' + cert.reference + ')' : '') + ' · recorded by ' + cert.reported_by : 'not yet'],
      ['Personal data', cert.personal_data ? 'yes' : 'not marked']]));
    if (cert.personal_data) body.appendChild(SOC.callout(meta.dpdp_note, 'warn'));
    if (!cert.reported_at) {
      body.appendChild(h('p', { class: 'note' }, 'Report to ',
        h('a', { href: 'mailto:' + meta.contact.email }, meta.contact.email), ', phone ' + meta.contact.phone + ' or fax ' + meta.contact.fax +
        ', using ', h('a', { href: meta.form_url, target: '_blank', rel: 'noopener noreferrer' }, 'CERT-In’s incident reporting form'),
        '. Send what is known now; the rest can follow.'));
    }
    if (editable) {
      body.appendChild(h('div', { class: 'row' },
        h('button', { class: 'btn ghost small', type: 'button', onclick: () => exportReport(id, 'copy') }, 'Copy report details'),
        h('button', { class: 'btn ghost small', type: 'button', onclick: () => exportReport(id, 'download') }, 'Download .txt'),
        h('button', { class: cert.reported_at ? 'btn ghost small' : 'btn small', type: 'button', onclick: () => show(reportForm(id, cert, meta, done)) },
          cert.reported_at ? 'Correct the report record…' : 'Record as reported…'),
        h('button', { class: 'btn ghost small', type: 'button', onclick: () => show(markForm(id, cert, meta, c, done)) }, 'Change details…'),
        cert.reported_at ? null : h('button', { class: 'btn ghost small', type: 'button', onclick: () => show(clearForm(id, done)) }, 'Not reportable…')));
      body.appendChild(panel);
    }
    return SOC.card('CERT-In report', body);
  };
}());
