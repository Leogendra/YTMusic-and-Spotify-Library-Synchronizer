# YTMusic and Spotify Library Synchronizer

**YTMusic and Spotify Library Synchronizer** is a tool that allows you to sync your liked songs on Spotify with your library on YouTube Music. It supports synchronization in both directions and automatically checks for duplicates.

## Disclaimer
This project is based on the [ytmusicapi](https://ytmusicapi.readthedocs.io/) and [Spotify Web API](https://developer.spotify.com/documentation/web-api).  Due to the independent nature of the APIs used, the search functionality may not always be accurate. As a result, some songs might not be found or added during synchronization.

## **Installation and setup**

Python 3.10 or newer is required.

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
   ```
    The app uses the Authorization Code flow with PKCE.
   
2. Run the script `python main.py`. It creates an empty `tokens/headers.txt` file and waits.

3. Go to `https://music.youtube.com/` and log in with your account. Press `F12` to open the Developer Tools, go to the `Network` tab, and filter (at the top) with `/browse`. Refresh the page, or scroll down if no request shows, and pick a `browse` request with method `POST` and status `200`. Copy its request headers:
    - **Firefox**: right click on the request > `Copy Value` > `Copy Request Headers`.
    - **Chrome/Edge**: click on the request, then in `Headers` > `Request Headers`, select and copy everything from `accept` to the end of the section.

4. Paste them in `tokens/headers.txt`, save the file, and press Enter in the terminal. The script writes `tokens/browser.json` and deletes `headers.txt`. Both hold your session cookie, never share them.

5. The script then connects to your Spotify account: a Spotify page opens in your browser (its link is also printed in the terminal). Allow access, then press Enter in the terminal. If the page you are redirected to does not load (port 5500 already used, or browser on another computer), copy its full URL, starting with `http://127.0.0.1:5500/callback?code=`, and paste it in the terminal. A refresh token is stored so the script can renew access automatically.

6. You are now ready to use the synchronizer!

---

## **Usage**

1. **Run the script:**
    ```bash
    python main.py
    ```

1. **Choose in the menu:** the first run fetches both libraries and searches the missing songs, which can take a few minutes. The menu then shows how many songs are missing in each direction.
    ```
    Spotify: 727 songs, 2 unplayable   YTMusic: 796 songs   (fetched 2h ago)

    1. Spotify -> YTMusic   181 missing
    2. YTMusic -> Spotify   307 missing
    3. Both
    4. Refresh        (Fetch the libraries and new songs)
    5. Full refresh   (Fetch all songs again)
    6. Clean up       (Remove the songs that cannot be played anymore)
    7. Mirror         (Remove songs to match one library with another)
    8. Quit
    ```
    - **missing** includes the songs that were not found on the target platform, and the ones probably there already.
    - Options **1** and **2** open the review page of one direction, option **3** opens both in turn. Nothing is added before you confirm on the page.
    - Options **4** to **7** fetch the libraries again first.
    - Option **4** only searches the new songs, the other search results are kept for 7 days. Option **5** searches every missing song again.
    - Option **6** lists the songs that cannot be played anymore in your country, and removes them once you answer `y`. This cannot be undone. The songs that are only in that library are pointed out: once removed, they are not proposed to the other one anymore.
    - Option **7** is described in **Mirror a library** below.
    - `Ctrl+C` stops the search, the next run resumes it.

1. **Review the matches:** the page runs on your computer only, and the script waits for it. Its link is also printed in the terminal.
    - Songs are sorted in tabs:
        - **To check**: uncertain matches, and songs that are probably in both libraries already. Start here.
        - **Not found**: no close result, the best refused ones are listed.
        - **Sure**: same title, version and artists, durations within 1 second, or a match you already accepted.
        - **Not searched**: the search failed, choose the same direction again to retry.
    - Accepted matches are added even if you did not review them.
    - The buttons show their keyboard shortcut, the up and down arrows change the song.
    - **Add N songs** adds them, oldest first. **Close without adding** adds nothing.
    - Your choices are saved as you go, and remembered in both directions:
        - **Add this one** / **Same song**: the pair is not proposed again, unless you remove one of the two songs.
        - **None of them** / **Different songs**: these results are not added, and the song is searched again later.
        - **Never propose this song**: the song is left out from now on.

1. **Mirror a library:** use it when you clean one library by hand, to remove the same songs from the other one instead of adding them back.
    - Synchronize both directions (**3**) before you clean. Otherwise the songs you liked on one platform only are listed for removal too.
    - Choose **7**, then the library that is right. The page lists the songs that are only in the other one, newest first. Nothing is removed before you click **Remove N songs**.
        - **To remove**: the song exists on the other platform, but is not in your library there. You can mark the whole tab, or on Spotify all the songs liked at once (10 or more in the same minute).
        - **To check**: a close song, e.g. another version, is in the library that is right.
        - **Never synced**: the song was not found on the other platform, its search failed, or you refused it.
    - **Keep** and **Same song** are saved as you go. The marks for removal are lost if you close the page without removing.
    - The YTMusic songs that come from a saved album are left out, YTMusic only removes them with their album.
    - The script cannot undo a removal. If you like a song again, Spotify gives it a new like date.

1. **Generated files:**
    - `data/library_*.json`: your songs on each platform, oldest first.
    - `data/plan_to_*.json`: the songs missing from each platform, with their search results and a `status`: `pending`, `present`, `found`, `not_found`, `error`, `skipped` or `added`.
    - `data/searches.json`: the search results of the last 7 days, option **5** clears it.
    - `data/matches.json`: the pairs you accepted (`"same": true`) or refused (`"same": false`).
    - `data/skipped.json`: the songs to never propose.
    - `data/kept.json`: the songs you kept in **Mirror**.
    - `data/removed.json`: the songs removed with **6** or **7**, with the removal date.
    - To forget a choice, delete its entry from `matches.json`, `skipped.json` or `kept.json`, then refresh (**4**).

---

## **Troubleshooting**
If your YTMusic session has expired, the script says that YTMusic refused `tokens/browser.json` and asks for new headers. Follow the YTMusic setup steps above again.

If YTMusic still fails with new headers, YouTube may have changed its API. Update the dependencies with `pip install -U -r requirements.txt`.

---

## **Contributions**
Contributions are welcome! Feel free to open an issue or submit a pull request.