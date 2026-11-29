"""Collection view: tagging status per record + a local web page to browse it.

The status helpers are pure functions so they can be used by the terminal UI
(scanner feedback, edit panel) as well as the web page.

The web page is served by a tiny HTTP server on 127.0.0.1, running in a
background thread of the main script. It shares the in-memory collection with
the terminal, so records queued in the browser show up in the terminal's
selection and edits made in either place are visible in both. All Discogs
access goes through a *backend* object supplied by print_labels_api (see
`ViewBackend` there), which keeps this module free of API/token handling.
"""

import json
import os
import re
import threading
import time
import secrets
import webbrowser
from dataclasses import dataclass, field
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from typing import Callable, Optional
from urllib.parse import urlparse, parse_qs


# === Status scale (worst → best) ===

STATUSES = [
    # key,            label,                 short description
    ("missing_both",  "Missing both",        "No Notes and no Collection Style"),
    ("missing_style", "Missing style",       "Has Notes; Discogs lists several styles, so pick one"),
    ("missing_notes", "Missing notes",       "Has a Collection Style but no Notes"),
    ("easy",          "1 click",             "Has Notes; the only Discogs style can be filled in"),
    ("ready",         "Ready",               "All fields filled in, no label yet"),
    ("printed",       "Printed",             "A label has been printed"),
]
STATUS_KEYS = [s[0] for s in STATUSES]
STATUS_LABELS = {k: label for k, label, _ in STATUSES}


@dataclass
class StatusContext:
    notes_fid: Optional[int] = None
    style_fid: Optional[int] = None
    printed_date: Callable[[dict], Optional[str]] = lambda r: None
    release_cache: dict = field(default_factory=dict)
    tag_fid: Optional[int] = None       # status dropdown (Tagged / To list / Listed / Sold)


_MARKER_RE = re.compile(r'\s*\[Label printed[^\]]*\]\s*$', re.IGNORECASE)


def notes_body(text):
    """Notes without the trailing '[Label printed …]' marker."""
    return _MARKER_RE.sub("", str(text or "")).strip()


def discogs_styles(rec, release_cache=None):
    """(styles, genres) from the collection cache, else the release cache.

    Either can be None, meaning "not known yet" (as opposed to [] = none).
    """
    styles, genres = rec.get("styles"), rec.get("genres")
    info = (release_cache or {}).get(str(rec.get("release_id")))
    if info:
        if not styles:
            styles = info.get("styles") if info.get("styles") is not None else styles
        if not genres:
            genres = info.get("genres") if info.get("genres") is not None else genres
    return styles, genres


def style_suggestion(styles, genres):
    """The single Discogs style (or genre, if the release has no styles), else None.

    styles=None means "not known yet": no suggestion until it's fetched.
    """
    if styles is None:
        return None
    genres = genres or []
    if len(styles) == 1:
        return styles[0]
    if not styles and len(genres) == 1:
        return genres[0]
    return None


def compute_status(has_notes, has_style, printed, suggestion):
    if printed:
        return "printed"
    if has_notes and has_style:
        return "ready"
    if not has_notes and not has_style:
        return "missing_both"
    if not has_notes:
        return "missing_notes"
    return "easy" if suggestion else "missing_style"


def record_status(rec, ctx):
    """Return (status_key, details dict) for one collection record."""
    cf = rec.get("collection_fields") or {}
    notes = notes_body(cf.get(str(ctx.notes_fid), "")) if ctx.notes_fid is not None else ""
    style = str(cf.get(str(ctx.style_fid), "") or "").strip() if ctx.style_fid is not None else ""
    # A field the user doesn't have can't be "missing"
    has_notes = bool(notes) or ctx.notes_fid is None
    has_style = bool(style) or ctx.style_fid is None
    printed = ctx.printed_date(rec)
    styles, genres = discogs_styles(rec, ctx.release_cache)
    suggestion = style_suggestion(styles, genres)
    status = compute_status(has_notes, has_style, printed, suggestion)
    return status, {
        "notes": notes,
        "style": style,
        "printed": printed or "",
        "styles": styles,
        "genres": genres,
        "suggestion": suggestion or "",
        "styles_known": styles is not None,
    }


