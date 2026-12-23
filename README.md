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
   SPOTIFY_CLIENT_SECRET=Your_Client_Secret
   ```
    The app now uses the Authorization Code flow with PKCE. The `SPOTIFY_CLIENT_SECRET` can be omitted for public clients, but keeping it is fine for confidential clients.
   
1. Run the script `python main.py`. It creates an empty `tokens/headers.txt` file and waits.

1. Go to `https://music.youtube.com/` and log in with your account. Press `F12` to open the Developer Tools, go to the `Network` tab, and filter (at the top) with `/browse`. Refresh the page, or scroll down if no request shows, and pick a `browse` request with method `POST` and status `200`. Copy its request headers:
    - **Firefox**: right click on the request > `Copy Value` > `Copy Request Headers`.
    - **Chrome/Edge**: click on the request, then in `Headers` > `Request Headers`, select and copy everything from `accept` to the end of the section.

1. Paste them in `tokens/headers.txt`, save the file, and press Enter in the terminal. The script writes `tokens/browser.json` and deletes `headers.txt`. Both hold your session cookie, never share them.

1. The script then connects to your Spotify account.

1. A Spotify page opens in your browser (its link is also printed in the terminal). Allow access, then press Enter in the terminal. If the page you are redirected to does not load (port 5500 already used, or browser on another computer), copy its full URL, starting with `http://127.0.0.1:5500/callback?code=`, and paste it in the terminal. A refresh token is stored so the script can renew access automatically.

1. You are now ready to use the synchronizer!

---

## **Usage**

1. **Run the script:**
    ```bash
    python main.py
    ```

1. **Choose in the menu:** the first run fetches both libraries and searches the missing songs in both directions, which can take a few minutes. Then the menu shows how many songs each direction has to add, and comes back after each choice.
    ```
    Spotify: 727 songs, 2 unplayable   YTMusic: 796 songs   (fetched 2h ago)

    1. Spotify -> YTMusic   181 missing
    2. YTMusic -> Spotify   307 missing
    3. Both
    4. Refresh        (fetch the libraries, search the new songs)
    5. Full refresh   (fetch the libraries, search all songs again)
    6. Clean up       (fetch the libraries, remove the songs that cannot be played anymore)
    7. Quit
    ```
    - **missing** counts the songs that are not in the target library. It includes the ones not found on the target platform, and the ones probably there already until you confirm them on the review page.
    - **1** and **2** open the review of one direction, or resume where you left off. **3** opens one review after the other.
    - **4** fetches the libraries again. Use it when you liked or removed songs since the displayed date. Your review choices are remembered, and the search results are kept for 7 days, so only the new songs are searched.
    - **5** does the same but forgets the search results, so every missing song is searched again.
    - **6** fetches the libraries too, then lists the songs that Spotify or YTMusic cannot play anymore in your country, and removes them from that platform once you answer `y`. This cannot be undone. The list tells the songs that are not in your other library: without the like, they will not be proposed there anymore.
    - The search can be stopped with `Ctrl+C`: what was already searched is kept, and the next run searches the rest before the menu.

    - Missing songs are searched on the target platform by title and artist (then in their album on YTMusic, whose song search leaves out many songs that have an official video), and nothing is added at this step. When you choose a direction, the script prints the details: **ready to add** (a match was found), **not found** (no result matched), **probably there already** (a close song is in the target library). A review page then opens in your browser, see below.

1. **Review the matches:** the page runs on your computer only, and the script waits for it. Its link is also printed in the terminal.
    - Songs are sorted in tabs:
        - **To check**: matches accepted without being identical, then results refused by a single criterion, then songs already in both libraries but not identical. Start here.
        - **Not found**: no close result. The best refused ones are still listed.
        - **Sure**: same title, version and artists, durations within 1 second, or a match you accepted in an earlier review.
        - **Not searched**: the search failed. Choose the same direction again to retry.
    - Each pair shows the title, artists, duration and album comparison. The criteria that refused it are in red, and the words that differ are highlighted. A heart shows on which platform the song is already liked (a song in your YTMusic library counts as liked), hover it for the date on Spotify.
    - Accepted matches are added unless you change them, even if you did not review them.
    - Shortcuts: `A` add this one, `R` none of them, `S` never propose this song, `U` undo, `1` to `5` view another result, `O` / `P` listen to the source / the result, up and down arrows to move.
    - For a song already in both libraries, `A` means **Same song** and `R` means **Different songs**. Nothing is added right away: a different song is searched the next time you choose this direction in the menu.
    - **Add N songs** adds them, oldest first. **Close without adding** adds nothing. Every choice is saved as you go: choose the same direction again to resume where you left off.
    - Your choices are also remembered for the next plans, in both directions. **Add this one** means that the two songs are the same: neither is proposed again while both are in your libraries. If you remove one of them, it is proposed again under **Sure**, use **Never propose this song** to stop it. **None of them** refuses all the listed results: they are never added by default again, but stay listed under **Not found**. The song is searched again in the plans made more than 7 days later, in case a better result appears.

1. **Generated files:**
    - `data/library_*.json`: Liked songs on Spotify / library songs on YTMusic, oldest first, with id, album, duration, (Spotify only) added date, and `playable`, `false` when the platform cannot play the song anymore.
    - `data/plan_to_*.json`: Songs missing from each platform, oldest first, then the ones already there but to check (`in_library`). Each item has a `status`:
        - `pending`: not searched yet (the search was interrupted, or you chose "Different songs").
        - `present`: probably in the library already, nothing to add.
        - `found`: the result number `selected` (from 0) of `candidates` will be added.
        - `not_found`: no search result matched, or you refused them all.
        - `error`: the search or the add failed, see `error`. It is searched again the next time you choose this direction.
        - `skipped`: set with "Never propose this song", never added.
        - `added`: done, never added again.
    - `data/matches.json`: Pairs you accepted (`"same": true`) or refused (`"same": false`) on the review page. To forget a choice, use Undo on the page, make another choice, or delete its entry from this file.
    - `data/searches.json`: Search results of the last 7 days, by target platform and source song id. The script manages it, use **5** in the menu to clear it.
    - `data/skipped.json`: Songs you chose to never propose, by source platform and source song id, with title and artists. They are left out of every new plan from that platform, whatever the target. To propose a song again, use Undo or make another choice on the page, or delete its entry from this file, then refresh (**4**).

---

## **Troubleshooting**
If your YTMusic session has expired, the script says that YTMusic refused `tokens/browser.json` and asks for new headers. Follow the YTMusic setup steps above again.

If YTMusic still fails with new headers, YouTube may have changed its API. Update the dependencies with `pip install -U -r requirements.txt`.

---

## **Contributions**
Contributions are welcome! Feel free to open an issue or submit a pull request.