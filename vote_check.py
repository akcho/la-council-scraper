#!/usr/bin/env python3
"""
Compare the vote counts in our City Council summaries with the City Clerk's
Council Vote Search (CVVS), and write an alert when they disagree.

What it checks: every full-council count in a summary, blurb, headline or
highlight ("13-1") must be a count the city recorded at that date's meetings.
If the sentence names one agenda item ("Item 33 passed 13-1"), the count must
be recorded for that item. It can't tell when a count that did occur that day
is attached to the wrong decision, unless the item number is given.

Meetings the city hasn't listed are "not checked", not wrong. CVVS covers the
council only, so committee meetings are skipped. The city labels CVVS
unofficial, so a mismatch means "look at this", and nothing is edited.

Usage:
    python vote_check.py              # council meetings from the last 45 days
    python vote_check.py --days 365   # look further back
    python vote_check.py --dry-run    # print results, write nothing

Results are kept in data/vote_checks.json, so each mismatch is reported once.
New ones are written to vote_check_alert.md, which the daily workflow turns
into a GitHub issue.
"""

import argparse
import hashlib
import json
import re
import sys
import time
from datetime import datetime, timedelta
from html import unescape
from pathlib import Path

import requests

SEARCH_URL = "https://cityclerk.lacity.org/cvvs/search/search.cfm"
RESULTS_URL = "https://cityclerk.lacity.org/cvvs/search/results.cfm"
STATE_FILE = Path("data/vote_checks.json")
ALERT_FILE = Path("vote_check_alert.md")
REPORT_FILE = Path("vote_check_report.txt")  # one-line result for run_pipeline.py

DEFAULT_DAYS = 45
GRACE_DAYS = 2      # give the city time to finish posting before alerting
PAUSE_SECONDS = 1   # between requests
FAILURES_BEFORE_ALERT = 3

QUORUM, SEATS = 10, 15  # a full-council count adds up to between these

TALLY_RE = re.compile(
    r"(?<![\d\-–.,$/:])(\d{1,2})[-–](\d{1,2})(?![\d\-–/:%]|[.,]\d)"
    r"(?!\s*(?:percent|years?|months?|weeks?|days?|hours?|minutes?|feet|foot|miles?|"
    r"stor(?:y|ies)|units?|[ap]\.?m\b))", re.I)
ITEM_RE = re.compile(r"\bItems?\s+(?:No\.\s*)?(\d{1,3})\b(?!\s*(?:,|and|through|to|[-–&])\s*(?:and\s*)?\d)", re.I)
# "items 1–3 (11-0) and 6–8 (14-0)": ranges before a count in parentheses, or right after "items"
ITEM_RANGE_RE = re.compile(r"\b\d{1,3}[-–]\d{1,3}(?=\s*\(\d{1,2}[-–]\d)|(?<=\bitems )\d{1,3}[-–]\d{1,3}", re.I)
ANY_ITEM_RE = re.compile(r"\bItems?\s+(?:No\.\s*)?\d", re.I)


class CityDataError(Exception):
    """The city's site didn't answer, or its pages no longer look as expected."""


# --- City data ---------------------------------------------------------------

def strip_tags(html):
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", html)).split())


def parse_dates(html):
    """{'2026-12-15': form value} for every meeting date the search lists."""
    return {v[:10]: v for v in re.findall(r"(\d{4}-\d\d-\d\d 00:00:00(?:\.0)?)", html)}


def parse_results(html):
    """Return (total records, rows) from one page of search results."""
    m = re.search(r"query returned\s+([\d,]+)\s+record", html)
    if not m:
        raise CityDataError("results page has no record count")
    rows = []
    for tr in re.findall(r'<tr class="(?:even|odd)class">(.*?)</tr>', html, re.S | re.I):
        cells = [strip_tags(c) for c in re.findall(r'<td class="info">(.*?)</td>', tr, re.S | re.I)]
        if len(cells) < 6 or not (cells[3].isdigit() and cells[4].isdigit()):
            raise CityDataError("results row has an unexpected layout")
        vote_id = re.search(r"voteid=(\d+)", tr)
        rows.append({
            "id": vote_id.group(1) if vote_id else None,
            "date": datetime.strptime(cells[0], "%m/%d/%Y").strftime("%Y-%m-%d"),
            "item": cells[1],
            "file": cells[2].split()[0] if cells[2] else "",
            "ayes": int(cells[3]),
            "noes": int(cells[4]),
        })
    return int(m.group(1).replace(",", "")), rows


