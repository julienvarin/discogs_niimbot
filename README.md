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

## Usage

```bash
source venv/bin/activate
python3 print_labels_api.py
```

1. Type to search your collection by artist, title, or label. Press a number to pick a result.
2. Keep searching to add more, or paste a Discogs release ID or URL directly.
3. Press Enter on an empty line when you're done selecting.
4. A preview opens in Preview.app. You can then print all, pick specific labels by index, or skip.
5. Labels are saved to `labels/labels-YYYY-MM-DD/`.

### Print tracking

Every label that prints is written to `print_log.jsonl`, and the record is then marked as printed on Discogs:

- **Recommended:** create a custom field once on Discogs (Collection → Settings → Custom fields), type *Textarea*, named something like **Label Printed**. Any field whose name contains "printed", "labeled" or "tagged" works. The print date is written there. A *Dropdown* field works too, set to an option like "Yes".
- **Without that field:** a `[Label printed YYYY-MM-DD]` line is kept at the end of the record's Notes. It's removed before the label is drawn, so it never shows up on the label itself.

If Discogs can't be reached, the entry stays unsynced in the log and is retried the next time the tool starts. Search results show `[printed …]` next to records that already have a label.

### For sale / Sold / Keep

You can flag records as for sale from the search screen, and the flag is saved to Discogs. It lives in a collection custom field, which you create once on the Discogs website (the API can't create fields):

1. discogs.com → **Collection** → **Settings** (gear icon) → **Custom fields** → add a field
2. Name it **For sale**, type **Dropdown**, with the options **For sale**, **Sold**, **Keep**

Any field whose name contains "sale", "sell" or "sold" is picked up, except price/date fields like "Sale price". If there's none, a dropdown whose options look like sale states is used instead, for example a **Tag** field with *Tagged / To list / Listed / Sold*. For a dropdown, the app only ever offers its real options, since Discogs rejects other values. A *Textarea* field works too: the app then writes "For sale", "Sold" or "Keep" ("Keep" stands in for "not for sale", because the API can't empty a field).

- Search, press `Ctrl+F`, then the result's number, then pick a status (`1`-`9`, or `Space` for the next one).
- The `Ctrl+E` edit panel lists the sale field too, and every dropdown field (Media/Sleeve Condition, …) now gets the same picker.
- Search results show the sale state with its real value: `[to list]`, `[listed]` / `[for sale]`, `[sold]`. Other values ("Keep", or "Tagged" in a mixed-purpose field) are not shown, to keep the list quiet.
- Dropdowns with more than 9 options (e.g. a Genre dropdown) page with `n`/`p` or the arrow keys. A value whose option was renamed on Discogs is shown as "no longer an option" and can't be re-picked.

If the field doesn't exist yet, `Ctrl+F` shows these setup steps; once you've created the field, press `Ctrl+F` again and it's picked up without restarting.

This only flags records in your collection. It does **not** create a Marketplace listing.

### Keyboard shortcuts

| Key | Action |
|-----|--------|
| `0`-`4` | Pick a search result |
| `Ctrl+E`, then `0`-`4` | Edit notes / genre / sale status / dropdown fields of a result |
| `Ctrl+F`, then `0`-`4` | Set the sale status of a result |
| `Ctrl+R` | Refresh collection from Discogs |
| `Ctrl+U` | Clear current input |
| Enter (empty) | Done selecting, generate labels |

## Tests

```bash
python3 -m unittest discover -s tests
```

The tests mock `requests` and the keyboard, so they need no Discogs token or printer.