def record_key(rec):
    return f"{rec.get('release_id')}:{rec.get('instance_id')}"


def build_row(rec, ctx, queued_keys=()):
    status, d = record_status(rec, ctx)
    info = (ctx.release_cache or {}).get(str(rec.get("release_id"))) or {}
    return {
        "key": record_key(rec),
        "release_id": rec.get("release_id"),
        "artist": rec.get("artist", ""),
        "title": rec.get("title", ""),
        "label": rec.get("label", ""),
        "catnos": rec.get("catnos") or [],
        "year": rec.get("year") or "",
        "thumb": rec.get("thumb") or "",
        "formats": rec.get("formats") or "",
        "added": (rec.get("date_added") or "")[:10],
        "country": info.get("country", ""),
        "barcodes": info.get("barcodes") or [],
        "status": status,
        "notes": d["notes"],
        "style": d["style"],
        "printed": d["printed"],
        "styles": d["styles"] or [],
        "genres": d["genres"] or [],
        "styles_known": d["styles_known"],
        "suggestion": d["suggestion"],
        "tag": str((rec.get("collection_fields") or {}).get(str(ctx.tag_fid), "") or "").strip()
               if ctx.tag_fid is not None else "",
        "queued": (rec.get("release_id"), rec.get("instance_id")) in set(queued_keys),
    }


def summarize(rows):
    """{"total", "counts": {status: n}, "tagged_pct"} for the progress bar."""
    counts = {k: 0 for k in STATUS_KEYS}
    for r in rows:
        counts[r["status"]] += 1
    total = len(rows)
    tagged = counts["ready"] + counts["printed"]
    return {
        "total": total,
        "counts": counts,
        "tagged": tagged,
        "tagged_pct": round(100 * tagged / total) if total else 0,
    }


def status_line(rec, ctx):
    """One-line, ANSI-coloured status for the terminal."""
    colours = {
        "missing_both": "31", "missing_style": "33", "missing_notes": "33",
        "easy": "36", "ready": "32", "printed": "90",
    }
    status, d = record_status(rec, ctx)
    text = STATUS_LABELS[status]
    if status == "printed":
        text += f" {d['printed']}"
    elif d["suggestion"] and not d["style"]:
        text += f" (Discogs style: {d['suggestion']})"
    return f"\033[{colours[status]}m{text}\033[0m"


# === Web server ===

TEMPLATE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "collection_view.html")
DETAILS_DELAY = 1.1  # seconds between /releases/{id} calls (Discogs allows 60/min)


