"""Tests for the catalog-number scanner and the collection view.

No Discogs token, network or printer needed: `requests` is mocked.
Run:  python3 -m unittest discover -s tests -v
"""

import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import collection_view as cv  # noqa: E402
import print_labels_api as pla  # noqa: E402


NOTES_FID, STYLE_FID, PRINTED_FID = 3, 4, 5
FIELDS = {
    NOTES_FID: {"name": "Notes", "type": "textarea", "options": []},
    STYLE_FID: {"name": "Collection Genre", "type": "textarea", "options": []},
}


class Resp:
    def __init__(self, status=200, data=None):
        self.status_code = status
        self._data = data or {}
        self.text = json.dumps(self._data)

    def json(self):
        return self._data


def rec(rid, iid, artist="Artist", title="Title", label="Label", catnos=(), notes="", style="",
        styles=None, genres=None, **extra):
    cf = {}
    if notes:
        cf[str(NOTES_FID)] = notes
    if style:
        cf[str(STYLE_FID)] = style
    r = {
        "release_id": rid, "instance_id": iid, "folder_id": 1, "artist": artist, "title": title,
        "label": label, "year": 1999, "collection_fields": cf, "catnos": list(catnos),
        "styles": styles, "genres": genres, "thumb": "", "formats": "Vinyl, LP", "date_added": "2026-01-01",
    }
    r.update(extra)
    return r


class TempFilesMixin:
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.patches = [
            mock.patch.object(pla, "CACHE_PATH", os.path.join(self.tmp, "cache.json")),
            mock.patch.object(pla, "RELEASE_CACHE_PATH", os.path.join(self.tmp, "release.json")),
            mock.patch.object(pla, "PRINT_LOG_PATH", os.path.join(self.tmp, "log.jsonl")),
            mock.patch.object(pla, "_release_cache", None),
            mock.patch.object(pla, "_field_cache", dict(FIELDS)),
            mock.patch.object(pla.time, "sleep", lambda s: None),
            # Never touch the real network; tests patch these where needed
            mock.patch.object(pla.requests, "get", side_effect=AssertionError("unexpected GET")),
            mock.patch.object(pla.requests, "post", side_effect=AssertionError("unexpected POST")),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)


# ---------------------------------------------------------------- normalisation

class NormalizeTests(unittest.TestCase):
    def test_catno_ignores_case_spaces_dashes_dots(self):
        self.assertEqual(pla.normalize_catno("WARP CD 123"), "warpcd123")
        self.assertEqual(pla.normalize_catno("warp-cd.123"), "warpcd123")
        self.assertEqual(pla.normalize_catno(" Wärp/CD_123 "), "warpcd123")

    def test_barcode_ignores_spaces_and_leading_zero(self):
        self.assertEqual(pla.normalize_barcode("0 724384 960650"), pla.normalize_barcode("724384960650"))

    def test_print_marker_roundtrip(self):
        body, marker = pla.split_print_marker("A1 great\r\nB2 ok\n[Label printed 2026-01-02]")
        self.assertEqual(body, "A1 great\nB2 ok")
        self.assertEqual(marker, "[Label printed 2026-01-02]")
        self.assertEqual(pla.join_print_marker(body + "\nnew", marker),
                         "A1 great\nB2 ok\nnew\n[Label printed 2026-01-02]")
        self.assertEqual(pla.split_print_marker("plain"), ("plain", ""))


# ---------------------------------------------------------------- collection fetch / backfill

def page(items, pages=1):
    return {"pagination": {"pages": pages, "items": len(items)}, "releases": items}


def api_item(rid, iid, catnos, styles=("Techno",), with_styles=True):
    info = {
        "id": rid, "title": f"T{rid}", "year": 2001,
        "artists": [{"name": "A (2)"}],
        "labels": [{"name": "Warp", "catno": c} for c in catnos],
        "genres": ["Electronic"], "thumb": "https://img/t.jpg",
        "formats": [{"name": "Vinyl", "descriptions": ["LP", "Album"]}],
    }
    if with_styles:
        info["styles"] = list(styles)
    return {"instance_id": iid, "folder_id": 1, "basic_information": info,
            "notes": [{"field_id": NOTES_FID, "value": "hi"}], "date_added": "2026-02-03T10:00:00-08:00"}


