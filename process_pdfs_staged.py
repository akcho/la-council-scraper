#!/usr/bin/env python3
"""
Staged PDF Processing for Council Files

Processes PDFs with smart filtering and staging:
1. Stage 1: High-value documents (staff reports, findings, appeals, conditions)
2. Stage 2: Sample of "other" documents to assess value
3. Stage 3: Remaining documents (if desired)

Features:
- Smart categorization of document types
- Skips low-value documents (speaker cards, procedural)
- Tracks costs and progress
- Can resume from interruption
"""

import os
import sys
import json
import random
import time
import requests
import io
import base64
from pathlib import Path
from anthropic import Anthropic
from anthropic.types.message_create_params import MessageCreateParamsNonStreaming
from anthropic.types.messages.batch_create_params import Request
from dotenv import load_dotenv
from typing import Dict, List, Tuple
from pypdf import PdfReader, PdfWriter

# Force unbuffered output for background processing
sys.stdout.reconfigure(line_buffering=True)
sys.stderr.reconfigure(line_buffering=True)

# Load environment variables
load_dotenv()

# Base URL for PDF downloads
BASE_URL = "https://lacity.primegov.com"

# Output directories
PDF_SUMMARIES_DIR = Path("data/pdf_summaries")
PDF_SUMMARIES_DIR.mkdir(parents=True, exist_ok=True)

# Document categorization patterns
HIGH_VALUE_PATTERNS = [
    (r"staff report", "staff_report"),
    (r"report from", "staff_report"),
    (r"committee report", "staff_report"),
    (r"appeal", "appeal"),
    (r"findings", "findings"),
    (r"conditions of approval", "conditions"),
    (r"conditions", "conditions"),
]

LOW_VALUE_PATTERNS = [
    (r"proof of publication", "skip_procedural"),
    (r"proof of mailing", "skip_procedural"),
    (r"certificate of posting", "skip_procedural"),
    (r"mailing list", "skip_procedural"),
    (r"returned envelope", "skip_procedural"),
    (r"speaker card", "skip_speaker_cards"),
    (r"www.lacouncilfile.com", "skip_url_link"),
    (r"^noe$", "skip_noe"),
    (r"notice of exemption", "skip_noe"),
]


def categorize_document(text: str) -> Tuple[str, int]:
    """
    Categorize a document based on its title.

    Returns:
        Tuple of (category, priority) where priority is:
        1 = high-value (process immediately)
        2 = medium-value (process in stage 2 sample)
        0 = low-value (skip)
    """
    text_lower = text.lower()

    # Check if it's high-value
    for pattern, category in HIGH_VALUE_PATTERNS:
        if pattern in text_lower:
            return category, 1

    # Check if it's low-value (skip)
    for pattern, category in LOW_VALUE_PATTERNS:
        if pattern in text_lower:
            return category, 0

    # Everything else is medium-value
    return "other", 2


def load_all_attachments() -> List[Dict]:
    """Load all attachments from council files."""
    councilfiles_dir = Path("data/councilfiles")
    all_attachments = []

    for json_file in councilfiles_dir.glob("*.json"):
        if json_file.name == "index.json":
            continue

        with open(json_file) as f:
            data = json.load(f)

        council_file = data["council_file"]
        last_seen = data.get("last_seen") or ""

        for attachment in data.get("attachments", []):
            # Skip if already has summary
            if attachment.get("has_summary"):
                continue

            # Add council file context
            attachment["council_file"] = council_file
            attachment["last_seen"] = last_seen
            all_attachments.append(attachment)

    return all_attachments


