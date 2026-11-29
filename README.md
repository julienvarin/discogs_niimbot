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

You'll need a Discogs personal token. Get one at [discogs.com/settings/developers](https://www.discogs.com/settings/developers). The app asks for it on first run and saves it to `~/.discogs_token`.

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

### Keyboard shortcuts

| Key | Action |
|-----|--------|
| `0`-`4` | Pick a search result |
| `Ctrl+R` | Refresh collection from Discogs |
| `Ctrl+U` | Clear current input |
| Enter (empty) | Done selecting, generate labels |
