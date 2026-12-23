from scripts.utils import build_track_index, close_titles, find_missing, normalize_track, now_iso, rank_candidates, read_json, write_json
from scripts.plan import CANDIDATES_KEPT, create_plan, judged_tracks, match_key, read_listed, set_listed
from scripts.review import NEAR_SCORE, PageReview, candidate_to_page, is_near, make_pair, open_review
from datetime import datetime, timedelta
import os

# same format as the skipped file, the songs that are never proposed for removal
KEPT_PATH = "data/kept.json"
# {platform: [track with "removed_at"]}, the only trace of a removed song and of its like date
REMOVED_PATH = "data/removed.json"
REMOVED_FIELDS = ("id", "title", "artists", "album", "added_at")
# likes in the same minute, nobody does that by hand
BATCH_MIN_LIKES = 10
STATUSES = ("undecided", "remove", "keep", "same")




def log_removed(platform, tracks):
    removed = read_json(REMOVED_PATH) if os.path.exists(REMOVED_PATH) else {}
    removed_at = now_iso()
    removed.setdefault(platform, []).extend({"removed_at": removed_at, **{field: track[field] for field in REMOVED_FIELDS}} for track in tracks)
    write_json(REMOVED_PATH, removed)


def find_batches(tracks):
    """
    Returns the batch of each track id liked in a batch, consecutive minutes are the same batch
    """
    by_minute = {}
    for track in tracks:
        # YTMusic gives no date
        if track["added_at"]:
            by_minute.setdefault(datetime.fromisoformat(track["added_at"][:16]), []).append(track)

    runs = []
    for minute in sorted(by_minute):
        if runs and (minute - runs[-1][-1] == timedelta(minutes=1)):
            runs[-1].append(minute)
        else:
            runs.append([minute])

    batches = {}
    for run in runs:
        if (max(len(by_minute[minute]) for minute in run) >= BATCH_MIN_LIKES):
            liked = [track for minute in run for track in by_minute[minute]]
            batch = {"start": min(track["added_at"] for track in liked), "count": len(liked)}
            batches.update({track["id"]: batch for track in liked})
    return batches


def near_candidates(track, reference_tracks, reference_index, refused_ids):
    """
    Returns the reference tracks that a single criterion tells apart, e.g. another version of the same song
    """
    _, titles, _ = reference_index
    close = [reference_tracks[i] for i in close_titles(normalize_track(track), titles, NEAR_SCORE)]
    # nothing is added here, the add_ref is never used
    candidates = rank_candidates(track, [(match, match["id"]) for match in close if (match["id"] not in refused_ids)])
    return [candidate for candidate in candidates if is_near(candidate["comparison"])][:CANDIDATES_KEPT]


def mirror_group(candidates, search_status):
    """
    Returns the tab of a song, only the "remove" one can be marked in one click
    """
    if candidates:
        return "check"
    # the reference platform has this song, so its absence from the library is a choice
    if (search_status == "found"):
        return "remove"
    return "never_synced"


def create_mirror_plan(platform, reference, libraries):
    """
    Lists the songs of the platform that are not surely in the reference library, newest first
    The songs must be searched on the reference before, or they all end in "never_synced"
    """
    tracks = libraries[platform]["tracks"]
    reference_tracks = libraries[reference]["tracks"]
    accepted, refused = judged_tracks(platform, reference)
    missing, doubtful = find_missing(tracks, reference_tracks, accepted, refused)

    reference_index = build_track_index(reference_tracks)
    candidates_by_id = {track["id"]: candidates for track, candidates in doubtful}
    for track in missing:
        candidates_by_id[track["id"]] = near_candidates(track, reference_tracks, reference_index, refused.get(track["id"], set()))

    # never saved, it only gives the result of the searches
    plan = create_plan(platform, reference, missing, doubtful)
    search_statuses = {item["source"]["id"]: item["status"] for item in plan["items"]}
    kept = read_listed(KEPT_PATH).get(platform, {})
    batches = find_batches(tracks)
    items = []
    locked = []
    for track in reversed(tracks):
        if (track["id"] not in candidates_by_id) or (track["id"] in kept):
            continue
        if (track["remove_ref"] is None):
            locked.append(track)
            continue
        candidates = candidates_by_id[track["id"]]
        # a plan leaves out the skipped songs
        search_status = search_statuses.get(track["id"], "skipped")
        items.append({
            "source": track,
            "group": mirror_group(candidates, search_status),
            "search_status": search_status,
            "batch": batches.get(track["id"]),
            "candidates": candidates,
            "status": "undecided",
            "selected": None,
        })
    return {"platform": platform, "reference": reference, "items": items, "locked": locked}


class MirrorReview(PageReview):
    """
    Choices made on the page: "keep" and "same" are written right away, "remove" is only a mark until the user confirms
    """
    def _state(self, index):
        item = self.plan["items"][index]
        return {"index": index, "status": item["status"], "selected": item["selected"]}


    def _set_state(self, index, status, selected):
        item = self.plan["items"][index]
        set_listed(KEPT_PATH, self.plan["platform"], item["source"], status == "keep")
        item.update(status=status, selected=selected)


    def _judge(self, item, selected):
        """
        Returns the matches entries set by a choice, None removes the entry
        """
        pairs = [make_pair({self.plan["platform"]: item["source"], self.plan["reference"]: candidate["track"]}) for candidate in item["candidates"]]
        # a judged pair is never listed, so there is no earlier choice to lose
        return {match_key(pair): {"same": True, **pair} if (i == selected) else None for i, pair in enumerate(pairs)}


    def to_page(self):
        return {
            "mode": "mirror",
            "source": self.plan["platform"],
            "target": self.plan["reference"],
            "items": [
                {
                    **self._state(index),
                    "group": item["group"],
                    "search_status": item["search_status"],
                    "batch": item["batch"],
                    "source": item["source"],
                    "candidates": [candidate_to_page(candidate, True) for candidate in item["candidates"]],
                }
                for index, item in enumerate(self.plan["items"])
            ],
        }


    def decide(self, data):
        """
        Applies one choice to one or several songs, returns their new states
        """
        indexes, status, selected = data.get("indexes"), data.get("status"), data.get("selected")
        items = self.plan["items"]
        if not isinstance(indexes, list) or not indexes or not all((type(index) is int) and (0 <= index < len(items)) for index in indexes):
            raise ValueError("unknown item")
        if (status not in STATUSES):
            raise ValueError("unknown status")
        if (status != "same"):
            selected = None
        elif (len(indexes) > 1) or (type(selected) is not int) or not (0 <= selected < len(items[indexes[0]]["candidates"])):
            raise ValueError("unknown candidate")

        with self.lock:
            changes = []
            for index in indexes:
                changes.append((self._state(index), self._save_matches(self._judge(items[index], selected))))
                self._set_state(index, status, selected)
            self.history.append(changes)
            return [self._state(index) for index in indexes]


    def undo(self):
        """
        Undoes the last choice on all its songs, returns their states
        """
        with self.lock:
            if not self.history:
                return None
            changes = self.history.pop()
            for previous, replaced in changes:
                self._save_matches(replaced)
                self._set_state(**previous)
            return [previous for previous, _ in changes]


def review_mirror(plan):
    """
    Opens the review page and waits for the user, returns the songs to remove
    """
    confirmed = open_review(MirrorReview(plan))
    return [item["source"] for item in plan["items"] if (item["status"] == "remove")] if confirmed else []
