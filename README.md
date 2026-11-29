# Discogs Niimbot Label Printer

Generates and prints vinyl record labels from a Discogs collection onto a Niimbot B1 thermal printer over Bluetooth.

## Requirements

- Python 3.13+
- macOS (uses system Helvetica fonts and Preview.app)
- Niimbot B1 printer
- Discogs account

## Setup

```bash
python3 -m venv venv
source venv/bin/activate
pip install Pillow requests tqdm bleak loguru
```

You'll need a Discogs personal token. Get one at [discogs.com/settings/developers](https://www.discogs.com/settings/developers). The app asks for it on first run and saves it to `~/.discogs_token`. You can also set it in the `DISCOGS_TOKEN` environment variable, which takes priority over the file.

## Mac app (Dock icon)

Build the app once (from the project folder, after the setup above):

```bash
./macos/build_app.sh
```

This creates **Discogs Labels.app** in `~/Applications`. Open it once from Finder, then drag it to the Dock.

Clicking the icon starts the tool in the background and opens your collection in its own window (a Chrome app window if Chrome is installed, otherwise your default browser). There's no terminal involved:

- **Scan or search:** scan a catalog number or barcode with the page open (no need to click the search box first). The record opens straight away; after *Save*, the panel closes, ready for the next scan.
- **Print:** open a record and choose *Queue for printing*. Then use **Print (N)** at the top: *Make labels* shows a preview of each label, untick any you don't want, and *Print*. Printed labels are logged and marked on Discogs as usual.
- **Quit** (top right) stops the app. Clicking the icon while it's running just brings the window back.

The first launch asks for your Discogs token. macOS also asks once for Bluetooth access when you first print. Logs go to `~/Library/Logs/DiscogsLabels.log`. If you move the project folder, run `build_app.sh` again.

The same mode works without the app: `python3 print_labels_api.py --app`.

## Usage

```bash
source venv/bin/activate
python3 print_labels_api.py              # terminal mode; --view also opens the collection view, --full-refresh re-fetches everything
```

1. Type to search your collection by artist, title, or label. Press a number to pick a result.
2. Keep searching to add more, paste a Discogs release ID or URL, or scan a catalog number.
3. Press Enter on an empty line when you're done selecting.
4. A preview opens in Preview.app. You can then print all, pick specific labels by index, or skip.
5. Labels are saved to `labels/labels-YYYY-MM-DD/`.

### Scanning catalog numbers

A USB or Bluetooth barcode scanner works as a keyboard: it types the code and presses Enter. Scan a record's catalog number (or its barcode) at the search prompt and its edit panel opens right away, so you can fill in Notes and Collection Style while the record is in your hands.

- Matching ignores case, spaces, dashes and dots: `WARP CD 123`, `warpcd123` and `WARP-CD-123` are the same.
- If several records share the catalog number, you get a short list to pick from.
- Barcodes match once the release's details are cached (they come from `/releases/{id}`, see *Fetch details* below). For a barcode that isn't cached yet, the tool asks Discogs' database search once, keeps only releases in your collection, and remembers the match.
- In the edit panel, `s` fills in Collection Style when Discogs lists exactly one style, and `p` adds the record to the print selection.
- The prompt tells a scanner from a person by typing speed, so digits in a scan are never taken as "pick result N". To be sure, press `Ctrl+B` for scan mode: live search is off and every Enter is a lookup.
- `Tab` switches what a scan does: open the edit panel (default) or just add the record to the selection. You can also start with `--scan-action select`, or set `DISCOGS_SCAN_ACTION=select`.

The first run after this update re-fetches the whole collection once, so the cache gets catalog numbers, styles and cover thumbnails.

### Collection view

The app window (or `Ctrl+G` at the prompt, or `python3 print_labels_api.py --view`) opens on a search bar. Type or scan, and the matching records show up as cards. The grid icon left of the search bar switches to the whole collection, colour-coded by status, with the genre/tag filters, sorting, *Fill 1 click* and *Fetch details*. The app remembers which one you had open.

