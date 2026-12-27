#!/usr/bin/env python3
"""
Flag issue pages (like mansion-tax.html) that a new meeting may have made stale.

Issue pages are written and updated by hand: each says where one issue stands
now. When a newly summarized meeting mentions the issue, this writes
issue_page_alert.md, and the daily workflow opens a GitHub issue from it. Each
meeting is reported once per page.

After updating a page, change its "updated" date in data/issue_pages.json.

Usage:
    python issue_pages.py            # check for new mentions
    python issue_pages.py --seed     # mark all current meetings as seen
"""

import argparse
import json
import re
from pathlib import Path

PAGES_FILE = Path("data/issue_pages.json")
SUMMARIES_DIR = Path("data/video_summaries")
ALERT_FILE = Path("issue_page_alert.md")


def mentions(pattern):
    """{meeting id: sentences that mention the issue}"""
    found = {}
    for path in sorted(SUMMARIES_DIR.glob("meeting_*_summary.json")):
        text = json.loads(path.read_text()).get("summary") or ""
        hits = [s.strip(" *-") for s in re.split(r"\n+|(?<=[.!?])\s+(?=[A-Z\"“*-])", text)
                if re.search(pattern, s, re.I)]
        if hits:
            found[path.stem.split("_")[1]] = hits
    return found


def main():
    parser = argparse.ArgumentParser(description="Flag issue pages that may need an update")
    parser.add_argument("--seed", action="store_true")
    args = parser.parse_args()

    ALERT_FILE.unlink(missing_ok=True)
    pages = json.loads(PAGES_FILE.read_text())
    lines = []
    for name, page in pages.items():
        found = mentions(page["pattern"])
        new = [m for m in found if m not in page.get("seen", [])]
        if new and not args.seed:
            lines += [f"### [{page['title']}](https://councilreader.com/{name}.html)",
                      f"Last updated {page['updated']}. Newer mentions:"]
            for m in new:
                lines.append(f"- [Meeting {m}](https://councilreader.com/meetings/{m}.html)")
                lines += [f"  > {s}" for s in found[m][:4]]
            lines.append("")
        page["seen"] = sorted(set(page.get("seen", [])) | set(found))
        print(f"{name}: {len(found)} meeting(s) mention it, {len(new)} new")
    PAGES_FILE.write_text(json.dumps(pages, indent=2) + "\n")
    if lines:
        ALERT_FILE.write_text(
            "A new meeting mentions an issue that has its own page. Check whether the page still "
            "says where things stand. If it does, close this.\n\n" + "\n".join(lines) + "\n"
            "To update a page: edit its file in `templates/`, then its `updated` date in "
            "`data/issue_pages.json`.\n")


if __name__ == "__main__":
    main()
