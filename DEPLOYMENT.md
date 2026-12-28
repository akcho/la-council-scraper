# Deployment Guide

## Overview

The LA Council Tracker static site is deployed using GitHub Pages. The site is built from the `site/` directory.

## Deployment Options

### Option 1: GitHub Pages (Recommended)

GitHub Pages serves from a dedicated `gh-pages` branch.

**Quick Deploy:**

```bash
./deploy.sh
```

This will:
- Generate the site
- Create/update the `gh-pages` branch
- Copy site files to branch root
- Push to GitHub

**First-Time Setup:**

After running `./deploy.sh`, enable GitHub Pages:

1. Go to: https://github.com/YOUR-USERNAME/la-council-scraper/settings/pages
2. Source: Deploy from a branch
3. Branch: `gh-pages`
4. Folder: `/ (root)`
5. Save

Your site will be available at: `https://YOUR-USERNAME.github.io/la-council-scraper`

**Custom Domain (Optional):**
- Add a `CNAME` file to the `site/` directory with your domain name
- Run `./deploy.sh` to deploy
- Configure DNS to point to GitHub Pages

### Option 2: Netlify

1. Connect repository to Netlify
2. Build settings:
   - Build command: `python generate_site.py`
   - Publish directory: `site`
3. Deploy

### Option 3: Vercel

1. Connect repository to Vercel
2. Build settings:
   - Build command: `pip install -r requirements.txt && python generate_site.py`
   - Output directory: `site`
3. Deploy

## Site Generation

Generate the static site:

```bash
python generate_site.py
```

This will:
- Read all parsed agendas from `data/agendas/`
- Generate individual meeting pages in `site/meetings/`
- Generate the index page at `site/index.html`

## Analytics Configuration

Edit `site_config.json` to add your analytics domain:

```json
{
  "analytics": {
    "provider": "plausible",
    "domain": "your-domain.com"
  }
}
```

Then regenerate the site with `python generate_site.py`.

## Automated Daily Updates

`.github/workflows/daily-update.yml` runs `run_pipeline.py` every day at 14:00 UTC
(6am PST / 7am PDT). Each run:

1. Fetches recent meetings from PrimeGov and parses new agendas.
   Newer meetings come from the City Clerk's YouTube channel (`youtube_meetings.py`):
   LA moved agendas from PrimeGov to lms.lacity.gov in late October 2026, which
   disallows automated access, so PrimeGov lists nothing after Oct 28, 2026. These
   meetings get summaries but no agenda items or council file links
2. Downloads YouTube captions and writes a summary for each new City Council /
   Housing and Homelessness Committee meeting
   Each new summary also gets a one-line home page headline from
   `generate_headlines.py` (Claude Opus, with a fact-check pass)
3. Summarizes high-value PDF attachments (staff reports, findings, appeals,
   conditions) with Claude Haiku 5.5 through the Message Batches API: it saves the
   summaries from batches submitted on earlier runs, then submits up to 1,000 new
   PDFs, newest council files first. Batches finish within 24 hours (usually
   within one), so a PDF's summary appears on the next run. Open batches are
   tracked in `data/pdf_batches.json`
4. Backfills older meetings: up to 15 City Council / Housing Committee meetings
   from earlier in the year that have video but no summary, newest first, within a
   45-minute budget (about $1 each). Downloads are spaced 20 seconds apart. Meetings
   that YouTube rate-limits are retried on every run; a video that is gone or has no
   captions is skipped at once; other failures are skipped after 4 tries. Attempts are
   tracked in `data/backfill_state.json`. Once the year is covered this step
   finds nothing to do
5. Commits new data (`data/agendas`, `data/video_summaries`, `data/pdf_summaries`,
   `data/transcripts`, `data/pdf_batches.json`, `data/backfill_state.json`) to `master`, then rebuilds and deploys `gh-pages`

### Issue pages

