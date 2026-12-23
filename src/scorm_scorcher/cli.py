"""Command-line interface: prepare → quiz → build → package."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import click

from .builder import (
    BUILD_KIND_TEST,
    LOGO_SUFFIXES,
    build_kind,
    QUIZ_JSON_NAME,
    certificate_files,
    find_brand_logo,
    generate_manifest,
    generate_player_html,
    manifest_extra_files,
    package_basename,
    update_certificate_settings,
)
from .preview import LMS_CHOICES, LMS_PATH, lms_from_manifest, make_server
from .quiz_generation import generate_quiz_from_transcript, save_quiz_to_json, save_quiz_to_xlsx
from .scorm_packager import create_scorm_package
from .transcript import (
    auto_generate_sections,
    generate_markdown,
    load_sections,
    parse_srt,
    save_sections,
)
from .transcription import transcribe_to_srt
from .trimming import (
    DEFAULT_MIN_SILENCE,
    DEFAULT_PADDING,
    DEFAULT_THRESHOLD,
    TrimPlan,
    format_time,
    parse_time,
    plan_trim,
    trim_video,
)
from .video_processing import embedded_video_name, process_video


def _resolve_video_mode(video: str, video_mode: str | None, allow_youtube: bool) -> str:
    """Resolve the explicit or inferred video-source mode, enforcing the
    YouTube gate (marketing-funnel source only, not for FI delivery)."""
    is_url = video.startswith("http://") or video.startswith("https://")
    is_youtube = is_url and ("youtube.com" in video or "youtu.be" in video)

    if is_youtube:
        if not allow_youtube:
            raise click.ClickException(
                "YouTube is a marketing-funnel source only — not for FI delivery. "
                "Pass --allow-youtube to build a low-security package anyway."
            )
        if video_mode and video_mode != "youtube":
            raise click.ClickException(
                "A youtube.com/youtu.be --video source must use --video-mode youtube."
            )
        return "youtube"

    if video_mode:
        if video_mode == "youtube":
            raise click.ClickException(
                "--video-mode youtube requires a youtube.com/youtu.be --video URL."
            )
        return video_mode

    return "url" if is_url else "embed"


def _embedded_files(video: str, resolved_mode: str, out_dir: Path) -> list[str]:
    """Package files beyond the standard ones: the video itself in embed mode,
    and the certificate logo if one is set."""
    video_files = [embedded_video_name(video)] if resolved_mode == "embed" else []
    return video_files + certificate_files(out_dir)


def _certificate_options(func):
    """--logo / --signer-name / --signer-title, saved to certificate.json."""
    func = click.option(
        "--signer-title", default=None,
        help="Signer's title, shown under the signature line. Saved for later builds.",
    )(func)
    func = click.option(
        "--signer-name", default=None,
        help="Name typed on the certificate's signature line (\"\" removes it). "
             "Saved for later builds.",
    )(func)
    func = click.option(
        "--logo", default=None,
        help="Logo image (.png, .jpg, .svg…) for the top of the certificate "
             "(\"\" removes it). Copied into the package and saved for later builds.",
    )(func)
    return func


BRAND_DIR = Path("brand")  # in the folder the command is run from


def _apply_certificate_settings(out_dir: Path, logo, signer_name, signer_title) -> None:
    """Save the certificate options, using the brand-folder logo as the default."""
    brand_logo = find_brand_logo(BRAND_DIR)
    settings = update_certificate_settings(out_dir, logo, signer_name, signer_title, brand_logo=brand_logo)
    if logo is None and settings["use_brand_logo"]:
        if brand_logo is not None:
            click.echo(f"Certificate logo: {brand_logo} (brand folder default)")
        elif BRAND_DIR.is_dir() and any(f.suffix.lower() in LOGO_SUFFIXES for f in BRAND_DIR.iterdir()):
            click.echo(
                f"Note: no default logo used: put exactly one image in {BRAND_DIR}/ "
                "(it has more than one), or pass --logo.",
                err=True,
            )


def _resolve_video_expiry(resolved_mode: str, video_expiry: str | None) -> str | None:
    """A technical kill switch only makes sense for a referenced signed URL
    (video_mode='url') — an embedded MP4 has no way to expire itself. Warn
    and drop the value rather than rendering a misleading countdown."""
    if video_expiry and resolved_mode != "url":
        click.echo(
            f"Warning: --video-expiry is ignored for --video-mode {resolved_mode} "
            "(only 'url' mode has a technical kill switch).",
            err=True,
        )
        return None
    return video_expiry


def _package_scorm_versions(
    title: str, out_dir: Path, scorm: str, extra_files: list[str] | None = None,
    allow_test_build: bool = False,
) -> list[Path]:
    """Regenerate imsmanifest.xml for each requested SCORM version and zip
    immediately after each regeneration. Cheap because index.html and its
    assets are built once and reused unchanged across every version — only
    the manifest differs.

    A test build is refused unless allow_test_build is set; then the zip
    name ends in _TEST and the course title starts with [TEST] so it can't
    be mistaken for a learner course in an LMS."""
    is_test = build_kind(out_dir) == BUILD_KIND_TEST
    if is_test and not allow_test_build:
        raise click.ClickException(
            f"{out_dir / 'index.html'} is a test build (it has the test toolbar), "
            "so it is not packaged for learners. Rebuild without --test-mode, "
            "or add --allow-test-build to package it for testing in an LMS."
        )
    manifest_title = "[TEST] " + title if is_test else title
    versions = ["1.2", "2004"] if scorm == "both" else [scorm]
    quiz_exists = (out_dir / QUIZ_JSON_NAME).exists()
    if extra_files is None:  # 'package' alone: keep what 'build' listed, e.g. the video
        extra_files = manifest_extra_files(out_dir)
    multi = len(versions) > 1

    zip_paths = []
    for version in versions:
        generate_manifest(
            manifest_title, out_dir, include_quiz=quiz_exists, scorm_version=version, extra_files=extra_files,
        )
        suffix = "" if not multi else ("_12" if version == "1.2" else "_2004")
        zip_name = package_basename(title) + f"_SCORM{suffix}" + ("_TEST" if is_test else "") + ".zip"
        zip_path = out_dir / zip_name
        create_scorm_package(str(out_dir), str(zip_path))
        zip_paths.append(zip_path)
    return zip_paths


def _echo_test_build_next_steps(out_dir: Path) -> None:
    click.echo("TEST BUILD: has the test toolbar. Not for learners.")
    click.echo(f'Try it with:  scorm-scorcher preview --input "{out_dir}" --open')
    click.echo("To use it in a real LMS for testing: package --allow-test-build "
               "(the zip name ends in _TEST).")


def _echo_quiz_source() -> None:
    """Say which quiz generator will run, so a missing key isn't silent."""
    if os.getenv("ANTHROPIC_API_KEY"):
        click.echo("      Using Claude (ANTHROPIC_API_KEY found).")
    elif os.getenv("OPENAI_API_KEY"):
        click.echo("      Using OpenAI (OPENAI_API_KEY found).")
    else:
        click.echo(
            "      No API key found: using the built-in fill-in-the-blank quiz. "
            "Set ANTHROPIC_API_KEY for AI-written questions."
        )