| Status | Meaning |
|--------|---------|
| Missing both | No Notes and no Collection Style |
| Missing style | Has Notes, and Discogs lists several styles (or they aren't known yet), so you need to pick |
| Missing notes | Has a Collection Style but no Notes |
| 1 click | Has Notes, and the release has exactly one Discogs style, so it can be filled in for you |
| Ready | Everything filled in, no label yet |
| Printed | A label has been printed (print log or the Discogs printed field/marker); shown greyed out |

Search covers artist, title, label, catalog number and notes. With the whole collection open you can also filter by Discogs genre, your own Collection Style or Tag, and sort by status.

Click a record to edit its Notes and Collection Style. Changes are saved to Discogs straight away, and *Save & next* moves to the next record in the current view. *Queue for printing* adds the record to the terminal's selection: press Enter on an empty line there to print. *Fill 1 click* writes the single Discogs style into every "1 click" record, about one per second, and you can stop it at any time.

*Fetch details* calls `/releases/{id}` for records that aren't cached yet, about one per second (Discogs allows 60 a minute), and stores country, styles and barcodes in `.release_cache.json`. You only need it for barcode scanning, or if your cache has no styles. Records you print get cached anyway.

The page is served from `127.0.0.1` by the running script and only works with the link it prints (it carries a random token). It stops when you quit the script.

![Collection view](docs/screenshots/07_collection_view.png)

To try it without a Discogs account: `python3 docs/demo_collection_view.py` serves a made-up collection, and writes go nowhere.

### Print tracking

Every label that prints is written to `print_log.jsonl`, and the record is then marked as printed on Discogs:

- **Tag workflow (used first if present):** a dropdown with *Tagged / To list / Listed / Sold* (see below). A printed record whose Notes and Genre are both filled in is set to **Tagged**. Records already at To list, Listed or Sold are never moved back, and records with Notes or Genre still empty are left alone (the print stays in the local log; click *Tagged* yourself once they're done).
- **Recommended:** create a custom field once on Discogs (Collection → Settings → Custom fields), type *Textarea*, named something like **Label Printed**. Any field whose name contains "printed", "labeled" or "tagged" works. The print date is written there. A *Dropdown* field works too, set to an option like "Yes".
- **Without that field:** a `[Label printed YYYY-MM-DD]` line is kept at the end of the record's Notes. It's removed before the label is drawn, so it never shows up on the label itself.

If Discogs can't be reached, the entry stays unsynced in the log and is retried the next time the tool starts. Search results show `[printed …]` next to records that already have a label.

### Tagged / To list / Listed / Sold

The app follows one status per record, saved to Discogs:

| State | Meaning | How it's set |
|-------|---------|--------------|
| **Tagged** | All info filled in and the label printed | Automatically after printing (or click it) |
| **To list** | Going up for sale | One click |
| **Listed** | Listed for sale | One click |
| **Sold** | Gone | One click |

- **Collection view** (`Ctrl+G`): every card has the four buttons next to each other, and the current one is filled with its colour. The side panel has the same buttons, and the toolbar has a Tag filter (including "No tag" and old values).
- **Terminal:** `Ctrl+F`, then the result's number, then `1`-`4` (or `Space` for the next state). The `Ctrl+E` edit panel shows the same coloured row.
- Discogs can't empty a field, so a state can't be switched off, only changed to another one.

The status lives in a collection custom field. If you don't have one yet, create it once on the Discogs website (the API can't create fields):

1. discogs.com → **Collection** → **Settings** (gear icon) → **Custom fields** → add a field
2. Name it **For sale**, type **Dropdown**, with the options **For sale**, **Sold**, **Keep**

Any field whose name contains "sale", "sell" or "sold" is picked up, except price/date fields like "Sale price". If there's none, a dropdown whose options look like sale states is used instead, for example a **Tag** field with *Tagged / To list / Listed / Sold*. For a dropdown, the app only ever offers its real options, since Discogs rejects other values. A *Textarea* field works too: the app then writes "For sale", "Sold" or "Keep" ("Keep" stands in for "not for sale", because the API can't empty a field).

- Search, press `Ctrl+F`, then the result's number, then pick a status (`1`-`9`, or `Space` for the next one).
- The `Ctrl+E` edit panel lists the sale field too, and every dropdown field (Media/Sleeve Condition, …) now gets the same picker.
- Search results show the state with its real value: `[to list]`, `[listed]` / `[for sale]`, `[sold]`; *Tagged* shows as `[printed]`. "Keep" and old values aren't shown, to keep the list quiet.
- Dropdowns with more than 9 options (e.g. a Genre dropdown) page with `n`/`p` or the arrow keys. A value whose option was renamed on Discogs is shown as "no longer an option" and can't be re-picked.

If the field doesn't exist yet, `Ctrl+F` shows these setup steps; once you've created the field, press `Ctrl+F` again and it's picked up without restarting.

This only flags records in your collection. It does **not** create a Marketplace listing.

### Keyboard shortcuts

| Key | Action |
|-----|--------|
| `0`-`4` | Pick a search result |
| `Ctrl+E` then `0`-`4` | Edit notes / genre / tag / dropdown fields of a result |
| `Ctrl+F`, then `0`-`4` | Set the sale status of a result |
| Enter (on text) | Look up a release ID/URL, catalog number or barcode |
| `Ctrl+B` | Scan mode on/off |
| `Tab` | A scan opens the edit panel / adds to the selection |
| `Ctrl+G` | Open the collection view in the browser |
| `Ctrl+R` | Refresh collection from Discogs |
| `Ctrl+U` | Clear current input |
| Enter (empty) | Done selecting, generate labels |

## Tests

```bash
python3 -m unittest discover -s tests -v
```

The tests mock `requests`, so they need no token, network or printer.
