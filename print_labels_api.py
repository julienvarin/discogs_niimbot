#!/usr/bin/env python3
"""
API-only Discogs label print script.
Fetches collection directly from Discogs API → interactive search → label generation → preview → print.

No CSV export needed. Uses a personal Discogs token stored in ~/.discogs_token.
"""

import asyncio
import json
import os
import re
import sys
import tty
import termios
import math
import time
import subprocess
from datetime import datetime

import requests
from PIL import Image, ImageDraw, ImageFont

from generate_label_png import generate_label, LABEL_WIDTH, LABEL_HEIGHT


# === Constants ===

TOKEN_PATH = os.path.expanduser("~/.discogs_token")
API_BASE = "https://api.discogs.com"
USER_AGENT = "DiscogsNiimbot/1.0"


# === Token management ===

def load_token():
    """Read Discogs personal token from $DISCOGS_TOKEN or ~/.discogs_token, prompting on first run."""
    env_token = os.environ.get("DISCOGS_TOKEN", "").strip()
    if env_token:
        return env_token
    if os.path.exists(TOKEN_PATH):
        with open(TOKEN_PATH) as f:
            token = f.read().strip()
        if token:
            return token

    print("\nNo Discogs token found.")
    print("Generate one at: https://www.discogs.com/settings/developers")
    print("Click 'Generate new token', then paste it here.\n")
    token = input("Token: ").strip()
    if not token:
        print("No token provided. Exiting.")
        sys.exit(1)
    with open(TOKEN_PATH, 'w') as f:
        f.write(token)
    os.chmod(TOKEN_PATH, 0o600)
    print(f"Token saved to {TOKEN_PATH}")
    return token


def api_headers(token):
    """Return headers for authenticated Discogs API requests."""
    return {
        "Authorization": f"Discogs token={token}",
        "User-Agent": USER_AGENT,
    }


# === API helpers ===

def api_get(endpoint, token, params=None, _retries=3):
    """Make an authenticated GET request to the Discogs API. Returns parsed JSON or None."""
    url = f"{API_BASE}{endpoint}" if endpoint.startswith("/") else endpoint
    resp = requests.get(url, headers=api_headers(token), params=params)
    if resp.status_code == 401:
        print("Error: invalid Discogs token. Delete ~/.discogs_token and re-run.")
        sys.exit(1)
    if resp.status_code == 429:
        print("  Rate limited. Waiting 60s...")
        time.sleep(60)
        return api_get(endpoint, token, params, _retries)
    if resp.status_code >= 500 and _retries > 0:
        print(f"  Server error {resp.status_code}, retrying in 3s...")
        time.sleep(3)
        return api_get(endpoint, token, params, _retries - 1)
    if resp.status_code != 200:
        print(f"  API error {resp.status_code}: {endpoint}")
        return None
    return resp.json()


def get_username(token):
    """Get the authenticated user's username."""
    data = api_get("/oauth/identity", token)
    if not data:
        print("Error: could not fetch identity. Check your token.")
        sys.exit(1)
    return data["username"]


# === Collection cache ===

CACHE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".collection_cache.json")


def save_cache(collection):
    """Save collection to local JSON cache."""
    with open(CACHE_PATH, 'w') as f:
        json.dump(collection, f)


def load_cache():
    """Load collection from local JSON cache. Returns list or None."""
    if not os.path.exists(CACHE_PATH):
        return None
    try:
        with open(CACHE_PATH) as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return None


# === Collection loading ===

def fetch_collection_pages(token, username, max_pages=None, quiet=False):
    """Fetch collection pages from Discogs API. Returns list of dicts."""
    collection = []
    page = 1
    total_items = None

    while True:
        if max_pages and page > max_pages:
            break

        data = api_get(
            f"/users/{username}/collection/folders/0/releases",
            token,
            params={"per_page": 100, "sort": "added", "sort_order": "desc", "page": page},
        )
        if not data:
            break

        pagination = data.get("pagination", {})
        total_pages = pagination.get("pages", 1)
        if total_items is None:
            total_items = pagination.get("items", 0)

        for item in data.get("releases", []):
            info = item.get("basic_information", {})
            artists = info.get("artists", [])
            labels = info.get("labels", [])
            # The folder-releases endpoint already returns custom-field values
            # for each instance under "notes" — capture them so we don't need
            # a separate /instances/{id} GET later, and so the editor has
            # current values available offline.
            fields_map = {}
            for note in item.get("notes", []) or []:
                fid = note.get("field_id")
                if fid is not None:
                    fields_map[str(fid)] = note.get("value", "")
            collection.append({
                "release_id": info.get("id"),
                "artist": artists[0]["name"] if artists else "Unknown",
                "title": info.get("title", ""),
                "label": labels[0]["name"] if labels else "",
                "year": info.get("year", ""),
                "instance_id": item.get("instance_id"),
                "folder_id": item.get("folder_id", 0),
                "collection_fields": fields_map,
            })

        # Progress bar (skip in quiet mode, e.g. during interactive refresh)
        if not quiet and total_items and total_items > 0:
            pct = len(collection) / total_items
            bar_w = 30
            filled = int(bar_w * pct)
            bar = "█" * filled + "░" * (bar_w - filled)
            sys.stdout.write(f"\r  {bar} {len(collection)}/{total_items} releases")
            sys.stdout.flush()

        if page >= total_pages:
            break

        page += 1
        time.sleep(1)  # rate limit

    if not quiet and total_items and total_items > 0:
        sys.stdout.write("\n")
    return collection


def get_collection_size(token, username):
    """Quick check: how many items does the API say are in the collection?"""
    data = api_get(
        f"/users/{username}/collection/folders/0/releases",
        token,
        params={"per_page": 1, "page": 1},
    )
    if data:
        return data.get("pagination", {}).get("items", 0)
    return 0


def load_collection(token, username):
    """Load collection: use cache if available, refresh page 1 for new additions."""
    cached = load_cache()
    if cached:
        # Verify cache is reasonably complete (not a partial save from a failed load)
        api_total = get_collection_size(token, username)
        if api_total and len(cached) < api_total - 100:
            print(f"  Cache has {len(cached)} but collection has {api_total} — re-fetching...")
            collection = fetch_collection_pages(token, username)
            save_cache(collection)
            return collection

        print(f"  Cache: {len(cached)} releases")
        print("  Checking for new additions...")
        page1 = fetch_collection_pages(token, username, max_pages=1)
        cached_ids = {r["release_id"] for r in cached}
        new_records = [r for r in page1 if r["release_id"] not in cached_ids]
        if new_records:
            cached = new_records + cached
            save_cache(cached)
            print(f"  +{len(new_records)} new → {len(cached)} total")
        else:
            print(f"  Up to date.")
        return cached

    # No cache — full fetch
    print("  First run, fetching full collection...")
    collection = fetch_collection_pages(token, username)
    save_cache(collection)
    return collection


def refresh_collection(token, username, existing):
    """Re-fetch page 1 and merge new records into the existing collection."""
    page1 = fetch_collection_pages(token, username, max_pages=1, quiet=True)
    existing_ids = {r["release_id"] for r in existing}
    new_records = [r for r in page1 if r["release_id"] not in existing_ids]
    if new_records:
        result = new_records + existing
        save_cache(result)
        return result
    return existing


# === Field definitions (cached) ===

_field_cache = None  # {field_id: {"name", "type", "options"}}

