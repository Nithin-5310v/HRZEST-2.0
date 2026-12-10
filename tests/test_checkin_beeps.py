"""Check-in / check-out sounds on the website.

Two quick rising notes when the check-in or check-out was recorded, two low
buzzes when it wasn't (static/js/hz-beep.js), on the /checkin kiosk page and
in the employee portal. The notes themselves, and that the mobile app plays
the same ones, are tested in mobile/src/utils/__tests__/checkinBeep.test.js.
"""
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _read(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


def _function_body(src, header):
    """The text of a JS function from its header to the next function header."""
    start = src.index(header)
    nxt = re.search(r"\n\s*(?:async\s+)?function\s+\w+\s*\(", src[start + len(header):])
    return src[start:start + len(header) + (nxt.start() if nxt else len(src))]


def test_sound_script_offers_prime_ok_and_fail():
    js = _read("static/js/hz-beep.js")
    assert "window.HZBeep" in js
    for name in ("prime:", "ok:", "fail:"):
        assert name in js
    # Sound is a bonus: playing it can never throw into the check-in code.
    assert js.count("try {") >= 3


def test_checkin_page_loads_the_sound_script(client):
    page = client.get("/checkin")
    assert page.status_code == 200
    assert b"js/hz-beep.js" in page.data


def test_checkin_page_beeps_on_every_outcome():
    html = _read("templates/index.html")
    assert "HZBeep.prime()" in _function_body(html, "async function startFlow()")
    assert "HZBeep.prime()" in _function_body(html, "async function handleFingerprintVerify()")
    # Every error on the page is a check-in/out that didn't happen.
    assert "HZBeep.fail()" in _function_body(html, "function showError(msg)")
    assert "HZBeep.fail()" in _function_body(html, "function fpError(msg)")
    submit = _function_body(html, "async function submitAttendance(faceOverride)")
    ok_at = submit.index("HZBeep.ok()")
    assert submit.index("populateResult(result)") < ok_at
    assert submit.index("if (!result || !result.ok)") < ok_at   # never for a refusal


def test_portal_beeps_on_every_outcome():
    scripts = _read("templates/_employee_portal_scripts.html")
    assert scripts.index("static_url('js/hz-beep.js')") < scripts.index("static_url('js/employee-portal.js')")
    js = _read("static/js/employee-portal.js")
    flow = _function_body(js, "async function startWfhFlow()")
    assert flow.index("HZBeep.prime()") < flow.index("pickAuthCombo()")
    assert "HZBeep.fail()" in _function_body(js, "function wfhShowError(msg)")
    ok_at = flow.index("HZBeep.ok()")
    assert flow.index('resBox.style.display = "block"') < ok_at < flow.index("catch(err)")
