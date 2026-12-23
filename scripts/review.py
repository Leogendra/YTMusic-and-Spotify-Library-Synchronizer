from scripts.utils import UNDERLINED, RESET, Track, build_track_index, is_sure, is_track_in_index, normalize_track, write_json
from scripts.plan import SKIPPED_PATH, match_key, read_matches, set_listed, write_matches
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import json
import secrets
import threading
import webbrowser

PAGE_PATH = Path(__file__).with_name("review.html")
# a rejected candidate is worth a look when a single criterion blocks it and the names are close
NEAR_SCORE = 70
# enough to recognize the song in a library later
MATCH_FIELDS = ("id", "title", "artists", "duration_ms")




def is_near(comparison):
    return (
        (len(comparison["rejected_by"]) == 1) and (comparison["rejected_by"][0] not in ("not_addable", "refused"))
        and (min(comparison["title_score"], comparison["artists_score"]) >= NEAR_SCORE)
    )


def review_group(item):
    """
    Returns the tab of the item, it depends on the search only so a choice never moves the item
    """
    comparisons = [candidate["comparison"] for candidate in item.get("candidates", [])]
    if ("candidates" not in item):
        return "not_searched"
    if comparisons and is_sure(item["source"], item["candidates"][0]):
        return "sure"
    if comparisons and ((not comparisons[0]["rejected_by"]) or any(map(is_near, comparisons))):
        return "check"
    return "not_found"


def doubt(item):
    """
    Sort key, the accepted matches first as they are added by default, then the near misses, then the songs already in the library
    """
    if not item.get("candidates"):
        return (3, 0, 0)
    comparisons = [candidate["comparison"] for candidate in item["candidates"]]
    accepted = not comparisons[0]["rejected_by"]
    comparison = comparisons[0] if accepted else next(filter(is_near, comparisons), comparisons[0])
    score = comparison["title_score"] + comparison["artists_score"]
    duration_diff = abs(comparison["duration_diff_ms"] or 0)
    if item.get("in_library"):
        return (2, score, -duration_diff)
    return (0, score, -duration_diff) if accepted else (1, -score, duration_diff)


def make_pair(tracks):
    """
    Returns the {platform: track} of a matches entry
    """
    return {platform: {field: track[field] for field in MATCH_FIELDS} for platform, track in tracks.items()}


def candidate_to_page(candidate, liked):
    return {
        "track": candidate["track"],
        "album_score": candidate["album_score"],
        "chosen": candidate.get("chosen", False),
        "near": is_near(candidate["comparison"]),
        "addable": candidate["add_ref"] is not None,
        "liked": liked,
        **candidate["comparison"],
    }


class PageReview:
    """
    What the page needs from a review, the subclasses add to_page, decide and undo
    """
    def __init__(self, plan):
        self.plan = plan
        self.matches = read_matches()
        self.history = []
        self.lock = threading.Lock()
        self.finished = threading.Event()
        self.confirmed = False


    def _save_matches(self, entries):
        """
        Returns the replaced entries, saving them back undoes the change
        """
        previous = {key: self.matches.get(key) for key in entries}
        if (entries != previous):
            self.matches.update(entries)
            self.matches = {key: match for key, match in self.matches.items() if (match is not None)}
            write_matches(self.matches)
        return previous


    def finish(self, confirmed):
        self.confirmed = confirmed is True
        self.finished.set()


