/* SOC console -- "Cyber tools" workbench: offline analyst utilities.
 * IOC extractor & defanger, JWT claims inspector, Base64/URL/Hex decoder + SHA-256 hasher, and CIDR calculator.
 * All processing stays inside the browser; untrusted text is rendered only via textContent / SOC.h(). */
(function () {
  'use strict';
  const { h, fmt } = SOC;

  function extractIocs(text) {
    const uniq = (arr) => Array.from(new Set(arr));
    const refanged = String(text || '')
      .replace(/hxxps?:\/\//gi, (m) => m.toLowerCase().startsWith('hxxps') ? 'https://' : 'http://')
      .replace(/\[\.\]/g, '.')
      .replace(/\[:\]/g, ':');
    const ipv4 = uniq((refanged.match(/\b(?:(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\.){3}(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\b/g) || []));
    const urls = uniq((refanged.match(/\bhttps?:\/\/[^\s"'<>]+/gi) || []));
    const emails = uniq((refanged.match(/\b[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}\b/g) || []));
    const sha256 = uniq((refanged.match(/\b[a-fA-F0-9]{64}\b/g) || []));
    const md5 = uniq((refanged.match(/\b[a-fA-F0-9]{32}\b/g) || []));
    const cves = uniq((refanged.match(/\bCVE-\d{4}-\d{4,7}\b/gi) || []).map((c) => c.toUpperCase()));
    return { ipv4, urls, emails, sha256, md5, cves };
  }

  function defang(s) {
    return String(s).replace(/^https?:\/\//i, (m) => m.toLowerCase() === 'https://' ? 'hxxps://' : 'hxxp://').replace(/\./g, '[.]');
  }

  function renderIocTool(box) {
    const ta = h('textarea', { class: 'textarea', rows: '6', placeholder: 'Paste raw log lines, email headers, phishing text, or alert payloads…' });
    const out = h('div', { class: 'stack' });
    const run = () => {
      const res = extractIocs(ta.value);
      out.textContent = '';
      const total = res.ipv4.length + res.urls.length + res.emails.length + res.sha256.length + res.md5.length + res.cves.length;
      if (!total) { out.appendChild(SOC.empty('No IOCs detected yet. Paste text above and click Extract.')); return; }
      const section = (title, items, kind) => {
        if (!items.length) return null;
        return SOC.card(title + ' (' + items.length + ')', h('ul', { class: 'list' }, items.map((val) => {
          const row = h('div', { class: 'row' },
            kind === 'ip' ? SOC.ipLink(val) : kind === 'email' ? SOC.idLink(val) : h('span', { class: 'mono wrap' }, val),
            h('span', { class: 'spacer' }),
            h('button', { type: 'button', class: 'btn ghost small', onclick: () => SOC.copy(val) }, 'Copy'),
            (kind === 'url' || kind === 'ip' || kind === 'email')
              ? h('button', { type: 'button', class: 'btn ghost small', onclick: () => SOC.copy(defang(val)) }, 'Copy defanged')
              : null,
            (kind === 'ip' && SOC.can('analyst'))
              ? h('button', { type: 'button', class: 'btn danger small', onclick: () => SOC.drawer.open('Ban ' + val, SOC.banForm(val)) }, 'Ban')
              : null
          );
          return h('li', null, row);
        })));
      };
      out.append(
        section('IPv4 addresses', res.ipv4, 'ip'),
        section('URLs', res.urls, 'url'),
        section('Email addresses', res.emails, 'email'),
        section('SHA-256 hashes', res.sha256, 'hash'),
        section('MD5 hashes', res.md5, 'hash'),
        section('CVEs', res.cves, 'cve')
      );
    };
    box.append(
      SOC.callout('Extracts IPv4s, URLs, emails, hashes, and CVEs locally in your browser with one-click defanging and SOC Lookup/Ban pivots.'),
      ta,
      h('div', { class: 'row' },
        h('button', { type: 'button', class: 'btn', onclick: run }, 'Extract IOCs'),
        h('button', { type: 'button', class: 'btn ghost', onclick: () => { ta.value = ''; out.textContent = ''; } }, 'Clear')),
      out
    );
  }

  function decodeB64Url(str) {
    const b64 = str.replace(/-/g, '+').replace(/_/g, '/');
    const pad = b64 + '==='.slice((b64.length + 3) % 4);
    const bin = atob(pad);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    return new TextDecoder().decode(bytes);
  }

  function renderJwtTool(box) {
    const inp = h('textarea', { class: 'textarea', rows: '4', placeholder: 'Paste a JWT (eyJ...) to inspect header and claims offline…' });
    const out = h('div', { class: 'stack' });
    const inspect = () => {
      out.textContent = '';
      const raw = inp.value.trim();
      const parts = raw.split('.');
      if (parts.length < 2) { out.appendChild(SOC.callout('Not a valid JWT (expected header.payload.signature).', 'bad')); return; }
      try {
        const hdr = JSON.parse(decodeB64Url(parts[0]));
        const pay = JSON.parse(decodeB64Url(parts[1]));
        const kv = [];
        if (hdr.alg) kv.push(['Algorithm', hdr.alg]);
        if (pay.sub) kv.push(['Subject (sub)', String(pay.sub)]);
        if (pay.iss) kv.push(['Issuer (iss)', String(pay.iss)]);
        if (pay.iat) kv.push(['Issued at (iat)', new Date(pay.iat * 1000).toISOString()]);
        if (pay.exp) {
          const expMs = pay.exp * 1000;
          const expired = expMs < Date.now();
          kv.push(['Expires (exp)', [new Date(expMs).toISOString() + ' ', SOC.chip(expired ? 'expired' : 'valid', expired ? 'bad' : 'ok')]]);
        }
        out.append(
          kv.length ? SOC.card('Summary', SOC.kv(kv)) : null,
          h('div', { class: 'grid cols-2' },
            SOC.card('Header', SOC.pre(JSON.stringify(hdr, null, 2))),
            SOC.card('Payload', SOC.pre(JSON.stringify(pay, null, 2))))
        );
      } catch (e) {
        out.appendChild(SOC.callout('Could not decode JWT: ' + e.message, 'bad'));
      }
    };
    box.append(
      SOC.callout('Decodes JWT headers and claims locally in your browser without verifying signatures or sending tokens over the network.'),
      inp,
      h('div', { class: 'row' }, h('button', { type: 'button', class: 'btn', onclick: inspect }, 'Inspect JWT')),
      out
    );
  }

  function renderCodecTool(box) {
    const inp = h('textarea', { class: 'textarea', rows: '4', placeholder: 'Enter text, Base64, URL-encoded payload, or hex string…' });
    const out = h('div', { class: 'stack' });
    const show = (label, val) => {
      out.textContent = '';
      out.appendChild(SOC.card(label, h('div', { class: 'stack' }, SOC.pre(val),
        h('div', { class: 'row' }, h('button', { type: 'button', class: 'btn ghost small', onclick: () => SOC.copy(val) }, 'Copy')))));
    };
    const hash = async (alg) => {
      if (!window.crypto || !window.crypto.subtle) { SOC.toast('Web Crypto unavailable', 'bad'); return; }
      const buf = await window.crypto.subtle.digest(alg, new TextEncoder().encode(inp.value));
      const hex = Array.from(new Uint8Array(buf)).map((b) => b.toString(16).padStart(2, '0')).join('');
      show(alg + ' digest', hex);
    };
    box.append(
      inp,
      h('div', { class: 'row' },
        h('button', { type: 'button', class: 'btn small', onclick: () => { try { show('Base64 decoded', decodeB64Url(inp.value.trim())); } catch (e) { SOC.toast('Invalid Base64', 'bad'); } } }, 'Base64 decode'),
        h('button', { type: 'button', class: 'btn ghost small', onclick: () => show('Base64 encoded', btoa(unescape(encodeURIComponent(inp.value)))) }, 'Base64 encode'),
        h('button', { type: 'button', class: 'btn small', onclick: () => { try { show('URL decoded', decodeURIComponent(inp.value)); } catch (e) { SOC.toast('Invalid URL encoding', 'bad'); } } }, 'URL decode'),
        h('button', { type: 'button', class: 'btn ghost small', onclick: () => {
          const clean = inp.value.replace(/[^0-9a-f]/gi, '');
          if (!clean || clean.length % 2) { SOC.toast('Invalid hex string', 'bad'); return; }
          let s = '';
          for (let i = 0; i < clean.length; i += 2) s += String.fromCharCode(parseInt(clean.slice(i, i + 2), 16));
          show('Hex decoded', s);
        } }, 'Hex decode'),
        h('button', { type: 'button', class: 'btn ghost small', onclick: () => hash('SHA-256') }, 'SHA-256'),
        h('button', { type: 'button', class: 'btn ghost small', onclick: () => hash('SHA-1') }, 'SHA-1')),
      out
    );
  }

  function ipToInt(ip) {
    const p = ip.trim().split('.');
    if (p.length !== 4) return null;
    let n = 0;
    for (let i = 0; i < 4; i++) {
      if (!/^\d+$/.test(p[i])) return null;
      const v = Number(p[i]);
      if (v < 0 || v > 255) return null;
      n = ((n << 8) | v) >>> 0;
    }
    return n;
  }
  function intToIp(n) { return [(n >>> 24) & 255, (n >>> 16) & 255, (n >>> 8) & 255, n & 255].join('.'); }

  function renderCidrTool(box) {
    const cidrInp = h('input', { class: 'input', placeholder: 'CIDR (e.g. 192.168.1.0/24)', value: '' });
    const testInp = h('input', { class: 'input', placeholder: 'Optional IP to test' });
    const out = h('div', { class: 'stack' });
    const calc = () => {
      out.textContent = '';
      if (!cidrInp.value.trim()) {
        out.appendChild(SOC.empty('Enter an IPv4 CIDR block above to calculate subnet details.'));
        return;
      }
      const parts = cidrInp.value.trim().split('/');
      const ipInt = ipToInt(parts[0] || '');
      const prefix = parts.length === 2 && /^\d+$/.test(parts[1]) ? Number(parts[1]) : -1;
      if (ipInt == null || prefix < 0 || prefix > 32) {
        out.appendChild(SOC.callout('Enter a valid IPv4 CIDR (0–32).', 'bad'));
        return;
      }
      const mask = prefix === 0 ? 0 : (0xffffffff << (32 - prefix)) >>> 0;
      const net = (ipInt & mask) >>> 0;
      const bcast = (net | (~mask >>> 0)) >>> 0;
      const total = Math.pow(2, 32 - prefix);
      const kv = [
        ['Network', intToIp(net) + '/' + prefix],
        ['Netmask', intToIp(mask)],
        ['Broadcast', intToIp(bcast)],
        ['Range', prefix >= 31 ? intToIp(net) + ' – ' + intToIp(bcast) : intToIp(net + 1) + ' – ' + intToIp(bcast - 1)],
        ['Total addresses', fmt.n(total)]
      ];
      const testIp = testInp.value.trim();
      if (testIp) {
        const ti = ipToInt(testIp);
        if (ti == null) kv.push(['IP check', SOC.chip('invalid IPv4', 'bad')]);
        else {
          const inside = ((ti & mask) >>> 0) === net;
          kv.push(['Contains ' + testIp + '?', inside ? SOC.chip('yes — inside CIDR', 'ok') : SOC.chip('no — outside CIDR', 'plain')]);
        }
      }
      out.appendChild(SOC.card('Subnet details', SOC.kv(kv)));
    };
    box.append(
      h('form', { class: 'filters', onsubmit: (e) => { e.preventDefault(); calc(); } }, cidrInp, testInp, h('button', { type: 'submit', class: 'btn' }, 'Calculate')),
      out
    );
    calc();
  }

  SOC.register({
    id: 'tools', label: 'Cyber tools', title: 'Cybersecurity tools', icon: 'response',
    render(root, ctl) {
      const tab = ['ioc', 'jwt', 'codec', 'cidr'].includes(ctl.params.tab) ? ctl.params.tab : 'ioc';
      const tabs = h('div', { class: 'tabs', role: 'tablist' }, [
        ['ioc', 'IOC Extractor'],
        ['jwt', 'JWT Inspector'],
        ['codec', 'Decoder & Hash'],
        ['cidr', 'CIDR Calculator']
      ].map(([k, l]) => h('button', { role: 'tab', 'aria-selected': String(tab === k), onclick: () => SOC.go('tools', { tab: k }) }, l)));
      const body = h('div', { class: 'stack' });
      if (tab === 'ioc') renderIocTool(body);
      else if (tab === 'jwt') renderJwtTool(body);
      else if (tab === 'codec') renderCodecTool(body);
      else renderCidrTool(body);
      root.textContent = '';
      root.append(tabs, body);
    }
  });
})();