def get_field_definitions(token, username):
    """Fetch and cache collection custom field definitions.

    Returns a dict keyed by field_id with {"name", "type", "options"}. The
    field_id keys are ints (matching what Discogs returns in the per-instance
    notes payload).
    """
    global _field_cache
    if _field_cache is not None:
        return _field_cache

    data = api_get(f"/users/{username}/collection/fields", token)
    if not data:
        _field_cache = {}
        return _field_cache

    _field_cache = {}
    for field in data.get("fields", []):
        _field_cache[field["id"]] = {
            "name": field.get("name", ""),
            "type": field.get("type", "textarea"),
            "options": field.get("options", []) or [],
        }
    return _field_cache


def find_field_id(fields, *keywords):
    """Return the first field_id whose name (lowercased) contains any keyword."""
    for fid, meta in fields.items():
        name = meta["name"].lower()
        if any(k in name for k in keywords):
            return fid
    return None


def gather_genre_pool(collection, genre_field_id):
    """Build a sorted unique list of past genre/style values across the cache.

    Splits comma-separated values so 'Electronic, Ambient' contributes both
    'Electronic' and 'Ambient' to the autocomplete pool.
    """
    if genre_field_id is None:
        return []
    seen = {}
    key = str(genre_field_id)
    for rec in collection:
        raw = (rec.get("collection_fields") or {}).get(key, "")
        if not raw:
            continue
        for part in str(raw).split(","):
            p = part.strip()
            if not p:
                continue
            seen.setdefault(p.lower(), p)
    return sorted(seen.values(), key=str.lower)


# === Discogs write helpers ===

def update_field_value(token, username, folder_id, release_id, instance_id, field_id, value):
    """POST a new value to a single collection field. Returns True on success.

    Note: the Discogs API cannot actually clear a field — empty/null values
    are silently ignored. Callers should refuse empty input rather than
    pretend a clear succeeded.
    """
    url = (
        f"{API_BASE}/users/{username}/collection/folders/{folder_id}"
        f"/releases/{release_id}/instances/{instance_id}/fields/{field_id}"
    )
    headers = api_headers(token)
    headers["Content-Type"] = "application/json"
    resp = requests.post(url, headers=headers, json={"value": value})
    if resp.status_code == 429:
        time.sleep(60)
        return update_field_value(token, username, folder_id, release_id, instance_id, field_id, value)
    if resp.status_code in (200, 201, 204):
        return True
    if resp.status_code in (401, 403):
        print(f"  Discogs rejected the write ({resp.status_code}): your token must belong to '{username}'.")
    else:
        print(f"  Discogs write error {resp.status_code}: {resp.text[:200]}")
    return False


# === Print tracking (local log + Discogs sync) ===
#
# Every successfully printed label is appended to a local JSONL log. After a
# print batch, each printed record is marked on Discogs:
#   1. If the collection has a custom field whose name contains "printed",
#      "labeled"/"labelled" or "tagged" (create one once in Discogs →
#      Collection → Settings → Custom fields, type "Textarea"), the print date
#      is written there.
#   2. Otherwise a single marker line is kept at the end of the Notes field.
#      That line is stripped before the label is rendered, so it never shows
#      up on a printed label.
# Entries that fail to sync stay "synced": false in the log and are retried
# on the next run.

PRINT_LOG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "print_log.jsonl")
PRINTED_FIELD_KEYWORDS = ("printed", "labeled", "labelled", "tagged")
PRINT_MARKER_PREFIX = "[Label printed"
PRINT_MARKER_RE = re.compile(r'\s*\[Label printed[^\]]*\]\s*$', re.IGNORECASE)


def find_printed_field_id(fields):
    """Return the field_id of a dedicated 'printed' field, or None."""
    for fid, meta in fields.items():
        name = meta["name"].lower()
        if any(k in name for k in PRINTED_FIELD_KEYWORDS):
            return fid
    return None


def strip_print_marker(text):
    """Remove the trailing '[Label printed …]' marker from a notes value."""
    if not text:
        return text
    return PRINT_MARKER_RE.sub("", str(text)).rstrip()


def _printed_value_for(meta, date_str):
    """Value to write into the dedicated field (handles dropdown fields)."""
    if meta.get("type") == "dropdown":
        opts = meta.get("options") or []
        for o in opts:
            if o.strip().lower() in ("yes", "printed", "labeled", "labelled", "tagged", "done", "✓"):
                return o
        return opts[0] if opts else None
    return date_str


def load_print_log():
    """Return list of log entries (dicts). Missing/corrupt lines are skipped."""
    entries = []
    if not os.path.exists(PRINT_LOG_PATH):
        return entries
    with open(PRINT_LOG_PATH) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return entries


def _write_print_log(entries):
    tmp = PRINT_LOG_PATH + ".tmp"
    with open(tmp, "w") as f:
        for e in entries:
            f.write(json.dumps(e, ensure_ascii=False) + "\n")
    os.replace(tmp, PRINT_LOG_PATH)


def printed_dates_by_release(entries=None):
    """{release_id: latest print date 'YYYY-MM-DD'} from the local log."""
    if entries is None:
        entries = load_print_log()
    out = {}
    for e in entries:
        rid = e.get("release_id")
        d = (e.get("printed_at") or "")[:10]
        if rid is not None and d and d > out.get(rid, ""):
            out[rid] = d
    return out


def record_printed_date(record, fields):
    """Print date known for a record: dedicated field, notes marker, or None."""
    cached = record.get("collection_fields") or {}
    pfid = find_printed_field_id(fields) if fields else None
    if pfid is not None:
        v = (cached.get(str(pfid)) or "").strip()
        if v:
            return v
    notes_fid = find_field_id(fields, "notes") if fields else None
    if notes_fid is not None:
        m = re.search(r'\[Label printed ([^\]]*)\]\s*$', cached.get(str(notes_fid)) or "", re.IGNORECASE)
        if m:
            return m.group(1).strip() or "yes"
    return None


def mark_printed_on_discogs(record, token, username, date_str):
    """Mark one record as printed on Discogs. Returns (ok, where)."""
    fields = get_field_definitions(token, username)
    cached = record.setdefault("collection_fields", {})
    args = (token, username, record["folder_id"], record["release_id"], record["instance_id"])

    pfid = find_printed_field_id(fields)
    if pfid is not None:
        meta = fields.get(pfid) or {}
        value = _printed_value_for(meta, date_str)
        if value is None:
            return False, f"field '{meta.get('name')}' (dropdown has no options)"
        ok = update_field_value(*args, pfid, value)
        if ok:
            cached[str(pfid)] = value
        return ok, f"field '{meta.get('name')}'"

    notes_fid = find_field_id(fields, "notes")
    if notes_fid is None:
        return False, "no Notes or 'Printed' field found"
    meta = fields.get(notes_fid) or {}
    if meta.get("type") == "dropdown":
        return False, f"field '{meta.get('name')}' is a dropdown"
    current = strip_print_marker(_normalize_newlines(cached.get(str(notes_fid)) or ""))
    marker = f"{PRINT_MARKER_PREFIX} {date_str}]"
    value = f"{current}\n{marker}" if current else marker
    ok = update_field_value(*args, notes_fid, value)
    if ok:
        cached[str(notes_fid)] = value
    return ok, f"marker in '{meta.get('name')}'"


