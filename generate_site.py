#!/usr/bin/env python3
"""
Static site generator for LA Council meeting pages.

Reads parsed agenda JSON files and generates mobile-first HTML pages.
"""

import json
import os
import re
from pathlib import Path
from datetime import datetime
from jinja2 import Environment, FileSystemLoader, select_autoescape

# Paths
AGENDAS_DIR = Path("data/agendas")
TEMPLATES_DIR = Path("templates")
OUTPUT_DIR = Path("site/meetings")
VIDEO_SUMMARIES_DIR = Path("data/video_summaries")
RECENT_MEETINGS_FILE = Path("recent_meetings.json")
SITE_CONFIG_FILE = Path("site_config.json")

def markdown_to_html(text):
    """
    Convert simple markdown formatting to HTML.
    Handles **bold**, *italic*, ## headers, bullet points, and paragraphs.
    """
    if not text:
        return text

    # Convert ## headers to styled section headers
    text = re.sub(r'^## (.+)$', r'<h3 class="summary-section">\1</h3>', text, flags=re.MULTILINE)

    # Convert **HEADER** on its own line (old format) to section headers
    text = re.sub(r'^\*\*([A-Z][A-Z\s]+)\*\*$', r'<h3 class="summary-section">\1</h3>', text, flags=re.MULTILINE)

    # Convert bullet points to proper list items
    lines = text.split('\n')
    result = []
    in_list = False

    for line in lines:
        stripped = line.strip()
        if stripped.startswith('- '):
            if not in_list:
                result.append('<ul>')
                in_list = True
            # Convert the bullet content
            content = stripped[2:]
            # Handle **bold** within bullets
            content = re.sub(r'\*\*(.+?)\*\*', r'<strong>\1</strong>', content)
            result.append(f'<li>{content}</li>')
        else:
            if in_list:
                result.append('</ul>')
                in_list = False
            # Handle **bold** in regular text
            line = re.sub(r'\*\*(.+?)\*\*', r'<strong>\1</strong>', line)
            result.append(line)

    if in_list:
        result.append('</ul>')

    text = '\n'.join(result)

    # Convert *italic* to <em> (but not if it's already part of **)
    text = re.sub(r'(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)', r'<em>\1</em>', text)

    # Wrap paragraphs (non-empty lines that aren't already HTML)
    lines = text.split('\n')
    result = []
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith('<'):
            result.append(f'<p>{stripped}</p>')
        elif stripped:
            result.append(stripped)

    return '\n'.join(result)

def load_site_config():
    """Load site configuration."""
    if not SITE_CONFIG_FILE.exists():
        return {}

    with open(SITE_CONFIG_FILE, 'r', encoding='utf-8') as f:
        return json.load(f)

def load_agenda(meeting_id):
    """Load parsed agenda JSON for a meeting."""
    agenda_file = AGENDAS_DIR / f"agenda_{meeting_id}.json"
    if not agenda_file.exists():
        raise FileNotFoundError(f"Agenda file not found: {agenda_file}")

    with open(agenda_file, 'r', encoding='utf-8') as f:
        return json.load(f)

def load_meeting_metadata(meeting_id):
    """Load meeting metadata from recent_meetings.json, falling back to the
    listing data saved with the meeting's parsed agenda."""
    if RECENT_MEETINGS_FILE.exists():
        try:
            with open(RECENT_MEETINGS_FILE, 'r', encoding='utf-8') as f:
                meetings = json.load(f)

            # Find the meeting by ID
            for meeting in meetings:
                if meeting.get('id') == meeting_id:
                    return meeting
        except Exception as e:
            print(f"Warning: Failed to load meeting metadata: {e}")

    agenda_file = AGENDAS_DIR / f"agenda_{meeting_id}.json"
    if agenda_file.exists():
        try:
            with open(agenda_file, 'r', encoding='utf-8') as f:
                return json.load(f).get('meeting')
        except Exception as e:
            print(f"Warning: Failed to read agenda for meeting {meeting_id}: {e}")

    return None

