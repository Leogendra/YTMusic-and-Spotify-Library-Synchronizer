from scripts.utils import Track, LibraryTrack, SearchResult, search_title, rank_candidates, has_match
from ytmusicapi import YTMusic, setup
import threading
import requests
import os




class YTMusicManager:
    BATCH_SIZE = 50
    # the right album is often second or third, after a remix or another edition
    ALBUMS_CHECKED = 3


    def __init__(self, auth_file="tokens/browser.json"):
        self.auth_file = auth_file
        self.ytmusic = None
        self.local = threading.local()
        self.get_browser_auth(auth_file)


    def get_browser_auth(self, auth_file):
        if os.path.exists(auth_file):
            try:
                self._connect(auth_file)
                return
            except (requests.ConnectionError, requests.Timeout):
                # the session may still be valid, new headers would not help
                raise
            except Exception as e:
                print(f"YTMusic refused {auth_file} ({type(e).__name__}: {e}).")

        while self.ytmusic is None:
            try:
                self._setup(auth_file)
                self._connect(auth_file)
            except (requests.ConnectionError, requests.Timeout, EOFError):
                # EOFError: no terminal to answer, asking again would loop forever
                raise
            except Exception as e:
                print(f"YTMusic setup failed ({type(e).__name__}: {e}).")


    def _setup(self, auth_file):
        # a file and not a terminal paste: Linux cuts terminal lines at 4095 characters, a cookie can be longer
        headers_file = os.path.join(os.path.dirname(auth_file), "headers.txt")
        with open(headers_file, "a", encoding="utf-8"):
            pass

        print(f"\nPaste the request headers of a music.youtube.com /browse request in {headers_file} (see README).")
        input("Save the file, then press Enter: ")

        with open(headers_file, "r", encoding="utf-8-sig") as file:
            headers_raw = file.read().strip()
        # setup() asks for a terminal paste when it gets an empty string
        if not headers_raw:
            raise ValueError(f"{headers_file} is empty")

        setup(auth_file, headers_raw)
        os.remove(headers_file)


    def _connect(self, auth_file):
        ytmusic = YTMusic(auth_file)
        # library calls silently return [] on a logged-out session, the account menu raises instead
        account_name = ytmusic.get_account_info()["accountName"]
        self.ytmusic = ytmusic
        print(f"YTMusic token is valid ({account_name}).")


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


    def get_library_songs(self, limit: int | None = None) -> list[LibraryTrack]:
        """
        Returns the library songs, oldest first
        """
        cleaned_songs = []
        seen = set()
        raw_library = self.ytmusic.get_library_songs(limit=limit, order="recently_added")

        for song in raw_library:
            track = self._to_track(song)
            playable = song.get("isAvailable", True)
            track.update(playable=playable, remove_ref=None if playable else (song.get("feedbackTokens") or {}).get("remove"))
            key = (track["title"], tuple(track["artists"]))

            # an unplayable song never hides the playable one, and is always listed to be removed
            if (not playable) or (key not in seen):
                cleaned_songs.append(track)
            if playable:
                seen.add(key)

        return cleaned_songs[::-1]


    def search(self, track: Track) -> list[SearchResult]:
        # search with the original values without annotations, normalize only to compare
        query = f"{search_title(track['title'])} {' '.join(track['artists'])}"
        # the right song is often past the 5th result, all 20 come in the same request
        search_results = self._thread_ytmusic().search(query, filter="songs")

        # results without a token cannot be added to the library
        results = [
            (self._to_track(result), (result.get("feedbackTokens") or {}).get("add"))
            for result in search_results
        ]
        # the songs filter leaves out many songs that have an official video, their album still lists them
        if not has_match(rank_candidates(track, results)) and track.get("album") and track["artists"]:
            self._add_album_results(track, results)
        return results


    def _add_album_results(self, track: Track, results: list[SearchResult]):
        """
        Completes the song results with the tracks of the closest albums, stops at the first accepted track
        """
        ytmusic = self._thread_ytmusic()
        known_ids = {result["id"] for result, _ in results}
        albums = ytmusic.search(f"{track['album']} {track['artists'][0]}", filter="albums")
        for album_result in albums[:self.ALBUMS_CHECKED]:
            try:
                album = ytmusic.get_album(album_result["browseId"])
            except (KeyError, IndexError):
                # ytmusicapi cannot parse some album pages, the other results stay valid
                continue
            for song in album["tracks"]:
                # unavailable tracks have no id
                if song["videoId"] and (song["videoId"] not in known_ids):
                    known_ids.add(song["videoId"])
                    # an album page gives the album as a string and no cover on its tracks
                    song = {**song, "album": {"name": album["title"]}, "thumbnails": album.get("thumbnails")}
                    results.append((self._to_track(song), (song.get("feedbackTokens") or {}).get("add")))
            if has_match(rank_candidates(track, results)):
                break


    def add(self, feedback_tokens) -> list[bool]:
        """
        Returns whether each song was added, in the same order
        """
        return self._edit_library(feedback_tokens)


    def remove(self, feedback_tokens) -> list[bool]:
        """
        Returns whether each song was removed, in the same order
        """
        return self._edit_library(feedback_tokens)


    def _edit_library(self, feedback_tokens):
        # each token carries its action, add or remove
        response = self.ytmusic.edit_song_library_status(feedbackTokens=feedback_tokens)
        # a refused token does not raise, there is one answer per token
        answers = response.get("feedbackResponses", [])
        if (len(answers) != len(feedback_tokens)):
            raise RuntimeError(f"YTMusic answered for {len(answers)} songs out of {len(feedback_tokens)}, some may be done")
        return [answer.get("isProcessed", False) for answer in answers]
