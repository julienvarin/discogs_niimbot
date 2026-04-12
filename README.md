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

### Keyboard shortcuts

| Key | Action |
|-----|--------|
| `0`-`4` | Pick a search result |
| `Ctrl+R` | Refresh collection from Discogs |
| `Ctrl+U` | Clear current input |
| Enter (empty) | Done selecting, generate labels |
