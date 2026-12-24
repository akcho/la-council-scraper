#!/usr/bin/env python3
"""
Write a one-line headline for each meeting summary, for the home page.

The home page lists every meeting as a link plus one line. The newsletter
blurb's first sentence is too long and dense for that, so this asks Claude
Opus (the model that writes the summaries) for a short headline and stores it as "headline" in
data/video_summaries/meeting_<id>_summary.json.

Usage:
    python generate_headlines.py                 # add missing headlines
    python generate_headlines.py --dry-run -n 15 # print 15 newest, write nothing
    python generate_headlines.py --redo          # regenerate existing ones too
"""

import argparse
import json
from datetime import datetime, timedelta
import os
import re
from pathlib import Path

from anthropic import Anthropic

MODEL = "claude-opus-5-6"
SUMMARIES_DIR = Path("data/video_summaries")
AGENDAS_DIR = Path("data/agendas")
MAX_WORDS = 16

# Acronyms most readers won't know; headlines must describe these instead
BANNED = re.compile(r"\b(LAHSA|ULA|CAO|CLA|RSO|HACLA|LAHD|ILWU|SEIU|HUD|ITA|TPS|LADOT|CD ?\d+)\b")

PROMPT = """You write the one-line headline for a Los Angeles City Council meeting. The site lists every meeting as a link ("City Council, December 15") followed by this line, and people scan the list to decide which meeting to open.

Rules:
- One sentence, {max_words} words or fewer, ending with a period.
- Start with a past-tense verb ("Rejected...", "Banned...", "Approved..."). Never start with "The City Council", "The council" or the committee's name.
- Pick the single decision that matters most to residents. Mention a second only if it is just as big and the line still fits. Never list three.
- Plain words. Do not use these acronyms: LAHSA, ULA, CAO, CLA, RSO, HACLA, LAHD, or council district numbers. Describe them instead, for example "the region's homelessness agency" (LAHSA), "the mansion tax" (Measure ULA, a tax on sales of properties over about $5 million), "rent-controlled apartments" (RSO). LA, LAPD and LAFD are fine.
- Leave out vote counts unless the item failed or the vote was close (three or more no votes).
- Say what THIS body did (voted, approved, asked for a report, sent back). Don't credit it with actions taken by other agencies or departments that it only discussed.
- State what was decided, not its consequences ("leaving residents without...") or commentary.
- Use only facts in the summary below. No opinions, no hype, no em dashes.

Reply with the headline only.

Meeting: {body}, {date}

Summary:
{summary}"""


CHECK_PROMPT = """Check this one-line headline for a {body} meeting against the meeting summary.

Headline: {headline}

It must pass both tests:
1. Every fact in it is stated in the summary.
2. Each action it describes was taken by the {body} itself at this meeting (a vote, approval, request for a report, referral), not by another agency, department or official that the meeting only discussed.

Read the summary carefully for who actually did each thing: committees often discuss or ask for reports on decisions made elsewhere.

If it passes, reply with exactly: OK
If it fails, reply with a corrected headline only, following the same style: {max_words} words or fewer, starting with a past-tense verb, no acronyms other than LA, LAPD and LAFD, no consequences or commentary.

Summary:
{summary}"""


def problems(headline, max_words=MAX_WORDS):
    """Rule violations to send back for one retry (empty if none)."""
    issues = []
    if len(headline.split()) > max_words:
        issues.append(f"it has {len(headline.split())} words; the limit is {max_words}")
    found = sorted(set(BANNED.findall(headline)))
    if found:
        issues.append("it uses " + ", ".join(found) + "; describe instead")
    if re.match(r"(?i)(the )?(la )?(city )?(council|committee)\b", headline):
        issues.append("it starts with the council or committee; start with a verb")
    return issues


# Email highlights: 2-3 bullets per meeting for the weekly email
HIGHLIGHT_WORDS = 18
HIGHLIGHT_DAYS = 30  # only recent meetings go into emails

HIGHLIGHTS_PROMPT = """You write the bullet points for one Los Angeles City Council meeting in a weekly email. Readers skim; each bullet should tell them one thing that was decided.

Rules:
- 2 or 3 bullets, most important to residents first. Use 2 when the meeting had only two real decisions.
- Each bullet is one sentence, {max_words} words or fewer, ending with a period.
- Start each with a past-tense verb ("Rejected...", "Approved...", "Sent back..."). Never start with "The City Council", "The council" or the committee's name.
- Plain words. Do not use these acronyms: LAHSA, ULA, CAO, CLA, RSO, HACLA, LAHD, TPS, LADOT, or council district numbers. Describe them instead, for example "the region's homelessness agency" (LAHSA), "the mansion tax" (Measure ULA, a tax on sales of properties over about $5 million), "rent-controlled apartments" (RSO), "the 4th District" for CD4. LA, LAPD and LAFD are fine.
- Leave out vote counts unless the item failed or the vote was close (three or more no votes).
- Say what THIS body did. Don't credit it with actions by other agencies or departments that it only discussed.
- State what was decided, not its consequences or commentary. Only facts in the summary. No hype, no em dashes.

Reply with a JSON array of strings only, like ["Approved ...", "Rejected ..."].

Meeting: {body}, {date}

Summary:
{summary}"""