def log_and_sync_printed(records, label_paths, token, username, collection):
    """Append printed records to the local log, then push them to Discogs.

    Also retries any earlier entries that never synced.
    """
    now = datetime.now().isoformat(timespec="seconds")
    entries = load_print_log()
    for rec, path in zip(records, label_paths):
        entries.append({
            "printed_at": now,
            "release_id": rec["release_id"],
            "instance_id": rec.get("instance_id"),
            "folder_id": rec.get("folder_id"),
            "artist": rec.get("artist"),
            "title": rec.get("title"),
            "label_file": path,
            "synced": False,
        })
    _write_print_log(entries)
    sync_pending_prints(token, username, collection, entries)


def sync_pending_prints(token, username, collection, entries=None):
    """Push every unsynced log entry to Discogs. Returns (ok_count, fail_count)."""
    if entries is None:
        entries = load_print_log()
    pending = [e for e in entries if not e.get("synced")]
    if not pending:
        return 0, 0

    by_instance = {(r["release_id"], r.get("instance_id")): r for r in collection}
    by_release = {}
    for r in collection:
        by_release.setdefault(r["release_id"], r)

    # One Discogs write per record, using the latest print date for it
    latest = {}
    for e in pending:
        key = (e["release_id"], e.get("instance_id"))
        if key not in latest or e["printed_at"] > latest[key]["printed_at"]:
            latest[key] = e

    print(f"\nMarking {len(latest)} record(s) as printed on Discogs...")
    ok_count = fail_count = 0
    done_keys = set()
    for key, e in latest.items():
        rec = by_instance.get(key) or by_release.get(e["release_id"])
        caption = f"{e.get('artist')} - {e.get('title')}"
        if rec is None:
            print(f"  ✗ {caption}: no longer in collection — skipped")
            done_keys.add(key)
            fail_count += 1
            continue
        ok, where = mark_printed_on_discogs(rec, token, username, e["printed_at"][:10])
        if ok:
            print(f"  \033[32m✓\033[0m {caption}  ({where})")
            done_keys.add(key)
            ok_count += 1
        else:
            print(f"  \033[31m✗\033[0m {caption}  ({where}) — will retry next run")
            fail_count += 1
        time.sleep(1)  # stay under the API rate limit

    synced_at = datetime.now().isoformat(timespec="seconds")
    for e in entries:
        if not e.get("synced") and (e["release_id"], e.get("instance_id")) in done_keys:
            e["synced"] = True
            e["synced_at"] = synced_at
    _write_print_log(entries)
    try:
        save_cache(collection)
    except Exception as ex:
        print(f"  warning: cache save failed: {ex}")
    return ok_count, fail_count


# === Sale status (collection custom field) ===
#
# The "for sale" flag lives in a collection custom field the user creates once
# on Discogs (Collection → Settings → Custom fields). The API can read and
# write field values but cannot create fields. Detection is by name: anything
# containing "for sale", "sale", "sell" or "sold" — except price/date-style
# fields like "Sale price" or "Sold on", which must never receive a status.
#
# - Dropdown field: only its real option values are ever written (Discogs
#   rejects anything else).
# - Textarea field: SALE_TEXT_VALUES are written. "Keep" doubles as "not for
#   sale", since the API cannot clear a field.

SALE_FIELD_KEYWORDS = ("for sale", "sale", "sell", "sold")
SALE_FIELD_EXCLUDE = ("price", "date", "paid", "cost", "fee", "when", "€", "$", "£")
SALE_TEXT_VALUES = ("For sale", "Sold", "Keep")

SALE_SETUP_HELP = (
    "No 'For sale' field in your Discogs collection yet. The API can't create one, so:\n"
    "    1. discogs.com → Collection → Settings (gear icon) → Custom fields → Add field\n"
    "    2. Name it 'For sale', type Dropdown, options: For sale, Sold, Keep\n"
    "    3. Come back here and press Ctrl+F again (the field list is re-read)"
)


def find_sale_field_id(fields):
    """Return the field_id of the sale-status custom field, or None.

    Prefers a dropdown, then a name containing "for sale", then the lowest
    field id, so the choice is stable across runs.
    """
    candidates = []
    for fid, meta in (fields or {}).items():
        name = (meta.get("name") or "").lower()
        if not any(k in name for k in SALE_FIELD_KEYWORDS):
            continue
        if any(x in name for x in SALE_FIELD_EXCLUDE):
            continue
        candidates.append((
            0 if meta.get("type") == "dropdown" else 1,
            0 if "for sale" in name else 1,
            fid,
        ))
    if candidates:
        return sorted(candidates)[0][2]
    # No field named for selling: fall back to a dropdown whose *options* read
    # like sale states (e.g. a "Tag" field with To list / Listed / Sold).
    for fid in sorted((fields or {}).keys()):
        meta = fields[fid]
        if meta.get("type") != "dropdown":
            continue
        kinds = {sale_status_kind(o) for o in meta.get("options") or []}
        if "sold" in kinds and kinds & {"for_sale", "to_list"}:
            return fid
    return None


def sale_status_options(meta):
    """Values that may be written to the sale field (real dropdown options, or defaults)."""
    if not meta:
        return []
    if meta.get("type") == "dropdown":
        return [o for o in (meta.get("options") or []) if str(o).strip()]
    return list(SALE_TEXT_VALUES)


def sale_status_kind(value):
    """Classify a status value: 'to_list', 'for_sale', 'sold', 'keep', 'other', or None if empty.

    'for_sale' covers "For sale" and "Listed"; 'to_list' is "To list"/"To sell".
    """
    v = (value or "").strip().lower()
    if not v:
        return None
    if any(k in v for k in ("not for sale", "not sale", "nfs", "keep")) or v in ("no", "-", "none"):
        return "keep"
    if "sold" in v and "unsold" not in v:
        return "sold"
    if v.startswith(("to list", "to sell")):
        return "to_list"
    if any(k in v for k in ("sale", "sell", "listed", "yes")):
        return "for_sale"
    return "other"


def record_sale_status(record, fields):
    """Sale status of a collection record, read from the cache. Returns
    {"value", "kind", "field_id", "field_name"} or None when unset or no field.

    `kind` is 'for_sale' | 'sold' | 'keep' | 'other'. Pure (no API calls), so
    it's safe to call for every record, e.g. when colour-coding a grid.
    """
    fid = find_sale_field_id(fields)
    if fid is None:
        return None
    value = str((record.get("collection_fields") or {}).get(str(fid)) or "").strip()
    if not value:
        return None
    return {
        "value": value,
        "kind": sale_status_kind(value),
        "field_id": fid,
        "field_name": (fields.get(fid) or {}).get("name", ""),
    }


def sale_status_tag(status):
    """Short coloured tag for search results, using the real value.

    Only sale states are shown; 'keep' and unrelated values ('other', e.g.
    "Tagged" in a mixed-purpose field) give ''.
    """
    colour = {"to_list": "36", "for_sale": "33", "sold": "2;31"}.get((status or {}).get("kind"))
    if not colour:
        return ""
    return f" \033[{colour}m[{status['value'].lower()}]\033[0m"


def next_sale_status(current, options):
    """The option after `current` in `options` (wrapping); first option if unset/unknown."""
    if not options:
        return None
    cur = (current or "").strip().lower()
    for i, o in enumerate(options):
        if o.strip().lower() == cur:
            return options[(i + 1) % len(options)]
    return options[0]


