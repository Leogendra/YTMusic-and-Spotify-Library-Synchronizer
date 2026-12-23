from scripts.utils import RED, GREEN, YELLOW, RESET, write_json, read_json, now_iso
from concurrent.futures import ThreadPoolExecutor, as_completed
import os

PLAN_PATH = "data/plan_to_{}.json"
# {source platform: {source track id: {"title", "artists"}}}, the user deletes an entry to un-skip it
SKIPPED_PATH = "data/skipped.json"
# {"spotify id:ytmusic id": {"same": bool, "spotify": track, "ytmusic": track}}, the pairs judged by the user
MATCHES_PATH = "data/matches.json"
CANDIDATES_KEPT = 5
# searches only, the adds stay sequential to keep the oldest first order
NB_WORKERS = 5


# item status: pending -> found | not_found | error, found -> added | error, skipped is set in the review
# a found item adds candidates[selected]




def plan_path(target):
    return PLAN_PATH.format(target)


def read_skipped():
    return read_json(SKIPPED_PATH) if os.path.exists(SKIPPED_PATH) else {}


def harvest_skipped(plan):
    """
    Adds the skipped items of the plan to the skipped file, never removes an entry
    """
    skipped = read_skipped()
    by_id = skipped.setdefault(plan["source"], {})
    new = {
        item["source"]["id"]: {"title": item["source"]["title"], "artists": item["source"]["artists"]}
        for item in plan["items"]
        if (item["status"] == "skipped") and (item["source"]["id"] not in by_id)
    }
    # no write when nothing is new, the file keeps the user's edits as they are
    if new:
        by_id.update(new)
        write_json(SKIPPED_PATH, skipped)


def match_key(pair):
    # same key in both directions, pair is {platform: track}
    return f"{pair['spotify']['id']}:{pair['ytmusic']['id']}"


def read_matches():
    return read_json(MATCHES_PATH) if os.path.exists(MATCHES_PATH) else {}


def write_matches(matches):
    write_json(MATCHES_PATH, matches)


def matched_tracks(source, target):
    """
    Returns the target tracks accepted by the user for each source id
    """
    matched = {}
    for match in read_matches().values():
        if match["same"]:
            matched.setdefault(match[source]["id"], []).append(match[target])
    return matched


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
            rejected_by.append("refused")
        elif (candidate["add_ref"] is not None):
            rejected_by.clear()
            candidate["chosen"] = True
    return sorted(candidates, key=lambda candidate: (not candidate["chosen"], "refused" in candidate["comparison"]["rejected_by"]))


def create_plan(source, target, tracks):
    """
    Leaves out the tracks skipped in a previous plan, including the one this plan overwrites
    """
    if os.path.exists(plan_path(target)):
        harvest_skipped(read_json(plan_path(target)))
    skipped = read_skipped().get(source, {})
    kept = [track for track in tracks if (track["id"] not in skipped)]
    if (len(kept) < len(tracks)):
        print(f"{len(tracks) - len(kept)} skipped songs left out, see {SKIPPED_PATH}.")

    return {
        "source": source,
        "target": target,
        "created_at": now_iso(),
        "items": [{"source": track, "status": "pending"} for track in kept],
    }


def _search(client, track):
    # runs in a worker thread, only the main thread touches the plan
    try:
        return client.search(track), None
    except Exception as e:
        return [], e


def _set_result(item, candidates, error):
    """
    Updates the item status and returns the colored result to print
    """
    for key in ("candidates", "selected", "reviewed", "error"):
        item.pop(key, None)

    if (error is not None):
        item.update(status="error", error=str(error))
        return f"{YELLOW}Error: {error}{RESET}"
    item["candidates"] = candidates
    if candidates and not candidates[0]["comparison"]["rejected_by"]:
        item.update(status="found", selected=0)
        return f"{GREEN}Found!{RESET}"
    item["status"] = "not_found"
    return f"{RED}Not found{RESET}"


def resolve_plan(plan, client, path):
    """
    Searches the pending and failed items on the target, the plan is saved even if interrupted
    """
    todo = [item for item in plan["items"] if item["status"] in ("pending", "error")]
    matches = read_matches()
    executor = ThreadPoolExecutor(max_workers=NB_WORKERS)
    try:
        futures = {executor.submit(_search, client, item["source"]): item for item in todo}
        for done, future in enumerate(as_completed(futures), start=1):
            item = futures[future]
            track = item["source"]
            candidates, error = future.result()
            candidates = _recall_choices(plan, track, candidates, matches)[:CANDIDATES_KEPT]
            result = _set_result(item, candidates, error)
            print(f"[{plan['target']}] {done}/{len(todo)}: {track['title']} - {', '.join(track['artists'])} {result}", flush=True)
    finally:
        # on Ctrl+C the queued searches are dropped, the running ones end in the background and are not saved
        executor.shutdown(wait=False, cancel_futures=True)
        write_json(path, plan)


def apply_plan(client, path):
    """
    Adds the found items in plan order (oldest first), the plan is saved after each batch
    """
    plan = read_json(path)
    harvest_skipped(plan)
    found = [item for item in plan["items"] if item["status"] == "found"]
    added = 0

    for start in range(0, len(found), client.ADD_BATCH_SIZE):
        batch = found[start:start + client.ADD_BATCH_SIZE]
        try:
            client.add([item["candidates"][item["selected"]]["add_ref"] for item in batch])
        except Exception as e:
            print(f"{RED}Error while adding to {plan['target']}: {e}{RESET}")
            for item in batch:
                item.update(status="error", error=str(e))
        else:
            for item in batch:
                item["status"] = "added"
            added += len(batch)
        write_json(path, plan)

    print(f"{added} songs added to {plan['target']}.")