CHECK_HIGHLIGHTS_PROMPT = """Check these email bullet points for a {body} meeting against the meeting summary.

Bullets:
{bullets}

Each bullet must pass both tests:
1. Every fact in it is stated in the summary.
2. The action it describes was taken by the {body} itself at this meeting (a vote, approval, request for a report, referral), not by another agency, department or official that the meeting only discussed.

Read the summary carefully for who actually did each thing.

If all pass, reply with exactly: OK
If any fail, reply with the corrected full list as a JSON array of strings only, same style: {max_words} words or fewer each, starting with a past-tense verb, no acronyms other than LA, LAPD and LAFD, no commentary.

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
    messages = [{"role": "user", "content": PROMPT.format(
        max_words=MAX_WORDS, body=body, date=date, summary=summary[:12000])}]
    headline = ""
    for _ in range(3):
        response = client.messages.create(
            model=MODEL,
            max_tokens=4000,
            output_config={"effort": "medium"},
            messages=messages,
        )
        headline = clean("".join(b.text for b in response.content if b.type == "text"))
        issues = problems(headline)
        if not issues:
            break
        messages += [{"role": "assistant", "content": headline},
                     {"role": "user", "content": "Rewrite it: " + "; ".join(issues) + ". Reply with the headline only."}]

    # Second pass: fact and attribution check against the summary
    response = client.messages.create(
        model=MODEL,
        max_tokens=8000,
        output_config={"effort": "high"},
        messages=[{"role": "user", "content": CHECK_PROMPT.format(
            body=body, headline=headline, max_words=MAX_WORDS, summary=summary[:12000])}],
    )
    verdict = clean("".join(b.text for b in response.content if b.type == "text"))
    if verdict.rstrip(".").upper() != "OK" and verdict and not problems(verdict):
        print(f"  ↪️  corrected: {headline}")
        headline = verdict
    return headline


def parse_list(text):
    """JSON array of strings from a model reply, or None."""
    m = re.search(r"\[.*\]", text, re.S)
    if not m:
        return None
    try:
        items = json.loads(m.group(0))
    except ValueError:
        return None
    if not isinstance(items, list) or not all(isinstance(i, str) for i in items):
        return None
    return [clean(i) for i in items if i.strip()]


def list_problems(items):
    if not items or not 2 <= len(items) <= 3:
        return ["give 2 or 3 bullets"]
    return [f"bullet {n}: {p}" for n, item in enumerate(items, 1)
            for p in problems(item, HIGHLIGHT_WORDS)]


def make_highlights(client, meeting_id, data):
    """2-3 fact-checked bullets of what the meeting decided, for the email."""
    body, date = meeting_info(meeting_id)
    summary = (data.get("newsletter_blurb") or "") + "\n\n" + (data.get("summary") or "")
    messages = [{"role": "user", "content": HIGHLIGHTS_PROMPT.format(
        max_words=HIGHLIGHT_WORDS, body=body, date=date, summary=summary[:12000])}]
    items = None
    for _ in range(3):
        response = client.messages.create(model=MODEL, max_tokens=4000,
                                          output_config={"effort": "medium"}, messages=messages)
        text = "".join(b.text for b in response.content if b.type == "text")
        items = parse_list(text)
        issues = list_problems(items) if items is not None else ["reply with a JSON array of strings"]
        if not issues:
            break
        messages += [{"role": "assistant", "content": text},
                     {"role": "user", "content": "Rewrite them: " + "; ".join(issues) + ". Reply with the JSON array only."}]
    if not items:
        return None

    response = client.messages.create(
        model=MODEL, max_tokens=8000, output_config={"effort": "high"},
        messages=[{"role": "user", "content": CHECK_HIGHLIGHTS_PROMPT.format(
            body=body, bullets="\n".join(f"- {i}" for i in items),
            max_words=HIGHLIGHT_WORDS, summary=summary[:12000])}])
    verdict = "".join(b.text for b in response.content if b.type == "text").strip()
    if verdict.rstrip(".").upper() != "OK":
        fixed = parse_list(verdict)
        if fixed and not list_problems(fixed):
            print(f"  ↪️  corrected: {items}")
            items = fixed
    return items


def is_recent(meeting_id, days):
    try:
        return datetime.fromisoformat(sort_key(meeting_id)[:10]) >= datetime.now() - timedelta(days=days)
    except ValueError:
        return False


def main():
    parser = argparse.ArgumentParser(description="Write one-line meeting headlines and email highlights")
    parser.add_argument("--dry-run", action="store_true", help="print, don't save")
    parser.add_argument("-n", "--limit", type=int, default=0, help="newest N only (0 = all)")
    parser.add_argument("--redo", action="store_true", help="regenerate existing headlines")
    parser.add_argument("--highlights-only", action="store_true",
                        help="only write email highlights (meetings from the last 30 days)")
    args = parser.parse_args()

    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise SystemExit("ANTHROPIC_API_KEY is not set")
    client = Anthropic()

    files = sorted(SUMMARIES_DIR.glob("meeting_*_summary.json"),
                   key=lambda p: sort_key(p.stem.split("_")[1]), reverse=True)

    # Email highlights for recent meetings that don't have them yet
    for path in files:
        meeting_id = path.stem.split("_")[1]
        data = json.loads(path.read_text())
        if (data.get("highlights") and not args.redo) or not is_recent(meeting_id, HIGHLIGHT_DAYS):
            continue
        try:
            items = make_highlights(client, meeting_id, data)
        except Exception as e:
            print(f"  ⚠️  highlights {meeting_id}: {e}")
            continue
        if not items:
            continue
        body, date = meeting_info(meeting_id)
        print(f"- {body}, {date} highlights:")
        for item in items:
            print(f"    • {item}")
        data["highlights"] = items
        path.write_text(json.dumps(data, indent=2))  # CI previews don't commit, so this is safe
    if args.highlights_only:
        return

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
        flag = f"  (still breaks rules: {'; '.join(problems(headline))})" if problems(headline) else ""
        print(f"- {body}, {date}: {headline}{flag}")
        if not args.dry_run:
            data["headline"] = headline
            path.write_text(json.dumps(data, indent=2))


if __name__ == "__main__":
    main()
