#!/usr/bin/env python3
"""
Find recent council meetings from the City Clerk's YouTube channel.

LA moved council agendas from PrimeGov to a new Legislative Management System
(lms.lacity.gov) in late October 2026. That site disallows automated access,
so PrimeGov lists no meetings after Oct 28, 2026. The Clerk still posts every
meeting to YouTube with titles like "City Council — Dec 15, 2026 — English",
so this script uses those videos as the meeting list.

For each new meeting it adds an entry to recent_meetings.json (so the pipeline
summarizes it) and writes an agenda file with no agenda items (so the site
lists it). Meeting IDs are built from the date, e.g. 202612151 for the first
City Council meeting on Dec 15, 2026; PrimeGov IDs are far smaller, so the two
never collide.

Usage:
    python youtube_meetings.py            # add new meetings
    python youtube_meetings.py --dry-run  # just print what it finds
"""

import argparse
import json
import os
import re
import subprocess
import urllib.request
from datetime import datetime
from pathlib import Path

CHANNEL_ID = "UCiD3DsyCA0r9oIF4dKlLdNQ"  # @LACityClerk
CHANNEL_URL = f"https://www.youtube.com/channel/{CHANNEL_ID}"
RSS_URL = f"https://www.youtube.com/feeds/videos.xml?channel_id={CHANNEL_ID}"

# Only meetings from PrimeGov's last days on; earlier ones come from PrimeGov.
# PrimeGov's Oct 27-28 entries have no video, so start there.
START_DATE = datetime(2026, 10, 27)

# Video title prefix -> (committeeId, committeeName, ID digit). The Housing and
# Homelessness Committee (PrimeGov 104) was split in two; both show under 104.
BODIES = {
    "City Council": (1, "City Council Meeting", 1),
    "Housing and Homelessness Committee": (104, "Housing and Homelessness Committee", 5),
    "Housing Committee": (104, "Housing Committee", 5),
    "Homelessness and Health Committee": (104, "Homelessness and Health Committee", 7),
}

# "City Council — Dec 15, 2026 — English" (dash may be an em or en dash or hyphen)
TITLE_RE = re.compile(
    r"^(?P<body>.+?)\s+[—–-]\s+(?P<date>[A-Z][a-z]+\.? \d{1,2}, \d{4})\s+[—–-]\s+English\d?\s*$"
)

RECENT_MEETINGS_FILE = Path("recent_meetings.json")
# Problems for run_pipeline.py to report (and fail the run on)
ALERTS_FILE = Path("pipeline_alerts.txt")

# Videos that look like a target meeting but whose title we can't parse
WATCH_WORDS = re.compile(r"city council|housing|homeless", re.I)
# Other-language and sign-language versions are posted separately; ignore them
OTHER_VERSIONS = re.compile(
    r"spanish|español|korean|chinese|mandarin|cantonese|armenian|tagalog|vietnamese|"
    r"japanese|russian|farsi|persian|thai|khmer|\bsap\b|\basl\b|sign language", re.I)
AGENDAS_DIR = Path("data/agendas")


def list_channel_videos(limit=300):
    """Return [(video_id, title)] newest first.

    Uses yt-dlp (through YT_PROXY when set, since YouTube blocks datacenter
    IPs) on the channel's videos and live tabs, and falls back to the RSS
    feed (last 15 uploads) if that fails.
    """
    videos, seen = [], set()
    proxy = os.environ.get("YT_PROXY")
    for tab in ("videos", "streams"):
        cmd = ["yt-dlp", "--flat-playlist", "--playlist-end", str(limit),
               "--print", "%(id)s\t%(title)s"]
        if proxy:
            cmd += ["--proxy", proxy]
        try:
            out = subprocess.run(cmd + [f"{CHANNEL_URL}/{tab}"], capture_output=True,
                                 text=True, timeout=300)
        except Exception as e:
            print(f"⚠️  yt-dlp listing of /{tab} failed: {e}")
            continue
        if out.returncode != 0:
            print(f"⚠️  yt-dlp listing of /{tab} failed: {out.stderr.strip()[-300:]}")
        for line in out.stdout.splitlines():
            vid, _, title = line.partition("\t")
            if vid and vid not in seen:
                seen.add(vid)
                videos.append((vid, title))

    if not videos:
        print("⚠️  Falling back to the channel RSS feed (last 15 uploads)")
        with urllib.request.urlopen(RSS_URL, timeout=30) as r:
            xml = r.read().decode("utf-8")
        ids = re.findall(r"<yt:videoId>([^<]+)</yt:videoId>", xml)
        titles = re.findall(r"<media:title>([^<]*)</media:title>", xml)
        videos = list(zip(ids, (_unescape(t) for t in titles)))
    return videos


def _unescape(s):
    return (s.replace("&amp;", "&").replace("&quot;", '"')
             .replace("&#39;", "'").replace("&lt;", "<").replace("&gt;", ">"))


def parse_title(title):
    """Return (committeeId, committeeName, date) for a target meeting, else None."""
    m = TITLE_RE.match(title.strip())
    if not m or m["body"] not in BODIES:
        return None
    raw = m["date"].replace(".", "").replace("Sept ", "Sep ")
    for fmt in ("%b %d, %Y", "%B %d, %Y"):
        try:
            date = datetime.strptime(raw, fmt)
            break
        except ValueError:
            continue
    else:
        return None
    return BODIES[m["body"]] + (date,)


