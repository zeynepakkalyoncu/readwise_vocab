"""
fetch_and_stage.py

Runs in GitHub Actions on a schedule.
1. Fetches all highlights from Readwise
2. Filters to short phrases (≤ MAX_WORDS words)
3. Looks up definitions via Free Dictionary API
4. Appends new cards to a private GitHub Gist (JSON)
5. Deletes processed highlights from Readwise
"""

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone

import requests

# ---------------------------------------------------------------------------
# Config from environment
# ---------------------------------------------------------------------------
READWISE_TOKEN = os.environ["READWISE_TOKEN"]
GIST_ID = os.environ["GIST_ID"]
GIST_PAT = os.environ["GITHUB_TOKEN"]  # A PAT with gist scope
MAX_WORDS = int(os.environ.get("MAX_WORDS", "3"))

READWISE_API = "https://readwise.io/api/v2"
DICTIONARY_API = "https://api.dictionaryapi.dev/api/v2/entries/en"
GIST_FILENAME = "vocab_cards.json"


# ---------------------------------------------------------------------------
# Readwise helpers
# ---------------------------------------------------------------------------
def fetch_all_highlights() -> list[dict]:
    """Fetch all highlights from Readwise, handling pagination."""
    highlights = []
    url = f"{READWISE_API}/highlights/"
    params = {"page_size": 1000}

    while url:
        resp = requests.get(url, headers=_readwise_headers(), params=params)
        resp.raise_for_status()
        data = resp.json()
        highlights.extend(data.get("results", []))
        url = data.get("next")
        params = {}  # next URL already includes params

    return highlights


def delete_highlight(highlight_id: int) -> None:
    """Delete a single highlight from Readwise."""
    url = f"{READWISE_API}/highlights/{highlight_id}/"
    resp = requests.delete(url, headers=_readwise_headers())
    if resp.status_code not in (204, 200):
        print(f"  Warning: failed to delete highlight {highlight_id}: {resp.status_code}")


def _readwise_headers() -> dict:
    return {"Authorization": f"Token {READWISE_TOKEN}"}


def fetch_book_title(book_id: int) -> str:
    """Fetch a book's title from Readwise by its ID."""
    url = f"{READWISE_API}/books/{book_id}/"
    try:
        resp = requests.get(url, headers=_readwise_headers())
        resp.raise_for_status()
        return resp.json().get("title", f"(book {book_id})")
    except Exception:
        return f"(book {book_id})"


# ---------------------------------------------------------------------------
# Dictionary lookup
# ---------------------------------------------------------------------------
def lookup_definition(term: str) -> str | None:
    """Look up a concise definition using the Free Dictionary API.

    Returns the first available definition, or None if not found.
    """
    url = f"{DICTIONARY_API}/{requests.utils.quote(term.lower())}"
    try:
        resp = requests.get(url, timeout=10)
        if resp.status_code != 200:
            return None
        data = resp.json()
        # Navigate: [0].meanings[0].definitions[0].definition
        for entry in data:
            for meaning in entry.get("meanings", []):
                part_of_speech = meaning.get("partOfSpeech", "")
                for defn in meaning.get("definitions", []):
                    text = defn.get("definition", "").strip()
                    if text:
                        prefix = f"({part_of_speech}) " if part_of_speech else ""
                        return f"{prefix}{text}"
    except Exception as e:
        print(f"  Dictionary lookup failed for '{term}': {e}")
    return None


# ---------------------------------------------------------------------------
# Gist helpers
# ---------------------------------------------------------------------------
def read_gist() -> list[dict]:
    """Read current cards from the Gist."""
    resp = requests.get(
        f"https://api.github.com/gists/{GIST_ID}",
        headers=_gist_headers(),
    )
    resp.raise_for_status()
    files = resp.json().get("files", {})
    if GIST_FILENAME not in files:
        return []
    content = files[GIST_FILENAME].get("content", "[]")
    try:
        return json.loads(content)
    except json.JSONDecodeError:
        return []


def write_gist(cards: list[dict]) -> None:
    """Overwrite the Gist file with updated cards list."""
    resp = requests.patch(
        f"https://api.github.com/gists/{GIST_ID}",
        headers=_gist_headers(),
        json={"files": {GIST_FILENAME: {"content": json.dumps(cards, indent=2)}}},
    )
    resp.raise_for_status()


