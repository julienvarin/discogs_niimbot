"""Tests for the sale-status feature, with `requests` mocked (no token needed).

Run:  python3 -m unittest discover -s tests
"""

import io
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import print_labels_api as app  # noqa: E402


DROPDOWN_FIELDS = {
    "fields": [
        {"id": 1, "name": "Media Condition", "type": "dropdown",
         "options": ["Mint (M)", "Near Mint (NM or M-)", "Very Good Plus (VG+)"]},
        {"id": 3, "name": "Notes", "type": "textarea"},
        {"id": 4, "name": "Sale price", "type": "textarea"},
        {"id": 5, "name": "For sale", "type": "dropdown", "options": ["Keep", "For sale", "Sold"]},
    ]
}
TEXT_FIELDS = {"fields": [{"id": 3, "name": "Notes", "type": "textarea"},
                          {"id": 7, "name": "Selling", "type": "textarea"}]}
NO_SALE_FIELDS = {"fields": [{"id": 3, "name": "Notes", "type": "textarea"}]}


def _resp(status=200, payload=None):
    r = mock.Mock()
    r.status_code = status
    r.json.return_value = payload or {}
    r.text = ""
    r.headers = {}
    return r


def _record(fields=None):
    return {"release_id": 111, "instance_id": 222, "folder_id": 1,
            "artist": "Artist (2)", "title": "Title", "label": "Lbl",
            "collection_fields": dict(fields or {})}


def _fields(payload):
    """Parse a fields payload the same way get_field_definitions does."""
    app._field_cache = None
    with mock.patch.object(app.requests, "get", return_value=_resp(200, payload)):
        return app.get_field_definitions("tok", "me")


class DetectionTests(unittest.TestCase):
    def test_prefers_dropdown_and_skips_price_field(self):
        self.assertEqual(app.find_sale_field_id(_fields(DROPDOWN_FIELDS)), 5)

    def test_textarea_fallback(self):
        f = _fields(TEXT_FIELDS)
        self.assertEqual(app.find_sale_field_id(f), 7)
        self.assertEqual(app.sale_status_options(f[7]), ["For sale", "Sold", "Keep"])

    def test_no_field(self):
        f = _fields(NO_SALE_FIELDS)
        self.assertIsNone(app.find_sale_field_id(f))
        self.assertIsNone(app.record_sale_status(_record({"3": "x"}), f))

    def test_price_only_field_is_not_a_sale_field(self):
        f = _fields({"fields": [{"id": 4, "name": "Sale price", "type": "textarea"}]})
        self.assertIsNone(app.find_sale_field_id(f))

    def test_dropdown_uses_real_options_only(self):
        f = _fields(DROPDOWN_FIELDS)
        self.assertEqual(app.sale_status_options(f[5]), ["Keep", "For sale", "Sold"])


class StatusTests(unittest.TestCase):
    def test_kinds(self):
        k = app.sale_status_kind
        self.assertEqual(k("For sale"), "for_sale")
        self.assertEqual(k("Selling"), "for_sale")
        self.assertEqual(k("Sold"), "sold")
        self.assertEqual(k("Keep"), "keep")
        self.assertEqual(k("Not for sale"), "keep")
        self.assertEqual(k("NFS"), "keep")
        self.assertEqual(k("Maybe"), "other")
        self.assertIsNone(k(""))

    def test_record_sale_status_and_tag(self):
        f = _fields(DROPDOWN_FIELDS)
        st = app.record_sale_status(_record({"5": "For sale"}), f)
        self.assertEqual(st["kind"], "for_sale")
        self.assertEqual(st["field_name"], "For sale")
        self.assertIn("[for sale]", app.sale_status_tag(st))
        self.assertIn("[sold]", app.sale_status_tag(app.record_sale_status(_record({"5": "Sold"}), f)))
        self.assertEqual(app.sale_status_tag(app.record_sale_status(_record({"5": "Keep"}), f)), "")
        self.assertIsNone(app.record_sale_status(_record(), f))

    def test_cycle(self):
        opts = ["Keep", "For sale", "Sold"]
        self.assertEqual(app.next_sale_status("", opts), "Keep")
        self.assertEqual(app.next_sale_status("keep", opts), "For sale")
        self.assertEqual(app.next_sale_status("Sold", opts), "Keep")
        self.assertIsNone(app.next_sale_status("x", []))