@click.group()
@click.version_option()
def main() -> None:
    """Convert video files into SCORM 1.2 packages.

    Quickstart (one command):

    \b
        scorm-scorcher run --video lesson.mp4 --output ./build --title "My Lesson"

    Step-by-step workflow:

    \b
        scorm-scorcher prepare --video lesson.mp4 --output ./build
        scorm-scorcher quiz    --input ./build
        scorm-scorcher build   --video lesson.mp4 --input ./build --title "My Lesson"
        scorm-scorcher package --input ./build --title "My Lesson"
    """


@main.command()
@click.option("--video", required=True, help="Local path or HTTP(S) URL to the video file.")
@click.option("--output", required=True, help="Output directory for processed assets.")
@click.option("--subtitles", default=None, help="Path to an existing .srt subtitle file (skips Whisper).")
@click.option("--interval", default=300, show_default=True, help="Section auto-generation interval in seconds.")
@click.option("--no-segment", is_flag=True, default=False, help="Skip ffmpeg video segmentation.")
def prepare(video: str, output: str, subtitles: str | None, interval: int, no_segment: bool) -> None:
    """Extract audio, transcribe, segment video, and generate section markers."""
    try:
        out_dir = Path(output)
        out_dir.mkdir(parents=True, exist_ok=True)

        result = process_video(video, output, no_segment=no_segment)
        audio_path = Path(result["audio"])  # type: ignore[arg-type]

        if subtitles:
            srt_src = Path(subtitles)
            srt_path = out_dir / srt_src.name
            if srt_src.resolve() != srt_path.resolve():
                shutil.copy(srt_src, srt_path)
            transcript = parse_srt(srt_path)
            click.echo(f"Using provided subtitles: {srt_path}")
        else:
            srt_path = audio_path.with_suffix(".srt")
            transcript = transcribe_to_srt(audio_path, srt_path)

        md_path = srt_path.with_suffix(".md")
        generate_markdown(transcript, md_path)
        click.echo(f"Transcript: {md_path}")

        sections = auto_generate_sections(transcript, interval)
        sections_path = out_dir / f"{out_dir.name}.sections"
        save_sections(sections, sections_path)
        click.echo(f"Sections:   {sections_path}")
        click.echo("Prepare complete. Edit the .sections file before building if desired.")

    except (FileNotFoundError, EnvironmentError, RuntimeError) as exc:
        raise click.ClickException(str(exc))


