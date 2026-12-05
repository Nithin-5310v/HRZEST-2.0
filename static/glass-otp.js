/* Glass login-code card (templates/_glass_otp.html, static/glass-otp.css).

   Turns the plain code form into six digit boxes and plays the check:
   Verify -> the boxes fly into a ring and spin while the server checks the
   code (the form posts with Accept: application/json, so the route answers
   {ok, redirect} or {ok: false, msg[, redirect]}) -> on success they merge
   into a green tick and the dashboard opens; on a wrong code they drop back
   into a row and shake red. "Resend code" posts the same way after a
   countdown. Without this script the forms post normally. */
(function () {
  "use strict";
  var card = document.querySelector(".gotp");
  if (!card) return;
  var wrap = card.closest(".gotp-wrap") || card;
  var form = document.getElementById("gotp-form");
  var alertBox = card.querySelector(".gotp-alert");
  var note = card.querySelector(".gotp-note");
  var live = card.querySelector("[data-gotp-live]");
  var RM = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  var N = 6, GAP = 10;

  card.classList.add("gotp-js");

  // The card outline: cut corners top-left and bottom-right, round elsewhere.
  function outline() {
    var W = card.clientWidth, H = card.clientHeight, c = 34, r = 20, o = 0.8;
    if (!W || !H) return;
    var d = "M" + (c + o) + "," + o + " H" + (W - r) + " Q" + (W - o) + "," + o + " " + (W - o) + "," + r +
            " V" + (H - c - o) + " L" + (W - c - o) + "," + (H - o) + " H" + r + " Q" + o + "," + (H - o) + " " + o + "," + (H - r) +
            " V" + (c + o) + " Z";
    card.querySelectorAll(".gotp-outline path").forEach(function (p) { p.setAttribute("d", d); });
  }
  function watch(fn) {
    if ("ResizeObserver" in window) new ResizeObserver(fn).observe(card);
    else window.addEventListener("resize", fn);
    fn();
  }

  function showError(msg) {
    if (note) note.classList.remove("show");
    alertBox.textContent = msg;
    alertBox.classList.remove("show"); void alertBox.offsetWidth; alertBox.classList.add("show");
  }
  function showNote(msg) {
    alertBox.classList.remove("show");
    if (!note) return;
    note.textContent = msg;
    note.classList.remove("show"); void note.offsetWidth; note.classList.add("show");
  }
  function hideMessages() {
    alertBox.classList.remove("show");
    if (note) note.classList.remove("show");
  }
  // Only ever follow a same-site path from the server's answer.
  function safePath(p) { return typeof p === "string" && /^\/(?!\/)/.test(p) ? p : null; }
  function sleep(ms) { return new Promise(function (r) { setTimeout(r, RM ? 0 : ms); }); }

  function post(url, body) {
    return fetch(url, { method: "POST", body: body, credentials: "same-origin", headers: { "Accept": "application/json" } })
      .then(function (r) {
        if (r.status === 429) return { ok: false, msg: "Too many tries: wait a few minutes, then try again." };
        return r.json().catch(function () {
          return { ok: false, msg: "Server error: the code could not be checked. Try again in a moment." };
        });
      })
      .catch(function () {
        return { ok: false, msg: "No connection: the server could not be reached. Check your connection and try again." };
      });
  }

  if (!form) { watch(outline); return; }   // code step over: just the message and "Sign in again"

  var stage = card.querySelector(".gotp-stage");
  var ring = card.querySelector(".gotp-ring");
  var input = document.getElementById("gotp-code");
  var resend = card.querySelector(".gotp-resend");
  var rsBtn = resend && resend.querySelector(".rs-btn");
  var rsT = resend && resend.querySelector("[data-gotp-timer]");
  var boxes = [], prev = "", busy = false, gen = 0, bw = 52, bh = 58, mode = "row", left = 0, rsIv = null, sending = false;

  form.noValidate = true;   // the script checks the digits itself

  for (var i = 0; i < N; i++) {
    var b = document.createElement("div");
    b.className = "gotp-box";
    var dg = document.createElement("span"); dg.className = "d"; b.appendChild(dg);
    var ct = document.createElement("span"); ct.className = "caret"; b.appendChild(ct);
    if (i === 0) {
      var svgNS = "http://www.w3.org/2000/svg";
      var chk = document.createElementNS(svgNS, "svg");
      chk.setAttribute("class", "chk"); chk.setAttribute("viewBox", "0 0 24 24");
      var cp = document.createElementNS(svgNS, "path"); cp.setAttribute("d", "M5 12.5l4.5 4.5L19 7.5");
      chk.appendChild(cp); b.appendChild(chk);
    }
    ring.appendChild(b);
    boxes.push(b);
  }

  // Positions: a row, a hexagon (1st digit on top, then clockwise), the centre.
  function positions(kind) {
    var r = bw * 1.55;
    return boxes.map(function (_, k) {
      if (kind === "row") return [(k - (N - 1) / 2) * (bw + GAP), 0];
      if (kind === "hex") { var a = (-90 + k * 60) * Math.PI / 180; return [r * Math.cos(a), r * Math.sin(a)]; }
      return [0, 0];
    });
  }
  function place(kind, instant) {
    mode = kind;
    if (instant) card.classList.add("instant");
    positions(kind).forEach(function (p, k) { boxes[k].style.transform = "translate(" + p[0] + "px," + p[1] + "px)"; });
    if (instant) { void card.offsetWidth; card.classList.remove("instant"); }
  }
  function size() {
    var w = stage.clientWidth;
    bw = Math.max(36, Math.min(52, Math.floor((w - (N - 1) * GAP) / N)));
    bh = Math.round(bw * 1.12);
    stage.style.setProperty("--bw", bw + "px");
    stage.style.setProperty("--bh", bh + "px");
    place(mode, true);
    outline();
  }

  function render(bulk) {
    var v = input.value;
    boxes.forEach(function (bx, k) {
      var d = v[k] || "";
      if (d !== (prev[k] || "")) {
        bx.querySelector(".d").textContent = d;
        bx.classList.toggle("filled", !!d);
        bx.classList.remove("pop");
        if (d) {
          void bx.offsetWidth;
          bx.style.setProperty("--delay", bulk ? (k - prev.length) * 70 + "ms" : "0ms");
          bx.classList.add("pop");
        }
      }
      bx.classList.toggle("active", !busy && document.activeElement === input && v.length < N && k === v.length);
    });
    card.classList.toggle("ready", v.length === N);
    prev = v;
  }
  function clearCode() {
    input.value = ""; prev = "";
    boxes.forEach(function (bx) { bx.classList.remove("filled", "pop", "gone", "m0"); bx.querySelector(".d").textContent = ""; });
  }
  function sparks() {
    if (RM) return;
    for (var k = 0; k < 10; k++) {
      var s = document.createElement("span");
      s.className = "gotp-spark";
      s.style.setProperty("--a", (k * 36 + 18) + "deg");
      stage.appendChild(s);
      setTimeout(s.remove.bind(s), 1000);
    }
  }
  function setOk(on) { card.classList.toggle("ok", on); wrap.classList.toggle("ok", on); }
  function lockAndLeave(to) {
    card.classList.add("locked");
    input.readOnly = true;
    clearInterval(rsIv);
    if (to) setTimeout(function () { window.location.assign(to); }, 2600);
  }

  async function verify() {
    if (busy) return;
    if (input.value.length < N) { showError("Missing digits: enter all 6 digits of the code."); input.focus(); return; }
    var g = gen;
    var answer = post(form.action, new FormData(form));     // checked while the boxes spin
    busy = true; input.readOnly = true; input.blur();
    hideMessages();
    card.classList.add("busy");
    render();
    await sleep(160); if (g !== gen) return;
    card.classList.add("flying");
    place("hex");                                            // row -> ring
    await sleep(580); if (g !== gen) return;
    if (!RM && ring.animate) {
      var spin = ring.animate([{ transform: "rotate(0deg)" }, { transform: "rotate(360deg)" }],
                              { duration: 1300, easing: "cubic-bezier(.45,0,.2,1)" });
      try { await spin.finished; } catch (e) { return; }
      if (g !== gen) return;
      await sleep(200); if (g !== gen) return;
    }
    var res = await answer; if (g !== gen) return;
    if (res && res.ok) {
      card.classList.add("merging");
      place("centre");                                       // the boxes slide into one
      await sleep(470); if (g !== gen) return;
      boxes.forEach(function (bx, k) { if (k) bx.classList.add("gone"); });
      boxes[0].classList.add("m0");
      card.classList.remove("flying");
      await sleep(140); if (g !== gen) return;
      card.classList.remove("busy");
      setOk(true);
      sparks();
      clearInterval(rsIv);
      if (live) live.textContent = "Code verified. Opening your account.";
      var to = safePath(res.redirect) || "/";
      setTimeout(function () { window.location.assign(to); }, RM ? 300 : 1100);
      return;
    }
    place("row");                                            // back to a row, then shake red
    card.classList.remove("flying");
    await sleep(560); if (g !== gen) return;
    card.classList.remove("busy");
    card.classList.add("bad");
    showError((res && res.msg) || "Invalid code: that is not the latest code we emailed. Check your inbox and try again.");
    await sleep(720); if (g !== gen) return;
    card.classList.remove("bad");
    clearCode();
    busy = false;
    if (res && res.redirect) { render(); lockAndLeave(safePath(res.redirect)); return; }
    input.readOnly = false;
    input.focus(); render();
  }

  function paintResend() {
    if (!rsT) return;
    var m = Math.floor(left / 60), s = left % 60;
    rsT.textContent = (m < 10 ? "0" : "") + m + ":" + (s < 10 ? "0" : "") + s;
    resend.classList.toggle("can-resend", left <= 0);
  }
  function startResend(from) {
    clearInterval(rsIv);
    left = Math.max(0, Math.round(from) || 0);
    paintResend();
    if (!left) return;
    rsIv = setInterval(function () { left = Math.max(0, left - 1); paintResend(); if (!left) clearInterval(rsIv); }, 1000);
  }
  if (resend) {
    resend.addEventListener("submit", function (e) {
      e.preventDefault();
      if (sending || busy || card.classList.contains("ok")) return;
      sending = true; if (rsBtn) rsBtn.disabled = true;
      post(resend.action, new FormData(resend)).then(function (res) {
        sending = false; if (rsBtn) rsBtn.disabled = false;
        if (res && res.ok) {
          gen++; clearCode(); render();
          showNote(res.msg || "New code sent: check your email.");
          startResend(res.wait || 60);
          input.focus();
          return;
        }
        showError((res && res.msg) || "Not sent: try again in a moment.");
        if (res && res.wait) startResend(res.wait);
        if (res && res.redirect) lockAndLeave(safePath(res.redirect));
      });
    });
  }

  input.addEventListener("input", function () {
    var clean = input.value.replace(/\D/g, "").slice(0, N);
    if (clean !== input.value) input.value = clean;
    hideMessages();
    var bulk = clean.length - prev.length > 1;
    render(bulk);
    if (clean.length === N) {
      var g = gen;
      setTimeout(function () { if (g === gen && input.value.length === N) verify(); }, bulk && !RM ? 70 * N + 160 : 220);
    }
  });
  input.addEventListener("keydown", function (e) { if (/^(ArrowLeft|ArrowRight|Home|End)$/.test(e.key)) e.preventDefault(); });
  ["focus", "blur", "click"].forEach(function (ev) {
    input.addEventListener(ev, function () {
      var n = input.value.length;
      try { input.setSelectionRange(n, n); } catch (err) { /* not a text input in this browser */ }
      render();
    });
  });
  form.addEventListener("submit", function (e) { e.preventDefault(); verify(); });

  // A value the browser kept (back button / autofill) shows in the boxes too.
  input.value = input.value.replace(/\D/g, "").slice(0, N);
  watch(size);
  startResend(parseInt(card.getAttribute("data-wait"), 10) || 0);
  render();
  if (document.activeElement !== input) input.focus();
}());