class WriteTests(unittest.TestCase):
    def setUp(self):
        self.save = mock.patch.object(app, "save_cache").start()
        self.addCleanup(mock.patch.stopall)

    def test_set_sale_status_posts_and_patches_cache(self):
        _fields(DROPDOWN_FIELDS)
        rec = _record()
        with mock.patch.object(app.requests, "post", return_value=_resp(204)) as post:
            ok, msg = app.set_sale_status(rec, "tok", "me", [rec], "Sold")
        self.assertTrue(ok, msg)
        url = post.call_args.args[0]
        self.assertTrue(url.endswith("/users/me/collection/folders/1/releases/111/instances/222/fields/5"))
        self.assertEqual(post.call_args.kwargs["json"], {"value": "Sold"})
        self.assertEqual(rec["collection_fields"]["5"], "Sold")
        self.save.assert_called_once()

    def test_rejects_value_not_in_dropdown(self):
        _fields(DROPDOWN_FIELDS)
        rec = _record()
        with mock.patch.object(app.requests, "post") as post:
            ok, _ = app.set_sale_status(rec, "tok", "me", [rec], "Listed")
        self.assertFalse(ok)
        post.assert_not_called()

    def test_failed_write_leaves_cache_alone(self):
        _fields(DROPDOWN_FIELDS)
        rec = _record({"5": "Keep"})
        with mock.patch.object(app.requests, "post", return_value=_resp(403)), \
                mock.patch("sys.stdout", new=io.StringIO()):
            ok, _ = app.set_sale_status(rec, "tok", "me", [rec], "Sold")
        self.assertFalse(ok)
        self.assertEqual(rec["collection_fields"]["5"], "Keep")


class UiTests(unittest.TestCase):
    def setUp(self):
        mock.patch.object(app, "save_cache").start()
        self.addCleanup(mock.patch.stopall)

    def _keys(self, *keys):
        return mock.patch.object(app, "_getch", side_effect=list(keys))

    def test_picker_digit_space_cancel(self):
        opts = ["Keep", "For sale", "Sold"]
        with mock.patch("sys.stdout", new=io.StringIO()):
            with self._keys("x", "3"):
                self.assertEqual(app._pick_option("For sale", opts, "Keep"), "Sold")
            with self._keys(" "):
                self.assertEqual(app._pick_option("For sale", opts, "Keep"), "For sale")
            with self._keys("\r"):
                self.assertIsNone(app._pick_option("For sale", opts, "Keep"))
            with self._keys("9", "\x03"):  # out of range digit ignored
                self.assertIsNone(app._pick_option("For sale", opts))

    def test_prompt_sale_status_quick_path(self):
        _fields(DROPDOWN_FIELDS)
        rec = _record({"5": "Keep"})
        with self._keys("2"), mock.patch("sys.stdout", new=io.StringIO()), \
                mock.patch.object(app.requests, "post", return_value=_resp(200)) as post:
            msg = app.prompt_sale_status(rec, "tok", "me", [rec])
        self.assertIn("For sale", msg)
        self.assertEqual(post.call_args.kwargs["json"], {"value": "For sale"})
        self.assertEqual(rec["collection_fields"]["5"], "For sale")

    def test_prompt_without_field_shows_setup_help_and_refetches(self):
        _fields(NO_SALE_FIELDS)
        rec = _record()
        with mock.patch.object(app.requests, "get", return_value=_resp(200, NO_SALE_FIELDS)) as get, \
                mock.patch.object(app.requests, "post") as post:
            msg = app.prompt_sale_status(rec, "tok", "me", [rec])
        self.assertIn("Custom fields", msg)
        self.assertIn("Dropdown", msg)
        get.assert_called_once()  # field list re-read in case it was just created
        post.assert_not_called()

    def test_prompt_picks_up_newly_created_field(self):
        _fields(NO_SALE_FIELDS)
        rec = _record()
        with mock.patch.object(app.requests, "get", return_value=_resp(200, DROPDOWN_FIELDS)), \
                mock.patch.object(app.requests, "post", return_value=_resp(204)), \
                self._keys("3"), mock.patch("sys.stdout", new=io.StringIO()):
            msg = app.prompt_sale_status(rec, "tok", "me", [rec])
        self.assertIn("Sold", msg)
        self.assertEqual(rec["collection_fields"]["5"], "Sold")

    def test_edit_panel_dropdown_picker(self):
        """Ctrl+E panel: sale field is item 2 (Notes=1, no genre), Media Condition 3."""
        _fields(DROPDOWN_FIELDS)
        rec = _record({"3": "nice", "5": "Keep"})
        out = io.StringIO()
        keys = ["2", "3",        # sale field → "Sold"
                "3", "2",        # Media Condition → "Near Mint (NM or M-)"
                "\r"]            # back
        with self._keys(*keys), mock.patch("sys.stdout", new=out), \
                mock.patch.object(app.requests, "post", return_value=_resp(204)) as post:
            app.edit_record_fields(rec, "tok", "me", [rec])
        self.assertEqual(rec["collection_fields"]["5"], "Sold")
        self.assertEqual(rec["collection_fields"]["1"], "Near Mint (NM or M-)")
        self.assertEqual([c.kwargs["json"]["value"] for c in post.call_args_list],
                         ["Sold", "Near Mint (NM or M-)"])
        self.assertNotIn("free-text edit not supported", out.getvalue())

    def test_edit_panel_hint_when_no_sale_field(self):
        _fields(NO_SALE_FIELDS)
        rec = _record({"3": "nice"})
        out = io.StringIO()
        with self._keys("\r"), mock.patch("sys.stdout", new=out):
            app.edit_record_fields(rec, "tok", "me", [rec])
        self.assertIn("no 'For sale' field", out.getvalue())

    def test_search_ctrl_f_then_digit(self):
        _fields(DROPDOWN_FIELDS)
        rec = _record({"5": "Keep"})
        rec2 = dict(_record(), release_id=333, instance_id=444, artist="Other", title="Thing")
        coll = [rec, rec2]
        keys = list("artist") + ["\x06", "0", "2"]  # search, Ctrl+F, result 0, option 2 (For sale)
        keys += ["\x15"] + list("title") + ["0", "\r"]  # select it, finish
        out = io.StringIO()
        with self._keys(*keys), mock.patch("sys.stdout", new=out), \
                mock.patch.object(app, "printed_dates_by_release", return_value={}), \
                mock.patch.object(app, "SCAN_BURST_SECONDS", -1), \
                mock.patch.object(app.requests, "post", return_value=_resp(204)):
            selected = app.get_release_ids(coll, "tok", "me", queue=app.PrintQueue())
        self.assertEqual(rec["collection_fields"]["5"], "For sale")
        self.assertEqual(selected, [rec])
        self.assertIn("[for sale]", out.getvalue())