def reload_field_definitions(token, username):
    """Drop the cached field definitions and fetch them again."""
    global _field_cache
    _field_cache = None
    return get_field_definitions(token, username)


def set_sale_status(record, token, username, collection, value):
    """Write `value` to the sale field on Discogs and patch the cache.

    Returns (ok, message). Refuses values that aren't valid dropdown options.
    """
    fields = get_field_definitions(token, username)
    fid = find_sale_field_id(fields)
    if fid is None:
        return False, "no sale field"
    meta = fields.get(fid) or {}
    options = sale_status_options(meta)
    if meta.get("type") == "dropdown" and value not in options:
        return False, f"'{value}' is not an option of '{meta.get('name')}'"
    if not str(value or "").strip():
        return False, "empty value (the Discogs API can't clear a field)"
    ok = update_field_value(
        token, username,
        record["folder_id"], record["release_id"], record["instance_id"],
        fid, value,
    )
    if not ok:
        return False, "Discogs write failed"
    record.setdefault("collection_fields", {})[str(fid)] = value
    try:
        save_cache(collection)
    except Exception as e:
        return True, f"saved (cache save failed: {e})"
    return True, f"{meta.get('name')} → {value}"


def _normalize_newlines(text):
    """Collapse \\r\\n and bare \\r to \\n so the editor renders cleanly."""
    if not text:
        return text or ""
    return text.replace("\r\n", "\n").replace("\r", "\n")


# === Fetch release details ===

def fetch_release_details(release_id, token):
    """Fetch country and styles from Discogs release endpoint."""
    data = api_get(f"/releases/{release_id}", token)
    if not data:
        return "N/A", "N/A"
    country = data.get("country", "N/A")
    styles = data.get("styles", [])[:3]
    return country, ", ".join(styles) if styles else "N/A"


def fetch_instance_notes(username, folder_id, release_id, instance_id, token):
    """Fetch collection notes for a specific release instance."""
    data = api_get(
        f"/users/{username}/collection/folders/{folder_id}/releases/{release_id}/instances/{instance_id}",
        token,
    )
    if not data:
        return {}
    # Return dict of field_id → value
    notes = {}
    for note in data.get("notes", []):
        fid = note.get("field_id")
        val = note.get("value", "")
        if fid is not None and val:
            notes[fid] = val
    return notes


# === Utility functions (from print_labels.py) ===

def clean_name(text):
    """Remove trailing (number) from artist/label names. e.g. 'Artist (2)' -> 'Artist'"""
    if not text:
        return text
    return re.sub(r'\s*\(\d{1,2}\)\s*$', '', str(text)).strip()


def format_collection_notes(text):
    """Format collection notes: strip URLs, add line breaks before track identifiers."""
    if not text:
        return text
    text = str(text)
    text = re.sub(r'http\S+', '', text)
    text = re.sub(r'\s+', ' ', text).strip()
    # Line break before track identifiers: A1 A2 B1 B2 ... or bare A B C D
    text = re.sub(r'(?<!\n)\s+(?=[A-D]\d)', '\n', text)
    text = re.sub(r'(?<!\n)\s+(?=[A-D](?:\s|$))', '\n', text)
    return text


def validate_release_id(input_str):
    """Validate input as a release ID or Discogs URL. Returns int or None."""
    input_str = input_str.strip()
    url_match = re.search(
        r'https?://(?:www\.)?discogs\.com/(?:[^/]+/)*release/(\d+)(?:-[^/]*)?',
        input_str,
    )
    if url_match:
        return int(url_match.group(1))
    try:
        return int(input_str)
    except ValueError:
        return None


# === Build label data ===

def build_label_data(record, token, username):
    """Fetch API details and build label-ready dict for a collection record."""
    release_id = record["release_id"]
    artist = clean_name(record["artist"])
    title = re.sub(r'12["\']', '', record["title"]).strip()
    label = clean_name(str(record["label"]).split(",")[0].strip())
    year = record["year"]

    # Fetch release details (country, styles)
    country, styles_str = fetch_release_details(release_id, token)

    # Field values: prefer the cached values captured at collection-load time
    # (the folder-releases endpoint already returns them). Only fall back to
    # a per-instance GET if the cache predates the field-cache feature.
    fields = get_field_definitions(token, username)
    cached_fields = record.get("collection_fields")
    if cached_fields is None:
        notes_dict = fetch_instance_notes(
            username, record["folder_id"], release_id, record["instance_id"], token,
        )
    else:
        notes_dict = {int(k): v for k, v in cached_fields.items()}

    # Map field names to values
    collection_note = ""
    collection_style = ""
    for fid, value in notes_dict.items():
        meta = fields.get(fid)
        field_name = (meta["name"] if meta else "").lower()
        if "notes" in field_name:
            collection_note = format_collection_notes(strip_print_marker(value))
        elif "genre" in field_name or "style" in field_name:
            collection_style = value

    return {
        "Release ID": release_id,
        "Year": year,
        "Country": country,
        "Artist - Title": f"{artist} - {title}",
        "Label(s)": label,
        "Collection Note": collection_note,
        "Collection Style": collection_style,
        "Style(s)": styles_str,
    }


# === Inline field editor ===

# Key codes used by the editor loops
_KEY_CTRL_C = '\x03'
_KEY_CTRL_D = '\x04'
_KEY_CTRL_R = '\x12'
_KEY_CTRL_S = '\x13'
_KEY_TAB    = '\t'
_KEY_ENTER  = ('\r', '\n')
_KEY_BS     = ('\x7f', '\b')


def _ansi_clear_below():
    """Clear from cursor to end of screen."""
    sys.stdout.write("\033[J")


