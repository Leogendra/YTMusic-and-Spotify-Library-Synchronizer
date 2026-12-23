from scripts.utils import PLATFORM_NAMES, RED, YELLOW, RESET, write_json, read_json, now_iso, find_missing
from scripts.plan import plan_path, judged_tracks, create_plan, resolve_plan, recall_choices, clear_searches, count_missing, describe_plan, apply_plan
from scripts.review import review_plan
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
# beyond this, the menu suggests to fetch the libraries again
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
            return plan

    missing, doubtful = find_missing(libraries[source]["tracks"], libraries[target]["tracks"], *judged_tracks(source, target))
    return create_plan(source, target, missing, doubtful)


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
        fetched = f"{YELLOW}{fetched}, choose 4 to update{RESET}"

    songs = "   ".join(f"{name}: {len(libraries[platform]['tracks'])} songs" for platform, name in PLATFORM_NAMES.items())
    print(f"\n{songs}   ({fetched})\n")
    for number, plan in enumerate(plans, start=1):
        print(f"{number}. {direction_name(plan)}   {count_missing(plan)} missing")
    print("3. Both")
    print("4. Fetch the libraries again")
    print("5. Search all songs again")
    print("6. Quit")


def synchronize(plans, clients, libraries):
    """
    Searches every plan first, so the user waits only once before the reviews
    """
    print()
    for plan in plans:
        resolve_plan(plan, clients[plan["target"]], plan_path(plan["target"]))

    for plan in plans:
        target = plan["target"]
        path = plan_path(target)
        recall_choices(plan, path)
        print(f"\n{direction_name(plan)}: {describe_plan(plan)}")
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

    while True:
        # read again each time, a review changes the choices that the other direction depends on
        plans = [current_plan(source, target, libraries) for source, target in DIRECTIONS]
        print_menu(libraries, plans)

        choice = input("\nEnter your choice: ").strip()
        if (choice in ("1", "2")):
            synchronize([plans[int(choice) - 1]], clients, libraries)
        elif (choice == "3"):
            synchronize(plans, clients, libraries)
        elif (choice in ("4", "5")):
            try:
                # also for 5: the songs added since the last fetch would be searched and added twice
                libraries = fetch_libraries(clients)
                if (choice == "5"):
                    clear_searches()
            except Exception as e:
                print(f"{RED}{e}{RESET}\nThe previous libraries are kept.")
        elif (choice == "6"):
            break
        else:
            print("Invalid choice.")


if __name__ == "__main__":
    main()
