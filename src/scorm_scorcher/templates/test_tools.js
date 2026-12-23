/* TEST BUILD ONLY: the test toolbar. Production builds do not contain it.
   It talks to the player only through window.__ss_test. */
(function () {
  var T = window.__ss_test;
  if (!T) return;

  var SUSPEND_LIMIT = 4096;   // SCORM 1.2 cmi.suspend_data limit
  var SUSPEND_WARN = 3500;

  function mockLms() {
    try { return window.parent !== window && window.parent.__ssMockLMS || null; }
    catch (e) { return null; }
  }

  function el(tag, attrs, text) {
    var e = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) {
      if (k === "class") e.className = attrs[k];
      else e.setAttribute(k, attrs[k]);
    });
    if (text !== undefined) e.textContent = text;
    return e;
  }

  function button(label, onClick, id) {
    var b = el("button", { type: "button", class: "ss-btn" }, label);
    if (id) b.id = id;
    b.addEventListener("click", onClick);
    return b;
  }

  function group(title) {
    var f = el("fieldset", { class: "ss-group" });
    f.appendChild(el("legend", {}, title));
    body.appendChild(f);
    return f;
  }

  /* ── Panel shell ─────────────────────────────────────────── */
  var panel = el("aside", { id: "ss-test-panel", "aria-label": "Test tools" });
  var banner = el("div", { class: "ss-banner", role: "note" }, "TEST BUILD — not for learners");
  var toggle = el("button", { type: "button", class: "ss-toggle", "aria-expanded": "true", "aria-controls": "ss-test-body" }, "Hide tools");
  var head = el("div", { class: "ss-head" });
  head.appendChild(banner);
  head.appendChild(toggle);
  var body = el("div", { id: "ss-test-body" });
  panel.appendChild(head);
  panel.appendChild(body);

  toggle.addEventListener("click", function () {
    var open = body.classList.toggle("hidden") === false;
    toggle.setAttribute("aria-expanded", String(open));
    toggle.textContent = open ? "Hide tools" : "Show tools";
  });

  /* ── Gate ─────────────────────────────────────────────────── */
  var g = group("Gate");
  var gateLabel = el("label", { class: "ss-row" });
  var gateBox = el("input", { type: "checkbox", id: "ss-gate-off" });
  gateBox.checked = T.isGateOff();
  gateBox.addEventListener("change", function () { T.setGateOff(gateBox.checked); });
  gateLabel.appendChild(gateBox);
  gateLabel.appendChild(document.createTextNode(" Gate off (free seeking, quiz unlocked)"));
  g.appendChild(gateLabel);

  var speedLabel = el("label", { class: "ss-row", for: "ss-speed" }, "Speed ");
  var speed = el("select", { id: "ss-speed" });
  [1, 2, 4, 8, 16].forEach(function (r) {
    var o = el("option", { value: String(r) }, r + "x");
    speed.appendChild(o);
  });
  speed.addEventListener("change", function () { T.setSpeed(parseFloat(speed.value)); });
  speedLabel.appendChild(speed);
  g.appendChild(speedLabel);

  /* ── Navigate ─────────────────────────────────────────────── */
  var n = group("Navigate");
  var chapters = T.chapters();
  if (chapters.length) {
    var chLabel = el("label", { class: "ss-row", for: "ss-chapter" }, "Chapter ");
    var ch = el("select", { id: "ss-chapter" });
    chapters.forEach(function (c, i) { ch.appendChild(el("option", { value: String(i) }, (i + 1) + ". " + c.title)); });
    chLabel.appendChild(ch);
    chLabel.appendChild(button("Go", function () { T.gotoChapter(parseInt(ch.value, 10)); }));
    n.appendChild(chLabel);
  }
  n.appendChild(button("5 s before end", T.nearEnd, "ss-near-end"));
  n.appendChild(button("Mark video watched", T.markWatched, "ss-mark-watched"));
  n.appendChild(button("Quiz", T.gotoQuiz));
  n.appendChild(button("Results", T.gotoResults));
  n.appendChild(button("Certificate", T.gotoCertificate));

  /* ── Quiz ─────────────────────────────────────────────────── */
  var q = group("Quiz");
  var keyLabel = el("label", { class: "ss-row" });
  var keyBox = el("input", { type: "checkbox", id: "ss-answer-key" });
  keyLabel.appendChild(keyBox);
  keyLabel.appendChild(document.createTextNode(" Show answer key"));
  q.appendChild(keyLabel);
  q.appendChild(el("div", { class: "ss-note" }, "Auto-answer (records answers like a learner):"));
  q.appendChild(button("All correct", function () { T.autoAnswer("correct"); }, "ss-auto-correct"));
  q.appendChild(button("All wrong", function () { T.autoAnswer("wrong"); }, "ss-auto-wrong"));
  q.appendChild(button("Exactly pass", function () { T.autoAnswer("pass"); }, "ss-auto-pass"));
  q.appendChild(button("Just fail", function () { T.autoAnswer("fail"); }, "ss-auto-fail"));

  function markKey() {
    document.querySelectorAll("#question-view .option").forEach(function (label) {
      var input = label.querySelector("input");
      var isKey = keyBox.checked && input && parseInt(input.value, 10) === T.correctIndex(T.currentQuestion());
      label.classList.toggle("ss-key", !!isKey);
    });
  }
  keyBox.addEventListener("change", markKey);
  var qv = document.getElementById("question-view");
  if (qv) new MutationObserver(markKey).observe(qv, { childList: true });

  /* ── Certificate ──────────────────────────────────────────── */
  var c = group("Certificate");
  var nameLabel = el("label", { class: "ss-row", for: "ss-cert-name" }, "Name ");
  var nameInput = el("input", { type: "text", id: "ss-cert-name", value: "Test Learner" });
  nameLabel.appendChild(nameInput);
  c.appendChild(nameLabel);
  c.appendChild(button("Preview", function () { T.previewCertificate(nameInput.value); }, "ss-cert-preview"));
  c.appendChild(button("Long name (60 characters)", function () {
    nameInput.value = "Maximiliana Alexandra Wolfeschlegel-Featherstonehaugh Jr III".slice(0, 60);
    T.previewCertificate(nameInput.value);
  }));
  c.appendChild(button("Print preview", function () { T.gotoCertificate(); window.print(); }));

  /* ── State ────────────────────────────────────────────────── */
  var s = group("Saved progress");
  var info = el("div", { class: "ss-note", id: "ss-lms-info" });
  s.appendChild(info);
  var count = el("div", { id: "ss-suspend-count", class: "ss-count" });
  var pre = el("pre", { id: "ss-suspend", class: "ss-pre" });
  s.appendChild(count);
  s.appendChild(pre);
  s.appendChild(button("Refresh", refreshState));
  s.appendChild(button("Reset progress", function () {
    var mock = mockLms();
    if (mock) { mock.clear(); return; }
    if (T.lmsActive() && !window.confirm(
      "This is a real LMS: only the saved progress is cleared. Status, score and " +
      "answers already recorded stay. Continue?")) return;
    T.resetProgress();
    location.reload();
  }, "ss-reset"));

  function refreshState() {
    var mock = mockLms();
    info.textContent = T.lmsActive()
      ? "LMS: SCORM " + T.lmsVersion() + (mock ? " (mock LMS)" : "")
      : "No LMS: nothing is saved between visits.";
    var raw = T.suspendString();
    count.textContent = raw.length + " / " + SUSPEND_LIMIT + " characters (SCORM 1.2 limit)";
    count.className = "ss-count" + (raw.length > SUSPEND_LIMIT ? " ss-red" : raw.length >= SUSPEND_WARN ? " ss-amber" : "");
    try { pre.textContent = JSON.stringify(JSON.parse(raw), null, 2); }
    catch (e) { pre.textContent = raw; }
  }
  refreshState();
  // Show the effect of a toolbar action straight away, then keep it current.
  panel.addEventListener("click", function () { setTimeout(refreshState, 100); });
  setInterval(function () { if (!body.classList.contains("hidden")) refreshState(); }, 2000);

  document.body.appendChild(panel);
})();
