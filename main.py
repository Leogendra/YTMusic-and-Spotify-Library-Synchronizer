from scripts.utils import UNDERLINED, RESET, write_json, read_json, now_iso, find_missing
from scripts.plan import plan_path, judged_tracks, create_plan, resolve_plan, apply_plan
from scripts.review import review_plan
from scripts.spotify_utils import SpotifyManager
from scripts.ytmusic_utils import YTMusicManager
from concurrent.futures import ThreadPoolExecutor
from collections import Counter
from dotenv import load_dotenv
import os

load_dotenv()




def library_path(platform):
    return f"data/library_{platform}.json"


def save_library(platform, tracks):
    write_json(library_path(platform), {
        "platform": platform,
        "fetched_at": now_iso(),
        "tracks": tracks,
    })


def read_library(platform):
    # the user can resume a plan after deleting the library file
    return read_json(library_path(platform))["tracks"] if os.path.exists(library_path(platform)) else None


if __name__ == "__main__":

    client_id = os.getenv('SPOTIFY_CLIENT_ID')
    client_secret = os.getenv('SPOTIFY_CLIENT_SECRET')
    redirect_uri = "http://127.0.0.1:5500/callback"

    os.makedirs("data/", exist_ok=True)
    os.makedirs("tokens/", exist_ok=True)
    # session cookies and tokens, no effect on Windows
    os.chmod("tokens/", 0o700)

    ytmusic = YTMusicManager()
    spotify = SpotifyManager(client_id, client_secret, redirect_uri)
    clients = {"spotify": spotify, "ytmusic": ytmusic}
    directions = []

    print("\nChoose an option:")
    print("1. Synchronise Spotify -> YTMusic")
    print("2. Synchronise YTMusic -> Spotify")
    print("3. Synchronise both")
    
    choice = input("Enter your choice: ")
    if (choice not in ["1", "2", "3"]):
        print("Invalid choice.")
        exit(1)

    print()
    if (choice in ["1", "3"]):
        directions.append(("spotify", "ytmusic"))

    if (choice in ["2", "3"]):
        directions.append(("ytmusic", "spotify"))

    print("\nChoose an option:")
    print("1. Retrieve from your librairies/likes")
    print(f"2. Resume the {UNDERLINED}data/plan_to_ytmusic.json{RESET} and {UNDERLINED}data/plan_to_spotify.json{RESET} files")
    
    choice = input("Enter your choice: ")
    if (choice not in ["1", "2"]):
        print("Invalid choice.")
        exit(1)

    print()
    plans = {}
    if (choice == "1"):
        print("Fetching library songs from YTMusic and liked songs from Spotify...", flush=True)
        # the clients share no state, Spotify stays in the main thread so Ctrl+C stops its retries
        with ThreadPoolExecutor(max_workers=1) as executor:
            ytmusic_songs = executor.submit(ytmusic.get_library_songs)
            spotify_songs = spotify.get_liked_songs()
        libraries = {"ytmusic": ytmusic_songs.result(), "spotify": spotify_songs}

        for platform, tracks in libraries.items():
            print(f"Found {len(tracks)} songs on {platform}.")
            save_library(platform, tracks)

        for source, target in directions:
            missing, doubtful = find_missing(libraries[source], libraries[target], *judged_tracks(source, target))
            plans[target] = create_plan(source, target, missing, doubtful)
            counts = Counter(item["status"] for item in plans[target]["items"])
            print(f"Found {counts['pending']} songs to add to {target}, and {counts['present']} probably there already, to check.")

    if (choice == "2"):
        for _, target in directions:
            if os.path.exists(plan_path(target)):
                plans[target] = read_json(plan_path(target))
            else:
                print(f"{plan_path(target)} not found, retrieve from your libraries first.")

    for target, plan in plans.items():
        print()
        resolve_plan(plan, clients[target], plan_path(target))

        counts = Counter(item["status"] for item in plan["items"])
        print(f"\n{target}: " + ", ".join(f"{count} {status}" for status, count in counts.items()))

        if review_plan(plan, plan_path(target), read_library(target)):
            apply_plan(clients[target], plan_path(target))
        else:
            print(f"Nothing added to {target}, your choices are saved in {UNDERLINED}{plan_path(target)}{RESET}.")
