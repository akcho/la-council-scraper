#!/usr/bin/env python3
"""
Get transcripts from YouTube videos using yt-dlp.
"""

import json
from html import unescape
import subprocess
import re
import time
import os
import tempfile
import random
from typing import Optional
from urllib.parse import urlsplit, urlunsplit

# Optional proxy for YouTube requests only. YouTube blocks caption downloads
# from datacenter IPs (e.g. GitHub Actions runners), so in CI this should be a
# residential proxy URL like http://user:pass@host:port. Unset = direct.
YT_PROXY_ENV = "YT_PROXY"

# Decodo residential gives a different sticky IP on each port in this range,
# so after a 429 we retry on a random port to get a fresh IP.
STICKY_PORTS = range(10001, 50000)

# Why the last get_youtube_transcript() call failed: "transient" (rate limit,
# bot check, timeout; worth retrying on a later run) or "permanent" (video
# unavailable or no English captions; retrying won't help).
last_failure = None


def proxy_for_attempt(proxy: str, attempt: int) -> str:
    """Use the configured proxy first, then a fresh sticky port per retry."""
    if attempt == 0:
        return proxy
    parts = urlsplit(proxy)
    if parts.port not in STICKY_PORTS:
        return proxy
    netloc = parts.netloc.rsplit(':', 1)[0] + f":{random.choice(STICKY_PORTS)}"
    return urlunsplit(parts._replace(netloc=netloc))


def parse_vtt(vtt_content: str) -> str:
    """Text of a VTT caption file, with each spoken line once.

    YouTube's auto-captions scroll: every caption repeats the line above it, and
    another holds the finished line on screen, so each line appears about three
    times. Lines a caption carries over from the one before are dropped; a line
    that was really said twice is kept.
    """
    captions = []
    lines = vtt_content.replace('\r', '').split('\n')
    for i, line in enumerate(lines):
        if '-->' in line:
            captions.append([])
        elif captions and not (i + 1 < len(lines) and '-->' in lines[i + 1]):
            # (a line touching the next timestamp is that caption's ID, not speech)
            text = unescape(re.sub(r'<[^>]+>', '', line)).strip()
            if text:
                captions[-1].append(text)

    kept, previous = [], []
    for current in captions:
        carried = next((n for n in range(min(len(previous), len(current)), 0, -1)
                        if previous[-n:] == current[:n]), 0)
        kept += current[carried:]
        previous = current  # empty when the screen clears, so nothing carries over
    return ' '.join(kept)


def _redact(text: str) -> str:
    """Hide proxy credentials if yt-dlp echoes a proxy URL."""
    return re.sub(r'//[^/@\s]+@', '//***@', text)


def _error_lines(stderr: str, n: int = 3) -> str:
    lines = [l for l in stderr.splitlines() if 'ERROR' in l or 'WARNING' in l]
    return _redact('\n'.join('     ' + l[:300] for l in lines[-n:]))


def _log_caption_tracks(video_url: str, proxy: Optional[str]) -> None:
    """After repeated failures, log which caption tracks the video offers.

    Helps tell a rate limit on translated captions (no English original
    track) apart from a plain IP block.
    """
    cmd = ['yt-dlp', '--skip-download', '--list-subs']
    if proxy:
        cmd += ['--proxy', proxy_for_attempt(proxy, 1)]
    try:
        out = subprocess.run(cmd + [video_url], capture_output=True, text=True, timeout=180)
    except Exception as e:
        print(f"   (caption track listing failed: {e})")
        return
    text = out.stdout + out.stderr
    orig = [l.split()[0] for l in text.splitlines() if l.split() and l.split()[0].endswith('-orig')]
    has_en = any(l.split() and l.split()[0] == 'en' for l in text.splitlines())
    manual = 'Available subtitles for' in text
    print(f"   🔎 Caption tracks: original={orig or 'none'} en={'yes' if has_en else 'no'} "
          f"manual_subs={'yes' if manual else 'no'}")
    if out.returncode != 0:
        print(_error_lines(out.stderr))


