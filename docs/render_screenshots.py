#!/usr/bin/env python3
"""Render PNG mockups of the inline edit UI for documentation/PR.

Output: docs/screenshots/*.png
"""
import os
from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "screenshots")
os.makedirs(OUT, exist_ok=True)

# Try a few common monospace fonts
FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf",
    "/System/Library/Fonts/Menlo.ttc",
]
FONT_BOLD_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationMono-Bold.ttf",
]

def _font(size, bold=False):
    candidates = FONT_BOLD_CANDIDATES if bold else FONT_CANDIDATES
    for p in candidates:
        if os.path.exists(p):
            return ImageFont.truetype(p, size)
    return ImageFont.load_default()

FONT      = _font(15)
FONT_BOLD = _font(15, bold=True)
TITLEFONT = _font(13)

# Color palette (vaguely Dracula-ish for readability on white PR pages)
BG       = (30, 30, 38)
FG       = (224, 224, 224)
DIM      = (130, 130, 140)
GREEN    = (130, 220, 130)
YELLOW   = (230, 200, 110)
RED      = (230, 110, 100)
CYAN     = (120, 200, 230)
MAGENTA  = (200, 140, 220)
BOLD_FG  = (255, 255, 255)

# Per-line tokens: list of (text, color, bold)
# For brevity we render "spans" inside lines
def render_frame(filename, title, lines, width=860, line_h=22, pad=22):
    n = len(lines) + 2  # title + blank
    height = pad * 2 + n * line_h + 30
    img = Image.new("RGB", (width, height), BG)
    draw = ImageDraw.Draw(img)

    # Window chrome
    draw.rectangle((0, 0, width, 28), fill=(45, 45, 55))
    for i, c in enumerate([(255, 95, 86), (255, 189, 46), (39, 201, 63)]):
        cx = 16 + i * 20
        draw.ellipse((cx - 6, 8, cx + 6, 20), fill=c)
    draw.text((width // 2 - len(title) * 3, 7), title, font=TITLEFONT, fill=DIM)

    y = pad + 20
    for spans in lines:
        x = pad
        if spans is None:
            y += line_h
            continue
        for span in spans:
            if isinstance(span, str):
                text, color, bold = span, FG, False
            else:
                text = span[0]
                color = span[1] if len(span) > 1 else FG
                bold = span[2] if len(span) > 2 else False
            f = FONT_BOLD if bold else FONT
            draw.text((x, y), text, font=f, fill=color)
            try:
                w = f.getlength(text)
            except AttributeError:
                w = f.getsize(text)[0]
            x += w
        y += line_h

    img.save(os.path.join(OUT, filename))
    print(f"  wrote {filename}")


# ---- Frame 1: search results with hint ----
render_frame("01_search_results.png", "discogs_niimbot — search", [
    [("Type to search (artist/title/label), or paste release IDs/URLs.", DIM)],
    [("Press 0-4 to pick. ", DIM), ("Ctrl+E then 0-4 to edit notes/genre.", CYAN)],
    [("Ctrl+R refresh. Enter on empty line to finish.", DIM)],
    None,
    [("> floating points crush", FG)],
    [("  [0] Floating Points - Crush ", FG), ("(Ninja Tune)", DIM)],
    [("  [1] Floating Points - Crush ", FG), ("(Pampa Records)", DIM)],
])

# ---- Frame 2: edit mode armed ----
render_frame("02_edit_armed.png", "discogs_niimbot — Ctrl+E armed", [
    [("Type to search (artist/title/label), or paste release IDs/URLs.", DIM)],
    [("Press 0-4 to pick. Ctrl+E then 0-4 to edit notes/genre.", DIM)],
    [("Ctrl+R refresh. Enter on empty line to finish.", DIM)],
    None,
    [("[edit which? 0-4] ", YELLOW), ("> floating points crush", FG)],
    [("  [0] Floating Points - Crush ", FG), ("(Ninja Tune)", DIM)],
    [("  [1] Floating Points - Crush ", FG), ("(Pampa Records)", DIM)],
])

# ---- Frame 3: edit panel ----
render_frame("03_edit_panel.png", "discogs_niimbot — edit panel", [
    None,
    [("  Edit:", FG, True), (" Floating Points — Crush", FG)],
    [("  " + "─" * 56, DIM)],
    [("  [1] Notes        : ", FG), ("B2 'Last Bloom' is the standout · A1 long intro", FG)],
    [("  [2] Genre/Style  : ", FG), ("Electronic, Ambient", FG)],
    [("  " + "─" * 56, DIM)],
    [("  Pick a field (1-2), or Enter to go back: ", FG), ("_", BOLD_FG, True)],
])

# ---- Frame 4: notes append-first editor ----
render_frame("04_notes_editor.png", "discogs_niimbot — notes editor (append mode)", [
    None,
    [("  Edit: Floating Points — Crush", FG, True)],
    None,
    [("  Notes — ", DIM), ("[APPEND]", CYAN, True),
     ("  Enter: newline · Ctrl+S: save · Ctrl+R: replace mode · Ctrl+C: cancel", DIM)],
    [("  " + "─" * 70, DIM)],
    [("  Current notes:", DIM)],
    [("  │ B2 'Last Bloom' is the standout track", DIM)],
    [("  │ A1 has a long ambient intro", DIM)],
    [("  " + "─" * 70, DIM)],
    [("  Add to notes:", DIM)],
    [("  > Listened on the Linn — pressing is dead quiet_", BOLD_FG, True)],
    [("  " + "─" * 70, DIM)],
])

# ---- Frame 5: genre autocomplete ----
render_frame("05_genre_autocomplete.png", "discogs_niimbot — genre autocomplete", [
    None,
    [("  Edit: Floating Points — Crush", FG, True)],
    None,
    [("  Genre/Style — Tab: complete · 1-6: pick · Enter: save · Ctrl+C: cancel", DIM)],
    [("  " + "─" * 70, DIM)],
    [("  > Electronic, amb", FG), ("_", BOLD_FG, True)],
    [("    [1] ", DIM), ("amb", FG, True), ("ient", FG)],
    [("    [2] ", DIM), ("amb", FG, True), ("ient Techno", FG)],
    [("    [3] ", DIM), ("amb", FG, True), ("ient Dub", FG)],
    [("    [4] ", DIM), ("amb", FG, True), ("ient House", FG)],
    None,
    [("  ", FG), ("(suggestions drawn from genres already in your collection)", DIM)],
])

# ---- Frame 6: saved confirmation ----
render_frame("06_saved.png", "discogs_niimbot — saved", [
    None,
    [("  Edit:", FG, True), (" Floating Points — Crush", FG)],
    [("  " + "─" * 56, DIM)],
    [("  [1] Notes        : ", FG), ("B2 'Last Bloom' is the standout · A1 long…", FG)],
    [("  [2] Genre/Style  : ", FG), ("Electronic, Ambient, Ambient House", FG)],
    [("  " + "─" * 56, DIM)],
    [("  Saving to Discogs… ", FG), ("✓ saved", GREEN, True)],
    [("  ", FG), ("(date_added preserved · cache patched in place)", DIM)],
])

print("\nAll frames rendered to docs/screenshots/")
