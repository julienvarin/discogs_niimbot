#!/usr/bin/env python3
"""
Niimbot label PNG generator for Discogs records.
Optimized for B1 printer (384px max width) with 50x30mm labels.
Uses fixed text blocks to prevent overlap.
"""

from PIL import Image, ImageDraw, ImageFont
import os

# === CONFIGURATION ===

# B1 printer: max 384px width at 203 DPI
# Label: 50mm x 30mm
# At 203 DPI: 50mm = 400px, 30mm = 240px
# Scale to fit B1: 384px width, proportional height = 230px
LABEL_WIDTH = 384
LABEL_HEIGHT = 230

# High quality output (2x for crisp printing, will be 768x460)
SCALE = 2
OUTPUT_WIDTH = LABEL_WIDTH * SCALE
OUTPUT_HEIGHT = LABEL_HEIGHT * SCALE

# Colors - Black for maximum print visibility
BG_COLOR = (255, 255, 255)
TEXT_BLACK = (0, 0, 0)  # All text black for best print contrast

# Margins (scaled)
MARGIN = 12 * SCALE

# === GRID LAYOUT (all values in 1x coords, scaled by SCALE) ===
# Label split into 3 equal horizontal rows.
# Usable area: 384-24=360 wide, 230-24=206 tall.
_M = 12        # margin
_W = 360       # usable width
_ROW = 68      # row height (206 / 3 ≈ 68)
_R1 = _M               # row 1 top: 12
_R2 = _M + _ROW        # row 2 top: 80
_R3 = _M + 2 * _ROW    # row 3 top: 148
# Left column wide enough so year (36b), country (30b), collection_style (36b)
# never shrink. Right column (artist-title, label) auto-shrinks to fit.
_SPLIT = 235   # vertical split x for left/right columns
_LEFT_W = _SPLIT - _M       # 223px — fits country/collection_style at full size
_RIGHT_W = _M + _W - _SPLIT # 137px — artist-title/label auto-shrink here

BLOCKS = {
    # === ROW 1 (top 1/3): Year+Country left, Artist-Album right ===
    'year': {
        'x': MARGIN,
        'y': _R1 * SCALE,
        'width': _LEFT_W * SCALE,
        'height': 34 * SCALE,
        'max_lines': 1,
    },
    'country': {
        'x': MARGIN,
        'y': (_R1 + 34) * SCALE,
        'width': _LEFT_W * SCALE,
        'height': 34 * SCALE,
        'max_lines': 1,
    },
    'artist_title': {
        'x': _SPLIT * SCALE,
        'y': _R1 * SCALE,
        'width': _RIGHT_W * SCALE,
        'height': _ROW * SCALE,
        'max_lines': 4,
    },
    # === ROW 2 (middle 1/3): Collection Notes full width ===
    'notes': {
        'x': MARGIN,
        'y': _R2 * SCALE,
        'width': _W * SCALE,
        'height': _ROW * SCALE,
        'max_lines': 4,
    },
    # === ROW 3 (bottom 1/3): top half split, bottom half full width ===
    'collection_style': {
        'x': MARGIN,
        'y': _R3 * SCALE,
        'width': _LEFT_W * SCALE,
        'height': 36 * SCALE,
        'max_lines': 1,
    },
    'label': {
        'x': _SPLIT * SCALE,
        'y': _R3 * SCALE,
        'width': _RIGHT_W * SCALE,
        'height': 36 * SCALE,
        'max_lines': 2,
    },
    'discogs_styles': {
        'x': MARGIN,
        'y': (_R3 + 42) * SCALE,
        'width': _W * SCALE,
        'height': 26 * SCALE,
        'max_lines': 1,
    },
}

# Font paths for Helvetica Black (macOS)
HELVETICA_BLACK_PATHS = [
    "/System/Library/Fonts/Helvetica.ttc",  # Index 3 is usually Black
    "/Library/Fonts/Helvetica Black.otf",
    "/Library/Fonts/HelveticaNeue.ttc",
]

HELVETICA_PATHS = [
    "/System/Library/Fonts/Helvetica.ttc",
    "/Library/Fonts/Helvetica.ttf",
]


def get_font(size, bold=False, black=False):
    """Get Helvetica font, preferring Black weight when specified."""
    size = int(size * SCALE)

    # Try Helvetica Black first if requested
    if black:
        for path in HELVETICA_BLACK_PATHS:
            if os.path.exists(path):
                try:
                    # For .ttc files, try different indices
                    if path.endswith('.ttc'):
                        for idx in [3, 2, 1, 0]:  # Black is often index 3
                            try:
                                font = ImageFont.truetype(path, size, index=idx)
                                return font
                            except:
                                continue
                    return ImageFont.truetype(path, size)
                except:
                    continue

    # Regular Helvetica
    for path in HELVETICA_PATHS:
        if os.path.exists(path):
            try:
                if path.endswith('.ttc'):
                    # Index 0 = Regular, 1 = Bold typically
                    idx = 1 if bold else 0
                    return ImageFont.truetype(path, size, index=idx)
                return ImageFont.truetype(path, size)
            except:
                continue

    # Fallback
    return ImageFont.load_default()


