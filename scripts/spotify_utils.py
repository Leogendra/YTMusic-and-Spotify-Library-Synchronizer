from scripts.utils import CLEAR_LINE, YELLOW, RESET, Track, LibraryTrack, SearchResult, search_title
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import urllib.parse
import requests
import base64
import hashlib
import threading
import secrets
import time
import json
import webbrowser

SCOPE = "user-library-read user-library-modify"
TOKEN_PATH = "tokens/spotify_token.json"
SEARCH_RESULTS_CHECKED = 5
REQUEST_TIMEOUT = 30
MAX_RETRIES = 4
DEFAULT_RETRY_AFTER = 5
# beyond this, the app is throttled for a long time, waiting is pointless
MAX_RETRY_AFTER = 120




def make_callback_handler(path, state, received):
    """
    Stores the parameters of the Spotify redirect in received, a later redirect replaces them
    """
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urllib.parse.urlsplit(self.path)
            params = dict(urllib.parse.parse_qsl(url.query))
            # any website open in the browser can reach a local port, only the redirect knows the state
            if (url.path != path) or (params.get("state") != state) or not (params.keys() & {"code", "error"}):
                self._send(404, "Not found.")
                return
            received.clear()
            received.update(params)
            result = "Spotify access refused." if ("error" in params) else "Spotify access allowed."
            self._send(200, f"{result} Go back to the terminal and press Enter.")


        def _send(self, status, text):
            body = text.encode()
            self.send_response(status)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)


        def log_message(self, *args):
            pass

    return Handler