def _edit_notes(current):
    """Append-first multi-line editor for the Notes field.

    Existing notes are shown as read-only context above the input buffer.
    Anything you type goes into a fresh buffer; on save it is *appended* to
    the existing notes (separated by a newline) — so the natural flow is to
    add to your collection notes, not overwrite them. Ctrl+R explicitly
    switches to replace mode, in which the buffer is pre-filled with the
    existing value and replaces it on save.

    Controls:
      - Enter         insert newline
      - Ctrl+S        save (append in append-mode, overwrite in replace-mode)
      - Ctrl+R        toggle replace mode (loads existing notes into buffer)
      - Ctrl+C        cancel & return None
      - Backspace     delete previous char (handles newlines)

    Returns the new string (full new field value), or None if cancelled.
    """
    current = _normalize_newlines(current or "")
    has_existing = bool(current.strip())
    replace_mode = False
    buf = ""
    MAX_CONTEXT_LINES = 6  # truncate the read-only "Current notes:" block

    def render():
        sys.stdout.write("\r\033[J")
        mode_label = "REPLACE" if replace_mode else ("APPEND" if has_existing else "NEW")
        mode_color = "\033[33m" if replace_mode else "\033[36m"
        sys.stdout.write(
            "  \033[2mNotes — \033[0m"
            f"{mode_color}[{mode_label}]\033[0m"
            "  \033[2mEnter: newline · Ctrl+S: save · "
            f"{'Ctrl+R: append mode' if replace_mode else 'Ctrl+R: replace mode'}"
            " · Ctrl+C: cancel\033[0m\n"
        )
        sys.stdout.write("  \033[2m" + "─" * 70 + "\033[0m\n")
        # Read-only context block: show existing notes when appending so the
        # user knows what they're adding to.
        if has_existing and not replace_mode:
            sys.stdout.write("  \033[2mCurrent notes:\033[0m\n")
            ctx_lines = current.split("\n")
            if len(ctx_lines) > MAX_CONTEXT_LINES:
                hidden = len(ctx_lines) - MAX_CONTEXT_LINES
                sys.stdout.write(f"  \033[2m│ … ({hidden} earlier line{'s' if hidden != 1 else ''})\033[0m\n")
                ctx_lines = ctx_lines[-MAX_CONTEXT_LINES:]
            for ln in ctx_lines:
                sys.stdout.write(f"  \033[2m│ {ln}\033[0m\n")
            sys.stdout.write("  \033[2m" + "─" * 70 + "\033[0m\n")
            sys.stdout.write("  \033[2mAdd to notes:\033[0m\n")
        # Editable buffer
        lines = buf.split("\n") if buf else [""]
        for i, ln in enumerate(lines):
            prefix = "  > " if i == 0 else "  | "
            sys.stdout.write(prefix + ln + "\n")
        sys.stdout.write("  \033[2m" + "─" * 70 + "\033[0m")
        sys.stdout.flush()

    render()
    while True:
        ch = _getch()
        if ch == _KEY_CTRL_C:
            sys.stdout.write("\n")
            return None
        if ch == _KEY_CTRL_S:
            sys.stdout.write("\n")
            if not buf.strip():
                return None  # nothing typed → treat as cancel
            if replace_mode or not has_existing:
                return buf
            # Append mode: join existing + new with a single newline separator
            sep = "" if current.endswith("\n") else "\n"
            return current + sep + buf
        if ch == _KEY_CTRL_R:
            # Toggle between replace and append modes. Only meaningful when
            # there's actually existing content to replace; otherwise it's a
            # no-op (we're already in "NEW" mode).
            if not has_existing:
                continue
            replace_mode = not replace_mode
            if replace_mode:
                buf = current
            else:
                buf = ""
            render()
            continue
        if ch in _KEY_ENTER:
            buf += "\n"
            render()
            continue
        if ch in _KEY_BS:
            buf = buf[:-1]
            render()
            continue
        if ch.startswith('\x1b'):
            continue
        if not ch.isprintable():
            continue
        buf += ch
        render()


def _autocomplete_matches(buf, pool, max_n=6):
    """Return autocomplete suggestions for the current trailing segment of buf.

    Multi-genre support: we autocomplete the segment after the last comma so
    'Electronic, ambi' suggests 'Ambient' to append.
    """
    if "," in buf:
        prefix, _, tail = buf.rpartition(",")
        seg = tail.lstrip()
    else:
        prefix, seg = "", buf
    seg_l = seg.lower()
    matches = []
    for genre in pool:
        if seg_l and genre.lower().startswith(seg_l):
            matches.append(genre)
            if len(matches) >= max_n:
                break
    if not matches and seg_l:
        # fall back to substring match
        for genre in pool:
            if seg_l in genre.lower():
                matches.append(genre)
                if len(matches) >= max_n:
                    break
    return prefix, seg, matches


def _apply_completion(buf, completion):
    """Replace the trailing segment of buf with `completion` and a comma+space.

    Skips the insertion if the completion is already present (case-insensitive)
    in any earlier comma segment, so tab-completing twice doesn't yield
    'Electronic, Ambient, Ambient'.
    """
    if "," in buf:
        prefix, _, _ = buf.rpartition(",")
        # Dedupe: if completion already exists in the prefix segments, leave
        # the buffer alone (just normalise the trailing segment to empty).
        existing = {p.strip().lower() for p in prefix.split(",") if p.strip()}
        if completion.lower() in existing:
            return prefix.rstrip(", ") + ", "
        return prefix.rstrip(", ") + f", {completion}"
    return completion


def _edit_genre(current, pool):
    """Typeahead editor for the Genre/Style field.

    Controls:
      - Tab           accept first suggestion (and start a new comma segment)
      - 1..6          accept suggestion at that index
      - Enter         save current buffer as-is
      - Ctrl+C        cancel
      - Backspace     delete previous char
    """
    buf = current or ""

    def render():
        sys.stdout.write("\r\033[J")
        sys.stdout.write("  \033[2mGenre/Style — Tab: complete · 1-6: pick · Enter: save · Ctrl+C: cancel\033[0m\n")
        sys.stdout.write("  \033[2m" + "─" * 70 + "\033[0m\n")
        sys.stdout.write("  > " + buf)
        prefix, seg, matches = _autocomplete_matches(buf, pool)
        if matches:
            sys.stdout.write("\n")
            for i, m in enumerate(matches):
                # highlight the matched prefix
                if seg and m.lower().startswith(seg.lower()):
                    head, tail = m[:len(seg)], m[len(seg):]
                    rendered = f"\033[1m{head}\033[0m{tail}"
                else:
                    rendered = m
                sys.stdout.write(f"    [{i+1}] {rendered}\n")
            # Move cursor back up to the input line
            sys.stdout.write(f"\033[{len(matches) + 1}A\r")
            sys.stdout.write("  > " + buf)
        sys.stdout.flush()

    render()
    while True:
        ch = _getch()
        if ch == _KEY_CTRL_C:
            sys.stdout.write("\n")
            return None
        if ch in _KEY_ENTER:
            sys.stdout.write("\n")
            return buf
        if ch == _KEY_TAB:
            _, _, matches = _autocomplete_matches(buf, pool)
            if matches:
                buf = _apply_completion(buf, matches[0])
            render()
            continue
        if ch in _KEY_BS:
            buf = buf[:-1]
            render()
            continue
        if ch.isdigit() and ch != '0':
            idx = int(ch) - 1
            _, _, matches = _autocomplete_matches(buf, pool)
            if 0 <= idx < len(matches):
                buf = _apply_completion(buf, matches[idx])
                render()
                continue
        if ch.startswith('\x1b'):
            continue
        if not ch.isprintable():
            continue
        buf += ch
        render()


