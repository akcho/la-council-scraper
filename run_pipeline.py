#!/usr/bin/env python3
"""
Full pipeline: Fetch meetings -> Parse agendas -> Transcripts + meeting summaries
-> PDF summaries -> Build site -> (optionally) deploy.

This is the single entry point for both scheduled runs (GitHub Actions,
.github/workflows/daily-update.yml) and manual local runs.

Usage:
    python run_pipeline.py                  # Full pipeline with deploy
    python run_pipeline.py --no-deploy      # Build only (CI deploys separately)
    python run_pipeline.py --pdf-limit 100  # Summarize up to 100 new PDFs (default 1000)
    python run_pipeline.py --pdf-limit 0    # Skip PDF summaries

Exit code is 1 if a meeting that should be summarized by now could not be
(transcript or summary failure for a meeting older than GRACE_DAYS), so a
scheduled run that silently stalls shows up as a failed run instead.
"""

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

# Only process these meeting types
TARGET_COMMITTEES = {1, 104}  # City Council, Housing and Homelessness Committee

# YouTube auto-captions can take a while after a meeting airs. A failure for a
# meeting younger than this is expected and only a warning.
GRACE_DAYS = 2

# Defaults for the PDF step. The time budget keeps a big backlog from running
# into the workflow's 2-hour timeout; whatever is left is picked up next run.
DEFAULT_PDF_LIMIT = 1000
DEFAULT_PDF_MAX_MINUTES = 60

# Backfill: older meetings (from PrimeGov's archive for the current year) that
# never got a summary. Each one takes a few minutes and about $1 of Claude usage.
DEFAULT_BACKFILL_LIMIT = 15
DEFAULT_BACKFILL_MAX_MINUTES = 45
BACKFILL_MAX_ATTEMPTS = 4  # failures other than YouTube rate limits (e.g. summary errors)
BACKFILL_PAUSE_SECONDS = 20  # spacing between downloads keeps YouTube from returning 429s
BACKFILL_STATE_FILE = Path('data/backfill_state.json')

# Alerts: problems that fail the run (the workflow then opens a GitHub issue)
ALERTS_FILE = Path('pipeline_alerts.txt')
REPORT_FILE = Path('pipeline_report.md')
VOTE_REPORT_FILE = Path('vote_check_report.txt')
# Longer than a normal council recess; a gap this long means meetings aren't
# being picked up (the YouTube check usually catches that much sooner)
STALE_DAYS = 35


def run_command(cmd, description, allow_fail=False):
    """Run a command and handle errors."""
    print(f"\n{'='*60}")
    print(f"📋 {description}")
    print(f"{'='*60}\n", flush=True)

    result = subprocess.run(cmd, shell=True)
    if result.returncode != 0:
        if allow_fail:
            print(f"\n⚠️  Warning: {description} failed (continuing anyway)")
            return False
        print(f"\n❌ Error in: {description}")
        sys.exit(1)
    return True


def parse_meeting_date(meeting):
    try:
        return datetime.strptime(meeting.get('date', ''), "%b %d, %Y")
    except ValueError:
        return None


def get_meetings_needing_summaries():
    """Find City Council/Housing meetings with videos but no summaries."""
    if not os.path.exists('recent_meetings.json'):
        return []

    with open('recent_meetings.json') as f:
        meetings = json.load(f)

    return [m for m in meetings if needs_summary(m)]


def needs_summary(m):
    """A City Council/Housing meeting with video and no summary yet."""
    if m.get('committeeId') not in TARGET_COMMITTEES:
        return False
    # Skip SAP (Sign Language) and special variants
    title = m.get('title', '')
    if 'SAP' in title or 'SPECIAL' in title:
        return False
    summary_file = Path(f"data/video_summaries/meeting_{m['id']}_summary.json")
    return bool(m.get('videoUrl')) and not summary_file.exists()


