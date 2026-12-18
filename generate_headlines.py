#!/usr/bin/env python3
"""
Write a one-line headline for each meeting summary, for the home page.

The home page lists every meeting as a link plus one line. The newsletter
blurb's first sentence is too long and dense for that, so this asks Claude
Haiku for a short headline and stores it as "headline" in
data/video_summaries/meeting_<id>_summary.json.

Usage:
    python generate_headlines.py                 # add missing headlines
    python generate_headlines.py --dry-run -n 15 # print 15 newest, write nothing
    python generate_headlines.py --redo          # regenerate existing ones too
"""

import argparse
import json
import os
import re
from pathlib import Path

from anthropic import Anthropic

MODEL = "claude-haiku-5-5"
SUMMARIES_DIR = Path("data/video_summaries")
AGENDAS_DIR = Path("data/agendas")
MAX_WORDS = 20

PROMPT = """You write the one-line headline for a Los Angeles City Council meeting on a site that lists every meeting as a link ("City Council, December 15") followed by this one line. People scan the list to decide which meeting to open.

Rules:
- One sentence, {max_words} words or fewer, ending with a period.
- Start with a past-tense verb ("Rejected...", "Voted to...", "Approved..."). Never start with "The City Council", "The council" or the committee's name: the link already says who met.
- Lead with the decision that matters most to residents. If the meeting has two big items, you may join them with "and"; don't list three.
- Plain words a busy resident understands. Spell out or avoid acronyms other than LA, LAPD and LAFD (say "the county's homeless services agency" or "the homelessness agency" rather than LAHSA; "the housing sales tax" or "Measure ULA's transfer tax" rather than ULA alone).
- Include a vote count only when it's notable (close, or a rejection).
- Use only facts in the summary below. No opinions, no hype, no em dashes.

Reply with the headline only.

Meeting: {body}, {date}

Summary:
{summary}"""


def meeting_info(meeting_id):
    """(body, date) from the meeting's agenda file, for the prompt."""
    try:
        agenda = json.loads((AGENDAS_DIR / f"agenda_{meeting_id}.json").read_text())
    except (OSError, ValueError):
        return "City Council", ""
    m = agenda.get("meeting") or {}
    body = m.get("committeeName") or "City Council"
    date = m.get("date") or (agenda.get("meeting_datetime") or "")[:10]
    return body.replace(" Meeting", ""), date


def sort_key(meeting_id):
    """ISO date-time of the meeting, for newest-first ordering."""
    try:
        agenda = json.loads((AGENDAS_DIR / f"agenda_{meeting_id}.json").read_text())
    except (OSError, ValueError):
        return ""
    return (agenda.get("meeting") or {}).get("dateTime") or agenda.get("meeting_datetime") or ""


def clean(text):
    text = text.strip().strip('"').strip()
    text = text.replace("\u2014", ",").replace(" -- ", ", ")
    return re.sub(r"\s+", " ", text)


def make_headline(client, meeting_id, data):
    body, date = meeting_info(meeting_id)
    summary = (data.get("newsletter_blurb") or "") + "\n\n" + (data.get("summary") or "")
    response = client.messages.create(
        model=MODEL,
        max_tokens=200,
        thinking={"type": "disabled"},
        output_config={"effort": "low"},
        messages=[{"role": "user", "content": PROMPT.format(
            max_words=MAX_WORDS, body=body, date=date, summary=summary[:12000])}],
    )
    text = "".join(b.text for b in response.content if b.type == "text")
    return clean(text)


def main():
    parser = argparse.ArgumentParser(description="Write one-line meeting headlines")
    parser.add_argument("--dry-run", action="store_true", help="print, don't save")
    parser.add_argument("-n", "--limit", type=int, default=0, help="newest N only (0 = all)")
    parser.add_argument("--redo", action="store_true", help="regenerate existing headlines")
    args = parser.parse_args()

    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise SystemExit("ANTHROPIC_API_KEY is not set")
    client = Anthropic()

    files = sorted(SUMMARIES_DIR.glob("meeting_*_summary.json"),
                   key=lambda p: sort_key(p.stem.split("_")[1]), reverse=True)
    todo = []
    for path in files:
        data = json.loads(path.read_text())
        if data.get("headline") and not args.redo:
            continue
        todo.append((path, data))
    if args.limit:
        todo = todo[:args.limit]
    print(f"Writing {len(todo)} headline(s)")

    for path, data in todo:
        meeting_id = path.stem.split("_")[1]
        try:
            headline = make_headline(client, meeting_id, data)
        except Exception as e:
            print(f"  ⚠️  {meeting_id}: {e}")
            continue
        body, date = meeting_info(meeting_id)
        words = len(headline.split())
        flag = "  (long)" if words > MAX_WORDS + 3 else ""
        print(f"- {body}, {date}: {headline}{flag}")
        if not args.dry_run:
            data["headline"] = headline
            path.write_text(json.dumps(data, indent=2))


if __name__ == "__main__":
    main()
