/* SOC console -- your passkeys (utils/soc_passkeys.py).
 *
 * "Passkeys" under the account name opens a drawer: the passkeys that can sign
 * this account in, when each was last used, Remove, and Add a passkey. Adding
 * works only within 10 minutes of signing in (the server says so otherwise),
 * so a session left open cannot quietly enrol another device. Names are only
 * ever rendered as text nodes. */
(function () {
  'use strict';
  const { h, fmt, api } = SOC;

  const fromB64 = (s) => {
    s = s.replace(/-/g, '+').replace(/_/g, '/');
    while (s.length % 4) s += '=';
    const bin = atob(s), out = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
    return out.buffer;
  };
  const toB64 = (buf) => {
    const b = new Uint8Array(buf);
    let s = '';
    for (let i = 0; i < b.length; i++) s += String.fromCharCode(b[i]);
    return btoa(s).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  };
  const supported = () => !!(window.PublicKeyCredential && navigator.credentials && navigator.credentials.create);

  async function addPasskey(name) {
    const { options: o } = await api.post('/socperson/api/passkeys/options', {});
    o.challenge = fromB64(o.challenge);
    o.user.id = fromB64(o.user.id);
    (o.excludeCredentials || []).forEach((c) => { c.id = fromB64(c.id); });
    let cred;
    try {
      cred = await navigator.credentials.create({ publicKey: o });
    } catch (e) {
      throw new Error(e && e.name === 'InvalidStateError' ? 'This device already has a passkey for your account.'
        : e && e.name === 'NotAllowedError' ? 'The passkey request was cancelled or timed out.' : (e && e.message) || 'The passkey was not created.');
    }
    const r = cred.response;
    return api.post('/socperson/api/passkeys', { name: name, credential: {
      id: cred.id, rawId: toB64(cred.rawId), type: cred.type,
      response: { clientDataJSON: toB64(r.clientDataJSON), attestationObject: toB64(r.attestationObject),
        transports: r.getTransports ? r.getTransports() : [] }
    } });
  }

  SOC.openPasskeys = function () {
    const token = SOC.drawer.open('Passkeys', SOC.skeleton());
    api.get('/socperson/api/passkeys').then((d) => {
      if (!SOC.drawer.showing(token)) return;
      const box = h('div', { class: 'stack' });
      box.appendChild(h('p', { class: 'note' }, 'A passkey signs you in with this device’s screen lock or fingerprint instead of the emailed code and password. It works only on this console’s own address, so a look-alike page cannot capture it.'));
      box.appendChild(SOC.table({
        empty: 'No passkeys yet.', rows: d.passkeys,
        columns: [
          { label: 'Name', render: (k) => [k.name, k.synced ? [' ', SOC.chip('synced', 'plain')] : null] },
          { label: 'Added', render: (k) => h('span', { title: fmt.full(k.created_at) }, fmt.time(k.created_at)) },
          { label: 'Last used', render: (k) => k.last_used_at ? [fmt.time(k.last_used_at), h('div', { class: 'note mono' }, k.last_used_ip || '')] : 'never' },
          { label: '', render: (k) => h('button', { class: 'btn ghost small', type: 'button', onclick: async () => {
            if (!(await SOC.confirm('Remove the passkey “' + k.name + '”? It will no longer sign you in.'))) return;
            api.post(`/socperson/api/passkeys/${k.id}/remove`, {})
              .then((r) => { SOC.toast(r.message || 'Removed', 'good'); SOC.openPasskeys(); })
              .catch((err) => SOC.toast(err.message, 'bad'));
          } }, 'Remove') }
        ]
      }));
      if (!d.available) {
        box.appendChild(SOC.callout('Passkeys are not available on this server.', 'warn'));
      } else if (!supported()) {
        box.appendChild(SOC.callout('This browser cannot create passkeys.', 'warn'));
      } else {
        const name = h('input', { class: 'input', id: 'pkName', maxlength: '60', placeholder: 'e.g. Work laptop', value: '' });
        const form = h('form', { class: 'stack', onsubmit: (e) => {
          e.preventDefault();
          addPasskey(name.value).then((r) => { SOC.toast(r.message || 'Passkey added', 'good'); SOC.openPasskeys(); })
            .catch((err) => SOC.toast(err.message, 'bad'));
        } }, h('div', { class: 'field' }, h('label', { for: 'pkName' }, 'Name it (so you can tell your devices apart)'), name),
        h('button', { class: 'btn', type: 'submit', disabled: d.fresh_seconds_left <= 0 }, 'Add a passkey'));
        box.appendChild(SOC.card('Add a passkey', h('div', { class: 'stack' }, form,
          h('p', { class: 'note' }, d.fresh_seconds_left > 0
            ? 'You can add one for the next ' + Math.max(1, Math.floor(d.fresh_seconds_left / 60)) + ' min (only soon after signing in).'
            : 'A passkey can be added only within 10 minutes of signing in. Sign out, sign in again, then add it.'))));
      }
      SOC.drawer.open('Passkeys', box);
    }).catch((err) => SOC.drawer.showing(token) && SOC.drawer.open('Passkeys', SOC.callout(err.message, 'bad')));
  };

  const btn = document.getElementById('passkeysBtn');
  if (btn) btn.addEventListener('click', () => SOC.openPasskeys());
}());
