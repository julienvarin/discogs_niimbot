# Discogs Niimbot Label Printer

Print physical vinyl record labels from your Discogs collection on a Niimbot B1 thermal printer.

## Requirements

- Python 3.13+
- macOS (uses system fonts and Preview)
- Niimbot B1 printer (Bluetooth)
- Discogs account

## Setup

```bash
python3 -m venv venv
source venv/bin/activate
pip install Pillow requests tqdm bleak loguru
```

On first run, you'll be prompted for your Discogs personal token — get one at [discogs.com/settings/developers](https://www.discogs.com/settings/developers). It's saved to `~/.discogs_token` for future runs.

## Usage

```bash
source venv/bin/activate
python3 print_labels_api.py
```

1. Type to search your collection (artist, title, or label), press a number to pick a result
2. Repeat to add more records, or paste a Discogs release ID/URL directly
3. Press Enter on an empty line when done
4. Review the preview that opens, then choose to print all, specific labels by index, or skip
5. Labels are saved to `labels/labels-YYYY-MM-DD/`

### Keyboard shortcuts in search

| Key | Action |
|-----|--------|
| `0`–`4` | Pick from search results |
| `Ctrl+R` | Refresh collection (checks for new additions) |
| `Ctrl+U` | Clear current input |
| Enter (empty) | Finish selecting, proceed to generate |
