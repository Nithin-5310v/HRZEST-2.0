/* Linking an authenticator app: Settings -> Email, Settings -> Payouts and
   the "set up two-step sign-in" page (templates/admin_mfa_required.html).

   The server shows the QR code only after a code it emails to the account's
   own address is entered (blueprints/admin_views/email_settings.py,
   api_email_2fa_setup), so holding someone's session isn't enough to link an
   authenticator to their account. Each page has a small block for that
   code. Its parts are marked data-totp-email="...":
     before   shown until a code is sent; holds the "send" button
     after    shown once it is; holds "code", "submit" and "resend"
     sent-to  where the (masked) address goes -- in either part
     err      messages

   hzTotpSetup(url, block, show, opts) asks the server and calls show(d)
   once there is something to show: already linked ({already_enabled: true})
   or the QR code ({qr_code, secret}). opts.send emails the code straight
   away -- for pages the person opened in order to link one; Settings loads
   the Email tab on every visit, so there it waits for the button. */
(function () {
  'use strict';

  function part(block, name) {
    return block.querySelector('[data-totp-email="' + name + '"]');
  }

  function say(block, msg) {
    var err = part(block, 'err');
    err.textContent = msg || '';
    err.hidden = !msg;
  }

  function post(block, body) {
    return fetch(block.hzTotpUrl, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'Accept': 'application/json' },
      body: JSON.stringify(body),
    }).then(function (r) { return r.json(); });
  }

  function finish(block, d) {
    block.hidden = true;
    say(block, '');
    part(block, 'code').value = '';
    block.hzTotpShow(d);
  }

  function send(block, again) {
    say(block, '');
    post(block, { send: true })
      .then(function (d) {
        if (!d.ok) { say(block, d.msg || 'We couldn\'t email you a code. Try again later.'); return; }
        if (!d.email_code_required) { finish(block, d); return; }
        part(block, 'before').hidden = true;
        part(block, 'after').hidden = false;
        if (again) {
          say(block, d.sent ? 'We sent a new code.'
                            : 'A code was sent less than a minute ago. Check your inbox, or try again in a minute.');
        }
        part(block, 'code').focus();
      })
      .catch(function () { say(block, 'Network error.'); });
  }

  function check(block) {
    say(block, '');
    post(block, { email_code: part(block, 'code').value.trim() })
      .then(function (d) {
        if (!d.ok) { say(block, d.msg || 'That code isn\'t right.'); return; }
        finish(block, d);
      })
      .catch(function () { say(block, 'Network error.'); });
  }

  window.hzTotpSetup = function (url, block, show, opts) {
    block.hzTotpUrl = url;
    block.hzTotpShow = show;
    if (!block.hzTotpBound) {
      block.hzTotpBound = true;
      part(block, 'send').addEventListener('click', function () { send(block, false); });
      part(block, 'submit').addEventListener('click', function () { check(block); });
      part(block, 'code').addEventListener('keydown', function (e) {
        if (e.key === 'Enter') { e.preventDefault(); check(block); }
      });
      part(block, 'resend').addEventListener('click', function (e) {
        e.preventDefault();
        send(block, true);
      });
    }
    fetch(url, { headers: { 'Accept': 'application/json' } })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (d.ok && !d.email_code_required) { finish(block, d); return; }
        block.hidden = false;
        if (!d.ok) { say(block, d.msg || 'Something went wrong. Try again.'); return; }
        var names = block.querySelectorAll('[data-totp-email="sent-to"]');
        for (var i = 0; i < names.length; i++) names[i].textContent = d.sent_to || 'your email address';
        if (opts && opts.send) {
          send(block, false);
        } else {
          part(block, 'before').hidden = false;
          part(block, 'after').hidden = true;
        }
      })
      .catch(function () { block.hidden = false; say(block, 'Network error.'); });
  };
})();