def filter_and_stage_documents(attachments: List[Dict], stage: int, sample_size: int = 150) -> List[Dict]:
    """
    Filter documents based on stage.

    Args:
        attachments: List of all attachments
        stage: 1 (high-value only), 2 (sample of other), 3 (all remaining)
        sample_size: Number of "other" docs to sample in stage 2

    Returns:
        List of attachments to process in this stage
    """
    categorized = []

    for attachment in attachments:
        category, priority = categorize_document(attachment.get("title", ""))
        attachment["category"] = category
        attachment["priority"] = priority
        categorized.append(attachment)

    if stage == 1:
        # High-value documents only
        filtered = [a for a in categorized if a["priority"] == 1]
        print(f"\n📊 Stage 1: High-value documents")
        print(f"   Found {len(filtered)} documents to process")

    elif stage == 2:
        # Sample of "other" documents
        other_docs = [a for a in categorized if a["priority"] == 2]
        random.seed(42)  # Reproducible sampling
        filtered = random.sample(other_docs, min(sample_size, len(other_docs)))
        print(f"\n📊 Stage 2: Sample of 'other' documents")
        print(f"   Sampling {len(filtered)} of {len(other_docs)} documents")

    elif stage == 3:
        # All remaining medium-value documents
        filtered = [a for a in categorized if a["priority"] == 2]
        print(f"\n📊 Stage 3: All remaining documents")
        print(f"   Found {len(filtered)} documents to process")

    else:
        raise ValueError(f"Invalid stage: {stage}")

    return filtered


def download_pdf(history_id: str) -> bytes:
    """Download PDF from PrimeGov API."""
    url = f"{BASE_URL}/api/compilemeetingattachmenthistory/historyattachment/?historyId={history_id}"
    response = requests.get(url, timeout=30)
    response.raise_for_status()
    return response.content


def extract_first_n_pages(pdf_content: bytes, max_pages: int = 40) -> bytes:
    """
    Extract the first N pages from a PDF.

    Args:
        pdf_content: Original PDF content as bytes
        max_pages: Maximum number of pages to extract (default: 40)

    Returns:
        New PDF content with only the first N pages
    """
    # Read the PDF
    reader = PdfReader(io.BytesIO(pdf_content))

    # If PDF has <= max_pages, return original
    if len(reader.pages) <= max_pages:
        return pdf_content

    # Create a new PDF with only the first max_pages
    writer = PdfWriter()
    for page_num in range(max_pages):
        writer.add_page(reader.pages[page_num])

    # Write to bytes
    output_buffer = io.BytesIO()
    writer.write(output_buffer)
    output_buffer.seek(0)

    return output_buffer.read()


MODEL = "claude-haiku-5-5"

# Batch API pricing for Claude Haiku 5.5 (50% of standard) for prompts up to
# 100K tokens; a longer prompt is billed at 5x these rates.
INPUT_COST_PER_M = 0.05
OUTPUT_COST_PER_M = 0.25
LONG_PROMPT_TOKENS = 100_000
LONG_PROMPT_MULTIPLIER = 5

# Pages sent per attempt. A PDF page runs ~2,500 tokens, so 40 pages keeps a
# request under the 100K-token price tier; the substance of a staff report is
# at the front. A PDF whose request errors is retried with fewer pages on the
# next run, and given up on after the last size.
PAGE_LIMITS = [40, 20, 10]

# Keep each batch well under the API's 256 MB request limit (base64 adds ~33%)
MAX_BATCH_BYTES = 150 * 1024 * 1024

BATCH_STATE_FILE = Path("data/pdf_batches.json")

PROMPT_TEMPLATE = """You are analyzing a Los Angeles City Council document for council file {council_file}.

Document name: {filename}

Please provide a concise summary (2-4 paragraphs) that covers:

1. **What is being proposed?** - The main action or recommendation
2. **Why?** - The rationale, background, or problem being addressed
3. **Key details** - Important numbers, dates, locations, or stakeholders
4. **Impact** - Who this affects and how

Focus on information that would help a resident understand what's happening and why it matters.
If this is a motion, explain what the motion is asking for.
If this is a committee report, explain the committee's recommendation and reasoning.
If this is an appeal, explain what is being appealed and the appellant's concerns."""


