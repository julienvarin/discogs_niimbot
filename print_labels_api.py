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
import queue as queue_mod
import threading
import unicodedata
from datetime import datetime

import requests
from PIL import Image, ImageDraw, ImageFont

from generate_label_png import generate_label, LABEL_WIDTH, LABEL_HEIGHT
import collection_view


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

def api_get(endpoint, token, params=None, _retries=3, quiet=False):
    """Make an authenticated GET request to the Discogs API. Returns parsed JSON or None.

    quiet=True suppresses progress messages (used by background fetches so
    they don't scribble over the interactive prompt).
    """
    say = (lambda *_: None) if quiet else print
    url = f"{API_BASE}{endpoint}" if endpoint.startswith("/") else endpoint
    resp = requests.get(url, headers=api_headers(token), params=params)
    if resp.status_code == 401:
        print("Error: invalid Discogs token. Delete ~/.discogs_token and re-run.")
        sys.exit(1)
    if resp.status_code == 429:
        say("  Rate limited. Waiting 60s...")
        time.sleep(60)
        return api_get(endpoint, token, params, _retries, quiet)
    if resp.status_code >= 500 and _retries > 0:
        say(f"  Server error {resp.status_code}, retrying in 3s...")
        time.sleep(3)
        return api_get(endpoint, token, params, _retries - 1, quiet)
    if resp.status_code != 200:
        say(f"  API error {resp.status_code}: {endpoint}")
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


# The collection view's web server runs in a background thread and shares the
# in-memory collection with the terminal UI, so cache writes are serialised.
_cache_lock = threading.RLock()
_data_version = [0]  # bumped on every cache write; the web view polls it


def data_version():
    return _data_version[0]


def bump_data_version():
    _data_version[0] += 1


def _atomic_json_dump(obj, path):
    tmp = path + ".tmp"
    with open(tmp, 'w') as f:
        json.dump(obj, f)
    os.replace(tmp, path)


def save_cache(collection):
    """Save collection to local JSON cache (atomically)."""
    with _cache_lock:
        _atomic_json_dump(collection, CACHE_PATH)
        bump_data_version()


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
                # Catalog numbers of every label on the release (for the
                # scanner). Discogs uses "none" when there isn't one.
                "catnos": _clean_catnos(lb.get("catno") for lb in labels),
                # None (not []) when the API omits the key, so "unknown"
                # stays distinguishable from "release has no styles".
                "genres": info.get("genres"),
                "styles": info.get("styles"),
                "thumb": info.get("thumb") or "",
                "formats": _format_names(info.get("formats")),
                "date_added": item.get("date_added", ""),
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


def _clean_catnos(values):
    """De-duplicated catalog numbers, without Discogs' 'none' placeholder."""
    out = []
    for v in values:
        v = (v or "").strip()
        if v and normalize_catno(v) not in ("", "none", "na") and v not in out:
            out.append(v)
    return out


def _format_names(formats):
    """'Vinyl, LP, Album' style summary of a release's formats."""
    parts = []
    for f in formats or []:
        for p in [f.get("name")] + list(f.get("descriptions") or []):
            if p and p not in parts:
                parts.append(p)
    return ", ".join(parts)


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


def load_collection(token, username, full_refresh=False):
    """Load collection: use cache if available, refresh page 1 for new additions.

    A cache written before catalog numbers were captured is re-fetched in
    full once, so the scanner and the collection view have the data they need.
    """
    cached = load_cache()
    stale = None
    if cached and full_refresh:
        print("  Full refresh requested — re-fetching the whole collection...")
        stale, cached = cached, None
    elif cached and any("catnos" not in r for r in cached):
        print("  Cache predates catalog numbers — re-fetching the whole collection once...")
        stale, cached = cached, None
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
    if not full_refresh and not os.path.exists(CACHE_PATH):
        print("  First run, fetching full collection...")
    collection = fetch_collection_pages(token, username)
    if not collection and stale:
        print("  Fetch failed — using the existing cache for now.")
        return stale
    if stale:
        _carry_over_local_data(stale, collection)
    if collection:
        save_cache(collection)
    return collection


def _carry_over_local_data(old, new):
    """Keep locally learned data (barcodes matched by the scanner) across a refetch."""
    by_key = {(r.get("release_id"), r.get("instance_id")): r for r in old}
    for r in new:
        prev = by_key.get((r.get("release_id"), r.get("instance_id")))
        if prev and prev.get("scanned_codes"):
            r["scanned_codes"] = prev["scanned_codes"]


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


def split_print_marker(text):
    """Split notes into (body, marker_line). marker_line is '' when absent."""
    text = _normalize_newlines(text or "")
    m = PRINT_MARKER_RE.search(text)
    if not m:
        return text, ""
    return text[:m.start()].rstrip(), m.group(0).strip()


