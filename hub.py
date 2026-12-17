"""One serialized worker. The current Spotify account is the source of truth."""
import base64, hashlib, json, os, re, secrets, time
from datetime import datetime, timezone
from queue import Queue, Empty
from threading import Lock
from cryptography.fernet import Fernet
import spotify_transfer as sp


def stamp(epoch=None):
    return datetime.fromtimestamp(epoch or time.time(), timezone.utc).strftime("%d %b %Y, %H:%M UTC")


def blank(client):
    return {"client": client, "active": None, "next": None, "pool": [], "auto": False, "smart": True,
            "allow_generes": False, "include_playlists": False, "rules": "", "genre_summary": [], "recommendations": [],
            "search_results": [], "search_query": "", "insights": {},
            "prefix": "Mixport likes " + secrets.token_hex(12) + " / ", "genres": {},
            "snapshot": None, "copies": {}, "merge": {}, "preview": {}, "users": {}, "admin_auth": {}, "last": ""}


def hash_password(password, salt_hex=None):
    salt = salt_hex or os.urandom(16).hex()
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), 200_000).hex()
    return salt, digest


def _remove_from_preview(preview, kind, item_id):
    if not isinstance(preview, dict):
        return
    if kind == "playlist":
        preview["playlists"] = [p for p in (preview.get("playlists") or []) if p.get("id") != item_id]
    elif kind == "track":
        uri = item_id if item_id.startswith("spotify:") else f"spotify:track:{item_id}"
        for key in ("tracks", "liked"):
            if key in preview:
                preview[key] = [t for t in (preview.get(key) or []) if t.get("uri") != uri]
        if isinstance(preview.get("likes_total"), int) and preview["likes_total"] > 0:
            preview["likes_total"] -= 1
        for pl in preview.get("playlists") or []:
            if pl.get("tracks"):
                before = len(pl["tracks"])
                pl["tracks"] = [t for t in pl["tracks"] if t.get("uri") != uri]
                if len(pl["tracks"]) < before and isinstance(pl.get("count"), int) and pl["count"] > 0:
                    pl["count"] -= 1


