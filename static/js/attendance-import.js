/* attendance-import.js -- Attendance -> Import from Excel
 * (templates/attendance_import.html, blueprints/attendance_import.py).
 *
 * Check sends the sheet to /api/attendance/import/preview and shows what
 * would be saved and every problem; Import sends the same file again (it's
 * checked again on the server -- nothing is kept between the two).
 * Errors are shown as "Type: reason" (static/hz-errors.js).
 */
(function () {
  'use strict';
  var root = document.getElementById('attImport');
  if (!root) return;

  function el(id) { return document.getElementById(id); }
  function show(id, on) { el(id).hidden = !on; }
  function setText(id, text) { el(id).textContent = text; }

  function showError(msg) {
    setText('impError', msg || '');
    show('impError', !!msg);
  }

  function describe(err, fallback) {
    return window.HZErrors ? HZErrors.describe(err, fallback) : (fallback || String(err));
  }

  function readJson(resp) {
    if (window.HZErrors) return HZErrors.readJson(resp);
    return resp.json().catch(function () { return { ok: false, msg: 'Server error: please try again.' }; });
  }

  window.attImportMonth = function (input) {
    el('impTemplate').href = root.dataset.templateUrl + '?month=' + encodeURIComponent(input.value || '');
    window.attImportReset();
  };

  window.attImportReset = function () {
    showError('');
    show('impPreview', false);
    show('impDone', false);
    show('impGo', false);
    el('impCheck').hidden = false;
    el('impCheck').disabled = false;
  };

  function send(url) {
    var file = el('impFile').files[0];
    var month = el('impMonth').value;
    if (!month) return Promise.resolve({ ok: false, msg: 'No month: choose the month this sheet is for.' });
    if (!file) return Promise.resolve({ ok: false, msg: "No file: choose the month's Excel sheet (.xlsx) first." });
    var data = new FormData();
    data.append('file', file);
    data.append('month', month);
    if (el('impReplace').checked) data.append('replace', '1');
    return fetch(url, { method: 'POST', body: data, credentials: 'same-origin' }).then(readJson);
  }

  function renderProblems(list) {
    var ul = el('impProblems');
    ul.textContent = '';
    (list || []).forEach(function (p) {
      var li = document.createElement('li');
      li.textContent = 'Row ' + p.row + (p.emp_id ? ' (' + p.emp_id + ')' : '') +
        (p.day ? ', day ' + p.day : '') + ' - ' + p.msg;
      ul.appendChild(li);
    });
  }

  function renderPreview(res) {
    var s = res.summary || {};
    setText('impNew', s['new'] || 0);
    setText('impReplaceN', s.replace || 0);
    setText('impKept', s.kept || 0);
    setText('impSame', s.same || 0);
    setText('impEmp', s.employees || 0);
    var line = (s.marks || 0) + ' day(s) will be saved for ' + (s.employees || 0) + ' employee(s) in ' + s.month + '.';
    if (s.problems) line += ' ' + s.problems + ' cell(s) or row(s) have problems and will be skipped (listed below).';
    if (s.kept) line += ' ' + s.kept + ' day(s) already on file are kept; tick "Replace" to overwrite them.';
    setText('impSummary', line);
    setText('impWarn', res.warning || '');
    show('impWarn', !!res.warning);
    renderProblems(res.problems);
    show('impPreview', true);
    show('impGo', (s.marks || 0) > 0);
  }

  window.attImportCheck = function () {
    showError('');
    show('impDone', false);
    el('impCheck').disabled = true;
    send(root.dataset.previewUrl).then(function (res) {
      el('impCheck').disabled = false;
      if (!res || res.ok === false) {
        show('impPreview', false);
        show('impGo', false);
        showError((res && res.msg) || 'Check failed: the file could not be checked. Please try again.');
        return;
      }
      renderPreview(res);
    }).catch(function (err) {
      el('impCheck').disabled = false;
      showError(describe(err, 'Check failed: the file could not be checked. Please try again.'));
    });
  };

  window.attImportGo = function () {
    showError('');
    el('impGo').disabled = true;
    send(root.dataset.importUrl).then(function (res) {
      el('impGo').disabled = false;
      if (!res || res.ok === false) {
        showError((res && res.msg) || 'Import failed: the attendance could not be saved. Please try again.');
        return;
      }
      show('impPreview', false);
      show('impGo', false);
      setText('impDone', res.msg);
      show('impDone', true);
      renderProblems(res.problems);
      if (res.problems && res.problems.length) show('impPreview', true);
    }).catch(function (err) {
      el('impGo').disabled = false;
      showError(describe(err, 'Import failed: the attendance could not be saved. Please try again.'));
    });
  };
}());