@main.command()
@click.option("--input", "input_dir", required=True, help="Directory containing prepared assets.")
@click.option("--num-questions", default=5, show_default=True, help="Number of quiz questions to generate.")
@click.option("--xlsx", is_flag=True, default=False, help="Also export quiz as an .xlsx file.")
def quiz(input_dir: str, num_questions: int, xlsx: bool) -> None:
    """Generate quiz.json from the markdown transcript.

    Uses Claude when ANTHROPIC_API_KEY is set, else OpenAI GPT-4o-mini when
    OPENAI_API_KEY is set; otherwise uses a built-in word-blanking fallback
    that requires no API key.
    """
    try:
        out_dir = Path(input_dir)
        md_files = list(out_dir.glob("*.md"))
        if not md_files:
            raise FileNotFoundError("No markdown transcript found. Run 'prepare' first.")

        _echo_quiz_source()
        questions = generate_quiz_from_transcript(str(md_files[0]), num_questions)
        quiz_path = out_dir / QUIZ_JSON_NAME
        save_quiz_to_json(questions, str(quiz_path))
        click.echo(f"Quiz:       {quiz_path}")

        if xlsx:
            xlsx_path = out_dir / "quiz.xlsx"
            save_quiz_to_xlsx(questions, str(xlsx_path))
            click.echo(f"XLSX:       {xlsx_path}")

        click.echo("Quiz complete. Run 'build' to include it in the SCORM package.")

    except (FileNotFoundError, ImportError, RuntimeError, ValueError) as exc:
        raise click.ClickException(str(exc))