def join_print_marker(body, marker):
    """Inverse of split_print_marker: keep the marker as the last line."""
    body = (body or "").rstrip()
    if not marker:
        return body
    return f"{body}\n{marker}" if body else marker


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
    """Print date known for a record: dedicated field, notes marker, or None.

    A status dropdown with a 'Tagged' option (Tagged / To list / Listed /
    Sold) counts as printed from 'Tagged' on; that gives "yes", not a date.
    """
    cached = record.get("collection_fields") or {}
    tfid, _ = tag_printed_option(fields) if fields else (None, None)
    if tfid is not None and sale_status_kind(cached.get(str(tfid))) in TAG_PRINTED_KINDS:
        return "yes"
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

    # Status dropdown (e.g. "Tag": Tagged / To list / Listed / Sold): a printed
    # label with Notes and Genre filled in moves it to "Tagged". Later states
    # are never moved back, and incomplete records are left alone (the print
    # is still in the local log).
    tfid, tagged = tag_printed_option(fields)
    if tfid is not None:
        name = fields[tfid]["name"]
        current = (cached.get(str(tfid)) or "").strip()
        if sale_status_kind(current) in TAG_PRINTED_KINDS:
            return True, f"'{name}' already {current}"
        missing = record_info_missing(record, fields)
        if missing:
            return True, f"'{name}' not set: {' and '.join(missing)} empty"
        ok = update_field_value(*args, tfid, tagged)
        if ok:
            cached[str(tfid)] = tagged
        return ok, f"'{name}' → {tagged}"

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
    """Classify a status value: 'tagged', 'to_list', 'for_sale', 'sold', 'keep',
    'other', or None if empty.

    'tagged' = label printed with all info filled in; 'for_sale' covers
    "For sale" and "Listed"; 'to_list' is "To list"/"To sell".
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
    if v in ("tagged", "printed", "labeled", "labelled"):
        return "tagged"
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

    Only sale states are shown; 'tagged' (covered by the [printed] tag),
    'keep' and unrelated values ('other', e.g. old options) give ''.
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


# States of the status dropdown that imply the label has been printed
TAG_PRINTED_KINDS = ("tagged", "to_list", "for_sale", "sold")


def tag_printed_option(fields):
    """(field_id, option) of the status dropdown's 'Tagged' state, else (None, None)."""
    fid = find_sale_field_id(fields)
    meta = (fields or {}).get(fid) if fid is not None else None
    if not meta or meta.get("type") != "dropdown":
        return None, None
    for o in meta.get("options") or []:
        if sale_status_kind(o) == "tagged":
            return fid, o
    return None, None


def record_info_missing(record, fields):
    """Names of the Notes / Genre fields that are still empty for this record."""
    cached = record.get("collection_fields") or {}
    missing = []
    for fid in (find_field_id(fields, "notes"), find_field_id(fields, "genre", "style")):
        if fid is None:
            continue
        value = strip_print_marker(_normalize_newlines(str(cached.get(str(fid)) or ""))).strip()
        if not value:
            missing.append(fields[fid]["name"])
    return missing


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


# === Fetch release details (with a local per-release cache) ===
#
# /releases/{id} is the only place Discogs exposes country and barcodes, so
# every response is kept in .release_cache.json. The scanner uses the cached
# barcodes, and the collection view fills in missing styles from it.

RELEASE_CACHE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".release_cache.json")
_release_cache = None


def load_release_cache():
    """{str(release_id): {country, genres, styles, barcodes, catnos, fetched_at}}."""
    global _release_cache
    if _release_cache is None:
        _release_cache = {}
        if os.path.exists(RELEASE_CACHE_PATH):
            try:
                with open(RELEASE_CACHE_PATH) as f:
                    _release_cache = json.load(f) or {}
            except (json.JSONDecodeError, OSError):
                _release_cache = {}
    return _release_cache


def save_release_cache():
    with _cache_lock:
        _atomic_json_dump(load_release_cache(), RELEASE_CACHE_PATH)
        bump_data_version()


def _release_info_from_api(data):
    barcodes = []
    for ident in data.get("identifiers") or []:
        if (ident.get("type") or "").lower() == "barcode":
            v = (ident.get("value") or "").strip()
            if v and v not in barcodes:
                barcodes.append(v)
    return {
        "country": data.get("country") or "",
        "genres": data.get("genres") or [],
        "styles": data.get("styles") or [],
        "barcodes": barcodes,
        "catnos": _clean_catnos(lb.get("catno") for lb in data.get("labels") or []),
        "fetched_at": datetime.now().strftime("%Y-%m-%d"),
    }


def fetch_release_info(release_id, token, quiet=False, save=True):
    """GET /releases/{id}, store the useful bits in the release cache. Returns dict or None."""
    data = api_get(f"/releases/{release_id}", token, quiet=quiet)
    if not data:
        return None
    info = _release_info_from_api(data)
    with _cache_lock:
        load_release_cache()[str(release_id)] = info
    if save:
        try:
            save_release_cache()
        except OSError as e:
            if not quiet:
                print(f"  warning: release cache save failed: {e}")
    return info


def fetch_release_details(release_id, token):
    """Fetch country and styles from Discogs release endpoint (always fresh)."""
    info = fetch_release_info(release_id, token)
    if not info:
        return "N/A", "N/A"
    styles = info["styles"][:3]
    return info["country"] or "N/A", ", ".join(styles) if styles else "N/A"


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
    url_match = DISCOGS_RELEASE_URL_RE.search(input_str)
    if url_match:
        return int(url_match.group(1))
    try:
        return int(input_str)
    except ValueError:
        return None


# === Catalog-number / barcode scanner ===
#
# A USB/Bluetooth barcode scanner "types" the code and presses Enter. The
# code is matched against the catalog numbers captured in the collection
# cache (normalised: case, spaces, dashes, dots and other punctuation are
# ignored, so "WARP CD 123" == "warpcd123"), against barcodes from the
# per-release cache, and — only if nothing local matches — against the
# Discogs database search, intersected with the collection.

DISCOGS_RELEASE_URL_RE = re.compile(
    r'https?://(?:www\.)?discogs\.com/(?:[^/]+/)*release/(\d+)(?:-[^/]*)?'
)


def normalize_catno(text):
    """Lowercase, strip accents and everything that isn't a letter or digit."""
    if not text:
        return ""
    text = unicodedata.normalize("NFKD", str(text))
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r'[^0-9a-z]', '', text.casefold())


def normalize_barcode(text):
    """Digits only, without leading zeros (so UPC-A == the same EAN-13)."""
    digits = re.sub(r'\D', '', str(text or ""))
    return digits.lstrip("0")


def _looks_numeric(code):
    return bool(re.fullmatch(r'[\d\s-]+', code)) and any(c.isdigit() for c in code)


