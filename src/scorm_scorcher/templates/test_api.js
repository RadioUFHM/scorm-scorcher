  /* ── TEST BUILD ONLY: the toolbar's way into the player ─────────
     Production builds do not contain this block. Every action goes
     through the player's own functions, so what the toolbar does is
     what a learner's clicks would do. */
  window.__ss_test = (function () {
    function setGateOff(off) {
      gateOff = !!off;
      updateLocks();
      if (gateOff || state.watched) {
        watchNotice.classList.add("hidden");
        revealQuiz(false);
      } else if (hasQuiz) {
        watchNotice.classList.remove("hidden");
        document.getElementById("quiz-section").classList.add("hidden");
      }
    }

    function setSpeed(rate) {
      if (videoPlayer) videoPlayer.playbackRate = rate;
      else if (youtubePlayer && youtubePlayer.setPlaybackRate) youtubePlayer.setPlaybackRate(rate);
    }

    /* The same path as the video's "ended" event, with the furthest-watched
       point moved to the end so the first-viewing check is satisfied. */
    function markWatched() {
      const d = videoDuration();
      if (d > state.maxw) state.maxw = d;
      onVideoFinished(d);
    }

    function correctIndex(i) {
      const q = quizData[i];
      return q ? optionsFor(q).indexOf(correctStr(q)) : -1;
    }

    /* Answers every question through the real submit path.
       mode: "correct" | "wrong" | "pass" (exactly the pass mark) | "fail"
       (one question below it). */
    function autoAnswer(mode) {
      if (!hasQuiz) return;
      setGateOff(true);
      revealQuiz(false);
      retryQuiz();
      const n = quizData.length;
      const passCount = Math.ceil(n * PASS_PERCENT / 100);
      const right = mode === "correct" ? n : mode === "wrong" ? 0
        : mode === "pass" ? passCount : Math.max(0, passCount - 1);
      for (let i = 0; i < n; i++) {
        const want = correctIndex(i);
        const count = optionsFor(quizData[i]).length;
        const pick = i < right ? want : (want === 0 ? 1 : 0) % Math.max(count, 1);
        const radio = document.querySelector('input[name="answer"][value="' + pick + '"]');
        if (!radio) return;
        radio.checked = true;
        submitAnswer();
        nextQuestion();
      }
    }

    function previewCertificate(name) {
      const d = new Date().toLocaleDateString(undefined, { year: "numeric", month: "long", day: "numeric" });
      renderCertificate({ learnerName: name, courseTitle: courseTitle, scorePercent: 100, dateStr: d });
      showCertificate();
    }

    /* Start over: blank saved progress, then reload the page. */
    function resetProgress() {
      if (videoPlayer) { videoPlayer.pause(); videoPlayer.currentTime = 0; }
      Object.assign(state, { pos: 0, maxw: 0, watched: false, quiz: null, name: "", ix: 0 });
      if (ScormShim.isActive()) {
        ScormShim.setSuspendData("");
        ScormShim.commit();
      }
      return state;
    }

    return {
      isTestBuild: true,
      setGateOff: setGateOff,
      isGateOff: function () { return gateOff; },
      setSpeed: setSpeed,
      chapters: function () { return sections.map(function (s) { return { title: s.title, start: s.start_seconds }; }); },
      gotoChapter: function (i) { if (sections[i]) seekTo(sections[i].start_seconds); },
      nearEnd: function () { const d = videoDuration(); if (d) seekTo(Math.max(0, d - 5)); },
      markWatched: markWatched,
      gotoQuiz: function () { revealQuiz(true); },
      gotoResults: function () {
        const r = document.getElementById("results-view");
        if (!r.classList.contains("hidden")) r.scrollIntoView({ behavior: "smooth" });
        return !r.classList.contains("hidden");
      },
      gotoCertificate: function () { showCertificate(); },
      currentQuestion: function () { return current; },
      correctIndex: correctIndex,
      autoAnswer: autoAnswer,
      previewCertificate: previewCertificate,
      state: function () { return state; },
      suspendString: suspendString,
      lmsActive: function () { return ScormShim.isActive(); },
      lmsVersion: function () { return ScormShim.getVersion(); },
      resetProgress: resetProgress
    };
  })();
  window.__ss_test.setGateOff(true);   // test builds start with the gate off
