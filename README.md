# scorm-scorcher

Convert a video into a SCORM package — a video player with synced transcript, an
auto-generated quiz, and a certificate on passing — ready to upload to an LMS.

## Start here: make a SCORM package from a video

Everything is already installed on this Mac. Follow these steps exactly.

### One-time setup: the API key (do this once, ever)

The API key lets Claude write the quiz questions. Without it, you get simple
fill-in-the-blank questions instead.

1. Go to https://console.anthropic.com → **API Keys** → **Create Key**. Copy
   the key right away: the Console only shows the full key once.
2. Open Terminal (press Cmd+Space, type `Terminal`, press Enter), paste this
   line with your key in place of `YOUR-KEY-HERE`, and press Enter:

   ```
   echo 'export ANTHROPIC_API_KEY="YOUR-KEY-HERE"' >> ~/.zshrc
   ```

3. Close Terminal. Every Terminal window you open from now on has the key.

### Make a course (every time)

**1. Put your video in the `Input_Video` folder** inside this project
(`Documents/New_Code_Files_Git/scorm-scorcher/Input_Video`).

**2. Open Terminal**, paste this line, and press Enter:

```
cd ~/Documents/New_Code_Files_Git/scorm-scorcher
```

**3. Paste this line, change the parts in CAPITALS, and press Enter:**

```
/opt/anaconda3/bin/scorm-scorcher run --video "Input_Video/YOUR VIDEO FILE.mp4" --output "output_folder/YOUR COURSE TITLE" --title "YOUR COURSE TITLE" --auto
```

For example:

```
/opt/anaconda3/bin/scorm-scorcher run --video "Input_Video/1d_What is Financial Crime.mp4" --output "output_folder/What is Financial Crime" --title "What is Financial Crime" --auto
```

- Keep the quote marks.
- The video name must match the file exactly, including capitals, spaces,
  and `.mp4`.
- Put the course title in both places, so each course gets its own folder
  inside `output_folder`.

**4. Wait.** Turning speech into text can take 10 minutes or more for a
long video. Leave Terminal open. Look for these lines:

- `Using Claude (ANTHROPIC_API_KEY found).` means the quiz is AI-written.
  If it says `No API key found`, redo the one-time setup above.
- `SCORM package ready` means it's finished.

**5. Get your file.** The zip to upload to your LMS is in
`output_folder/YOUR COURSE TITLE/`, for example
`output_folder/What is Financial Crime/What_is_Financial_Crime_SCORM.zip`.

### Preview the course in your browser (optional)

Paste these two lines into Terminal, one at a time (change the CAPITALS):

```
cd ~/Documents/New_Code_Files_Git/scorm-scorcher
```

```
scorm-scorcher preview --input "output_folder/YOUR COURSE TITLE" --open
```

Your browser opens the course inside a **mock LMS**: a pretend LMS on your
own computer. The right-hand side lists everything the course sends to the
LMS (status, score, answers, saved progress) and shows anything a real LMS
would reject in red. Useful buttons at the top:

- **Relaunch**: close and reopen the course, as if the learner came back later.
- **Clear data**: start over as a brand-new learner.

When you're done, go back to Terminal and press **Ctrl+C**.

### Test a course quickly (test mode)

To check the quiz, certificate, and tracking without watching the whole
video, make a **test build**: add `--test-mode` to the `run` or `build`
command, then preview it as above. A red **TEST BUILD** panel appears in the
bottom-right corner. With it you can:

- skip the "watch first" rule, jump to any chapter, or play at up to 16x
- answer the whole quiz in one click: all right, all wrong, just pass, or just fail
- preview the certificate with any name, including a very long one
- see the saved progress and how close it is to the SCORM 1.2 size limit

A test build is never zipped for learners: `package` refuses it. When you're
happy, run `build` again **without** `--test-mode` and then `package`.
(For trying a test build in a real LMS, `package --allow-test-build` makes a
zip whose name ends in `_TEST` and whose title starts with `[TEST]`.)

### If something goes wrong

Copy everything Terminal printed and send it to whoever helps you with this
tool.

---

The rest of this file is the full technical reference.

## Requirements

