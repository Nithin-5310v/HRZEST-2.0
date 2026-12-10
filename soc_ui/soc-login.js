/* SOC sign-in page: "Sign in with a passkey" (utils/soc_passkeys.py).
 *
 * The only script on the sign-in page, and optional: the button appears only
 * where the browser supports passkeys, and the email form works without it.
 * Any passkey of this site may answer; the server finds the account it
 * belongs to and applies every check a sign-in has. */
(function () {
  'use strict';
  var box = document.getElementById('pkBox'), btn = document.getElementById('pkBtn'), err = document.getElementById('pkError');
  if (!box || !btn || !window.PublicKeyCredential || !navigator.credentials || !window.fetch) return;
  var tokenField = document.querySelector('input[name="_csrf_token"]');
  var token = tokenField ? tokenField.value : '';

  function fromB64(s) {
    s = s.replace(/-/g, '+').replace(/_/g, '/');
    while (s.length % 4) s += '=';
    var bin = atob(s), out = new Uint8Array(bin.length);
    for (var i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
    return out.buffer;
  }
  function toB64(buf) {
    var b = new Uint8Array(buf), s = '';
    for (var i = 0; i < b.length; i++) s += String.fromCharCode(b[i]);
    return btoa(s).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  }
  function post(url, body) {
    return fetch(url, {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': token },
      body: JSON.stringify(body || {})
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (d) {
        if (!r.ok || d.ok === false) throw new Error(d.msg || 'Passkey sign-in failed. Try again, or use your email.');
        return d;
      });
    });
  }
  function show(msg) { err.textContent = msg || ''; err.hidden = !msg; }

  box.hidden = false;
  btn.addEventListener('click', function () {
    show('');
    btn.disabled = true;
    post('/socperson/login/passkey/options').then(function (d) {
      var o = d.options;
      o.challenge = fromB64(o.challenge);
      (o.allowCredentials || []).forEach(function (c) { c.id = fromB64(c.id); });
      return navigator.credentials.get({ publicKey: o });
    }).then(function (cred) {
      if (!cred) throw new Error('No passkey was chosen.');
      var r = cred.response;
      return post('/socperson/login/passkey', { credential: {
        id: cred.id, rawId: toB64(cred.rawId), type: cred.type,
        response: { clientDataJSON: toB64(r.clientDataJSON), authenticatorData: toB64(r.authenticatorData),
          signature: toB64(r.signature), userHandle: r.userHandle ? toB64(r.userHandle) : null }
      } });
    }).then(function (d) {
      location.assign(d.redirect || '/socperson');
    }).catch(function (e) {
      btn.disabled = false;
      show(e && e.name === 'NotAllowedError' ? 'The passkey request was cancelled or timed out.'
        : (e && e.message) || 'Passkey sign-in failed. Try again, or use your email.');
    });
  });
}());