def _record_key(rec):
    return (rec.get("release_id"), rec.get("instance_id"))


def find_records_by_code(code, collection, release_cache=None, token=None, use_api=True):
    """Resolve a scanned/typed code to collection records.

    Returns a list of (record, how) where how is one of "release id",
    "catno", "barcode", "discogs search" or "similar catno". Exact local
    matches win; the Discogs search (one or two API calls) runs only when
    nothing local matched (and only for codes containing a digit); "similar
    catno" (substring) is the last resort, also only for codes with a digit.
    """
    code = (code or "").strip()
    if not code:
        return []
    out, seen = [], set()

    def add(rec, how):
        k = _record_key(rec)
        if k not in seen:
            seen.add(k)
            out.append((rec, how))

    url = DISCOGS_RELEASE_URL_RE.search(code)
    if url:
        rid = int(url.group(1))
        for r in collection:
            if r.get("release_id") == rid:
                add(r, "release id")
        return out

    norm = normalize_catno(code)
    if not norm:
        return out
    numeric = _looks_numeric(code)
    barcode = normalize_barcode(code) if numeric else ""

    if numeric:
        rid = int(re.sub(r'\D', '', code))
        for r in collection:
            if r.get("release_id") == rid:
                add(r, "release id")

    for r in collection:
        if any(normalize_catno(c) == norm for c in r.get("catnos") or []):
            add(r, "catno")

    if barcode:
        release_cache = release_cache or {}
        for r in collection:
            codes = list(r.get("scanned_codes") or [])
            info = release_cache.get(str(r.get("release_id")))
            if info:
                codes += info.get("barcodes") or []
            if any(normalize_barcode(b) == barcode for b in codes):
                add(r, "barcode")

    if out:
        return out

    # Catalog numbers practically always contain a digit; plain words
    # ("aphex twin" + Enter) aren't worth an API call.
    if token and use_api and any(c.isdigit() for c in norm):
        by_rid = {}
        for r in collection:
            by_rid.setdefault(r.get("release_id"), []).append(r)
        queries = []
        if barcode and len(barcode) >= 7:
            queries.append(("barcode", "barcode"))
        queries.append(("catno", "discogs search"))
        for param, how in queries:
            data = api_get("/database/search", token, quiet=True, params={
                param: code, "type": "release", "per_page": 100,
            })
            hits = [h.get("id") for h in (data or {}).get("results", [])]
            found = [r for rid in hits for r in by_rid.get(rid, [])]
            for r in found:
                add(r, "barcode" if param == "barcode" else how)
                if param == "barcode":
                    # Remember it so the next scan of this record is offline
                    sc = r.setdefault("scanned_codes", [])
                    if code not in sc:
                        sc.append(code)
            if found:
                if param == "barcode":
                    try:
                        save_cache(collection)
                    except OSError:
                        pass
                return out

    if not out and any(c.isdigit() for c in norm) and len(norm) >= 4:
        for r in collection:
            for c in r.get("catnos") or []:
                nc = normalize_catno(c)
                if len(nc) >= 4 and (norm in nc or nc in norm):
                    add(r, "similar catno")
                    break
    return out


class PrintQueue:
    """Records selected for the next print batch.

    Shared between the terminal prompt and the collection view (which runs
    in a background thread), hence the lock. Records are keyed by
    (release_id, instance_id) so two copies of a release are distinct.
    """

    def __init__(self):
        self._items = []
        self._lock = threading.RLock()

    def add(self, rec):
        with self._lock:
            if self.contains(rec):
                return False
            self._items.append(rec)
            bump_data_version()
            return True

    def remove(self, rec):
        with self._lock:
            k = _record_key(rec)
            before = len(self._items)
            self._items = [r for r in self._items if _record_key(r) != k]
            changed = len(self._items) != before
            if changed:
                bump_data_version()
            return changed

    def contains(self, rec):
        with self._lock:
            k = _record_key(rec)
            return any(_record_key(r) == k for r in self._items)

    def keys(self):
        with self._lock:
            return {_record_key(r) for r in self._items}

    def items(self):
        with self._lock:
            return list(self._items)

    def drain(self):
        with self._lock:
            items, self._items = self._items, []
            if items:
                bump_data_version()
            return items

    def __len__(self):
        with self._lock:
            return len(self._items)


PRINT_QUEUE = PrintQueue()


def write_record_field(record, field_id, value, token, username, collection):
    """POST one field to Discogs and patch the in-memory record + cache. Returns bool."""
    ok = update_field_value(
        token, username,
        record["folder_id"], record["release_id"], record["instance_id"],
        field_id, value,
    )
    if ok:
        with _cache_lock:
            record.setdefault("collection_fields", {})[str(field_id)] = value
        try:
            save_cache(collection)
        except Exception as e:
            sys.stdout.write(f"\n  \033[33mwarning: cache save failed: {e}\033[0m")
    return ok


def view_context(token, username):
    """Field ids + print history the status helpers in collection_view need."""
    fields = get_field_definitions(token, username)
    logged = printed_dates_by_release()
    return collection_view.StatusContext(
        notes_fid=find_field_id(fields, "notes"),
        style_fid=find_field_id(fields, "genre", "style"),
        tag_fid=find_sale_field_id(fields),
        printed_date=lambda r: logged.get(r.get("release_id")) or record_printed_date(r, fields),
        release_cache=load_release_cache(),
    )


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


# ANSI background colours per status kind (terminal "buttons")
_CHIP_COLOURS = {"tagged": "44", "to_list": "46", "for_sale": "45", "sold": "41"}