class CollectionViewServer:
    """Serves collection_view.html plus a small JSON API on 127.0.0.1.

    backend must provide:
      collection          list of records (shared, mutated in place)
      queue               PrintQueue-like (add/remove/keys/__len__)
      context()           -> StatusContext (fresh: reads the print log)
      genre_pool()        -> list of existing Collection Style values
      set_notes(rec, body)  -> (ok, error)   keeps the printed marker
      set_style(rec, value) -> (ok, error)
      tag_field()         -> {"name", "options", "kinds"} | None   (optional)
      set_tag(rec, value) -> (ok, error)      status dropdown, e.g. Tag
      fetch_details(rid)  -> dict | None     GET /releases/{id} into the cache
      save_details()      persist the release cache
      version()           -> int             bumps on any data change
      username            str
    and, for the app mode (printing from the page):
      app_mode            bool               True when the page may print
      loading             bool               collection still being fetched
      scan(code)          -> [(rec, how)]    catalog number / barcode lookup
      print_state()       -> dict            current print job
      print_action(body)  -> (ok, error)     prepare / print / reset
      label_file(name)    -> path | None     generated label PNG to serve
      quit()              stop the app
    """

    def __init__(self, backend, host="127.0.0.1", port=0):
        self.backend = backend
        self.host = host
        self.port = port
        self.token = secrets.token_urlsafe(16)
        self.httpd = None
        self.thread = None
        self.details = {"running": False, "done": 0, "total": 0, "failed": 0}
        self._details_lock = threading.Lock()

    # -- lifecycle --

    @property
    def url(self):
        return f"http://{self.host}:{self.httpd.server_address[1]}/?t={self.token}"

    def start(self):
        if self.httpd is not None:
            return self.url
        server = self

        class Handler(_Handler):
            view = server

        self.httpd = ThreadingHTTPServer((self.host, self.port), Handler)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        return self.url

    def open_in_browser(self):
        url = self.start()
        try:
            webbrowser.open(url)
        except Exception:
            pass
        return url

    def stop(self):
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
            self.httpd = None

    # -- data --

    def find(self, key):
        for r in self.backend.collection:
            if record_key(r) == key:
                return r
        return None

    def state(self):
        ctx = self.backend.context()
        queued = self.backend.queue.keys()
        rows = [build_row(r, ctx, queued) for r in self.backend.collection]
        return {
            "username": self.backend.username,
            "version": self.backend.version(),
            "statuses": [{"key": k, "label": l, "help": h} for k, l, h in STATUSES],
            "summary": summarize(rows),
            "rows": rows,
            "genre_pool": self.backend.genre_pool(),
            "has_notes_field": ctx.notes_fid is not None,
            "has_style_field": ctx.style_fid is not None,
            "tag_field": self.backend.tag_field() if hasattr(self.backend, "tag_field") else None,
            "queue_size": len(self.backend.queue),
            "details": dict(self.details),
            "missing_details": len(self._needs_details(ctx)),
            "app_mode": bool(getattr(self.backend, "app_mode", False)),
            "loading": bool(getattr(self.backend, "loading", False)),
            "print": self._print_state(),
        }

    def _print_state(self):
        fn = getattr(self.backend, "print_state", None)
        return fn() if fn else {"stage": "idle", "labels": []}

    def row(self, rec):
        return build_row(rec, self.backend.context(), self.backend.queue.keys())

    def _needs_details(self, ctx):
        """Records whose Discogs styles are unknown, or without cached barcodes."""
        cache = ctx.release_cache or {}
        seen, first, rest = set(), [], []
        for r in self.backend.collection:
            rid = r.get("release_id")
            if rid in seen or str(rid) in cache:
                continue
            seen.add(rid)
            # Records whose styles are unknown decide a status: fetch them first
            (first if r.get("styles") is None else rest).append(rid)
        return first + rest

    def start_details_fetch(self):
        with self._details_lock:
            if self.details["running"]:
                return self.details
            todo = self._needs_details(self.backend.context())
            self.details = {"running": True, "done": 0, "total": len(todo), "failed": 0}
        threading.Thread(target=self._fetch_details, args=(todo,), daemon=True).start()
        return self.details

    def stop_details_fetch(self):
        self.details["running"] = False

    def _fetch_details(self, todo):
        try:
            for i, rid in enumerate(todo):
                if not self.details["running"]:
                    break
                try:
                    info = self.backend.fetch_details(rid)
                except Exception:
                    info = None
                if not info:
                    self.details["failed"] += 1
                self.details["done"] += 1
                if i % 10 == 9:
                    self.backend.save_details()
                time.sleep(DETAILS_DELAY)
        finally:
            self.details["running"] = False
            try:
                self.backend.save_details()
            except Exception:
                pass


