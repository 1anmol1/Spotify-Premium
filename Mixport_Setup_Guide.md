# Mixport • personal Spotify library PWA

Starting from zero? Give your coding AI the original blank ZIP and AI_SETUP_PROMPT.md. Do this before filling secrets. To set it up yourself follow the steps below. This is an independent, single-operator project. It has no public signup and no password recovery email.

## What you will need

- A Spotify account eligible to own a Personal Web API app. Spotify requires Premium for the app owner. It allows the owner plus up to five additional users on the allowlist. The listening accounts need authorization and endpoint access. Verify a Free listener with a connection check. A Premium trial is not a promise of developer access or continued eligibility.
- One always-on Python host with HTTPS and persistent storage. The included Render Blueprint is paid. Review the current service and disk charges before creating anything. Your phone is enough after deployment. No APK, additional Spotify client, extension, AI subscription or Python installation on your phone is required.
- A private GitHub repository for the Render route. The Python server does the work while your phone is closed. A static site alone cannot run this project. The URL becomes available after deployment.

## 1. Register with Spotify first

1. Open the [Spotify Developer Dashboard](https://developer.spotify.com/dashboard) with your eligible owner account. Choose **Create app**. Check eligibility before spending money on hosting.
2. Use the following values. Review Spotify’s terms and accept only if you agree.

| Field | Enter or select |
| --- | --- |
| App name | Mixport Personal Library |
| App description | I use this private app to copy my own saved music between authorized accounts and maintain my personal playlists. |
| Website | Leave blank if optional. Later enter the real service homepage. |
| Redirect URI for initial setup | http://127.0.0.1:8765/callback |
| API | Web API if offered |
| Tier | Personal |
| Privacy URL if requested | Your actual hosted HTTPS URL with /privacy appended. Do not enter someone else's URL. |

3. Save. Copy **Client ID** from the overview. The code uses PKCE. You do not need to reveal the Spotify Client Secret.
4. Open **User Management** beside **Basic Information**. The owner has access already. For each other account you own, enter the account name and exact Spotify email and select **Add user**. Keep source and destination authorized until transfer finishes.

## 2. Deploy once on Render

1. Extract the ZIP. At [GitHub](https://github.com/new) create a **private** repository named mixport-personal. Choose **Add file → Upload files** or open it in your coding IDE. Upload the extracted source tree, keeping web/ intact. At the repository root you should see app.py, hub.py, spotify_transfer.py, requirements.txt, render.yaml and web/. Include the tests, docs, .gitignore and .env.example. **Exclude .env, API.env, any other filled config, ZIPs and data files.** Browser upload can bypass .gitignore. Check the list before committing.
2. Open the [Render dashboard](https://dashboard.render.com). Select **New → Blueprint** and connect the private repository. Pick the branch. Use mixport-personal as the Blueprint name and render.yaml as the path. Paste the Spotify Client ID for SPOTIFY_CLIENT_ID.
3. Review Starter web service and 1 GB disk pricing. Proceed with **Deploy Blueprint** only if you agree. The service installs requirements.txt, runs python app.py and mounts /var/data. Keep one instance only. Wait for a live service and open its actual HTTPS address. The /health path should show ok.
4. Under **Service → Environment** privately reveal SYNC_ADMIN_PASSWORD. Save it in your password manager. Render generates SYNC_VAULT_SECRET separately. Keep that vault secret stable and private. Losing it makes the stored state unreadable. Never share it with an AI. The server uses Render's RENDER_EXTERNAL_URL automatically. You can override it with SYNC_PUBLIC_URL for your own HTTPS domain.
5. Return to **Spotify Developer Dashboard → your app → Basic Information → App details → Edit**. In **Redirect URIs** add your actual origin followed by /callback. For example, for https://my-service.onrender.com use https://my-service.onrender.com/callback with no extra slash. Replace the sample hostname. Save. Remove the temporary loopback entry once hosted sign-in works. Use one exact hostname for login and installation.
6. Read the app's /privacy page. Check your hosting provider's access logs and backup retention. Keep query strings such as OAuth codes out of all proxy logs. Limit who can read host backups, set appropriate retention and arrange removal when needed. Deleting live files does not necessarily purge provider snapshots.

## 3. Install on the phone and connect the old listener

1. Open the real HTTPS homepage in a regular browser tab. Sign in with **SYNC_ADMIN_PASSWORD** alone. The dashboard has no username. Only enter Spotify credentials on Spotify's own sign-in page.
2. Android Chrome offers **Install app** when eligible. Alternatively tap **⋮ → Add to Home screen → Install**. In iPhone Safari tap **Share → Add to Home Screen → Open as Web App** if shown, then **Add**. Menu wording varies by OS. You may need to sign in again in standalone mode.
3. Choose **Connect or switch Spotify account → Continue to Spotify**. Sign in as the **old listener**. Review Spotify's permissions. Check the displayed name and ID, then choose **Use this account**. Tap **Refresh status**. Choose **Check connection**. This reads the profile. It does not copy your library.
4. If Spotify opens the callback in another browser, sign into Mixport there within five minutes to finish confirmation, then reopen the installed app. If needed perform both authorizations from the same ordinary browser. The server is shared. Sign-in to the dashboard expires after 12 hours. Spotify may also require reauthorization.

## 4. Transfer to the new account

1. Keep both libraries idle while copying. Use **Connect or switch Spotify account** again. Sign in as the new listener, check its displayed ID, and press **Use this account**. If Spotify keeps choosing the old account, sign out of Spotify in the browser or use a private window and sign in to Mixport again.
2. Check **Current** and **Destination**. Use **Cancel destination** if incorrect. Staged access expires after 24 hours. **Transfer setup** starts a real, full transfer. It adds supported saves and follows, and creates private copies of your owned playlists. It preserves existing destination saves. Other people's playlists are saved by reference when accessible. Original dates, history, recommendations, Wrapped, folders, custom covers, local files, downloads, purchases, account plans and collaborator permissions do not transfer. Follows can affect what people see on Spotify.
3. Wait and use **Refresh status**. Spotify can reject inaccessible or region-restricted items. Partial changes remain on the destination. Retry the same transfer after correcting the issue. Cancellation does not undo any writes or guarantee reuse of earlier partial copies. Local or unavailable entries may require choosing **Finish without skipped items** and typing ACCEPT. Compare the libraries first.
4. On success the new listener becomes current, the old local connection is dropped and the temporary snapshot is cleared. Check the new library in Spotify. The actual old Spotify account remains intact. Revoke the old listener's access at [Spotify account apps](https://www.spotify.com/account/apps/) and remove its extra allowlist entry if appropriate. Never remove the required developer owner as a way to bypass Premium.
5. Make all future changes in the active Spotify account. The next transfer reads its current library, including subsequent playlist changes and new likes. No permanent independent backup exists. Do not lose access to that account before the next migration.

## 5. Organize likes and combine songs

Open **Liked Songs** in Mixport. Enter your own rules using the artist name as displayed by Spotify. For example, if an artist is called Example Band, these two rules put its tracks into both lists.

```text
Indie = Example Band
Rock = Example Band
Pop = Example Singer
```

Tap **Save rules & enable hourly checks**. A check starts immediately, followed by approximate hourly checks while the server runs. Rules ignore capitalization and match full artist names. A song may match multiple labels through its credited artists. Up to 25 custom labels are supported. Unmatched songs go to **Liked · Unclassified**. Blank rules put every accessible like in that list. Spotify's Personal artist response does not document genre tags. These categories are your own. No AI reads your Spotify content.

Test one like, then an unlike. Use **Sync now** after the previous job completes or wait for the next check. In Spotify, verify that a hand-made playlist still has the track. The private marked lists mirror current likes. Manual additions to these managed lists may be removed. Do not change their descriptions or make them public. Removing a rule can empty its managed playlist. **Pause hourly checks** leaves existing playlists in place. A failed check can turn automatic checks off. Fix the cause and explicitly re-enable them.

Use **Merge songs → Update Library mix** for an additive mix of current likes and owned playlists. It matches exact track IDs and skips episodes. Runs are manual, up to 10,000 distinct songs. It will not remove an unlike from this mix or from ordinary playlists. A different release of the same song can have a different ID.

## 6. Replace a developer app legitimately

Keep the same running service, disk, original environment Client ID and vault key. Set up another eligible Web API app with the same exact HTTPS callback and allow the receiving listener. A replacement is for genuine migration and cannot be used to bypass account restrictions, trial rules or rate limits.

1. With the existing app working, open **Change developer app**. Optionally choose **Prepare temporary snapshot** immediately before migration. The encrypted snapshot is usable for one hour. Its expiry is shown in UTC. An idle running worker normally deletes expired data within seconds. If offline it cleans up on restart. Long jobs can delay physical cleanup.
2. Enter the replacement Client ID. Choose **Authorize replacement app → Continue to Spotify** and authorize the receiving listener. Confirm **Use this account**. Check the destination ID and app suffix.
3. Tap **Transfer setup**. If the listener is the same, this changes only the local API connection. With a different listener it performs a fresh transfer. If the old app lost access and you already prepared a valid snapshot, use **Use temporary snapshot**. Changes after the snapshot will be missing. Without it you need working source access.
4. Verify the result in Spotify. Owner status, Premium and Spotify's approvals remain outside Mixport. The switch stores the active Client ID on the persistent disk. No automatic client rotation occurs.

## 7. Security, troubleshooting and leaving

- No software guarantees protection from suspension. Only use your own authorized accounts. Respect offer eligibility. Avoid artificial engagement, playback bots, unauthorized access and repeated retries. No new Spotify account, trial or subscription is created by this code.
- A 403 stops that job. Check the app owner’s Premium status, the listener allowlist, the tier and consent scopes. A 429 stops requests and persists a cooldown including Spotify’s Retry-After. Wait until it expires. Large collections may exceed quotas. There is no guarantee of completion for every library size.
- Check callback spelling and case for redirect errors. Reconnect the same listener after expiry. If you get a storage error stop making changes, check the mounted disk and original vault secret. Never run multiple processes against this disk.
- **Sign out of dashboard** ends the web session. **Pause hourly checks** pauses recurring work. **Disconnect & erase data** with ERASE removes the app's local connections, rules, snapshots and state. A non-personal cooldown may remain. It cannot reverse writes already sent. Also revoke access in Spotify, remove provider backups where applicable and delete any paid service and disk you no longer need to avoid ongoing charges.

## Optional self-hosting and offline tests

Use Python 3.12. Run these commands from the extracted directory. Use python3 instead of python if needed.

```sh
python -m venv .venv
# Windows PowerShell
.venv\Scripts\Activate.ps1
# On macOS or Linux use this instead
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
python -m unittest -v
# Optional with Node installed
node test_worker.cjs
```

For a private server behind a TLS reverse proxy, run **python setup_env.py** privately. It reads your Client ID and HTTPS origin and generates independent secrets in the local .env. It will not overwrite a modified file. Set SYNC_DATA_DIR to a protected writable persistent folder. Keep BIND_HOST=127.0.0.1 and PORT=10000 for a reverse proxy on the same machine. Forward the original Host header, preserve Origin, force HTTPS, hide callback queries from logs and block public access to the raw port. Run **python app.py** in one supervised process. Only runtime dependencies in requirements.txt are required on the host. Render users skip this manual setup. Plain HTTP on a phone cannot provide the secure cookies and PWA installation this build requires.

## Official references

- [Spotify apps and registration](https://developer.spotify.com/personal/documentation/web-api/concepts/apps) and [redirect URIs](https://developer.spotify.com/personal/documentation/web-api/concepts/redirect_uri)
- [Personal access](https://developer.spotify.com/personal/documentation/web-api/concepts/access-tiers) and [User Management](https://developer.spotify.com/personal/documentation/web-api/concepts/user-management)
- [Quotas](https://developer.spotify.com/personal/documentation/web-api/concepts/rate-limits-personal), [saving items](https://developer.spotify.com/personal/documentation/web-api/reference/save-library-items) and [artist response](https://developer.spotify.com/personal/documentation/web-api/reference/get-an-artist)
- [Developer Policy](https://developer.spotify.com/policy), [Developer Terms](https://developer.spotify.com/terms), [User Guidelines](https://www.spotify.com/in-en/legal/user-guidelines/) and [India offers](https://www.spotify.com/in-en/premium/)
- [Render Blueprints](https://render.com/docs/infrastructure-as-code) and [persistent disks](https://render.com/docs/disks)
