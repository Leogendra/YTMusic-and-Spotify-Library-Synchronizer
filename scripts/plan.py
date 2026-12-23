from scripts.utils import CLEAR_LINE, PLATFORM_NAMES, RED, YELLOW, RESET, write_json, read_json, now_iso, rank_candidates, has_match
from concurrent.futures import ThreadPoolExecutor, as_completed
from collections import Counter
from datetime import datetime, timedelta, timezone
import os

PLAN_PATH = "data/plan_to_{}.json"
# {source platform: {source track id: {"title", "artists"}}}, the user deletes an entry to un-skip it
SKIPPED_PATH = "data/skipped.json"
# {"spotify id:ytmusic id": {"same": bool, "spotify": track, "ytmusic": track}}, the pairs judged by the user
MATCHES_PATH = "data/matches.json"
# {target platform: {source track id: {"searched_at", "results"}}}, all the results, so a new plan compares them again
SEARCHES_PATH = "data/searches.json"
# a song missing from the target can be released there later, and the lifetime of the YTMusic feedback tokens is unknown
SEARCHES_KEPT = timedelta(days=7)
CANDIDATES_KEPT = 5
# searches only, the adds stay sequential to keep the oldest first order
NB_WORKERS = 5


# "in_library" items are already on the target but the match is not sure, candidates holds the library tracks
# their status: present (same song) | pending (other song, searched the next time the plan is resolved)
# item status: pending -> found | not_found | error, found -> added | error, skipped is set in the review
# a found item adds candidates[selected]
STATUS_LABELS = {
    "added": "added",
    "found": "ready to add",
    "not_found": "not found",
    "pending": "to search",
    "error": "failed (to search again)",
    "present": "probably there already",
    "skipped": "skipped",
}




def plan_path(target):
    return PLAN_PATH.format(target)


def read_listed(path):
    """
    Returns the songs of a file by platform then by id, see SKIPPED_PATH
    """
    return read_json(path) if os.path.exists(path) else {}


def set_listed(path, platform, track, listed):
    """
    Adds or removes a song of the file, no write when nothing changes
    """
    # read again each time, the user can edit the file while the page is open
    songs = read_listed(path)
    by_id = songs.setdefault(platform, {})
    if (listed == (track["id"] in by_id)):
        return
    if listed:
        by_id[track["id"]] = {"title": track["title"], "artists": track["artists"]}
    else:
        del by_id[track["id"]]
    write_json(path, songs)


def match_key(pair):
    # same key in both directions, pair is {platform: track}
    return f"{pair['spotify']['id']}:{pair['ytmusic']['id']}"


def read_matches():
    return read_json(MATCHES_PATH) if os.path.exists(MATCHES_PATH) else {}


def write_matches(matches):
    write_json(MATCHES_PATH, matches)


def judged_tracks(source, target):
    """
    Returns the target tracks accepted by the user, then the target ids refused, for each source id
    """
    accepted = {}
    refused = {}
    for match in read_matches().values():
        if match["same"]:
            accepted.setdefault(match[source]["id"], []).append(match[target])
        else:
            refused.setdefault(match[source]["id"], set()).add(match[target]["id"])
    return accepted, refused


def _recall_choices(plan, track, candidates, matches):
    """
    Applies the earlier choices of the user: accepted results first, refused ones last and never added by default
    """
    for candidate in candidates:
        match = matches.get(match_key({plan["source"]: track, plan["target"]: candidate["track"]}))
        if (match is None):
            continue
        rejected_by = candidate["comparison"]["rejected_by"]
        if not match["same"]:
            candidate["chosen"] = False
            if ("refused" not in rejected_by):
                rejected_by.append("refused")
        elif (candidate["add_ref"] is not None):
            rejected_by.clear()
            candidate["chosen"] = True
    # plans written before the choices were remembered have no "chosen"
    return sorted(candidates, key=lambda candidate: (not candidate.get("chosen", False), "refused" in candidate["comparison"]["rejected_by"]))


def _recall_present(plan, matches):
    """
    Applies the choices made on the songs already in the library, e.g. in the review of the other direction
    """
    kept = []
    for item in plan["items"]:
        if item.get("in_library") and (item["status"] in ("present", "pending")):
            judged = [matches.get(match_key({plan["source"]: item["source"], plan["target"]: candidate["track"]})) for candidate in item["candidates"]]
            if any(match and match["same"] for match in judged):
                continue
            item["status"] = "present" if (None in judged) else "pending"
        kept.append(item)
    plan["items"] = kept


def read_searches():
    """
    Returns the saved searches, without the expired ones
    """
    if not os.path.exists(SEARCHES_PATH):
        return {}
    oldest = (datetime.now(timezone.utc) - SEARCHES_KEPT).isoformat(timespec="seconds")
    return {
        target: {track_id: search for track_id, search in searches.items() if (search["searched_at"] >= oldest)}
        for target, searches in read_json(SEARCHES_PATH).items()
    }


def clear_searches():
    write_json(SEARCHES_PATH, {})


def _forget_searches(target, items):
    # a refused add_ref would be proposed again by the next plan
    searches = read_searches()
    for item in items:
        searches.get(target, {}).pop(item["source"]["id"], None)
    write_json(SEARCHES_PATH, searches)