def backfill_meetings(limit, max_minutes):
    """Summarize older meetings from this year's archive, newest first.

    Returns (created, failed) lists of labels. Rate-limited meetings are
    retried every run; a video that is gone or has no captions is skipped at
    once; other failures are skipped after BACKFILL_MAX_ATTEMPTS tries.
    """
    import time
    from fetch_meetings import LACouncilScraper
    from parse_agendas import parse_meeting_agenda

    scraper = LACouncilScraper()
    year = datetime.now().year
    url = f"{scraper.BASE_URL}/api/v2/PublicPortal/ListArchivedMeetings?year={year}"
    archived = scraper.session.get(url, timeout=60).json()

    state = json.loads(BACKFILL_STATE_FILE.read_text()) if BACKFILL_STATE_FILE.exists() else {}
    todo = [m for m in archived
            if needs_summary(m) and state.get(str(m['id']), 0) < BACKFILL_MAX_ATTEMPTS]
    todo.sort(key=lambda m: m.get('dateTime', ''), reverse=True)
    print(f"{len(todo)} older meeting(s) still need summaries; doing up to {limit}")

    created, failed = [], []
    started = time.monotonic()
    for i, m in enumerate(todo[:limit]):
        if i:
            time.sleep(BACKFILL_PAUSE_SECONDS)
        if time.monotonic() - started > max_minutes * 60:
            print(f"⏱️  Backfill time budget of {max_minutes:g} min reached")
            break
        m['committeeName'] = scraper.get_committee_name(m.get('committeeId'), m.get('title'))
        label = f"{m['id']} {m.get('title', '')} ({m.get('date', '')})"

        # The site lists meetings by their parsed agenda
        if not Path(f"data/agendas/agenda_{m['id']}.json").exists():
            try:
                parse_meeting_agenda(scraper, m)
            except Exception as e:
                print(f"   ⚠️  Agenda parse failed: {e}")

        reason = process_meeting(m)
        if reason is None:
            created.append(label)
            state.pop(str(m['id']), None)
        else:
            failed.append(f"{label}: {reason}")
            key = str(m['id'])
            if reason == "no transcript (permanent)":
                state[key] = BACKFILL_MAX_ATTEMPTS
            elif reason != "no transcript (rate limited)":
                state[key] = state.get(key, 0) + 1
        BACKFILL_STATE_FILE.write_text(json.dumps(state, indent=2, sort_keys=True))

    return created, failed


def process_meeting(meeting):
    """Download transcript and generate summary for a single meeting.

    Returns None on success, or a short reason string on failure.
    """
    import get_transcripts
    from summarize_meeting import summarize_with_claude

    meeting_id = meeting['id']
    video_url = meeting.get('videoUrl')

    print(f"\n📋 Processing: {meeting.get('title', 'Meeting')} ({meeting.get('date', '')})")
    print(f"   Meeting ID: {meeting_id}")
    print(f"   Video: {video_url}", flush=True)

    # Step 1: Transcript (reuse a saved one if a previous run got this far)
    transcript_dir = Path('data/transcripts')
    transcript_dir.mkdir(parents=True, exist_ok=True)
    transcript_file = transcript_dir / f"meeting_{meeting_id}_transcript.txt"

    if transcript_file.exists():
        transcript = transcript_file.read_text()
        print(f"   ♻️  Using saved transcript ({len(transcript):,} chars)")
    else:
        transcript = get_transcripts.get_youtube_transcript(video_url)
        if not transcript:
            if get_transcripts.last_failure == "permanent":
                return "no transcript (permanent)"
            return "no transcript (rate limited)"
        transcript_file.write_text(transcript)
        print(f"   ✅ Saved transcript: {len(transcript):,} characters")

    # Step 2: Summary
    try:
        full_summary, newsletter_blurb = summarize_with_claude(transcript)
    except Exception as e:
        print(f"   ❌ Summarization failed: {e}")
        return f"summary failed: {e}"
    if not full_summary:
        return "summary failed: empty response"

    summary_dir = Path('data/video_summaries')
    summary_dir.mkdir(parents=True, exist_ok=True)
    summary_data = {
        'meeting_id': meeting_id,
        'summary': full_summary,
        'newsletter_blurb': newsletter_blurb,
        'video_url': video_url,
        'transcript_length': len(transcript),
    }
    with open(summary_dir / f"meeting_{meeting_id}_summary.json", 'w') as f:
        json.dump(summary_data, f, indent=2)

    with open('data/processed_meetings.txt', 'a') as f:
        f.write(f"{meeting_id}\n")

    print("   ✅ Saved summary")
    return None


