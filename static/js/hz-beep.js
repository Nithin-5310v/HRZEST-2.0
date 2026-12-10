/* Check-in / check-out sounds: the /checkin page (templates/index.html) and
 * the employee portal (static/js/employee-portal.js).
 *
 *   HZBeep.ok()    two quick rising notes: the check-in or check-out was recorded
 *   HZBeep.fail()  two low buzzes: it was not recorded, whatever the reason
 *
 * Different pitch and tone, so someone at a kiosk can tell the outcome
 * without reading the screen. The tones are made with the Web Audio API, so
 * there are no sound files to download.
 *
 * Browsers only allow sound after the person has interacted with the page:
 * HZBeep.prime() is called from the click that starts an attempt, and the
 * result plays later on that already-allowed audio context. Without Web
 * Audio (very old browsers) every call does nothing; a sound is never an
 * error. The mobile app plays the same notes (mobile/src/utils/checkinBeep.js).
 */
(function () {
  "use strict";

  // Each note: [frequency in Hz, start in s, length in s].
  var SOUNDS = {
    ok:   { wave: "sine",   level: 0.25, notes: [[880, 0, 0.12], [1318.5, 0.13, 0.22]] },
    fail: { wave: "square", level: 0.15, notes: [[196, 0, 0.22], [196, 0.3, 0.32]] }
  };
  var ctx = null;

  function audio() {
    var AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) return null;
    if (!ctx) {
      try { ctx = new AC(); } catch (e) { return null; }
    }
    if (ctx.state === "suspended" && ctx.resume) {
      var resumed = ctx.resume();
      if (resumed && resumed.catch) resumed.catch(function () { /* not allowed yet */ });
    }
    return ctx;
  }

  function play(kind) {
    var sound = SOUNDS[kind];
    var ac = audio();
    if (!sound || !ac) return;
    var t0 = ac.currentTime + 0.03;
    sound.notes.forEach(function (note) {
      var start = t0 + note[1];
      var end = start + note[2];
      var osc = ac.createOscillator();
      var gain = ac.createGain();
      osc.type = sound.wave;
      osc.frequency.setValueAtTime(note[0], start);
      // A short fade in and out, so the notes don't click.
      gain.gain.setValueAtTime(0.0001, start);
      gain.gain.exponentialRampToValueAtTime(sound.level, start + 0.015);
      gain.gain.setValueAtTime(sound.level, end - 0.03);
      gain.gain.exponentialRampToValueAtTime(0.0001, end);
      osc.connect(gain);
      gain.connect(ac.destination);
      osc.start(start);
      osc.stop(end + 0.02);
    });
  }

  function safely(kind) {
    return function () {
      try { play(kind); } catch (e) { /* a missing sound must never break check-in */ }
    };
  }

  window.HZBeep = {
    prime: function () { try { audio(); } catch (e) { /* ignore */ } },
    ok: safely("ok"),
    fail: safely("fail")
  };
})();
