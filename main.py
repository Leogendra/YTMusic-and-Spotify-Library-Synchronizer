from scripts.utils import PLATFORM_NAMES, RED, YELLOW, RESET, write_json, read_json, now_iso, find_missing
from scripts.plan import plan_path, judged_tracks, create_plan, resolve_plan, recall_choices, clear_searches, count_missing, describe_plan, apply_plan
from scripts.review import review_plan
from scripts.mirror import create_mirror_plan, log_removed, review_mirror
from scripts.spotify_utils import SpotifyManager
from scripts.ytmusic_utils import YTMusicManager
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from dotenv import load_dotenv
import os

load_dotenv()

REDIRECT_URI = "http://127.0.0.1:5500/callback"
# (source, target), in the order of the menu
DIRECTIONS = [("spotify", "ytmusic"), ("ytmusic", "spotify")]
# beyond this, the menu suggests to refresh
OLD_LIBRARIES = timedelta(days=1)




def library_path(platform):
    return f"data/library_{platform}.json"


def read_libraries():
    """
    Returns the libraries of the last fetch by platform, None if one is missing
    """
    if not all(os.path.exists(library_path(platform)) for platform in PLATFORM_NAMES):
        return None
    return {platform: read_json(library_path(platform)) for platform in PLATFORM_NAMES}


def fetch_libraries(clients):
    print("\nFetching the liked songs from Spotify and the library songs from YTMusic...", flush=True)
    # the clients share no state, Spotify stays in the main thread so Ctrl+C stops its retries
    with ThreadPoolExecutor(max_workers=1) as executor:
        ytmusic_songs = executor.submit(clients["ytmusic"].get_library_songs)
        spotify_songs = clients["spotify"].get_liked_songs()
    tracks = {"spotify": spotify_songs, "ytmusic": ytmusic_songs.result()}

    # nothing is written unless both succeed, the plans need two libraries of the same date
    fetched_at = now_iso()
    libraries = {platform: {"platform": platform, "fetched_at": fetched_at, "tracks": tracks[platform]} for platform in PLATFORM_NAMES}
    for platform, library in libraries.items():
        write_json(library_path(platform), library)
    return libraries


def current_plan(source, target, libraries):
    """
    Returns the saved plan, or a new one if the libraries were fetched since
    """
    path = plan_path(target)
    if os.path.exists(path):
        plan = read_json(path)
        # ISO dates, all in UTC
        if all(plan["created_at"] >= library["fetched_at"] for library in libraries.values()):
            recall_choices(plan)
            return plan

    missing, doubtful = find_missing(libraries[source]["tracks"], libraries[target]["tracks"], *judged_tracks(source, target))
    return create_plan(source, target, missing, doubtful)


def search_missing(clients, libraries):
    """
    Searches both directions before the menu, so the reviews open right away
    """
    for source, target in DIRECTIONS:
        # only the search results are kept, a plan is saved when the user chooses its direction
        resolve_plan(current_plan(source, target, libraries), clients[target])


def unplayable_songs(library):
    # the libraries fetched by an older version do not have "playable"
    return [track for track in library["tracks"] if not track.get("playable", True)]


def remove_unplayable(clients, libraries):
    """
    Removes the songs that their own platform cannot play anymore, once the user has seen the list
    """
    for source, target in DIRECTIONS:
        name = PLATFORM_NAMES[source]
        songs = unplayable_songs(libraries[source])
        if not songs:
            print(f"\n{name}: every song can be played.")
            continue

        missing, _ = find_missing(songs, libraries[target]["tracks"], *judged_tracks(source, target))
        missing_ids = {track["id"] for track in missing}
        print(f"\n{name}: {len(songs)} songs cannot be played anymore")
        for track in songs:
            note = f"   {YELLOW}(not in your {PLATFORM_NAMES[target]} library){RESET}" if (track["id"] in missing_ids) else ""
            print(f"  {track['title']} - {', '.join(track['artists'])}{note}")

        if (input(f"Remove these {len(songs)} songs from {name}? This cannot be undone. [y/N]: ").strip().lower() != "y"):
            print("Nothing removed.")
            continue
        remove_songs(source, songs, clients, libraries)


def choose_mirror_plan(libraries):
    """
    Asks which library is right, returns the plan of the other one or None
    """
    # the songs of the source that are not in the target
    plans = [create_mirror_plan(source, target, libraries) for source, target in DIRECTIONS]
    print("\nWhich library is right? The songs that are only in the other one can be removed from it.")
    for number, plan in enumerate(plans, start=1):
        print(f"{number}. {PLATFORM_NAMES[plan['reference']]} is right   {len(plan['items'])} songs to review on {PLATFORM_NAMES[plan['platform']]}")
    choice = input("\nEnter your choice, or press Enter to cancel: ").strip()
    return plans[int(choice) - 1] if (choice in ("1", "2")) else None


def mirror_library(clients, libraries):
    """
    Removes from one library the songs that are not in the other one, once the user has chosen them on the page
    """
    # an empty library is more likely a failed fetch than a choice, everything would be proposed for removal
    if not all(library["tracks"] for library in libraries.values()):
        print(f"{RED}One of the libraries is empty, there is nothing to compare.{RESET}")
        return

    plan = choose_mirror_plan(libraries)
    if (plan is None):
        print("Nothing removed.")
        return
    platform = plan["platform"]
    name = PLATFORM_NAMES[platform]
    if plan["locked"]:
        albums = sorted({track["album"] or "unknown album" for track in plan["locked"]})
        print(f"{YELLOW}{len(plan['locked'])} songs left out, {name} only removes them with their saved album: {', '.join(albums)}{RESET}")
    if not plan["items"]:
        print(f"Nothing to remove from {name}.")
        return

    songs = review_mirror(plan)
    if songs:
        remove_songs(platform, songs, clients, libraries)
    else:
        print(f"Nothing removed from {name}, the songs you kept are saved.")


