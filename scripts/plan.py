from scripts.utils import write_json, read_json, now_iso
from concurrent.futures import ThreadPoolExecutor, as_completed

PLAN_PATH = "data/plan_to_{}.json"
# searches only, the adds stay sequential to keep the oldest first order
NB_WORKERS = 5
RED = "\033[91m"
GREEN = "\033[92m"
YELLOW = "\033[93m"
RESET = "\033[0m"


# item status: pending -> found | not_found | error, found -> added | error, skipped is set by hand




def plan_path(target):
    return PLAN_PATH.format(target)


def create_plan(source, target, tracks):
    return {
        "source": source,
        "target": target,
        "created_at": now_iso(),
        "items": [{"source": track, "status": "pending"} for track in tracks],
    }


def _search(client, track):
    # runs in a worker thread, only the main thread touches the plan
    try:
        return client.search(track), None
    except Exception as e:
        return None, e


def _set_result(item, match, error):
    """
    Updates the item status and returns the colored result to print
    """
    for key in ("candidate", "add_ref", "error"):
        item.pop(key, None)

    if (error is not None):
        item.update(status="error", error=str(error))
        return f"{YELLOW}Error: {error}{RESET}"
    if match:
        item["candidate"], item["add_ref"] = match
        item["status"] = "found"
        return f"{GREEN}Found!{RESET}"
    item["status"] = "not_found"
    return f"{RED}Not found{RESET}"


def resolve_plan(plan, client, path):
    """
    Searches the pending and failed items on the target, the plan is saved even if interrupted
    """
    todo = [item for item in plan["items"] if item["status"] in ("pending", "error")]
    executor = ThreadPoolExecutor(max_workers=NB_WORKERS)
    try:
        futures = {executor.submit(_search, client, item["source"]): item for item in todo}
        for done, future in enumerate(as_completed(futures), start=1):
            item = futures[future]
            result = _set_result(item, *future.result())
            track = item["source"]
            print(f"[{plan['target']}] {done}/{len(todo)}: {track['title']} - {', '.join(track['artists'])} {result}", flush=True)
    finally:
        # on Ctrl+C the queued searches are dropped, the running ones end in the background and are not saved
        executor.shutdown(wait=False, cancel_futures=True)
        write_json(path, plan)


def apply_plan(client, path, batch_size=50):
    """
    Adds the found items in plan order (oldest first), the plan is saved after each batch
    """
    # read back from disk, the file may have been edited during the confirmation prompt
    plan = read_json(path)
    found = [item for item in plan["items"] if item["status"] == "found"]
    added = 0

    for start in range(0, len(found), batch_size):
        batch = found[start:start + batch_size]
        try:
            client.add([item["add_ref"] for item in batch])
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
