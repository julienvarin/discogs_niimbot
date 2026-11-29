#!/usr/bin/env python3
"""Serve the collection view with a made-up collection — no Discogs token needed.

Writes go nowhere (requests.post is stubbed) and caches live in a temp dir.
Used to render docs/screenshots/07_collection_view*.png.

    python3 docs/demo_collection_view.py            # prints a URL, Ctrl+C to stop
"""
import os
import random
import sys
import tempfile
import time
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import print_labels_api as pla  # noqa: E402
import collection_view as cv  # noqa: E402

NOTES, STYLE, TAG = 3, 4, 5
TAG_OPTIONS = ["Tagged", "To list", "Listed", "Sold"]
ARTISTS = ["Aphex Twin", "Boards of Canada", "Basic Channel", "Alice Coltrane", "Pharoah Sanders", "Burial",
           "Sun Ra", "Moodymann", "Theo Parrish", "Kraftwerk", "Can", "Neu!", "Drexciya", "Autechre",
           "Lee Perry", "King Tubby", "Fela Kuti", "Tony Allen", "Laurel Halo", "Actress"]
LABELS = [("Warp", "WARP"), ("Basic Channel", "BC"), ("Impulse!", "AS"), ("Hyperdub", "HDB"),
          ("KDJ", "KDJ"), ("Kling Klang", "KK"), ("Island", "ILPS"), ("Ninja Tune", "ZEN")]
STYLES = [["Techno"], ["IDM", "Ambient"], ["Dub Techno"], ["Free Jazz", "Spiritual Jazz"], ["Deep House"],
          ["Krautrock"], ["Dub"], ["Afrobeat"], ["Electro"], ["Dubstep", "UK Garage"]]


def fake_collection(n=64, seed=7):
    rnd = random.Random(seed)
    out = []
    for i in range(n):
        label, prefix = rnd.choice(LABELS)
        styles = rnd.choice(STYLES)
        kind = rnd.random()
        cf = {}
        if kind > 0.25:
            cf[str(NOTES)] = rnd.choice(["A1 B2 ★", "B1 with the long intro", "A2 A3 — club copy", "Side B"])
        if kind > 0.55:
            cf[str(STYLE)] = styles[0]
        if kind > 0.85:
            cf[str(NOTES)] += "\n[Label printed 2026-11-02]"
        if kind > 0.55 and rnd.random() < 0.6:
            cf[str(TAG)] = rnd.choice(TAG_OPTIONS)
        out.append({
            "release_id": 1000 + i, "instance_id": 5000 + i, "folder_id": 1,
            "artist": rnd.choice(ARTISTS), "title": f"Record {i + 1}", "label": label,
            "year": rnd.randint(1968, 2024), "collection_fields": cf,
            "catnos": [f"{prefix} {rnd.randint(1, 300):03d}"], "genres": ["Electronic"],
            "styles": styles if i % 9 else None, "thumb": "", "formats": "Vinyl, LP",
            "date_added": f"2026-{(i % 11) + 1:02d}-01",
        })
    return out


def start(port=0):
    tmp = tempfile.mkdtemp()
    pla.CACHE_PATH = os.path.join(tmp, "cache.json")
    pla.RELEASE_CACHE_PATH = os.path.join(tmp, "release.json")
    pla.PRINT_LOG_PATH = os.path.join(tmp, "log.jsonl")
    pla._field_cache = {NOTES: {"name": "Notes", "type": "textarea", "options": []},
                        STYLE: {"name": "Collection Genre", "type": "textarea", "options": []},
                        TAG: {"name": "Tag", "type": "dropdown", "options": TAG_OPTIONS}}
    post = mock.patch.object(pla.requests, "post", return_value=mock.Mock(status_code=204, text=""))
    post.start()

    def fake_release(*a, **k):
        r = random.Random(a[0] if a else 0)
        return {"country": "UK", "styles": r.choice(STYLES), "genres": ["Electronic"],
                "barcodes": [], "catnos": [], "fetched_at": "2026-11-29"}

    backend = pla.ViewBackend(fake_collection(), "demo", "demo-user", pla.PrintQueue())
    backend.fetch_details = fake_release
    server = cv.CollectionViewServer(backend, port=port)
    return server, server.start()


if __name__ == "__main__":
    server, url = start(int(os.environ.get("PORT", "0")))
    print(url)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        server.stop()
