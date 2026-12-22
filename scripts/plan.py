from scripts.utils import write_json, read_json, now_iso

PLAN_PATH = "data/plan_to_{}.json"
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


def resolve_plan(plan, client, path):
    """
    Searches the pending and failed items on the target, the plan is saved even if interrupted
    """
    todo = [item for item in plan["items"] if item["status"] in ("pending", "error")]
    try:
        for i, item in enumerate(todo):
            track = item["source"]
            print(f"[{plan['target']}] {i+1}/{len(todo)}: {track['title']} - {', '.join(track['artists'])}", end=" ", flush=True)
            for key in ("candidate", "add_ref", "error"):
                item.pop(key, None)

            try:
                match = client.search(track)
            except Exception as e:
                item.update(status="error", error=str(e))
                print(f"{YELLOW}Error: {e}{RESET}")
                continue

            if match:
                item["candidate"], item["add_ref"] = match
                item["status"] = "found"
                print(f"{GREEN}Found!{RESET}")
            else:
                item["status"] = "not_found"
                print(f"{RED}Not found{RESET}")
    finally:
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