def load_batch_state() -> Dict:
    if BATCH_STATE_FILE.exists():
        with open(BATCH_STATE_FILE) as f:
            return json.load(f)
    return {"batches": [], "failures": {}}


def save_batch_state(state: Dict):
    with open(BATCH_STATE_FILE, "w") as f:
        json.dump(state, f, indent=2, sort_keys=True)


def save_summary(history_id: str, summary: str, attachment: Dict, usage_stats: Dict):
    """Save PDF summary to JSON file."""
    output_file = PDF_SUMMARIES_DIR / f"{history_id}.json"

    data = {
        "historyId": history_id,
        "council_file": attachment["council_file"],
        "meeting_id": attachment.get("meeting_id"),
        "original_filename": attachment.get("title", ""),
        "category": attachment.get("category", "unknown"),
        "summary": summary,
        "processing": {
            "model": MODEL,
            "batch": True,
            "input_tokens": usage_stats["input_tokens"],
            "output_tokens": usage_stats["output_tokens"],
            "cost_usd": usage_stats["cost_usd"]
        }
    }

    with open(output_file, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def build_request(history_id: str, pdf_content: bytes, attachment: Dict) -> Request:
    pdf_base64 = base64.standard_b64encode(pdf_content).decode("utf-8")
    prompt = PROMPT_TEMPLATE.format(council_file=attachment["council_file"],
                                    filename=attachment.get("title", ""))
    return Request(
        custom_id=history_id,
        params=MessageCreateParamsNonStreaming(
            model=MODEL,
            max_tokens=2048,
            # A plain summary needs no reasoning; with thinking off, max_tokens
            # is all answer
            thinking={"type": "disabled"},
            output_config={"effort": "low"},
            messages=[{
                "role": "user",
                "content": [
                    {"type": "document",
                     "source": {"type": "base64", "media_type": "application/pdf", "data": pdf_base64}},
                    {"type": "text", "text": prompt},
                ],
            }],
        ),
    )


def collect_batches(client: Anthropic, state: Dict) -> Tuple[int, int, float]:
    """Save results from batches that have finished. Returns (saved, failed, cost)."""
    saved = failed = 0
    cost = 0.0
    still_open = []

    for batch_info in state["batches"]:
        batch = client.messages.batches.retrieve(batch_info["id"])
        if batch.processing_status != "ended":
            print(f"   ⏳ Batch {batch.id} still {batch.processing_status} "
                  f"({batch.request_counts.processing} left)")
            still_open.append(batch_info)
            continue

        print(f"   📥 Collecting batch {batch.id}")
        for result in client.messages.batches.results(batch.id):
            history_id = result.custom_id
            attachment = batch_info["docs"].get(history_id, {})
            message = result.result.message if result.result.type == "succeeded" else None
            text = ""
            if message is not None and message.stop_reason in ("end_turn", "max_tokens"):
                text = "".join(b.text for b in message.content if b.type == "text").strip()

            if not text:
                reason = result.result.type
                if result.result.type == "errored":
                    reason = f"{result.result.error.error.type}: {result.result.error.error.message}"
                elif message is not None:
                    reason = f"stop_reason={message.stop_reason}"
                print(f"   ❌ {attachment.get('title', history_id)}: {reason}")
                state["failures"][history_id] = state["failures"].get(history_id, 0) + 1
                failed += 1
                continue

            usage = message.usage
            doc_cost = (usage.input_tokens * INPUT_COST_PER_M + usage.output_tokens * OUTPUT_COST_PER_M) / 1_000_000
            if usage.input_tokens > LONG_PROMPT_TOKENS:
                doc_cost *= LONG_PROMPT_MULTIPLIER
            save_summary(history_id, text, attachment,
                         {"input_tokens": usage.input_tokens, "output_tokens": usage.output_tokens,
                          "cost_usd": doc_cost})
            state["failures"].pop(history_id, None)
            cost += doc_cost
            saved += 1

    state["batches"] = still_open
    return saved, failed, cost


def submit_batches(client: Anthropic, state: Dict, documents: List[Dict], max_minutes: float = None) -> int:
    """Download PDFs and submit them as one or more batches. Returns docs submitted."""
    started = time.monotonic()
    submitted = 0
    pending, pending_docs, pending_bytes = [], {}, 0

    def flush():
        nonlocal pending, pending_docs, pending_bytes, submitted
        if not pending:
            return
        batch = client.messages.batches.create(requests=pending)
        state["batches"].append({"id": batch.id, "docs": pending_docs})
        save_batch_state(state)  # record each batch as soon as it exists
        print(f"   📤 Submitted batch {batch.id} with {len(pending)} PDFs")
        submitted += len(pending)
        pending, pending_docs, pending_bytes = [], {}, 0

    for i, attachment in enumerate(documents, 1):
        if max_minutes is not None and time.monotonic() - started > max_minutes * 60:
            print(f"\n⏱️  Time budget of {max_minutes:g} min reached; "
                  f"{len(documents) - i + 1} document(s) left for the next run")
            break

        history_id = attachment["historyId"]
        attempts = state["failures"].get(history_id, 0)
        try:
            pdf_content = download_pdf(history_id)
        except Exception as e:
            print(f"   ⚠️  Download failed for {attachment.get('title', history_id)}: {e}")
            continue
        try:
            pdf_content = extract_first_n_pages(pdf_content, max_pages=PAGE_LIMITS[attempts])
        except Exception as e:
            # pypdf can't read every PDF; send it whole and let the API decide
            print(f"   ⚠️  Couldn't trim {attachment.get('title', history_id)} ({e}); sending as is")

        size = len(pdf_content) * 4 // 3
        if pending_bytes + size > MAX_BATCH_BYTES:
            flush()
        pending.append(build_request(history_id, pdf_content, attachment))
        pending_docs[history_id] = {k: attachment.get(k) for k in
                                    ("council_file", "meeting_id", "title", "category")}
        pending_bytes += size

    flush()
    return submitted


def process_documents(documents: List[Dict], stage: int, max_minutes: float = None,
                      limit: int = None):
    """Collect finished batches, then submit new PDFs as batches.

    Batches usually finish within an hour (at most 24h), so a run saves the
    summaries from the previous run's batches and leaves its own for the next.
    """
    print(f"\n{'=' * 70}")
    print(f"Processing Stage {stage} (Message Batches, {MODEL})")
    print(f"{'=' * 70}")

    if not os.getenv('ANTHROPIC_API_KEY'):
        print("\n❌ Error: ANTHROPIC_API_KEY environment variable not set")
        return 1

    client = Anthropic()
    state = load_batch_state()

    print("\n📥 Collecting finished batches...")
    saved, failed, cost = collect_batches(client, state)
    save_batch_state(state)

    # Drop PDFs summarized just now, still in a batch, or given up on, then
    # take the newest council files first
    in_flight = {hid for b in state["batches"] for hid in b["docs"]}
    documents = [d for d in documents
                 if d["historyId"] not in in_flight
                 and state["failures"].get(d["historyId"], 0) < len(PAGE_LIMITS)
                 and not (PDF_SUMMARIES_DIR / f"{d['historyId']}.json").exists()]
    if limit is not None and len(documents) > limit:
        documents.sort(key=lambda a: a.get("last_seen", ""), reverse=True)
        print(f"   Limiting to the {limit} most recent of {len(documents)} documents")
        documents = documents[:limit]

    print(f"\n📤 Submitting up to {len(documents)} new PDFs...")
    submitted = submit_batches(client, state, documents, max_minutes)
    save_batch_state(state)

    print("\n" + "=" * 70)
    print(f"✅ Stage {stage} Complete")
    print(f"   Summaries saved: {saved} (cost ${cost:.4f})")
    print(f"   Failed: {failed} (retried with fewer pages next run)")
    print(f"   Submitted: {submitted} PDFs in {len(state['batches'])} open batch(es)")
    print("=" * 70)

    return 0


def show_stats(attachments: List[Dict]):
    """Show statistics about documents by category."""
    categorized = []
    for attachment in attachments:
        category, priority = categorize_document(attachment.get("title", ""))
        categorized.append((category, priority))

    from collections import Counter
    category_counts = Counter(cat for cat, _ in categorized)

    print("\n📊 Document Statistics:")
    print("\nHigh-value (Stage 1):")
    for category in ["staff_report", "appeal", "findings", "conditions"]:
        count = category_counts.get(category, 0)
        if count > 0:
            print(f"   {category}: {count}")

    high_value_total = sum(1 for _, p in categorized if p == 1)
    print(f"   TOTAL HIGH-VALUE: {high_value_total}")

    print("\nLow-value (Skip):")
    for category in ["skip_procedural", "skip_speaker_cards", "skip_noe", "skip_url_link"]:
        count = category_counts.get(category, 0)
        if count > 0:
            print(f"   {category}: {count}")

    low_value_total = sum(1 for _, p in categorized if p == 0)
    print(f"   TOTAL LOW-VALUE (SKIP): {low_value_total}")

    print("\nOther (Stage 2 sample):")
    other_count = category_counts.get("other", 0)
    print(f"   other: {other_count}")

    print(f"\nTotal documents: {len(attachments)}")


def main():
    """Main entry point."""
    import argparse

    parser = argparse.ArgumentParser(description="Process PDFs with smart filtering and staging")
    parser.add_argument("--stage", type=int, choices=[1, 2, 3], required=True,
                        help="Processing stage: 1=high-value, 2=sample other, 3=all remaining")
    parser.add_argument("--sample-size", type=int, default=150,
                        help="Number of 'other' docs to sample in stage 2 (default: 150)")
    parser.add_argument("--stats-only", action="store_true",
                        help="Show statistics only, don't process")
    parser.add_argument("--limit", type=int, default=None,
                        help="Process at most N documents, newest council files first")
    parser.add_argument("--max-minutes", type=float, default=None,
                        help="Stop starting new documents after this many minutes")
    parser.add_argument("--yes", "-y", action="store_true",
                        help="Skip confirmation prompt and start processing immediately")

    args = parser.parse_args()

    print("=" * 70)
    print("Staged PDF Processing for Council Files")
    print("=" * 70)

    # Load all attachments
    print("\n📂 Loading council file data...")
    all_attachments = load_all_attachments()
    print(f"   Found {len(all_attachments)} attachments without summaries")

    # Show stats if requested
    if args.stats_only:
        show_stats(all_attachments)
        return 0

    # Filter documents for this stage
    documents = filter_and_stage_documents(all_attachments, args.stage, args.sample_size)

    if not documents:
        print("\n✅ No documents to process in this stage")
        return 0

    # Estimate cost: ~25K input tokens per PDF at Batch API Haiku 5.5 rates
    cost_per_pdf = 25_000 * INPUT_COST_PER_M / 1_000_000
    estimated_cost = min(len(documents), args.limit or len(documents)) * cost_per_pdf
    print(f"\n💰 Estimated cost: up to ${estimated_cost:.2f} (~${cost_per_pdf:.4f} per document)")

    # Confirm before proceeding (unless --yes flag)
    if not args.yes:
        response = input("\nProceed with processing? [y/N]: ")
        if response.lower() != 'y':
            print("Cancelled.")
            return 0
    else:
        print("\n🚀 Starting processing (--yes flag provided)...")

    # Process documents
    return process_documents(documents, args.stage, args.max_minutes, args.limit)


if __name__ == "__main__":
    exit(main())
