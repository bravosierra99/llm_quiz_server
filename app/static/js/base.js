// Site-wide behaviors, loaded at the end of <body> on every page.

// Don't let a second action fire while one is still working: when any form inside
// an action row submits, disable every button in that row (the submit itself still
// goes through). Stops e.g. firing two tutor calls from the feedback screen.
// Deferred one tick on purpose: a submit button that's disabled *during* the submit
// event is dropped from the form data (native) and we don't want to race htmx's
// serialization either — so we let the request capture its params first (incl. the
// submitter, e.g. name="dont_know"), then lock the buttons before any human could
// click again.
document.addEventListener('submit', function (e) {
  var box = e.target.closest('.feedback-actions, .row-actions, .actions');
  if (box) setTimeout(function () {
    box.querySelectorAll('button').forEach(function (b) { b.disabled = true; });
  }, 0);
}, true);

// Quiz keyboard ergonomics. The quiz flow swaps #quiz-stage in place (htmx), which
// drops focus back to <body> after every question — so the keyboard does nothing
// until you click in. Re-focus the first answer control after each render so the
// whole quiz is drivable from the keyboard: Tab / ↑↓ move between options, Space
// selects, Enter submits; number keys 1–9 jump straight to an option.
function focusQuizStage() {
  var stage = document.getElementById('quiz-stage');
  if (!stage) return;
  var first = stage.querySelector('.choice-list input[type=radio], textarea[name=answer], input.exact-answer');
  if (first) { try { first.focus({ preventScroll: false }); } catch (e) {} }
}
document.addEventListener('DOMContentLoaded', focusQuizStage);
// htmx settles the swapped-in content; re-focus then so navigation lands in the form.
document.addEventListener('htmx:afterSettle', focusQuizStage);

document.addEventListener('keydown', function (e) {
  if (e.metaKey || e.ctrlKey || e.altKey) return;
  var stage = document.getElementById('quiz-stage');
  if (!stage) return;
  // Number keys pick the Nth choice — but never while typing a short answer.
  var typing = e.target.tagName === 'TEXTAREA' ||
               (e.target.tagName === 'INPUT' && e.target.type !== 'radio');
  if (!typing && e.key >= '1' && e.key <= '9') {
    var radios = stage.querySelectorAll('.choice-list input[type=radio]');
    var pick = radios[parseInt(e.key, 10) - 1];
    if (pick) { pick.checked = true; pick.focus(); e.preventDefault(); }
  }
}, false);
window.focusQuizStage = focusQuizStage;

// Per-question answer timer. Every quiz question form carries data-timed and a
// hidden .elapsed-ms field; we stamp the start each time a question renders
// (first load AND every htmx swap — the quiz never reloads the page) and write
// the elapsed ms into the field when the answer is submitted (capture phase, so
// it lands before htmx serializes the form). Drill questions also show a live
// [data-stopwatch] that counts up and stops on submit.
var quizTimer = { start: 0, frozen: null, tick: null };
function startQuizTimer() {
  if (quizTimer.tick) { clearInterval(quizTimer.tick); quizTimer.tick = null; }
  var stage = document.getElementById('quiz-stage');
  if (!stage || !stage.querySelector('form[data-timed]')) return;
  quizTimer.start = performance.now();
  quizTimer.frozen = null;
  var watch = stage.querySelector('[data-stopwatch]');
  if (watch) {
    watch.textContent = '0.0s';
    quizTimer.tick = setInterval(function () {
      if (!document.body.contains(watch)) { clearInterval(quizTimer.tick); return; }
      watch.textContent = ((performance.now() - quizTimer.start) / 1000).toFixed(1) + 's';
    }, 100);
  }
}
function freezeQuizTimer() {
  if (quizTimer.frozen === null && quizTimer.start) {
    quizTimer.frozen = Math.round(performance.now() - quizTimer.start);
  }
  if (quizTimer.tick) { clearInterval(quizTimer.tick); quizTimer.tick = null; }
  return quizTimer.frozen;
}
document.addEventListener('DOMContentLoaded', startQuizTimer);
document.addEventListener('htmx:afterSettle', startQuizTimer);
document.addEventListener('submit', function (e) {
  var form = e.target;
  if (!form.matches || !form.matches('form[data-timed]')) return;
  var ms = freezeQuizTimer();
  var field = form.querySelector('.elapsed-ms');
  if (field && ms) field.value = ms;
  var watch = document.querySelector('#quiz-stage [data-stopwatch]');
  if (watch && ms) watch.textContent = (ms / 1000).toFixed(1) + 's';
}, true);
window.freezeQuizTimer = freezeQuizTimer;
window.startQuizTimer = startQuizTimer;

// Model status while waiting on AI work. The house model is shared (other apps
// use it too), so a long wait is often someone else's job. Polls OUR backend's
// /model-status (which relays the LAN-only gateway board) every 2 s and writes a
// one-line explanation into `el`. Returns a stop() function. Shows nothing when
// the gateway has nothing to say.
window.watchModelStatus = function (el) {
  var stopped = false, timer = null;
  function tick() {
    if (stopped) return;
    fetch('/model-status', {headers: {'Accept': 'application/json'}})
      .then(function (r) { return r.ok ? r.json() : {}; })
      .catch(function () { return {}; })
      .then(function (s) {
        if (stopped) return;
        el.textContent = (s && s.text) || '';
        el.hidden = !el.textContent;
        timer = setTimeout(tick, 2000);
      });
  }
  tick();
  return function () { stopped = true; clearTimeout(timer); el.hidden = true; };
};

// Full-page AI posts (generate, why-wrong, teach me, AI review): mark the form
// with data-ai-wait and a status line appears under it while the page loads.
document.addEventListener('submit', function (e) {
  var form = e.target;
  if (!form.hasAttribute || !form.hasAttribute('data-ai-wait') || e.defaultPrevented) return;
  var line = document.createElement('p');
  line.className = 'muted small model-status';
  line.hidden = true;
  form.insertAdjacentElement('afterend', line);
  window.watchModelStatus(line);
});