class _Handler(BaseHTTPRequestHandler):
    view = None  # set by CollectionViewServer.start

    def log_message(self, *args):  # keep the terminal clean
        pass

    # -- helpers --

    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", f"{ctype}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _json(self, code, obj):
        self._send(code, json.dumps(obj, ensure_ascii=False))

    def _authorized(self, query):
        token = self.headers.get("X-View-Token") or (query.get("t") or [""])[0]
        return secrets.compare_digest(token, self.view.token)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return {}

    # -- routes --

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if not self._authorized(q):
            return self._send(403, "Forbidden: open the link printed in the terminal.", "text/plain")
        if u.path == "/":
            with open(TEMPLATE_PATH, encoding="utf-8") as f:
                html = f.read()
            return self._send(200, html.replace("__VIEW_TOKEN__", self.view.token), "text/html")
        v = self.view
        if u.path == "/api/state":
            return self._json(200, v.state())
        if u.path == "/api/version":
            return self._json(200, {
                "version": v.backend.version(),
                "details": dict(v.details),
                "queue_size": len(v.backend.queue),
                "loading": bool(getattr(v.backend, "loading", False)),
                "print": v._print_state(),
            })
        if u.path.startswith("/labels/"):
            fn = getattr(v.backend, "label_file", None)
            path = fn(os.path.basename(u.path)) if fn else None
            if not path:
                return self._send(404, "Not found", "text/plain")
            with open(path, "rb") as f:
                data = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        self._send(404, "Not found", "text/plain")

    def do_POST(self):
        u = urlparse(self.path)
        if not self._authorized(parse_qs(u.query)):
            return self._json(403, {"ok": False, "error": "bad token"})
        body = self._body()
        v = self.view

        if u.path == "/api/details":
            if body.get("stop"):
                v.stop_details_fetch()
            else:
                v.start_details_fetch()
            return self._json(200, {"ok": True, "details": dict(v.details)})

        if u.path == "/api/scan":
            fn = getattr(v.backend, "scan", None)
            hits = fn(str(body.get("code", ""))) if fn else []
            return self._json(200, {"ok": True, "matches": [
                {"key": record_key(r), "how": how} for r, how in hits]})

        if u.path == "/api/print":
            fn = getattr(v.backend, "print_action", None)
            if not fn or not getattr(v.backend, "app_mode", False):
                return self._json(400, {"ok": False, "error": "Printing from the page needs the app (--app)."})
            ok, err = fn(body)
            return self._json(200 if ok else 409, {"ok": ok, "error": err, "print": v._print_state()})

        if u.path == "/api/quit":
            fn = getattr(v.backend, "quit", None)
            if fn:
                fn()
            return self._json(200, {"ok": True})

        rec = v.find(str(body.get("key", "")))
        if rec is None:
            return self._json(404, {"ok": False, "error": "record not found"})

        if u.path == "/api/edit":
            field_name = body.get("field")
            value = str(body.get("value") or "").replace("\r\n", "\n").strip()
            if not value:
                return self._json(400, {"ok": False, "error": "Discogs can't clear a field; type a value."})
            if field_name == "notes":
                ok, err = v.backend.set_notes(rec, value)
            elif field_name == "style":
                ok, err = v.backend.set_style(rec, value)
            else:
                return self._json(400, {"ok": False, "error": "unknown field"})
            return self._json(200 if ok else 502, {"ok": ok, "error": err, "row": v.row(rec)})

        if u.path == "/api/tag":
            value = str(body.get("value") or "").strip()
            if not value:
                return self._json(400, {"ok": False, "error": "Discogs can't clear a field; pick a value."})
            ok, err = v.backend.set_tag(rec, value)
            return self._json(200 if ok else 502, {"ok": ok, "error": err, "row": v.row(rec)})

        if u.path == "/api/queue":
            if body.get("queued", True):
                v.backend.queue.add(rec)
            else:
                v.backend.queue.remove(rec)
            return self._json(200, {"ok": True, "row": v.row(rec), "queue_size": len(v.backend.queue)})

        self._json(404, {"ok": False, "error": "not found"})