`issues.html` lists pages that each say where one issue stands, like
`mansion-tax.html`. They're written by hand in `templates/` (extending
`issue.html`) and listed in `data/issue_pages.json`. When a new meeting
mentions the issue, `issue_pages.py` has the daily run open a `page-update`
issue, so someone can check whether the page is still right.

### Search engines

`generate_seo.py` writes `site/sitemap.xml` (only pages with a summary),
`site/robots.txt` and the IndexNow key file on every build. After a deploy the
workflow sends the pages that changed to IndexNow, which notifies Bing and
others; a failure there doesn't fail the run.

### Weekly email

`.github/workflows/weekly-newsletter.yml` runs Mondays at 15:00 UTC (7am PST)
and emails every meeting summarized since the last email (from the last two
weeks), through Buttondown. Recess weeks with no new meetings send nothing.
It needs a `BUTTONDOWN_API_KEY` secret. The `NEWSLETTER_MODE` repository
variable controls scheduled runs: `draft` (default, saves a draft in Buttondown
for review) or `send`. Run it manually with mode `preview` to see the email
without saving anything. Emailed meetings are recorded in
`data/newsletter_state.json` (a saved draft counts as emailed). That file also
holds `start_date` (no emails before it; set to 2027-01-04) and `relaunch`, a
one-time first issue with its own subject and intro that covers meetings back
to its `since` date. The homepage signup shows when `newsletter_enabled` is
true in `site_config.json`. In Buttondown, set the page people see
after confirming (`subscription_confirmation_redirect_url`) to
`https://councilreader.com/?subscribed`, which shows them they're signed up.

### Alerts

A run fails when a meeting is more than 2 days old without a summary, the PDF
step crashes, the City Clerk's YouTube channel has council, housing or
homelessness videos whose titles the pipeline doesn't recognize, the channel
can't be listed, or no meeting has been summarized in 35 days (longer than a
recess). A failed run opens a "Daily update failed" issue labeled
`pipeline-alert` (GitHub emails the repo owner); the next successful run closes
it. Run the workflow with `test_alert` set to `true` to test this.

### One-time setup

Add these under **Settings → Secrets and variables → Actions**:

| Secret | What it is |
|---|---|
| `ANTHROPIC_API_KEY` | Claude API key used for meeting and PDF summaries |
| `YT_PROXY` | Residential proxy URL, e.g. `http://user:pass@gate.decodo.com:10001`, used **only** for YouTube caption downloads. YouTube blocks GitHub's IPs ("Sign in to confirm you're not a bot"), so meeting summaries fail without it. Percent-encode any `@ : / # ? % +` in the password. With a sticky port (10001–49999), retries after a rate limit switch to a random port in that range, which gives a fresh IP. |

Then make sure the workflow is enabled (**Actions → Daily Council Update → Enable workflow**).
Scheduled runs only use the workflow file on the default branch (`master`).

### When a run fails

A run is marked failed (and GitHub emails you) when:

- a target meeting with video is more than 2 days old and still has no summary
  (usually the YouTube proxy stopped working, or the API key is out of credit), or
- the PDF summarization step errors.

Meetings younger than 2 days that have no captions yet are retried on the next run
without failing. Partial progress is still committed and deployed. The job summary
lists what was created, what is waiting, and what is overdue.

### Manual runs

- **Actions → Daily Council Update → Run workflow** runs it now. `backfill_limit`
  caps how many older meetings it summarizes (0 skips the backfill). `pdf_limit` caps
  how many PDFs it submits (each costs roughly a tenth of a cent in a batch).
- Locally: `python run_pipeline.py` (or `--no-deploy`, `--pdf-limit N`, `--pdf-max-minutes M`). Set
  `YT_PROXY` in `.env` only if your own IP is blocked by YouTube.

## Directory Structure

```
site/
  index.html          # Homepage with meeting list
  meetings/
    17432.html        # Individual meeting pages
    17455.html
    ...
```

## Notes

- The `site/` directory is included in git (see `.gitignore`)
- Templates are in `templates/` directory
- Site configuration is in `site_config.json`
- Generated pages are mobile-first responsive design