def newest_summary_date():
    """Date of the most recent meeting that has a summary, or None."""
    newest = None
    for path in Path('data/video_summaries').glob('meeting_*_summary.json'):
        meeting_id = path.stem.split('_')[1]
        try:
            agenda = json.loads(Path(f"data/agendas/agenda_{meeting_id}.json").read_text())
        except (OSError, ValueError):
            continue
        value = (agenda.get('meeting') or {}).get('dateTime') or agenda.get('meeting_datetime')
        try:
            date = datetime.fromisoformat(str(value)[:10])
        except ValueError:
            continue
        newest = max(newest, date) if newest else date
    return newest


def write_step_summary(lines):
    """Append markdown to the GitHub Actions job summary, if running in CI."""
    path = os.environ.get('GITHUB_STEP_SUMMARY')
    if path:
        with open(path, 'a') as f:
            f.write("\n".join(lines) + "\n")


def main():
    parser = argparse.ArgumentParser(description="Council Reader full pipeline")
    parser.add_argument('--no-deploy', action='store_true', help="Build the site but don't deploy")
    parser.add_argument('--pdf-limit', type=int,
                        default=int(os.environ.get('PDF_LIMIT') or DEFAULT_PDF_LIMIT),
                        help=f"Max new PDF summaries per run, newest first (0 = skip). Default {DEFAULT_PDF_LIMIT}.")
    parser.add_argument('--pdf-max-minutes', type=float,
                        default=float(os.environ.get('PDF_MAX_MINUTES') or DEFAULT_PDF_MAX_MINUTES),
                        help=f"Stop starting new PDFs after this many minutes. Default {DEFAULT_PDF_MAX_MINUTES}.")
    parser.add_argument('--backfill', type=int,
                        default=int(os.environ.get('BACKFILL_LIMIT') or DEFAULT_BACKFILL_LIMIT),
                        help=f"Max older meetings from this year to summarize per run (0 = skip). Default {DEFAULT_BACKFILL_LIMIT}.")
    parser.add_argument('--backfill-max-minutes', type=float, default=DEFAULT_BACKFILL_MAX_MINUTES,
                        help=f"Stop starting backfill meetings after this many minutes. Default {DEFAULT_BACKFILL_MAX_MINUTES}.")
    args = parser.parse_args()

    ALERTS_FILE.unlink(missing_ok=True)

    print("=" * 60)
    print("Council Reader - Full Pipeline")
    print(f"Started: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print("=" * 60)

    run_command("python fetch_meetings.py", "Step 1/6: Fetching latest meetings from PrimeGov",
                allow_fail=True)
    run_command("python parse_agendas.py", "Step 2/6: Parsing meeting agendas")
    # PrimeGov has no meetings after Oct 28, 2026 (LA moved to a new system);
    # newer meetings come from the City Clerk's YouTube channel.
    run_command("python youtube_meetings.py",
                "Step 2/6: Adding meetings from the City Clerk's YouTube channel",
                allow_fail=True)

    # Step 3: meeting summaries
    print(f"\n{'='*60}")
    print("📋 Step 3/6: Generating summaries for new meetings")
    print(f"{'='*60}\n")

    meetings = get_meetings_needing_summaries()
    created, waiting, overdue = [], [], []
    if not meetings:
        print("No new meetings need summaries.")
    else:
        print(f"Found {len(meetings)} meeting(s) needing summaries:")
        for m in meetings:
            print(f"  - {m['id']}: {m.get('title', 'Meeting')} ({m.get('date', '')})")

        cutoff = datetime.now() - timedelta(days=GRACE_DAYS)
        for m in meetings:
            reason = process_meeting(m)
            label = f"{m['id']} {m.get('title', '')} ({m.get('date', '')})"
            if reason is None:
                created.append(label)
                continue
            date = parse_meeting_date(m)
            if date and date > cutoff:
                print(f"   ⏳ {reason} - meeting is recent, will retry next run")
                waiting.append(f"{label}: {reason}")
            else:
                print(f"   ❌ {reason} - meeting is past the {GRACE_DAYS}-day grace period")
                overdue.append(f"{label}: {reason}")

        print(f"\n✅ Created {len(created)} summary(ies)")

    # Step 3b: older meetings from earlier in the year
    backfilled, backfill_failed = [], []
    if args.backfill > 0:
        print(f"\n{'='*60}")
        print("📋 Step 3/6: Backfilling summaries for older meetings")
        print(f"{'='*60}\n")
        try:
            backfilled, backfill_failed = backfill_meetings(args.backfill, args.backfill_max_minutes)
        except Exception as e:
            print(f"⚠️  Backfill failed: {e}")
            backfill_failed.append(f"backfill step: {e}")

    # Step 4: PDF summaries for high-value attachments (needs council file data)
    # One-line home page headlines for meetings that don't have one yet
    run_command("python generate_headlines.py", "Step 3/6: Writing home page headlines",
                allow_fail=True)

    # Compare our vote counts with the City Clerk's records. A mismatch doesn't
    # fail the run; the workflow opens a separate issue from vote_check_alert.md.
    VOTE_REPORT_FILE.unlink(missing_ok=True)
    run_command("python vote_check.py", "Step 3/6: Checking vote counts against city records",
                allow_fail=True)

    # A new meeting may make a hand-written issue page stale; the workflow opens
    # a GitHub issue from issue_page_alert.md.
    run_command("python issue_pages.py", "Step 3/6: Checking issue pages for new mentions",
                allow_fail=True)

    run_command("python aggregate_council_files.py", "Step 4/6: Aggregating council files")
    pdf_ok = True
    if args.pdf_limit > 0:
        pdf_ok = run_command(
            f"python process_pdfs_staged.py --stage 1 --limit {args.pdf_limit} "
            f"--max-minutes {args.pdf_max_minutes:g} --yes",
            f"Step 4/6: Summarizing up to {args.pdf_limit} new PDF attachments",
            allow_fail=True,
        )
        # Re-aggregate so new PDF summaries show up on council file pages
        run_command("python aggregate_council_files.py", "Step 4/6: Re-aggregating council files")
    else:
        print("\n⏭️  Skipping PDF summaries (--pdf-limit 0)")

    # Step 5: site
    run_command("python generate_site.py", "Step 5/6: Generating site HTML")
    run_command("python generate_councilfile_pages.py", "Step 5/6: Generating council file pages")
    run_command("python generate_seo.py", "Step 5/6: Writing sitemap and robots.txt")

    # Step 6: deploy
    if args.no_deploy:
        print(f"\n⏭️  Step 6/6: Skipping deployment (--no-deploy)")
    else:
        run_command("./deploy.sh", "Step 6/6: Deploying to councilreader.com")

    # Report
    report = ["## Council Reader daily run", ""]
    report.append(f"- Meeting summaries created: {len(created)}")
    report += [f"  - {x}" for x in created]
    if waiting:
        report.append(f"- Waiting on captions (recent meetings, will retry): {len(waiting)}")
        report += [f"  - {x}" for x in waiting]
    if overdue:
        report.append(f"- **Overdue failures: {len(overdue)}**")
        report += [f"  - {x}" for x in overdue]
    if backfilled or backfill_failed:
        report.append(f"- Older meetings backfilled: {len(backfilled)}")
        report += [f"  - {x}" for x in backfilled]
    if backfill_failed:
        report.append(f"- Backfill failures (rate limits retried every run; missing videos skipped): {len(backfill_failed)}")
        report += [f"  - {x}" for x in backfill_failed]
    if VOTE_REPORT_FILE.exists():
        report.append(f"- {VOTE_REPORT_FILE.read_text().strip()}")
    else:
        report.append("- **Vote check didn't finish** (see logs)")
    if not pdf_ok:
        report.append("- **PDF summarization step failed** (see logs)")

    # Alerts from earlier steps, plus a check that meetings are still arriving
    alerts = ALERTS_FILE.read_text().strip().split("\n\n") if ALERTS_FILE.exists() else []
    alerts = [a.strip() for a in alerts if a.strip()]
    if os.environ.get('TEST_ALERT') == 'true':
        alerts.append("Test alert (run with test_alert=true). Nothing is wrong; the next normal run closes this issue.")
    newest = newest_summary_date()
    if newest and (datetime.now() - newest).days > STALE_DAYS:
        alerts.append(f"No new meeting has been summarized since {newest:%B %d, %Y} "
                      f"({(datetime.now() - newest).days} days). That's longer than a council recess.")
    if alerts:
        report.append(f"- **Alerts: {len(alerts)}**")
        report += ["  - " + a.replace("\n", "\n    ") for a in alerts]
    print("\n" + "\n".join(report))
    write_step_summary(report)
    REPORT_FILE.write_text("\n".join(report) + "\n")

    if overdue or not pdf_ok or alerts:
        print("\n❌ Pipeline finished with failures")
        return 1

    print("\n✅ PIPELINE COMPLETE!")
    return 0


if __name__ == "__main__":
    sys.exit(main())