def find_meetings(videos):
    """Turn channel videos into meeting dicts, oldest first."""
    found = []
    for vid, title in videos:
        parsed = parse_title(title)
        if not parsed:
            continue
        committee_id, committee_name, digit, date = parsed
        if date < START_DATE:
            continue
        found.append((date, digit, committee_id, committee_name, vid, title))

    found.sort(key=lambda x: (x[0], x[1], x[4]))
    meetings, per_day = [], {}
    for date, digit, committee_id, committee_name, vid, title in found:
        # A second meeting of the same body on one day gets the next digit
        key = (date, digit)
        per_day[key] = per_day.get(key, 0) + 1
        meeting_id = int(date.strftime("%Y%m%d")) * 10 + digit + per_day[key] - 1
        name = "City Council Meeting" if committee_id == 1 else committee_name
        meetings.append({
            "id": meeting_id,
            "title": name,
            "name": name,
            "committeeId": committee_id,
            "committeeName": committee_name,
            "date": date.strftime("%b %d, %Y"),
            "dateTime": date.strftime("%Y-%m-%dT10:00:00"),
            "videoUrl": f"https://youtube.com/watch?v={vid}",
            "source": "youtube",
            "youtubeTitle": title,
        })
    return meetings


def title_date(title):
    """Any meeting date in a title: 'Dec 15, 2026', 'December 15, 2026' or '12/15/26'."""
    m = re.search(r"([A-Z][a-z]+)\.? (\d{1,2}), (\d{4})", title)
    if m:
        for fmt in ("%b %d %Y", "%B %d %Y"):
            try:
                return datetime.strptime(f"{m[1].replace('Sept', 'Sep')} {m[2]} {m[3]}", fmt)
            except ValueError:
                pass
    m = re.search(r"\b(\d{1,2})[/-](\d{1,2})[/-](\d{2}|\d{4})\b", title)
    if m:
        year = int(m[3]) + (2000 if len(m[3]) == 2 and int(m[3]) < 70 else 1900 if len(m[3]) == 2 else 0)
        try:
            return datetime(year, int(m[1]), int(m[2]))
        except ValueError:
            pass
    return None


def unrecognized(videos):
    """Recent council/housing/homelessness videos that parse_title doesn't match.

    These mean the Clerk changed its title format or added a meeting type,
    and the site would silently stop picking up meetings.
    """
    missed = []
    for vid, title in videos:
        if not WATCH_WORDS.search(title) or OTHER_VERSIONS.search(title) or parse_title(title):
            continue
        date = title_date(title)
        if date and date >= START_DATE:
            missed.append(f"{title} (https://youtube.com/watch?v={vid})")
    return missed


def add_alert(message):
    with ALERTS_FILE.open("a") as f:
        f.write(message.strip() + "\n\n")  # blank line separates alerts


def write_agenda(meeting):
    """Agenda file with no items, so the site lists the meeting."""
    path = AGENDAS_DIR / f"agenda_{meeting['id']}.json"
    if path.exists():
        return False
    AGENDAS_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "meeting_id": meeting["id"],
        "template_id": None,
        "parsed_at": datetime.now().isoformat(),
        "portal_url": "",
        "sections": [],
        "total_items": 0,
        "total_sections": 0,
        "meeting_datetime": meeting["dateTime"],
        "video_url": meeting["videoUrl"],
        "source": "youtube",
        "meeting": {k: meeting[k] for k in
                    ("id", "name", "title", "committeeId", "committeeName",
                     "date", "dateTime", "videoUrl")},
    }, indent=2))
    return True


def merge_into_recent(meetings):
    """Add meetings to recent_meetings.json (rewritten by fetch_meetings.py)."""
    existing = json.loads(RECENT_MEETINGS_FILE.read_text()) if RECENT_MEETINGS_FILE.exists() else []
    ids = {m.get("id") for m in existing}
    added = [m for m in meetings if m["id"] not in ids]
    RECENT_MEETINGS_FILE.write_text(json.dumps(existing + added, indent=2))
    return added


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--limit", type=int, default=300, help="Videos to scan per channel tab")
    args = parser.parse_args()

    videos = list_channel_videos(args.limit)
    print(f"Scanned {len(videos)} channel video(s)")
    if not videos:
        add_alert("Couldn't list the City Clerk's YouTube channel, so no new meetings were found.")
    missed = unrecognized(videos)
    if missed:
        print(f"⚠️  {len(missed)} meeting video(s) with a title format the pipeline doesn't recognize:")
        for t in missed:
            print(f"  - {t}")
        add_alert("The City Clerk's YouTube channel has meeting videos the pipeline doesn't recognize "
                  "(new title format or meeting type), so they aren't on the site:\n"
                  + "\n".join(f"  - {t}" for t in missed))
    meetings = find_meetings(videos)
    print(f"Found {len(meetings)} target meeting(s) since {START_DATE:%b %d, %Y}:")
    for m in meetings:
        print(f"  - {m['id']}: {m['title']} ({m['date']}) {m['videoUrl']}")
    if args.dry_run:
        return

    new_agendas = sum(write_agenda(m) for m in meetings)
    added = merge_into_recent(meetings)
    print(f"Wrote {new_agendas} new agenda file(s); added {len(added)} meeting(s) to {RECENT_MEETINGS_FILE}")


if __name__ == "__main__":
    main()
