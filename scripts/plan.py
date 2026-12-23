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


# "in_library" items are already on the target but the match is not sure, candidates holds the library tracks
# their status: present (same song) | pending (other song, searched the next time the plan is resolved)
# item status: pending -> found | not_found | error, found -> added | error, skipped is set in the review
# a found item adds candidates[selected]




def plan_path(target):
    return PLAN_PATH.format(target)


def read_skipped():
    return read_json(SKIPPED_PATH) if os.path.exists(SKIPPED_PATH) else {}


def set_skipped(source, track, skip):
    """
    Adds or removes a song of the skipped file, no write when nothing changes
    """
    # read again each time, the user can edit the file while the page is open
    skipped = read_skipped()
    by_id = skipped.setdefault(source, {})
    if (skip == (track["id"] in by_id)):
        return
    if skip:
        by_id[track["id"]] = {"title": track["title"], "artists": track["artists"]}
    else:
        del by_id[track["id"]]
    write_json(SKIPPED_PATH, skipped)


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
            rejected_by.append("refused")
        elif (candidate["add_ref"] is not None):
            rejected_by.clear()
            candidate["chosen"] = True
    return sorted(candidates, key=lambda candidate: (not candidate["chosen"], "refused" in candidate["comparison"]["rejected_by"]))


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


def create_plan(source, target, missing, doubtful):
    """
    Leaves out the tracks skipped in a previous review
    """
    skipped = read_skipped().get(source, {})
    items = [{"source": track, "status": "pending"} for track in missing]
    items += [{"source": track, "status": "present", "in_library": True, "candidates": candidates} for track, candidates in doubtful]
    kept = [item for item in items if (item["source"]["id"] not in skipped)]
    if (len(kept) < len(items)):
        print(f"{len(items) - len(kept)} skipped songs left out, see {SKIPPED_PATH}.")

    return {
        "source": source,
        "target": target,
        "created_at": now_iso(),
        "items": kept,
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
    for key in ("candidates", "selected", "reviewed", "error", "in_library"):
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
    matches = read_matches()
    _recall_present(plan, matches)
    todo = [item for item in plan["items"] if item["status"] in ("pending", "error")]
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
    found = [item for item in plan["items"] if item["status"] == "found"]
    added = failed = 0

    for start in range(0, len(found), client.ADD_BATCH_SIZE):
        batch = found[start:start + client.ADD_BATCH_SIZE]
        try:
            results = client.add([item["candidates"][item["selected"]]["add_ref"] for item in batch])
        except Exception as e:
            print(f"{RED}Error while adding to {plan['target']}: {e}{RESET}")
            for item in batch:
                item.update(status="error", error=str(e))
            failed += len(batch)
        else:
            for item, is_added in zip(batch, results):
                if is_added:
                    item["status"] = "added"
                else:
                    item.update(status="error", error=f"{plan['target']} refused to add this song")
            added += sum(results)
            failed += len(batch) - sum(results)
        write_json(path, plan)

    print(f"{added} songs added to {plan['target']}.")
    if failed:
        print(f"{YELLOW}{failed} songs not added, resume the plan to search them again.{RESET}")
