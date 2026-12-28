#!/usr/bin/env python3
"""
Write site/sitemap.xml, site/robots.txt and the IndexNow key file.

Runs after the pages are generated. The sitemap lists only pages with something
to read: the home page, About, the council file index, meetings that have a
summary, and council files that have at least one document summary.

Usage:
    python generate_seo.py                      # write the files
    python generate_seo.py --submit urls.txt    # tell IndexNow about changed pages

IndexNow (https://www.indexnow.org) tells Bing and other engines that pages
changed. Its key is public by design: engines check site ownership by fetching
it from the site.
"""

import argparse
import json
import sys
import time
from pathlib import Path
from xml.sax.saxutils import escape

SITE_URL = "https://councilreader.com"
SITE_DIR = Path("site")
SUMMARIES_DIR = Path("data/video_summaries")
COUNCIL_FILES_DIR = Path("data/councilfiles")
INDEXNOW_KEY = "7f1c0e5b9a4d4c6e8b2f3a6d5e9c1b70"
INDEXNOW_ENDPOINT = "https://api.indexnow.org/indexnow"
INDEXNOW_BATCH = 10000  # most URLs IndexNow takes per request


def sitemap_paths():
    """Site-relative paths ('' is the home page), only for pages that exist."""
    paths = ["", "about.html", "councilfiles/"]
    paths.append("issues.html")
    paths += [f"{name}.html" for name in json.loads(Path("data/issue_pages.json").read_text())]
    for f in sorted(SUMMARIES_DIR.glob("meeting_*_summary.json"), reverse=True):
        path = f"meetings/{f.stem.split('_')[1]}.html"
        if (SITE_DIR / path).exists():
            paths.append(path)
    for f in sorted(COUNCIL_FILES_DIR.glob("*.json"), reverse=True):
        if f.name == "index.json":
            continue
        path = f"councilfiles/{f.stem}.html"
        attachments = json.loads(f.read_text()).get("attachments", [])
        if any(a.get("has_summary") for a in attachments) and (SITE_DIR / path).exists():
            paths.append(path)
    return paths


def write_files():
    urls = [f"{SITE_URL}/{p}" for p in sitemap_paths()]
    body = "\n".join(f"  <url><loc>{escape(u)}</loc></url>" for u in urls)
    (SITE_DIR / "sitemap.xml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"{body}\n</urlset>\n")
    (SITE_DIR / "robots.txt").write_text(
        f"User-agent: *\nAllow: /\n\nSitemap: {SITE_URL}/sitemap.xml\n")
    (SITE_DIR / f"{INDEXNOW_KEY}.txt").write_text(INDEXNOW_KEY)
    print(f"✓ Generated: sitemap.xml ({len(urls)} URLs), robots.txt, IndexNow key")


def submit(paths_file, wait_seconds=300):
    """Submit the changed pages (site-relative paths, one per line) that are in the sitemap."""
    import requests

    changed = {p.strip().replace("index.html", "") for p in Path(paths_file).read_text().splitlines()}
    urls = [f"{SITE_URL}/{p}" for p in sitemap_paths() if p in changed]
    if not urls:
        print("IndexNow: no listed pages changed")
        return 0

    # Engines check the key on the live site, which updates a minute or so after the push
    key_url = f"{SITE_URL}/{INDEXNOW_KEY}.txt"
    deadline = time.monotonic() + wait_seconds
    while True:
        r = requests.get(key_url, timeout=30)
        if r.ok and r.text.strip() == INDEXNOW_KEY:
            break
        if time.monotonic() > deadline:
            print("IndexNow: the key file isn't live yet; nothing submitted")
            return 1
        time.sleep(15)

    ok = True
    for i in range(0, len(urls), INDEXNOW_BATCH):
        batch = urls[i:i + INDEXNOW_BATCH]
        r = requests.post(INDEXNOW_ENDPOINT, timeout=60, json={
            "host": SITE_URL.split("//")[1], "key": INDEXNOW_KEY,
            "keyLocation": key_url, "urlList": batch})
        # 200 = submitted, 202 = accepted while the key is being verified
        print(f"IndexNow: {len(batch)} URL(s), HTTP {r.status_code} {r.text[:200]}")
        ok = ok and r.status_code in (200, 202)
    return 0 if ok else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Sitemap, robots.txt and IndexNow")
    parser.add_argument("--submit", metavar="FILE", help="submit the changed paths listed in FILE")
    args = parser.parse_args()
    if args.submit:
        sys.exit(submit(args.submit))
    write_files()
