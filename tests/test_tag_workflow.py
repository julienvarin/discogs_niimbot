"""Tag workflow on the user's real field layout: Tagged / To list / Listed / Sold.

- printing a record with Notes + Genre filled in sets Tag → Tagged
- the collection view gets clickable Tag buttons (/api/tag)
- a dropdown Genre field can be edited from the view
`requests` is mocked; no token, network or printer needed.
"""

import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

import collection_view as cv  # noqa: E402
import print_labels_api as pla  # noqa: E402
import test_scanner_and_view as base  # noqa: E402
from test_scanner_and_view import Resp, TempFilesMixin  # noqa: E402

NOTES, GENRE, TAG = 3, 4, 5
TAG_OPTIONS = ["Tagged", "To list", "Listed", "Sold"]
REAL_FIELDS = {
    NOTES: {"name": "Notes", "type": "textarea", "options": []},
    GENRE: {"name": "Genre", "type": "dropdown", "options": ["House", "Techno", "Electro Synth Pop"]},
    TAG: {"name": "Tag", "type": "dropdown", "options": TAG_OPTIONS},
}


def rec(rid, notes="", genre="", tag=""):
    cf = {}
    if notes:
        cf[str(NOTES)] = notes
    if genre:
        cf[str(GENRE)] = genre
    if tag:
        cf[str(TAG)] = tag
    return {"release_id": rid, "instance_id": rid + 1000, "folder_id": 1, "artist": "A", "title": f"T{rid}",
            "label": "L", "year": 2000, "collection_fields": cf, "catnos": [], "styles": ["House"],
            "genres": ["Electronic"], "thumb": "", "formats": "", "date_added": ""}


class RealFieldsMixin(TempFilesMixin):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(pla, "_field_cache", dict(REAL_FIELDS))
        p.start()
        self.patches.append(p)


class PrintMarksTaggedTests(RealFieldsMixin, unittest.TestCase):
    def mark(self, r, status=204):
        with mock.patch.object(pla.requests, "post", return_value=Resp(status)) as post:
            ok, where = pla.mark_printed_on_discogs(r, "tok", "me", "2026-11-29")
        return ok, where, post

    def test_complete_record_becomes_tagged(self):
        r = rec(1, notes="A1 B2", genre="House")
        ok, where, post = self.mark(r)
        self.assertTrue(ok)
        self.assertEqual(post.call_count, 1)
        self.assertTrue(post.call_args[0][0].endswith(f"/fields/{TAG}"))
        self.assertEqual(post.call_args[1]["json"], {"value": "Tagged"})
        self.assertEqual(r["collection_fields"][str(TAG)], "Tagged")
        self.assertNotIn("[Label printed", r["collection_fields"][str(NOTES)])  # no notes marker any more
        self.assertIn("Tagged", where)

    def test_old_value_is_replaced_on_a_new_print(self):
        r = rec(1, notes="x", genre="House", tag="Done")
        self.mark(r)
        self.assertEqual(r["collection_fields"][str(TAG)], "Tagged")

    def test_later_states_are_not_moved_back(self):
        for state in ("Tagged", "To list", "Listed", "Sold"):
            r = rec(1, notes="x", genre="House", tag=state)
            ok, where, post = self.mark(r)
            self.assertTrue(ok)
            post.assert_not_called()
            self.assertEqual(r["collection_fields"][str(TAG)], state)

    def test_incomplete_record_is_left_alone(self):
        r = rec(1, notes="x")
        ok, where, post = self.mark(r)
        self.assertTrue(ok)          # counts as synced: nothing to retry
        post.assert_not_called()
        self.assertIn("Genre empty", where)
        self.assertNotIn(str(TAG), r["collection_fields"])

    def test_notes_marker_alone_is_not_notes(self):
        r = rec(1, notes="[Label printed 2026-01-01]", genre="House")
        _, where, post = self.mark(r)
        post.assert_not_called()
        self.assertIn("Notes empty", where)

    def test_failed_write_is_retried(self):
        r = rec(1, notes="x", genre="House")
        with mock.patch("sys.stdout"):
            ok, _, _ = self.mark(r, status=500)
        self.assertFalse(ok)
        self.assertNotIn(str(TAG), r["collection_fields"])

    def test_printed_state_from_tag(self):
        f = pla._field_cache
        self.assertEqual(pla.record_printed_date(rec(1, tag="Listed"), f), "yes")
        self.assertEqual(pla.record_printed_date(rec(1, tag="Tagged"), f), "yes")
        self.assertIsNone(pla.record_printed_date(rec(1, tag="Done"), f))  # old values don't count
        self.assertIsNone(pla.record_printed_date(rec(1), f))

    def test_kinds_and_search_tags(self):
        self.assertEqual(pla.sale_status_kind("Tagged"), "tagged")
        f = pla._field_cache
        tag = lambda v: pla.sale_status_tag(pla.record_sale_status(rec(1, tag=v), f))
        self.assertEqual(tag("Tagged"), "")   # shown as [printed] instead
        self.assertIn("[to list]", tag("To list"))
        self.assertIn("[sold]", tag("Sold"))

    def test_terminal_chips_highlight_current(self):
        line = pla.sale_status_chips(TAG_OPTIONS, "Listed")
        self.assertIn("\033[1;97;45m 3 Listed \033[0m", line)
        self.assertIn("\033[2m 1 Tagged \033[0m", line)