class Review(PageReview):
    """
    Choices made on the page, each one is written to the plan, the matches and the skipped files right away
    """
    def __init__(self, plan, path, target_library):
        super().__init__(plan)
        self.path = path
        self.target_index = None if (target_library is None) else build_track_index(target_library)


    def _state(self, index):
        item = self.plan["items"][index]
        return {
            "index": index,
            "status": item["status"],
            "selected": item.get("selected"),
            "reviewed": item.get("reviewed", False),
        }


    def _is_liked(self, track):
        # None when the target library is unknown
        if (self.target_index is None):
            return None
        return is_track_in_index(normalize_track(track), self.target_index)


    def _judge(self, item, status, selected):
        """
        Returns the matches entries set by a choice, None removes the entry
        """
        entries = {}
        # skipping a song says nothing about its results
        for i, candidate in enumerate(item.get("candidates", []) if (status != "skipped") else []):
            pair = make_pair({self.plan["source"]: item["source"], self.plan["target"]: candidate["track"]})
            # another result than the selected one may be the same song too, it is not refused
            entries[match_key(pair)] = {"same": i == selected, **pair} if (selected in (None, i)) else None
        return entries


    def to_page(self):
        items = [(index, item) for index, item in enumerate(self.plan["items"]) if (item["status"] != "added")]
        return {
            "mode": "add",
            "source": self.plan["source"],
            "target": self.plan["target"],
            "items": [
                {
                    **self._state(index),
                    "group": review_group(item),
                    "in_library": item.get("in_library", False),
                    "error": item.get("error"),
                    "source": item["source"],
                    "candidates": [candidate_to_page(candidate, self._is_liked(candidate["track"])) for candidate in item.get("candidates", [])],
                }
                for index, item in sorted(items, key=lambda pair: doubt(pair[1]))
            ],
        }


    def decide(self, data):
        """
        Raises ValueError on a choice that apply_plan could not add
        """
        index, status, selected = data.get("index"), data.get("status"), data.get("selected")
        items = self.plan["items"]
        if (type(index) is not int) or not (0 <= index < len(items)) or (items[index]["status"] == "added"):
            raise ValueError("unknown item")
        # a song already in the library is the same or another one, there is nothing to add
        if (status not in (("present", "pending", "skipped") if items[index].get("in_library") else ("found", "not_found", "skipped"))):
            raise ValueError("unknown status")
        if (status in ("found", "present")):
            candidates = items[index].get("candidates", [])
            if (type(selected) is not int) or not (0 <= selected < len(candidates)) or (candidates[selected]["add_ref"] is None):
                raise ValueError("candidate cannot be added")
        else:
            selected = None

        with self.lock:
            replaced = self._save_matches(self._judge(items[index], status, selected))
            self.history.append((self._state(index), replaced))
            set_listed(SKIPPED_PATH, self.plan["source"], items[index]["source"], status == "skipped")
            items[index].update(status=status, selected=selected, reviewed=True)
            write_json(self.path, self.plan)
            return self._state(index)


    def undo(self):
        with self.lock:
            if not self.history:
                return None
            previous, replaced = self.history.pop()
            self._save_matches(replaced)
            index = previous["index"]
            set_listed(SKIPPED_PATH, self.plan["source"], self.plan["items"][index]["source"], previous["status"] == "skipped")
            self.plan["items"][index].update({key: value for key, value in previous.items() if (key != "index")})
            write_json(self.path, self.plan)
            return previous


def make_handler(review, token):
    class Handler(BaseHTTPRequestHandler):
        def _send(self, status, body, content_type="application/json"):
            self.send_response(status)
            self.send_header("Content-Type", f"{content_type}; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)


        def _send_json(self, status, data):
            self._send(status, json.dumps(data, ensure_ascii=False).encode())


        def _is_allowed(self):
            # any website open in the browser can reach a local port, only the opened page knows the token
            return secrets.compare_digest(self.headers.get("X-Token", "").encode(), token.encode())


        def do_GET(self):
            if (self.path == "/"):
                self._send(200, PAGE_PATH.read_bytes(), "text/html")
            elif (self.path != "/plan"):
                self._send_json(404, {"error": "not found"})
            elif not self._is_allowed():
                self._send_json(403, {"error": "wrong token"})
            else:
                self._send_json(200, review.to_page())


        def do_POST(self):
            if not self._is_allowed():
                self._send_json(403, {"error": "wrong token"})
                return
            try:
                data = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                if (self.path == "/decide"):
                    self._send_json(200, review.decide(data))
                elif (self.path == "/undo"):
                    self._send_json(200, review.undo())
                elif (self.path == "/finish"):
                    self._send_json(200, {})
                    review.finish(data.get("confirmed"))
                else:
                    self._send_json(404, {"error": "not found"})
            except (ValueError, AttributeError) as e:
                self._send_json(400, {"error": str(e)})


        def log_message(self, *args):
            pass

    return Handler


def review_plan(plan, path, target_library: list[Track] | None = None) -> bool:
    """
    Opens the review page and waits for the user, returns True if the found songs must be added
    target_library only marks the results already liked
    """
    if not any(item.get("candidates") and (item["status"] != "added") for item in plan["items"]):
        return False

    return open_review(Review(plan, path, target_library))


def open_review(review: PageReview) -> bool:
    """
    Serves the page until the user closes it, returns True if the choices must be applied
    """
    token = secrets.token_urlsafe(16)
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(review, token))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    # the browser never sends what follows "#", the page reads the token from there
    url = f"http://127.0.0.1:{server.server_port}/#{token}"
    print(f"Review the songs in your browser: {UNDERLINED}{url}{RESET}")
    webbrowser.open(url)

    try:
        review.finished.wait()
    finally:
        server.shutdown()
        server.server_close()
    return review.confirmed