def wrap_text(text, font, max_width, max_lines, draw):
    """Wrap text to fit width and max lines. Returns (lines, all_fit)."""
    if not text:
        return [], True

    words = text.split()
    lines = []
    current_line = []

    for word in words:
        test_line = ' '.join(current_line + [word])
        bbox = draw.textbbox((0, 0), test_line, font=font)
        if bbox[2] - bbox[0] <= max_width:
            current_line.append(word)
        else:
            if current_line:
                lines.append(' '.join(current_line))
                if len(lines) >= max_lines:
                    # Still have words left — doesn't fit
                    remaining = [word] + words[words.index(word)+1:]
                    return lines, False
            current_line = [word]
            # Single word wider than block — still include it
            bbox = draw.textbbox((0, 0), word, font=font)
            if bbox[2] - bbox[0] > max_width:
                if len(lines) < max_lines:
                    lines.append(word)
                    current_line = []
                    if len(lines) >= max_lines:
                        return lines, False

    if current_line:
        if len(lines) < max_lines:
            lines.append(' '.join(current_line))
        else:
            return lines, False

    # Verify last line fits in width
    if lines:
        bbox = draw.textbbox((0, 0), lines[-1], font=font)
        if bbox[2] - bbox[0] > max_width:
            return lines, False

    return lines, True


def draw_text_in_block(draw, text, block, base_size, color, bold=False,
                       align='left', valign='top', min_size=10):
    """Draw text in a block, shrinking font to fit instead of truncating.

    Starts at base_size and reduces until all text fits within the block.
    """
    if not text:
        return

    text = str(text)
    max_lines = block.get('max_lines', 1)

    # Find largest font size where all text fits (width AND height)
    font = None
    lines = []
    for size in range(base_size, min_size - 1, -1):
        font = get_font(size, bold=bold)
        line_h = font.size + 4
        # Cap max_lines by what physically fits in the block height
        fits_in_height = max(1, block['height'] // line_h)
        effective_max = min(max_lines, fits_in_height)
        lines, fits = wrap_text(text, font, block['width'], effective_max, draw)
        if fits:
            break
    else:
        # At min size, just wrap as best we can
        font = get_font(min_size, bold=bold)
        line_h = font.size + 4
        fits_in_height = max(1, block['height'] // line_h)
        effective_max = min(max_lines, fits_in_height)
        lines, _ = wrap_text(text, font, block['width'], effective_max, draw)

    # Draw lines
    line_height = font.size + 4
    total_height = len(lines) * line_height

    if valign == 'top':
        y = block['y']
    elif valign == 'bottom':
        y = block['y'] + block['height'] - total_height
    else:  # center
        y = block['y'] + (block['height'] - total_height) // 2

    for line in lines:
        bbox = draw.textbbox((0, 0), line, font=font)
        text_width = bbox[2] - bbox[0]
        if align == 'right':
            x = block['x'] + block['width'] - text_width
        else:
            x = block['x']
        draw.text((x, y), line, font=font, fill=color)
        y += line_height


def generate_label(data, output_path="label.png", debug_blocks=False):
    """Generate a high-quality PNG label from release data."""

    # Create high-resolution image
    img = Image.new('RGB', (OUTPUT_WIDTH, OUTPUT_HEIGHT), BG_COLOR)
    draw = ImageDraw.Draw(img)

    # Debug: draw block boundaries
    if debug_blocks:
        for name, block in BLOCKS.items():
            draw.rectangle(
                [block['x'], block['y'],
                 block['x'] + block['width'], block['y'] + block['height']],
                outline=(200, 200, 255), width=1
            )

    # Extract and clean data
    def _str(val):
        if val is None or val == '':
            return ''
        s = str(val)
        return '' if s == 'nan' or s == 'N/A' else s

    year = _str(data.get('Year'))
    country = _str(data.get('Country'))
    notes = _str(data.get('Collection Note'))
    collection_style = _str(data.get('Collection Style'))
    styles = _str(data.get('Style(s)'))
    artist_title = _str(data.get('Artist - Title'))
    label = _str(data.get('Label(s)'))

    # Draw each element — font auto-shrinks to fit, never truncates
    # ROW 1: Year + Country (left), Artist-Album (right, fills block)
    draw_text_in_block(draw, year, BLOCKS['year'], 36, TEXT_BLACK, bold=True, valign='top')
    draw_text_in_block(draw, country, BLOCKS['country'], 30, TEXT_BLACK, bold=True, valign='top')
    draw_text_in_block(draw, artist_title, BLOCKS['artist_title'], 36, TEXT_BLACK, align='right', valign='top')
    # ROW 2: Notes (full width)
    draw_text_in_block(draw, notes, BLOCKS['notes'], 18, TEXT_BLACK, valign='center')
    # ROW 3: Collection Style (left) + Label (right), Discogs Styles (full width)
    draw_text_in_block(draw, collection_style, BLOCKS['collection_style'], 36, TEXT_BLACK, bold=True, valign='top')
    draw_text_in_block(draw, label, BLOCKS['label'], 18, TEXT_BLACK, align='right', valign='center')
    draw_text_in_block(draw, styles, BLOCKS['discogs_styles'], 20, TEXT_BLACK, valign='top')

    # Save high quality PNG
    img.save(output_path, 'PNG', optimize=False)
    print(f"Label saved: {output_path} ({OUTPUT_WIDTH}x{OUTPUT_HEIGHT}px)")
    return img


if __name__ == "__main__":
    # Quick test: generate a sample label
    test_data = {
        'Year': '2024',
        'Country': 'US',
        'Artist - Title': 'Test Artist - Test Album Title',
        'Label(s)': 'Test Label',
        'Collection Note': 'A1 deep groove\nB2 smooth jazz',
        'Collection Style': 'Electronic',
        'Style(s)': 'House, Deep House, Disco',
    }
    os.makedirs('labels', exist_ok=True)
    generate_label(test_data, 'labels/label_test.png')
    generate_label(test_data, 'labels/label_test_debug.png', debug_blocks=True)
    print("Done! Check labels/label_test.png")