class Hub:
    def __init__(self, client, secret, directory, store=None):
        self.path = directory / "mixport.enc"
        self.store = store
        self.key = self.path.name
        self.cipher = Fernet(base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest()))
        if store is not None:
            raw = store.read(self.key) if store.exists(self.key) else None
        else:
            raw = sp.read(self.path) if self.path.exists() else None
        self.data = json.loads(self.cipher.decrypt(raw.encode())) if raw is not None else blank(client)
        self.lock = Lock()
        self.jobs = Queue()
        self.busy = False
        self.last_click = 0
        self.status = "Ready"
        self.progress = {"pct": 0, "phase": "Idle", "done": 0, "total": 0}
        self.live_feed = []
        self.due = time.time() + 3600
        self.expire()
        self.publish()

    def step(self, pct, phase, done=0, total=0):
        self.progress = {"pct": max(0, min(100, int(pct))), "phase": phase, "done": done, "total": total}

    def push_live(self, item):
        self.live_feed = (self.live_feed + [item])[-14:]

    def publish(self):
        d = self.data
        view = {k:d[k] for k in ("client", "rules", "auto", "last")}
        view["smart"] = d.get("smart", True)
        view["allow_generes"] = bool(d.get("allow_generes", False))
        view["include_playlists"] = bool(d.get("include_playlists", False))
        view["genre_summary"] = d.get("genre_summary") or []
        view["recommendations"] = d.get("recommendations") or []
        view["search_results"] = d.get("search_results") or []
        view["search_query"] = d.get("search_query") or ""
        view["insights"] = d.get("insights") or {}
        view["incomplete"] = d.get("incomplete", False)
        view["preview"] = d.get("preview") or {}
        dest = d.get("next") or {}
        view["next_preview"] = dest.get("preview") or {}
        view["next_auto"] = bool(dest.get("auto", False))
        view["next_smart"] = bool(dest.get("smart", True))
        view["next_allow_generes"] = bool(dest.get("allow_generes", False))
        view["next_include_playlists"] = bool(dest.get("include_playlists", False))
        view["next_genre_summary"] = dest.get("genre_summary") or []
        view["next_rules"] = dest.get("rules", "")
        view["users"] = sorted((d.get("users") or {}).keys())
        view["admin_email"] = (d.get("admin_auth") or {}).get("email", "")
        pool_map = {}
        for a in list(d.get("pool") or []) + [d.get("active"), d.get("next")]:
            if a and a.get("id"):
                pool_map[a["id"]] = {"id": a["id"], "label": a["label"], "client": a["client"][-6:], "avatar": a.get("avatar", "")}
        view["pool"] = list(pool_map.values())
        for key in ("active", "next"):
            a = d[key]
            view[key] = (a["label"], a["client"][-6:], a.get("avatar", "")) if a else None
        view["backup"] = stamp(d["snapshot"]["expires"]) if d["snapshot"] else ""

        view["rev"] = secrets.token_urlsafe(24)
        self.view = view

    def save(self):
        token = self.cipher.encrypt(json.dumps(self.data).encode()).decode()
        if self.store is not None:
            self.store.persist(self.key, token)
        else:
            sp.persist(self.path, token)
        self.publish()

    def expire(self):
        d = self.data
        if d["snapshot"] and d["snapshot"]["expires"] <= time.time():
            d["snapshot"] = None
            self.save()
        if d["next"] and d["next"]["expires"] <= time.time():
            d["next"] = None
            d["incomplete"] = False
            d["copies"] = {}
            self.save()
            self.status = "The destination authorization was discarded after 24 hours. Connect it again."

    def submit(self, job, payload=None, revision=None):
        with self.lock:
            if revision is not None and revision != self.view["rev"]:
                return "The accounts or snapshot changed. Review the dashboard again."
            if job == "erase":
                sp.GATE.cancelled = True
            elif self.busy or sp.GATE.cancelled:
                return "A task is running. Refresh before trying again."
            elif job in ("sync", "snapshot", "merge", "transfer", "recover", "enable", "enable_target", "sync_target", "recommend", "insights", "multi_sync"):
                if time.monotonic() < self.last_click + 15 and self.last_click:
                    return "Wait 15 seconds between manual jobs."
                self.last_click = time.monotonic()
            elif job in ("move", "create_playlist", "dedupe_playlist", "add_rec", "rename_playlist", "search_catalog", "remove_pool"):
                if time.monotonic() < self.last_click + 2 and self.last_click:
                    return "Wait a moment before the next move."
                self.last_click = time.monotonic()
            self.busy = True
            self.status = "Working…"
            self.jobs.put((job, payload))
        return ""

    def run(self):
        while True:
            try:
                job, arg = self.jobs.get(timeout=5)
            except Empty:
                self.expire()
                if (self.data["auto"] or (self.data.get("next") or {}).get("auto")) and time.time() >= self.due:
                    self.submit("sync")
                continue
            if job == "stop":
                return
            try:
                self.expire()
                self.live_feed = []
                self.step(5, "Starting…")
                self.perform(job, arg)
            except (sp.SignInNeeded, sp.StopSync, sp.ApiError) as error:
                if job in ("sync", "enable", "transfer", "recover"):
                    self.data["auto"] = False
                    self.status = str(error) + " Automatic checks are off."
                else:
                    self.status = str(error)
            except Exception:
                if job in ("sync", "enable", "transfer", "recover"):
                    self.data["auto"] = False
                    self.status = "Check incomplete. Check connection, disk and API settings. Automatic checks are off."
                else:
                    self.status = "Action could not be completed. Check settings and try again."
            finally:
                try:
                    if job != "erase":
                        self.save()
                except Exception:
                    self.status = "Storage error. Check persistent disk or database permissions before continuing."
                self.due = time.time() + 3600
                self.step(0, "Idle")
                with self.lock:
                    self.busy = not self.jobs.empty()
                arg = None

    def verify_admin_password(self, pw_in, env_password):
        auth = self.data.get("admin_auth") or {}
        if auth.get("hash") and auth.get("salt"):
            _, digest = hash_password(pw_in or "", auth["salt"])
            if secrets.compare_digest(digest, auth["hash"]):
                return True
        return secrets.compare_digest((env_password or "").encode(), (pw_in or "").encode())

    def verify_admin(self, email_in, pw_in, env_email, env_password):
        norm = (email_in or "").strip().casefold()
        cfg = ((self.data.get("admin_auth") or {}).get("email") or env_email or "").strip().casefold()
        if cfg:
            if norm != cfg:
                return ""
            return cfg if self.verify_admin_password(pw_in, env_password) else ""
        if norm in ("", "admin") and self.verify_admin_password(pw_in, env_password):
            return "admin"
        return ""

    def verify_user(self, email, password):
        norm = (email or "").strip().casefold()
        record = (self.data.get("users") or {}).get(norm)
        if not record or not password:
            return ""
        _, digest = hash_password(password, record["salt"])
        return norm if secrets.compare_digest(digest, record["hash"]) else ""

    def open(self, account):
        def rotate(token):
            account["token"] = token
            self.save()
        api = sp.Spotify(account["client"], {"access_token": "", "expires_in": 0}, rotate)
        api.refresh = account["token"]
        profile = api.call("GET", "/me")
        if profile["id"] != account["id"]:
            raise sp.StopSync("Unexpected listener. Authorize the intended Spotify account again.")
        return api, profile

    def perform(self, job, arg=None):
        d = self.data
        active = d["active"]
        dest = d["next"]
        if job == "erase":
            if self.store is not None:
                self.store.remove(self.key)
            else:
                self.path.unlink(missing_ok=True)
            self.data = blank(d["client"])
            self.publish()
            self.status = "Local connections and library data erased."
            sp.GATE.cancelled = False
            return
        if job == "set_admin":
            email = ((arg or {}).get("email") or "").strip().casefold()
            pw = (arg or {}).get("password") or ""
            if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email) or email == "admin":
                raise sp.StopSync("Enter a valid admin email address.")
            if email in (d.get("users") or {}):
                raise sp.StopSync("That email belongs to a standard user. Remove it from users first.")
            auth = dict(d.get("admin_auth") or {})
            auth["email"] = email
            if pw:
                if len(pw) < 8:
                    raise sp.StopSync("Admin password must be at least 8 characters.")
                salt, digest = hash_password(pw)
                auth["salt"], auth["hash"] = salt, digest
            d["admin_auth"] = auth
            self.status = f"Admin login updated for {email}."
            return
        if job == "add_user":
            email = ((arg or {}).get("email") or "").strip().casefold()
            pw = (arg or {}).get("password") or ""
            if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email) or email == "admin":
                raise sp.StopSync("Enter a valid user email address.")
            if len(pw) < 8:
                raise sp.StopSync("User password must be at least 8 characters.")
            users = d.setdefault("users", {})
            if email not in users and len(users) >= 25:
                raise sp.StopSync("Maximum 25 user accounts supported.")
            salt, digest = hash_password(pw)
            users[email] = {"salt": salt, "hash": digest, "created": stamp()}
            self.status = f"User account saved for {email}."
            return
        if job == "remove_user":
            email = ((arg or {}).get("email") or "").strip().casefold()
            users = d.setdefault("users", {})
            if email in users:
                del users[email]
                self.status = f"Removed user access for {email}."
            else:
                self.status = "User account not found."
            return
        if job == "connect":
            rec = {k: v for k, v in arg.items() if k in ("id", "client", "label", "avatar", "token")}
            pool = d.setdefault("pool", [])
            idx_p = next((i for i, x in enumerate(pool) if x.get("id") == rec["id"]), None)
            if idx_p is not None:
                pool[idx_p] = rec
            elif len(pool) < 6:
                pool.append(rec)
            if arg.get("mode") == "pool":
                self.status = f"Added {rec['label']} to Multi-Account Sync pool."
                return
            clean_arg = dict(arg)
            clean_arg.pop("mode", None)
            if not active or (clean_arg["id"], clean_arg["client"]) == (active["id"], active["client"]):
                d["active"] = clean_arg
                self.status = "Connected. You can now prepare a transfer or enable liked-song checks."
            elif not dest or (dest["id"], dest["client"]) == (clean_arg["id"], clean_arg["client"]):
                prev = dest or {}
                clean_arg["expires"] = time.time() + 86400
                clean_arg.setdefault("prefix", prev.get("prefix") or ("Mixport likes " + secrets.token_hex(12) + " / "))
                clean_arg.setdefault("genres", prev.get("genres", {}))
                clean_arg.setdefault("creating", prev.get("creating", {}))
                clean_arg.setdefault("rules", prev.get("rules", ""))
                clean_arg.setdefault("auto", prev.get("auto", False))
                clean_arg.setdefault("smart", prev.get("smart", True))
                clean_arg.setdefault("preview", prev.get("preview", {}))
                d["incomplete"] = False
                d["next"] = clean_arg
                self.status = "Review both listeners before transferring. No library changes yet."
            else:
                raise sp.StopSync("Cancel the pending destination before choosing a different account.")
            return
        if job == "remove_pool":
            pid = ((arg or {}).get("id") or "").strip()
            d["pool"] = [x for x in (d.get("pool") or []) if x.get("id") != pid]
            self.status = "Removed account from Multi-Account Sync pool."
            return
        if job == "multi_sync":
            sources = list(dict.fromkeys((arg or {}).get("sources") or []))
            target_id = ((arg or {}).get("target") or "").strip()
            by_id = {a["id"]: a for a in ([active, dest] + (d.get("pool") or [])) if a and a.get("id")}
            dst_acct = by_id.get(target_id)
            if not dst_acct:
                raise sp.StopSync("Select a connected destination account to receive songs.")
            src_accts = [by_id[s] for s in sources if s in by_id and s != target_id]
            if not src_accts:
                raise sp.StopSync("Select at least one source account different from the destination account.")
            dst_api, dst_profile = self.open(dst_acct)
            copies = d.setdefault("copies", {})
            total_saved, total_pls = 0, 0
            for idx_s, src_acct in enumerate(src_accts, 1):
                self.step(int((idx_s - 1) * 90 / len(src_accts)) + 5, f"Reading {src_acct['label']} ({idx_s}/{len(src_accts)})…")
                src_api, src_prof = self.open(src_acct)
                snap = sp.scan(src_api, src_prof, d["prefix"])
                self.step(int((idx_s - 0.4) * 90 / len(src_accts)) + 5, f"Syncing {src_acct['label']} → {dst_acct['label']}…")
                sp.deliver(dst_api, dst_profile, snap, src_acct["id"], copies, self.save)
                total_saved += len(snap.get("saved") or [])
                total_pls += len(snap.get("owned") or [])
            self.step(95, "Refreshing destination preview…")
            prev = sp.preview_library(dst_api, dst_profile)
            if active and dst_acct["id"] == active["id"]:
                d["preview"] = prev
            if dest and dst_acct["id"] == dest["id"]:
                dest["preview"] = prev
            self.status = f"Synced {len(src_accts)} account(s) ({total_saved} saved items, {total_pls} playlists) into {dst_acct['label']} without duplicates."
            d["last"] = stamp()
            return
        if job == "cancel":
            d["incomplete"] = False
            d["next"], d["copies"], d["snapshot"] = None, {}, None
            self.status = "Destination and temporary snapshot discarded. Completed Spotify changes remain."
            return
        if not active:
            raise sp.StopSync("Connect your existing account first.")
        if job == "pause":
            d["auto"] = False
            self.status = "Hourly checks paused for Current account. Existing Spotify playlists remain."
            return
        if job == "pause_target":
            if dest:
                dest["auto"] = False
            self.status = "Hourly checks paused for Destination account. Existing Spotify playlists remain."
            return
        if job == "move":
            if not dest:
                raise sp.StopSync("Connect both accounts before dragging between canvases.")
            direction = (arg or {}).get("direction", "forward")
            kind = (arg or {}).get("kind", "")
            item_id = (arg or {}).get("id", "")
            target_pid = (arg or {}).get("target") or None
            if direction == "reverse":
                src_acct, dst_acct = dest, active
                src_prev = dest.setdefault("preview", {})
            else:
                src_acct, dst_acct = active, dest
                src_prev = d.setdefault("preview", {})
            self.step(20, "Connecting accounts…")
            src_api, _ = self.open(src_acct)
            dst_api, dst_profile = self.open(dst_acct)
            self.step(55, "Transferring and checking duplicates…")
            res = sp.transfer_item(src_api, dst_api, dst_profile, kind, item_id, target_pid)
            self.step(85, "Updating both canvases…")
            _remove_from_preview(src_prev, kind, item_id)
            dst_prev = sp.preview_library(dst_api, dst_profile)
            if direction == "reverse":
                d["preview"] = dst_prev
            else:
                dest["preview"] = dst_prev
            self.status = res["message"]
            d["last"] = stamp()
            return
        if job == "create_playlist":
            side = (arg or {}).get("side", "active")
            name = (arg or {}).get("name", "")
            in_generes = bool((arg or {}).get("in_generes"))
            acct = dest if (side == "next" and dest) else active
            api, profile = self.open(acct)
            self.step(45, "Creating genre playlist…" if in_generes else "Creating playlist…")
            pl, created = sp.create_playlist_unique(api, profile, name, in_generes=in_generes)
            if in_generes:
                (dest if acct is dest else d)["allow_generes"] = True
            self.step(80, "Refreshing library…")
            prev = sp.preview_library(api, profile)
            if acct is dest:
                dest["preview"] = prev
            else:
                d["preview"] = prev
            self.status = (f"Created playlist '{pl['name']}'." if created else f"Playlist '{pl['name']}' already exists in Generes — duplicate prevented.")
            d["last"] = stamp()
            return
        if job == "rename_playlist":
            side = (arg or {}).get("side", "active")
            pid = (arg or {}).get("pid", "")
            name = (arg or {}).get("name", "")
            acct = dest if (side == "next" and dest) else active
            api, profile = self.open(acct)
            self.step(50, "Renaming playlist…")
            clean = sp.rename_playlist(api, profile, pid, name)
            prev = sp.preview_library(api, profile)
            if acct is dest:
                dest["preview"] = prev
            else:
                d["preview"] = prev
            self.status = f"Renamed playlist to '{clean}'."
            d["last"] = stamp()
            return
        if job == "dedupe_playlist":
            side = (arg or {}).get("side", "active")
            pid = (arg or {}).get("pid", "")
            uri = (arg or {}).get("uri", "")
            acct = dest if (side == "next" and dest) else active
            api, profile = self.open(acct)
            self.step(40, "Removing duplicate song…")
            res = sp.remove_duplicate_from_playlist(api, profile, pid, uri)
            self.step(80, "Refreshing playlist…")
            prev = sp.preview_library(api, profile)
            if acct is dest:
                dest["preview"] = prev
            else:
                d["preview"] = prev
            self.status = res["message"]
            d["last"] = stamp()
            return
        if job in ("transfer", "recover"):
            if not dest:
                raise sp.StopSync("Connect a destination first.")
            d["incomplete"] = False
            skipped = 0
            target, profile = self.open(dest)
            if active["id"] != dest["id"]:
                if job == "recover":
                    if not d["snapshot"] or d["snapshot"]["expires"] <= time.time():
                        raise sp.StopSync("Temporary snapshot expired. Use a fresh transfer.")
                    snap = d["snapshot"]["content"]
                else:
                    self.status = "Reading the current library…"
                    api, current = self.open(active)
                    snap = sp.scan(api, current, d["prefix"], progress=self.step)
                skipped = snap["skipped"]
                self.status = "Adding and verifying accessible library items…"
                sp.deliver(target, profile, snap, active["id"], d["copies"], self.save, progress=self.step)
                if skipped:
                    d["incomplete"] = True
                    raise sp.StopSync(f"{skipped} unavailable or local items were skipped. Check both libraries. Use the separate acceptance button to finish.")
            self.step(98, "Finalizing transfer…")
            self.promote(dest)
            return
        if job == "accept":
            if not dest or not d.get("incomplete"):
                raise sp.StopSync("No partial transfer to accept.")
            self.open(dest)
            self.promote(dest)
            return
        if job == "search_catalog":
            q = (arg or {}).get("q", "")
            self.step(50, "Searching Spotify catalog…")
            items = sp.search_catalog(self.open(active)[0], q)
            d["search_results"] = items
            d["search_query"] = q
            self.status = f"Found {len(items)} catalog matches for '{q}'."
            d["last"] = stamp()
            return
        if job == "recommend":
            src_api, _ = self.open(active)
            dst_acct = dest or active
            dst_api, _ = (self.open(dst_acct) if dst_acct is not active else (src_api, None))
            recs = sp.recommend_similar(src_api, dst_api, d, progress=self.step)
            d["recommendations"] = recs
            self.status = f"Found {len(recs)} similar songs not yet saved on {'New account' if dest else 'your account'}."
            d["last"] = stamp()
            return
        if job == "add_rec":
            dst_acct = dest or active
            dst_api, dst_profile = self.open(dst_acct)
            uri = (arg or {}).get("uri", "")
            target_pid = (arg or {}).get("target") or "__liked__"
            recs = d.get("recommendations") or []
            if uri == "__all__":
                uris = [r["uri"] for r in recs if r.get("uri")]
                if not uris:
                    raise sp.StopSync("No recommended songs left to add.")
                if target_pid == "__liked__":
                    for group in sp.batches(uris, 40):
                        flags = dst_api.call("GET", "/me/library/contains?" + sp.urlencode({"uris": ",".join(group)}))
                        missing = [u for u, f in zip(group, flags) if f is not True] if isinstance(flags, list) else group
                        if missing:
                            dst_api.call("PUT", "/me/library?" + sp.urlencode({"uris": ",".join(missing)}))
                else:
                    existing = set(sp.entry(row).get("uri") for row in sp.playlist_rows(dst_api, target_pid) if sp.entry(row).get("uri"))
                    missing = [u for u in uris if u not in existing]
                    for group in sp.batches(missing, 100):
                        dst_api.call("POST", f"/playlists/{target_pid}/items", {"uris": group})
                d["recommendations"] = []
                if dest:
                    dest["preview"] = sp.preview_library(dst_api, dst_profile)
                else:
                    d["preview"] = sp.preview_library(dst_api, dst_profile)
                self.status = f"Added {len(uris)} recommended songs to {'New' if dest else 'Current'} account."
            else:
                res = sp.transfer_item(dst_api, dst_api, dst_profile, "track", uri, target_pid)
                d["recommendations"] = [r for r in recs if r.get("uri") != uri]
                if d.get("search_results"):
                    d["search_results"] = [r for r in d["search_results"] if r.get("uri") != uri]
                if dest:
                    dest["preview"] = sp.preview_library(dst_api, dst_profile)
                else:
                    d["preview"] = sp.preview_library(dst_api, dst_profile)
                self.status = res["message"]
            d["last"] = stamp()
            return
        if job == "insights":
            acct = dest if ((arg or {}).get("side") == "next" and dest) else active
            api, _ = self.open(acct)
            self.step(40, "Loading Top Tracks & Recently Played…")
            d["insights"] = sp.fetch_insights(api)
            self.status = ("Reconnect Spotify once to grant Top Tracks & Recently Played permissions."
                           if d["insights"].get("needs_reauth") else "Loaded Top Tracks, Top Artists & Recently Played.")
            d["last"] = stamp()
            return
        if job in ("enable_target", "sync_target"):
            if not dest:
                raise sp.StopSync("Connect a destination account first.")
            t_api, t_profile = self.open(dest)
            dest.setdefault("prefix", "Mixport likes " + secrets.token_hex(12) + " / ")
            dest.setdefault("genres", {})
            dest.setdefault("creating", {})
            if job == "enable_target":
                if isinstance(arg, dict):
                    if not arg.get("allow_generes"):
                        raise sp.StopSync('Allow creating the "Generes" folder group before categorizing songs.')
                    dest["allow_generes"] = True
                    rules_text = arg.get("rules", dest.get("rules", ""))
                    sp.parse_rules(rules_text)
                    dest["rules"] = rules_text
                    dest["smart"] = bool(arg.get("smart", True))
                    dest["include_playlists"] = bool(arg.get("include_playlists", False))
                else:
                    sp.parse_rules(arg or "")
                    dest["rules"] = arg or ""
                    dest["smart"] = True
                    dest["include_playlists"] = False
                dest["auto"] = True
            if job == "sync_target" and arg == "__cat__":
                if not dest.get("allow_generes"):
                    raise sp.StopSync('Allow creating the "Generes" folder group before categorizing songs.')
                count, lists = sp.sync_genres(t_api, t_profile, dest, self.save, progress=self.step, live=self.push_live)
                self.status = f"New account: categorized {count} songs across {lists} genre playlists."
            elif dest.get("auto"):
                count, lists = sp.sync_genres(t_api, t_profile, dest, self.save, progress=self.step, live=self.push_live)
                self.status = f"New account: categorized {count} songs across {lists} genre playlists."
            else:
                self.step(50, "Loading destination covers…")
                dest["preview"] = sp.preview_library(t_api, t_profile)
                self.status = "Destination library loaded."
            d["last"] = stamp()
            return
        api, profile = self.open(active)
        if job in ("sync", "enable"):
            if job == "enable":
                if isinstance(arg, dict):
                    if not arg.get("allow_generes"):
                        raise sp.StopSync('Allow creating the "Generes" folder group before categorizing songs.')
                    d["allow_generes"] = True
                    rules_text = arg.get("rules", d.get("rules", ""))
                    sp.parse_rules(rules_text)
                    d["rules"] = rules_text
                    d["smart"] = bool(arg.get("smart", True))
                    d["include_playlists"] = bool(arg.get("include_playlists", False))
                else:
                    sp.parse_rules(arg or "")
                    d["rules"] = arg or ""
                    d["smart"] = d.get("smart", True)
                    d["include_playlists"] = False
                d["auto"] = True
            if job == "sync" and arg == "__cat__":
                if not d.get("allow_generes"):
                    raise sp.StopSync('Allow creating the "Generes" folder group before categorizing songs.')
                count, lists = sp.sync_genres(api, profile, d, self.save, progress=self.step, live=self.push_live)
                self.status = f"Categorized {count} songs across {lists} genre playlists."
            elif d["auto"]:
                count, lists = sp.sync_genres(api, profile, d, self.save, progress=self.step, live=self.push_live)
                self.status = f"Categorized {count} songs across {lists} genre playlists."
            else:
                self.step(40, "Loading playlists and covers…")
                d["preview"] = sp.preview_library(api, profile)
                self.status = "Connection checked. Enable auto-categorization to organize likes."
            if dest and job == "sync":
                try:
                    t_api, t_profile = self.open(dest)
                    if dest.get("auto"):
                        sp.sync_genres(t_api, t_profile, dest, self.save, live=self.push_live)
                    else:
                        dest["preview"] = sp.preview_library(t_api, t_profile)
                except Exception:
                    pass
        elif job in ("snapshot", "merge"):
            snap = sp.scan(api, profile, d["prefix"], progress=self.step)
            if job == "snapshot":
                d["snapshot"] = {"expires": time.time()+3600, "content":snap}
                self.status = (f"Temporary snapshot ready. {len(snap['saved'])} saved items and follows, "
                               f"{len(snap['owned'])} owned lists, {snap['skipped']} unavailable items.")
            else:
                items = list(snap["saved"])
                for p in snap["owned"]:
                    if p["id"] not in d["merge"].values():
                        items.extend(p["uris"])
                songs = list(dict.fromkeys(t for t in items if t.startswith("spotify:track:")))
                if not songs or len(songs) > 10000:
                    raise sp.StopSync("Merge requires 1–10,000 distinct available songs.")
                dests = [p for p in sp.pages(api, "/me/playlists?limit=50") if p and p.get("owner")]
                plan = {"id":"mix", "name":"Library mix", "description":"My combined tracks",
                        "public":False, "uris":songs}
                sp.copy_playlist(api, plan, profile, "mix/"+active["id"], dests, d["merge"], self.save, additive=True)
                self.status = f"Library mix updated from {len(songs)} unique track IDs. Manual changes are retained."
        d["last"] = stamp()

    def player_snapshot(self, side="active"):
        d = self.data
        acct = d.get("next") if (side == "next" and d.get("next")) else d.get("active")
        if not acct:
            return {"ok": False, "eligible": False, "active": False, "devices": [], "track": None, "message": "Connect Spotify first."}
        try:
            api, _ = self.open(acct)
            return sp.player_state(api)
        except (sp.SignInNeeded, sp.StopSync, sp.ApiError) as err:
            return {"ok": False, "eligible": False, "active": False, "devices": [], "track": None, "message": str(err)}

    def player_act(self, side, cmd, arg=None):
        d = self.data
        acct = d.get("next") if (side == "next" and d.get("next")) else d.get("active")
        if not acct:
            return {"ok": False, "eligible": False, "active": False, "devices": [], "track": None, "message": "Connect Spotify first."}
        try:
            api, _ = self.open(acct)
            return sp.player_command(api, cmd, arg)
        except (sp.SignInNeeded, sp.StopSync, sp.ApiError) as err:
            return {"ok": False, "eligible": False, "active": False, "devices": [], "track": None, "message": str(err)}

    def promote(self, dest):
        before = self.data
        fresh = blank(dest["client"])
        fresh.update(active={k:v for k,v in dest.items() if k not in ("expires", "preview", "genres", "creating", "prefix", "rules", "auto", "smart")},
                     rules=dest.get("rules") or before["rules"],
                     auto=bool(dest.get("auto") or before["auto"]),
                     smart=dest.get("smart", before.get("smart", True)),
                     allow_generes=bool(dest.get("allow_generes") or before.get("allow_generes", False)),
                     include_playlists=bool(dest.get("include_playlists") or before.get("include_playlists", False)),
                     preview=dest.get("preview", {}),
                     users=before.get("users", {}),
                     admin_auth=before.get("admin_auth", {}),
                     last=stamp())
        if dest.get("genres"):
            for key in ("prefix", "genres", "creating"):
                fresh[key] = dest.get(key, fresh[key])
        elif before["active"]["id"] == dest["id"]:
            for key in ("prefix", "genres", "merge", "creating"):
                fresh[key] = before.get(key, {})
        self.data = fresh
        try:
            self.save()
        except Exception:
            self.data = before
            raise
        self.status = "Setup switched. Previous local login removed. Check the destination in Spotify."
        if fresh["auto"]:
            try:
                self.perform("sync")
                self.status = "Setup switched. Old login removed. " + self.status
            except Exception:
                fresh["auto"] = False
                self.status = "Setup switched. Old login removed. Managed playlists paused after an error. Check your rules and access."