def _pick_option(name, options, current=None):
    """Numbered picker for a dropdown field. Returns the chosen option or None.

    Keys: 1-9 pick on the current page · n/p or →/←: next/previous page
    (more than 9 options) · Space/Tab: option after the current one · Enter
    or Ctrl+C: cancel. Only ever returns one of `options`, so it's safe for
    Discogs dropdown fields. A current value that's no longer in the option
    list (an option renamed on Discogs) is shown but can't be re-picked.
    """
    if not options:
        sys.stdout.write(f"  \033[33m'{name}' has no options defined on Discogs.\033[0m\n")
        return None
    PAGE = 9
    pages = (len(options) + PAGE - 1) // PAGE
    cur_l = (current or "").strip().lower()
    in_list = any(o.strip().lower() == cur_l for o in options)
    # Open on the page holding the current value
    page = next((i // PAGE for i, o in enumerate(options) if o.strip().lower() == cur_l), 0)
    lines_drawn = 0

    def render():
        nonlocal lines_drawn
        if lines_drawn:
            sys.stdout.write(f"\r\033[{lines_drawn}A\033[J")
        shown = options[page * PAGE:(page + 1) * PAGE]
        paging = f" · n/p: page {page + 1}/{pages}" if pages > 1 else ""
        out = [f"  \033[1m{name}\033[0m  \033[2m1-{len(shown)}: pick{paging} · Space: next · Enter: cancel\033[0m"]
        if cur_l and not in_list:
            out.append(f"    \033[2mcurrent: {current} (no longer an option on Discogs)\033[0m")
        for i, o in enumerate(shown):
            mark = " \033[36m← current\033[0m" if o.strip().lower() == cur_l else ""
            out.append(f"    [{i + 1}] {o}{mark}")
        sys.stdout.write("\n".join(out) + "\n  > ")
        sys.stdout.flush()
        lines_drawn = len(out)

    render()
    while True:
        ch = _getch()
        if ch in _KEY_ENTER or ch == _KEY_CTRL_C:
            sys.stdout.write("\n")
            return None
        if ch in (" ", _KEY_TAB):
            choice = next_sale_status(current, options)
            sys.stdout.write(f"{choice}\n")
            return choice
        if pages > 1 and ch in ("n", "p", "\x1b[C", "\x1b[D"):
            page = (page + (1 if ch in ("n", "\x1b[C") else -1)) % pages
            render()
            continue
        shown = options[page * PAGE:(page + 1) * PAGE]
        if ch.isdigit() and ch != "0" and int(ch) <= len(shown):
            choice = shown[int(ch) - 1]
            sys.stdout.write(f"{choice}\n")
            return choice


def prompt_sale_status(record, token, username, collection):
    """Quick sale-status picker for one record (Ctrl+F in search). Returns a status line."""
    fields = get_field_definitions(token, username)
    fid = find_sale_field_id(fields)
    if fid is None:
        # The user may have just created the field on the website
        fields = reload_field_definitions(token, username)
        fid = find_sale_field_id(fields)
    if fid is None:
        return "\033[33m" + SALE_SETUP_HELP + "\033[0m"
    meta = fields.get(fid) or {}
    status = record_sale_status(record, fields)
    current = status["value"] if status else ""
    sys.stdout.write("\r\033[J\n")
    sys.stdout.write(f"  {clean_name(record['artist'])} — {record['title']}\n")
    choice = _pick_option(meta.get("name", "For sale"), sale_status_options(meta), current)
    caption = f"{record['artist']} - {record['title']}"
    if choice is None:
        return "(sale status unchanged)"
    if choice == current:
        return f"(already '{choice}': {caption})"
    sys.stdout.write("  Saving to Discogs… ")
    sys.stdout.flush()
    ok, msg = set_sale_status(record, token, username, collection, choice)
    if ok:
        return f"\033[32m✓\033[0m {caption}: {msg}"
    return f"\033[31m✗\033[0m {caption}: {msg}"


def edit_record_fields(record, token, username, collection):
    """Inline edit panel for a single collection record.

    Lets the user edit the Collection Notes and Collection Genre/Style fields,
    POSTs the changes back to Discogs in place (no delete/re-add), and patches
    both the in-memory record and the on-disk collection cache.
    """
    fields = get_field_definitions(token, username)
    notes_fid = find_field_id(fields, "notes")
    genre_fid = find_field_id(fields, "genre", "style")
    sale_fid = find_sale_field_id(fields)
    # Other dropdown fields (e.g. Media/Sleeve Condition) get the picker too
    known = {notes_fid, genre_fid, sale_fid}
    extra_dropdowns = [
        fid for fid, meta in fields.items()
        if meta.get("type") == "dropdown" and fid not in known
    ]

    if notes_fid is None and genre_fid is None and sale_fid is None and not extra_dropdowns:
        sys.stdout.write("  No editable fields found in your Discogs collection.\n")
        return

    cached = record.setdefault("collection_fields", {})
    artist = clean_name(record["artist"])
    title = record["title"]

    def _label(fid):
        meta = fields.get(fid) or {}
        name = meta.get("name", "?")
        return f"{name} ({meta.get('type', 'textarea')})"

    while True:
        sys.stdout.write("\r\033[J\n")
        sys.stdout.write(f"  \033[1mEdit:\033[0m {artist} — {title}\n")
        sys.stdout.write("  " + "─" * 56 + "\n")
        menu = []
        if notes_fid is not None:
            cur = (cached.get(str(notes_fid), "") or "").replace("\n", " ⏎ ")
            preview = (cur[:48] + "…") if len(cur) > 48 else cur
            menu.append(("notes", notes_fid))
            sys.stdout.write(f"  [{len(menu)}] {_label(notes_fid):<32} : {preview}\n")
        if genre_fid is not None:
            cur = cached.get(str(genre_fid), "")
            menu.append(("genre", genre_fid))
            sys.stdout.write(f"  [{len(menu)}] {_label(genre_fid):<32} : {cur}\n")
        if sale_fid is not None:
            cur = cached.get(str(sale_fid), "") or "\033[2m(not set)\033[0m"
            menu.append(("sale", sale_fid))
            sys.stdout.write(f"  [{len(menu)}] {_label(sale_fid):<32} : {cur}\n")
        for fid in extra_dropdowns[:max(0, 9 - len(menu))]:
            menu.append(("dropdown", fid))
            sys.stdout.write(f"  [{len(menu)}] {_label(fid):<32} : {cached.get(str(fid), '')}\n")
        if sale_fid is None:
            sys.stdout.write("  \033[2m(no 'For sale' field — create one on Discogs: Collection → Settings → Custom fields)\033[0m\n")
        sys.stdout.write("  " + "─" * 56 + "\n")
        sys.stdout.write(f"  Pick a field (1-{len(menu)}), or Enter to go back: ")
        sys.stdout.flush()

        ch = _getch()
        if ch in _KEY_ENTER or ch == _KEY_CTRL_C:
            sys.stdout.write("\n")
            return
        if not ch.isdigit():
            continue
        idx = int(ch) - 1
        if not (0 <= idx < len(menu)):
            continue

        kind, fid = menu[idx]
        sys.stdout.write(ch + "\n\n")

        # Dropdown fields (and the sale field) use a picker that only offers
        # the real option values, since Discogs rejects anything else.
        meta = fields.get(fid) or {}
        current = cached.get(str(fid), "")
        if meta.get("type") == "dropdown" or kind == "sale":
            opts = sale_status_options(meta) if kind == "sale" else (meta.get("options") or [])
            new_value = _pick_option(meta.get("name", "?"), opts, current)
        elif kind == "notes":
            new_value = _edit_notes(current)
        else:
            pool = gather_genre_pool(collection, genre_fid)
            new_value = _edit_genre(current, pool)

        if new_value is None:
            sys.stdout.write("  \033[2m(cancelled)\033[0m\n")
            continue
        if new_value == current:
            sys.stdout.write("  \033[2m(no change)\033[0m\n")
            continue
        if not new_value.strip():
            sys.stdout.write("  \033[33mDiscogs API can't clear a field — type a new value to overwrite.\033[0m\n")
            continue

        sys.stdout.write("  Saving to Discogs… ")
        sys.stdout.flush()
        ok = update_field_value(
            token, username,
            record["folder_id"], record["release_id"], record["instance_id"],
            fid, new_value,
        )
        if ok:
            cached[str(fid)] = new_value
            try:
                save_cache(collection)
            except Exception as e:
                sys.stdout.write(f"\n  \033[33mwarning: cache save failed: {e}\033[0m")
            sys.stdout.write("\033[32m✓ saved\033[0m\n")
        else:
            sys.stdout.write("\033[31m✗ failed\033[0m\n")


# === Interactive search & selection ===

def search_collection(query, collection, max_results=5):
    """Search collection list by artist + title + label (multi-word, any order)."""
    words = query.lower().split()
    if not words:
        return []
    results = []
    for rec in collection:
        combined = f"{rec['artist']} {rec['title']} {rec['label']}".lower()
        if all(w in combined for w in words):
            results.append(rec)
            if len(results) >= max_results:
                break
    return results


def _getch():
    """Read a single character from stdin in raw mode."""
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    try:
        tty.setraw(fd)
        ch = sys.stdin.read(1)
        if ch == '\x1b':
            ch2 = sys.stdin.read(1)
            ch3 = sys.stdin.read(1)
            return '\x1b' + ch2 + ch3
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)
    return ch


def get_release_ids(collection, token, username):
    """Interactive input with live search. Returns list of collection record dicts."""
    selected = []
    selected_ids = set()
    buf = ""
    matches = []
    status_msg = ""
    edit_mode = False  # Ctrl+E sets this; next digit picks a match to edit
    sale_mode = False  # Ctrl+F sets this; next digit sets that match's sale status

    # Print history: local log, plus whatever is already marked on Discogs
    fields = get_field_definitions(token, username)
    logged_dates = printed_dates_by_release()

    def _printed_tag(r):
        d = logged_dates.get(r["release_id"]) or record_printed_date(r, fields)
        return f" \033[2m[printed {d}]\033[0m" if d else ""

    def _write(s):
        sys.stdout.write(s)
        sys.stdout.flush()

    def _mode_hint():
        if edit_mode:
            return "[edit which? 0-4] "
        if sale_mode:
            return "[for sale: which? 0-4] "
        return ""

    def _has_letters():
        return any(c.isalpha() for c in buf)

    def _redraw():
        nonlocal matches
        _write(f"\r\033[J")

        if status_msg:
            _write(f"  {status_msg}\n")

        edit_hint = _mode_hint()
        count = f"[{len(selected)} selected] " if selected else ""
        _write(f"{edit_hint}{count}> {buf}")

        results = []
        if _has_letters():
            matches = search_collection(buf, collection, 5)
            for i, r in enumerate(matches):
                rid = r["release_id"]
                added = " *" if rid in selected_ids else ""
                results.append(f"[{i}] {r['artist']} - {r['title']} ({r['label']}){added}{_printed_tag(r)}{sale_status_tag(record_sale_status(r, fields))}")
        else:
            matches = []

        if results:
            _write("\n")
            for line in results:
                _write(f"  {line}\n")
            _write(f"\033[{len(results) + 1}A")
            edit_hint = _mode_hint()
            count = f"[{len(selected)} selected] " if selected else ""
            _write(f"\r{edit_hint}{count}> {buf}")

        sys.stdout.flush()

    print("\nType to search (artist/title/label), or paste release IDs/URLs.")
    print("Press 0-4 to pick a search result. Ctrl+E then 0-4 to edit notes/genre/sale status.")
    print("Ctrl+F then 0-4 to set a record's sale status (For sale / Sold / Keep).")
    print("Ctrl+R to refresh collection. Enter on empty line to finish.\n")
    _redraw()

    while True:
        ch = _getch()

        # Ctrl+C
        if ch == '\x03':
            _write("\r\033[J\n")
            raise KeyboardInterrupt

        # Ctrl+U — clear line
        if ch == '\x15':
            buf = ""
            status_msg = ""
            edit_mode = False
            sale_mode = False
            _redraw()
            continue

        # Ctrl+E — arm "edit next pick" mode
        if ch == '\x05':
            if not matches:
                status_msg = "Search for a record first, then Ctrl+E."
            else:
                edit_mode = True
                sale_mode = False
                status_msg = ""
            _redraw()
            continue

        # Ctrl+F — arm "set sale status of next pick" mode
        if ch == '\x06':
            if not matches:
                status_msg = "Search for a record first, then Ctrl+F."
            else:
                sale_mode = True
                edit_mode = False
                status_msg = ""
            _redraw()
            continue

        # Ctrl+R → refresh collection
        if ch == '\x12':
            _write("\r\033[J")
            _write("  Refreshing collection (page 1)...")
            sys.stdout.flush()
            refreshed = refresh_collection(token, username, collection)
            collection.clear()
            collection.extend(refreshed)
            status_msg = f"Refreshed — {len(collection)} releases"
            _redraw()
            continue

        # Enter — also drops out of edit-mode if armed
        if ch in ('\r', '\n'):
            edit_mode = False
            sale_mode = False
            if not buf:
                if selected:
                    _write("\r\033[J\n")
                    break
                status_msg = "Select at least one release."
                _redraw()
                continue

            # Try as release ID or URL
            rid = validate_release_id(buf)
            if rid is not None:
                if rid not in selected_ids:
                    # Find in collection
                    rec = next((r for r in collection if r["release_id"] == rid), None)
                    if rec:
                        selected.append(rec)
                        selected_ids.add(rid)
                        status_msg = f"+ {rec['artist']} - {rec['title']}"
                    else:
                        status_msg = f"Release {rid} not found in collection."
                else:
                    status_msg = f"(already added: {rid})"
            else:
                status_msg = f"'{buf}' — not a valid ID. Type text to search."

            buf = ""
            _redraw()
            continue

        # Backspace
        if ch in ('\x7f', '\b'):
            buf = buf[:-1]
            status_msg = ""
            _redraw()
            continue

        # Ignore escape sequences
        if ch.startswith('\x1b'):
            continue

        # Ignore non-printable
        if not ch.isprintable():
            continue

        # Digit 0-4 while search results showing → instant select (or edit, if armed)
        if _has_letters() and matches and ch.isdigit():
            idx = int(ch)
            if 0 <= idx < len(matches):
                r = matches[idx]
                if edit_mode:
                    edit_mode = False
                    edit_record_fields(r, token, username, collection)
                    status_msg = "Back to search."
                    buf = ""
                    _redraw()
                    continue
                if sale_mode:
                    sale_mode = False
                    status_msg = prompt_sale_status(r, token, username, collection)
                    fields = get_field_definitions(token, username)  # may have been reloaded
                    _redraw()
                    continue
                rid = r["release_id"]
                if rid not in selected_ids:
                    selected.append(r)
                    selected_ids.add(rid)
                    status_msg = f"+ {r['artist']} - {r['title']}"
                else:
                    status_msg = f"(already added: {r['artist']} - {r['title']})"
                buf = ""
                _redraw()
                continue
            # Out-of-range digit while armed → cancel edit mode, fall through
            if edit_mode or sale_mode:
                edit_mode = sale_mode = False
                status_msg = "Cancelled (no result at that index)."
                _redraw()
                continue

        # Normal character
        buf += ch
        status_msg = ""
        _redraw()

    return selected


# === Preview ===

def create_preview(label_files, output_path):
    """Create a grid/contact sheet image tiling all label PNGs."""
    if not label_files:
        return

    cols = 2
    rows = math.ceil(len(label_files) / cols)

    thumb_w, thumb_h = 384, 230
    caption_h = 24
    padding = 12
    cell_w = thumb_w + padding
    cell_h = thumb_h + caption_h + padding

    grid_w = cols * cell_w + padding
    grid_h = rows * cell_h + padding

    grid = Image.new('RGB', (grid_w, grid_h), (240, 240, 240))
    draw = ImageDraw.Draw(grid)

    try:
        font = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 14, index=0)
    except Exception:
        font = ImageFont.load_default()

    for idx, (label_idx, caption, filepath) in enumerate(label_files):
        col = idx % cols
        row = idx // cols
        x = padding + col * cell_w
        y = padding + row * cell_h

        try:
            img = Image.open(filepath)
            img = img.resize((thumb_w, thumb_h), Image.LANCZOS)
            grid.paste(img, (x, y))
        except Exception as e:
            print(f"  Warning: could not load {filepath}: {e}")

        label_text = f"[{label_idx}] {caption}"
        if len(label_text) > 50:
            label_text = label_text[:47] + "..."
        draw.text((x, y + thumb_h + 4), label_text, fill=(0, 0, 0), font=font)

    grid.save(output_path, 'PNG')
    print(f"Preview saved: {output_path}")
    return output_path


