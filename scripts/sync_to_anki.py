"""
sync_to_anki.py

Runs locally (manually, on startup, or via cron).
1. Reads staged vocabulary cards from a private GitHub Gist
2. Creates Anki cards via AnkiConnect (with duplicate checking)
3. Removes successfully synced cards from the Gist

Requirements:
  - Anki running with AnkiConnect plugin installed (code: 2055492159)
  - pip install requests
  - Environment variables or .env file (see below)

Usage:
  python sync_to_anki.py

Environment variables:
  GIST_ID       - ID of the private Gist
  GIST_PAT      - GitHub PAT with gist scope
  ANKI_DECK     - Target deck name (default: "Vocabulary")
  ANKI_MODEL    - Note type / model name (default: "Basic")
  ANKI_CONNECT  - AnkiConnect URL (default: "http://localhost:8765")
"""

import json
import os
import sys

import requests

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
GIST_ID = os.environ.get("GIST_ID", "")
GIST_PAT = os.environ.get("GIST_PAT", "")
ANKI_DECK = os.environ.get("ANKI_DECK", "Vocabulary")
ANKI_MODEL = os.environ.get("ANKI_MODEL", "Basic")
ANKI_CONNECT = os.environ.get("ANKI_CONNECT", "http://localhost:8765")
GIST_FILENAME = "vocab_cards.json"


# ---------------------------------------------------------------------------
# Load .env file if present (simple key=value parsing)
# ---------------------------------------------------------------------------
def load_dotenv(path: str = ".env") -> None:
    if not os.path.exists(path):
        return
    with open(path) as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, _, value = line.partition("=")
                os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


# ---------------------------------------------------------------------------
# Gist helpers
# ---------------------------------------------------------------------------
def read_gist() -> list[dict]:
    resp = requests.get(
        f"https://api.github.com/gists/{GIST_ID}",
        headers=_gist_headers(),
    )
    resp.raise_for_status()
    files = resp.json().get("files", {})
    if GIST_FILENAME not in files:
        return []
    content = files[GIST_FILENAME].get("content", "[]")
    return json.loads(content)


def write_gist(cards: list[dict]) -> None:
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
# AnkiConnect helpers
# ---------------------------------------------------------------------------
def anki_request(action: str, **params) -> dict:
    """Send a request to AnkiConnect."""
    payload = {"action": action, "version": 6, "params": params}
    try:
        resp = requests.post(ANKI_CONNECT, json=payload, timeout=10)
        resp.raise_for_status()
        result = resp.json()
        if result.get("error"):
            raise RuntimeError(f"AnkiConnect error: {result['error']}")
        return result
    except requests.ConnectionError:
        print("ERROR: Cannot connect to AnkiConnect. Is Anki running?")
        sys.exit(1)


def ensure_deck_exists(deck_name: str) -> None:
    """Create the deck if it doesn't already exist."""
    anki_request("createDeck", deck=deck_name)


def get_existing_terms(deck_name: str) -> set[str]:
    """Fetch all Front field values already in the deck to prevent duplicates."""
    result = anki_request("findNotes", query=f'"deck:{deck_name}"')
    note_ids = result.get("result", [])
    if not note_ids:
        return set()

    result = anki_request("notesInfo", notes=note_ids)
    notes = result.get("result", [])
    terms = set()
    for note in notes:
        front = note.get("fields", {}).get("Front", {}).get("value", "")
        if front:
            terms.add(front.strip().lower())
    return terms


def add_note(term: str, definition: str) -> int | None:
    """Add a note to Anki. Returns note ID or None if duplicate."""
    result = anki_request(
        "addNote",
        note={
            "deckName": ANKI_DECK,
            "modelName": ANKI_MODEL,
            "fields": {
                "Front": term,
                "Back": definition,
            },
            "options": {
                "allowDuplicate": False,
                "duplicateScope": "deck",
            },
            "tags": ["readwise-vocab"],
        },
    )
    return result.get("result")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main() -> None:
    load_dotenv()

    # Re-read env after dotenv
    global GIST_ID, GIST_PAT, ANKI_DECK, ANKI_MODEL, ANKI_CONNECT
    GIST_ID = os.environ.get("GIST_ID", GIST_ID)
    GIST_PAT = os.environ.get("GIST_PAT", GIST_PAT)
    ANKI_DECK = os.environ.get("ANKI_DECK", ANKI_DECK)
    ANKI_MODEL = os.environ.get("ANKI_MODEL", ANKI_MODEL)
    ANKI_CONNECT = os.environ.get("ANKI_CONNECT", ANKI_CONNECT)

    if not GIST_ID or not GIST_PAT:
        print("ERROR: GIST_ID and GIST_PAT must be set (env vars or .env file)")
        sys.exit(1)

    # 1. Read staged cards
    cards = read_gist()
    if not cards:
        print("No cards to sync.")
        return

    print(f"Found {len(cards)} staged cards")

    # 2. Ensure deck exists
    ensure_deck_exists(ANKI_DECK)

    # 3. Pre-fetch existing terms from Anki to check duplicates
    existing_terms = get_existing_terms(ANKI_DECK)
    print(f"  {len(existing_terms)} cards already in Anki deck '{ANKI_DECK}'")

    # 4. Add cards to Anki
    synced = []
    failed = []

    for card in cards:
        term = card["term"]
        definition = card["definition"]

        # Skip if already in Anki
        if term.strip().lower() in existing_terms:
            print(f"  ⊘ Already in Anki: {term}")
            synced.append(card)
            continue

        try:
            note_id = add_note(term, definition)
            if note_id:
                print(f"  ✓ Added: {term}")
                synced.append(card)
                existing_terms.add(term.strip().lower())
            else:
                print(f"  ⊘ Duplicate, skipping: {term}")
                synced.append(card)
        except RuntimeError as e:
            if "duplicate" in str(e).lower():
                print(f"  ⊘ Duplicate: {term}")
                synced.append(card)
            else:
                print(f"  ✗ Failed: {term} — {e}")
                failed.append(card)

    # 5. Update Gist — keep only failed cards for retry
    write_gist(failed)
    print(f"\nSynced {len(synced)} cards to Anki '{ANKI_DECK}'")
    if failed:
        print(f"{len(failed)} cards failed and will retry next run")


if __name__ == "__main__":
    main()