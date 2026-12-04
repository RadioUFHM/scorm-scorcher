"""The player in a real browser, inside the mock LMS, for both SCORM versions."""

import pytest

from .conftest import VIDEO_SECONDS

pytestmark = pytest.mark.browser

LMS = ["scorm12", "scorm2004"]
KEYS = {
    "scorm12": {"status": "cmi.core.lesson_status", "score": "cmi.core.score.raw",
                "exit": "cmi.core.exit", "entry": "cmi.core.entry", "response": "student_response"},
    "scorm2004": {"status": "cmi.success_status", "score": "cmi.score.raw",
                  "exit": "cmi.exit", "entry": "cmi.entry", "response": "learner_response"},
}
VIDEO = "document.getElementById('lesson-video')"


def open_course(page, base, path="/__lms__/"):
    page.goto(base + path)
    if path.startswith("/__lms__"):
        frame = page.wait_for_selector("#course").content_frame()
    else:
        frame = page.main_frame
    frame.wait_for_selector("#lesson-title")
    frame.wait_for_function(f"{VIDEO}.readyState >= 1")
    return frame


def cmi(page):
    return page.evaluate("__ssMockLMS.cmi()")


def problems(page):
    return page.evaluate("__ssMockLMS.problems().map(e => e.text + '  :: ' + e.why)")


def session_started(page, n):
    page.wait_for_function(
        f"__ssMockLMS.log().some(e => e.name === 'note' && e.text.startsWith('Session {n} started'))")


def answer(frame, option_index):
    frame.check(f"input[name='answer'][value='{option_index}']")
    frame.click("#submit-btn")
    frame.click("#next-btn")


# ── Production build ──────────────────────────────────────────────────────

@pytest.mark.parametrize("lms", LMS)
def test_production_gate_blocks_skipping_until_watched(page, serve, production_course, lms):
    f = open_course(page, serve(production_course, lms))
    assert f.evaluate("typeof window.__ss_test") == "undefined"
    assert f.query_selector("#ss-test-panel") is None
    assert f.is_hidden("#quiz-section")
    assert "locked" in f.get_attribute("#section-list a[data-start='6']", "class")

    # Jumping ahead on the first viewing is pulled back.
    f.evaluate(f"() => {{ const v = {VIDEO}; v.muted = true; v.currentTime = 9; }}")
    f.wait_for_function(f"{VIDEO}.currentTime < 2 && {VIDEO}.currentTime !== 9")

    # Faster than 2x is capped; watching to the end unlocks the quiz.
    f.evaluate(f"() => {{ const v = {VIDEO}; v.playbackRate = 16; v.play(); }}")
    f.wait_for_function(f"{VIDEO}.playbackRate === 2")
    f.wait_for_selector("#quiz-section:not(.hidden)", timeout=VIDEO_SECONDS * 1000)
    assert problems(page) == []


def test_production_jump_while_playing_is_pulled_back(page, serve, production_course):
    f = open_course(page, serve(production_course, "scorm2004"))
    f.evaluate(f"() => {{ const v = {VIDEO}; v.muted = true; v.play(); }}")
    f.wait_for_function(f"{VIDEO}.currentTime > 1")
    f.evaluate(f"() => {{ {VIDEO}.currentTime = 6; }}")       # 5 s ahead of the limit
    f.wait_for_function(f"!{VIDEO}.seeking && {VIDEO}.currentTime < 4")
    page.wait_for_timeout(500)
    assert f.evaluate("state.maxw") < 4                      # the limit did not move
    assert f.evaluate(f"!{VIDEO}.paused")                    # still playing, not stuck


def test_production_ignores_unlock(page, serve, production_course):
    f = open_course(page, serve(production_course, "none"), path="/index.html?unlock")
    assert f.is_hidden("#quiz-section")
    assert "locked" in f.get_attribute("#section-list a[data-start='6']", "class")