class CollectionFetchTests(TempFilesMixin, unittest.TestCase):
    def test_captures_catnos_styles_and_formats(self):
        items = [api_item(1, 11, ["WARP CD 123", "none", "WARP CD 123"]), api_item(2, 22, [], with_styles=False)]
        with mock.patch.object(pla.requests, "get", return_value=Resp(200, page(items))):
            col = pla.fetch_collection_pages("tok", "me", quiet=True)
        self.assertEqual(col[0]["catnos"], ["WARP CD 123"])
        self.assertEqual(col[0]["styles"], ["Techno"])
        self.assertEqual(col[0]["genres"], ["Electronic"])
        self.assertEqual(col[0]["formats"], "Vinyl, LP, Album")
        self.assertEqual(col[0]["collection_fields"], {str(NOTES_FID): "hi"})
        self.assertIsNone(col[1]["styles"])  # unknown, not "no styles"

    def test_old_cache_is_refetched_once_and_keeps_scanned_codes(self):
        old = [{"release_id": 1, "instance_id": 11, "artist": "A", "title": "T", "label": "L", "year": 1,
                "folder_id": 1, "collection_fields": {}, "scanned_codes": ["5021"]}]
        pla.save_cache(old)
        calls = []

        def fake_get(url, headers=None, params=None):
            calls.append(params)
            return Resp(200, page([api_item(1, 11, ["CAT1"])]))

        with mock.patch.object(pla.requests, "get", side_effect=fake_get), \
                mock.patch("sys.stdout", new_callable=io.StringIO):
            col = pla.load_collection("tok", "me")
        self.assertEqual(col[0]["catnos"], ["CAT1"])
        self.assertEqual(col[0]["scanned_codes"], ["5021"])
        self.assertEqual(pla.load_cache()[0]["catnos"], ["CAT1"])
        # Second run: cache is current → only the size check + page 1
        calls.clear()
        with mock.patch.object(pla.requests, "get", side_effect=fake_get), \
                mock.patch("sys.stdout", new_callable=io.StringIO):
            pla.load_collection("tok", "me")
        self.assertEqual([p.get("per_page") for p in calls], [1, 100])

    def test_failed_backfill_keeps_old_cache(self):
        old = [{"release_id": 1, "instance_id": 11, "artist": "A", "title": "T", "label": "L", "year": 1,
                "folder_id": 1, "collection_fields": {}}]
        pla.save_cache(old)
        with mock.patch.object(pla.requests, "get", return_value=Resp(404)), \
                mock.patch("sys.stdout", new_callable=io.StringIO):
            col = pla.load_collection("tok", "me")
        self.assertEqual(col, old)


# ---------------------------------------------------------------- scanner matching