def sale_status_chips(options, current, numbered=True):
    """One line of 'buttons' for a status dropdown: the current option is filled
    with its colour, the others dimmed, e.g.  [1 Tagged] [2 To list] [3 Listed] [4 Sold]
    """
    cur_l = (current or "").strip().lower()
    out = []
    for i, o in enumerate(options):
        text = f" {i + 1} {o} " if numbered else f" {o} "
        if o.strip().lower() == cur_l:
            bg = _CHIP_COLOURS.get(sale_status_kind(o), "47")
            out.append(f"\033[1;97;{bg}m{text}\033[0m")
        else:
            out.append(f"\033[2m[{text.strip()}]\033[0m" if not numbered else f"\033[2m{text}\033[0m")
    return " ".join(out)


def _pick_option(name, options, current=None, chips=False):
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
        if chips and pages == 1:
            out = [f"  \033[1m{name}\033[0m  \033[2m1-{len(shown)}: set · Space: next · Enter: cancel\033[0m"]
            if cur_l and not in_list:
                out.append(f"    \033[2mcurrent: {current} (no longer an option on Discogs)\033[0m")
            out.append("    " + sale_status_chips(options, current))
            sys.stdout.write("\n".join(out) + "\n  > ")
            sys.stdout.flush()
            lines_drawn = len(out)
            return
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
    choice = _pick_option(meta.get("name", "For sale"), sale_status_options(meta), current, chips=True)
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


