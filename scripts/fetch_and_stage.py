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
import re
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
# Text cleaning
# ---------------------------------------------------------------------------
def clean_term(raw: str) -> str:
    """Normalize a highlight for dictionary lookup.

    - Strip whitespace
    - Lowercase
    - Remove leading/trailing punctuation (keeps internal hyphens/apostrophes)
    """
    text = raw.strip().lower()
    text = re.sub(r'^[^\w]+', '', text)   # leading punctuation
    text = re.sub(r'[^\w]+$', '', text)   # trailing punctuation
    return text.strip()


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


def fetch_all_books() -> dict[int, str]:
    """Fetch all books from Readwise. Returns {book_id: title}."""
    books = {}
    url = f"{READWISE_API}/books/"
    params = {"page_size": 1000}

    while url:
        resp = requests.get(url, headers=_readwise_headers(), params=params)
        resp.raise_for_status()
        data = resp.json()
        for b in data.get("results", []):
            books[b["id"]] = b.get("title", f"(book {b['id']})")
        url = data.get("next")
        params = {}

    return books


def delete_highlight(highlight_id: int) -> None:
    """Delete a single highlight from Readwise."""
    url = f"{READWISE_API}/highlights/{highlight_id}/"
    resp = requests.delete(url, headers=_readwise_headers())
    if resp.status_code not in (204, 200):
        print(f"  Warning: failed to delete highlight {highlight_id}: {resp.status_code}")


def _readwise_headers() -> dict:
    return {"Authorization": f"Token {READWISE_TOKEN}"}


# ---------------------------------------------------------------------------
# Dictionary lookup
# ---------------------------------------------------------------------------
def lookup_definition(term: str) -> str | None:
    """Look up a concise definition using the Free Dictionary API.

    Returns the first available definition, or None if not found.
    """
    url = f"{DICTIONARY_API}/{requests.utils.quote(term)}"
    try:
        resp = requests.get(url, timeout=10)
        if resp.status_code != 200:
            return None
        data = resp.json()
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
        book_titles = fetch_all_books()
        print(f"  Fetched {len(book_titles)} books from Readwise")

        # Find matching book IDs
        matching_ids = {
            bid for bid, title in book_titles.items()
            if book_filter.lower() in title.lower()
        }
        matched_names = [book_titles[bid] for bid in matching_ids]

        if not matching_ids:
            print(f"  No books matching '{book_filter}'. Available titles:")
            for title in sorted(set(book_titles.values())):
                print(f"    - {title}")
            return

        print(f"  Filtered to book(s): {', '.join(matched_names)}")

        highlights = [h for h in highlights if h.get("book_id") in matching_ids]
        print(f"  {len(highlights)} highlights in matched book(s)")

    # 2. Filter to short phrases and clean
    vocab_highlights = []
    for h in highlights:
        raw = h.get("text", "").strip()
        cleaned = clean_term(raw)
        word_count = len(cleaned.split())
        if 1 <= word_count <= MAX_WORDS and cleaned:
            h["_cleaned"] = cleaned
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
        term = h["_cleaned"]
        if term in existing_terms:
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
            existing_terms.add(term)  # prevent duplicates within same run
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