class FindByCodeTests(TempFilesMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.col = [
            rec(101, 1, "Aphex Twin", "SAW", catnos=["WARP CD 123"]),
            rec(102, 2, "Boards", "MHTRTC", catnos=["WARPLP55"]),
            rec(103, 3, "Boards", "MHTRTC (copy)", catnos=["warp-lp-55"]),
            rec(104, 4, "Numeric", "Cat", catnos=["12345"]),
        ]

    def test_exact_catno_match_without_api_call(self):
        with mock.patch.object(pla.requests, "get") as g:
            hits = pla.find_records_by_code("warpcd123", self.col, {}, token="tok")
        g.assert_not_called()
        self.assertEqual([(r["release_id"], how) for r, how in hits], [(101, "catno")])

    def test_several_matches_are_all_returned(self):
        hits = pla.find_records_by_code("WARP LP 55", self.col, {}, token=None)
        self.assertEqual([r["release_id"] for r, _ in hits], [102, 103])

    def test_release_id_and_numeric_catno(self):
        hits = pla.find_records_by_code("104", self.col, {}, token=None)
        self.assertEqual(hits[0][1], "release id")
        hits = pla.find_records_by_code("12345", self.col, {}, token=None)
        self.assertEqual([(r["release_id"], how) for r, how in hits], [(104, "catno")])
        hits = pla.find_records_by_code("https://www.discogs.com/release/102-Boards-MHTRTC", self.col)
        self.assertEqual([r["release_id"] for r, _ in hits], [102])

    def test_barcode_from_release_cache_upc_vs_ean(self):
        cache = {"102": {"barcodes": ["7 24384 96065 0"]}}
        hits = pla.find_records_by_code("0724384960650", self.col, cache, token=None)
        self.assertEqual([(r["release_id"], how) for r, how in hits], [(102, "barcode")])

    def test_api_barcode_search_is_intersected_and_remembered(self):
        def fake_get(url, headers=None, params=None):
            self.assertTrue(url.endswith("/database/search"))
            self.assertEqual(params["barcode"], "5021392123456")
            return Resp(200, {"results": [{"id": 999}, {"id": 101}]})

        with mock.patch.object(pla.requests, "get", side_effect=fake_get):
            hits = pla.find_records_by_code("5021392123456", self.col, {}, token="tok")
        self.assertEqual([(r["release_id"], how) for r, how in hits], [(101, "barcode")])
        self.assertEqual(self.col[0]["scanned_codes"], ["5021392123456"])
        with mock.patch.object(pla.requests, "get") as g:  # second scan: offline
            hits = pla.find_records_by_code("5021392123456", self.col, {}, token="tok")
        g.assert_not_called()
        self.assertEqual(hits[0][0]["release_id"], 101)

    def test_similar_catno_last_resort(self):
        with mock.patch.object(pla.requests, "get", return_value=Resp(200, {"results": []})):
            hits = pla.find_records_by_code("WARPCD123X", self.col, {}, token="tok")
        self.assertEqual([(r["release_id"], how) for r, how in hits], [(101, "similar catno")])

    def test_no_match(self):
        self.assertEqual(pla.find_records_by_code("zzz", self.col, {}, token="tok"), [])  # no API call
        self.assertEqual(pla.find_records_by_code("   ", self.col, {}, token=None), [])


# ---------------------------------------------------------------- status

class StatusTests(unittest.TestCase):
    def ctx(self, printed=()):
        return cv.StatusContext(NOTES_FID, STYLE_FID, lambda r: "2026-01-01" if r["release_id"] in printed else None, {})

    def status(self, r, **kw):
        return cv.record_status(r, self.ctx(**kw))[0]

    def test_scale(self):
        self.assertEqual(self.status(rec(1, 1, styles=["A"])), "missing_both")
        self.assertEqual(self.status(rec(1, 1, notes="n", styles=["A", "B"])), "missing_style")
        self.assertEqual(self.status(rec(1, 1, notes="n", styles=None)), "missing_style")  # unknown
        self.assertEqual(self.status(rec(1, 1, notes="n", styles=None, genres=["Jazz"])), "missing_style")
        self.assertEqual(self.status(rec(1, 1, style="Techno")), "missing_notes")
        self.assertEqual(self.status(rec(1, 1, notes="n", styles=["Techno"])), "easy")
        self.assertEqual(self.status(rec(1, 1, notes="n", styles=[], genres=["Jazz"])), "easy")
        self.assertEqual(self.status(rec(1, 1, notes="n", style="Techno")), "ready")
        self.assertEqual(self.status(rec(1, 1, notes="n", style="Techno"), printed={1}), "printed")

    def test_marker_alone_is_not_notes(self):
        r = rec(1, 1, notes="[Label printed 2026-01-01]", style="X")
        self.assertEqual(self.status(r), "missing_notes")

    def test_release_cache_fills_unknown_styles(self):
        r = rec(7, 1, notes="n", styles=None)
        ctx = cv.StatusContext(NOTES_FID, STYLE_FID, lambda r: None, {"7": {"styles": ["Dub"], "genres": ["Reggae"]}})
        status, d = cv.record_status(r, ctx)
        self.assertEqual((status, d["suggestion"]), ("easy", "Dub"))

    def test_summary(self):
        rows = [cv.build_row(r, self.ctx()) for r in
                [rec(1, 1), rec(2, 2, notes="n", style="s"), rec(3, 3, notes="n", style="s")]]
        sm = cv.summarize(rows)
        self.assertEqual(sm["counts"]["ready"], 2)
        self.assertEqual(sm["tagged_pct"], 67)


# ---------------------------------------------------------------- web server

class ServerTests(TempFilesMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.col = [
            rec(101, 1, "Aphex Twin", "SAW", catnos=["WARP CD 123"], notes="n\n[Label printed 2026-01-01]",
                styles=["Ambient"]),
            rec(102, 2, "Boards", "MHTRTC", notes="tracks", styles=["IDM"]),
        ]
        self.queue = pla.PrintQueue()
        self.server = cv.CollectionViewServer(pla.ViewBackend(self.col, "tok", "me", self.queue))
        self.url = self.server.start()
        self.base = self.url.split("/?")[0]

    def tearDown(self):
        self.server.stop()
        super().tearDown()

    def call(self, path, body=None, token=True):
        req = urllib.request.Request(self.base + path, data=None if body is None else json.dumps(body).encode())
        if token:
            req.add_header("X-View-Token", self.server.token)
        if body is not None:
            req.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(req) as r:
            ct = r.headers.get("Content-Type", "")
            data = r.read().decode()
        return json.loads(data) if "json" in ct else data

    def test_requires_token(self):
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.call("/api/state", token=False)
        self.assertEqual(e.exception.code, 403)
        html = urllib.request.urlopen(self.url).read().decode()
        self.assertIn(self.server.token, html)
        self.assertNotIn("__VIEW_TOKEN__", html)

    def test_state_has_statuses_and_summary(self):
        st = self.call("/api/state")
        self.assertEqual(st["summary"]["total"], 2)
        by = {r["release_id"]: r for r in st["rows"]}
        self.assertEqual(by[101]["status"], "printed")     # notes marker counts as printed
        self.assertEqual(by[101]["notes"], "n")             # marker hidden from the editor
        self.assertEqual(by[102]["status"], "easy")
        self.assertEqual(by[102]["suggestion"], "IDM")

    def test_edit_style_writes_to_discogs(self):
        with mock.patch.object(pla.requests, "post", return_value=Resp(204)) as post:
            res = self.call("/api/edit", {"key": "102:2", "field": "style", "value": "IDM"})
        self.assertTrue(res["ok"])
        self.assertEqual(res["row"]["status"], "ready")
        url = post.call_args[0][0]
        self.assertTrue(url.endswith(f"/users/me/collection/folders/1/releases/102/instances/2/fields/{STYLE_FID}"))
        self.assertEqual(post.call_args[1]["json"], {"value": "IDM"})
        self.assertEqual(pla.load_cache()[1]["collection_fields"][str(STYLE_FID)], "IDM")

    def test_edit_notes_keeps_print_marker(self):
        with mock.patch.object(pla.requests, "post", return_value=Resp(200)) as post:
            res = self.call("/api/edit", {"key": "101:1", "field": "notes", "value": "A1 B2"})
        self.assertTrue(res["ok"])
        self.assertEqual(post.call_args[1]["json"], {"value": "A1 B2\n[Label printed 2026-01-01]"})
        self.assertEqual(res["row"]["notes"], "A1 B2")

    def test_empty_value_and_failed_write(self):
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.call("/api/edit", {"key": "102:2", "field": "style", "value": "  "})
        self.assertEqual(e.exception.code, 400)
        with mock.patch.object(pla.requests, "post", return_value=Resp(500)), \
                mock.patch("sys.stdout", new_callable=io.StringIO):
            with self.assertRaises(urllib.error.HTTPError) as e:
                self.call("/api/edit", {"key": "102:2", "field": "style", "value": "IDM"})
        self.assertEqual(e.exception.code, 502)

    def test_queue_is_shared_with_terminal(self):
        res = self.call("/api/queue", {"key": "102:2", "queued": True})
        self.assertTrue(res["row"]["queued"])
        self.assertEqual([r["release_id"] for r in self.queue.items()], [102])
        self.call("/api/queue", {"key": "102:2", "queued": False})
        self.assertEqual(len(self.queue), 0)

    def test_details_fetch_fills_release_cache(self):
        release = {"country": "UK", "genres": ["Electronic"], "styles": ["IDM"],
                   "identifiers": [{"type": "Barcode", "value": "5 021603 054621"}, {"type": "Matrix", "value": "x"}],
                   "labels": [{"catno": "WARP 1"}]}
        with mock.patch.object(pla.requests, "get", return_value=Resp(200, release)), \
                mock.patch.object(cv, "DETAILS_DELAY", 0):
            self.call("/api/details", {})
            self.server.thread.join(0.01)
            for _ in range(200):
                if not self.server.details["running"]:
                    break
                import time
                time.sleep(0.01)
        self.assertEqual(self.server.details["done"], 2)
        with open(pla.RELEASE_CACHE_PATH) as f:
            cache = json.load(f)
        self.assertEqual(cache["101"]["barcodes"], ["5 021603 054621"])
        self.assertEqual(cache["101"]["country"], "UK")
        st = self.call("/api/state")
        self.assertEqual(st["missing_details"], 0)


# ---------------------------------------------------------------- terminal prompt

class PromptTests(TempFilesMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.col = [
            rec(101, 1, "Warp Artist", "Album", "Warp", catnos=["WARP CD 123"]),
            rec(102, 2, "Warp Other", "Second", "Warp", catnos=["WARP 7"]),
        ]

    def run_prompt(self, keys, gap, **kw):
        keys = iter(keys)
        clock = iter(i * gap for i in range(1, 10_000))
        queue = pla.PrintQueue()
        with mock.patch.object(pla, "_getch", lambda: next(keys)), \
                mock.patch.object(pla.time, "monotonic", lambda: next(clock)), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            result = pla.get_release_ids(self.col, "tok", "me", queue=queue, **kw)
        return result, out.getvalue()

    def test_scanner_burst_opens_edit_panel(self):
        with mock.patch.object(pla, "edit_record_fields", return_value="queue") as edit:
            result, _ = self.run_prompt(list("WARP CD 123") + ["\r", "\r"], gap=0.005)
        edit.assert_called_once()
        self.assertEqual(edit.call_args[0][0]["release_id"], 101)
        self.assertTrue(edit.call_args[1]["allow_queue"])
        self.assertEqual([r["release_id"] for r in result], [101])

    def test_human_digit_still_picks_result(self):
        with mock.patch.object(pla, "edit_record_fields") as edit:
            result, _ = self.run_prompt(list("warp") + ["1", "\r"], gap=0.5)
        edit.assert_not_called()
        self.assertEqual([r["release_id"] for r in result], [102])

    def test_scan_mode_select_action(self):
        keys = ["\x02"] + list("warp7") + ["\r", "\r"]
        with mock.patch.object(pla, "edit_record_fields") as edit:
            result, out = self.run_prompt(keys, gap=0.5, scan_action="select")
        edit.assert_not_called()
        self.assertEqual([r["release_id"] for r in result], [102])
        self.assertIn("scan → select", out)

    def test_ambiguous_scan_shows_pick_list(self):
        self.col.append(rec(103, 3, "Dup", "Copy", catnos=["warp-cd-123"]))
        keys = ["\x02"] + list("WARPCD123") + ["\r", "1", "\r"]
        with mock.patch.object(pla, "edit_record_fields", return_value="queue") as edit:
            result, out = self.run_prompt(keys, gap=0.5)
        self.assertIn("2 records match", out)
        self.assertEqual(edit.call_args[0][0]["release_id"], 103)
        self.assertEqual([r["release_id"] for r in result], [103])

    def test_typed_release_id_still_selects(self):
        with mock.patch.object(pla, "edit_record_fields") as edit:
            result, _ = self.run_prompt(list("101") + ["\r", "\r"], gap=0.5)
        edit.assert_not_called()
        self.assertEqual([r["release_id"] for r in result], [101])

    def test_unknown_code_message(self):
        keys = list("XYZ999") + ["\r"] + list("101") + ["\r", "\r"]
        with mock.patch.object(pla.requests, "get", return_value=Resp(200, {"results": []})):
            result, out = self.run_prompt(keys, gap=0.5)
        self.assertIn("No release ID, catalog number or barcode 'XYZ999'", out)
        self.assertEqual([r["release_id"] for r in result], [101])


class AppModeTests(TempFilesMixin, unittest.TestCase):
    """--app: scan + print from the page (Discogs and printer mocked)."""

    def setUp(self):
        super().setUp()
        self.col = [rec(101, 1, "Aphex Twin", "SAW", catnos=["WARP CD 123"], notes="n", style="Ambient")]
        self.queue = pla.PrintQueue()
        self.backend = pla.ViewBackend(self.col, "tok", "me", self.queue, app_mode=True,
                                       labels_dir=os.path.join(self.tmp, "labels"))
        self.server = cv.CollectionViewServer(self.backend)
        self.base = self.server.start().split("/?")[0]

    def tearDown(self):
        self.server.stop()
        super().tearDown()

    def post(self, path, body):
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode(),
                                     headers={"X-View-Token": self.server.token, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            return json.loads(e.read())

    def test_scan_endpoint(self):
        res = self.post("/api/scan", {"code": "warp-cd-123"})
        self.assertEqual(res["matches"], [{"key": "101:1", "how": "catno"}])

    def test_prepare_then_print(self):
        self.assertFalse(self.post("/api/print", {"action": "prepare"})["ok"])  # nothing queued
        self.queue.add(self.col[0])
        self.assertTrue(self.post("/api/print", {"action": "prepare"})["ok"])
        self.assertEqual(self.post("/api/print", {"action": "prepare"})["error"], "A print job is already running.")

        def fake_generate(data, path):
            from PIL import Image
            Image.new("RGB", (768, 460), "white").save(path)

        with mock.patch.object(pla, "build_label_data", return_value={"Artist - Title": "Aphex Twin - SAW"}), \
                mock.patch.object(pla, "generate_label", side_effect=fake_generate):
            self.backend.run_job(self.backend.jobs.get_nowait())
        st = self.backend.print_state()
        self.assertEqual(st["stage"], "ready")
        self.assertNotIn("path", st["labels"][0])  # local paths aren't sent to the page
        img = urllib.request.urlopen(f"{self.base}{st['labels'][0]['image']}?t={self.server.token}").read()
        self.assertTrue(img.startswith(b"\x89PNG"))

        async def fake_print_all(files, on_progress=None):
            return list(files)

        self.assertTrue(self.post("/api/print", {"action": "print", "indices": [0]})["ok"])
        with mock.patch.object(pla, "_print_all", fake_print_all), \
                mock.patch.object(pla.requests, "post", return_value=Resp(204)), \
                mock.patch("sys.stdout", new_callable=io.StringIO):
            self.backend.run_job(self.backend.jobs.get_nowait())
        st = self.backend.print_state()
        self.assertEqual((st["stage"], st["labels"][0]["printed"]), ("done", True))
        self.assertEqual(len(self.queue), 0)
        self.assertEqual([e["release_id"] for e in pla.load_print_log()], [101])

    def test_print_refused_outside_app_mode(self):
        self.backend.app_mode = False
        self.assertIn("--app", self.post("/api/print", {"action": "prepare"})["error"])

    def test_quit(self):
        self.post("/api/quit", {})
        self.assertTrue(self.backend.quit_event.is_set())


class EditPanelTests(TempFilesMixin, unittest.TestCase):
    def run_panel(self, r, keys, **kw):
        keys = iter(keys)
        with mock.patch.object(pla, "_getch", lambda: next(keys)), \
                mock.patch.object(pla.requests, "post", return_value=Resp(204)) as post, \
                mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            res = pla.edit_record_fields(r, "tok", "me", [r], **kw)
        return res, post, out.getvalue()

    def test_one_click_style(self):
        r = rec(1, 1, notes="n", styles=["Techno"])
        res, post, out = self.run_panel(r, ["s", "\r"])
        self.assertIn("only Discogs style", out)
        self.assertEqual(post.call_args[1]["json"], {"value": "Techno"})
        self.assertEqual(r["collection_fields"][str(STYLE_FID)], "Techno")
        self.assertIsNone(res)

    def test_append_notes_keeps_marker_last(self):
        r = rec(1, 1, notes="old\n[Label printed 2026-01-01]", style="X")
        res, post, _ = self.run_panel(r, ["1"] + list("new") + ["\x13", "\r"])
        self.assertEqual(post.call_args[1]["json"], {"value": "old\nnew\n[Label printed 2026-01-01]"})

    def test_queue_option_only_when_allowed(self):
        r = rec(1, 1)
        res, post, out = self.run_panel(r, ["p", "\r"])
        self.assertIsNone(res)
        self.assertNotIn("Queue for printing", out)
        res, post, out = self.run_panel(r, ["p"], allow_queue=True, note="matched by catno")
        self.assertEqual(res, "queue")
        self.assertIn("matched by catno", out)
        post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
