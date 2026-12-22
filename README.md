# YTMusic and Spotify Library Synchronizer

**YTMusic and Spotify Library Synchronizer** is a tool that allows you to sync your liked songs between Spotify and YouTube Music. It supports synchronization in both directions and automatically checks for duplicates.

## Disclaimer
This project is based on the [ytmusicapi](https://ytmusicapi.readthedocs.io/) and [Spotify Web API](https://developer.spotify.com/documentation/web-api).  Due to the independent nature of the APIs used, the search functionality may not always be accurate. As a result, some songs might not be found or added during synchronization.

## **Installation and setup**

1. Clone this repository

1. Install the dependencies:
   ```bash
   pip install -r requirements.txt
   ```

1. Obtain your Spotify API credentials by creating an application on the [Spotify Developer Dashboard](https://developer.spotify.com/dashboard/applications).

1. In your application settings, add `http://127.0.0.1:5500/callback` to your Redirect URIs (Settings > Edit > Redirect URIs).

1. Set up the environment variables for Spotify by creating `.env` file in the root directory:
   ```env
   SPOTIFY_CLIENT_ID=Your_Client_ID
   SPOTIFY_CLIENT_SECRET=Your_Client_Secret
   ```
    The app now uses the Authorization Code flow with PKCE. The `SPOTIFY_CLIENT_SECRET` can be omitted for public clients, but keeping it is fine for confidential clients.
   
1. To setup the connection to your YTMusic account, first run the script `python main.py`, it will generate a `browser.json` file in the `tokens/` directory.

1. To obtain your Cookie and Authorization, go to `https://music.youtube.com/` and log in with your account. Then press `F12` to open the Developer Tools, go to the `Network` tab, and filter (at the top) with `/browse`. Refresh the page and look for the `browse?ctoken=` request, click on it, and go to the `Request headers` section, and copy your `Cookie` and `Authorization` values into the `browser.json` file.

1. Run the script `python main.py` again to connect to your Spotify account.

1. An URL is generated. Open the URL in your browser, it should redirect you to another URL starting with `http://127.0.0.1:5500/callback?code=`. Copy the code after `?code=`, and paste it into the terminal. A refresh token is stored so the script can renew access automatically.

1. You are now ready to use the synchronizer!

---

## **Usage**

1. **Run the script:**
    ```bash
    python main.py
    ```

1. **Available options:**
    - Choose an option when prompted:
        - **1**: Sync Spotify likes to YTMusic library
        - **2**: Sync YTMusic library to Spotify likes
        - **3**: Sync in both directions.

    - Choose an option for retrieving the liked songs:
        - **1**: Retrieve songs from Spotify/YTMusic likes/library.
        - **2**: Resume the `data/plan_to_spotify.json`/`data/plan_to_ytmusic.json` plans from the last run.
  
    - Missing songs are searched on the target platform by title and artist, and the result is saved in a plan before anything is added. You are then asked to confirm. Press `enter` to add the found songs, oldest first, or anything else to cancel. You can edit the plan before confirming, or before resuming it with option **2**: set the `status` of an item to `"skipped"` to leave it out.

1. **Generated files:**
    - `data/library_*.json`: Liked songs on Spotify / library songs on YTMusic, oldest first, with id, album, duration and (Spotify only) added date.
    - `data/plan_to_*.json`: Songs missing from each platform, oldest first. Each item has a `status`:
        - `pending`: not searched yet (the run was interrupted).
        - `found`: a matching `candidate` was found, it will be added.
        - `not_found`: no search result matched.
        - `error`: the search or the add failed, see `error`. It is searched again when the plan is resumed.
        - `skipped`: set by hand, never added.
        - `added`: done, never added again.
    - `data/skipped.json`: Songs you set to `"skipped"`, by source platform and source song id, with title and artists. They are collected when a new plan replaces the old one (option **1**) and when the found songs are added. They are left out of every new plan from that platform, whatever the target. Entries are only added: to un-skip a song, delete its entry from this file. Setting it back to another status in a plan does not remove it.

---

## **Troubleshooting**
If you encounter the following error:
```
ytmusicapi.exceptions.YTMusicServerError: Server returned HTTP 401: Unauthorized.
You must be signed in to perform this operation.
```
Your YTMusic token must be invalid or expired. To fix this, update the `browser.json` file with the new `Cookie` and `Authorization` values.

---

## **Contributions**
Contributions are welcome! Feel free to open an issue or submit a pull request.