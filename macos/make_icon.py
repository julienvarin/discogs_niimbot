#!/usr/bin/env python3
"""Draw the app icon (macos/icon.png, 1024x1024): a record with a printed label tag.

Pure PIL, so it runs anywhere; build_app.sh turns the PNG into AppIcon.icns.
"""
import math
import os

from PIL import Image, ImageDraw, ImageFilter

S = 4                      # supersampling factor
N = 1024 * S
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "icon.png")

# The collection view's status scale (oklch L .63 C .16, hue 25 → 145), as sRGB
SCALE = [(214, 86, 79), (212, 108, 40), (175, 136, 0), (139, 153, 0), (71, 163, 74)]


def px(v):
    return int(v * S)


def main():
    img = Image.new("RGBA", (N, N), (0, 0, 0, 0))

    # Rounded-square plate (macOS grid: 824 px body inside a 1024 canvas)
    m = px(100)
    plate = Image.new("RGBA", (N, N), (0, 0, 0, 0))
    pd = ImageDraw.Draw(plate)
    pd.rounded_rectangle((m, m, N - m, N - m), radius=px(185), fill=(246, 244, 239, 255))
    # soft shadow under the plate
    shadow = Image.new("RGBA", (N, N), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle((m, m + px(12), N - m, N - m + px(12)), radius=px(185),
                                             fill=(0, 0, 0, 90))
    img.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(px(18))))
    img.alpha_composite(plate)

    d = ImageDraw.Draw(img)

    # Record, slightly up-left of centre
    cx, cy, r = px(470), px(455), px(300)
    d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(24, 24, 27, 255))
    for i in range(14):  # grooves
        rr = r - px(22) - i * px(13)
        d.ellipse((cx - rr, cy - rr, cx + rr, cy + rr), outline=(44, 44, 49, 255), width=px(2))
    # sheen
    sheen = Image.new("RGBA", (N, N), (0, 0, 0, 0))
    sd = ImageDraw.Draw(sheen)
    sd.pieslice((cx - r, cy - r, cx + r, cy + r), 200, 245, fill=(255, 255, 255, 34))
    sd.pieslice((cx - r, cy - r, cx + r, cy + r), 20, 65, fill=(255, 255, 255, 22))
    img.alpha_composite(sheen.filter(ImageFilter.GaussianBlur(px(30))))
    d = ImageDraw.Draw(img)

    # Centre label: the status scale as rings, red outside → green inside
    lr = px(112)
    for i, c in enumerate(SCALE):
        rr = lr - i * px(19)
        d.ellipse((cx - rr, cy - rr, cx + rr, cy + rr), fill=c + (255,))
    hole = px(13)
    d.ellipse((cx - hole, cy - hole, cx + hole, cy + hole), fill=(246, 244, 239, 255))

    # Printed label tag, tilted, overlapping the bottom-right of the record
    tw, th = px(350), px(210)  # 50x30 mm proportions
    tag = Image.new("RGBA", (tw + px(60), th + px(60)), (0, 0, 0, 0))
    td = ImageDraw.Draw(tag)
    o = px(30)
    td.rounded_rectangle((o, o + px(8), o + tw, o + th + px(8)), radius=px(22), fill=(0, 0, 0, 70))
    tag = tag.filter(ImageFilter.GaussianBlur(px(10)))
    td = ImageDraw.Draw(tag)
    td.rounded_rectangle((o, o, o + tw, o + th), radius=px(22), fill=(255, 255, 255, 255),
                         outline=(222, 219, 212, 255), width=px(3))
    # "text" lines like the 3-row label layout
    ink = (29, 29, 31, 255)
    pad = px(30)
    td.rounded_rectangle((o + pad, o + px(34), o + px(110), o + px(62)), radius=px(8), fill=ink)
    td.rounded_rectangle((o + px(135), o + px(34), o + tw - pad, o + px(62)), radius=px(8), fill=ink)
    for k, w in enumerate((0.86, 0.64)):
        y = o + px(92) + k * px(36)
        td.rounded_rectangle((o + pad, y, o + pad + int((tw - 2 * pad) * w), y + px(18)), radius=px(7),
                             fill=(120, 120, 126, 255))
    td.rounded_rectangle((o + pad, o + px(172), o + px(170), o + px(196)), radius=px(8), fill=SCALE[-1] + (255,))
    td.rounded_rectangle((o + px(190), o + px(172), o + tw - pad, o + px(196)), radius=px(8),
                         fill=(120, 120, 126, 255))
    tag = tag.rotate(-12, resample=Image.BICUBIC, expand=True)
    img.alpha_composite(tag, (px(452), px(548)))

    img = img.resize((1024, 1024), Image.LANCZOS)
    img.save(OUT)
    print(OUT)


if __name__ == "__main__":
    main()
