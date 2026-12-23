from scripts.utils import Track, Candidate, search_title, rank_candidates
from ytmusicapi import YTMusic
import threading
import json




class YTMusicManager:
    ADD_BATCH_SIZE = 50


    def __init__(self, auth_file="tokens/browser.json"):
        self.auth_file = auth_file
        self.ytmusic = None
        self.local = threading.local()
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


    def _thread_ytmusic(self):
        # a YTMusic instance is not thread-safe: its requests session has a cookie jar that responses update,
        # and it rewrites the authorization header of a shared dict on every request
        if not hasattr(self.local, "ytmusic"):
            self.local.ytmusic = YTMusic(self.auth_file)
        return self.local.ytmusic


    def _to_track(self, song: dict) -> Track:
        duration = song.get("duration_seconds")
        thumbnails = song.get("thumbnails") or []
        return {
            "id": song["videoId"],
            "title": song["title"],
            "artists": [artist["name"] for artist in song.get("artists") or []],
            "album": (song.get("album") or {}).get("name"),
            "duration_ms": duration * 1000 if duration else None,
            # not exposed by YTMusic, the list order carries it
            "added_at": None,
            # smallest first
            "cover": thumbnails[-1]["url"] if thumbnails else None,
        }


    def get_library_songs(self, limit: int | None = None) -> list[Track]:
        """
        Returns the library songs, oldest first
        """
        cleaned_songs = []
        seen = set()
        raw_library = self.ytmusic.get_library_songs(limit=limit, order="recently_added")

        for song in raw_library:
            track = self._to_track(song)
            key = (track["title"], tuple(track["artists"]))

            if (key not in seen):
                seen.add(key)
                cleaned_songs.append(track)

        return cleaned_songs[::-1]


    def search(self, track: Track) -> list[Candidate]:
        """
        Returns the ranked candidates, see rank_candidates
        """
        # search with the original values without annotations, normalize only to compare
        query = f"{search_title(track['title'])} {' '.join(track['artists'])}"
        # the right song is often past the 5th result, all 20 come in the same request
        search_results = self._thread_ytmusic().search(query, filter="songs")

        # results without a token cannot be added to the library
        results = [
            (self._to_track(result), (result.get("feedbackTokens") or {}).get("add"))
            for result in search_results
        ]
        return rank_candidates(track, results)


    def add(self, feedback_tokens):
        self.ytmusic.edit_song_library_status(feedbackTokens=feedback_tokens)