class ViewTagTests(RealFieldsMixin, unittest.TestCase):
    call = base.ServerTests.call

    def setUp(self):
        super().setUp()
        self.col = [rec(1, notes="n", genre="House", tag="Tagged"), rec(2, tag="Done"), rec(3)]
        self.queue = pla.PrintQueue()
        self.server = cv.CollectionViewServer(pla.ViewBackend(self.col, "tok", "me", self.queue))
        self.url = self.server.start()
        self.base = self.url.split("/?")[0]

    def tearDown(self):
        self.server.stop()
        super().tearDown()

    def test_state_has_tag_field_and_values(self):
        st = self.call("/api/state")
        self.assertEqual(st["tag_field"]["name"], "Tag")
        self.assertEqual(st["tag_field"]["options"], TAG_OPTIONS)
        self.assertEqual(st["tag_field"]["kinds"]["Listed"], "for_sale")
        by = {r["release_id"]: r for r in st["rows"]}
        self.assertEqual((by[1]["tag"], by[2]["tag"], by[3]["tag"]), ("Tagged", "Done", ""))
        self.assertEqual(by[1]["status"], "printed")
        self.assertEqual(st["genre_pool"], ["House", "Techno", "Electro Synth Pop"])  # dropdown options

    def test_click_tag_writes_to_discogs(self):
        with mock.patch.object(pla.requests, "post", return_value=Resp(204)) as post:
            res = self.call("/api/tag", {"key": "1:1001", "value": "Listed"})
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["row"]["tag"], "Listed")
        self.assertTrue(post.call_args[0][0].endswith(f"/releases/1/instances/1001/fields/{TAG}"))
        self.assertEqual(pla.load_cache()[0]["collection_fields"][str(TAG)], "Listed")

    def test_tag_value_not_in_options_is_refused(self):
        import urllib.error
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.call("/api/tag", {"key": "1:1001", "value": "Gone"})
        self.assertEqual(e.exception.code, 502)

    def test_dropdown_genre_edit(self):
        import urllib.error
        with mock.patch.object(pla.requests, "post", return_value=Resp(204)):
            res = self.call("/api/edit", {"key": "3:1003", "field": "style", "value": "Techno"})
        self.assertTrue(res["ok"], res)
        with self.assertRaises(urllib.error.HTTPError):
            self.call("/api/edit", {"key": "3:1003", "field": "style", "value": "Synth Pop"})

    def test_page_has_tag_buttons(self):
        import urllib.request
        html = urllib.request.urlopen(self.url).read().decode()
        self.assertIn("/api/tag", html)
        self.assertIn('class="chip"', html)


if __name__ == "__main__":
    unittest.main()