# Shape of the real collection (user's fields as returned by the API)
REAL_FIELDS = {"fields": [
    {"id": 1, "name": "Media Condition", "type": "dropdown", "options": ["Mint (M)", "Near Mint (NM or M-)"]},
    {"id": 3, "name": "Notes", "type": "textarea"},
    {"id": 4, "name": "Genre", "type": "dropdown",
     "options": [f"G{i}" for i in range(1, 22)]},  # 21 options → 3 pages
    {"id": 5, "name": "Tag", "type": "dropdown", "options": ["Tagged", "To list", "Listed", "Sold"]},
    {"id": 6, "name": "Rating", "type": "dropdown", "options": ["-1", "0", "1", "2", "3", "4", "5"]},
]}


class RealShapeTests(unittest.TestCase):
    def setUp(self):
        mock.patch.object(app, "save_cache").start()
        self.addCleanup(mock.patch.stopall)

    def test_tag_field_detected_from_options(self):
        f = _fields(REAL_FIELDS)
        self.assertEqual(app.find_sale_field_id(f), 5)

    def test_dropdown_without_sale_options_not_detected(self):
        f = _fields({"fields": [REAL_FIELDS["fields"][1], REAL_FIELDS["fields"][4]]})
        self.assertIsNone(app.find_sale_field_id(f))

    def test_tags_for_real_values(self):
        f = _fields(REAL_FIELDS)
        tag = lambda v: app.sale_status_tag(app.record_sale_status(_record({"5": v}), f))
        self.assertIn("[to list]", tag("To list"))
        self.assertIn("[listed]", tag("Listed"))
        self.assertIn("[sold]", tag("Sold"))
        for v in ("Tagged", "Done", "Y", "To do"):  # labelling states / old options
            self.assertEqual(tag(v), "", v)
        self.assertEqual(app.record_sale_status(_record({"5": "Done"}), f)["kind"], "other")

    def test_picker_pages_through_21_options(self):
        opts = [f"G{i}" for i in range(1, 22)]
        with mock.patch("sys.stdout", new=io.StringIO()):
            with mock.patch.object(app, "_getch", side_effect=["n", "n", "3"]):
                self.assertEqual(app._pick_option("Genre", opts), "G21")
            with mock.patch.object(app, "_getch", side_effect=["p", "1"]):  # wraps to last page
                self.assertEqual(app._pick_option("Genre", opts), "G19")
            with mock.patch.object(app, "_getch", side_effect=["\x1b[C", "2"]):
                self.assertEqual(app._pick_option("Genre", opts), "G11")
            # opens on the page of the current value
            with mock.patch.object(app, "_getch", side_effect=["1"]):
                self.assertEqual(app._pick_option("Genre", opts, "G12"), "G10")

    def test_picker_shows_legacy_value(self):
        out = io.StringIO()
        with mock.patch("sys.stdout", new=out), \
                mock.patch.object(app, "_getch", side_effect=[" "]):
            choice = app._pick_option("Tag", ["Tagged", "To list", "Listed", "Sold"], "Done")
        self.assertEqual(choice, "Tagged")
        self.assertIn("no longer an option", out.getvalue())

    def test_edit_panel_genre_dropdown_uses_picker(self):
        f = _fields(REAL_FIELDS)
        rec = _record({"4": "G1"})
        # menu: 1 Notes, 2 Genre, 3 Tag, 4 Media Condition, 5 Rating
        keys = ["2", "n", "5", "\r"]
        with mock.patch.object(app, "_getch", side_effect=keys), mock.patch("sys.stdout", new=io.StringIO()), \
                mock.patch.object(app.requests, "post", return_value=_resp(204)) as post:
            app.edit_record_fields(rec, "tok", "me", [rec])
        self.assertEqual(post.call_args.args[0].rsplit("/", 1)[1], "4")
        self.assertEqual(rec["collection_fields"]["4"], "G14")


if __name__ == "__main__":
    unittest.main()