@main.command()
@click.option("--video", required=True, help="Local path or HTTP(S) URL used as the video player source.")
@click.option("--input", "input_dir", required=True, help="Directory containing prepared assets.")
@click.option("--title", default="SCORM Lesson", show_default=True, help="Lesson title shown in the player.")
@click.option(
    "--video-mode",
    type=click.Choice(["embed", "url", "youtube"]),
    default=None,
    help="How to source the video: embed (copy/download into the package, zero "
         "external calls at playback), url (reference as-is, e.g. a signed URL), "
         "or youtube (iframe embed, requires --allow-youtube). Defaults from "
         "--video: local path → embed, http(s) → url, youtube URL → youtube.",
)
@click.option(
    "--allow-youtube", is_flag=True, default=False,
    help="Required to build from a youtube.com/youtu.be source — YouTube is a "
         "marketing-funnel source only, not for FI delivery.",
)
@click.option(
    "--video-expiry", default=None,
    help="ISO date/datetime (e.g. 2026-12-31) after which the player shows a "
         "license-expired panel instead of the video. Only meaningful with "
         "--video-mode url (the technical kill switch for a signed URL).",
)
@click.option(
    "--license-message", default=None,
    help="Override the message shown in the license-expired panel.",
)
@click.option(
    "--scorm", type=click.Choice(["1.2", "2004"]), default="1.2", show_default=True,
    help="SCORM manifest version to write. Use 'package --scorm both' to also "
         "produce a second version at packaging time.",
)
@click.option(
    "--test-mode", is_flag=True, default=False,
    help="Add the test toolbar: skip the watch gate, jump around, auto-answer "
         "the quiz, preview certificates. For checking a course, not for learners.",
)
@_certificate_options
def build(
    video: str,
    input_dir: str,
    title: str,
    video_mode: str | None,
    allow_youtube: bool,
    video_expiry: str | None,
    license_message: str | None,
    scorm: str,
    test_mode: bool,
    logo: str | None,
    signer_name: str | None,
    signer_title: str | None,
) -> None:
    """Render the HTML player and SCORM manifest."""
    try:
        resolved_mode = _resolve_video_mode(video, video_mode, allow_youtube)
        effective_expiry = _resolve_video_expiry(resolved_mode, video_expiry)

        out_dir = Path(input_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        _apply_certificate_settings(out_dir, logo, signer_name, signer_title)

        srt_files = list(out_dir.glob("*.srt"))
        if not srt_files:
            raise FileNotFoundError("No .srt file found in input directory. Run 'prepare' first.")

        transcript = parse_srt(srt_files[0])

        sections_path = out_dir / f"{out_dir.name}.sections"
        sections = load_sections(sections_path, transcript)
        if not sections:
            sections = auto_generate_sections(transcript, 300)
            save_sections(sections, sections_path)

        quiz_exists = (out_dir / QUIZ_JSON_NAME).exists()

        html_path = generate_player_html(
            transcript, sections, title, out_dir, video, resolved_mode,
            effective_expiry, license_message, test_mode=test_mode,
        )
        manifest_path = generate_manifest(
            title, out_dir, include_quiz=quiz_exists, scorm_version=scorm,
            extra_files=_embedded_files(video, resolved_mode, out_dir),
        )

        click.echo(f"Player:     {html_path}" + ("  (with quiz)" if quiz_exists else ""))
        click.echo(f"Manifest:   {manifest_path}")
        if test_mode:
            _echo_test_build_next_steps(out_dir)
        else:
            click.echo("Build complete. Run 'package' to create the SCORM zip.")

    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        raise click.ClickException(str(exc))


@main.command("package")
@click.option("--input", "input_dir", required=True, help="Directory containing built assets.")
@click.option("--title", default="SCORM Lesson", show_default=True, help="Lesson title (used for zip filename).")
@click.option(
    "--scorm", type=click.Choice(["1.2", "2004", "both"]), default="1.2", show_default=True,
    help="SCORM manifest version(s) to package. 'both' regenerates the manifest "
         "and produces a separate zip for each version.",
)
@click.option(
    "--allow-test-build", is_flag=True, default=False,
    help="Package a test build anyway, for testing in an LMS. The zip name ends "
         "in _TEST and the course title starts with [TEST].",
)
def package_cmd(input_dir: str, title: str, scorm: str, allow_test_build: bool) -> None:
    """Bundle built assets into a SCORM-compliant zip file."""
    try:
        out_dir = Path(input_dir)
        zip_paths = _package_scorm_versions(title, out_dir, scorm, allow_test_build=allow_test_build)
        for zip_path in zip_paths:
            click.echo(f"SCORM package: {zip_path}")

    except (FileNotFoundError, NotADirectoryError, ValueError, RuntimeError) as exc:
        raise click.ClickException(str(exc))


@main.command("run")
@click.option("--video", required=True, help="Local path or HTTP(S) URL to the video file.")
@click.option("--output", required=True, help="Output directory for processed assets.")
@click.option("--title", default="SCORM Lesson", show_default=True, help="Lesson title.")
@click.option("--subtitles", default=None, help="Existing .srt subtitle file (skips Whisper).")
@click.option("--interval", default=300, show_default=True, help="Section auto-generation interval in seconds.")
@click.option("--no-segment", is_flag=True, default=False, help="Skip video segmentation.")
@click.option("--num-questions", default=5, show_default=True, help="Number of quiz questions.")
@click.option("--xlsx", is_flag=True, default=False, help="Also export quiz as .xlsx.")
@click.option("--auto", is_flag=True, default=False, help="Skip review prompts (fully automated).")
@click.option(
    "--video-mode",
    type=click.Choice(["embed", "url", "youtube"]),
    default=None,
    help="How to source the video: embed (copy/download into the package, zero "
         "external calls at playback), url (reference as-is, e.g. a signed URL), "
         "or youtube (iframe embed, requires --allow-youtube). Defaults from "
         "--video: local path → embed, http(s) → url, youtube URL → youtube.",
)
@click.option(
    "--allow-youtube", is_flag=True, default=False,
    help="Required to build from a youtube.com/youtu.be source — YouTube is a "
         "marketing-funnel source only, not for FI delivery.",
)
@click.option(
    "--video-expiry", default=None,
    help="ISO date/datetime (e.g. 2026-12-31) after which the player shows a "
         "license-expired panel instead of the video. Only meaningful with "
         "--video-mode url (the technical kill switch for a signed URL).",
)
@click.option(
    "--license-message", default=None,
    help="Override the message shown in the license-expired panel.",
)
@click.option(
    "--scorm", type=click.Choice(["1.2", "2004", "both"]), default="1.2", show_default=True,
    help="SCORM manifest version(s) to package. 'both' produces a separate zip "
         "for each version.",
)
@click.option(
    "--test-mode", is_flag=True, default=False,
    help="Add the test toolbar: skip the watch gate, jump around, auto-answer "
         "the quiz, preview certificates. For checking a course, not for learners.",
)
@_certificate_options
def run_pipeline(
    video: str,
    output: str,
    title: str,
    subtitles: str | None,
    interval: int,
    no_segment: bool,
    num_questions: int,
    xlsx: bool,
    auto: bool,
    video_mode: str | None,
    allow_youtube: bool,
    video_expiry: str | None,
    license_message: str | None,
    scorm: str,
    test_mode: bool,
    logo: str | None,
    signer_name: str | None,
    signer_title: str | None,
) -> None:
    """Full pipeline: prepare → quiz → [review] → build → package.

    Pauses after generating sections and quiz questions so you can edit
    them before the final build. Use --auto to skip review prompts.
    With --test-mode it stops after the build (a test build is not packaged).
    """
    try:
        resolved_mode = _resolve_video_mode(video, video_mode, allow_youtube)
        effective_expiry = _resolve_video_expiry(resolved_mode, video_expiry)

        out_dir = Path(output)
        out_dir.mkdir(parents=True, exist_ok=True)
        _apply_certificate_settings(out_dir, logo, signer_name, signer_title)

        # ── 1 / 4  PREPARE ───────────────────────────────────────────────
        click.echo("\n[1/4] Preparing video assets…")
        result = process_video(video, output, no_segment=no_segment)
        audio_path = Path(result["audio"])  # type: ignore[arg-type]

        if subtitles:
            srt_src = Path(subtitles)
            srt_path = out_dir / srt_src.name
            if srt_src.resolve() != srt_path.resolve():
                shutil.copy(srt_src, srt_path)
            transcript = parse_srt(srt_path)
            click.echo(f"      Subtitles : {srt_path}")
        else:
            srt_path = audio_path.with_suffix(".srt")
            transcript = transcribe_to_srt(audio_path, srt_path)
            click.echo(f"      Transcript: {srt_path}")

        md_path = srt_path.with_suffix(".md")
        generate_markdown(transcript, md_path)

        sections = auto_generate_sections(transcript, interval)
        sections_path = out_dir / f"{out_dir.name}.sections"
        save_sections(sections, sections_path)
        click.echo(f"      Sections  : {len(sections)} section(s) → {sections_path}")

        # ── 2 / 4  QUIZ ──────────────────────────────────────────────────
        click.echo("\n[2/4] Generating quiz questions…")
        _echo_quiz_source()
        questions = generate_quiz_from_transcript(str(md_path), num_questions)
        quiz_path = out_dir / QUIZ_JSON_NAME
        save_quiz_to_json(questions, str(quiz_path))
        click.echo(f"      Questions : {len(questions)} question(s) → {quiz_path}")

        if xlsx:
            xlsx_path = out_dir / "quiz.xlsx"
            save_quiz_to_xlsx(questions, str(xlsx_path))
            click.echo(f"      XLSX      : {xlsx_path}")

        # ── REVIEW PAUSE ─────────────────────────────────────────────────
        if not auto:
            click.echo("\n" + "─" * 60)
            click.echo("REVIEW — edit before packaging:")
            click.echo(f"  1. Sections file : {sections_path}")
            click.echo(f"     (timestamps and chapter titles — one per line)")
            click.echo(f"  2. Quiz file     : {quiz_path}")
            click.echo(f"     (questions, options, and correct answers)")
            click.echo("─" * 60)

            if click.confirm("\n  Open sections file in your editor?", default=True):
                click.edit(filename=str(sections_path))

            if click.confirm("  Open quiz file in your editor?", default=True):
                click.edit(filename=str(quiz_path))

            click.confirm("\nContinue to build and package?", default=True, abort=True)

        # Reload from disk — the user may have edited sections and/or quiz.
        transcript = parse_srt(srt_path)
        sections = load_sections(sections_path, transcript)
        if not sections:
            sections = auto_generate_sections(transcript, interval)
            save_sections(sections, sections_path)

        # ── 3 / 4  BUILD ─────────────────────────────────────────────────
        click.echo("\n[3/4] Building SCORM assets…")
        html_path = generate_player_html(
            transcript, sections, title, out_dir, video, resolved_mode,
            effective_expiry, license_message, test_mode=test_mode,
        )
        click.echo(f"      Player   : {html_path}")

        if test_mode:
            generate_manifest(
                title, out_dir, include_quiz=True, scorm_version="2004" if scorm == "2004" else "1.2",
                extra_files=_embedded_files(video, resolved_mode, out_dir),
            )
            click.echo("\n[4/4] Packaging skipped.")
            _echo_test_build_next_steps(out_dir)
            return

        # ── 4 / 4  PACKAGE ───────────────────────────────────────────────
        click.echo("\n[4/4] Packaging SCORM zip…")
        zip_paths = _package_scorm_versions(
            title, out_dir, scorm, extra_files=_embedded_files(video, resolved_mode, out_dir),
        )

        click.echo("\n" + "─" * 60)
        for zip_path in zip_paths:
            click.echo(f"SCORM package ready: {zip_path}")
        click.echo("─" * 60)

    except (FileNotFoundError, EnvironmentError, RuntimeError, ImportError, ValueError) as exc:
        raise click.ClickException(str(exc))


def _echo_trim_report(plan: TrimPlan, all_cuts: bool = False) -> None:
    removed = plan.duration - plan.new_duration
    click.echo(f"Original length: {format_time(plan.duration)}")
    click.echo(f"New length:      {format_time(plan.new_duration)}")
    click.echo(f"Time removed:    {format_time(removed)} ({100 * removed / plan.duration:.1f}%)")
    click.echo(f"Cuts:            {len(plan.cuts)}")

    def show(cuts) -> None:
        for start, end in cuts:
            click.echo(
                f"  {format_time(start):>9} to {format_time(end):>9}  ({end - start:.1f} s)"
                f"   new video: {format_time(plan.new_position(start))}"
            )

    click.echo("\nLongest cuts (times in the original video):")
    show(sorted(plan.cuts, key=lambda cut: cut[0] - cut[1])[:5])
    if all_cuts:
        click.echo("\nAll cuts, in order:")
        show(plan.cuts)


@main.command("trim")
@click.option("--video", required=True, help="Video file on this computer.")
@click.option(
    "--output", default=None,
    help="Trimmed file to write (.mp4). Default: <input name>_trimmed.mp4, next to the input.",
)
@click.option(
    "--min-silence", type=click.FloatRange(min=0.1), default=DEFAULT_MIN_SILENCE, show_default=True,
    help="Only pauses longer than this many seconds are cut. Raise it to cut less.",
)
@click.option(
    "--threshold", default=DEFAULT_THRESHOLD, show_default=True,
    help="How quiet counts as silence. -30dB cuts more, -40dB cuts less.",
)
@click.option(
    "--padding", type=click.FloatRange(min=0), default=DEFAULT_PADDING, show_default=True,
    help="Seconds of pause to keep on each side of a cut.",
)
@click.option("--start", default=None, help="Drop everything before this time, e.g. 2:15, silent or not.")
@click.option("--end", default=None, help="Drop everything after this time, e.g. 31:40, silent or not.")
@click.option("--dry-run", is_flag=True, default=False, help="Only list what would be cut; write no video.")
def trim_cmd(
    video: str,
    output: str | None,
    min_silence: float,
    threshold: str,
    padding: float,
    start: str | None,
    end: str | None,
    dry_run: bool,
) -> None:
    """Cut dead air from a video (optional; no SCORM involved).

    Writes a new, shorter file and never changes the original. Long pauses
    are shortened, not removed completely, so speech doesn't sound clipped.
    """
    if video.startswith(("http://", "https://")):
        raise click.ClickException("trim works on a file on this computer, not a web link. Download the video first.")
    try:
        src = Path(video)
        out_path = Path(output) if output else src.with_name(f"{src.stem}_trimmed.mp4")
        if not src.is_file():
            raise FileNotFoundError(f"Video file not found: {src}")
        if out_path.suffix.lower() != ".mp4":
            raise ValueError("The --output name must end in .mp4.")
        if not out_path.parent.is_dir():
            raise FileNotFoundError(f"The output folder doesn't exist: {out_path.parent}")
        if out_path.exists() and out_path.samefile(src):
            raise ValueError("The output is the same file as the input. The original is never overwritten.")
        start_seconds = parse_time(start) if start else 0.0
        end_seconds = parse_time(end) if end else None

        click.echo(f"Listening for pauses in {src} …")
        plan = plan_trim(src, min_silence, threshold, padding, start_seconds, end_seconds)
        if not plan.cuts:
            click.echo(
                "No pauses long enough to cut were found, so no new video was written. "
                "To cut more, try --threshold -30dB or --min-silence 0.6."
            )
            return
        _echo_trim_report(plan, all_cuts=dry_run)
        if dry_run:
            click.echo("\nDry run: no video was written. Run it again without --dry-run to make the trimmed copy.")
            return

        if out_path.exists():
            click.confirm(f"\n{out_path} already exists. Replace it?", abort=True)
        click.echo("\nWriting the trimmed video. This can take several minutes…")
        encoder = trim_video(src, out_path, plan)
        click.echo(f"Encoder:         {encoder}")
        click.echo(f"Trimmed video:   {out_path}")

    except (FileNotFoundError, EnvironmentError, RuntimeError, ValueError) as exc:
        raise click.ClickException(str(exc))


@main.command("preview")
@click.option("--input", "input_dir", required=True, help="Built course folder (the one with index.html).")
@click.option("--port", default=8000, show_default=True, help="Port on this computer.")
@click.option(
    "--lms", type=click.Choice(LMS_CHOICES), default=None,
    help="Mock LMS version: scorm12, scorm2004, or none. Default: the version in "
         "the folder's imsmanifest.xml (SCORM 2004 if there is none).",
)
@click.option("--open", "open_browser", is_flag=True, default=False, help="Open the course in your web browser.")
def preview_cmd(input_dir: str, port: int, lms: str | None, open_browser: bool) -> None:
    """Preview a built course on this computer, with a mock LMS.

    The mock LMS records what the course would send to a real LMS (status,
    score, answers, saved progress) and flags values a strict LMS would
    reject. Its data is kept in this browser until you click "Clear data".
    Press Ctrl+C to stop.
    """
    folder = Path(input_dir)
    if not (folder / "index.html").is_file():
        raise click.ClickException(
            f"No index.html in {folder}. Run 'build' for this folder first "
            "(or check the --input path)."
        )
    lms = lms or lms_from_manifest(folder)
    try:
        server = make_server(folder, port, lms)
    except OSError as exc:
        raise click.ClickException(
            f"Can't start the preview on port {port} ({exc.strerror or exc}). "
            f"Another preview may still be running: stop it, or use --port {port + 1}."
        )
    base = f"http://127.0.0.1:{server.server_address[1]}"
    label = {"scorm12": "SCORM 1.2", "scorm2004": "SCORM 2004"}.get(lms)
    lines = [(f"Course (mock LMS, {label}):", f"{base}{LMS_PATH}")] if label else []
    lines.append(("Course (no LMS):", f"{base}/"))
    width = max(len(name) for name, _ in lines)
    for name, url in lines:
        click.echo(f"{name.ljust(width)} {url}")
    if build_kind(folder) == BUILD_KIND_TEST:
        click.echo("This is a test build: the test toolbar is in the bottom-right corner.")
    click.echo("Press Ctrl+C to stop.")
    if open_browser:
        import webbrowser
        webbrowser.open(f"{base}{LMS_PATH}" if label else f"{base}/")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        click.echo("\nPreview stopped.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