class CityVotes:
    def __init__(self):
        self.session = requests.Session()
        self.session.headers["User-Agent"] = "CouncilReader/1.0 (+https://councilreader.com)"
        self.dates = parse_dates(self._request("GET", SEARCH_URL))
        if not self.dates:
            raise CityDataError("search page lists no meeting dates")

    def _request(self, method, url, **kwargs):
        for attempt in range(3):
            try:
                r = self.session.request(method, url, timeout=60, **kwargs)
                r.raise_for_status()
                return r.text
            except requests.RequestException as e:
                error = e
                time.sleep(5 * (attempt + 1))
        raise CityDataError(f"{method} {url} failed: {error}")

    def votes(self, date):
        """All recorded votes on a listed date, from every results page (50 rows each)."""
        form = {
            "sessiondate": self.dates[date], "startdate": "", "enddate": "",
            "type": "'All'", "cfn": "", "relevant_cd": "'All'", "member_new": "'All'",
            "member_old": "'All'", "vote": "'All'", "description": "",
        }
        rows, page = [], 1
        while True:
            time.sleep(PAUSE_SECONDS)
            params = {"page": page} if page > 1 else None
            total, new = parse_results(self._request("POST", RESULTS_URL, data=form, params=params))
            seen = {r["id"] for r in rows}
            fresh = [r for r in new if r["id"] not in seen]
            rows += fresh
            if len(rows) >= total:
                break
            if not fresh:
                raise CityDataError(f"{date}: got {len(rows)} of {total} records")
            page += 1
        if any(r["date"] != date for r in rows):
            raise CityDataError(f"{date}: results include other dates")
        return rows


# --- Our summaries -----------------------------------------------------------

def text_fields(value):
    """Every string in a summary's text fields (highlights may be a list)."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, list):
        return [s for v in value for s in text_fields(v)]
    return []


def find_tallies(texts):
    """[(ayes, noes, item number or None, sentence)] for full-council counts."""
    found, seen = [], set()
    for text in texts:
        # "No. 5" and initials would split badly, but only the quoted text suffers
        for sentence in re.split(r"\n+|(?<=[.!?][\"”])\s+|(?<=[.!?])\s+(?=[A-Z\"“*-])", text):
            tallies = [(int(m[1]), int(m[2])) for m in TALLY_RE.finditer(ITEM_RANGE_RE.sub("", sentence))]
            tallies = [t for t in tallies if QUORUM <= sum(t) <= SEATS]
            items = ITEM_RE.findall(sentence)
            one_item = (len(items) == 1 and len(ANY_ITEM_RE.findall(sentence)) == 1
                        and len(tallies) == 1)
            for ayes, noes in tallies:
                item = items[0] if one_item else None
                if (ayes, noes, item) not in seen:
                    seen.add((ayes, noes, item))
                    found.append((ayes, noes, item, sentence.strip(" *-")))
    return found


def compare(tallies, votes):
    """Return a list of mismatches (dicts) between our counts and the city's."""
    def recorded(rows):
        return {tuple(sorted((r["ayes"], r["noes"]))) for r in rows}

    def show(rows):
        counts = sorted({(r["ayes"], r["noes"]) for r in rows}, key=lambda t: (-t[1], -t[0]))
        return ", ".join(f"{a}-{n}" for a, n in counts)

    problems = []
    for ayes, noes, item, sentence in tallies:
        rows, scope = votes, "that day"
        if item:
            # Regular and special agendas both have an item 3 ("3" and "3SP")
            item_rows = [r for r in votes if re.sub(r"\D", "", r["item"]) == item]
            if item_rows:
                rows, scope = item_rows, f"for item {item}"
        # Either order: "rejected 13-1" may be recorded as 1 aye, 13 noes
        if tuple(sorted((ayes, noes))) not in recorded(rows):
            problems.append({"ours": f"{ayes}-{noes}", "city": f"{show(rows)} ({scope})",
                             "sentence": sentence})
    return problems


NUMBER_WORDS = ("no", "one", "two", "three", "four", "five", "six", "seven",
                "eight", "nine", "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen")


def announced(ours, meeting_id):
    """Whether the meeting's captions have the clerk reading out this count.

    Captions usually spell "ayes" as "eyes". Returns None without a transcript.
    """
    path = Path(f"data/transcripts/meeting_{meeting_id}_transcript.txt")
    if not path.exists():
        return None
    text = " ".join(path.read_text().split())
    ayes, noes = (int(n) for n in ours.split("-"))
    said = rf"\b(?:{ayes}|{NUMBER_WORDS[ayes]}) (?:ayes|eyes|eye|yeses)\b"
    no_word = r"(?:nos?|noes|nose|nays?)\b"
    if noes:
        said += rf"[,.]? (?:and )?(?:{noes}|{NUMBER_WORDS[noes]}) {no_word}"
    else:
        said += rf"(?![,.]? (?:and )?(?:\d+|{'|'.join(NUMBER_WORDS[1:8])}) {no_word})"
    return bool(re.search(said, text, re.I))


def council_meetings(since):
    """[(date, meeting id, summary data)] for council meetings, newest first."""
    out = []
    for path in Path("data/video_summaries").glob("meeting_*_summary.json"):
        meeting_id = path.stem.split("_")[1]
        try:
            agenda = json.loads(Path(f"data/agendas/agenda_{meeting_id}.json").read_text())
        except (OSError, ValueError):
            continue
        meeting = agenda.get("meeting") or {}
        date = str(meeting.get("dateTime") or agenda.get("meeting_datetime") or "")[:10]
        if meeting.get("committeeId") == 1 and date >= since:
            out.append((date, meeting_id, json.loads(path.read_text())))
    return sorted(out, reverse=True, key=lambda m: m[:2])