# === Print (single BLE connection for all labels) ===

def resize_for_printer(src_path):
    """Resize 768x460 label → 384x230 for the B1 printer. Returns PIL Image."""
    img = Image.open(src_path)
    if img.size == (LABEL_WIDTH, LABEL_HEIGHT):
        return img
    return img.resize((LABEL_WIDTH, LABEL_HEIGHT), Image.LANCZOS)


async def _print_all(label_files):
    """Connect once, print all labels sequentially, disconnect.

    Returns the list of label tuples that printed successfully (may be a
    partial list if the connection drops mid-batch).
    """
    from nimmy.bluetooth import find_device
    from nimmy.printer import PrinterClient

    total = len(label_files)
    printed = []

    print("  Scanning for printer...")
    try:
        device = await find_device("b1")
        printer = PrinterClient(device)
        await printer.connect()
    except Exception as e:
        print(f"  Error: could not connect to printer ({e}).")
        return printed
    if not printer.transport.client or not printer.transport.client.is_connected:
        print("  Error: could not connect to printer.")
        return printed
    if not printer.char_uuid:
        await printer.find_characteristics()

    print(f"  Connected to {device.name}")

    # Send a heartbeat to let the printer settle before first print
    try:
        await printer.heartbeat()
        await asyncio.sleep(0.5)
    except Exception:
        pass

    try:
        for i, lf in enumerate(label_files):
            _, caption, filepath = lf
            print(f"  [{i+1}/{total}] {caption}")
            img = resize_for_printer(filepath)
            await printer.print_image(img, density=3)
            printed.append(lf)
            if i < total - 1:
                await asyncio.sleep(0.5)
    except Exception as e:
        print(f"  Print error: {e}")
    finally:
        try:
            await printer.disconnect()
        except Exception:
            pass
        print(f"  Disconnected.")

    return printed


