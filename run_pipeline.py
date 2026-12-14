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

    needs_summary = []
    for m in meetings:
        if m.get('committeeId') not in TARGET_COMMITTEES:
            continue
        # Skip SAP (Sign Language) and special variants
        title = m.get('title', '')
        if 'SAP' in title or 'SPECIAL' in title:
            continue

        has_video = bool(m.get('videoUrl'))
        summary_file = Path(f"data/video_summaries/meeting_{m['id']}_summary.json")
        if has_video and not summary_file.exists():
            needs_summary.append(m)

    return needs_summary


def process_meeting(meeting):
    """Download transcript and generate summary for a single meeting.

    Returns None on success, or a short reason string on failure.
    """
    from get_transcripts import get_youtube_transcript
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
        transcript = get_youtube_transcript(video_url)
        if not transcript:
            return "no transcript"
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
    args = parser.parse_args()

    print("=" * 60)
    print("Council Reader - Full Pipeline")
    print(f"Started: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print("=" * 60)

    run_command("python fetch_meetings.py", "Step 1/6: Fetching latest meetings from PrimeGov")
    run_command("python parse_agendas.py", "Step 2/6: Parsing meeting agendas")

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

    # Step 4: PDF summaries for high-value attachments (needs council file data)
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
    if not pdf_ok:
        report.append("- **PDF summarization step failed** (see logs)")
    print("\n" + "\n".join(report))
    write_step_summary(report)

    if overdue or not pdf_ok:
        print("\n❌ Pipeline finished with failures")
        return 1

    print("\n✅ PIPELINE COMPLETE!")
    return 0


if __name__ == "__main__":
    sys.exit(main())