def _recall_searches(plan, searches, matches):
    """
    Resolves the pending and failed items already searched, without any request
    """
    for item in plan["items"]:
        search = searches.get(plan["target"], {}).get(item["source"]["id"])
        # a song that could not be added was removed from the searches, so it is searched again
        if (item["status"] in ("pending", "error")) and search:
            _set_result(item, _judge_results(plan, item["source"], search["results"], matches))


def create_plan(source, target, missing, doubtful):
    """
    Leaves out the tracks skipped in a previous review, and reuses the saved searches
    """
    skipped = read_listed(SKIPPED_PATH).get(source, {})
    items = [{"source": track, "status": "pending"} for track in missing]
    items += [{"source": track, "status": "present", "in_library": True, "candidates": candidates} for track, candidates in doubtful]
    kept = [item for item in items if (item["source"]["id"] not in skipped)]

    plan = {
        "source": source,
        "target": target,
        "created_at": now_iso(),
        "left_out": len(items) - len(kept),
        "items": kept,
    }
    _recall_searches(plan, read_searches(), read_matches())
    return plan


def _search(client, track):
    # runs in a worker thread, only the main thread touches the plan
    try:
        return client.search(track), None
    except Exception as e:
        return [], e


def _judge_results(plan, track, results, matches):
    return _recall_choices(plan, track, rank_candidates(track, results), matches)[:CANDIDATES_KEPT]


def _set_result(item, candidates, error=None):
    for key in ("candidates", "selected", "reviewed", "error", "in_library"):
        item.pop(key, None)

    if (error is not None):
        item.update(status="error", error=str(error))
        return
    item["candidates"] = candidates
    if has_match(candidates):
        item.update(status="found", selected=0)
    else:
        item["status"] = "not_found"


def resolve_plan(plan, client):
    """
    Searches the pending and failed items on the target, the results are saved even if interrupted but not the plan
    """
    matches = read_matches()
    searches = read_searches()
    _recall_searches(plan, searches, matches)
    todo = [item for item in plan["items"] if item["status"] in ("pending", "error")]
    if not todo:
        return

    counter = f"{CLEAR_LINE}Searching on {PLATFORM_NAMES[plan['target']]}: "
    executor = ThreadPoolExecutor(max_workers=NB_WORKERS)
    try:
        print(f"{counter}0/{len(todo)}", end="", flush=True)
        futures = {executor.submit(_search, client, item["source"]): item for item in todo}
        for done, future in enumerate(as_completed(futures), start=1):
            item = futures[future]
            track = item["source"]
            results, error = future.result()
            _set_result(item, _judge_results(plan, track, results, matches), error)
            if (error is None):
                searches.setdefault(plan["target"], {})[track["id"]] = {"searched_at": now_iso(), "results": results}
            else:
                print(f"{CLEAR_LINE}{YELLOW}{track['title']} - {', '.join(track['artists'])}: {error}{RESET}")
            print(f"{counter}{done}/{len(todo)}", end="", flush=True)
    finally:
        print()
        # on Ctrl+C the queued searches are dropped, the running ones end in the background and are not saved
        executor.shutdown(wait=False, cancel_futures=True)
        write_json(SEARCHES_PATH, searches)


def recall_choices(plan):
    """
    Applies the choices made since the plan was saved, in the review of the other direction
    """
    matches = read_matches()
    _recall_present(plan, matches)
    for item in plan["items"]:
        if (item["status"] in ("found", "not_found")) and not item.get("reviewed"):
            _set_result(item, _recall_choices(plan, item["source"], item["candidates"], matches))


def count_missing(plan):
    """
    Returns the number of songs left to add, with the ones probably there already until the user confirms them
    """
    return sum(item["status"] not in ("added", "skipped") for item in plan["items"])


def describe_plan(plan):
    counts = Counter(item["status"] for item in plan["items"])
    # plans written before "left_out" do not have it
    counts["skipped"] += plan.get("left_out", 0)
    return ", ".join(f"{counts[status]} {label}" for status, label in STATUS_LABELS.items() if counts[status]) or "nothing to add"


def apply_plan(client, path):
    """
    Adds the found items in plan order (oldest first), the plan is saved after each batch
    """
    plan = read_json(path)
    name = PLATFORM_NAMES[plan["target"]]
    found = [item for item in plan["items"] if item["status"] == "found"]
    added = 0
    failed = []

    for start in range(0, len(found), client.BATCH_SIZE):
        batch = found[start:start + client.BATCH_SIZE]
        try:
            results = client.add([item["candidates"][item["selected"]]["add_ref"] for item in batch])
        except Exception as e:
            print(f"{RED}Error while adding to {name}: {e}{RESET}")
            for item in batch:
                item.update(status="error", error=str(e))
            failed += batch
        else:
            for item, is_added in zip(batch, results):
                if is_added:
                    item["status"] = "added"
                else:
                    item.update(status="error", error=f"{name} refused to add this song")
                    failed.append(item)
            added += sum(results)
        write_json(path, plan)

    print(f"{added} songs added to {name}.")
    if failed:
        _forget_searches(plan["target"], failed)
        print(f"{YELLOW}{len(failed)} songs not added, choose the same option again to search them again.{RESET}")