def remove_songs(platform, songs, clients, libraries):
    """
    Removes the songs from the platform and from its saved library, both are updated after each batch
    """
    client = clients[platform]
    name = PLATFORM_NAMES[platform]
    removable = [track for track in songs if track["remove_ref"]]
    nb_removed = 0
    for start in range(0, len(removable), client.BATCH_SIZE):
        batch = removable[start:start + client.BATCH_SIZE]
        try:
            results = client.remove([track["remove_ref"] for track in batch])
        except Exception as e:
            print(f"{RED}{e}{RESET}")
            continue
        removed = [track for track, is_removed in zip(batch, results) if is_removed]
        nb_removed += len(removed)
        log_removed(platform, removed)
        removed_ids = {track["id"] for track in removed}
        libraries[platform]["tracks"] = [track for track in libraries[platform]["tracks"] if (track["id"] not in removed_ids)]
        write_json(library_path(platform), libraries[platform])

    print(f"{nb_removed} songs removed from {name}.")
    if (nb_removed < len(songs)):
        print(f"{YELLOW}{len(songs) - nb_removed} songs not removed, remove them on {name}.{RESET}")


def format_age(age):
    minutes = int(age.total_seconds() // 60)
    if (minutes < 1):
        return "just now"
    if (minutes < 60):
        return f"{minutes}min ago"
    if (minutes < 24 * 60):
        return f"{minutes // 60}h ago"
    return f"{minutes // (24 * 60)}d ago"


def direction_name(plan):
    return f"{PLATFORM_NAMES[plan['source']]} -> {PLATFORM_NAMES[plan['target']]}"


def print_menu(libraries, plans):
    age = datetime.now(timezone.utc) - datetime.fromisoformat(min(library["fetched_at"] for library in libraries.values()))
    fetched = f"fetched {format_age(age)}"
    if (age >= OLD_LIBRARIES):
        fetched = f"{YELLOW}{fetched}, choose 4 to refresh{RESET}"

    songs = []
    for platform, name in PLATFORM_NAMES.items():
        unplayable = len(unplayable_songs(libraries[platform]))
        songs.append(f"{name}: {len(libraries[platform]['tracks'])} songs" + (f", {unplayable} unplayable" if unplayable else ""))
    print(f"\n{'   '.join(songs)}   ({fetched})\n")
    for number, plan in enumerate(plans, start=1):
        print(f"{number}. {direction_name(plan)}   {count_missing(plan)} missing")
    print("3. Both")
    print("4. Refresh        (fetch the libraries, search the new songs)")
    print("5. Full refresh   (fetch the libraries, search all songs again)")
    print("6. Clean up       (fetch the libraries, remove the songs that cannot be played anymore)")
    print("7. Mirror         (fetch the libraries, remove from one the songs that are not in the other)")
    print("8. Quit")


def synchronize(source, target, clients, libraries):
    plan = current_plan(source, target, libraries)
    path = plan_path(target)
    print()
    # what is left after search_missing: the failed searches, and the songs told different in a review
    resolve_plan(plan, clients[target])
    write_json(path, plan)

    print(f"{direction_name(plan)}: {describe_plan(plan)}")
    if review_plan(plan, path, libraries[target]["tracks"]):
        apply_plan(clients[target], path)
    else:
        print(f"Nothing added to {PLATFORM_NAMES[target]}, your choices are saved.")


def main():
    os.makedirs("data/", exist_ok=True)
    os.makedirs("tokens/", exist_ok=True)
    # session cookies and tokens, no effect on Windows
    os.chmod("tokens/", 0o700)

    clients = {
        "ytmusic": YTMusicManager(),
        "spotify": SpotifyManager(os.getenv("SPOTIFY_CLIENT_ID"), os.getenv("SPOTIFY_CLIENT_SECRET"), REDIRECT_URI),
    }
    libraries = read_libraries() or fetch_libraries(clients)
    search_missing(clients, libraries)

    while True:
        # read again each time, a review changes the choices that the other direction depends on
        plans = [current_plan(source, target, libraries) for source, target in DIRECTIONS]
        print_menu(libraries, plans)

        choice = input("\nEnter your choice: ").strip()
        if (choice in ("1", "2")):
            synchronize(*DIRECTIONS[int(choice) - 1], clients, libraries)
        elif (choice == "3"):
            for source, target in DIRECTIONS:
                synchronize(source, target, clients, libraries)
        elif (choice in ("4", "5", "6", "7")):
            try:
                # also for 5: the songs added since the last fetch would be searched and added twice
                # also for 6: a song can be playable again since the last fetch
                # also for 7: the user has just removed songs from the library that is right
                libraries = fetch_libraries(clients)
                if (choice == "5"):
                    clear_searches()
            except Exception as e:
                print(f"{RED}{e}{RESET}\nThe previous libraries are kept.")
            else:
                if (choice == "6"):
                    remove_unplayable(clients, libraries)
                search_missing(clients, libraries)
                if (choice == "7"):
                    mirror_library(clients, libraries)
                    # the other version of a removed song can be missing now
                    search_missing(clients, libraries)
        elif (choice == "8"):
            break
        else:
            print("Invalid choice.")


if __name__ == "__main__":
    main()