def print_labels(label_files):
    """Print labels over a single Bluetooth connection.

    Returns the list of label tuples that actually printed.
    """
    total = len(label_files)
    print(f"\nPrinting {total} label(s)...\n")

    printed = asyncio.run(_print_all(label_files))
    while len(printed) < total:
        remaining = [lf for lf in label_files if lf not in printed]
        print(f"\n{len(printed)}/{total} printed. Check the Bluetooth connection.")
        retry = input(f"Retry the remaining {len(remaining)}? (yes/no): ").strip().lower()
        if retry not in ('y', 'yes'):
            print("Unprinted labels are saved on disk.")
            break
        printed += asyncio.run(_print_all(remaining))

    if printed and len(printed) == total:
        print("\nPrinting complete!")
    return printed


# === Main flow ===

def main():
    print("=" * 60)
    print("  DISCOGS LABEL PRINTER (API)")
    print("=" * 60)

    # 1. Token
    token = load_token()

    # 2. Username
    print("\nAuthenticating...")
    username = get_username(token)
    print(f"  Logged in as: {username}")

    # 3. Load collection (cached locally, refreshes page 1 for new additions)
    print("\nLoading collection...")
    collection = load_collection(token, username)

    # Push any print records that failed to reach Discogs last time
    sync_pending_prints(token, username, collection)

    batch = 0
    current_date = datetime.now().strftime('%Y-%m-%d')
    labels_dir = os.path.join('labels', f'labels-{current_date}')
    os.makedirs(labels_dir, exist_ok=True)

    while True:
        # 4. Interactive search & select
        selected_records = get_release_ids(collection, token, username)
        print(f"\n{len(selected_records)} release(s) to process.")

        again = ''
        while True:
            # 5. Fetch details for each selected release
            print("\nFetching release details from Discogs API...")
            data_list = []
            for i, rec in enumerate(selected_records):
                print(f"  [{i+1}/{len(selected_records)}] Fetching {rec['artist']} - {rec['title']}...")
                data_list.append(build_label_data(rec, token, username))

            if not data_list:
                print("\nNo releases to process.")
                break

            # 6. Generate label PNGs
            offset = batch * 100  # avoid filename collisions between batches
            print(f"\nGenerating {len(data_list)} label(s) in {labels_dir}/...")
            label_files = []
            for i, record in enumerate(data_list):
                idx = offset + i
                artist_title = record.get('Artist - Title', f'record_{i}')
                safe_name = "".join(c if c.isalnum() else '_' for c in artist_title)[:40].strip('_')
                filename = os.path.join(labels_dir, f"label_{idx:02d}_{safe_name}.png")
                generate_label(record, filename)
                label_files.append((i, artist_title, filename))
                print(f"  {filename}")

            # 7. Preview
            preview_path = os.path.join(labels_dir, 'preview.png')
            create_preview(label_files, preview_path)
            subprocess.run(["open", preview_path])

            # 8. Print selection
            print("\n" + "=" * 60)
            print("LABELS READY")
            print("=" * 60)
            for idx, caption, _ in label_files:
                print(f"  [{idx}] {caption}")
            print("=" * 60)

            print("\nPrint labels?")
            print("  'all'          — print all")
            print("  '0 2 3'        — print specific labels by index")
            print("  Enter / 'none' — skip printing")

            selection = input("\n> ").strip().lower()
            printed = []

            if not selection or selection == 'none':
                print("Printing skipped. Labels saved in:", labels_dir)
            elif selection == 'all':
                printed = print_labels(label_files)
            else:
                try:
                    indices = [int(x) for x in selection.split()]
                    to_print = [lf for lf in label_files if lf[0] in indices]
                    if to_print:
                        for _, caption, _ in to_print:
                            print(f"  Selected: {caption}")
                        printed = print_labels(to_print)
                    else:
                        print("No valid indices. Skipping printing.")
                except ValueError:
                    print("Invalid input. Skipping printing.")

            if printed:
                log_and_sync_printed(
                    [selected_records[idx] for idx, _, _ in printed],
                    [path for _, _, path in printed],
                    token, username, collection,
                )

            batch += 1

            # Reprint or move on
            print("\n" + "-" * 60)
            print("  'reprint'      — re-fetch & reprint same records")
            print("  Enter / 'yes'  — select new labels")
            print("  'q'            — quit")
            again = input("\n> ").strip().lower()
            if again == 'reprint':
                print("\nRe-fetching same records...")
                continue
            elif again in ('q', 'quit'):
                break
            else:
                break  # break inner loop → back to search/select

        if again in ('q', 'quit'):
            break
        print()

    print("\nDone!")


if __name__ == "__main__":
    main()