def edit_record_fields(record, token, username, collection, allow_queue=False, note=""):
    """Inline edit panel for a single collection record.

    Lets the user edit the Collection Notes and Collection Genre/Style fields,
    POSTs the changes back to Discogs in place (no delete/re-add), and patches
    both the in-memory record and the on-disk collection cache.

    The '[Label printed …]' marker (if any) is kept out of the notes editor
    and re-attached as the last line on save, so appending never buries it.

    With allow_queue=True (scanner flow) the panel offers [p] to queue the
    record for printing; returns "queue" in that case, else None.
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
        return None

    cached = record.setdefault("collection_fields", {})
    artist = clean_name(record["artist"])
    title = record["title"]

    def _label(fid):
        meta = fields.get(fid) or {}
        name = meta.get("name", "?")
        return f"{name} ({meta.get('type', 'textarea')})"

    def _save(fid, value):
        sys.stdout.write("  Saving to Discogs… ")
        sys.stdout.flush()
        if write_record_field(record, fid, value, token, username, collection):
            sys.stdout.write("\033[32m✓ saved\033[0m\n")
        else:
            sys.stdout.write("\033[31m✗ failed\033[0m\n")

    while True:
        ctx = view_context(token, username)
        _, info = collection_view.record_status(record, ctx)
        suggestion = info["suggestion"] if genre_fid is not None and not info["style"] else ""

        sys.stdout.write("\r\033[J\n")
        sys.stdout.write(f"  \033[1mEdit:\033[0m {artist} — {title}\n")
        meta_line = " · ".join(x for x in (
            record.get("label", ""), ", ".join(record.get("catnos") or []),
            str(record.get("year") or ""), note) if x)
        if meta_line:
            sys.stdout.write(f"  \033[2m{meta_line}\033[0m\n")
        styles = info["styles"] or info["genres"] or []
        sys.stdout.write(f"  Status: {collection_view.status_line(record, ctx)}"
                         + (f"   \033[2mDiscogs: {', '.join(styles)}\033[0m" if styles else "") + "\n")
        sys.stdout.write("  " + "─" * 56 + "\n")
        menu = []
        if notes_fid is not None:
            cur = split_print_marker(cached.get(str(notes_fid), ""))[0].replace("\n", " ⏎ ")
            preview = (cur[:48] + "…") if len(cur) > 48 else cur
            menu.append(("notes", notes_fid))
            sys.stdout.write(f"  [{len(menu)}] {_label(notes_fid):<32} : {preview}\n")
        if genre_fid is not None:
            cur = cached.get(str(genre_fid), "")
            menu.append(("genre", genre_fid))
            sys.stdout.write(f"  [{len(menu)}] {_label(genre_fid):<32} : {cur}\n")
        if sale_fid is not None:
            cur = cached.get(str(sale_fid), "")
            sopts = sale_status_options(fields.get(sale_fid) or {})
            shown_cur = sale_status_chips(sopts, cur, numbered=False)
            if cur and cur not in sopts:
                shown_cur += f"  \033[2m(now: {cur})\033[0m"
            menu.append(("sale", sale_fid))
            sys.stdout.write(f"  [{len(menu)}] {_label(sale_fid):<32} : {shown_cur}\n")
        for fid in extra_dropdowns[:max(0, 9 - len(menu))]:
            menu.append(("dropdown", fid))
            sys.stdout.write(f"  [{len(menu)}] {_label(fid):<32} : {cached.get(str(fid), '')}\n")
        if sale_fid is None:
            sys.stdout.write("  \033[2m(no 'For sale' field — create one on Discogs: Collection → Settings → Custom fields)\033[0m\n")
        if suggestion:
            sys.stdout.write(f"  [s] Set {fields[genre_fid]['name']} to '{suggestion}' (the only Discogs style)\n")
        if allow_queue:
            sys.stdout.write("  [p] Queue for printing and go back\n")
        sys.stdout.write("  " + "─" * 56 + "\n")
        sys.stdout.write(f"  Pick a field (1-{len(menu)}), or Enter to go back: ")
        sys.stdout.flush()

        ch = _getch()
        if ch in _KEY_ENTER or ch == _KEY_CTRL_C:
            sys.stdout.write("\n")
            return None
        if allow_queue and ch in ("p", "P"):
            sys.stdout.write("\n")
            return "queue"
        if suggestion and ch in ("s", "S"):
            sys.stdout.write("s\n\n")
            gmeta = fields.get(genre_fid) or {}
            if gmeta.get("type") == "dropdown" and suggestion not in (gmeta.get("options") or []):
                sys.stdout.write(f"  \033[33m'{suggestion}' is not an option of the {gmeta.get('name')} dropdown.\033[0m\n")
                continue
            _save(genre_fid, suggestion)
            continue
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
            new_value = check = _pick_option(meta.get("name", "?"), opts, current, chips=(kind == "sale"))
        elif kind == "notes":
            body, marker = split_print_marker(current)
            new_body = _edit_notes(body)
            new_value = None if new_body is None else join_print_marker(new_body, marker)
            check = new_body
        else:
            pool = gather_genre_pool(collection, genre_fid)
            new_value = check = _edit_genre(current, pool)

        if new_value is None:
            sys.stdout.write("  \033[2m(cancelled)\033[0m\n")
            continue
        if new_value == current:
            sys.stdout.write("  \033[2m(no change)\033[0m\n")
            continue
        if not check.strip():
            sys.stdout.write("  \033[33mDiscogs API can't clear a field — type a new value to overwrite.\033[0m\n")
            continue
        _save(fid, new_value)


class ViewBackend:
    """Adapter between collection_view's web server and this script's helpers.

    In app mode (--app) the page also prints: print jobs are put on
    `self.jobs` and run by the main thread (run_app), which keeps Bluetooth
    on the main thread and off the HTTP threads.
    """

    def __init__(self, collection, token, username, queue, app_mode=False, labels_dir=None):
        self.collection = collection
        self.token = token
        self.username = username
        self.queue = queue
        self.app_mode = app_mode
        self.loading = False
        self.labels_dir = labels_dir or os.path.join(SCRIPT_DIR, "labels", f"labels-{datetime.now():%Y-%m-%d}")
        self.jobs = queue_mod.Queue()
        self.quit_event = threading.Event()
        self._batch = 0
        self._print = {"stage": "idle", "labels": [], "message": "", "done": 0, "total": 0}
        self._print_lock = threading.Lock()

    # -- app mode: scan, print, quit --

    def scan(self, code):
        return find_records_by_code(code, self.collection, load_release_cache(), self.token)

    def quit(self):
        self.quit_event.set()
        self.jobs.put(None)  # wake the main loop

    def print_state(self):
        with self._print_lock:
            st = dict(self._print)
            st["labels"] = [{k: v for k, v in lb.items() if k not in ("path", "record")}
                            for lb in self._print["labels"]]
            return st

    def _set_print(self, **kw):
        # Not a data change: the page polls the print state separately
        with self._print_lock:
            self._print.update(kw)

    def label_file(self, name):
        with self._print_lock:
            for lb in self._print["labels"]:
                if os.path.basename(lb["path"]) == name and os.path.exists(lb["path"]):
                    return lb["path"]
        return None

    def print_action(self, body):
        action = body.get("action")
        stage = self._print["stage"]
        if stage in ("preparing", "printing"):
            return False, "A print job is already running."
        if action == "prepare":
            recs = self.queue.items()
            if not recs:
                return False, "Nothing queued."
            self._set_print(stage="preparing", labels=[], message="", done=0, total=len(recs))
            self.jobs.put(("prepare", recs))
            return True, None
        if action == "print":
            labels = self._print["labels"]
            idx = [i for i in body.get("indices", range(len(labels))) if 0 <= int(i) < len(labels)]
            idx = [int(i) for i in idx if not labels[int(i)]["printed"]]
            if not idx:
                return False, "No labels selected."
            self._set_print(stage="printing", message="Starting…", done=0, total=len(idx))
            self.jobs.put(("print", idx))
            return True, None
        if action == "reset":
            self._set_print(stage="idle", labels=[], message="", done=0, total=0)
            return True, None
        return False, "unknown action"

    def run_job(self, job):
        """Called on the main thread by run_app()."""
        kind, arg = job
        try:
            if kind == "prepare":
                self._prepare(arg)
            elif kind == "print":
                self._print_labels(arg)
        except Exception as e:  # surface, don't kill the app
            print(f"  job {kind} failed: {e}")
            self._set_print(stage="error", message=str(e))

    def _prepare(self, recs):
        os.makedirs(self.labels_dir, exist_ok=True)
        self._batch += 1
        stamp = datetime.now().strftime("%H%M%S")
        labels = []
        for i, rec in enumerate(recs):
            self._set_print(message=f"Making label {i + 1} of {len(recs)}…", done=i)
            data = build_label_data(rec, self.token, self.username)
            caption = data.get("Artist - Title", f"record_{i}")
            safe = "".join(c if c.isalnum() else "_" for c in caption)[:40].strip("_")
            path = os.path.join(self.labels_dir, f"label_{stamp}_{i:02d}_{safe}.png")
            generate_label(data, path)
            labels.append({"key": collection_view.record_key(rec), "caption": caption,
                           "image": f"/labels/{os.path.basename(path)}", "printed": False,
                           "path": path, "record": rec})
        self._set_print(stage="ready", labels=labels, done=len(recs), message="")

    def _print_labels(self, idx):
        labels = self._print["labels"]
        label_files = [(i, labels[i]["caption"], labels[i]["path"]) for i in idx]
        printed = asyncio.run(_print_all(label_files, on_progress=lambda m: self._set_print(message=m)))
        done_idx = [i for i, _, _ in printed]
        for i in done_idx:
            labels[i]["printed"] = True
        if printed:
            recs = [labels[i]["record"] for i in done_idx]
            log_and_sync_printed(recs, [labels[i]["path"] for i in done_idx],
                                 self.token, self.username, self.collection)
            for r in recs:
                self.queue.remove(r)
        if len(printed) == len(idx):
            self._set_print(stage="done", done=len(printed),
                            message=f"Printed {len(printed)} label{'s' if len(printed) != 1 else ''}.")
        else:
            last = self._print.get("message", "")
            self._set_print(stage="ready", done=len(printed),
                            message=f"{len(printed)} of {len(idx)} printed. {last} Check the printer and try again.")

    def context(self):
        return view_context(self.token, self.username)

    def version(self):
        return data_version()

    def genre_pool(self):
        fields = get_field_definitions(self.token, self.username)
        fid = find_field_id(fields, "genre", "style")
        if fid is not None and fields[fid].get("type") == "dropdown":
            return list(fields[fid].get("options") or [])
        return gather_genre_pool(self.collection, fid)

    def _field(self, *keywords, value=None):
        fields = get_field_definitions(self.token, self.username)
        fid = find_field_id(fields, *keywords)
        if fid is None:
            return None, "field not found in your Discogs collection"
        meta = fields.get(fid) or {}
        if meta.get("type") == "dropdown" and value not in (meta.get("options") or []):
            return None, f"'{value}' is not an option of the '{meta['name']}' dropdown on Discogs"
        return fid, None

    def tag_field(self):
        """{"name", "options"} of the status dropdown, or None."""
        fields = get_field_definitions(self.token, self.username)
        fid = find_sale_field_id(fields)
        if fid is None:
            return None
        meta = fields[fid]
        return {"name": meta.get("name", ""), "options": sale_status_options(meta),
                "kinds": {o: sale_status_kind(o) for o in sale_status_options(meta)}}

    def set_tag(self, rec, value):
        ok, msg = set_sale_status(rec, self.token, self.username, self.collection, value)
        return ok, None if ok else msg

    def set_notes(self, rec, body):
        fid, err = self._field("notes")
        if fid is None:
            return False, err
        _, marker = split_print_marker((rec.get("collection_fields") or {}).get(str(fid), ""))
        value = join_print_marker(body, marker)
        ok = write_record_field(rec, fid, value, self.token, self.username, self.collection)
        return ok, None if ok else "Discogs rejected the write"

    def set_style(self, rec, value):
        fid, err = self._field("genre", "style", value=value)
        if fid is None:
            return False, err
        ok = write_record_field(rec, fid, value, self.token, self.username, self.collection)
        return ok, None if ok else "Discogs rejected the write"

    def fetch_details(self, release_id):
        return fetch_release_info(release_id, self.token, quiet=True, save=False)

    def save_details(self):
        save_release_cache()


_view_server = None


SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
APP_STATE_PATH = os.path.expanduser("~/.discogs_niimbot_app")


def open_app_window(url):
    """Open the page in a standalone Chrome window if possible, else the default browser."""
    chrome = "/Applications/Google Chrome.app"
    if (sys.platform == "darwin" and os.path.isdir(chrome)
            and os.environ.get("DISCOGS_APP_BROWSER", "chrome") == "chrome"):
        try:
            subprocess.run(["open", "-na", chrome, "--args", f"--app={url}"], check=True)
            return
        except Exception:
            pass
    import webbrowser
    webbrowser.open(url)


def _running_app_url():
    """URL of an already running --app instance, or None."""
    try:
        with open(APP_STATE_PATH) as f:
            pid, url = f.read().split(None, 1)
        os.kill(int(pid), 0)
        return url.strip()
    except (OSError, ValueError):
        return None


def run_app(args):
    """--app: no terminal prompt. Serve the collection page, print from it.

    The server starts first (the page shows "Loading…"), the collection
    loads on the main thread, then the main thread runs print jobs until the
    page's Quit button (or Ctrl+C / SIGTERM).
    """
    url = _running_app_url()
    if url:
        print(f"Already running: {url}")
        if not args.no_browser:
            open_app_window(url)
        return
    try:
        with open(TOKEN_PATH) as f:
            has_token = bool(f.read().strip())
    except OSError:
        has_token = False
    if not has_token:
        print(f"No Discogs token in {TOKEN_PATH}. Run once from a terminal, or use the macOS app.")
        sys.exit(1)

    token = load_token()
    username = get_username(token)
    print(f"Logged in as: {username}")
    collection = []
    backend = ViewBackend(collection, token, username, PRINT_QUEUE, app_mode=True)
    backend.loading = True
    port = int(os.environ.get("DISCOGS_VIEW_PORT", "0") or 0)
    server = collection_view.CollectionViewServer(backend, port=port)
    url = server.start()
    with open(APP_STATE_PATH, "w") as f:
        f.write(f"{os.getpid()} {url}\n")
    print(f"Collection view: {url}")
    if not args.no_browser:
        open_app_window(url)

    import signal
    signal.signal(signal.SIGTERM, lambda *_: backend.quit())
    try:
        collection[:] = load_collection(token, username, full_refresh=args.full_refresh)
        backend.loading = False
        bump_data_version()
        sync_pending_prints(token, username, collection)
        while not backend.quit_event.is_set():
            job = backend.jobs.get()
            if job is not None:
                backend.run_job(job)
    except KeyboardInterrupt:
        pass
    finally:
        server.stop()
        try:
            if _running_app_url() == url:
                os.remove(APP_STATE_PATH)
        except OSError:
            pass
        print("Stopped.")


def open_collection_view(collection, token, username, queue=None, open_browser=True):
    """Start (once) and open the collection view. Returns its URL."""
    global _view_server
    if _view_server is None:
        backend = ViewBackend(collection, token, username, queue or PRINT_QUEUE)
        port = int(os.environ.get("DISCOGS_VIEW_PORT", "0") or 0)
        _view_server = collection_view.CollectionViewServer(backend, port=port)
    if open_browser:
        return _view_server.open_in_browser()
    return _view_server.start()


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


SCAN_ACTIONS = ("edit", "select")
# Keys arriving faster than this are a barcode scanner "typing", not a human:
# digits in such a burst are text, never a "pick result N" shortcut.
SCAN_BURST_SECONDS = 0.035


def _pick_record(hits, code):
    """Blocking pick list for an ambiguous scan. Returns (rec, how) or None."""
    hits = hits[:10]
    sys.stdout.write("\r\033[J\n")
    sys.stdout.write(f"  \033[1m{len(hits)} records match '{code}':\033[0m\n")
    for i, (r, how) in enumerate(hits):
        catno = ", ".join(r.get("catnos") or [])
        sys.stdout.write(
            f"  [{i}] {r['artist']} - {r['title']} \033[2m({r.get('label', '')}"
            f"{' · ' + catno if catno else ''}{' · ' + str(r['year']) if r.get('year') else ''}"
            f" · {how})\033[0m\n"
        )
    sys.stdout.write(f"  Pick 0-{len(hits) - 1}, any other key to cancel: ")
    sys.stdout.flush()
    ch = _getch()
    sys.stdout.write("\n")
    if ch.isdigit() and int(ch) < len(hits):
        return hits[int(ch)]
    return None


def get_release_ids(collection, token, username, queue=None, scan_action="edit"):
    """Interactive input with live search and catalog-number scanning.

    Selections go into `queue` (default: the shared PRINT_QUEUE, which the
    collection view also writes to). Returns the drained list of records.
    """
    queue = PRINT_QUEUE if queue is None else queue
    if scan_action not in SCAN_ACTIONS:
        scan_action = "edit"
    buf = ""
    matches = []
    status_msg = ""
    edit_mode = False   # Ctrl+E sets this; next digit picks a match to edit
    sale_mode = False   # Ctrl+F sets this; next digit sets that match's sale status
    scan_mode = False   # Ctrl+B: no live search, every Enter is a scan
    last_key_at = 0.0
    burst = False       # current buffer arrived as a scanner burst

    # Print history: local log, plus whatever is already marked on Discogs
    fields = get_field_definitions(token, username)
    logged_dates = printed_dates_by_release()

    def _printed_tag(r):
        d = logged_dates.get(r["release_id"]) or record_printed_date(r, fields)
        if not d:
            return ""
        return " \033[2m[printed]\033[0m" if d == "yes" else f" \033[2m[printed {d}]\033[0m"

    def _write(s):
        sys.stdout.write(s)
        sys.stdout.flush()

    def _has_letters():
        return any(c.isalpha() for c in buf)

    def _prompt():
        tags = []
        if scan_mode:
            tags.append(f"\033[36m[scan → {scan_action}]\033[0m")
        if edit_mode:
            tags.append("[edit which? 0-4]")
        if sale_mode:
            tags.append("[status: which? 0-4]")
        if len(queue):
            tags.append(f"[{len(queue)} selected]")
        return (" ".join(tags) + " " if tags else "") + f"> {buf}"

    def _redraw():
        nonlocal matches
        _write(f"\r\033[J")

        if status_msg:
            _write(f"  {status_msg}\n")

        _write(_prompt())

        results = []
        if _has_letters() and not scan_mode:
            matches = search_collection(buf, collection, 5)
            selected_keys = queue.keys()
            for i, r in enumerate(matches):
                added = " *" if _record_key(r) in selected_keys else ""
                results.append(f"[{i}] {r['artist']} - {r['title']} ({r['label']}){added}{_printed_tag(r)}{sale_status_tag(record_sale_status(r, fields))}")
        else:
            matches = []

        if results:
            _write("\n")
            for line in results:
                _write(f"  {line}\n")
            _write(f"\033[{len(results) + 1}A")
            _write(f"\r{_prompt()}")

        sys.stdout.flush()

    def _select(rec):
        if queue.add(rec):
            return f"+ {rec['artist']} - {rec['title']}"
        return f"(already added: {rec['artist']} - {rec['title']})"

    def _handle_code(code, scanned):
        """Enter on a non-empty line: release ID/URL, catalog number or barcode."""
        _write(f"\r\033[J  Looking up '{code}'…")
        hits = find_records_by_code(code, collection, load_release_cache(), token)
        if not hits:
            if DISCOGS_RELEASE_URL_RE.search(code):
                return f"Release {validate_release_id(code)} not found in collection."
            return f"No release ID, catalog number or barcode '{code}' in your collection."
        if len(hits) == 1 and hits[0][1] != "similar catno":
            rec, how = hits[0]
        else:
            picked = _pick_record(hits, code)
            if picked is None:
                return "(scan cancelled)"
            rec, how = picked
        # A typed release ID/URL keeps its old meaning: add to the selection
        if how == "release id" and not scanned:
            return _select(rec)
        ctx = view_context(token, username)
        if scan_action == "select":
            return f"{_select(rec)}  {collection_view.status_line(rec, ctx)}  \033[2m({how})\033[0m"
        _write("\r\033[J")
        result = edit_record_fields(rec, token, username, collection,
                                    allow_queue=True, note=f"matched by {how}")
        if result == "queue":
            return _select(rec)
        ctx = view_context(token, username)
        return f"Done: {rec['artist']} - {rec['title']}  {collection_view.status_line(rec, ctx)}"

    print("\nType to search (artist/title/label), paste release IDs/URLs, or scan a catalog number.")
    print("Press 0-4 to pick a search result. Ctrl+E then 0-4 to edit notes/genre/tag.")
    print("Ctrl+F then 0-4 to set a record's status (Tagged / To list / Listed / Sold).")
    print("Enter on a catalog number / barcode opens its edit panel. Ctrl+B: scan mode, Tab: scan → edit/select.")
    print("Ctrl+G: collection view in the browser. Ctrl+R: refresh. Enter on empty line to finish.\n")
    if len(queue):
        status_msg = f"{len(queue)} record(s) already queued."
    _redraw()

    while True:
        ch = _getch()
        now = time.monotonic()
        fast = (now - last_key_at) < SCAN_BURST_SECONDS
        last_key_at = now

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

        # Ctrl+B — toggle scan mode
        if ch == '\x02':
            scan_mode = not scan_mode
            edit_mode = False
            status_msg = ("Scan mode: scan a catalog number or barcode (Ctrl+B to leave)."
                          if scan_mode else "Scan mode off.")
            _redraw()
            continue

        # Tab — toggle what a scan does
        if ch == '\t':
            scan_action = SCAN_ACTIONS[(SCAN_ACTIONS.index(scan_action) + 1) % len(SCAN_ACTIONS)]
            status_msg = f"A scan now {'opens the edit panel' if scan_action == 'edit' else 'adds to the selection'}."
            _redraw()
            continue

        # Ctrl+G — collection view in the browser
        if ch == '\x07':
            try:
                url = open_collection_view(collection, token, username, queue)
                status_msg = f"Collection view: {url}"
            except OSError as e:
                status_msg = f"Could not start the collection view: {e}"
            _redraw()
            continue

        # Ctrl+R → refresh collection
        if ch == '\x12':
            _write("\r\033[J")
            _write("  Refreshing collection (page 1)...")
            sys.stdout.flush()
            refreshed = refresh_collection(token, username, collection)
            collection[:] = refreshed
            status_msg = f"Refreshed — {len(collection)} releases"
            _redraw()
            continue

        # Enter — also drops out of edit-mode if armed
        if ch in ('\r', '\n'):
            edit_mode = False
            sale_mode = False
            if not buf:
                if len(queue):
                    _write("\r\033[J\n")
                    break
                status_msg = "Select at least one release."
                _redraw()
                continue

            code = buf
            scanned = scan_mode or (burst and fast and len(code) >= 3)
            buf = ""
            burst = False
            status_msg = _handle_code(code, scanned)
            _redraw()
            continue

        # Backspace
        if ch in ('\x7f', '\b'):
            buf = buf[:-1]
            burst = False
            status_msg = ""
            _redraw()
            continue

        # Ignore escape sequences
        if ch.startswith('\x1b'):
            continue

        # Ignore non-printable
        if not ch.isprintable():
            continue

        # Digit 0-4 while search results showing → instant select (or edit, if armed).
        # Not during a scanner burst: there the digit is part of the code.
        if _has_letters() and matches and ch.isdigit() and not scan_mode and not (fast and burst):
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
                status_msg = _select(r)
                buf = ""
                _redraw()
                continue
            # Out-of-range digit while armed → cancel edit mode, fall through
            if edit_mode or sale_mode:
                edit_mode = sale_mode = False
                status_msg = "Cancelled (no result at that index)."
                _redraw()
                continue

        # Normal character. A buffer counts as a scanner burst while every
        # key after the first arrives within SCAN_BURST_SECONDS.
        burst = (burst and fast) if buf else True
        buf += ch
        status_msg = ""
        _redraw()

    return queue.drain()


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


async def _print_all(label_files, on_progress=None):
    """Connect once, print all labels sequentially, disconnect.

    Returns the list of label tuples that printed successfully (may be a
    partial list if the connection drops mid-batch). on_progress(message)
    is called with short status lines (used by the app's print panel).
    """
    def _say(msg):
        print(msg)
        if on_progress:
            on_progress(msg.strip())

    from nimmy.bluetooth import find_device
    from nimmy.printer import PrinterClient

    total = len(label_files)
    printed = []

    _say("  Scanning for printer...")
    try:
        device = await find_device("b1")
        printer = PrinterClient(device)
        await printer.connect()
    except Exception as e:
        _say(f"  Error: could not connect to printer ({e}).")
        return printed
    if not printer.transport.client or not printer.transport.client.is_connected:
        _say("  Error: could not connect to printer.")
        return printed
    if not printer.char_uuid:
        await printer.find_characteristics()

    _say(f"  Connected to {device.name}")

    # Send a heartbeat to let the printer settle before first print
    try:
        await printer.heartbeat()
        await asyncio.sleep(0.5)
    except Exception:
        pass

    try:
        for i, lf in enumerate(label_files):
            _, caption, filepath = lf
            _say(f"  [{i+1}/{total}] {caption}")
            img = resize_for_printer(filepath)
            await printer.print_image(img, density=3)
            printed.append(lf)
            if i < total - 1:
                await asyncio.sleep(0.5)
    except Exception as e:
        _say(f"  Print error: {e}")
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

def parse_args(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="Discogs → Niimbot B1 label printer")
    ap.add_argument("--view", "--grid", dest="view", action="store_true",
                    help="open the collection view in the browser at startup")
    ap.add_argument("--scan-action", choices=SCAN_ACTIONS,
                    default=os.environ.get("DISCOGS_SCAN_ACTION", "edit"),
                    help="what a scanned catalog number does (default: edit)")
    ap.add_argument("--full-refresh", action="store_true",
                    help="re-fetch the whole collection instead of only page 1")
    ap.add_argument("--app", action="store_true",
                    help="no terminal prompt: open the collection page and print from it")
    ap.add_argument("--no-browser", action="store_true",
                    help="with --app: don't open a browser window")
    return ap.parse_args(argv)


def main():
    args = parse_args()
    if args.app:
        os.chdir(SCRIPT_DIR)
        return run_app(args)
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
    collection = load_collection(token, username, full_refresh=args.full_refresh)

    # Push any print records that failed to reach Discogs last time
    sync_pending_prints(token, username, collection)

    batch = 0
    current_date = datetime.now().strftime('%Y-%m-%d')
    labels_dir = os.path.join('labels', f'labels-{current_date}')
    os.makedirs(labels_dir, exist_ok=True)

    if args.view:
        try:
            url = open_collection_view(collection, token, username)
            print(f"\nCollection view: {url}")
        except OSError as e:
            print(f"\nCould not start the collection view: {e}")

    while True:
        # 4. Interactive search & select
        selected_records = get_release_ids(collection, token, username, scan_action=args.scan_action)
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