def get_youtube_transcript(video_url: str, max_retries: int = 4) -> Optional[str]:
    """
    Download auto-generated captions from YouTube video.
    Uses yt-dlp to extract subtitles with retry logic for bot detection.
    """

    global last_failure
    last_failure = "permanent"
    if not video_url:
        return None

    print(f"📺 Fetching transcript from {video_url}...")

    proxy = os.environ.get(YT_PROXY_ENV)
    # "en" is sometimes a machine translation (e.g. videos with several
    # interpretation audio tracks), which YouTube rate-limits on every IP.
    # After a 429, ask for the untranslated English track instead.
    sub_lang = 'en'
    for attempt in range(max_retries):
        if attempt > 0:
            # A new proxy IP needs only a short pause; without one, back off
            wait_time = 5 if proxy else 30 * attempt
            print(f"⏳ Retry {attempt + 1}/{max_retries} after {wait_time}s...")
            time.sleep(wait_time)

        try:
            tmpdir = tempfile.mkdtemp(prefix="transcript_")
            vtt_path = os.path.join(tmpdir, f'transcript.{sub_lang}.vtt')

            # Use yt-dlp to get auto-generated captions
            cmd = [
                'yt-dlp',
                '--skip-download',  # Don't download video
                '--write-auto-subs',  # Get auto-generated captions
                '--sub-lang', sub_lang,
                '--sub-format', 'vtt',  # WebVTT format
                '--output', os.path.join(tmpdir, 'transcript'),
            ]
            if proxy:
                cmd += ['--proxy', proxy_for_attempt(proxy, attempt)]
            cmd.append(video_url)

            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=180  # 3 minutes; proxies add latency
            )

            if result.returncode == 0:
                # Read the generated VTT file
                try:
                    with open(vtt_path, 'r', encoding='utf-8') as f:
                        vtt_content = f.read()

                    # Parse VTT to extract just the text
                    transcript = parse_vtt(vtt_content)
                    print(f"✅ Got transcript: {len(transcript)} characters")
                    return transcript
                except FileNotFoundError:
                    # yt-dlp succeeded but wrote nothing: no English captions
                    print("❌ No English captions for this video")
                    return None
            else:
                stderr = result.stderr
                # Bot detection and rate limiting are retriable
                if 'Sign in to confirm' in stderr or 'bot' in stderr.lower():
                    print(f"⚠️  Bot detection on attempt {attempt + 1}, will retry...")
                    continue
                if '429' in stderr or 'Too Many Requests' in stderr:
                    print(f"⚠️  Rate limited (429) on attempt {attempt + 1}, will retry...")
                    print(_error_lines(stderr))
                    if sub_lang == 'en' and "subtitles for 'en'" in stderr:
                        sub_lang = 'en-orig'
                        print("   ↪️  Switching to the untranslated English track (en-orig)")
                    continue
                else:
                    print(f"❌ yt-dlp error: {stderr}")
                    gone = ('unavailable', 'private video', 'has been removed',
                            'does not exist', 'terminated')
                    if not any(g in stderr.lower() for g in gone):
                        last_failure = "transient"  # e.g. proxy or network error
                    return None

        except subprocess.TimeoutExpired:
            print(f"⚠️  Timeout on attempt {attempt + 1}")
            continue
        except FileNotFoundError:
            print("❌ yt-dlp not installed. Install with: pip install yt-dlp")
            return None
        except Exception as e:
            print(f"❌ Error: {e}")
            last_failure = "transient"
            return None

    print(f"❌ Failed after {max_retries} attempts")
    _log_caption_tracks(video_url, proxy)
    last_failure = "transient"
    return None


def main():
    """Test transcript fetching."""

    print("=" * 60)
    print("YouTube Transcript Fetcher")
    print("=" * 60)
    print()

    # Load recent meetings
    try:
        with open('recent_meetings.json', 'r') as f:
            meetings = json.load(f)
    except FileNotFoundError:
        print("❌ Run fetch_meetings.py first!")
        return

    # Get transcript for the most recent meeting with a video
    for meeting in meetings:
        video_url = meeting.get('videoUrl')
        if video_url:
            print(f"Meeting: {meeting['title']}")
            print(f"Date: {meeting['date']}")
            print(f"Video: {video_url}\n")

            transcript = get_youtube_transcript(video_url)

            if transcript:
                # Save transcript
                meeting_id = meeting['id']
                filename = f"meeting_{meeting_id}_transcript.txt"

                with open(filename, 'w', encoding='utf-8') as f:
                    f.write(transcript)

                print(f"💾 Saved transcript to {filename}")
                print(f"\n📝 First 500 characters:")
                print(transcript[:500])
                print("...\n")

                break  # Just test with one meeting for now

    print("=" * 60)


if __name__ == "__main__":
    main()
