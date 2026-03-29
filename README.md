# readwise-to-anki

Automatically turns short vocabulary highlights from Readwise (via Kobo) into Anki flashcards.

## Architecture

```
Readwise → [GitHub Actions, daily] → GitHub Gist → [Local script] → Anki
```

1. **Cloud (GitHub Actions)**: Fetches highlights from Readwise, filters to short phrases (≤3 words), looks up definitions via the [Free Dictionary API](https://dictionaryapi.dev/), stages results to a private GitHub Gist, and deletes processed highlights from Readwise.

2. **Local (`sync_to_anki.py`)**: Reads staged cards from the Gist, pushes them to Anki via [AnkiConnect](https://foosoft.net/projects/anki-connect/), and clears synced entries from the Gist.

## Setup

### 1. Prerequisites

- **Anki** with the [AnkiConnect](https://ankiweb.net/shared/info/2055492159) plugin installed (code: `2055492159`)
- A **Readwise** account with an API token
- A **GitHub** account
- Python 3.9+

### 2. Create the private Gist

1. Go to [gist.github.com](https://gist.github.com)
2. Create a **secret** gist with filename `vocab_cards.json` and content `[]`
3. Note the Gist ID from the URL

### 3. Create a GitHub PAT

1. Go to [GitHub Settings → Tokens](https://github.com/settings/personal-access-tokens)
2. Create a fine-grained token with **Gists** read/write permission
3. Save the token

### 4. Set up the GitHub repo

1. Create a new **private** GitHub repo
2. Copy the contents of this project into it
3. Add these **Repository Secrets** (`Settings → Secrets and variables → Actions`):
   - `READWISE_TOKEN` — your [Readwise access token](https://readwise.io/access_token)
   - `GIST_ID` — from step 2
   - `GIST_PAT` — from step 3

### 5. Set up the local script

```bash
# Clone your repo locally
pip install requests

# Copy and edit the config
cp .env.example .env
# Fill in GIST_ID and GIST_PAT
```

### 6. Run the local sync

Whenever Anki is open:

```bash
python scripts/sync_to_anki.py
```

**Optional — auto-run on Anki startup (macOS):**

Add to Anki's `addon21` folder or use a login hook / LaunchAgent that runs the script when Anki launches.

**Optional — cron (runs every 30 min, only succeeds when Anki is open):**

```bash
*/30 * * * * cd /path/to/readwise-to-anki && python scripts/sync_to_anki.py >> /tmp/anki_sync.log 2>&1
```

## How it works

### Highlight filtering

A Readwise highlight is treated as a vocabulary entry if it contains **≤3 words** and is ASCII text. This catches single words and short phrases like "fait accompli" or "raison d'être" (for non-ASCII, you can adjust the filter in `fetch_and_stage.py`).

### Definition lookup

Uses the free [Dictionary API](https://dictionaryapi.dev/). If a definition isn't found (common for obscure words or multi-word phrases), the highlight is **left in Readwise** and retried on the next run. You can manually add definitions by editing the Gist.

### Card format

| Front | Back |
|-------|------|
| *effulgent* | *(adjective) shining brightly; radiant* |

Cards are tagged `readwise-vocab` in Anki for easy filtering.

### Duplicate handling

- The cloud script skips terms already staged in the Gist
- The local script skips terms that already exist in the target Anki deck
- Both sides are idempotent — safe to re-run

## Customization

| Setting | Where | Default |
|---------|-------|---------|
| Schedule | `.github/workflows/fetch_vocab.yml` | Daily at 7 AM UTC |
| Max word count | Workflow env `MAX_WORDS` | 3 |
| Anki deck name | `.env` → `ANKI_DECK` | Vocabulary |
| Anki note type | `.env` → `ANKI_MODEL` | Basic |
| Non-ASCII words | `fetch_and_stage.py` | Filtered out (remove `isascii()` check to include) |