# --- Run ---------------------------------------------------------------------

def alert_text(new):
    lines = ["A vote count on Council Reader doesn't match the city's records.", ""]
    for date, meeting_id, problems in new:
        day = datetime.strptime(date, "%Y-%m-%d")
        lines.append(f"### [{day:%B} {day.day}, {day.year}](https://councilreader.com/meetings/{meeting_id}.html)")
        for p in problems:
            lines += [f"- We say **{p['ours']}**. The city lists {p['city']}.", f"  > {p['sentence']}"]
            if p.get("announced") is not None:
                lines += ["", "  " + ("The clerk did read out this count at some point in the meeting, so our summary "
                                      "may match what was said and the city's record may differ."
                                      if p["announced"] else
                                      "This count wasn't found in the meeting's captions, so our summary may be wrong.")]
        lines += [f"- To fix: `data/video_summaries/meeting_{meeting_id}_summary.json`", ""]
    lines.append(f"Check against the city's [vote search]({SEARCH_URL}) or the meeting video. "
                 "The city calls its data unofficial, so it could be the one that's wrong; "
                 "if so, just close this issue. Each mismatch is reported once.")
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description="Check vote counts against the City Clerk's records")
    parser.add_argument("--days", type=int, default=DEFAULT_DAYS)
    parser.add_argument("--dry-run", action="store_true", help="Print results, write nothing")
    args = parser.parse_args()

    if not args.dry_run:
        ALERT_FILE.unlink(missing_ok=True)
        REPORT_FILE.unlink(missing_ok=True)
    state = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}
    checks = state.setdefault("meetings", {})
    now = datetime.now()
    since = (now - timedelta(days=args.days)).strftime("%Y-%m-%d")
    settled = (now - timedelta(days=GRACE_DAYS)).strftime("%Y-%m-%d")

    counts = {"match": 0, "mismatch": 0, "not checked": 0, "no counts": 0}
    new, error, cache, city = [], None, {}, None
    try:
        for date, meeting_id, data in council_meetings(since):
            texts = [s for k in ("summary", "newsletter_blurb", "headline", "highlights")
                     for s in text_fields(data.get(k))]
            digest = hashlib.sha256("\n".join(texts).encode()).hexdigest()[:12]
            old = checks.get(meeting_id, {})
            if old.get("status") in ("match", "no counts") and old.get("text") == digest:
                counts[old["status"]] += 1
                continue

            tallies = find_tallies(texts)
            problems = []
            if not tallies:
                status = "no counts"
            else:
                city = city or CityVotes()
                if date not in city.dates:
                    status = "not checked"
                else:
                    if date not in cache:
                        cache[date] = city.votes(date)
                    problems = compare(tallies, cache[date])
                    status = "mismatch" if problems else "match"
                    for p in problems:
                        p["announced"] = announced(p["ours"], meeting_id)
                    if problems and date > settled:
                        status, problems = "not checked", []  # city may still be posting

            counts[status] += 1
            print(f"{date} {meeting_id}: {status} ({len(tallies)} counts)")
            for p in problems:
                print(f"    ours {p['ours']}, city {p['city']}: {p['sentence'][:200]}"
                      f" [read aloud: {p['announced']}]")
            reported = set(old.get("reported", []))
            unreported = [p for p in problems if f"{p['ours']} {p['city']}" not in reported]
            if unreported:
                new.append((date, meeting_id, unreported))
            entry = {"date": date, "status": status, "text": digest}
            reported |= {f"{p['ours']} {p['city']}" for p in unreported}
            if reported:
                entry["reported"] = sorted(reported)
            checks[meeting_id] = entry
    except CityDataError as e:
        error = str(e)
        print(f"⚠️  Couldn't check against the city's records: {error}")

    report = (f"Vote counts vs. city records (last {args.days} days): {counts['match']} match, "
              f"{counts['mismatch']} mismatch, {counts['not checked']} not checked")
    if error:
        report += f"; stopped early: {error}"
    print(report)
    if args.dry_run:
        return 1 if error else 0

    state["failures"] = state.get("failures", 0) + 1 if error else 0
    STATE_FILE.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n")
    REPORT_FILE.write_text(report + "\n")
    alert = alert_text(new) if new else ""
    if state["failures"] == FAILURES_BEFORE_ALERT:
        alert += (f"\nThe vote check has failed {FAILURES_BEFORE_ALERT} days in a row, so new "
                  f"summaries aren't being checked: {error}\n")
    if alert:
        ALERT_FILE.write_text(alert)
    return 1 if error else 0


if __name__ == "__main__":
    sys.exit(main())
