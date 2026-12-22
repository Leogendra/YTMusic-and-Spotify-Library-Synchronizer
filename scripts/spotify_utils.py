from scripts.utils import write_to_file, remove_parentesis, clean_name, are_strings_similar
import urllib.parse
import requests
import base64
import hashlib
import secrets
import time
import json

SCOPE = "user-library-read user-library-modify playlist-read-private"
TOKEN_PATH = "tokens/spotify_token.json"
BOLD = "\033[1m"
RED = "\033[91m"
GREEN = "\033[92m"
YELLOW = "\033[93m"
RESET = "\033[0m"




class SpotifyManager:
    def __init__(self, client_id, client_secret, redirect_uri):
        self.client_id = client_id
        self.client_secret = client_secret
        self.redirect_uri = redirect_uri
        self.token = None
        self.fetch_access_token()
        account_name = self._check_auth()
        print(f"Spotify token is valid ({account_name}).")


    def get_auth_url(self, scopes, code_challenge):
        scopes = urllib.parse.quote(scopes)
        return (
            "https://accounts.spotify.com/authorize"
            f"?client_id={self.client_id}"
            "&response_type=code"
            f"&redirect_uri={urllib.parse.quote(self.redirect_uri)}"
            f"&scope={scopes}"
            f"&code_challenge_method=S256"
            f"&code_challenge={code_challenge}"
        )


    def _generate_pkce_pair(self):
        verifier = secrets.token_urlsafe(64)
        challenge = hashlib.sha256(verifier.encode()).digest()
        challenge = base64.urlsafe_b64encode(challenge).decode().rstrip("=")
        return verifier, challenge


    def _parse_auth_code(self, raw_code):
        # accept a bare code, "code=...", or the full callback URL
        code = raw_code.strip()
        if "code=" in code:
            code = code.split("code=", 1)[1]
        return code.split("&", 1)[0]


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
        token_url = self.get_auth_url(SCOPE, code_challenge)
        print(f"{YELLOW}Visit this link, allow access, then paste the URL you are redirected to (or its code= value):{RESET}")
        print(token_url)
        code = self._parse_auth_code(input("code="))

        headers = {"Content-Type": "application/x-www-form-urlencoded"}
        data = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": self.redirect_uri,
            "code_verifier": code_verifier,
        }

        if self.client_secret:
            auth_str = f"{self.client_id}:{self.client_secret}"
            b64_auth_str = base64.b64encode(auth_str.encode()).decode()
            headers["Authorization"] = f"Basic {b64_auth_str}"
        else:
            data["client_id"] = self.client_id

        response = requests.post(
            "https://accounts.spotify.com/api/token", headers=headers, data=data
        )

        if response.status_code == 200:
            payload = response.json()
            self.token = payload["access_token"]
            token_data = {
                "access_token": self.token,
                "refresh_token": payload.get("refresh_token"),
                "expires_at": time.time() + payload.get("expires_in", 3600) - 60,
            }
            self._save_token_file(token_data)
        else:
            raise RuntimeError(
                f"Error while fetching access token: {response.status_code} {response.text}.\nPaste the full URL after allowing Spotify to connect to your account."
            )


    def _refresh_access_token(self, refresh_token):
        headers = {"Content-Type": "application/x-www-form-urlencoded"}
        data = {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
        }

        if self.client_secret:
            auth_str = f"{self.client_id}:{self.client_secret}"
            b64_auth_str = base64.b64encode(auth_str.encode()).decode()
            headers["Authorization"] = f"Basic {b64_auth_str}"
        else:
            data["client_id"] = self.client_id

        response = requests.post(
            "https://accounts.spotify.com/api/token", headers=headers, data=data
        )

        if response.status_code == 200:
            payload = response.json()
            self.token = payload["access_token"]
            token_data = {
                "access_token": self.token,
                "refresh_token": payload.get("refresh_token", refresh_token),
                "expires_at": time.time() + payload.get("expires_in", 3600) - 60,
            }
            self._save_token_file(token_data)
            return True

        print(f"Error while refreshing access token: {response.status_code}")
        return False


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


    def _check_auth(self):
        # a valid token can still be refused by the API, fail here rather than on the first sync call
        response = requests.get(
            "https://api.spotify.com/v1/me", headers={"Authorization": f"Bearer {self.token}"}
        )
        if response.status_code != 200:
            raise self._api_error("Spotify API access refused", response)
        user = response.json()
        return user.get("display_name") or user.get("id")


    def get_liked_songs(self):
        url = "https://api.spotify.com/v1/me/tracks"
        headers = {"Authorization": f"Bearer {self.token}"}
        liked_songs = []
        seen = set()

        while url:
            response = requests.get(url, headers=headers)
            if response.status_code == 200:
                data = response.json()
                for song in data["items"]:
                    name = song["track"]["name"]
                    artists = [artist["name"] for artist in song["track"]["artists"]]
                    key = (name, tuple(artists))

                    if (key not in seen):
                        seen.add(key)
                        liked_songs.append({
                            "name": name,
                            "artists": artists,
                        })
                url = data.get("next")
            else:
                raise self._api_error("Error while fetching liked songs", response)

        return liked_songs

    

    def get_music_to_add(self, spotify_songs, ytmusic_songs):
        """
        Returns a list of (tuples) songs to add to Spotify: (title, artist)
        """
        all_songs = []
        songs_to_add = []

        for trackYT in ytmusic_songs:
            titleYT = clean_name(remove_parentesis(trackYT["name"]).lower())
            artists_YT = [clean_name(artist.lower()) for artist in trackYT["artists"]]
            all_songs.append((titleYT, ", ".join(artists_YT)))

            if ((titleYT, artists_YT) not in songs_to_add):
                # Check if the song is already liked on YTMusic
                isNotLiked = True
                for trackSpotify in spotify_songs:
                    titleSpotify = clean_name(remove_parentesis(trackSpotify["name"]).lower())
                    artists_spotify = [clean_name(artist.lower()) for artist in trackSpotify["artists"]]

                    if are_strings_similar(f"{titleSpotify} - {' '.join(artists_spotify)}".lower(), f"{titleYT} - {' '.join(artists_YT)}".lower()):
                        isNotLiked = False
                        break

                if (isNotLiked):
                    songs_to_add.append((titleYT, artists_YT))
        
        write_to_file("data/tracks_ytmusic.txt", all_songs)

        return songs_to_add
    

    def search_on_spotify(self, track_name, artist_name):
        query = f"track:{track_name} artist:{artist_name}"
        url = f"https://api.spotify.com/v1/search?q={urllib.parse.quote(query)}&type=track&limit=1"
        headers = {"Authorization": f"Bearer {self.token}"}

        try:
            response = requests.get(url, headers=headers)
            if (response.status_code == 200):
                results = response.json().get("tracks", {}).get("items", [])
                if (results):
                    return results[0]["id"]
                
        except Exception as e:
            print(f"Error while searching on Spotify: {e}")

        return None


    def like_songs_on_spotify(self, track_ids):
        url = f"https://api.spotify.com/v1/me/tracks"
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
        }
        data = json.dumps({"ids": track_ids})

        response = requests.put(url, headers=headers, data=data)
        if (response.status_code == 200):
            print(f"{len(track_ids)} songs liked on Spotify.")
        else:
            print(f"Error while liking song on Spotify: {response.status_code}")
    

    def search_and_add(self, liked_songs):
        not_found = []
        found_songs = []

        for i, song in enumerate(liked_songs):
            trackName, track_artists = song
            print(f"[Spotify] {i+1}/{len(liked_songs)}: {trackName} - {track_artists[0]}", end=" ")
            track_id = self.search_on_spotify(trackName, track_artists[0])
            if track_id:
                print(f"{GREEN}Found!{RESET}")
                found_songs.append(track_id)
            else:
                print(f"{RED}Not found{RESET}")
                not_found.append(song)

        confirm = input("Press enter to add to Spotify: ")
        if (found_songs and (confirm == "")):
            for i in range(0, len(found_songs), 50):
                self.like_songs_on_spotify(found_songs[i:i+50])

        if (not_found):
            write_to_file("data/not_found_spotify.txt", not_found)