# ── Test build ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("lms", LMS)
def test_toolbar_auto_answer_records_fail_then_pass(page, serve, test_course, lms):
    k = KEYS[lms]
    f = open_course(page, serve(test_course, lms))
    assert "TEST BUILD" in f.inner_text("#ss-test-panel")
    assert f.is_visible("#quiz-section")          # gate off by default

    f.click("#ss-auto-fail")
    f.wait_for_selector(".score-display.failed")
    data = cmi(page)
    assert (data[k["status"]], data[k["score"]]) == ("failed", "60")

    f.click("#ss-auto-pass")
    f.wait_for_selector(".score-display.passed")
    data = cmi(page)
    assert (data[k["status"]], data[k["score"]]) == ("passed", "80")

    # Ten answers, none overwritten, in valid answer-code formats.
    assert sum(1 for key in data if key.startswith("cmi.interactions.") and key.endswith(".id")) == 10
    first = "cmi.interactions.0."
    assert data[first + "id"] == "Q1"
    assert data[first + "correct_responses.0.pattern"] == "c"
    assert data[first + k["response"]] == "c"
    q4 = "cmi.interactions.3."
    assert data[q4 + "type"] == "true-false"
    assert data[q4 + "correct_responses.0.pattern"] == ("true" if lms == "scorm2004" else "t")
    assert problems(page) == []


@pytest.mark.parametrize("lms", LMS)
def test_mark_watched_unlocks_quiz_when_gate_is_on(page, serve, test_course, lms):
    f = open_course(page, serve(test_course, lms))
    f.uncheck("#ss-gate-off")
    assert f.is_hidden("#quiz-section")
    f.click("#ss-mark-watched")
    f.wait_for_selector("#quiz-section:not(.hidden)")
    assert f.evaluate("__ss_test.state().watched") is True
    assert problems(page) == []


@pytest.mark.parametrize("lms", LMS)
def test_resume_restores_quiz_answers_and_keeps_interactions(page, serve, test_course, lms):
    k = KEYS[lms]
    f = open_course(page, serve(test_course, lms))
    session_started(page, 1)
    answer(f, 2)                                   # Q1 right
    answer(f, 1)                                   # Q2 wrong
    f.wait_for_selector("text=Question 3 of 5")

    page.evaluate("__ssMockLMS.relaunch()")
    session_started(page, 2)
    f = page.wait_for_selector("#course").content_frame()
    f.wait_for_selector("text=Question 3 of 5")

    log = page.evaluate("__ssMockLMS.log()")
    exits = [e for e in log if e.get("key") == k["exit"]]
    assert exits and exits[-1]["value"] == "suspend" and exits[-1]["ret"] == "true"
    assert cmi(page)[k["entry"]] == "resume"

    answer(f, 1)                                   # Q3: a new interaction, not a rewrite
    data = cmi(page)
    assert data["cmi.interactions.2.id"] == "Q3"
    assert data["cmi.interactions.0.id"] == "Q1"
    assert problems(page) == []


# ── Mock LMS checks ───────────────────────────────────────────────────────

SET = ("(k, v) => window.API_1484_11 ? window.API_1484_11.SetValue(k, v)"
       " : window.API.LMSSetValue(k, v)")


@pytest.mark.parametrize("lms, good, bad", [
    ("scorm12", "1.a,2.b", "1[.]a[,]2[.]b"),
    ("scorm2004", "1[.]a[,]2[.]b", "1.a,2.b"),
])
def test_mock_lms_checks_formats_for_its_version(page, serve, test_course, lms, good, bad):
    open_course(page, serve(test_course, lms))
    session_started(page, 1)
    results = page.evaluate(f"""() => {{
      const set = {SET};
      const n = (window.API_1484_11 ? API_1484_11.GetValue('cmi.interactions._count')
                                    : API.LMSGetValue('cmi.interactions._count'));
      const b = 'cmi.interactions.' + n + '.';
      return {{
        skip: set('cmi.interactions.' + (Number(n) + 5) + '.id', 'x'),
        spaceId: set(b + 'id', 'has space'),
        id: set(b + 'id', 'm1'),
        type: set(b + 'type', 'matching'),
        good: set(b + 'correct_responses.0.pattern', {good!r}),
        bad: set(b + 'correct_responses.0.pattern', {bad!r}),
        bigSuspend: set('cmi.suspend_data', 'x'.repeat(5000)),
      }};
    }}""")
    assert results["skip"] == "false"
    assert results["spaceId"] == "false"
    assert results["id"] == results["type"] == results["good"] == "true"
    assert results["bad"] == "false"
    assert results["bigSuspend"] == ("false" if lms == "scorm12" else "true")
