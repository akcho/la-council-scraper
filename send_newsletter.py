#!/usr/bin/env python3
"""
Weekly Council Reader email, sent through Buttondown.

Includes every summarized meeting that hasn't been in an email yet (newest
meetings from the last two weeks only, so a first run doesn't send the whole
archive): 2-3 fact-checked bullets of what it decided and a link to the full page. Weeks with
no new meetings (recess) send nothing.

Usage:
    python send_newsletter.py --preview   # print the email, send nothing
    python send_newsletter.py --draft     # save it as a draft in Buttondown
    python send_newsletter.py --send      # send it to subscribers

Needs BUTTONDOWN_API_KEY (Buttondown: Settings > API) for --draft and --send.
data/newsletter_state.json records meetings already emailed (a saved draft
counts), and holds "start_date" (no emails before it) and "relaunch" (a
one-time first issue with its own subject, intro and start date).
"""

import argparse
import json
import os
from datetime import datetime, timedelta
from pathlib import Path

import requests

BUTTONDOWN_API_URL = "https://api.buttondown.com/v1/emails"
SITE_URL = "https://councilreader.com"
SUMMARIES_DIR = Path("data/video_summaries")
AGENDAS_DIR = Path("data/agendas")
STATE_FILE = Path("data/newsletter_state.json")
LOOKBACK_DAYS = 14
TARGET_COMMITTEES = {1, 104}


def meeting_details(meeting_id):
    """(date, body name, committee id) from the meeting's agenda file."""
    try:
        agenda = json.loads((AGENDAS_DIR / f"agenda_{meeting_id}.json").read_text())
    except (OSError, ValueError):
        return None
    meta = agenda.get("meeting") or {}
    value = meta.get("dateTime") or agenda.get("meeting_datetime")
    try:
        date = datetime.fromisoformat(str(value)[:19])
    except ValueError:
        return None
    committee_id = meta.get("committeeId", 1)
    body = "City Council" if committee_id == 1 else (meta.get("committeeName") or "Committee")
    return date, body, committee_id


def new_meetings(state, since=None):
    """Summarized meetings not yet emailed, oldest first: from `since` if given,
    otherwise from the last LOOKBACK_DAYS."""
    sent = set(state.get("sent", []))
    cutoff = since or datetime.now() - timedelta(days=LOOKBACK_DAYS)
    meetings = []
    for path in SUMMARIES_DIR.glob("meeting_*_summary.json"):
        meeting_id = path.stem.split("_")[1]
        if meeting_id in sent:
            continue
        details = meeting_details(meeting_id)
        if not details:
            continue
        date, body, committee_id = details
        if date < cutoff or committee_id not in TARGET_COMMITTEES:
            continue
        data = json.loads(path.read_text())
        meetings.append({
            "id": meeting_id,
            "date": date,
            "body": body,
            "headline": (data.get("headline") or "").strip(),
            "blurb": (data.get("newsletter_blurb") or "").strip(),
            "highlights": data.get("highlights") or [],
        })
    # Oldest first reads like the week happened; Council before committees on a day
    meetings.sort(key=lambda m: (m["date"].date(), m["body"] != "City Council"))
    return meetings


def compose(meetings, intro=None, subject=None, outro=None, bullets_for=None):
    """(subject, markdown body) for the email. The rest is used once, for the
    relaunch issue: `intro` goes above the meetings, `outro` below them, and
    `bullets_for` replaces a meeting's bullets ({meeting id: [bullets]})."""
    first, last = meetings[0]["date"], meetings[-1]["date"]
    if first.date() == last.date():
        span = f"{first:%B} {first.day}"
    elif first.month == last.month:
        span = f"{first:%B} {first.day} to {last.day}"
    else:
        span = f"{first:%B} {first.day} to {last:%B} {last.day}"
    subject = subject or f"LA City Council, {span}"

    parts = [intro.strip(), ""] if intro else []
    for m in meetings:
        d = m["date"]
        parts.append(f"## {m['body']}, {d:%A}, {d:%B} {d.day}")
        parts.append("")
        # Fact-checked bullets (generate_headlines.py); the headline if there are none
        bullets = (bullets_for or {}).get(m["id"]) or m["highlights"] or ([m["headline"]] if m["headline"] else [])
        if bullets:
            parts += [f"- {b}" for b in bullets]
        elif m["blurb"]:
            parts.append(m["blurb"])
        parts.append("")
        parts.append(f"[Full summary]({SITE_URL}/meetings/{m['id']}.html)")
        parts.append("")
    if outro:
        parts += [outro.strip(), ""]
    parts.append(f"Summaries are written by AI from the City Clerk's meeting videos. "
                 f"Every meeting is at [councilreader.com]({SITE_URL}).")
    return subject, "\n".join(parts)


def post_to_buttondown(subject, body, send):
    key = os.environ.get("BUTTONDOWN_API_KEY")
    if not key:
        raise SystemExit("BUTTONDOWN_API_KEY is not set")
    response = requests.post(
        BUTTONDOWN_API_URL,
        headers={"Authorization": f"Token {key}", "Content-Type": "application/json"},
        json={"subject": subject, "body": body, "status": "about_to_send" if send else "draft"},
        timeout=60,
    )
    if response.status_code >= 400:
        raise SystemExit(f"Buttondown API error {response.status_code}: {response.text[:500]}")
    return response.json()


def main():
    parser = argparse.ArgumentParser(description="Weekly Council Reader email")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preview", action="store_true", help="print only")
    mode.add_argument("--draft", action="store_true", help="save as a Buttondown draft")
    mode.add_argument("--send", action="store_true", help="send to subscribers")
    args = parser.parse_args()

    state = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {"sent": []}

    # No emails before the launch date (previews still work)
    start = state.get("start_date")
    if start and datetime.now().date() < datetime.fromisoformat(start).date() and not args.preview:
        print(f"The weekly email starts {start}; nothing sent.")
        return

    # The first issue is a one-time relaunch issue: its own intro and subject,
    # covering meetings back to relaunch["since"]
    relaunch = state.get("relaunch") if not state.get("relaunch_done") else None
    since = datetime.fromisoformat(relaunch["since"]) if relaunch else None
    meetings = new_meetings(state, since)
    if not meetings:
        print("No new meetings since the last email; nothing to send.")
        return

    subject, body = compose(meetings, intro=relaunch and relaunch.get("intro"),
                            subject=relaunch and relaunch.get("subject"),
                            outro=relaunch and relaunch.get("outro"),
                            bullets_for=relaunch and relaunch.get("bullets"))
    print(f"Subject: {subject}\n\n{body}")
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a") as f:
            f.write(f"## Weekly email ({'preview' if args.preview else 'draft' if args.draft else 'sent'})\n\n"
                    f"**{subject}**\n\n{body}\n")

    if args.preview:
        return
    if not os.environ.get("BUTTONDOWN_API_KEY"):
        print("::warning::BUTTONDOWN_API_KEY isn't set yet, so the email wasn't saved or sent.")
        return

    result = post_to_buttondown(subject, body, send=args.send)
    print(f"\n{'Sent' if args.send else 'Saved as a draft'} in Buttondown (email {result.get('id', '?')})")

    # Record what went out. A draft counts: it's handed to Buttondown for review
    # and sending, and next week's email shouldn't repeat it.
    state["sent"] = sorted(set(state.get("sent", [])) | {m["id"] for m in meetings})
    state["last_sent"] = datetime.now().strftime("%Y-%m-%d")
    if relaunch:
        state["relaunch_done"] = True
    STATE_FILE.write_text(json.dumps(state, indent=2) + "\n")


if __name__ == "__main__":
    main()
