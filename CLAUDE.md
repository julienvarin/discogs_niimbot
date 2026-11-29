# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

Tool for generating and printing physical record labels from a Discogs vinyl collection. Fetches release metadata from the Discogs API, generates PNG label images (optimized for a Niimbot B1 thermal printer at 50x30mm), and sends them to the printer via Bluetooth.

## Project Structure

```
print_labels_api.py      — Main script (API-based workflow)
generate_label_png.py    — Label layout engine (imported by main script)
collection_view.py       — Tagging status per record + local web server for the collection grid
collection_view.html     — The grid page (template; token injected at serve time)
tests/                   — unittest suite (mocks requests; no token/printer needed)
docs/demo_collection_view.py — Serves the grid with a fake collection (for screenshots)
macos/                   — build_app.sh (makes "Discogs Labels.app"), launcher.sh (bundle executable), make_icon.py → icon.png
nimmy/                   — BLE printer library (local copy, modified from NiimPrintX)
labels/                  — Generated label sessions (gitignored)
.collection_cache.json   — Runtime collection cache (gitignored)
.release_cache.json      — Per-release /releases/{id} cache: country, styles, barcodes (gitignored)
print_log.jsonl          — Local log of printed labels + Discogs sync status (gitignored)
venv/                    — Python virtualenv (gitignored)
```

## Key Scripts

- **`print_labels_api.py`** — Primary script. API-only workflow: authenticates with Discogs token (`~/.discogs_token`), fetches collection via API, interactive search/select, generates labels, prints. Supports a local collection cache (`.collection_cache.json`) with incremental refresh. Uses async BLE printing via `nimmy` (single connection for batch).
- **`generate_label_png.py`** — Label layout engine. Defines the 3-row grid layout, font auto-shrinking logic, and `generate_label()` function. Pure PIL — no pandas dependency. Has a `main()` that generates a sample test label.

## Architecture

### Data Flow
1. **Input**: Discogs API (authenticated via personal token in `~/.discogs_token`)
2. **Processing**: Clean artist/label names (remove trailing `(N)` disambiguation), strip URLs from notes, format track indicators as line breaks, fetch country/styles from `/releases/{id}` endpoint
3. **Label generation**: `generate_label_png.generate_label(data_dict, output_path)` — PIL-based, 768x460px (2x scale of 384x230 B1 native), auto-shrinks fonts to fit blocks
4. **Preview**: Grid contact sheet opened in macOS Preview
5. **Print**: Resize to 384x230, send via Bluetooth to Niimbot B1

### Label Layout (`generate_label_png.py`)
Three-row grid, all coordinates defined in `BLOCKS` dict with 2x SCALE factor:
- **Row 1**: Year + Country (left), Artist - Title (right, up to 4 lines)
- **Row 2**: Collection Notes (full width, up to 4 lines)
- **Row 3**: Collection Style + Label (split), Discogs Styles (full width below)

Font rendering uses Helvetica from macOS system fonts (`/System/Library/Fonts/Helvetica.ttc`).

Pass `debug_blocks=True` to `generate_label()` to render block outlines for layout debugging.

### Label Data Dict Keys
All label-generating code expects: `Year`, `Country`, `Collection Note`, `Collection Style`, `Style(s)`, `Artist - Title`, `Label(s)`

### Discogs API
- Authenticated: uses personal token (`$DISCOGS_TOKEN`, else `~/.discogs_token`), handles 429 rate limiting with 60s backoff
- Collection cache in `.collection_cache.json`, refreshes page 1 on each run

