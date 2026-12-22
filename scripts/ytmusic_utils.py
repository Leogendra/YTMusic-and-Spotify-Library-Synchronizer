from scripts.utils import write_to_file, normalize_track, search_title, same_track, build_track_index, is_track_in_index
from ytmusicapi import YTMusic
import json
import re

SEARCH_RESULTS_CHECKED = 5
RED = "\033[91m"
GREEN = "\033[92m"
RESET = "\033[0m"




class YTMusicManager:
    def __init__(self, auth_file="tokens/browser.json"):
        self.ytmusic = None
        self.get_browser_auth(auth_file)


    def get_browser_auth(self, auth_file):
        try:
            with open(auth_file, "r", encoding="utf-8") as file:
                browser_token = json.load(file)
                if (browser_token["Cookie"] != "YOUR_COOKIE") and (browser_token["Authorization"] != ""):
                    self.ytmusic = YTMusic(auth_file)
                    account_name = self._check_auth(auth_file)
                    print(f"YTMusic token is valid ({account_name}).")
                    return

        except FileNotFoundError:
            default_browser_settings = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:72.0) Gecko/20100101 Firefox/72.0",
                "Accept": "*/*",
                "Accept-Language": "en-US,en;q=0.5",
                "Content-Type": "application/json",
                "X-Goog-AuthUser": "0",
                "x-origin": "https://music.youtube.com",
                "Authorization": "YOUR_AUTHORIZATION",
                "Cookie" : "YOUR_COOKIE"
            }
            with open(auth_file, "w", encoding="utf-8") as file:
                json.dump(default_browser_settings, file, indent=4)

        print(f"Please fill in the {auth_file} file with your cookie.")
        exit(0)


    def _check_auth(self, auth_file):
        # library calls silently return [] on a logged-out session, the account menu raises instead
        try:
            return self.ytmusic.get_account_info()["accountName"]
        except Exception as e:
            raise RuntimeError(
                f"YTMusic authentication failed ({type(e).__name__}: {e}).\n"
                f"Refresh the headers in {auth_file} from a new music.youtube.com request."
            ) from e


    def get_library_songs(self, limit=None):
        cleaned_songs = []
        seen = set()
        raw_library = self.ytmusic.get_library_songs(limit=limit)

        for song in raw_library:
            title = song["title"]
            artists = [artist["name"] for artist in song["artists"]]
            key = (title, tuple(artists))

            if (key not in seen):
                seen.add(key)
                cleaned_songs.append({
                    "name": title,
                    "artists": artists,
                })

        return cleaned_songs
    

    def get_music_to_add(self, ytmusic_songs, spotify_songs):
        """
        Returns the Spotify songs missing from YTMusic, with their original title and artists
        """
        all_songs = []
        songs_to_add = []
        seen = set()
        ytmusic_index = build_track_index(ytmusic_songs)

        for trackSpotify in spotify_songs:
            titleSpotify, artists_spotify = normalize_track(trackSpotify)
            all_songs.append((titleSpotify, ", ".join(artists_spotify)))

            key = (titleSpotify, tuple(artists_spotify))
            if (key not in seen):
                seen.add(key)
                # Check if the song is already liked on YTMusic
                if not is_track_in_index(titleSpotify, artists_spotify, ytmusic_index):
                    songs_to_add.append(trackSpotify)

        write_to_file("data/tracks_spotify.txt", all_songs)

        return songs_to_add


    def search_on_ytmusic(self, track):
        # search with the original values without annotations, normalize only to compare
        query = f"{search_title(track['name'])} {' '.join(track['artists'])}"
        track_name, track_artists = normalize_track(track)
        search_results = self.ytmusic.search(query, filter="songs")

        for result in search_results[:SEARCH_RESULTS_CHECKED]:
            candidate = {
                "name": result["title"],
                "artists": [artist["name"] for artist in result.get("artists") or []],
            }
            add_token = (result.get("feedbackTokens") or {}).get("add")
            if add_token and same_track(track_name, track_artists, *normalize_track(candidate)):
                return add_token

        return None


    def search_and_add(self, liked_songs):
        feedback_tokens = []
        not_found = []

        for i, song in enumerate(liked_songs):
            print(f"[YTMusic] {i+1}/{len(liked_songs)}: {song['name']} - {', '.join(song['artists'])}", end=" ")

            add_token = self.search_on_ytmusic(song)
            if add_token:
                feedback_tokens.append(add_token)
                print(f"{GREEN}Found!{RESET}")
            else:
                not_found.append(song)
                print(f"{RED}Not found{RESET}")

        confirm = input("Press enter to add to YTMusic: ")
        if feedback_tokens and (confirm == ""):
            self.ytmusic.edit_song_library_status(feedbackTokens=feedback_tokens)
            print(f"{len(feedback_tokens)} songs added to YTMusic.")

        if not_found:
            write_to_file("data/not_found_ytmusic.txt", [(song["name"], song["artists"]) for song in not_found])