class SpotifyManager:
    # maximum of PUT and DELETE /me/library
    BATCH_SIZE = 40


    def __init__(self, client_id, client_secret, redirect_uri):
        self.client_id = client_id
        self.client_secret = client_secret
        self.redirect_uri = redirect_uri
        self.token = None
        self.session = requests.Session()
        self.token_lock = threading.Lock()
        # set when a refresh fails during the run, every later request then fails at once
        self.auth_error = None
        self.fetch_access_token()
        account_name = self._check_auth()
        print(f"Spotify token is valid ({account_name}).")


    def get_auth_url(self, scopes, code_challenge, state):
        scopes = urllib.parse.quote(scopes)
        return (
            "https://accounts.spotify.com/authorize"
            f"?client_id={self.client_id}"
            "&response_type=code"
            f"&redirect_uri={urllib.parse.quote(self.redirect_uri)}"
            f"&scope={scopes}"
            f"&code_challenge_method=S256"
            f"&code_challenge={code_challenge}"
            f"&state={state}"
        )


    def _generate_pkce_pair(self):
        verifier = secrets.token_urlsafe(64)
        challenge = hashlib.sha256(verifier.encode()).digest()
        challenge = base64.urlsafe_b64encode(challenge).decode().rstrip("=")
        return verifier, challenge


    def _parse_callback(self, text):
        # accept a bare code, "code=...", or the full callback URL
        text = text.strip()
        params = dict(urllib.parse.parse_qsl(text.split("?", 1)[-1]))
        return params if (params.keys() & {"code", "error"}) else {"code": text.split("&", 1)[0]}


    def _ask_auth_code(self, code_challenge):
        """
        Returns the code received by a local server, or pasted when the browser cannot reach it
        """
        state = secrets.token_urlsafe(16)
        auth_url = self.get_auth_url(SCOPE, code_challenge, state)
        redirect = urllib.parse.urlsplit(self.redirect_uri)
        received = {}
        try:
            server = ThreadingHTTPServer(
                (redirect.hostname, redirect.port), make_callback_handler(redirect.path, state, received)
            )
            threading.Thread(target=server.serve_forever, daemon=True).start()
        except OSError as e:
            server = None
            print(f"{YELLOW}Port {redirect.port} is not available ({e.strerror}), you will have to paste the URL.{RESET}")

        print(f"{YELLOW}Visit this link and allow access:{RESET}")
        print(auth_url)
        webbrowser.open(auth_url)

        try:
            while not received:
                # a single input() for both ways, a thread left waiting on it would steal the next answer
                text = input("Then press Enter, or paste the URL you are redirected to if the page does not load: ")
                if text.strip():
                    received = self._parse_callback(text)
                elif not received:
                    print("Nothing received from Spotify yet.")
        finally:
            if server:
                server.shutdown()
                server.server_close()

        if ("error" in received):
            raise RuntimeError(f"Spotify access refused: {received['error']}. Run again to retry.")
        # a bare code has no state
        if (received.get("state", state) != state):
            raise RuntimeError("The pasted URL comes from another login link. Run again and use the new link.")
        return received["code"]


    def _load_token_file(self):
        try:
            with open(TOKEN_PATH, "r", encoding="utf-8") as file:
                token = json.load(file)
        except (FileNotFoundError, json.JSONDecodeError):
            return None
        
        if isinstance(token, dict):
            access_token = token.get("access_token")
            return {
                "access_token": access_token,
                "refresh_token": token.get("refresh_token"),
                "expires_at": token.get("expires_at", token.get("validity", 0)),
            }
        else:
            return None


    def _save_token_file(self, token_data):
        with open(TOKEN_PATH, "w", encoding="utf-8") as file:
            json.dump(token_data, file)


    def _is_token_valid(self, token_data):
        if not token_data:
            return False
        return token_data.get("access_token") and token_data.get("expires_at", 0) > time.time()


    def fetch_access_token(self):
        token_data = self._load_token_file()
        if self._is_token_valid(token_data):
            self.token = token_data["access_token"]
            return

        if token_data and token_data.get("refresh_token"):
            if self._refresh_access_token(token_data["refresh_token"]):
                return

        code_verifier, code_challenge = self._generate_pkce_pair()
        code = self._ask_auth_code(code_challenge)

        response = self._request_token({
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": self.redirect_uri,
            "code_verifier": code_verifier,
        })
        if response.status_code != 200:
            raise RuntimeError(
                f"Error while fetching access token: {response.status_code} {response.text}.\nRun again to get a new link."
            )


    def _refresh_access_token(self, refresh_token):
        response = self._request_token({
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
        })
        if response.status_code != 200:
            print(f"Error while refreshing access token: {response.status_code}")
            return False
        return True


    def _request_token(self, data):
        """
        Sends a grant to the token endpoint, stores the tokens if it is accepted, and returns the response
        """
        headers = {"Content-Type": "application/x-www-form-urlencoded"}
        if self.client_secret:
            auth_str = f"{self.client_id}:{self.client_secret}"
            b64_auth_str = base64.b64encode(auth_str.encode()).decode()
            headers["Authorization"] = f"Basic {b64_auth_str}"
        else:
            data["client_id"] = self.client_id

        response = requests.post(
            "https://accounts.spotify.com/api/token", headers=headers, data=data, timeout=REQUEST_TIMEOUT
        )

        if response.status_code == 200:
            payload = response.json()
            self.token = payload["access_token"]
            self._save_token_file({
                "access_token": self.token,
                # a refresh can omit it, the one just used stays valid
                "refresh_token": payload.get("refresh_token", data.get("refresh_token")),
                "expires_at": time.time() + payload.get("expires_in", 3600) - 60,
            })
        return response


    def _api_error(self, context, response):
        try:
            message = response.json()["error"]["message"]
        except (ValueError, KeyError, TypeError):
            message = response.text.strip()

        error = f"{context}: {response.status_code} {message}"
        if response.status_code == 403:
            # dev mode apps need a Premium owner and an allowlisted user
            error += (
                "\nThe Spotify account that owns the app in the Developer Dashboard needs an active Premium subscription,"
                "\nand your account must be listed in the app's User Management."
            )
        return RuntimeError(error)


    def _request(self, method, url, **kwargs):
        """
        Sends a Spotify Web API request, refreshes the token once on 401, retries on 429, 5xx and connection errors
        """
        retries = 0
        refreshed = False
        while True:
            if self.auth_error:
                raise RuntimeError(self.auth_error)
            # the token is sent per request so a 401 can be matched to the token that caused it
            token = self.token
            try:
                response = self.session.request(
                    method, url, headers={"Authorization": f"Bearer {token}"}, timeout=REQUEST_TIMEOUT, **kwargs
                )
            except (requests.ConnectionError, requests.Timeout):
                if (retries == MAX_RETRIES):
                    raise
                response = None

            if (response is not None) and (response.status_code == 401) and (not refreshed):
                refreshed = True
                self._renew_token(token)
                continue

            delay = self._retry_delay(response, retries)
            if (delay is None):
                return response
            retries += 1
            reason = "connection error" if (response is None) else f"HTTP {response.status_code}"
            print(f"{CLEAR_LINE}{YELLOW}Spotify {reason}, retrying in {delay} s ({retries}/{MAX_RETRIES}){RESET}", flush=True)
            time.sleep(delay)


    def _retry_delay(self, response, retries):
        """
        Returns the seconds to wait before retrying, None if the response is final
        """
        if (retries == MAX_RETRIES):
            return None
        if (response is None) or (response.status_code >= 500):
            return 2 ** retries
        if (response.status_code == 429):
            try:
                delay = int(response.headers["Retry-After"])
            except (KeyError, ValueError):
                delay = DEFAULT_RETRY_AFTER
            return delay if (delay <= MAX_RETRY_AFTER) else None
        return None


    def _renew_token(self, sent_token):
        # concurrent 401s refresh once, the other threads retry with the token already renewed
        with self.token_lock:
            if (self.token != sent_token):
                return
            # another thread already failed to refresh this token
            if self.auth_error:
                raise RuntimeError(self.auth_error)

            token_data = self._load_token_file()
            refresh_token = token_data and token_data.get("refresh_token")
            try:
                if refresh_token and self._refresh_access_token(refresh_token):
                    return
                self.auth_error = f"Spotify access token refused and could not be refreshed, delete {TOKEN_PATH} and run again to log in."
            except requests.RequestException as e:
                self.auth_error = f"Spotify access token expired and the refresh request failed ({type(e).__name__}), run again to retry."
            raise RuntimeError(self.auth_error)


    def _check_auth(self):
        # a valid token can still be refused by the API, fail here rather than on the first sync call
        response = self._request("GET", "https://api.spotify.com/v1/me")
        if response.status_code != 200:
            raise self._api_error("Spotify API access refused", response)
        user = response.json()
        return user.get("display_name") or user.get("id")


    def _to_track(self, track: dict, added_at: str | None = None) -> Track:
        images = track["album"].get("images") or []
        return {
            "id": track["id"],
            "title": track["name"],
            "artists": [artist["name"] for artist in track["artists"]],
            "album": track["album"]["name"],
            "duration_ms": track["duration_ms"],
            "added_at": added_at,
            # largest first, the second one is 300 px wide
            "cover": images[min(1, len(images) - 1)]["url"] if images else None,
        }


    def get_liked_songs(self) -> list[LibraryTrack]:
        """
        Returns the liked songs, oldest first
        """
        # default page size is 20, the "next" URL keeps the limit
        url = "https://api.spotify.com/v1/me/tracks?limit=50"
        liked_songs = []
        seen = set()

        while url:
            response = self._request("GET", url)
            if response.status_code == 200:
                data = response.json()
                for item in data["items"]:
                    # local files have no Spotify id to compare or like
                    if item["track"].get("is_local"):
                        continue
                    track = self._to_track(item["track"], item["added_at"])
                    # for the country of the account
                    playable = item["track"].get("is_playable", True)
                    track.update(playable=playable, remove_ref=None if playable else track["id"])
                    key = (track["title"], tuple(track["artists"]))

                    # an unplayable song never hides the playable one, and is always listed to be removed
                    if (not playable) or (key not in seen):
                        liked_songs.append(track)
                    if playable:
                        seen.add(key)
                url = data.get("next")
            else:
                raise self._api_error("Error while fetching liked songs", response)

        # the API returns the newest first
        return liked_songs[::-1]


    def search(self, track: Track) -> list[SearchResult]:
        # search with the original values without annotations, normalize only to compare
        query = f"track:{search_title(track['title'])}"
        # YTMusic can return a song without artist
        if track["artists"]:
            query += f" artist:{track['artists'][0]}"
        url = f"https://api.spotify.com/v1/search?q={urllib.parse.quote(query)}&type=track&limit={SEARCH_RESULTS_CHECKED}"

        response = self._request("GET", url)
        if (response.status_code != 200):
            raise self._api_error("Error while searching on Spotify", response)

        return [
            (self._to_track(result), result["id"])
            for result in response.json().get("tracks", {}).get("items", [])
        ]


    def add(self, track_ids) -> list[bool]:
        """
        Returns whether each song was added, in the same order
        """
        self._edit_library("PUT", track_ids, "Error while liking songs on Spotify")
        # like dates are precise to the second, two batches must not share one or their order is lost
        time.sleep(1.1)
        # Spotify accepts or refuses the whole batch
        return [True] * len(track_ids)


    def remove(self, track_ids) -> list[bool]:
        """
        Returns whether each song was removed, in the same order
        """
        self._edit_library("DELETE", track_ids, "Error while removing liked songs from Spotify")
        return [True] * len(track_ids)


    def _edit_library(self, method, track_ids, error):
        # /me/tracks is removed for development mode apps
        uris = ",".join(f"spotify:track:{track_id}" for track_id in track_ids)
        response = self._request(method, "https://api.spotify.com/v1/me/library", params={"uris": uris})
        if (not response.ok):
            raise self._api_error(error, response)