### Collection cache fields
Each record: `release_id`, `instance_id`, `folder_id`, `artist`, `title`, `label`, `year`, `collection_fields` ({str(field_id): value}), `catnos` (all labels' catalog numbers, "none" dropped), `genres`/`styles` (from basic_information; `None` = unknown, `[]` = none), `thumb`, `formats`, `date_added`, optional `scanned_codes` (barcodes matched via the Discogs search). A cache without `catnos` triggers a one-time full refetch in `load_collection()`; `--full-refresh` forces one. Cache writes are atomic and go through `_cache_lock` (the web server thread shares the collection).

### Catalog-number scanner
- `find_records_by_code()` resolves Enter-ed text: Discogs URL → release ID; digits → release ID; `normalize_catno()` exact match on `catnos`; `normalize_barcode()` match on release-cache barcodes + `scanned_codes`; only if nothing local matched, `/database/search` (barcode, then catno) intersected with the collection; last resort "similar catno" substring match (codes containing a digit)
- In `get_release_ids()`: keys arriving < `SCAN_BURST_SECONDS` apart are a scanner burst, so digits there are text, not "pick result N". `Ctrl+B` scan mode disables live search; `Tab` toggles `scan_action` (`edit` → `edit_record_fields(..., allow_queue=True)`, or `select`). A typed (non-burst) release ID still just adds to the selection
- Selection lives in `PRINT_QUEUE` (`PrintQueue`, thread-safe), shared with the web view; `get_release_ids()` returns `queue.drain()`
- `edit_record_fields()` keeps the `[Label printed …]` marker out of the notes editor (`split_print_marker`/`join_print_marker`), offers `s` for the single-Discogs-style suggestion, `p` to queue (scanner flow)

### Collection view (`collection_view.py`)
- Status scale (worst → best): `missing_both`, `missing_style`, `missing_notes`, `easy`, `ready`, `printed` — `record_status()`; `easy` = has notes, no style, and Discogs has exactly one style (or no styles and one genre). Unknown styles never count as easy
- `CollectionViewServer` (ThreadingHTTPServer on 127.0.0.1, random port or `DISCOGS_VIEW_PORT`) talks to Discogs only through `ViewBackend` in `print_labels_api.py`. Requests need the random token (`?t=` or `X-View-Token`). API: `GET /api/state`, `GET /api/version` (polled every 4s), `POST /api/edit {key, field: notes|style, value}`, `POST /api/queue {key, queued}`, `POST /api/tag {key, value}`, `POST /api/details {stop?}` (background `/releases/{id}` fetch, 1.1s apart)
- Opened with `Ctrl+G` or `--view`; dies with the script
- Page layout: one toolbar, no header. `#grid-toggle` (left of the search box, `gridOn`, kept in localStorage) switches between search-only (nothing shown until you type or scan) and the whole collection; filters/sort/bulk buttons live in `#filters`, shown only with the grid on. `summary`/`statuses` are still in `/api/state` (status sort, Fill 1 click count) but there's no category bar any more
- `collection_view.py` must not import `print_labels_api` (the script runs as `__main__`, a second import would duplicate its globals)

### App mode (`--app`, used by the macOS app)
- `run_app()`: no terminal prompt. Starts the server first (page shows "Loading…" while `backend.loading`), writes `~/.discogs_niimbot_app` (`pid url`, used for single-instance + the launcher), opens the page (`open_app_window`: Chrome `--app=` window if installed, `DISCOGS_APP_BROWSER=default` to skip), loads the collection, then the **main thread runs print jobs** from `ViewBackend.jobs` (Bluetooth stays off the HTTP threads) until `/api/quit` or SIGTERM
- Page printing: `POST /api/print {action: prepare|print|reset, indices}` → `ViewBackend._prepare()` (build_label_data + generate_label into `labels/labels-DATE/`) and `_print_labels()` (`_print_all(..., on_progress)`, then `log_and_sync_printed`, printed records leave the queue). State via `print_state()` in `/api/state` and `/api/version` (polled every 0.8s while busy); previews at `GET /labels/<file>` (only files of the current job)
- `POST /api/scan {code}` → `find_records_by_code`; the page sends keys typed outside a field to the search box, so a scanner works without focusing it
- Printing from the page is refused unless `backend.app_mode` (in terminal mode the terminal prints)
- `macos/launcher.sh`: reopens the running instance's URL, asks for the token via osascript on first run, starts `venv/bin/python3 print_labels_api.py --app` with nohup (log: `~/Library/Logs/DiscogsLabels.log`) and shows a dialog if it dies during startup. Info.plist has `NSBluetoothAlwaysUsageDescription`

### Print tracking
- If the status dropdown has a "Tagged" option (`tag_printed_option`), `mark_printed_on_discogs` sets it — only when Notes and Genre are filled (`record_info_missing`), never over To list/Listed/Sold; incomplete records return ok without a write. Tag kinds in `TAG_PRINTED_KINDS` make `record_printed_date` return "yes" (old values like "Done" don't count). Otherwise:
- `print_labels()` returns only the label tuples that actually printed; `log_and_sync_printed()` appends them to `print_log.jsonl` and marks each on Discogs
- Target: a custom field whose name contains printed/labeled/tagged (`find_printed_field_id`); fallback is a trailing `[Label printed DATE]` line in Notes, removed by `strip_print_marker()` before rendering
- Unsynced log entries are retried at startup by `sync_pending_prints()`

### Sale status
- Stored in a collection custom field found by `find_sale_field_id` (name contains for sale/sale/sell/sold; price/date-like names excluded; dropdown preferred). The API can't create fields; `SALE_SETUP_HELP` tells the user how
- Fallback: a dropdown whose options include a "sold" state plus a "for_sale"/"to_list" state (the real collection uses field "Tag": Tagged / To list / Listed / Sold, which also holds labelling states and legacy values like "Done", "Y", "To do")
- Dropdown: only `meta["options"]` are ever written (Discogs rejects others). Textarea: `SALE_TEXT_VALUES` ("For sale", "Sold", "Keep" — Keep = not for sale, since the API can't clear a field)
- `record_sale_status(record, fields)` → `{"value", "kind", "field_id", "field_name"}` or None; `kind` ∈ tagged/to_list/for_sale/sold/keep/other ("Listed" → for_sale). Pure, reads the cache only — use it for colour-coding/grids
- `set_sale_status()` writes via `update_field_value()` and patches the cache; `prompt_sale_status()` is the Ctrl+F flow; `_pick_option()` is the generic dropdown picker also used by `edit_record_fields` for every dropdown field
- Collection view: `build_row` adds `tag`; `/api/state` has `tag_field` {name, options, kinds}; `POST /api/tag {key, value}` → `ViewBackend.set_tag`. Cards are `div.card` > `button.card-main` + `.chips` (the Tag buttons). Terminal chips: `sale_status_chips()`
- Dropdown Genre: `ViewBackend._field(value=…)` only accepts its options; `genre_pool()` returns them
- Marketplace listings (`POST /marketplace/listings`) are deliberately not created — that publishes a listing

### Printer
- Niimbot B1 thermal label printer, 203 DPI, 384px max width
- Uses `nimmy/` package (local copy of NiimPrintX's nimmy, with modifications to `printer.py`, `logger_config.py`) — imported directly, no path hacks needed
- Print batching: `_print_all()` sends `start_print`/`end_print` once per batch, cycling only `start_page_print`/`end_page_print` per label to avoid blank label feeds from repeated calibration

## Running

```bash
# Activate virtualenv
source venv/bin/activate

# Main workflow (--view opens the collection grid, --scan-action select, --full-refresh)
python3 print_labels_api.py

# App mode: no terminal prompt, print from the page (what the macOS app runs)
python3 print_labels_api.py --app

# Build the macOS app (Dock icon)
./macos/build_app.sh

# Tests (mocked requests)
python3 -m unittest discover -s tests -v

# Test label layout only (generates labels/label_test.png + debug version with block outlines)
python3 generate_label_png.py
```

### Interactive mode shortcuts
- Type text to search by artist/title/label; press `0`–`4` to pick a result
- Paste a release ID or Discogs URL and press Enter to add directly
- Enter on a catalog number / barcode (or a scanner burst) → edit panel, or add to selection with `--scan-action select` / `Tab`
- `Ctrl+B` — scan mode; `Ctrl+G` — collection view in the browser; `Ctrl+E` then `0`–`4` — edit a result
- `Ctrl+F` then `0`–`4` — set Tag state (coloured row; picker: `1`–`9`, `n`/`p` or arrows to page, Space = next option)
- `Ctrl+R` — refresh collection (re-fetches page 1)
- `Ctrl+U` — clear current input
- Empty Enter when records are selected → proceed to label generation

## Dependencies

Python 3.13, key packages: `Pillow`, `requests`, `tqdm`, `bleak`, `loguru`. No `requirements.txt` — dependencies are in the `venv/` virtualenv.

## Output Files

- `labels/labels-YYYY-MM-DD/` — Generated label PNGs per session, with `preview.png` contact sheet