- Python 3.10+
- [ffmpeg](https://ffmpeg.org/) on your `PATH`
- Optional: `openai-whisper`, for automatic transcription (or supply your own `.srt` file)
- Optional: an `ANTHROPIC_API_KEY` or `OPENAI_API_KEY` environment variable, for
  AI-generated quiz questions (falls back to a built-in heuristic if neither is set)

## Install

```
pip install -e .
```

Optional extras:

```
pip install -e ".[transcribe]"  # Whisper, for auto-transcription
pip install -e ".[claude]"      # Claude quiz generation
pip install -e ".[quiz]"        # Claude + OpenAI quiz generation
pip install -e ".[xlsx]"        # quiz .xlsx export
pip install -e ".[full]"        # everything above
```

## Quickstart — one command

```
scorm-scorcher run --video lesson.mp4 --output ./build --title "My Lesson"
```

This extracts audio, transcribes it, generates chapter markers and quiz questions,
pauses so you can review/edit them, then builds and zips a SCORM package at
`./build/My_Lesson_SCORM.zip`. Pass `--auto` to skip the review pause and run
start to finish unattended.

## Step-by-step workflow

```
scorm-scorcher prepare --video lesson.mp4 --output ./build
scorm-scorcher quiz    --input ./build
scorm-scorcher build   --video lesson.mp4 --input ./build --title "My Lesson"
scorm-scorcher package --input ./build --title "My Lesson"
```

- **prepare** — extracts audio, transcribes it with Whisper (or pass
  `--subtitles existing.srt` to skip that), and writes an editable `.sections`
  file with chapter timestamps and titles, one per line.
- **quiz** — generates `quiz.json` from the transcript. Uses Claude if
  `ANTHROPIC_API_KEY` is set, otherwise OpenAI if `OPENAI_API_KEY` is set,
  otherwise a built-in word-blanking fallback that needs no API key at all.
  Add `--xlsx` to also export the quiz as a spreadsheet.
- **build** — renders the lesson page (`index.html`: video player plus quiz)
  and writes `imsmanifest.xml`. The quiz questions are copied from `quiz.json`
  into `index.html` at this step.
- **package** — zips `imsmanifest.xml` and exactly the files it lists into a
  SCORM `.zip`. Working files in the folder (`audio.mp3`, `.srt`,
  `transcript.md`, `.sections`, `quiz.json`, video segments) are never packaged. If a
  listed file is missing, packaging stops and names it.

### Editing the quiz

Edit `quiz.json` in the build folder after `quiz`, then run `build` again
before `package`. `package` alone does not re-read `quiz.json`, so edits made
after the last `build` won't reach the learner. `run` (without `--auto`)
pauses so you can edit the quiz, and rebuilds from your edited file.

## Video source options

`build` and `run` take `--video-mode` to control how the video is delivered:

- `embed` (default for a local file path) — the video is copied, or
  downloaded if given an http(s) URL, into the package. The built package
  plays with no external network call.
- `url` (default for an http(s) link) — the video is referenced by URL and
  never copied into the package. Combine with `--video-expiry 2026-12-31` and
  `--license-message "..."` to show a branded "license expired" panel instead
  of the video after that date — the quiz also refuses to show a certificate
  or report a pass once expired.
- `youtube` — embeds via the YouTube iframe API. Requires `--allow-youtube`;
  YouTube is treated as a marketing/demo source only, not for real course
  delivery.

## SCORM version

`build`, `package`, and `run` take `--scorm {1.2,2004,both}` (default `1.2`).
`both` produces two zip files, one per version, from the same build.

## Watching the video unlocks the quiz

The video and the quiz are one page and one SCO, so the quiz can't be opened
from the LMS menu early. On a learner's first viewing:

- They can rewind at any time but can't skip past the furthest point they've
  watched, including through chapter links (later chapters show a lock).
- Playback speed is capped at 2x.
- When the video ends, the quiz appears below it and the page scrolls to it.

Progress is saved to the LMS (`cmi.suspend_data`, with `cmi.exit` set to
`suspend`), so a learner who leaves and comes back resumes where they were,
and anyone who has finished the video once can seek freely and go straight
to the quiz. Failing the quiz allows an immediate retake; a retake never
lowers a pass already recorded. Without a quiz, finishing the video marks the
lesson complete.

## Certificate

When a learner scores 80% or higher on the quiz, a "View / Print Certificate"
button appears on the results screen. It renders and prints (or saves as PDF)
on one landscape page entirely in the browser, with no server involved.

The learner's name comes from the LMS. If the LMS supplies none (or in a local
preview), the learner is asked to type the name for the certificate.

Add a logo and a signature line when building:

```
scorm-scorcher build ... --logo my-logo.png --signer-name "Rio Miner" --signer-title "Principal"
```

