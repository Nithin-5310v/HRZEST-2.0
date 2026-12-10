// The check-in / check-out sounds: two quick rising notes when it worked,
// two low buzzes when it didn't -- the same in the app (a hidden WebView page,
// utils/checkinBeep.js) and on the website (static/js/hz-beep.js).
import fs from 'fs';
import path from 'path';

import { BEEP_HTML, BEEP_SOUNDS, beepScript } from '../checkinBeep';

// A stand-in Web Audio API that records each note it is asked to play.
function fakeAudio() {
  const played = [];
  class FakeAudioContext {
    constructor() {
      this.state = 'running';
      this.currentTime = 0;
      this.destination = {};
    }

    resume() { return Promise.resolve(); }

    createOscillator() {
      const osc = {
        type: null,
        frequency: { setValueAtTime(hz) { osc.hz = hz; } },
        connect() {},
        start(t) { osc.startAt = t; played.push(osc); },
        stop() {},
      };
      return osc;
    }

    createGain() {
      return { gain: { setValueAtTime() {}, exponentialRampToValueAtTime() {} }, connect() {} };
    }
  }
  return { window: { AudioContext: FakeAudioContext }, played };
}

function run(source, win) {
  new Function('window', source)(win);
}

const appScript = () => BEEP_HTML.match(/<script>([\s\S]*)<\/script>/)[1];
const notes = (played) => played.map((o) => [o.type, o.hz]);

function playInApp(kind) {
  const audio = fakeAudio();
  run(appScript(), audio.window);
  audio.window.hzBeep(kind);
  return audio.played;
}

describe('app sounds (the hidden WebView page)', () => {
  it('plays two rising notes for a recorded check-in or check-out', () => {
    const played = playInApp('ok');
    expect(notes(played)).toEqual([['sine', 880], ['sine', 1318.5]]);
    expect(played[1].startAt).toBeGreaterThan(played[0].startAt);
  });

  it('plays two low buzzes when it was not recorded', () => {
    const played = playInApp('fail');
    expect(notes(played)).toEqual([['square', 196], ['square', 196]]);
    expect(played[1].startAt).toBeGreaterThan(played[0].startAt);
  });

  it('ignores unknown sounds and never throws, even without Web Audio', () => {
    expect(playInApp('nope')).toEqual([]);
    const bare = {};
    run(appScript(), bare);
    expect(() => bare.hzBeep('ok')).not.toThrow();
  });
});

describe('beepScript', () => {
  it('builds the injected call for the two sounds only', () => {
    expect(beepScript('ok')).toBe('window.hzBeep && window.hzBeep("ok"); true;');
    expect(beepScript('fail')).toBe('window.hzBeep && window.hzBeep("fail"); true;');
    expect(beepScript('toString')).toBeNull();
    expect(beepScript('");alert(1);//')).toBeNull();
  });
});

describe('success and failure', () => {
  it('sound different: another tone, and every failure note is lower', () => {
    expect(BEEP_SOUNDS.ok.wave).not.toBe(BEEP_SOUNDS.fail.wave);
    const lowestOk = Math.min(...BEEP_SOUNDS.ok.notes.map((n) => n[0]));
    const highestFail = Math.max(...BEEP_SOUNDS.fail.notes.map((n) => n[0]));
    expect(lowestOk).toBeGreaterThan(highestFail * 2);
  });

  it('sound the same on the website (static/js/hz-beep.js)', () => {
    const webFile = path.join(__dirname, '..', '..', '..', '..', 'static', 'js', 'hz-beep.js');
    const source = fs.readFileSync(webFile, 'utf8');
    for (const kind of ['ok', 'fail']) {
      const web = fakeAudio();
      run(source, web.window);
      web.window.HZBeep.prime();
      web.window.HZBeep[kind]();
      expect(notes(web.played)).toEqual(notes(playInApp(kind)));
    }
  });
});