def _gist_headers() -> dict:
    return {
        "Authorization": f"token {GIST_PAT}",
        "Accept": "application/vnd.github+json",
    }


# ---------------------------------------------------------------------------
# Main pipeline
# ---------------------------------------------------------------------------
def parse_args():
    parser = argparse.ArgumentParser(description="Fetch vocab highlights from Readwise")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview what would happen without writing to Gist or deleting from Readwise",
    )
    parser.add_argument(
        "--book",
        type=str,
        default=None,
        help="Filter to highlights from a specific book (case-insensitive substring match on title)",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    dry_run = args.dry_run
    book_filter = args.book

    if dry_run:
        print("=" * 60)
        print("  DRY RUN — no writes to Gist, no deletes from Readwise")
        print("=" * 60)

    print(f"[{datetime.now(timezone.utc).isoformat()}] Starting fetch_and_stage")

    # 1. Fetch highlights
    highlights = fetch_all_highlights()
    print(f"  Fetched {len(highlights)} total highlights from Readwise")

    # 1b. Filter by book if requested
    if book_filter:
        # Build a cache of book_id → title for highlights we have
        book_ids = {h.get("book_id") for h in highlights if h.get("book_id")}
        book_titles = {}
        for bid in book_ids:
            book_titles[bid] = fetch_book_title(bid)
            time.sleep(0.2)

        filtered = []
        for h in highlights:
            bid = h.get("book_id")
            title = book_titles.get(bid, "")
            if book_filter.lower() in title.lower():
                filtered.append(h)

        matched_books = {
            book_titles[h["book_id"]]
            for h in filtered
            if h.get("book_id") in book_titles
        }
        print(f"  Filtered to book(s): {', '.join(matched_books) or '(no match)'}")
        print(f"  {len(filtered)} highlights match (from {len(highlights)} total)")
        highlights = filtered

    # 2. Filter to short phrases
    vocab_highlights = []
    for h in highlights:
        text = h.get("text", "").strip()
        word_count = len(text.split())
        if 1 <= word_count <= MAX_WORDS and text.isascii():
            vocab_highlights.append(h)

    print(f"  Found {len(vocab_highlights)} vocabulary highlights (≤{MAX_WORDS} words)")

    if not vocab_highlights:
        print("  Nothing to process. Done.")
        return

    # 3. Read existing staged cards to avoid duplicates
    if not dry_run:
        existing_cards = read_gist()
        existing_terms = {c["term"].lower() for c in existing_cards}
        print(f"  {len(existing_cards)} cards already staged in Gist")
    else:
        existing_cards = []
        existing_terms = set()

    # 4. Look up definitions and build new cards
    new_cards = []
    processed_ids = []

    for h in vocab_highlights:
        term = h["text"].strip()
        if term.lower() in existing_terms:
            print(f"  Skipping duplicate: '{term}'")
            processed_ids.append(h["id"])
            continue

        definition = lookup_definition(term)
        if definition:
            card = {
                "term": term,
                "definition": definition,
                "source_book": h.get("book_id"),
                "highlight_id": h["id"],
                "added_utc": datetime.now(timezone.utc).isoformat(),
            }
            new_cards.append(card)
            processed_ids.append(h["id"])
            print(f"  ✓ '{term}': {definition[:80]}...")
        else:
            print(f"  ✗ No definition found for '{term}' — skipping (will retry next run)")

        # Be polite to the free API
        time.sleep(0.3)

    # 5. Summary
    print(f"\n  --- Results ---")
    print(f"  Cards to stage: {len(new_cards)}")
    print(f"  Highlights to delete: {len(processed_ids)}")

    if dry_run:
        print("\n  [DRY RUN] Would create these cards:")
        for c in new_cards:
            print(f"    {c['term']:30s} → {c['definition'][:50]}")
        print("\n  [DRY RUN] No changes made. Run without --dry-run to execute.")
        return

    # 6. Write new cards to Gist
    if new_cards:
        all_cards = existing_cards + new_cards
        write_gist(all_cards)
        print(f"  Staged {len(new_cards)} new cards to Gist (total: {len(all_cards)})")

    # 7. Delete processed highlights from Readwise
    for hid in processed_ids:
        delete_highlight(hid)
        time.sleep(0.2)
    print(f"  Deleted {len(processed_ids)} highlights from Readwise")

    print("  Done!")


if __name__ == "__main__":
    main()