def load_video_summary(meeting_id):
    """Load video summary for a meeting if available."""
    summary_file = VIDEO_SUMMARIES_DIR / f"meeting_{meeting_id}_summary.json"
    if not summary_file.exists():
        return None

    try:
        with open(summary_file, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception as e:
        print(f"Warning: Failed to load video summary for meeting {meeting_id}: {e}")
        return None

def load_council_file(council_file_number):
    """Load council file data including AI summaries."""
    council_file_path = Path("data/councilfiles") / f"{council_file_number}.json"
    if not council_file_path.exists():
        return None

    try:
        with open(council_file_path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception as e:
        print(f"Warning: Failed to load council file {council_file_number}: {e}")
        return None

def get_brief_summary(council_file_data):
    """Extract a brief, user-friendly summary from council file data."""
    if not council_file_data:
        return None

    # Look for attachments with summaries
    attachments = council_file_data.get('attachments', [])
    for attachment in attachments:
        if attachment.get('has_summary') and attachment.get('summary'):
            summary_text = attachment['summary']
            # Extract just the "What is Being Proposed?" section
            lines = summary_text.split('\n')
            for i, line in enumerate(lines):
                if 'What is Being Proposed?' in line or 'What is this?' in line:
                    # Get the next few lines (skip the header line)
                    start_idx = i + 1
                    brief_lines = []
                    for j in range(start_idx, min(start_idx + 10, len(lines))):
                        line_text = lines[j].strip()
                        # Stop at next section header or empty markdown header
                        if line_text.startswith('##') or (line_text == '' and brief_lines):
                            break
                        if line_text and not line_text.startswith('#'):
                            brief_lines.append(line_text)
                    if brief_lines:
                        return ' '.join(brief_lines)
            # Fallback: just grab first few sentences, skipping markdown headers
            if summary_text:
                # Remove all markdown headers (lines starting with #)
                clean_lines = []
                for line in summary_text.split('\n'):
                    stripped = line.strip()
                    if stripped and not stripped.startswith('#'):
                        clean_lines.append(stripped)

                clean_text = ' '.join(clean_lines)
                sentences = clean_text.split('. ')
                return '. '.join(sentences[:2]) + '.' if len(sentences) >= 2 else sentences[0]

    return None

def format_meeting_date(date_str):
    """Format meeting date from ISO format to readable format (date only, no time)."""
    if not date_str:
        return "Date TBD"

    try:
        # Try parsing ISO format
        dt = datetime.fromisoformat(date_str.replace('Z', '+00:00'))
        return dt.strftime("%B %d, %Y")
    except:
        return date_str

def improve_section_title(title):
    """
    Convert bureaucratic section titles to clearer, more readable titles.

    Args:
        title: Original section title from agenda

    Returns:
        Improved, more readable title
    """
    # Mapping of common bureaucratic titles to clearer alternatives
    title_improvements = {
        "Items Noticed for Public Hearing": "Scheduled hearings",
        "Items for which Public Hearings Have Been Held": "Completed hearings",
        "Items for which Public Hearings Have Not Been Held - (10 Votes Required for Consideration)": "No hearings held (requires 10 votes)",
        "Closed Session": "Closed sessions",
        "Commendatory Resolutions, Introductions and Presentations": "Commendations and presentations",
        "Public Testimony of Non-agenda Items Within Jurisdiction of Council": "Public comments",
        "Multiple Agenda Item Comment": "General public comments",
        "MULTIPLE AGENDA ITEM COMMENT": "General public comments",
        "GENERAL PUBLIC COMMENT": "Public comments",
        "ITEM(S)": "Agenda items",
        "DISCUSSION ITEM ONLY": "Discussion items",
    }

    # Return improved title if available, otherwise return original
    return title_improvements.get(title, title)

def meeting_template_hash():
    """Hash of the meeting page templates, stamped into each generated page."""
    import hashlib
    h = hashlib.sha256()
    for name in ("meeting.html",):
        h.update((TEMPLATES_DIR / name).read_bytes())
    return h.hexdigest()[:12]


def needs_regeneration(meeting_id):
    """Check if a meeting page needs to be regenerated based on source file timestamps."""
    output_file = OUTPUT_DIR / f"{meeting_id}.html"

    # If output doesn't exist, needs generation
    if not output_file.exists():
        return True

    output_mtime = output_file.stat().st_mtime

    # Check agenda file
    agenda_file = AGENDAS_DIR / f"agenda_{meeting_id}.json"
    if agenda_file.exists() and agenda_file.stat().st_mtime > output_mtime:
        return True

    # Check video summary file
    summary_file = VIDEO_SUMMARIES_DIR / f"meeting_{meeting_id}_summary.json"
    if summary_file.exists() and summary_file.stat().st_mtime > output_mtime:
        return True

    # Check template file
    template_file = TEMPLATES_DIR / "meeting.html"
    if template_file.exists() and template_file.stat().st_mtime > output_mtime:
        return True

    # Rebuild pages made from an older template or without the current
    # analytics snippet (file timestamps can't be trusted after a fresh
    # git checkout)
    if f"<!-- template {meeting_template_hash()} -->" not in output_file.read_text(encoding='utf-8'):
        return True
    analytics = load_site_config().get('analytics_script', '')
    src = re.search(r'src="([^"]+)"', analytics)
    if src and src.group(1) not in output_file.read_text(encoding='utf-8'):
        return True

    return False


def article_json_ld(meeting_id, headline, context):
    """schema.org Article for a summarized meeting, safe to put in a <script>."""
    url = f"https://councilreader.com/meetings/{meeting_id}.html"
    # No schema.org Event: Google treats it as an event listing and rejects it
    # without a location. These pages are articles about past meetings.
    data = {
        "@context": "https://schema.org",
        "@type": "Article",
        "headline": headline,
        "description": context.get('blurb') or headline,
        "url": url,
        "mainEntityOfPage": url,
        "image": "https://councilreader.com/og-image.png",
        "publisher": {"@type": "Organization", "name": "Council Reader",
                      "url": "https://councilreader.com/"},
    }
    if context.get('video_url'):
        data["isBasedOn"] = context['video_url']
    return json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")


def generate_meeting_page(meeting_id, force=False):
    """Generate HTML page for a single meeting.

    Args:
        meeting_id: The meeting ID to generate
        force: If True, regenerate even if up-to-date

    Returns:
        output_file path if generated, None if skipped
    """
    # Check if regeneration is needed
    if not force and not needs_regeneration(meeting_id):
        return None  # Skip - already up to date

    # Load configuration
    config = load_site_config()

    # Load agenda data
    agenda = load_agenda(meeting_id)

    # Load meeting metadata
    metadata = load_meeting_metadata(meeting_id)

    # Enrich agenda items with AI summaries
    sections = agenda.get('sections', [])
    for section in sections:
        for item in section.get('items', []):
            council_file = item.get('council_file')
            if council_file:
                council_file_data = load_council_file(council_file)
                if council_file_data:
                    brief_summary = get_brief_summary(council_file_data)
                    if brief_summary:
                        # Convert markdown to HTML for display
                        item['ai_summary'] = markdown_to_html(brief_summary)

    # Prepare template context
    context = {
        'meeting_id': meeting_id,
        'template_id': agenda.get('template_id'),
        'portal_url': agenda.get('portal_url', ''),
        'sections': sections,
        'generated_at': datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        'template_hash': meeting_template_hash(),
    }

    # Add analytics if configured
    if config.get('analytics_script'):
        context['analytics_script'] = config['analytics_script']

    # Add metadata if available
    if metadata:
        # Use committee name as title if meeting name is empty
        meeting_title = metadata.get('name') or metadata.get('committeeName') or 'City Council Meeting'
        context['meeting_title'] = meeting_title
        # Try dateTime first, then meetingDate
        date_value = metadata.get('dateTime') or metadata.get('meetingDate')
        context['meeting_date'] = format_meeting_date(date_value)

        # Look for video URL in metadata first, then in agenda
        video_url = metadata.get('videoUrl') or metadata.get('video_url') or agenda.get('video_url')
        if video_url:
            context['video_url'] = video_url
    else:
        # Fallback if metadata not found - try to get date from parsed agenda
        context['meeting_title'] = 'City Council Meeting'

        # Try to get meeting datetime from parsed agenda
        meeting_datetime = agenda.get('meeting_datetime')
        if meeting_datetime:
            context['meeting_date'] = format_meeting_date(meeting_datetime)
        else:
            context['meeting_date'] = 'Date TBD'

        # Check for video in agenda even without metadata
        video_url = agenda.get('video_url')
        if video_url:
            context['video_url'] = video_url

    # Load video summary if available
    video_summary_data = load_video_summary(meeting_id)
    if video_summary_data:
        # Convert markdown in video summary to HTML
        raw_summary = video_summary_data.get('summary', '')

        # Remove the introductory sentence (first paragraph before the first ##)
        # These typically start with "This was mostly..." or similar
        lines = raw_summary.split('\n')
        filtered_lines = []
        found_first_header = False

        for line in lines:
            # Skip lines before the first ## header
            if line.strip().startswith('##'):
                found_first_header = True

            if found_first_header:
                filtered_lines.append(line)

        # If we found headers, use filtered version; otherwise use original
        if filtered_lines:
            raw_summary = '\n'.join(filtered_lines)

        context['video_summary'] = markdown_to_html(raw_summary)
        context['blurb'] = (video_summary_data.get('newsletter_blurb') or '').strip()
        context['headline'] = (video_summary_data.get('headline') or '').strip()

    # Page title: what happened, then which meeting ("Rejected a ... | City Council, December 8, 2026")
    body = context['meeting_title'].removesuffix(' Meeting')
    date = re.sub(r' 0(\d),', r' \1,', context['meeting_date'])
    headline = context.get('headline', '').rstrip('.')
    context['page_title'] = (f"{headline} | {body}, {date}" if headline
                             else f"{context['meeting_title']}, {date} - Council Reader")
    if headline:
        context['json_ld'] = article_json_ld(meeting_id, headline, context)

    # Set up Jinja2 environment
    env = Environment(
        loader=FileSystemLoader(TEMPLATES_DIR),
        autoescape=select_autoescape(['html', 'xml'])
    )

    # Add custom filters
    env.filters['improve_section_title'] = improve_section_title

    # Load template
    template = env.get_template('meeting.html')

    # Render HTML
    html = template.render(**context)

    # Write output file
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    output_file = OUTPUT_DIR / f"{meeting_id}.html"

    with open(output_file, 'w', encoding='utf-8') as f:
        f.write(html)

    print(f"✓ Generated: {output_file}")
    return output_file

def generate_about_page():
    """Generate the about page."""
    config = load_site_config()

    context = {}

    # Add analytics if configured
    if config.get('analytics_script'):
        context['analytics_script'] = config['analytics_script']

    # Set up Jinja2 environment
    env = Environment(
        loader=FileSystemLoader(TEMPLATES_DIR),
        autoescape=select_autoescape(['html', 'xml'])
    )

    # Load template
    template = env.get_template('about.html')

    # Render HTML
    html = template.render(**context)

    # Write output file
    output_dir = Path("site")
    output_dir.mkdir(parents=True, exist_ok=True)
    output_file = output_dir / "about.html"

    with open(output_file, 'w', encoding='utf-8') as f:
        f.write(html)

    print(f"✓ Generated: {output_file}")
    return output_file


def generate_issue_pages():
    """Hand-written pages about one issue each (data/issue_pages.json), and the
    page that lists them."""
    pages = json.loads(Path("data/issue_pages.json").read_text())
    for name, page in pages.items():
        d = datetime.strptime(page["updated"], "%Y-%m-%d")
        url = f"https://councilreader.com/{name}.html"
        json_ld = json.dumps({
            "@context": "https://schema.org", "@type": "Article",
            "headline": page["title"], "description": page["description"],
            "url": url, "mainEntityOfPage": url,
            "image": "https://councilreader.com/og-image.png",
            "dateModified": page["updated"],
            "publisher": {"@type": "Organization", "name": "Council Reader",
                          "url": "https://councilreader.com/"},
        }, ensure_ascii=False).replace("<", "\\u003c")
        render_page(f"{name}.html", Path("site") / f"{name}.html", name=name, page=page,
                    updated=f"{d:%B} {d.day}, {d.year}", json_ld=json_ld)
    render_page("issues.html", Path("site") / "issues.html", pages=pages)


def render_page(template_name, output_path, **context):
    config = load_site_config()
    if config.get('analytics_script'):
        context['analytics_script'] = config['analytics_script']
    context.setdefault('newsletter_enabled', config.get('newsletter_enabled', False))
    env = Environment(loader=FileSystemLoader(TEMPLATES_DIR),
                      autoescape=select_autoescape(['html', 'xml']))
    html = env.get_template(template_name).render(**context)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(html, encoding='utf-8')
    print(f"✓ Generated: {output_path}")
    return output_path


def first_paragraph(markdown):
    """First prose paragraph of a markdown summary (skips headings and lists)."""
    for para in (markdown or '').split('\n\n'):
        para = para.strip()
        if para and not para.startswith(('#', '-', '*', '|', '>')):
            return re.sub(r'[*_`]', '', para)
    # Older summaries are bullet lists: use the first item
    for line in (markdown or '').splitlines():
        if line.lstrip().startswith(('- ', '* ')):
            item = re.sub(r'[*_`]', '', line.lstrip()[2:]).strip()
            return item if item.endswith('.') else item + '.'
    return ''


def first_sentence(text):
    """First sentence of a summary blurb, for the one-line home page entries."""
    text = (text or '').strip()
    # Split at ". " followed by a capital, but not after common abbreviations
    for m in re.finditer(r'[.!?]["\u201d]?\s+(?=[A-Z"\u201c])', text):
        before = text[:m.start()].split()[-1] if text[:m.start()].split() else ''
        if before in ('Mr', 'Ms', 'Mrs', 'Dr', 'St', 'No', 'Jr', 'Sr', 'vs', 'U.S', 'L.A'):
            continue
        return text[:m.end()].strip()
    return text


def generate_index_page(meetings_data):
    """Home page: every summarized meeting, newest first, grouped by month."""
    # City Council (1) and the housing/homelessness committees (104)
    ALLOWED_COMMITTEES = {1, 104}
    months, updated = [], None
    for meeting in meetings_data:  # already sorted newest first
        if meeting.get('committee_id') not in ALLOWED_COMMITTEES:
            continue
        summary = load_video_summary(meeting['meeting_id'])
        if not summary:
            continue
        try:
            d = datetime.strptime(meeting['date'], "%B %d, %Y")
        except (ValueError, TypeError):
            continue
        # Committee meetings get a label; City Council is the default
        meeting['label'] = None if meeting.get('committee_id') == 1 else meeting['committee_name']
        # One-line headline (generate_headlines.py); first sentence as fallback
        blurb = summary.get('newsletter_blurb') or first_paragraph(summary.get('summary'))
        meeting['sentence'] = (summary.get('headline') or '').strip() or first_sentence(blurb)
        updated = updated or d
        label = f"{d:%B %Y}"
        if not months or months[-1]['label'] != label:
            months.append({'label': label, 'days': []})
        days = months[-1]['days']
        day_label = f"{d:%B} {d.day}"
        if not days or days[-1]['label'] != day_label:
            days.append({'label': day_label, 'iso': f"{d:%Y-%m-%d}", 'meetings': []})
        days[-1]['meetings'].append(meeting)

    # Within a day, the full Council comes before committees
    for month in months:
        for day in month['days']:
            day['meetings'].sort(key=lambda m: m['label'] is not None)

    return render_page('index.html', Path("site") / "index.html", months=months,
                       updated=f"{updated:%B} {updated.day}, {updated.year}" if updated else None,
                       updated_iso=f"{updated:%Y-%m-%d}" if updated else None)


def generate_all_meetings():
    """Generate HTML pages for all parsed agendas."""

    if not AGENDAS_DIR.exists():
        print(f"Error: Agendas directory not found: {AGENDAS_DIR}")
        return

    # Find all agenda JSON files
    agenda_files = sorted(AGENDAS_DIR.glob("agenda_*.json"), reverse=True)

    if not agenda_files:
        print(f"No agenda files found in {AGENDAS_DIR}")
        return

    print(f"Found {len(agenda_files)} agenda file(s)")
    print()

    generated = []
    skipped = []
    failed = []
    meetings_data = []

    for agenda_file in agenda_files:
        # Extract meeting ID from filename
        # Format: agenda_17432.json
        filename = agenda_file.stem
        meeting_id = int(filename.replace('agenda_', ''))

        try:
            output_file = generate_meeting_page(meeting_id)
            if output_file:
                generated.append(output_file)
            else:
                skipped.append(meeting_id)

            # Collect meeting data for index page
            metadata = load_meeting_metadata(meeting_id)
            agenda = load_agenda(meeting_id)

            # Count total agenda items
            items_count = sum(len(section.get('items', [])) for section in agenda.get('sections', []))

            # Determine date - try metadata first, then parsed agenda
            if metadata:
                date_value = metadata.get('dateTime') or metadata.get('meetingDate')
                meeting_date = format_meeting_date(date_value)
            else:
                # Fallback to agenda's meeting_datetime
                meeting_datetime = agenda.get('meeting_datetime')
                meeting_date = format_meeting_date(meeting_datetime) if meeting_datetime else 'Date TBD'

            # Get committee info from metadata
            committee_name = None
            committee_id = None
            if metadata:
                committee_name = metadata.get('committeeName')
                committee_id = metadata.get('committeeId')

            # Use committee name as title if meeting name is empty
            meeting_title = None
            if metadata:
                meeting_title = metadata.get('name') or committee_name
            meeting_title = meeting_title or 'City Council Meeting'

            meetings_data.append({
                'meeting_id': meeting_id,
                'title': meeting_title,
                'date': meeting_date,
                'items_count': items_count,
                'committee_name': committee_name or 'City Council Meeting',
                'committee_id': committee_id or 1
            })

        except Exception as e:
            print(f"✗ Failed to generate page for meeting {meeting_id}: {e}")
            failed.append(meeting_id)

    # Generate index page and about page
    if meetings_data:
        # Sort meetings by date (most recent first)
        # Parse the formatted dates back to compare them
        def parse_meeting_date(meeting):
            try:
                date_str = meeting['date']
                # Parse "November 07, 2025" format (date only, no time)
                dt = datetime.strptime(date_str, "%B %d, %Y")
                return dt
            except:
                # If parsing fails, put it at the end
                return datetime.min

        meetings_data.sort(key=parse_meeting_date, reverse=True)

        print()
        generate_index_page(meetings_data)
        generate_about_page()
        generate_issue_pages()

    # Summary
    print()
    print(f"Generated {len(generated)} meeting page(s)")
    if skipped:
        print(f"Skipped {len(skipped)} up-to-date page(s)")

    if failed:
        print(f"Failed: {len(failed)} page(s)")
        print(f"  Meeting IDs: {', '.join(map(str, failed))}")

    if generated:
        print()
        print("Pages saved to:")
        print(f"  {OUTPUT_DIR.absolute()}")

def generate_all_meetings_forced():
    """Generate all meeting pages, ignoring timestamps."""
    # Temporarily patch generate_meeting_page to always regenerate
    if not AGENDAS_DIR.exists():
        print(f"Error: Agendas directory not found: {AGENDAS_DIR}")
        return

    agenda_files = sorted(AGENDAS_DIR.glob("agenda_*.json"), reverse=True)
    if not agenda_files:
        print(f"No agenda files found in {AGENDAS_DIR}")
        return

    print(f"Found {len(agenda_files)} agenda file(s)")
    print("Force regenerating all pages...")
    print()

    generated = []
    failed = []
    meetings_data = []

    for agenda_file in agenda_files:
        filename = agenda_file.stem
        meeting_id = int(filename.replace('agenda_', ''))

        try:
            output_file = generate_meeting_page(meeting_id, force=True)
            generated.append(output_file)

            # Collect meeting data for index page
            metadata = load_meeting_metadata(meeting_id)
            agenda = load_agenda(meeting_id)
            items_count = sum(len(section.get('items', [])) for section in agenda.get('sections', []))

            if metadata:
                date_value = metadata.get('dateTime') or metadata.get('meetingDate')
                meeting_date = format_meeting_date(date_value)
            else:
                meeting_datetime = agenda.get('meeting_datetime')
                meeting_date = format_meeting_date(meeting_datetime) if meeting_datetime else 'Date TBD'

            committee_name = None
            committee_id = None
            if metadata:
                committee_name = metadata.get('committeeName')
                committee_id = metadata.get('committeeId')

            meeting_title = None
            if metadata:
                meeting_title = metadata.get('name') or committee_name
            meeting_title = meeting_title or 'City Council Meeting'

            meetings_data.append({
                'meeting_id': meeting_id,
                'title': meeting_title,
                'date': meeting_date,
                'items_count': items_count,
                'committee_name': committee_name or 'City Council Meeting',
                'committee_id': committee_id or 1
            })

        except Exception as e:
            print(f"✗ Failed to generate page for meeting {meeting_id}: {e}")
            failed.append(meeting_id)

    if meetings_data:
        def parse_meeting_date(meeting):
            try:
                date_str = meeting['date']
                dt = datetime.strptime(date_str, "%B %d, %Y")
                return dt
            except:
                return datetime.min

        meetings_data.sort(key=parse_meeting_date, reverse=True)
        print()
        generate_index_page(meetings_data)
        generate_about_page()
        generate_issue_pages()

    print()
    print(f"Generated {len(generated)} meeting page(s)")

    if failed:
        print(f"Failed: {len(failed)} page(s)")

    if generated:
        print()
        print("Pages saved to:")
        print(f"  {OUTPUT_DIR.absolute()}")


def main():
    """Main entry point."""
    import sys

    force = '--force' in sys.argv or '-f' in sys.argv
    args = [a for a in sys.argv[1:] if not a.startswith('-')]

    if args:
        # Generate specific meeting
        meeting_id = int(args[0])
        try:
            output_file = generate_meeting_page(meeting_id, force=True)
            print()
            print(f"View at: file://{output_file.absolute()}")
        except Exception as e:
            print(f"Error: {e}")
            sys.exit(1)
    elif force:
        # Force regenerate all
        generate_all_meetings_forced()
    else:
        # Generate only changed meetings
        generate_all_meetings()

if __name__ == "__main__":
    main()
