"""Spotify Web API client and personal library operations. No browser automation."""
from collections import Counter
import base64, hashlib, json, os, re, secrets, tempfile, time
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

API = "https://api.spotify.com/v1"
REDIRECT = "http://127.0.0.1:8765/callback"
SETTINGS = Path("/var/data/mixport")
READ = "user-read-private user-library-read user-follow-read playlist-read-private playlist-read-collaborative"
WRITE = READ + " user-library-modify user-follow-modify playlist-modify-public playlist-modify-private"
KINDS = {"track": "tracks", "album": "albums", "show": "shows", "episode": "episodes",
         "audiobook": "audiobooks", "artist": "following"}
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
        self.lock = Lock()
        self.path = path
        self.store = store
        self.key = path.name
        if store is not None:
            self.until = store.read(self.key) if store.exists(self.key) else 0
        else:
            self.until = read(path) if path.exists() else 0
        self.next = 0
        self.cancelled = False

    def check(self):
        if self.cancelled:
            raise StopSync("Disconnecting.")
        if self.until > time.time():
            stamp = datetime.fromtimestamp(self.until, timezone.utc).strftime("%d %b %H:%M:%S UTC")
            raise StopSync("Spotify request limit. Wait until " + stamp + " before retrying.")

    def request(self, req, timeout=40):
        with self.lock:
            self.check()
            time.sleep(max(0, self.next - time.monotonic()))
            self.check()
            self.next = time.monotonic() + 0.55
            try:
                with urlopen(req, timeout=timeout) as response:
                    raw = response.read()
                    return json.loads(raw) if raw.strip() else None
            except HTTPError as e:
                if e.code == 429:
                    raw = e.read()
                    header = e.headers.get("Retry-After", "")
                    seconds = int(header) if header.isdigit() else 3600
                    self.until = time.time() + max(seconds, 3600 if b"QUOTA_EXCEEDED" in raw else 60)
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
        refreshed = False
        for attempt in range(2):
            if time.monotonic() >= self.expires:
                self.update(exchange({"grant_type": "refresh_token", "refresh_token": self.refresh,
                                      "client_id": self.client}))
            req = Request(url, method=method, data=None if body is None else json.dumps(body).encode(),
                          headers={"Authorization": "Bearer " + self.access, "Content-Type": "application/json"})

            try:
                return GATE.request(req)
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
    return f"{profile.get('display_name') or 'Spotify user'} ({profile['id']})"


def cover_url(obj):
    for img in (obj or {}).get("images") or []:
        url = (img or {}).get("url") or ""
        if url.startswith("https://"):
            return url
    return ""


def preview_library(api, profile, limit=12):
    """Fetch lightweight cover art and counts for dashboard display."""
    playlists = []
    res_p = api.call("GET", f"/me/playlists?limit={limit}") or {}
    for p in res_p.get("items") or []:
        if not p or not p.get("id"):
            continue
        owner_id = (p.get("owner") or {}).get("id", "")
        meta = p.get("items") or p.get("tracks") or {}
        playlists.append({
            "id": p["id"],
            "name": (p.get("name") or "Playlist")[:60],
            "cover": cover_url(p),
            "owned": owner_id == profile["id"],
            "count": meta.get("total") if isinstance(meta, dict) else None,
        })
    tracks = []
    res_t = api.call("GET", f"/me/tracks?limit={limit}") or {}
    for row in res_t.get("items") or []:
        song = (row or {}).get("track") or {}
        uri = item_uri(song, ["track"])
        if not uri:
            continue
        artists = [((a or {}).get("name") or "").strip() for a in (song.get("artists") or []) if (a or {}).get("name")]
        tracks.append({
            "uri": uri,
            "name": (song.get("name") or "Track")[:60],
            "artist": (artists[0] if artists else "Unknown artist")[:60],
            "cover": cover_url(song.get("album")),
        })
    likes_total = res_t.get("total") if isinstance(res_t.get("total"), int) else len(tracks)
    return {"playlists": playlists, "tracks": tracks, "likes_total": likes_total}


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
        for row in pages(api, path, "artists" if kind == "artist" else None):
            uri = item_uri((row or {}).get(kind, row), [kind])
            if uri:
                saved[uri] = None
            else:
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


def deliver(api, profile, snap, source, mapping, commit, progress=None):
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
        copy_playlist(api, p, profile, source, destinations, mapping, commit, additive=True)


def copy_playlist(api, p, profile, source, destinations, mapping, commit, additive=False):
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


def sync_genres(api, profile, state, commit, progress=None):
    """Match explicit user rules only. Never send Spotify data to a model."""
    prefix = state["prefix"]
    registry = state.setdefault("genres", {})
    rules = parse_rules(state["rules"])
    tracks = {}
    groups = {}
    track_previews = []
    if progress:
        progress(15, "Reading Liked Songs…")
    for row in pages(api, "/me/tracks?limit=50"):
        song = (row or {}).get("track") or {}
        uri = item_uri(song, ["track"])
        if not uri:
            raise StopSync("An unavailable like prevented a complete read. Managed lists left alone.")
        labels = set()
        artists = song.get("artists") or []
        for artist in artists:
            labels.update(rules.get((artist or {}).get("name", "").strip().casefold(), ()))
        tracks[uri] = labels
        if len(track_previews) < 12:
            first_artist = ((artists[0] if artists else {}) or {}).get("name", "")
            track_previews.append({
                "uri": uri,
                "name": (song.get("name") or "Track")[:60],
                "artist": (first_artist or "Unknown artist")[:60],
                "cover": cover_url(song.get("album")),
            })
    for uri, labels in tracks.items():
        for label in sorted(labels or {""}):
            groups.setdefault(label, []).append(uri)
    expected = {}
    for label, items in groups.items():
        for i, chunk in enumerate(batches(items, 10000), 1):
            title = "Liked · " + (label or "Unclassified")
            if i > 1:
                title += f" ({i})"
            key = hashlib.sha256(json.dumps([label, i]).encode()).hexdigest()
            expected[key] = (title, chunk)

    if progress:
        progress(45, "Checking managed playlists…")
    all_playlists = [p for p in pages(api, "/me/playlists?limit=50") if p and p.get("id")]
    state["preview"] = {
        "playlists": [{
            "id": p["id"],
            "name": (p.get("name") or "Playlist")[:60],
            "cover": cover_url(p),
            "owned": (p.get("owner") or {}).get("id") == profile["id"],
            "count": ((p.get("items") or p.get("tracks") or {}).get("total")
                      if isinstance(p.get("items") or p.get("tracks"), dict) else None),
        } for p in all_playlists[:12]],
        "tracks": track_previews,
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
            progress(50 + int(idx * 48 / max(len(keys), 1)), f"Updating genre playlist {idx}/{max(len(keys), 1)}…", idx, len(keys))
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
            pending[key] = True
            commit()
            existing = api.call("POST", "/me/playlists", {"name": name[:100], "description": marker, "public": False})
            pid = existing["id"]
            registry[key] = record = {"id": pid}
            pending.pop(key, None)
            commit()
        elif existing.get("description") != marker or existing.get("public") is not False:
            raise StopSync("Check the privacy and description of your managed playlists.")
        digest = hashlib.sha256(json.dumps(sorted(desired)).encode()).hexdigest()
        revision = existing.get("snapshot_id")
        if revision and record.get("snapshot") == revision and record.get("digest") == digest:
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
        commit()
    return len(tracks), len(expected)


