"""Spotify Web API client and personal library operations. No browser automation."""
from collections import Counter
import base64, hashlib, json, os, re, secrets, tempfile, time
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

API = "https://api.spotify.com/v1"
REDIRECT = "http://127.0.0.1:8765/callback"
SETTINGS = Path("/var/data/mixport")
READ = "user-read-private user-read-email streaming user-library-read user-follow-read playlist-read-private playlist-read-collaborative user-top-read user-read-recently-played user-read-currently-playing user-read-playback-state user-modify-playback-state user-read-playback-position"
WRITE = READ + " user-library-modify user-follow-modify playlist-modify-public playlist-modify-private"
KINDS = {"track": "tracks", "album": "albums", "show": "shows", "episode": "episodes", "artist": "following"}
def persist(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", delete=False) as f:
        try:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            Path(f.name).unlink(missing_ok=True)
            raise
    os.replace(f.name, path)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


class MongoState:
    """Persist encrypted vault and cooldown documents in MongoDB."""

    def __init__(self, uri, collection=None, db_name="mixport"):
        if collection is None:
            from pymongo import MongoClient
            client = MongoClient(uri, serverSelectionTimeoutMS=10000)
            collection = client.get_default_database(default=db_name)["state"]
        self.col = collection

    def exists(self, key):
        return self.col.find_one({"_id": key}, {"_id": 1}) is not None

    def read(self, key):
        doc = self.col.find_one({"_id": key}, {"data": 1})
        if not doc:
            raise FileNotFoundError(key)
        return doc["data"]

    def persist(self, key, data):
        self.col.update_one({"_id": key}, {"$set": {"data": data}}, upsert=True)

    def remove(self, key):
        self.col.delete_one({"_id": key})


class ApiError(RuntimeError):
    def __init__(self, status, message):
        self.status = status
        super().__init__(f"Spotify {status}: {message}")


class SignInNeeded(RuntimeError):
    pass



class StopSync(RuntimeError):
    pass


class Gate:
    """One request stream, including the token endpoint, for this installation."""
    def __init__(self, path, store=None):
        self.lock = RLock()
        self.path = path
        self.store = store
        self.key = path.name
        if store is not None:
            self.until = store.read(self.key) if store.exists(self.key) else 0
        else:
            self.until = read(path) if path.exists() else 0
        self.next = 0
        self.cancelled = False
        self.calls = []
        self.total_calls = 0

    def _prune_calls_locked(self, now_m):
        cutoff = now_m - 300.0
        if self.calls and self.calls[0] < cutoff:
            self.calls = [t for t in self.calls if t >= cutoff]

    def usage_stats(self):
        with self.lock:
            now_m = time.monotonic()
            now_t = time.time()
            self._clear_expired_locked()
            self._prune_calls_locked(now_m)
            calls_30s = sum(1 for t in self.calls if t >= now_m - 30.0)
            calls_5m = len(self.calls)
            rate_per_min = round(max(calls_30s * 2.0, calls_5m / 5.0), 1)
            if self.until > now_t:
                stamp = datetime.fromtimestamp(self.until, timezone.utc).strftime("%d %b %H:%M:%S UTC")
                rem = max(int(self.until - now_t), 1)
                hrs, rem_m = divmod(rem, 3600)
                mins, secs = divmod(rem_m, 60)
                rel = f"{hrs}h {mins}m" if hrs else (f"{mins}m {secs}s" if mins else f"{secs}s")
                return {
                    "calls_30s": calls_30s, "calls_5m": calls_5m, "rate_per_min": rate_per_min,
                    "total_calls": self.total_calls, "status": "limited", "eta_seconds": rem,
                    "cooldown_ts": int(self.until),
                    "predicted_limit_at": stamp, "prediction": f"Rate-limited · {rel} left ({stamp})",
                }
            if calls_30s == 0 and calls_5m < 5:
                return {
                    "calls_30s": calls_30s, "calls_5m": calls_5m, "rate_per_min": rate_per_min,
                    "total_calls": self.total_calls, "status": "ok", "eta_seconds": None,
                    "predicted_limit_at": "", "prediction": "Low usage · >60m safe",
                }
            rate_per_sec = max(calls_30s / 30.0, calls_5m / 300.0, 0.02)
            headroom = max(75 - calls_30s, 1)
            eta_sec = int(headroom / rate_per_sec)
            pred_utc = datetime.fromtimestamp(now_t + eta_sec, timezone.utc).strftime("%H:%M:%S UTC")
            if eta_sec < 120:
                return {
                    "calls_30s": calls_30s, "calls_5m": calls_5m, "rate_per_min": rate_per_min,
                    "total_calls": self.total_calls, "status": "warn", "eta_seconds": eta_sec,
                    "predicted_limit_at": pred_utc, "prediction": f"High pace ({calls_30s}/30s) · limit ~{eta_sec}s ({pred_utc})",
                }
            if eta_sec < 1800:
                return {
                    "calls_30s": calls_30s, "calls_5m": calls_5m, "rate_per_min": rate_per_min,
                    "total_calls": self.total_calls, "status": "warn", "eta_seconds": eta_sec,
                    "predicted_limit_at": pred_utc, "prediction": f"Moderate pace ({rate_per_min}/m) · limit ~{max(eta_sec // 60, 1)}m ({pred_utc})",
                }
            return {
                "calls_30s": calls_30s, "calls_5m": calls_5m, "rate_per_min": rate_per_min,
                "total_calls": self.total_calls, "status": "ok", "eta_seconds": eta_sec,
                "predicted_limit_at": "", "prediction": f"Safe pace ({rate_per_min}/m) · >30m safe",
            }

    def _clear_expired_locked(self):
        if self.until and self.until <= time.time():
            self.until = 0
            try:
                if self.store is not None:
                    self.store.persist(self.key, 0)
                else:
                    persist(self.path, 0)
            except Exception:
                pass

    def reset(self):
        with self.lock:
            self.until = 0
            self.calls = []
            try:
                if self.store is not None:
                    self.store.persist(self.key, 0)
                else:
                    persist(self.path, 0)
            except Exception:
                pass

    def check(self):
        if self.cancelled:
            raise StopSync("Disconnecting.")
        if self.until and self.until <= time.time():
            with self.lock:
                self._clear_expired_locked()
        if self.until > time.time():
            stamp = datetime.fromtimestamp(self.until, timezone.utc).strftime("%d %b %H:%M:%S UTC")
            raise StopSync("Spotify request limit. Wait until " + stamp + " before retrying.")

    def request(self, req, timeout=40):
        with self.lock:
            self.check()
            time.sleep(max(0, self.next - time.monotonic()))
            self.check()
            now_m = time.monotonic()
            self._prune_calls_locked(now_m)
            calls_30s = sum(1 for t in self.calls if t >= now_m - 30.0)
            gap = 1.2 if calls_30s >= 55 else (0.6 if calls_30s >= 35 else 0.15)
            self.next = time.monotonic() + gap
            self.calls.append(now_m)
            self.total_calls += 1
            try:
                with urlopen(req, timeout=timeout) as response:
                    raw = response.read()
                    return json.loads(raw) if raw.strip() else None
            except HTTPError as e:
                if e.code == 429:
                    raw = e.read()
                    header = e.headers.get("Retry-After", "")
                    seconds = int(header) if header.isdigit() else 15
                    self.until = time.time() + max(seconds, 3600 if b"QUOTA_EXCEEDED" in raw else 5)
                    if self.store is not None:
                        self.store.persist(self.key, self.until)
                    else:
                        persist(self.path, self.until)
                    self.check()
                if e.code == 403:
                    raise StopSync("Spotify denied access (403). Check Premium, permissions, tier and User Management before retrying.") from None
                raise


GATE = None


def exchange(data):
    req = Request("https://accounts.spotify.com/api/token", data=urlencode(data).encode())
    try:
        return GATE.request(req)
    except HTTPError as error:
        raise SignInNeeded("Spotify sign-in failed or expired. Check the app settings and reconnect.") from None


class Spotify:
    def __init__(self, client, tokens, rotate=None):
        self.rotate = rotate
        self.client = client
        self._get_cache = {}
        self.update(tokens)

    def update(self, tokens):
        self.access = tokens["access_token"]
        if "refresh_token" in tokens:
            self.refresh = tokens["refresh_token"]
            if self.rotate:
                self.rotate(self.refresh)
        self.expires = time.monotonic() + tokens["expires_in"] - 60

    def call(self, method, path, body=None):
        url = API + path if path.startswith("/") else path
        if not url.startswith(API + "/"):
            raise ValueError("Unexpected Spotify page address")
        if method != "GET":
            self._get_cache.clear()
        elif (any(path.startswith(p) for p in ("/me?", "/me/playlists", "/me/tracks", "/me/player")) or path == "/me"
              or ("/playlists/" in path and "fields=" in path)):
            cached = self._get_cache.get(url)
            if cached and cached[0] > time.monotonic():
                return cached[1]
        refreshed = False
        for attempt in range(2):
            if time.monotonic() >= self.expires:
                self.update(exchange({"grant_type": "refresh_token", "refresh_token": self.refresh,
                                      "client_id": self.client}))
            req = Request(url, method=method, data=None if body is None else json.dumps(body).encode(),
                          headers={"Authorization": "Bearer " + self.access, "Content-Type": "application/json"})

            try:
                res = GATE.request(req)
                if method == "GET" and (any(path.startswith(p) for p in ("/me?", "/me/playlists", "/me/tracks", "/me/player")) or path == "/me"
                                        or ("/playlists/" in path and "fields=" in path)):
                    self._get_cache[url] = (time.monotonic() + 45.0, res)
                return res
            except HTTPError as e:
                if e.code == 401:
                    if refreshed:
                        raise SignInNeeded("Authorization failed twice. Reconnect.") from None
                    self.expires = 0
                    refreshed = True
                    continue
                raise ApiError(e.code, "Request failed. Check the library and permissions before retrying.") from None


def auth_url(client, scope):
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    state = secrets.token_urlsafe(32)
    query = urlencode({"response_type": "code", "client_id": client, "redirect_uri": REDIRECT,
                       "scope": scope, "state": state, "code_challenge": challenge,
                       "code_challenge_method": "S256", "show_dialog": "true"})
    url = "https://accounts.spotify.com/authorize?" + query
    return state, verifier, url


def pages(api, path, wrapper=None):
    seen = set()
    while path:
        if path in seen:
            raise RuntimeError("Spotify returned a repeated page.")
        seen.add(path)
        response = api.call("GET", path)
        page = response[wrapper] if wrapper else response
        if not isinstance(page.get("items"),list) or "next" not in page:
            raise StopSync("Incomplete Spotify page. Retry later.")
        yield from page["items"]
        path = page["next"]


def playlist_rows(api, pid):
    return pages(api, f"/playlists/{pid}/items?limit=50&additional_types=track,episode")


def item_uri(row, types):
    if not row or row.get("is_local"):
        return None
    uri = row.get("uri", "")
    if any(re.fullmatch("spotify:" + kind + ":[a-zA-Z0-9]+", uri or "") for kind in types):
        return uri
    return None


def entry(row):
    return (row or {}).get("item") or (row or {}).get("track") or {}


def identity(profile):
    return profile.get("account_id") or profile["id"]


def describe(profile):
    email = (profile.get("email") or "").strip()
    name = (profile.get("display_name") or "").strip()
    return email or name or "Spotify user"


def cover_url(obj):
    for img in (obj or {}).get("images") or []:
        url = (img or {}).get("url") or ""
        if url.startswith("https://"):
            return url
    return ""


def format_duration(ms):
    sec = max(0, int((ms or 0) // 1000))
    return f"{sec // 60}:{sec % 60:02d}"


def track_card(song, added_at=""):
    uri = item_uri(song, ["track", "episode"])
    if not uri:
        return None
    artists = [((a or {}).get("name") or "").strip() for a in (song.get("artists") or []) if (a or {}).get("name")]
    if not artists and (song.get("show") or {}).get("name"):
        artists = [song["show"]["name"]]
    album = (song.get("album") or song.get("show") or {})
    return {
        "uri": uri,
        "name": (song.get("name") or "Track")[:80],
        "artists": ", ".join(artists)[:90] or "Unknown artist",
        "artist": (artists[0] if artists else "Unknown artist")[:60],
        "album": (album.get("name") or "")[:60],
        "cover": cover_url(album) or cover_url(song),
        "added_at": (added_at or "")[:10],
        "duration": format_duration(song.get("duration_ms")),
        "duration_ms": int(song.get("duration_ms") or 0),
    }


_TAG_PARENS = re.compile(
    r"\s*[\(\[](?:feat\.?|ft\.?|with|remaster(?:ed)?|slowed|reverb|sped\s*up|acoustic|live|radio\s*edit|version|from\s+[^\)\]]+|deluxe|explicit|clean)[^\)\]]*[\)\]]",
    re.IGNORECASE,
)
_TAG_DASH = re.compile(
    r"\s+-\s+(?:remaster(?:ed)?|slowed|reverb|sped\s*up|acoustic|live|radio\s*edit|instrumental|remix|lofi|lo-fi).*$",
    re.IGNORECASE,
)


def _normalize_song_title(name):
    raw = (name or "").strip()
    cleaned = _TAG_DASH.sub("", _TAG_PARENS.sub("", raw))
    cleaned = re.sub(r"[^a-z0-9]+", " ", cleaned.casefold()).strip()
    return cleaned or raw.casefold()


def annotate_playlist_tracks(rows):
    """Annotate exact duplicate songs and detect identical copies added by different users."""
    entries = []
    seen_uris, seen_exact = set(), set()
    sig_users = {}
    for row in rows or []:
        card = track_card(entry(row), (row or {}).get("added_at", ""))
        if not card:
            continue
        added_by = (((row or {}).get("added_by") or {}).get("id") or "").strip()
        card["added_by"] = added_by
        exact = (card["name"].casefold(), card["artist"].casefold())
        is_exact_dup = (card["uri"] in seen_uris) or (exact in seen_exact)
        card["duplicate"] = is_exact_dup
        card["dup_kind"] = "exact" if is_exact_dup else ""
        if added_by:
            sig_users.setdefault(exact, set()).add(added_by)
        seen_uris.add(card["uri"])
        seen_exact.add(exact)
        entries.append((card, exact))

    cards = []
    diff_users_all = set()
    dup_count = 0
    diff_user_dups = 0
    for card, exact in entries:
        users = sig_users.get(exact, set())
        diff_list = sorted(users) if len(users) > 1 else []
        card["diff_users"] = diff_list
        if card["duplicate"]:
            dup_count += 1
            if diff_list:
                diff_user_dups += 1
                diff_users_all.update(diff_list)
        elif diff_list:
            diff_users_all.update(diff_list)
        cards.append(card)
    return cards, {"dup_count": dup_count, "diff_user_dups": diff_user_dups, "diff_user_names": sorted(diff_users_all)}


def preview_library(api, profile, limit=50, playlist_items=15, prev_cache=None):
    """Fetch cover art, counts, and playlist tracks, reusing unchanged snapshot_id caches to minimize API calls."""
    old_by_id = {pl.get("id"): pl for pl in ((prev_cache or {}).get("playlists") or []) if pl and pl.get("id")}
    playlists = []
    res_p = api.call("GET", f"/me/playlists?limit={limit}") or {}
    loaded = 0
    for p in res_p.get("items") or []:
        if not p or not p.get("id"):
            continue
        owner = p.get("owner") or {}
        owner_id = owner.get("id", "")
        meta = p.get("items") or p.get("tracks") or {}
        snap_id = p.get("snapshot_id") or ""
        cached_pl = old_by_id.get(p["id"])
        if (cached_pl and snap_id and cached_pl.get("snapshot_id") == snap_id
                and cached_pl.get("tracks") is not None):
            pl_tracks = cached_pl.get("tracks") or []
            dup_summary = {
                "dup_count": cached_pl.get("dup_count", 0),
                "diff_user_dups": cached_pl.get("diff_user_dups", 0),
                "diff_user_names": cached_pl.get("diff_user_names") or [],
            }
        else:
            pl_tracks = []
            dup_summary = {"dup_count": 0, "diff_user_dups": 0, "diff_user_names": []}
            if loaded < playlist_items and (owner_id == profile["id"] or p.get("collaborative")):
                loaded += 1
                try:
                    rows = api.call("GET", f"/playlists/{p['id']}/items?limit=25&additional_types=track,episode") or {}
                    pl_tracks, dup_summary = annotate_playlist_tracks(rows.get("items") or [])
                except Exception:
                    pass
        playlists.append({
            "id": p["id"],
            "uri": p.get("uri") or ("spotify:playlist:" + p["id"]),
            "snapshot_id": snap_id,
            "name": (p.get("name") or "Playlist")[:60],
            "cover": cover_url(p),
            "owned": owner_id == profile["id"],
            "owner_name": (owner.get("display_name") or owner_id or "Spotify")[:40],
            "count": meta.get("total") if isinstance(meta, dict) else len(pl_tracks),
            "tracks": pl_tracks,
            "dup_count": dup_summary["dup_count"],
            "diff_user_dups": dup_summary["diff_user_dups"],
            "diff_user_names": dup_summary["diff_user_names"],
        })
    tracks = []
    res_t = api.call("GET", f"/me/tracks?limit={limit}") or {}
    for row in res_t.get("items") or []:
        card = track_card((row or {}).get("track") or {}, (row or {}).get("added_at", ""))
        if card:
            tracks.append(card)
    likes_total = res_t.get("total") if isinstance(res_t.get("total"), int) else len(tracks)
    return {"playlists": playlists, "tracks": tracks, "liked": tracks, "likes_total": likes_total}


def batches(items, size):
    for i in range(0, len(items), size):
        yield items[i:i + size]


def append_missing(existing, incoming):
    """Keep manual edits and repeated tracks; append only missing occurrences."""
    counts = Counter(existing)
    result = list(existing)
    for uri in incoming:
        if counts[uri]:
            counts[uri] -= 1
        else:
            result.append(uri)
    return result



def scan(api, profile, prefix, progress=None):
    """Use only the latest complete source read. Fail closed on incomplete pages."""
    saved = {}
    owned = []
    skipped = 0
    kinds = list(KINDS.items())
    for idx, (kind, endpoint) in enumerate(kinds, 1):
        if progress:
            progress(5 + int(idx * 20 / len(kinds)), f"Reading saved {endpoint}…", idx, len(kinds))
        path = f"/me/{endpoint}?limit=50" + ("&type=artist" if kind == "artist" else "")
        try:
            for row in pages(api, path, "artists" if kind == "artist" else None):
                uri = item_uri((row or {}).get(kind, row), [kind])
                if uri:
                    saved[uri] = None
                else:
                    skipped += 1
        except ApiError:
            if kind == "track":
                raise
            skipped += 1
    all_playlists = list(pages(api, "/me/playlists?limit=50"))
    total_pl = max(len(all_playlists), 1)
    for idx, p in enumerate(all_playlists, 1):
        if not p or not item_uri(p, ["playlist"]) or not (p.get("owner") or {}).get("id"):
            raise StopSync("A playlist could not be identified. Check the source account.")
        if p["owner"]["id"] != profile["id"]:
            saved[p["uri"]] = None
            continue
        if (p.get("description") or "").startswith(prefix):
            continue
        if progress:
            progress(25 + int(idx * 20 / total_pl), f"Reading playlist {idx}/{len(all_playlists)}…", idx, len(all_playlists))
        contents = []
        for row in playlist_rows(api, p["id"]):
            uri = item_uri(entry(row), ["track", "episode"])
            if uri and not row.get("is_local"):
                contents.append(uri)
            else:
                skipped += 1
        latest = api.call("GET", f"/playlists/{p['id']}?fields=snapshot_id")
        if p.get("snapshot_id") and latest["snapshot_id"] != p["snapshot_id"]:
            raise StopSync("A playlist changed during the read. Please retry while it is idle.")
        owned.append({"id": p["id"], "name": p["name"], "description": p.get("description") or "",
                      "public": False, "uris": contents})
    return {"saved": list(saved), "owned": owned, "skipped": skipped}


def deliver(api, profile, snap, source, mapping, commit, progress=None, merge_conflicts=False):
    saved_batches = list(batches(snap["saved"], 40))
    total_steps = max(len(saved_batches) + len(snap["owned"]), 1)
    step = 0
    for group in saved_batches:
        step += 1
        if progress:
            progress(45 + int(step * 50 / total_steps), f"Syncing saves & follows ({step}/{total_steps})…", step, total_steps)
        def check():
            flags = api.call("GET", "/me/library/contains?" + urlencode({"uris": ",".join(group)}))
            if not isinstance(flags, list) or len(flags) != len(group):
                raise StopSync("Incomplete verification. Source retained.")
            return [uri for uri, flag in zip(group, flags) if flag is not True]
        missing = check()
        if missing:
            api.call("PUT", "/me/library?" + urlencode({"uris": ",".join(missing)}))
            if check():
                raise StopSync("Some saves could not be verified. Source retained.")
    destinations = [p for p in pages(api, "/me/playlists?limit=50") if p and p.get("owner")]
    for p in snap["owned"]:
        step += 1
        if progress:
            progress(45 + int(step * 50 / total_steps), f"Copying playlist: {p['name'][:28]}…", step, total_steps)
        copy_playlist(api, p, profile, source, destinations, mapping, commit, additive=True, merge_conflicts=merge_conflicts)


def copy_playlist(api, p, profile, source, destinations, mapping, commit, additive=False, merge_conflicts=False):
    key = p["id"]
    digest = hashlib.sha256((source + "/" + key).encode()).hexdigest()[:24]
    marker = "Mixport copy " + digest
    pid = mapping.get(key)
    if not pid:
        matches = [x["id"] for x in destinations if x.get("description") == marker
                   and x["owner"]["id"] == profile["id"]]
        if len(matches) > 1:
            raise StopSync("Multiple unfinished copies found. Review them before resuming.")
        if matches:
            pid = matches[0]
        elif merge_conflicts:
            norm_name = (p.get("name") or "").strip().casefold()
            same_name = [x["id"] for x in destinations if (x.get("name") or "").strip().casefold() == norm_name
                         and (x.get("owner") or {}).get("id") == profile["id"]]
            if same_name:
                pid = same_name[0]
                mapping[key] = pid
                commit()
                current = [entry(row).get("uri") for row in playlist_rows(api, pid)]
                existing_set = set(u for u in current if u)
                missing = [u for u in p["uris"] if u not in existing_set]
                for group in batches(missing, 100):
                    api.call("POST", f"/playlists/{pid}/items", {"uris": group})
                return pid
            created = api.call("POST", "/me/playlists", {"name": p["name"], "description": marker, "public": False})
            pid = created["id"]
        else:
            created = api.call("POST", "/me/playlists", {"name": p["name"], "description": marker, "public": False})
            pid = created["id"]
        mapping[key] = pid
        commit()
    target = api.call("GET", f"/playlists/{pid}?fields=owner(id),description,public")
    if target.get("public") is not False:
        raise StopSync("A destination copy is no longer private. Review its visibility.")
    if target["owner"]["id"] != profile["id"]:
        raise StopSync("Destination playlist ownership changed.")
    current = [entry(row).get("uri") for row in playlist_rows(api, pid)]
    desired = append_missing(current, p["uris"]) if additive else p["uris"]
    if current != desired[:len(current)]:
        raise StopSync("Destination contents differ from the backup. Existing edits were preserved.")
    for group in batches(desired[len(current):], 100):
        api.call("POST", f"/playlists/{pid}/items", {"uris": group})
    if len(current) != len(desired):
        actual = [entry(row).get("uri") for row in playlist_rows(api, pid)]
        if actual != desired:
            raise StopSync("Spotify returned a different item or order on verification.")
    if target.get("description") == marker:
        api.call("PUT", f"/playlists/{pid}", {"description": p["description"], "public": p["public"]})
    return pid



BUILTIN_GENRES = {
    "Bollywood": {
        "arijit singh", "shreya ghoshal", "badshah", "pritam", "sachin-jigar", "shashwat sachdev",
        "vishal-shekhar", "atif aslam", "sunidhi chauhan", "sonu nigam", "neha kakkar", "armaan malik",
        "jubin nautiyal", "amit trivedi", "a.r. rahman", "darshan raval", "tanishk bagchi",
        "vishal mishra", "sachet-parampara", "mithoon", "b praak", "yo yo honey singh", "honey singh",
        "king", "aditya rikhari", "sharvi yadav", "hiten", "madhubanti bagchi", "kk", "mohit chauhan",
        "shaan", "udit narayan", "alka yagnik", "kumar sanu", "tulsi kumar", "asees kaur",
    },
    "Punjabi": {
        "diljit dosanjh", "karan aujla", "ap dhillon", "sidhu moose wala", "shubh", "gurdas maan",
        "harrdy sandhu", "guru randhawa", "ammy virk", "gippy grewal", "parmish verma",
        "garry sandhu", "babbu maan", "gurinder gill", "talwiinder",
    },
    "Rap": {
        "divine", "eminem", "drake", "kendrick lamar", "travis scott", "kanye west", "j. cole",
        "future", "metro boomin", "21 savage", "kr$na", "seedhe maut", "raftaar", "ikka",
        "mc stan", "emiway bantai", "lil baby", "post malone", "50 cent", "snoop dogg", "ice cube",
    },
    "Pop": {
        "taylor swift", "justin bieber", "the weeknd", "dua lipa", "ariana grande", "billie eilish",
        "ed sheeran", "bruno mars", "harry styles", "olivia rodrigo", "sabrina carpenter",
        "katy perry", "rihanna", "shawn mendes", "boney m.", "sia", "adele", "charlie puth",
        "lady gaga", "selena gomez", "camila cabello", "katseye",
    },
    "Phonk": {
        "tokyophile", "kordhell", "dvrst", "interworld",
    },
    "Electronic": {
        "alan walker", "marshmello", "calvin harris", "david guetta", "avicii", "martin garrix",
        "kygo", "zedd", "skrillex", "fred again..", "daft punk", "the chainsmokers",
    },
    "Indie": {
        "prateek kuhad", "anuv jain", "the local train", "when chai met toast", "ritviz",
        "zaeden", "tame impala", "arctic monkeys", "cigarettes after sex", "mitski", "phoebe bridgers",
    },
    "Rock": {
        "coldplay", "imagine dragons", "linkin park", "queen", "nirvana", "metallica",
        "ac/dc", "green day", "foo fighters", "radiohead", "onerepublic", "the beatles",
    },
    "Soul": {
        "sza", "frank ocean", "khalid", "daniel caesar", "h.e.r.", "brent faiyaz",
        "summer walker", "bryson tiller", "the kid laroi", "doja cat",
    },
}
_ARTIST_TO_GENRE = {}
for _genre, _artists in BUILTIN_GENRES.items():
    for _artist in _artists:
        _ARTIST_TO_GENRE.setdefault(_artist, set()).add(_genre)

GENRE_KEYWORDS = {
    "Bollywood": ("bollywood", "hindi", "desi", "filmi"),
    "Punjabi": ("punjabi", "panjabi", "bhangra"),
    "Rap": ("rap", "hiphop", "hip-hop", "hip hop", "trap", "drill"),
    "Pop": ("pop", "synthpop", "dancepop"),
    "Kpop": ("kpop", "k-pop"),
    "Phonk": ("phonk", "montagem", "ritmado"),
    "Electronic": ("edm", "electronic", "house", "techno", "trance", "dubstep", "synthwave", "dance"),
    "Indie": ("indie", "alternative"),
    "Rock": ("rock", "punk", "grunge"),
    "Soul": ("soul", "r&b", "rnb"),
    "Lofi": ("lofi", "lo-fi"),
    "Romantic": ("romantic", "romance", "love"),
    "Sad": ("sad", "heartbreak"),
    "Workout": ("workout", "gym", "fitness"),
    "Party": ("party", "club", "banger"),
    "Chill": ("chill", "vibes", "relax"),
    "Jazz": ("jazz",),
    "Metal": ("metal",),
    "Classical": ("classical",),
    "Devotional": ("devotional", "bhajan", "sufi"),
    "Folk": ("folk",),
    "Country": ("country",),
    "Latin": ("latin", "reggaeton"),
    "Reggae": ("reggae",),
    "Blues": ("blues",),
    "Ambient": ("ambient",),
}


def classify_builtin(artist_names, title=""):
    matched = set()
    for name in artist_names:
        matched.update(_ARTIST_TO_GENRE.get(name, ()))
    if not matched and title:
        low = title.casefold()
        if any(k in low for k in ("montagem", "phonk", "ritmado")):
            matched.add("Phonk")
        elif "lofi" in low or "lo-fi" in low:
            matched.add("Lofi")
    return matched


def classify_from_public_playlists(api, song_name, artist_names):
    """Search public user-created playlists on Spotify to infer a single-word genre."""
    q = f"{song_name} {artist_names[0] if artist_names else ''}".strip()[:80]
    if not q:
        return ""
    res = api.call("GET", "/search?" + urlencode({"q": q, "type": "playlist", "limit": 10})) or {}
    items = (res.get("playlists") or {}).get("items") or []
    scores = Counter()
    for pl in items:
        if not pl:
            continue
        owner_id = (pl.get("owner") or {}).get("id", "")
        name = (pl.get("name") or "").strip()
        desc = (pl.get("description") or "").strip()
        if owner_id == "spotify" or name.startswith(("Liked ·", "Generes ·")):
            continue
        nlow, dlow = name.casefold(), desc.casefold()
        for genre, words in GENRE_KEYWORDS.items():
            for w in words:
                pat = r"\b" + re.escape(w) + r"\b"
                if re.search(pat, nlow):
                    scores[genre] += 3
                if re.search(pat, dlow):
                    scores[genre] += 1
    return scores.most_common(1)[0][0] if scores else ""


def remove_all_duplicates(api, profile, pid):
    """Remove all exact duplicate songs from an owned playlist in one pass."""
    target = api.call("GET", f"/playlists/{pid}?fields=id,name,owner(id)")
    if (target.get("owner") or {}).get("id") != profile["id"]:
        raise StopSync("You can only remove duplicates from playlists you own.")
    rows = list(playlist_rows(api, pid))
    seen_uris, seen_exact = set(), set()
    kept_first_pos = {}
    dup_uris = []
    removed_count = 0
    for idx, row in enumerate(rows):
        card = track_card(entry(row))
        if not card:
            continue
        uri = card["uri"]
        exact = (card["name"].casefold(), card["artist"].casefold())
        if uri in seen_uris or exact in seen_exact:
            removed_count += 1
            if uri not in dup_uris:
                dup_uris.append(uri)
        else:
            seen_uris.add(uri)
            seen_exact.add(exact)
            kept_first_pos[uri] = idx
    if not dup_uris:
        return {"removed": 0, "message": "No duplicate songs found in this playlist."}
    for group in batches(dup_uris, 100):
        api.call("DELETE", f"/playlists/{pid}/items", {"items": [{"uri": u} for u in group]})
    # Re-insert one kept copy for any URI that had exact repeated occurrences
    restore = sorted([(kept_first_pos[u], u) for u in dup_uris if u in kept_first_pos])
    for pos, u in restore:
        api.call("POST", f"/playlists/{pid}/items", {"uris": [u], "position": pos})
    return {"removed": removed_count,
            "message": f"Removed {removed_count} duplicate song(s) from '{target.get('name', 'playlist')}'."}


def remove_duplicate_from_playlist(api, profile, pid, uri):
    """Remove one duplicate occurrence (or all with uri='__all__') from an owned playlist."""
    if uri == "__all__":
        return remove_all_duplicates(api, profile, pid)
    if not item_uri({"uri": uri}, ["track", "episode"]):
        raise StopSync("Invalid track URI.")
    target = api.call("GET", f"/playlists/{pid}?fields=id,name,owner(id)")
    if (target.get("owner") or {}).get("id") != profile["id"]:
        raise StopSync("You can only remove duplicates from playlists you own.")
    rows = [entry(row).get("uri") for row in playlist_rows(api, pid)]
    indices = [i for i, r in enumerate(rows) if r == uri]
    if not indices:
        return {"removed": 0, "message": "Track was not found in this playlist."}
    api.call("DELETE", f"/playlists/{pid}/items", {"items": [{"uri": uri}]})
    if len(indices) > 1:
        api.call("POST", f"/playlists/{pid}/items", {"uris": [uri], "position": indices[0]})
        return {"removed": len(indices) - 1,
                "message": f"Removed {len(indices) - 1} duplicate copy from '{target.get('name', 'playlist')}'."}
    return {"removed": 1, "message": f"Removed duplicate song from '{target.get('name', 'playlist')}'."}


def create_playlist_unique(api, profile, name, in_generes=False):
    """Create a private playlist only if no owned playlist with the same name exists."""
    clean = (name or "").strip()[:100]
    if in_generes:
        for pref in ("generes ·", "generes -", "generes:", "liked ·", "liked -"):
            if clean.casefold().startswith(pref):
                clean = clean[len(pref):].strip()
                break
        if not clean:
            raise StopSync("Enter a genre name.")
        full_name = f"Generes · {clean}"[:100]
        targets = {clean.casefold(), full_name.casefold(), f"liked · {clean}".casefold()}
    else:
        if not clean:
            raise StopSync("Enter a playlist name.")
        full_name = clean
        targets = {clean.casefold()}
    for p in pages(api, "/me/playlists?limit=50"):
        if p and (p.get("owner") or {}).get("id") == profile["id"] and (p.get("name") or "").strip().casefold() in targets:
            return p, False
    created = api.call("POST", "/me/playlists", {"name": full_name, "description": "Created in Mixport", "public": False})
    return created, True


def rename_playlist(api, profile, pid, new_name):
    """Rename an owned playlist safely."""
    clean = (new_name or "").strip()[:100]
    if not clean:
        raise StopSync("Enter a playlist name.")
    target = api.call("GET", f"/playlists/{pid}?fields=id,name,owner(id)")
    if (target.get("owner") or {}).get("id") != profile["id"]:
        raise StopSync("You can only rename playlists you own.")
    api.call("PUT", f"/playlists/{pid}", {"name": clean})
    return clean


def transfer_item(src_api, dst_api, dst_profile, kind, item_id, target_pid=None, progress=None, dests=None, allow_merge_existing=True):
    """Copy a single track or playlist without creating duplicate playlists or songs."""
    if kind == "track":
        uri = item_id if item_id.startswith("spotify:") else f"spotify:track:{item_id}"
        if not item_uri({"uri": uri}, ["track", "episode"]):
            raise StopSync("Unsupported item URI.")
        if progress:
            progress(30, "Checking destination library…")
        if not target_pid or target_pid == "__liked__":
            flags = dst_api.call("GET", "/me/library/contains?" + urlencode({"uris": uri}))
            if isinstance(flags, list) and flags and flags[0] is True:
                if progress:
                    progress(100, "Already in Liked Songs")
                return {"duplicate": True, "added": 0, "target": "__liked__", "created_new": False, "added_uris": [],
                        "message": "Already in Liked Songs — duplicate skipped."}
            if progress:
                progress(65, "Saving track to Liked Songs…")
            dst_api.call("PUT", "/me/library?" + urlencode({"uris": uri}))
            verify = dst_api.call("GET", "/me/library/contains?" + urlencode({"uris": uri}))
            if not isinstance(verify, list) or not verify or verify[0] is not True:
                raise StopSync("Could not verify saved track on destination.")
            if progress:
                progress(100, "Transferred track")
            return {"duplicate": False, "added": 1, "target": "__liked__", "created_new": False, "added_uris": [uri],
                    "message": "Transferred song to Liked Songs."}
        target = dst_api.call("GET", f"/playlists/{target_pid}?fields=id,name,owner(id)")
        if (target.get("owner") or {}).get("id") != dst_profile["id"]:
            raise StopSync("Select a playlist owned by the destination account.")
        current = [entry(row).get("uri") for row in playlist_rows(dst_api, target_pid)]
        if uri in current:
            if progress:
                progress(100, "Already in playlist")
            return {"duplicate": True, "added": 0, "target": target_pid, "created_new": False, "added_uris": [],
                    "message": f"Already in {target.get('name', 'playlist')} — duplicate skipped."}
        if progress:
            progress(70, f"Adding track to {target.get('name', 'playlist')}…")
        dst_api.call("POST", f"/playlists/{target_pid}/items", {"uris": [uri]})
        if progress:
            progress(100, "Added track")
        return {"duplicate": False, "added": 1, "target": target_pid, "created_new": False, "added_uris": [uri],
                "message": f"Added song to {target.get('name', 'playlist')}."}

    if kind == "playlist":
        if progress:
            progress(15, "Reading source playlist…")
        src_pl = src_api.call("GET", f"/playlists/{item_id}?fields=id,name,description,owner(id)")
        src_name = (src_pl.get("name") or "Playlist").strip()[:100]
        src_uris = []
        seen_src = set()
        for row in playlist_rows(src_api, item_id):
            uri = item_uri(entry(row), ["track", "episode"])
            if uri and uri not in seen_src and not row.get("is_local"):
                seen_src.add(uri)
                src_uris.append(uri)
        if progress:
            progress(40, f"Loaded {len(src_uris)} songs from {src_name}…")
        norm = src_name.casefold()
        if dests is None:
            dests = [p for p in pages(dst_api, "/me/playlists?limit=50") if p and (p.get("owner") or {}).get("id") == dst_profile["id"]]
        match = next((p for p in dests if (p.get("name") or "").strip().casefold() == norm), None)
        if match:
            if not allow_merge_existing:
                raise StopSync(f"Playlist '{src_name}' already exists on destination. Confirm merging only new songs into the original playlist.")
            pid = match["id"]
            existing = set(entry(row).get("uri") for row in playlist_rows(dst_api, pid) if entry(row).get("uri"))
            missing = [u for u in src_uris if u not in existing]
            if not missing:
                if progress:
                    progress(100, f"{src_name} already transferred")
                return {"duplicate": True, "added": 0, "pid": pid, "name": src_name, "created_new": False, "added_uris": [],
                        "message": f"Playlist '{src_name}' already transferred — duplicates skipped."}
            chunks = list(batches(missing, 100))
            for idx, group in enumerate(chunks, 1):
                if progress:
                    progress(55 + int(idx * 40 / max(len(chunks), 1)), f"Transferring {src_name} ({idx}/{len(chunks)})…")
                dst_api.call("POST", f"/playlists/{pid}/items", {"uris": group})
            if progress:
                progress(100, f"Merged {src_name}")
            return {"duplicate": False, "added": len(missing), "pid": pid, "name": src_name, "created_new": False, "added_uris": missing,
                    "message": f"Merged {len(missing)} new songs into existing '{src_name}' (duplicates skipped)."}
        if progress:
            progress(55, f"Creating '{src_name}'…")
        created = dst_api.call("POST", "/me/playlists", {
            "name": src_name, "description": src_pl.get("description") or "", "public": False
        })
        pid = created["id"]
        chunks = list(batches(src_uris, 100))
        for idx, group in enumerate(chunks, 1):
            if progress:
                progress(60 + int(idx * 35 / max(len(chunks), 1)), f"Transferring {src_name} ({idx}/{len(chunks)})…")
            dst_api.call("POST", f"/playlists/{pid}/items", {"uris": group})
        if progress:
            progress(100, f"Transferred {src_name}")
        return {"duplicate": False, "added": len(src_uris), "pid": pid, "name": src_name, "created_new": True, "added_uris": src_uris,
                "message": f"Transferred playlist '{src_name}' ({len(src_uris)} songs)."}
    raise StopSync("Unsupported transfer item.")


def undo_transfer(src_api, dst_api, undo_spec):
    """Revert a completed track or playlist transfer on Spotify cleanly."""
    kind = undo_spec.get("kind")
    if kind == "track":
        uri = undo_spec.get("uri", "")
        target = undo_spec.get("target") or "__liked__"
        if target == "__liked__" and undo_spec.get("added_uris"):
            dst_api.call("DELETE", "/me/library?" + urlencode({"uris": uri}))
        elif target != "__liked__" and undo_spec.get("added_uris"):
            dst_api.call("DELETE", f"/playlists/{target}/items", {"items": [{"uri": uri}]})
        restored_src = undo_spec.get("restored_src")
        if restored_src and src_api is not None:
            src_api.call("POST", f"/playlists/{restored_src}/items", {"uris": [uri]})
        return "Undid song transfer."
    if kind == "playlist":
        pid = undo_spec.get("pid", "")
        name = undo_spec.get("name", "playlist")
        if undo_spec.get("created_new") and pid:
            dst_api.call("DELETE", f"/playlists/{pid}/followers")
            return f"Undid transfer and removed '{name}' from destination."
        added_uris = undo_spec.get("added_uris") or []
        if pid and added_uris:
            for group in batches(added_uris, 100):
                dst_api.call("DELETE", f"/playlists/{pid}/items", {"items": [{"uri": u} for u in group]})
            return f"Undid {len(added_uris)} added song(s) in '{name}'."
        return f"Nothing changed on Spotify to undo for '{name}'."
    raise StopSync("Action cannot be undone.")


def parse_rules(text):
    mapping = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        label, sep, artist = line.partition("=")
        label, artist = label.strip(), artist.strip().casefold()
        if not sep or not 1 <= len(label) <= 48 or not 1 <= len(artist) <= 150:
            raise StopSync("Write one Genre = Artist per line.")
        mapping.setdefault(artist, set()).add(label)
    if len(set().union(*mapping.values())) > 25:
        raise StopSync("Use at most 25 custom labels.")
    return mapping


def sync_genres(api, profile, state, commit, progress=None, live=None):
    """Match user rules, local genre map, and public user playlists. Never send Spotify data to an external AI."""
    prefix = state["prefix"]
    registry = state.setdefault("genres", {})
    rules = parse_rules(state.get("rules", ""))
    smart = bool(state.get("smart", False))
    include_playlists = bool(state.get("include_playlists", False))
    label_prefix = "Generes · " if state.get("allow_generes") else "Liked · "
    cache = state.setdefault("genre_cache", {})
    lookups = 0
    tracks = {}
    track_cards = {}
    groups = {}
    track_previews = []

    def classify_song(song, added_at="", source_label="Liked Songs"):
        nonlocal lookups
        uri = item_uri(song, ["track"])
        if not uri:
            return None
        labels = set()
        artists = song.get("artists") or []
        artist_names = [(a or {}).get("name", "").strip().casefold() for a in artists if (a or {}).get("name")]
        for name in artist_names:
            labels.update(rules.get(name, ()))
        if not labels and smart:
            labels.update(classify_builtin(artist_names, song.get("name", "")))
            if not labels and cache.get(uri):
                labels.add(cache[uri])
            if not labels and lookups < 20:
                lookups += 1
                try:
                    found = classify_from_public_playlists(api, song.get("name", ""), artist_names)
                except (StopSync, SignInNeeded):
                    raise
                except Exception:
                    found = ""
                if found:
                    cache[uri] = found
                    labels.add(found)
        tracks[uri] = labels
        card = track_card(song, added_at)
        if card:
            track_cards[uri] = card
            if len(track_previews) < 25 and source_label == "Liked Songs":
                track_previews.append(card)
        if live and card:
            chosen = sorted(labels or {"Unclassified"})[0]
            live({
                "song": card["name"], "artist": card["artist"], "cover": card["cover"],
                "genre": chosen, "playlist": label_prefix + chosen, "source": source_label,
            })
        return uri

    if progress:
        progress(12, "Reading Liked Songs…")
    for row in pages(api, "/me/tracks?limit=50"):
        song = (row or {}).get("track") or {}
        if not classify_song(song, (row or {}).get("added_at", ""), "Liked Songs"):
            raise StopSync("An unavailable like prevented a complete read. Managed lists left alone.")

    if progress:
        progress(35, "Loading playlists…")
    all_playlists = [p for p in pages(api, "/me/playlists?limit=50") if p and p.get("id")]
    if include_playlists:
        owned_user_pls = [p for p in all_playlists
                          if (p.get("owner") or {}).get("id") == profile["id"]
                          and not (p.get("description") or "").startswith(prefix)
                          and (p.get("name") or "") != "Library mix"]
        for idx, p in enumerate(owned_user_pls, 1):
            if progress:
                progress(35 + int(idx * 12 / max(len(owned_user_pls), 1)), f"Scanning playlist: {p.get('name','')[:24]}…")
            for row in playlist_rows(api, p["id"]):
                song = entry(row)
                uri = item_uri(song, ["track"])
                if uri and uri not in tracks and not row.get("is_local"):
                    classify_song(song, row.get("added_at", ""), p.get("name", "Playlist"))

    for uri, labels in tracks.items():
        for label in sorted(labels or {""}):
            groups.setdefault(label, []).append(uri)
    expected = {}
    summary = []
    for label, items in groups.items():
        for i, chunk in enumerate(batches(items, 10000), 1):
            title = label_prefix + (label or "Unclassified")
            if i > 1:
                title += f" ({i})"
            key = hashlib.sha256(json.dumps([label, i]).encode()).hexdigest()
            expected[key] = (title, chunk)
            summary.append({"genre": label or "Unclassified", "name": title, "count": len(chunk)})
    state["genre_summary"] = sorted(summary, key=lambda x: (-x["count"], x["name"]))

    if progress:
        progress(50, "Checking managed playlists…")
    old_pls = {pl.get("id"): pl for pl in (state.get("preview") or {}).get("playlists") or []}
    preview_pls = []
    for p in all_playlists[:50]:
        pl_id = p["id"]
        owner_obj = p.get("owner") or {}
        owner_id = owner_obj.get("id", "")
        old_pl = old_pls.get(pl_id) or {}
        snap_id = p.get("snapshot_id") or ""
        cached_tr = old_pl.get("tracks") or []
        dup_sum = {"dup_count": old_pl.get("dup_count", 0), "diff_user_dups": old_pl.get("diff_user_dups", 0), "diff_user_names": old_pl.get("diff_user_names") or []}
        same_snap = bool(snap_id and old_pl.get("snapshot_id") == snap_id and cached_tr)
        if not same_snap and not cached_tr and owner_id != "spotify" and not (p.get("description") or "").startswith(prefix):
            try:
                rows = api.call("GET", f"/playlists/{pl_id}/items?limit=25&additional_types=track,episode") or {}
                cached_tr, dup_sum = annotate_playlist_tracks(rows.get("items") or [])
            except Exception:
                pass
        preview_pls.append({
            "id": pl_id,
            "uri": p.get("uri") or ("spotify:playlist:" + pl_id),
            "snapshot_id": snap_id,
            "name": (p.get("name") or "Playlist")[:60],
            "cover": cover_url(p),
            "owned": owner_id == profile["id"],
            "owner_name": (owner_obj.get("display_name") or owner_id or "Spotify")[:40],
            "count": ((p.get("items") or p.get("tracks") or {}).get("total")
                      if isinstance(p.get("items") or p.get("tracks"), dict) else len(cached_tr)),
            "tracks": cached_tr,
            "dup_count": dup_sum["dup_count"],
            "diff_user_dups": dup_sum["diff_user_dups"],
            "diff_user_names": dup_sum["diff_user_names"],
        })
    state["preview"] = {
        "playlists": preview_pls,
        "tracks": track_previews,
        "liked": track_previews,
        "likes_total": len(tracks),
    }
    playlists = {p["id"]: p for p in all_playlists
                 if (p.get("owner") or {}).get("id") == profile["id"]}
    # Recover only a creation we recorded as pending before sending a POST.
    pending = state.setdefault("creating", {})
    for key in list(pending):
        matches = [p for p in playlists.values() if p.get("description") == prefix + key]
        if len(matches) > 1:
            raise StopSync("Multiple pending managed copies. Check their descriptions.")
        if matches:
            registry[key] = {"id": matches[0]["id"]}
            del pending[key]
            commit()
    keys = sorted(set(expected) | set(registry))
    for idx, key in enumerate(keys, 1):
        if progress:
            progress(52 + int(idx * 46 / max(len(keys), 1)), f"Updating genre playlist {idx}/{max(len(keys), 1)}…", idx, len(keys))
        name, desired = expected.get(key, ("", []))
        marker = prefix + key
        record = registry.get(key, {})
        pid = record.get("id")
        existing = playlists.get(pid)
        if existing is None:
            if not desired:
                registry.pop(key, None)
                commit()
                continue
            by_name = next((p for p in playlists.values()
                            if (p.get("name") or "").strip().casefold() == name[:100].casefold()
                            and (p.get("description") or "") in ("", "Created in Mixport", marker)
                            and p.get("public") is False), None)
            if by_name is not None:
                existing = by_name
                pid = existing["id"]
                if existing.get("description") != marker:
                    api.call("PUT", f"/playlists/{pid}", {"description": marker})
                    existing["description"] = marker
                registry[key] = record = {"id": pid}
                commit()
            else:
                pending[key] = True
                commit()
                existing = api.call("POST", "/me/playlists", {"name": name[:100], "description": marker, "public": False})
                pid = existing["id"]
                registry[key] = record = {"id": pid}
                pending.pop(key, None)
                commit()
        elif existing.get("description") != marker or existing.get("public") is not False:
            raise StopSync("Check the privacy and description of your managed playlists.")
        elif name and existing.get("name") != name[:100]:
            api.call("PUT", f"/playlists/{pid}", {"name": name[:100]})
        def sync_preview_pl(pl_obj, pl_id, pl_name, uris):
            pl_tracks = [track_cards[u] for u in uris[:25] if u in track_cards]
            pl_preview = next((x for x in state["preview"]["playlists"] if x.get("id") == pl_id), None)
            if pl_preview is None:
                state["preview"]["playlists"].append({
                    "id": pl_id, "uri": "spotify:playlist:" + pl_id, "name": pl_name[:60],
                    "cover": cover_url(pl_obj), "owned": True,
                    "owner_name": (profile.get("display_name") or profile["id"])[:40],
                    "count": len(uris), "tracks": pl_tracks,
                })
            else:
                pl_preview["name"] = pl_name[:60]
                pl_preview["count"] = len(uris)
                if pl_tracks:
                    pl_preview["tracks"] = pl_tracks

        digest = hashlib.sha256(json.dumps(sorted(desired)).encode()).hexdigest()
        revision = existing.get("snapshot_id")
        if revision and record.get("snapshot") == revision and record.get("digest") == digest:
            sync_preview_pl(existing, pid, name, desired)
            continue
        want = set(desired)
        current = [entry(row).get("uri") for row in playlist_rows(api, pid)]
        if None in current:
            raise StopSync("An unreadable managed item prevented changes.")
        counts = Counter(current)
        remove = [uri for uri, count in counts.items() if uri and (uri not in want or count > 1)]
        for group in batches(remove, 100):
            api.call("DELETE", f"/playlists/{pid}/items", {"items": [{"uri": uri} for uri in group]})
        retained = set(current) - set(remove)
        for group in batches([uri for uri in desired if uri not in retained], 100):
            api.call("POST", f"/playlists/{pid}/items", {"uris": group})
        last = api.call("GET", f"/playlists/{pid}?fields=snapshot_id")
        actual = [entry(row).get("uri") for row in playlist_rows(api, pid)]
        if Counter(actual) != Counter(desired):
            raise StopSync(f"Genre membership changed during verification: {name or pid}. Will retry.")
        record.update(snapshot=last.get("snapshot_id"), digest=digest)
        sync_preview_pl(existing, pid, name, desired)
        commit()
    return len(tracks), len(expected)


def recommend_similar(src_api, dst_api, seed_state, progress=None):
    """Discover similar tracks for the destination account using official Spotify Search (limit<=10)."""
    seeds = []
    preview = (seed_state or {}).get("preview") or {}
    liked = preview.get("liked") or preview.get("tracks") or []
    seen_artists, existing_keys = set(), set()
    for t in liked:
        existing_keys.add((t.get("name", "").casefold(), t.get("artist", "").casefold()))
        a = (t.get("artist") or "").strip()
        if a and a != "Unknown artist" and a.casefold() not in seen_artists:
            seen_artists.add(a.casefold())
            seeds.append((a, f"Similar to {a}"))
    for g in (seed_state or {}).get("genre_summary") or []:
        gn = g.get("genre", "")
        if gn and gn != "Unclassified":
            seeds.append((f"{gn} hits", f"{gn} genre"))
    if not seeds:
        res = src_api.call("GET", "/me/tracks?limit=10") or {}
        for row in res.get("items") or []:
            card = track_card((row or {}).get("track") or {})
            if card and card["artist"].casefold() not in seen_artists:
                seen_artists.add(card["artist"].casefold())
                seeds.append((card["artist"], f"Similar to {card['artist']}"))
    if not seeds:
        seeds = [("top hits", "Popular picks")]

    candidates = []
    seen_uris = set()
    queries = seeds[:5]
    for idx, (q, reason) in enumerate(queries, 1):
        if progress:
            progress(15 + int(idx * 55 / len(queries)), f"Finding similar tracks ({idx}/{len(queries)})…")
        res = src_api.call("GET", "/search?" + urlencode({"q": q[:80], "type": "track", "limit": 10})) or {}
        for song in (res.get("tracks") or {}).get("items") or []:
            card = track_card(song)
            if not card:
                continue
            sig = (card["name"].casefold(), card["artist"].casefold())
            if card["uri"] in seen_uris or sig in existing_keys:
                continue
            seen_uris.add(card["uri"])
            existing_keys.add(sig)
            card["reason"] = reason
            candidates.append(card)

    if progress:
        progress(80, "Filtering out songs already on Account 2…")
    fresh = []
    for group in batches(candidates, 40):
        uris = [c["uri"] for c in group]
        flags = dst_api.call("GET", "/me/library/contains?" + urlencode({"uris": ",".join(uris)}))
        if isinstance(flags, list) and len(flags) == len(group):
            for c, saved in zip(group, flags):
                if saved is not True:
                    fresh.append(c)
        else:
            fresh.extend(group)
    return fresh[:16]


def fetch_insights(api):
    """Fetch Top Tracks, Top Artists, Recently Played, and Now Playing when scopes allow."""
    data = {"top_tracks": [], "top_artists": [], "recent": [], "now_playing": None, "needs_reauth": False}
    try:
        top_t = api.call("GET", "/me/top/tracks?limit=12&time_range=short_term") or {}
        for song in top_t.get("items") or []:
            card = track_card(song)
            if card:
                data["top_tracks"].append(card)
        top_a = api.call("GET", "/me/top/artists?limit=10&time_range=short_term") or {}
        for a in top_a.get("items") or []:
            if a and a.get("name"):
                data["top_artists"].append({"name": a["name"][:50], "cover": cover_url(a), "uri": a.get("uri", "")})
        rec = api.call("GET", "/me/player/recently-played?limit=12") or {}
        for row in rec.get("items") or []:
            card = track_card((row or {}).get("track") or {}, (row or {}).get("played_at", ""))
            if card:
                data["recent"].append(card)
        now = api.call("GET", "/me/player/currently-playing") or {}
        if now and now.get("item"):
            card = track_card(now["item"])
            if card:
                data["now_playing"] = card
    except (StopSync, ApiError):
        data["needs_reauth"] = True
    return data


def open_spotify_url(uri):
    """Convert a Spotify track/playlist/album/episode URI to its web link."""
    parts = (uri or "").split(":")
    if len(parts) == 3 and parts[0] == "spotify" and parts[1] in ("track", "playlist", "album", "episode", "artist") and re.fullmatch("[a-zA-Z0-9]+", parts[2]):
        return f"https://open.spotify.com/{parts[1]}/{parts[2]}"
    return "https://open.spotify.com/"


def _safe_devices(api):
    try:
        res = api.call("GET", "/me/player/devices") or {}
        return [
            {
                "id": d.get("id", ""),
                "name": (d.get("name") or "Spotify device")[:40],
                "type": d.get("type", "Device"),
                "active": bool(d.get("is_active")),
                "volume": d.get("volume_percent"),
            }
            for d in (res.get("devices") or []) if d and d.get("id")
        ]
    except Exception:
        return []


def player_state(api, profile=None, include_devices=True):
    """Return current Spotify playback state and devices, reusing profile to avoid redundant /me calls."""
    try:
        me = profile if isinstance(profile, dict) else (api.call("GET", "/me") or {})
        product = (me.get("product") or "").casefold()
        if product and product != "premium":
            return {
                "ok": True,
                "eligible": False,
                "active": False,
                "product": product,
                "devices": [],
                "track": None,
                "message": "Spotify Free account: remote playback control requires Spotify Premium. Use Open in Spotify ↗ instead.",
            }
        pb = api.call("GET", "/me/player?additional_types=track,episode")
        devices = _safe_devices(api) if include_devices else []
        if not pb:
            return {
                "ok": True,
                "eligible": True,
                "active": False,
                "devices": devices,
                "track": None,
                "message": "Nothing playing right now. Open Spotify on your phone or PC to play.",
            }
        item = pb.get("item")
        card = track_card(item) if item else None
        if card:
            card["open_url"] = open_spotify_url(card.get("uri", ""))
        dev = pb.get("device") or {}
        return {
            "ok": True,
            "eligible": True,
            "active": True,
            "is_playing": bool(pb.get("is_playing")),
            "shuffle": bool(pb.get("shuffle_state")),
            "repeat": pb.get("repeat_state", "off"),
            "progress_ms": int(pb.get("progress_ms") or 0),
            "duration_ms": int((item or {}).get("duration_ms") or 0),
            "device": {
                "id": dev.get("id", ""),
                "name": (dev.get("name") or "")[:40],
                "volume": dev.get("volume_percent"),
            },
            "devices": devices,
            "track": card,
            "message": "",
        }
    except StopSync:
        return {
            "ok": False,
            "eligible": False,
            "active": False,
            "needs_reauth": True,
            "devices": [],
            "track": None,
            "message": "Playback requires Spotify Premium and playback permission. Reconnect your account or use Open in Spotify ↗.",
        }
    except ApiError as error:
        return {
            "ok": False,
            "eligible": error.status != 403,
            "active": False,
            "devices": _safe_devices(api) if error.status != 403 else [],
            "track": None,
            "message": "No active Spotify device found — open Spotify on your phone or PC first." if error.status == 404 else str(error),
        }


def player_command(api, cmd, arg=None, profile=None):
    """Control eligible Spotify Connect playback using official Web API endpoints."""
    arg = arg or {}
    dev_id = (arg.get("device_id") or "").strip()
    dev_q = ("?" + urlencode({"device_id": dev_id})) if dev_id else ""
    try:
        if cmd == "play_track":
            uri = (arg.get("uri") or "").strip()
            if not item_uri({"uri": uri}, ["track", "episode"]):
                return {"ok": False, "message": "Select a valid Spotify track to play."}
            api.call("PUT", "/me/player/play" + dev_q, {"uris": [uri]})
        elif cmd == "play_context":
            ctx = (arg.get("context_uri") or "").strip()
            if not re.fullmatch("spotify:(playlist|album):[a-zA-Z0-9]+", ctx):
                return {"ok": False, "message": "Invalid Spotify playlist URI."}
            api.call("PUT", "/me/player/play" + dev_q, {"context_uri": ctx})
        elif cmd == "resume":
            api.call("PUT", "/me/player/play" + dev_q)
        elif cmd == "pause":
            api.call("PUT", "/me/player/pause" + dev_q)
        elif cmd == "next":
            api.call("POST", "/me/player/next" + dev_q)
        elif cmd == "previous":
            api.call("POST", "/me/player/previous" + dev_q)
        elif cmd == "shuffle":
            state = "true" if arg.get("state") else "false"
            q = {"state": state}
            if dev_id:
                q["device_id"] = dev_id
            api.call("PUT", "/me/player/shuffle?" + urlencode(q))
        elif cmd == "repeat":
            rep = arg.get("state") if arg.get("state") in ("off", "context", "track") else "off"
            q = {"state": rep}
            if dev_id:
                q["device_id"] = dev_id
            api.call("PUT", "/me/player/repeat?" + urlencode(q))
        elif cmd == "volume":
            vol = max(0, min(100, int(arg.get("volume", 50))))
            q = {"volume_percent": vol}
            if dev_id:
                q["device_id"] = dev_id
            api.call("PUT", "/me/player/volume?" + urlencode(q))
        elif cmd == "queue":
            uri = (arg.get("uri") or "").strip()
            if not item_uri({"uri": uri}, ["track", "episode"]):
                return {"ok": False, "message": "Select a valid track to queue."}
            q = {"uri": uri}
            if dev_id:
                q["device_id"] = dev_id
            api.call("POST", "/me/player/queue?" + urlencode(q))
            return {"ok": True, "message": "Added song to Spotify playback queue."}
        elif cmd == "device":
            if not dev_id:
                return {"ok": False, "message": "Select a device first."}
            api.call("PUT", "/me/player", {"device_ids": [dev_id], "play": True})
        else:
            return {"ok": False, "message": "Unsupported player command."}
        st = player_state(api, profile=profile, include_devices=False)
        st["ok"] = True
        return st
    except StopSync:
        return {
            "ok": False,
            "eligible": False,
            "needs_reauth": True,
            "message": "Playback requires Spotify Premium and playback scopes. Reconnect your account or use Open in Spotify ↗.",
        }
    except ApiError as error:
        return {
            "ok": False,
            "eligible": error.status != 403,
            "active": False,
            "message": "No active Spotify device found — open Spotify on your phone or PC, then press Play." if error.status == 404 else str(error),
        }


def player_sdk_token(api, profile):
    """Return a short-lived browser playback access token only for eligible Premium accounts."""
    if not profile or (profile.get("product") or "").lower() != "premium":
        return {
            "ok": False,
            "eligible": False,
            "message": "Spotify Web Playback SDK requires Spotify Premium. Use external Spotify controls or Open in Spotify ↗.",
        }
    return {
        "ok": True,
        "eligible": True,
        "access_token": api.access,
        "expires_in": max(60, int(api.expires - time.monotonic())),
        "account": describe(profile),
    }


def search_catalog(api, query):
    """Search Spotify track catalog using official Search API (limit <= 10)."""
    q = (query or "").strip()[:80]
    if not q:
        raise StopSync("Enter a song or artist name to search.")
    res = api.call("GET", "/search?" + urlencode({"q": q, "type": "track", "limit": 10})) or {}
    out = []
    for song in (res.get("tracks") or {}).get("items") or []:
        card = track_card(song)
        if card:
            out.append(card)
    return out


def build_library_audit(active_state, dest_state=None):
    """Inspect connected library previews for missing Generes folder, genre moves, legacy names, exact duplicates, and cross-account sync gaps."""
    suggestions = []
    sides = [("active", "Account 1", active_state)]
    if dest_state and dest_state.get("id"):
        sides.append(("next", "Account 2", dest_state))

    for side_key, side_label, st in sides:
        if not st:
            continue
        prev = st.get("preview") or {}
        pls = prev.get("playlists") or []
        liked = prev.get("liked") or prev.get("tracks") or []
        genre_pls = [p for p in pls if (p.get("name") or "").startswith(("Generes · ", "Liked · "))]
        sample_cover = next((t.get("cover") for t in liked if t.get("cover")), "")

        # 1. Missing Generes folder permission prompt
        if not genre_pls and not st.get("allow_generes"):
            suggestions.append({
                "id": f"create_generes:{side_key}",
                "kind": "create_generes",
                "severity": "genre",
                "tag": "FOLDER",
                "side": side_key,
                "cover": sample_cover,
                "src_label": side_label,
                "dst_label": "Generes (Folder)",
                "badge": f"{len(liked)} songs",
                "title": f"Create Generes folder for {side_label}",
                "detail": "",
                "examples": [t.get("name", "") for t in liked[:3] if t.get("name")],
                "thumbs": [{"name": t.get("name", ""), "cover": t.get("cover", "")} for t in liked[:3] if t.get("name")],
            })

        # 2. Matchable songs needing genre sorting or missing genre playlists inside Generes
        existing_genres = {
            (p.get("name") or "").split(" · ", 1)[1].strip().casefold()
            for p in pls if " · " in (p.get("name") or "") and (p.get("name") or "").startswith(("Generes · ", "Liked · "))
        }
        unsorted_moves = []
        unsorted_thumbs = []
        missing_genres = set()
        for t in liked:
            artists = [a.strip().casefold() for a in (t.get("artists") or t.get("artist") or "").split(",") if a.strip()]
            gset = classify_builtin(artists, t.get("name", ""))
            for g in sorted(gset):
                if g.casefold() not in existing_genres:
                    missing_genres.add(g)
                    unsorted_moves.append(f"{t.get('name', '')} → {g}")
                    if len(unsorted_thumbs) < 3:
                        unsorted_thumbs.append({"name": f"{t.get('name', '')} → {g}", "cover": t.get("cover", "")})
        if unsorted_moves or (liked and not st.get("auto") and genre_pls):
            target_g = ", ".join(sorted(missing_genres)[:2]) or "Generes"
            suggestions.append({
                "id": f"categorize_genres:{side_key}",
                "kind": "categorize_genres",
                "severity": "genre",
                "tag": "GENRE",
                "side": side_key,
                "cover": (unsorted_thumbs[0]["cover"] if unsorted_thumbs else sample_cover),
                "src_label": f"{side_label} · {len(unsorted_moves) or len(liked)} songs",
                "dst_label": f"Generes · {target_g}",
                "badge": f"+{len(missing_genres) or 1} genre",
                "title": f"Sort {len(unsorted_moves) or len(liked)} song(s) into Generes ({side_label})",
                "detail": "",
                "examples": unsorted_moves[:4],
                "thumbs": unsorted_thumbs,
            })

        # 3. Legacy 'Liked · Genre' OR standalone genre playlists outside Generes -> ask user to move into 'Generes · Genre'
        genre_names_cf = {g.casefold(): g for g in list(GENRE_KEYWORDS.keys()) + ["Motivational", "Gym"]}
        for p in pls:
            pname = (p.get("name") or "").strip()
            if not p.get("owned") or not pname or pname.startswith("Generes · "):
                continue
            new_name = ""
            if pname.startswith("Liked · "):
                clean_g = pname.split(" · ", 1)[1].strip() or "Unclassified"
                new_name = f"Generes · {clean_g}"[:100]
            else:
                low = pname.casefold()
                matched_g = genre_names_cf.get(low)
                if not matched_g:
                    for g_name, kws in GENRE_KEYWORDS.items():
                        if any(re.search(r"\b" + re.escape(w) + r"\b", low) for w in kws):
                            matched_g = g_name
                            break
                if matched_g:
                    new_name = f"Generes · {pname}"[:100]
            if new_name:
                suggestions.append({
                    "id": f"rename_generes:{side_key}:{p['id']}",
                    "kind": "rename_playlist",
                    "severity": "genre",
                    "tag": "MOVE TO GENERES",
                    "side": side_key,
                    "pid": p["id"],
                    "new_name": new_name,
                    "cover": p.get("cover", ""),
                    "src_label": pname,
                    "dst_label": new_name,
                    "badge": side_label,
                    "title": f"Move '{pname}' → '{new_name}' ({side_label})",
                    "detail": "",
                    "examples": [f"{pname} → {new_name}"],
                    "thumbs": [{"name": new_name, "cover": p.get("cover", "")}],
                })

        # 3b. Similar / overlapping owned playlists -> ask user to merge and pick final destination
        owned_pls = [p for p in pls if p.get("owned") and p.get("id")]
        paired = set()
        for i, p1 in enumerate(owned_pls):
            n1 = (p1.get("name") or "").strip()
            t1 = {t.get("uri") for t in (p1.get("tracks") or []) if t.get("uri")}
            w1 = {w for w in re.findall(r"[a-z0-9]+", n1.casefold()) if w not in ("mix", "playlist", "songs", "liked", "generes", "the")}
            for p2 in owned_pls[i + 1:]:
                pair_key = tuple(sorted((p1["id"], p2["id"])))
                if pair_key in paired:
                    continue
                n2 = (p2.get("name") or "").strip()
                t2 = {t.get("uri") for t in (p2.get("tracks") or []) if t.get("uri")}
                w2 = {w for w in re.findall(r"[a-z0-9]+", n2.casefold()) if w not in ("mix", "playlist", "songs", "liked", "generes", "the")}
                overlap = len(t1 & t2)
                name_sim = bool(w1 and w2 and (w1 <= w2 or w2 <= w1 or len(w1 & w2) >= 2))
                if overlap >= 2 or name_sim:
                    paired.add(pair_key)
                    suggestions.append({
                        "id": f"merge_pl:{side_key}:{p1['id']}:{p2['id']}",
                        "kind": "merge_playlists",
                        "severity": "cleanup",
                        "tag": "MERGE SIMILAR",
                        "side": side_key,
                        "options": [
                            {"id": p1["id"], "name": n1, "count": int(p1.get("count") or len(t1)), "cover": p1.get("cover", "")},
                            {"id": p2["id"], "name": n2, "count": int(p2.get("count") or len(t2)), "cover": p2.get("cover", "")},
                        ],
                        "cover": p1.get("cover") or p2.get("cover") or "",
                        "src_label": f"{n1} ({int(p1.get('count') or len(t1))})",
                        "dst_label": f"{n2} ({int(p2.get('count') or len(t2))})",
                        "badge": (f"{overlap} shared songs" if overlap >= 2 else f"Similar name · {side_label}"),
                        "title": f"Merge similar playlists '{n1}' & '{n2}' ({side_label})",
                        "detail": "",
                        "thumbs": [
                            {"name": n1, "cover": p1.get("cover", "")},
                            {"name": n2, "cover": p2.get("cover", "")},
                        ],
                    })

        # 4. Exact ditto duplicate cleanups ONLY when added by different users
        for p in pls:
            dup_cnt = int(p.get("dup_count") or 0)
            diff_users = p.get("diff_user_names") or []
            if not p.get("owned") or dup_cnt <= 0 or not diff_users:
                continue
            dup_items = [t for t in (p.get("tracks") or []) if t.get("duplicate") and t.get("name")]
            suggestions.append({
                "id": f"dedupe:{side_key}:{p['id']}",
                "kind": "dedupe_all",
                "severity": "issue",
                "tag": "DIFF-USER DUPLICATE",
                "side": side_key,
                "pid": p["id"],
                "cover": p.get("cover", ""),
                "src_label": p.get("name", "Playlist"),
                "dst_label": f"Remove {dup_cnt} ditto copy",
                "badge": f"⚠ Diff users ({', '.join(diff_users[:2])})",
                "title": f"Remove {dup_cnt} duplicate song(s) in '{p.get('name', 'Playlist')}' ({side_label})",
                "detail": "",
                "examples": [t.get("name", "") for t in dup_items[:4]],
                "thumbs": [{"name": t.get("name", ""), "cover": t.get("cover", "")} for t in dup_items[:3]],
            })

    # 5. Cross-account missing songs & playlists (Account 1 -> Account 2)
    if dest_state and dest_state.get("id"):
        old_prev = active_state.get("preview") or {}
        new_prev = dest_state.get("preview") or {}
        new_liked_uris = {t.get("uri") for t in (new_prev.get("liked") or new_prev.get("tracks") or []) if t.get("uri")}
        new_liked_sigs = {(_normalize_song_title(t.get("name")), (t.get("artist") or "").casefold())
                          for t in (new_prev.get("liked") or new_prev.get("tracks") or [])}
        missing_tracks = []
        for t in (old_prev.get("liked") or old_prev.get("tracks") or []):
            uri = t.get("uri")
            sig = (_normalize_song_title(t.get("name")), (t.get("artist") or "").casefold())
            if uri and uri not in new_liked_uris and sig not in new_liked_sigs:
                missing_tracks.append(t)
        new_pl_names = {(p.get("name") or "").strip().casefold() for p in (new_prev.get("playlists") or [])}
        missing_pls = [
            p for p in (old_prev.get("playlists") or [])
            if p.get("owned") and (p.get("name") or "").strip().casefold() not in new_pl_names
        ]
        if missing_tracks or missing_pls:
            thumbs = [{"name": t.get("name", ""), "cover": t.get("cover", "")} for t in missing_tracks[:2]] + [
                {"name": p.get("name", ""), "cover": p.get("cover", "")} for p in missing_pls[:2]
            ]
            examples = [x["name"] for x in thumbs if x.get("name")]
            suggestions.append({
                "id": "move_missing:active_to_next",
                "kind": "move_missing",
                "severity": "move",
                "tag": "SYNC",
                "side": "active",
                "uris": [t["uri"] for t in missing_tracks if t.get("uri")][:25],
                "pl_ids": [p["id"] for p in missing_pls if p.get("id")][:10],
                "cover": (thumbs[0]["cover"] if thumbs else ""),
                "src_label": f"Account 1 ({len(missing_tracks)} songs, {len(missing_pls)} pl)",
                "dst_label": "Account 2",
                "badge": "Missing",
                "title": f"Move {len(missing_tracks)} song(s) & {len(missing_pls)} playlist(s) Account 1 → Account 2",
                "detail": "",
                "examples": examples,
                "thumbs": thumbs,
            })
    return suggestions


def create_folder_playlist_copy(src_api, dst_api, dst_profile, src_pid, folder_name, progress=None):
    """Copy a dropped playlist into a named folder group (`Folder · Playlist`) on destination without duplicates."""
    clean_folder = (folder_name or "").strip()[:40]
    if not clean_folder:
        raise StopSync("Enter a folder name.")
    src_pl = src_api.call("GET", f"/playlists/{src_pid}?fields=id,name,description,owner(id)")
    base_name = (src_pl.get("name") or "Playlist").strip()
    if " · " in base_name:
        base_name = base_name.split(" · ", 1)[1].strip()
    full_name = f"{clean_folder} · {base_name}"[:100]
    src_uris = []
    seen = set()
    for row in playlist_rows(src_api, src_pid):
        u = item_uri(entry(row), ["track", "episode"])
        if u and u not in seen and not row.get("is_local"):
            seen.add(u)
            src_uris.append(u)
    if progress:
        progress(50, f"Creating '{full_name}'…")
    pl, created = create_playlist_unique(dst_api, dst_profile, full_name, in_generes=False)
    pid = pl["id"]
    existing = set() if created else {entry(r).get("uri") for r in playlist_rows(dst_api, pid) if entry(r).get("uri")}
    missing = [u for u in src_uris if u not in existing]
    for group in batches(missing, 100):
        dst_api.call("POST", f"/playlists/{pid}/items", {"uris": group})
    return {"pid": pid, "name": full_name, "added": len(missing), "created_new": created,
            "message": f"Created folder playlist '{full_name}' ({len(missing)} songs)."}


def merge_two_playlists(api, profile, keep_pid, drop_pid):
    """Merge all unique tracks from drop_pid into user-chosen final destination keep_pid without duplicates."""
    if not keep_pid or not drop_pid or keep_pid == drop_pid:
        raise StopSync("Choose two different playlists to merge.")
    keep_pl = api.call("GET", f"/playlists/{keep_pid}?fields=id,name,owner(id)")
    drop_pl = api.call("GET", f"/playlists/{drop_pid}?fields=id,name,owner(id)")
    if (keep_pl.get("owner") or {}).get("id") != profile["id"]:
        raise StopSync("Final destination playlist must be owned by your account.")
    existing = set()
    for row in playlist_rows(api, keep_pid):
        u = item_uri(entry(row), ["track", "episode"])
        if u:
            existing.add(u)
    to_add = []
    for row in playlist_rows(api, drop_pid):
        u = item_uri(entry(row), ["track", "episode"])
        if u and u not in existing and not row.get("is_local"):
            existing.add(u)
            to_add.append(u)
    for group in batches(to_add, 100):
        api.call("POST", f"/playlists/{keep_pid}/items", {"uris": group})
    if (drop_pl.get("owner") or {}).get("id") == profile["id"]:
        api.call("DELETE", f"/playlists/{drop_pid}/followers")
    return {"kept": keep_pl.get("name", "Destination"), "added": len(to_add),
            "message": f"Merged '{drop_pl.get('name', 'playlist')}' into '{keep_pl.get('name', 'playlist')}' (+{len(to_add)} songs)."}


def build_duo_blend(api1, prof1, api2, prof2, name="Us · Couples Blend", mode="blend", target_scope="both", progress=None):
    """Create or update a shared Blend playlist for friends, couples, or best friends without duplicates."""
    clean_name = (name or "Us · Couples Blend").strip()[:80] or "Us · Couples Blend"
    if progress:
        progress(20, "Reading Account 1 & Account 2 favorites…")

    def _gather(api, prof):
        seen, out = set(), []
        res_t = api.call("GET", "/me/tracks?limit=50") or {}
        for row in res_t.get("items") or []:
            u = item_uri((row or {}).get("track") or {}, ["track"])
            if u and u not in seen:
                seen.add(u)
                out.append(u)
        pls = [p for p in (api.call("GET", "/me/playlists?limit=20") or {}).get("items") or []
               if p and p.get("id") and (p.get("owner") or {}).get("id") == prof["id"]
               and (p.get("name") or "").strip().casefold() != clean_name.casefold()]
        for p in pls[:3]:
            for row in playlist_rows(api, p["id"]):
                u = item_uri(entry(row), ["track"])
                if u and u not in seen and not row.get("is_local"):
                    seen.add(u)
                    out.append(u)
        return out

    u1 = _gather(api1, prof1)
    u2 = _gather(api2, prof2)
    set1, set2 = set(u1), set(u2)
    shared = [u for u in u1 if u in set2]
    union_n = max(len(set1 | set2), 1)
    match_pct = int(round((len(shared) * 100.0) / union_n))

    if mode == "shared":
        chosen = shared[:100]
    else:
        chosen = list(shared)
        cset = set(chosen)
        i, j = 0, 0
        while len(chosen) < 80 and (i < len(u1) or j < len(u2)):
            if i < len(u1):
                if u1[i] not in cset:
                    cset.add(u1[i])
                    chosen.append(u1[i])
                i += 1
            if len(chosen) < 80 and j < len(u2):
                if u2[j] not in cset:
                    cset.add(u2[j])
                    chosen.append(u2[j])
                j += 1

    if not chosen:
        raise StopSync("No overlapping or available tracks found yet. Sync both accounts and try again.")

    targets = []
    if target_scope in ("active", "both"):
        targets.append((api1, prof1, "Account 1"))
    if target_scope in ("next", "both") and prof2["id"] != prof1["id"]:
        targets.append((api2, prof2, "Account 2"))
    if not targets:
        targets.append((api1, prof1, "Account 1"))

    if progress:
        progress(65, f"Building '{clean_name}' ({len(chosen)} songs)…")
    labels = []
    for api, prof, lbl in targets:
        pl, created = create_playlist_unique(api, prof, clean_name, in_generes=False)
        pid = pl["id"]
        existing = set() if created else {entry(r).get("uri") for r in playlist_rows(api, pid) if entry(r).get("uri")}
        missing = [u for u in chosen if u not in existing]
        for group in batches(missing, 100):
            api.call("POST", f"/playlists/{pid}/items", {"uris": group})
        labels.append(lbl)
    if progress:
        progress(100, f"Created '{clean_name}'")
    return {
        "name": clean_name,
        "count": len(chosen),
        "shared_count": len(shared),
        "match_pct": match_pct,
        "message": f"Saved '{clean_name}' ({len(chosen)} songs · {len(shared)} shared · {match_pct}% match) on {' & '.join(labels)}.",
    }