These are saved in `certificate.json` in the build folder, so later builds
reuse them without retyping (edit that file, or pass `--logo ""` /
`--signer-name ""` to remove one). The logo is copied into the package as
`cert-logo.<ext>`; `certificate.json` itself is never packaged.

**Default logo for every course:** put one image (for example
`FCITlogo.png`) in a `brand` folder inside the folder you run the command
from (this project folder). Every course that hasn't been given its own logo
uses it, and the build prints `Certificate logo: brand/... (brand folder
default)`. Replace the file in `brand` and the next build of each course picks
up the new logo. `--logo other.png` overrides it for one course, and `--logo ""`
leaves the logo off that course. The `brand` folder is not committed to git.

## Quiz answer key

The quiz is graded in the learner's browser, so the correct answers ship
inside the package, in `index.html`. A learner who opens the page source can
find them. SCORM has no server-side grading, so this is true of browser-graded
SCORM quizzes in general. (`quiz.json`, your editable copy, stays in the build
folder and is not packaged.)

Treat the quiz as a completion and comprehension check, not a secure exam.
Each answer, and the correct response, is also sent to the LMS through
`cmi.interactions`, so an administrator can review attempts there. Answers are
sent as option letters in the order shown in `quiz.json` (`a` is the first
option), because SCORM does not accept the answer text itself; in SCORM 2004
the question text goes in the interaction's description. Every submission,
including retakes and answers after a resume, is a new interaction, so earlier
ones are never overwritten.

## Testing

### Automated tests

```
pytest
```

Browser tests (optional) run the real page in Chromium against the mock LMS,
for both SCORM versions. They are skipped unless Playwright is installed:

```
pip install -e .[browser]
python -m playwright install chromium
pytest            # or: pytest -m browser
```

### Preview a build: `scorm-scorcher preview`

```
scorm-scorcher preview --input ./build [--port 8000] [--lms scorm12|scorm2004|none] [--open]
```

A small local server (Python standard library, bound to 127.0.0.1 only) with
HTTP range support, so video seeking and chapter links work. It prints two
addresses:

- `/__lms__/`: the course inside a **mock LMS** (`--lms` picks SCORM 1.2 or
  2004; by default it follows the folder's `imsmanifest.xml`). It provides the
  SCORM API, keeps the data in browser storage, logs every call, and flags
  values a strict LMS would reject: wrong-version element names, interaction
  formats, interactions out of order or set before their `id`/`type`,
  `suspend_data` over 4,096 characters in 1.2, scores outside 0–100. Buttons:
  **Relaunch** (Terminate, reload, Initialize — tests resume), **Clear data**,
  **Download CMI JSON**.
- `/`: the course with no LMS (nothing is recorded).

### Test builds: `--test-mode`

`build --test-mode` and `run --test-mode` add a test toolbar to `index.html`
and mark it `<meta name="scorm-scorcher-build" content="test">`. Production
builds contain none of the toolbar code (`content="production"`). The toolbar
uses the player's own functions, so what it does is what a learner's clicks
would do:

| Group | Controls |
|---|---|
| Gate | Gate off (the default in test builds): free seeking, chapters and quiz unlocked; speed up to 16x |
| Navigate | Jump to a chapter; jump to 5 s before the end (the real "video ended" path then runs); mark the video watched; go to quiz / results / certificate |
| Quiz | Show the answer key; auto-answer all correct, all wrong, exactly the pass mark, or one below it (recorded as real answers) |
| Certificate | Preview with a name (default "Test Learner"), a 60-character name, print preview |
| Saved progress | `suspend_data` as JSON with its size against the 4,096-character 1.2 limit (amber from 3,500, red over 4,096); reset progress |

`package` refuses a test build unless given `--allow-test-build`; then zip
names end in `_TEST` and the manifest title starts with `[TEST] `. `run
--test-mode` stops after the build. The old `?unlock` address is gone:
learner builds ignore it, and test builds don't need it.

### Testing real SCORM tracking

To verify score reporting, resume-after-reload, and `cmi.interactions`
without standing up your own LMS:

- Upload the built `.zip` to [SCORM Cloud](https://cloud.scorm.com) (free,
  browser-based, supports both SCORM 1.2 and 2004).
- Or install [Moodle](https://moodle.org) (self-hosted, or via the
  `bitnami/moodle` Docker image) and add the package as a course's "SCORM
  package" activity.
