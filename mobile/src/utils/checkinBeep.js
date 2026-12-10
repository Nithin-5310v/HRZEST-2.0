// Check-in / check-out sounds, the same notes as the website
// (static/js/hz-beep.js): two quick rising notes when the check-in or
// check-out was recorded, two low buzzes when it was not.
//
// The app has no audio library, and adding one would need a new APK (OTA
// updates are pinned to the native build by the "fingerprint" runtime
// version). It already ships react-native-webview, whose Web Audio can make
// these tones: components/attendance/CheckinBeep.js keeps a hidden WebView
// with BEEP_HTML loaded and plays a sound by injecting beepScript(kind).

// Each note: [frequency in Hz, start in s, length in s].
export const BEEP_SOUNDS = {
  ok: { wave: 'sine', level: 0.25, notes: [[880, 0, 0.12], [1318.5, 0.13, 0.22]] },
  fail: { wave: 'square', level: 0.15, notes: [[196, 0, 0.22], [196, 0.3, 0.32]] },
};

export const BEEP_HTML = `<!DOCTYPE html>
<html><head><meta charset="utf-8"></head><body><script>
(function () {
  var SOUNDS = ${JSON.stringify(BEEP_SOUNDS)};
  var ctx = null;
  function audio() {
    var AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) return null;
    if (!ctx) { try { ctx = new AC(); } catch (e) { return null; } }
    if (ctx.state === "suspended" && ctx.resume) {
      var resumed = ctx.resume();
      if (resumed && resumed.catch) resumed.catch(function () {});
    }
    return ctx;
  }
  function play(kind) {
    var sound = SOUNDS[kind];
    var ac = audio();
    if (!sound || !ac) return;
    var t0 = ac.currentTime + 0.03;
    sound.notes.forEach(function (note) {
      var start = t0 + note[1], end = start + note[2];
      var osc = ac.createOscillator(), gain = ac.createGain();
      osc.type = sound.wave;
      osc.frequency.setValueAtTime(note[0], start);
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
  window.hzBeep = function (kind) { try { play(kind); } catch (e) {} };
  audio();
})();
</script></body></html>`;

// The JavaScript that plays one sound in the WebView, or null for an
// unknown kind. Ends in `true`, as react-native-webview's
// injectJavaScript() expects.
export function beepScript(kind) {
  if (!Object.prototype.hasOwnProperty.call(BEEP_SOUNDS, kind)) return null;
  return `window.hzBeep && window.hzBeep(${JSON.stringify(kind)}); true;`;
}
