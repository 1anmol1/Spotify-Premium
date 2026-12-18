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
    return {"client": client, "active": None, "next": None, "pool": [], "audit": [], "auto": False, "smart": True,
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
    def __init__(self, client, secret, directory, store=None, vault_name="mixport.enc"):
        self.path = directory / vault_name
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
        self.progress = {"pct": 0, "phase": "Idle", "done": 0, "total": 0, "item_id": "", "target_id": "", "job_id": ""}
        self.live_feed = []
        self.errors = []
        self.health_report = {}
        self.queue_items = []
        self.cancelled_jobs = set()
        self.undo_specs = {}
        self._tok_cache = {}
        self.completed_seq = 0
        self.due = time.time() + 3600
        self.expire()
        self.publish()

    def record_error(self, source, msg):
        clean = str(msg or "Unexpected error")[:240]
        self.errors = ([{"time": stamp(), "source": str(source)[:32], "message": clean}] + self.errors)[:15]
        self.publish()

    def mark_tour_done(self):
        with self.lock:
            self.data["tour_done"] = True
            self.save()

    def clear_errors(self):
        self.errors = []
        self.publish()

    def add_access_request(self, item):
        with self.lock:
            reqs = self.data.setdefault("access_requests", [])
            req_id = secrets.token_urlsafe(8)
            entry = dict(item)
            entry["id"] = req_id
            entry["submitted_at"] = stamp()
            reqs.insert(0, entry)
            del reqs[50:]
            self.save()
            return entry

    def dismiss_access_request(self, req_id):
        with self.lock:
            reqs = self.data.get("access_requests") or []
            self.data["access_requests"] = [r for r in reqs if r.get("id") != req_id]
            self.save()

    def hide_audit_item(self, item_id):
        if not item_id:
            return
        with self.lock:
            d = self.data
            hids = d.setdefault("hidden_audit_ids", [])
            if item_id not in hids:
                hids.append(item_id)
            audit = list(d.get("audit") or [])
            found = next((x for x in audit if x.get("id") == item_id), None)
            d["audit"] = [x for x in audit if x.get("id") != item_id]
            hitems = d.setdefault("hidden_audit_items", [])
            if found and not any(x.get("id") == item_id for x in hitems):
                hitems.append(found)
            self.status = "Suggestion hidden (kept in hidden on future scans)."
            self.save()

    def unhide_audit_item(self, item_id=""):
        with self.lock:
            d = self.data
            hids = list(d.get("hidden_audit_ids") or [])
            hitems = list(d.get("hidden_audit_items") or [])
            audit = list(d.get("audit") or [])
            existing_ids = {x.get("id") for x in audit}
            if item_id:
                d["hidden_audit_ids"] = [i for i in hids if i != item_id]
                restored = [x for x in hitems if x.get("id") == item_id]
                d["hidden_audit_items"] = [x for x in hitems if x.get("id") != item_id]
                self.status = "Suggestion restored from hidden."
            else:
                d["hidden_audit_ids"] = []
                restored = hitems
                d["hidden_audit_items"] = []
                self.status = "Restored all hidden suggestions."
            for x in restored:
                if x.get("id") not in existing_ids:
                    audit.append(x)
                    existing_ids.add(x.get("id"))
            d["audit"] = audit
            self.save()

    def step(self, pct, phase, done=0, total=0, item_id="", target_id="", job_id=""):
        pct_i = max(0, min(100, int(pct)))
        self.progress = {"pct": pct_i, "phase": phase, "done": done, "total": total,
                         "item_id": item_id, "target_id": target_id, "job_id": job_id}
        if job_id:
            for q in self.queue_items:
                if q["id"] == job_id:
                    q["pct"] = pct_i
                    q["phase"] = phase
                    break

    def _display_acct(self, a):
        if not a:
            return None
        email = (a.get("email") or "").strip()
        raw_lbl = (a.get("label") or "").strip()
        aid = a.get("id") or ""
        if email:
            lbl = email
        elif aid and raw_lbl.endswith(f"({aid})"):
            lbl = raw_lbl[:-(len(aid) + 2)].strip() or "Spotify listener"
        else:
            lbl = raw_lbl or "Spotify listener"
        tier = (a.get("tier") or "").strip()
        return (lbl, a["client"][-6:], a.get("avatar", ""), email, tier)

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
        view["audit"] = d.get("audit") or []
        view["hidden_audit"] = list(d.get("hidden_audit_items") or [])
        view["errors"] = list(self.errors)
        view["health_report"] = dict(self.health_report) if self.health_report else {}
        if sp.GATE and sp.GATE.until <= time.time() and (self.status or "").startswith("Spotify request limit."):
            self.status = "Ready"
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
        view["access_requests"] = list(d.get("access_requests") or [])
        view["tour_done"] = bool(d.get("tour_done", False))
        view["admin_email"] = (d.get("admin_auth") or {}).get("email", "")
        pool_map = {}
        for a in list(d.get("pool") or []) + [d.get("active"), d.get("next")]:
            if a and a.get("id"):
                info = self._display_acct(a)
                pool_map[a["id"]] = {"id": a["id"], "label": info[0], "client": info[1],
                                     "avatar": info[2], "email": info[3], "tier": info[4]}
        view["pool"] = list(pool_map.values())
        view["copies"] = dict(d.get("copies") or {})
        view["rev_copies"] = dict(d.get("rev_copies") or {})
        for key in ("active", "next"):
            view[key] = self._display_acct(d[key])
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
            elif job in ("move", "create_playlist", "dedupe_playlist", "add_rec", "rename_playlist", "search_catalog", "remove_pool", "audit", "audit_apply", "duo_blend"):
                if time.monotonic() < self.last_click + 2 and self.last_click:
                    return "Wait a moment before the next move."
                self.last_click = time.monotonic()
            self.busy = True
            self.status = "Working…"
            self.jobs.put((job, payload))
        return ""

    def submit_queued(self, job, payload=None, title=""):
        with self.lock:
            if sp.GATE and sp.GATE.cancelled:
                return ""
            job_id = secrets.token_hex(5)
            arg = dict(payload or {})
            arg["_job_id"] = job_id
            entry = {
                "id": job_id,
                "job": job,
                "kind": arg.get("kind", ""),
                "item_id": arg.get("id") or arg.get("pid") or arg.get("undo_id") or "",
                "target": arg.get("target") or "",
                "direction": arg.get("direction") or "",
                "side": arg.get("side") or "",
                "title": title or arg.get("title") or arg.get("name") or job.replace("_", " ").title(),
                "status": "queued",
                "pct": 0,
                "phase": "Queued…",
                "message": "Queued — waiting for current task",
                "undoable": False,
            }
            self.queue_items = (self.queue_items + [entry])[-12:]
            self.busy = True
            self.jobs.put((job, arg))
        return job_id

    def cancel_or_undo(self, job_id):
        with self.lock:
            for q in self.queue_items:
                if q["id"] == job_id and q["status"] == "queued":
                    self.cancelled_jobs.add(job_id)
                    q["status"] = "undone"
                    q["pct"] = 0
                    q["undoable"] = False
                    q["phase"] = "Cancelled"
                    q["message"] = "Cancelled queued item."
                    self.completed_seq += 1
                    return {"ok": True, "cancelled": True, "message": q["message"]}
            if job_id not in self.undo_specs:
                return {"ok": False, "message": "Nothing reversible left for this item."}
        undo_jid = self.submit_queued("undo", {"undo_id": job_id}, title="Undo transfer")
        return {"ok": bool(undo_jid), "queued_undo": True, "job_id": undo_jid, "message": "Queued undo…"}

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
            job_id = arg.get("_job_id", "") if isinstance(arg, dict) else ""
            if job_id and job_id in self.cancelled_jobs:
                self.cancelled_jobs.discard(job_id)
                with self.lock:
                    self.busy = not self.jobs.empty()
                continue
            qitem = next((q for q in self.queue_items if q["id"] == job_id), None) if job_id else None
            if qitem:
                qitem["status"] = "running"
                qitem["pct"] = 5
                qitem["phase"] = "Starting…"
            try:
                self.expire()
                self.live_feed = []
                self.step(5, "Starting…", job_id=job_id)
                self.perform(job, arg)
                if qitem:
                    qitem["status"] = "done"
                    qitem["pct"] = 100
                    qitem["phase"] = "Completed"
                    qitem["message"] = self.status
                    qitem["undoable"] = job_id in self.undo_specs
            except (sp.SignInNeeded, sp.StopSync, sp.ApiError) as error:
                self.record_error(job, error)
                if job in ("sync", "enable", "transfer", "recover"):
                    self.data["auto"] = False
                    self.status = str(error) + " Automatic checks are off."
                else:
                    self.status = str(error)
                if qitem:
                    qitem["status"] = "error"
                    qitem["pct"] = 0
                    qitem["phase"] = "Error"
                    qitem["message"] = self.status
                    qitem["undoable"] = False
            except Exception:
                self.record_error(job, "Unexpected internal error during task execution.")
                if job in ("sync", "enable", "transfer", "recover"):
                    self.data["auto"] = False
                    self.status = "Check incomplete. Check connection, disk and API settings. Automatic checks are off."
                else:
                    self.status = "Action could not be completed. Check settings and try again."
                if qitem:
                    qitem["status"] = "error"
                    qitem["pct"] = 0
                    qitem["phase"] = "Error"
                    qitem["message"] = self.status
                    qitem["undoable"] = False
            finally:
                try:
                    if job != "erase":
                        self.save()
                except Exception:
                    self.record_error("storage", "Encrypted vault persistence failed.")
                    self.status = "Storage error. Check persistent disk or database permissions before continuing."
                self.due = time.time() + 3600
                self.step(0, "Idle")
                self.completed_seq += 1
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
        ck = (account["client"], account["token"])
        cached = self._tok_cache.get(ck)
        if cached and cached[1] > time.monotonic() + 60:
            init_tok = {"access_token": cached[0], "expires_in": int(cached[1] - time.monotonic()) + 60}
        else:
            init_tok = {"access_token": "", "expires_in": 0}
        api = sp.Spotify(account["client"], init_tok, rotate)
        api.refresh = account["token"]
        profile = api.call("GET", "/me")
        if api.access:
            self._tok_cache[(account["client"], api.refresh)] = (api.access, api.expires)
        if profile["id"] != account["id"]:
            raise sp.StopSync("Unexpected listener. Authorize the intended Spotify account again.")
        if isinstance(profile, dict):
            email = (profile.get("email") or "").strip()
            tier = (profile.get("product") or "").strip().capitalize()
            if email:
                account["email"] = email
                account["label"] = email
            if tier:
                account["tier"] = tier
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
            rec = {k: v for k, v in arg.items() if k in ("id", "client", "label", "avatar", "email", "tier", "token")}
            pool = d.setdefault("pool", [])
            idx_p = next((i for i, x in enumerate(pool) if x.get("id") == rec["id"]), None)
            if idx_p is not None:
                pool[idx_p] = rec
            elif len(pool) < 6:
                pool.append(rec)
            if arg.get("mode") == "pool":
                self.status = f"Added {rec['label']} to Multi-Account Sync pool."
                return
            mode = arg.get("mode", "slot")
            clean_arg = dict(arg)
            clean_arg.pop("mode", None)
            if mode == "replace_active" or (mode != "replace_next" and (not active or (clean_arg["id"], clean_arg["client"]) == (active["id"], active["client"]))):
                changed = bool(active and (clean_arg["id"], clean_arg["client"]) != (active["id"], active["client"]))
                d["active"] = clean_arg
                if changed:
                    d["preview"], d["copies"], d["snapshot"] = {}, {}, None
                    self.status = f"Switched Account 1 to {clean_arg['label']}. Press ↻ Sync to refresh library."
                else:
                    self.status = "Connected. You can now prepare a transfer or enable liked-song checks."
            elif mode == "replace_next" or not dest or (dest["id"], dest["client"]) == (clean_arg["id"], clean_arg["client"]):
                same_dest = bool(dest and (dest["id"], dest["client"]) == (clean_arg["id"], clean_arg["client"]))
                prev = dest if same_dest else {}
                clean_arg["expires"] = time.time() + 86400
                clean_arg.setdefault("prefix", prev.get("prefix") or ("Mixport likes " + secrets.token_hex(12) + " / "))
                clean_arg.setdefault("genres", prev.get("genres", {}))
                clean_arg.setdefault("creating", prev.get("creating", {}))
                clean_arg.setdefault("rules", prev.get("rules", ""))
                clean_arg.setdefault("auto", prev.get("auto", False))
                clean_arg.setdefault("smart", prev.get("smart", True))
                clean_arg.setdefault("preview", prev.get("preview", {}))
                if mode == "replace_next" and dest and not same_dest:
                    d["copies"], d["snapshot"] = {}, None
                d["incomplete"] = False
                d["next"] = clean_arg
                self.status = (f"Switched Account 2 to {clean_arg['label']}. Press ↻ Sync to refresh library."
                               if mode == "replace_next" and not same_dest else
                               "Review both listeners before transferring. No library changes yet.")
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
            job_id = (arg or {}).get("_job_id", "")
            direction = (arg or {}).get("direction", "forward")
            kind = (arg or {}).get("kind", "")
            item_id = (arg or {}).get("id", "")
            target_pid = (arg or {}).get("target") or None
            src_list = (arg or {}).get("src_list") or ""
            def _move_prog(pct, phase):
                self.step(pct, phase, item_id=item_id, target_id=target_pid or "", job_id=job_id)

            if direction in ("same_active", "same_next"):
                acct = dest if (direction == "same_next" and dest) else active
                if not acct or kind != "track":
                    raise sp.StopSync("Select a valid song and target playlist in your library.")
                if src_list and target_pid and src_list == target_pid:
                    raise sp.StopSync("Song is already in this playlist.")
                _move_prog(25, "Updating song destination in your library…")
                api, prof = self.open(acct)
                res = sp.transfer_item(api, api, prof, "track", item_id, target_pid, progress=_move_prog)
                removed_src = False
                if src_list and src_list not in ("__liked__", "top", "recent"):
                    try:
                        pl_info = api.call("GET", f"/playlists/{src_list}?fields=id,name,owner(id)")
                        if (pl_info.get("owner") or {}).get("id") == prof["id"]:
                            rows = [sp.entry(r).get("uri") for r in sp.playlist_rows(api, src_list)]
                            indices = [i for i, u in enumerate(rows) if u == item_id]
                            if indices:
                                api.call("DELETE", f"/playlists/{src_list}/items", {"items": [{"uri": item_id}]})
                                for pos in indices[1:]:
                                    api.call("POST", f"/playlists/{src_list}/items", {"uris": [item_id], "position": pos - 1})
                                removed_src = True
                    except Exception as err:
                        self.record_error("move_same", err)
                _move_prog(90, "Refreshing library…")
                if self.jobs.empty():
                    prev_c = dest.get("preview") if acct is dest else d.get("preview")
                    prev = sp.preview_library(api, prof, prev_cache=prev_c)
                    if acct is dest:
                        dest["preview"] = prev
                    else:
                        d["preview"] = prev
                if job_id and (res.get("added_uris") or removed_src):
                    self.undo_specs[job_id] = {
                        "kind": "track", "direction": direction, "uri": item_id,
                        "target": res.get("target") or target_pid or "__liked__",
                        "added_uris": list(res.get("added_uris") or []),
                        "restored_src": src_list if removed_src else "",
                    }
                    if len(self.undo_specs) > 15:
                        self.undo_specs.pop(next(iter(self.undo_specs)))
                self.status = ("Moved song to selected playlist." if removed_src else res["message"])
                d["last"] = stamp()
                return
            if not dest:
                raise sp.StopSync("Connect both accounts before dragging between canvases.")
            if direction == "reverse":
                src_acct, dst_acct = dest, active
                src_prev = dest.setdefault("preview", {})
            else:
                src_acct, dst_acct = active, dest
                src_prev = d.setdefault("preview", {})
            _move_prog(15, "Connecting accounts…")
            src_api, _ = self.open(src_acct)
            dst_api, dst_profile = self.open(dst_acct)
            res = sp.transfer_item(
                src_api, dst_api, dst_profile, kind, item_id, target_pid,
                progress=_move_prog,
                allow_merge_existing=((arg or {}).get("merge_existing") != "0"),
            )
            _move_prog(92, "Updating both canvases…")
            if kind == "playlist" and res.get("pid"):
                cmap = d.setdefault("rev_copies" if direction == "reverse" else "copies", {})
                cmap[item_id] = res["pid"]
            _remove_from_preview(src_prev, kind, item_id)
            if self.jobs.empty():
                dst_cache = d.get("preview") if direction == "reverse" else dest.get("preview")
                dst_prev = sp.preview_library(dst_api, dst_profile, prev_cache=dst_cache)
                if direction == "reverse":
                    d["preview"] = dst_prev
                else:
                    dest["preview"] = dst_prev
            if job_id and (res.get("added_uris") or res.get("created_new")):
                self.undo_specs[job_id] = {
                    "kind": kind, "direction": direction,
                    "uri": item_id if kind == "track" else "",
                    "src_id": item_id,
                    "target": res.get("target") or target_pid or "__liked__",
                    "pid": res.get("pid", ""), "name": res.get("name", ""),
                    "created_new": bool(res.get("created_new")),
                    "added_uris": list(res.get("added_uris") or []),
                }
                if len(self.undo_specs) > 15:
                    self.undo_specs.pop(next(iter(self.undo_specs)))
            self.status = res["message"]
            d["last"] = stamp()
            return
        if job == "undo":
            undo_id = (arg or {}).get("undo_id", "")
            spec = self.undo_specs.pop(undo_id, None)
            if not spec:
                raise sp.StopSync("This action can no longer be undone.")
            direction = spec.get("direction", "forward")
            if direction == "same_next":
                src_acct = dst_acct = dest
            elif direction == "same_active":
                src_acct = dst_acct = active
            elif direction == "reverse":
                src_acct, dst_acct = dest, active
            else:
                src_acct, dst_acct = active, dest
            if not dst_acct:
                raise sp.StopSync("Connected account missing for undo.")
            self.step(30, "Reverting transfer on Spotify…", job_id=(arg or {}).get("_job_id", ""))
            dst_api, dst_prof = self.open(dst_acct)
            src_api, src_prof = (self.open(src_acct) if (src_acct and src_acct is not dst_acct) else (dst_api, dst_prof))
            msg = sp.undo_transfer(src_api, dst_api, spec)
            if spec.get("kind") == "playlist" and spec.get("src_id"):
                cmap = d.get("rev_copies" if direction == "reverse" else "copies") or {}
                if cmap.get(spec["src_id"]) == spec.get("pid"):
                    cmap.pop(spec["src_id"], None)
            self.step(80, "Refreshing library…", job_id=(arg or {}).get("_job_id", ""))
            dst_prev = sp.preview_library(dst_api, dst_prof)
            if dst_acct is dest:
                dest["preview"] = dst_prev
            else:
                d["preview"] = dst_prev
            if src_acct and src_acct is not dst_acct:
                src_prev = sp.preview_library(src_api, src_prof)
                if src_acct is dest:
                    dest["preview"] = src_prev
                else:
                    d["preview"] = src_prev
            for q in self.queue_items:
                if q["id"] == undo_id:
                    q["status"] = "undone"
                    q["undoable"] = False
                    q["message"] = msg
                    break
            self.status = msg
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
            prev = sp.preview_library(api, profile, prev_cache=(dest.get("preview") if acct is dest else d.get("preview")))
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
            prev = sp.preview_library(api, profile, prev_cache=(dest.get("preview") if acct is dest else d.get("preview")))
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
        if job == "drop_folder":
            src_side = (arg or {}).get("src_side", "active")
            dst_side = (arg or {}).get("dst_side", "next")
            src_id = (arg or {}).get("src_id", "")
            folder_name = (arg or {}).get("folder_name", "").strip()
            mode = (arg or {}).get("mode", "folder")
            src_acct = dest if (src_side == "next" and dest) else active
            dst_acct = dest if (dst_side == "next" and dest) else active
            if not src_acct or not dst_acct or not src_id:
                raise sp.StopSync("Select a valid playlist and account.")
            self.step(20, "Connecting accounts…")
            src_api, _ = self.open(src_acct)
            dst_api, dst_prof = (self.open(dst_acct) if dst_acct is not src_acct else (src_api, self.open(dst_acct)[1]))
            if mode == "folder":
                res = sp.create_folder_playlist_copy(src_api, dst_api, dst_prof, src_id, folder_name, progress=self.step)
                if folder_name.casefold() == "generes":
                    (dest if dst_acct is dest else d)["allow_generes"] = True
            else:
                res = sp.transfer_item(src_api, dst_api, dst_prof, "playlist", src_id, progress=self.step)
            self.step(90, "Refreshing library…")
            prev = sp.preview_library(dst_api, dst_prof, prev_cache=(dest.get("preview") if dst_acct is dest else d.get("preview")))
            if dst_acct is dest:
                dest["preview"] = prev
            else:
                d["preview"] = prev
            self.status = res["message"]
            d["last"] = stamp()
            return
        if job in ("transfer", "recover"):
            if not dest:
                raise sp.StopSync("Connect Account 2 first.")
            direction = (arg.get("direction") if isinstance(arg, dict) else arg) or "forward"
            merge_conflicts = bool(arg.get("merge_conflicts")) if isinstance(arg, dict) else False
            if job == "transfer" and direction == "reverse":
                self.status = "Reading Account 2 library…"
                src_api, src_prof = self.open(dest)
                dst_api, dst_prof = self.open(active)
                if dest["id"] != active["id"]:
                    snap = sp.scan(src_api, src_prof, dest.get("prefix") or d["prefix"], progress=self.step)
                    self.status = "Transferring Account 2 → Account 1…"
                    sp.deliver(dst_api, dst_prof, snap, dest["id"], d.setdefault("rev_copies", {}), self.save, progress=self.step, merge_conflicts=merge_conflicts)
                self.step(92, "Refreshing Account 1 & Account 2…")
                d["preview"] = sp.preview_library(dst_api, dst_prof)
                dest["preview"] = sp.preview_library(src_api, src_prof)
                self.status = "Transferred library from Account 2 → Account 1 without duplicates."
                d["last"] = stamp()
                return
            d["incomplete"] = False
            skipped = 0
            target, profile = self.open(dest)
            if active["id"] != dest["id"]:
                if job == "recover":
                    if not d["snapshot"] or d["snapshot"]["expires"] <= time.time():
                        raise sp.StopSync("Temporary snapshot expired. Use a fresh transfer.")
                    snap = d["snapshot"]["content"]
                else:
                    self.status = "Reading Account 1 library…"
                    api, current = self.open(active)
                    snap = sp.scan(api, current, d["prefix"], progress=self.step)
                skipped = snap["skipped"]
                self.status = "Adding and verifying accessible library items…"
                sp.deliver(target, profile, snap, active["id"], d["copies"], self.save, progress=self.step, merge_conflicts=merge_conflicts)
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
            self.status = f"Found {len(recs)} similar songs not yet saved on {'Account 2' if dest else 'Account 1'}."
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
                self.status = f"Account 2: categorized {count} songs across {lists} genre playlists."
            elif dest.get("auto"):
                count, lists = sp.sync_genres(t_api, t_profile, dest, self.save, progress=self.step, live=self.push_live)
                self.status = f"Account 2: categorized {count} songs across {lists} genre playlists."
            else:
                self.step(50, "Loading destination covers…")
                dest["preview"] = sp.preview_library(t_api, t_profile, prev_cache=dest.get("preview"))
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
                d["preview"] = sp.preview_library(api, profile, prev_cache=d.get("preview"))
                self.status = "Connection checked. Enable auto-categorization to organize likes."
            if dest and job == "sync":
                try:
                    t_api, t_profile = self.open(dest)
                    if dest.get("auto"):
                        sp.sync_genres(t_api, t_profile, dest, self.save, live=self.push_live)
                    else:
                        dest["preview"] = sp.preview_library(t_api, t_profile, prev_cache=dest.get("preview"))
                except Exception:
                    pass
        if job == "duo_blend":
            if not dest:
                raise sp.StopSync("Connect Account 2 first to create a Friends / Couples Blend.")
            api1, prof1 = self.open(active)
            api2, prof2 = self.open(dest)
            b_name = (arg or {}).get("name") or "Us · Couples Blend"
            b_mode = (arg or {}).get("mode") or "blend"
            b_scope = (arg or {}).get("target_scope") or "both"
            res = sp.build_duo_blend(api1, prof1, api2, prof2, name=b_name, mode=b_mode, target_scope=b_scope, progress=self.step)
            try:
                if b_scope in ("active", "both"):
                    d["preview"] = sp.preview_library(api1, prof1, prev_cache=d.get("preview"))
                if b_scope in ("next", "both"):
                    dest["preview"] = sp.preview_library(api2, prof2, prev_cache=dest.get("preview"))
            except Exception as err:
                self.record_error("duo_blend_preview", err)
            self.status = res["message"]
            d["last"] = stamp()
            return
        if job == "audit":
            self.step(35, "Auditing library and generating suggestions…")
            active_state = {**d, **(active or {})}
            active_state["preview"] = d.get("preview") or {}
            active_state["allow_generes"] = bool(d.get("allow_generes", False))
            active_state["auto"] = bool(d.get("auto", False))
            all_items = sp.build_library_audit(active_state, dest)
            hidden_ids = set(d.get("hidden_audit_ids") or [])
            d["audit"] = [x for x in all_items if x.get("id") not in hidden_ids]
            if hidden_ids:
                by_id = {x.get("id"): x for x in all_items}
                prev_hidden = {x.get("id"): x for x in (d.get("hidden_audit_items") or []) if x.get("id")}
                d["hidden_audit_items"] = [by_id.get(i) or prev_hidden[i] for i in d["hidden_audit_ids"] if (i in by_id or i in prev_hidden)]
            self.status = f"Library review ready: {len(d['audit'])} suggested improvement(s)."
            d["last"] = stamp()
            return
        if job == "audit_apply":
            audit_items = list(d.get("audit") or [])
            if not audit_items:
                raise sp.StopSync("Scan library for suggestions first.")
            mode = (arg or {}).get("mode", "selected")
            if mode == "all":
                if not (arg or {}).get("confirm_all"):
                    raise sp.StopSync("Tick the confirmation box to grant permission for all changes together.")
                chosen = audit_items
            else:
                want_ids = set((arg or {}).get("ids") or [])
                chosen = [s for s in audit_items if s.get("id") in want_ids]
            if not chosen:
                raise sp.StopSync("Check the permission box on at least one suggestion before applying.")
            applied_ids = set()
            notes = []
            opened = {}
            def _get_open(s_key, acct_obj):
                if s_key not in opened:
                    opened[s_key] = self.open(acct_obj)
                return opened[s_key]

            for idx_c, item in enumerate(chosen, 1):
                self.step(int((idx_c - 1) * 90 / len(chosen)) + 8, f"Applying {idx_c}/{len(chosen)}: {item.get('title', '')[:36]}…")
                kind = item.get("kind")
                side = item.get("side", "active")
                tgt_state = dest if (side == "next" and dest) else d
                tgt_acct = dest if (side == "next" and dest) else active
                tgt_api, tgt_prof = _get_open(side, tgt_acct)
                if kind in ("create_generes", "categorize_genres"):
                    tgt_state["allow_generes"] = True
                    tgt_state["smart"] = True
                    tgt_state["include_playlists"] = True
                    tgt_state["auto"] = True
                    c_cnt, l_cnt = sp.sync_genres(tgt_api, tgt_prof, tgt_state, self.save, live=self.push_live)
                    notes.append(f"Organized {c_cnt} songs across {l_cnt} genre playlists")
                elif kind == "rename_playlist":
                    clean = sp.rename_playlist(tgt_api, tgt_prof, item["pid"], item["new_name"])
                    if item["new_name"].startswith("Generes · "):
                        tgt_state["allow_generes"] = True
                    notes.append(f"Moved → {clean}")
                elif kind == "merge_playlists":
                    merge_targets = (arg or {}).get("merge_targets") or {}
                    opts = [o.get("id") for o in (item.get("options") or []) if o.get("id")]
                    keep_pid = merge_targets.get(item["id"]) if merge_targets.get(item["id"]) in opts else (opts[0] if opts else "")
                    drop_pid = next((pid for pid in opts if pid != keep_pid), "")
                    if keep_pid and drop_pid:
                        res = sp.merge_two_playlists(tgt_api, tgt_prof, keep_pid, drop_pid)
                        notes.append(res["message"])
                elif kind == "dedupe_all":
                    res = sp.remove_all_duplicates(tgt_api, tgt_prof, item["pid"])
                    notes.append(f"Deduped {res['removed']} copy(s)")
                elif kind == "move_missing":
                    if not dest:
                        raise sp.StopSync("Connect Account 2 before moving missing items.")
                    src_api, _ = _get_open("active", active)
                    dst_api, dst_prof = _get_open("next", dest)
                    moved_n = 0
                    uris = [u for u in (item.get("uris") or []) if u]
                    for group in sp.batches(uris, 40):
                        flags = dst_api.call("GET", "/me/library/contains?" + sp.urlencode({"uris": ",".join(group)}))
                        missing = [u for u, fl in zip(group, flags) if fl is not True] if isinstance(flags, list) else group
                        if missing:
                            dst_api.call("PUT", "/me/library?" + sp.urlencode({"uris": ",".join(missing)}))
                            moved_n += len(missing)
                    pl_ids = item.get("pl_ids") or []
                    if pl_ids:
                        dests_list = [p for p in sp.pages(dst_api, "/me/playlists?limit=50") if p and (p.get("owner") or {}).get("id") == dst_prof["id"]]
                        for pid_m in pl_ids:
                            r = sp.transfer_item(src_api, dst_api, dst_prof, "playlist", pid_m, dests=dests_list)
                            if not r.get("duplicate"):
                                moved_n += 1
                    notes.append(f"Moved {moved_n} missing items Account 1 → Account 2")
                applied_ids.add(item["id"])
            self.step(95, "Refreshing library views…")
            try:
                api_a, prof_a = _get_open("active", active)
                d["preview"] = sp.preview_library(api_a, prof_a, prev_cache=d.get("preview"))
                if dest:
                    api_n, prof_n = _get_open("next", dest)
                    dest["preview"] = sp.preview_library(api_n, prof_n, prev_cache=dest.get("preview"))
            except Exception as err:
                self.record_error("audit_refresh", err)
            d["audit"] = [s for s in audit_items if s.get("id") not in applied_ids]
            self.status = f"Applied {len(applied_ids)} approved change(s): " + ("; ".join(notes) or "Done.")
            d["last"] = stamp()
            return
        elif job in ("snapshot", "merge"):
            if job == "snapshot":
                snap = sp.scan(api, profile, d["prefix"], progress=self.step)
                d["snapshot"] = {"expires": time.time()+3600, "content":snap}
                self.status = (f"Temporary snapshot ready. {len(snap['saved'])} saved items and follows, "
                               f"{len(snap['owned'])} owned lists, {snap['skipped']} unavailable items.")
            else:
                target_side = arg.get("side", "active") if isinstance(arg, dict) else "active"
                if target_side == "next":
                    target_acct = d.get("next")
                    if not target_acct:
                        raise sp.StopSync("Connect Account 2 first.")
                    t_api, t_prof = _get_open("next", target_acct)
                else:
                    target_acct, t_api, t_prof = active, api, profile
                snap = sp.scan(t_api, t_prof, d["prefix"], progress=self.step)
                items = list(snap["saved"])
                for p in snap["owned"]:
                    if p["id"] not in d["merge"].values() and (p.get("name") or "").strip().casefold() != "library mix":
                        items.extend(p["uris"])
                songs = list(dict.fromkeys(t for t in items if t.startswith("spotify:track:")))
                if not songs or len(songs) > 10000:
                    raise sp.StopSync("Merge requires 1–10,000 distinct available songs.")
                dests = [p for p in sp.pages(t_api, "/me/playlists?limit=50") if p and p.get("owner")]
                mix_key = "mix/" + target_acct["id"]
                if mix_key not in d["merge"]:
                    existing_mix = next((p for p in dests if (p.get("name") or "").strip().casefold() == "library mix" and (p.get("owner") or {}).get("id") == t_prof["id"]), None)
                    if existing_mix:
                        d["merge"][mix_key] = existing_mix["id"]
                        self.save()
                plan = {"id":"mix", "name":"Library mix", "description":"My combined tracks",
                        "public":False, "uris":songs}
                sp.copy_playlist(t_api, plan, t_prof, mix_key, dests, d["merge"], self.save, additive=True)
                try:
                    prev_c = target_acct.get("preview") if target_side == "next" else d.get("preview")
                    prev = sp.preview_library(t_api, t_prof, prev_cache=prev_c)
                    if target_side == "next":
                        target_acct["preview"] = prev
                    else:
                        d["preview"] = prev
                except Exception as err:
                    self.record_error("merge_preview", err)
                self.status = f"Library mix updated from {len(songs)} unique track IDs. Manual changes are retained."
        d["last"] = stamp()

    def run_admin_health_check(self, origin, sessions_count=0, attempts_count=0, worker_alive=True):
        """Run safe Admin diagnostics across storage, server config, rate limits, and Spotify API connectivity."""
        d = self.data
        checks = []
        # 1. Storage check
        try:
            t0 = time.monotonic()
            ok_store = self.store.exists(self.key) if self.store is not None else self.path.exists()
            ms = int((time.monotonic() - t0) * 1000)
            backend = "MongoDB Atlas (encrypted vault)" if self.store is not None else f"Local file ({self.path.name})"
            checks.append({"name": "Encrypted Storage", "status": "ok" if ok_store else "warn",
                           "detail": f"{backend} · {'Reachable' if ok_store else 'Not saved yet'} ({ms} ms)"})
        except Exception as err:
            self.record_error("health_storage", err)
            checks.append({"name": "Encrypted Storage", "status": "error", "detail": str(err)[:160]})

        # 2. Spotify Rate Limit & Developer App Config
        u_stats = sp.GATE.usage_stats() if sp.GATE else {}
        if sp.GATE and sp.GATE.until > time.time():
            wait_s = int(sp.GATE.until - time.time())
            checks.append({"name": "Spotify Rate Limit & Pace", "status": "warn",
                           "detail": f"Cooldown active for {wait_s}s until {stamp(sp.GATE.until)}"})
        else:
            checks.append({"name": "Spotify Rate Limit & Pace", "status": "ok" if u_stats.get("status", "ok") == "ok" else "warn",
                           "detail": f"{u_stats.get('prediction', 'API ready')} · {u_stats.get('calls_30s', 0)} req/30s · {u_stats.get('total_calls', 0)} total"})
        checks.append({"name": "Developer App & Origin", "status": "ok" if origin.startswith("https://") else "warn",
                       "detail": f"Client ID …{d.get('client','')[-6:]} · Origin {origin} · Callback {sp.REDIRECT}"})

        # 3. Live Spotify API Account Health (Old + New)
        for label, acct in (("Account 1 API", d.get("active")), ("Account 2 API", d.get("next"))):
            if not acct:
                checks.append({"name": label, "status": "warn", "detail": "Not connected"})
                continue
            try:
                t1 = time.monotonic()
                api, prof = self.open(acct)
                ms = int((time.monotonic() - t1) * 1000)
                tier = (prof.get("product") or "unknown").capitalize()
                checks.append({"name": label, "status": "ok",
                               "detail": f"Connected ({acct['label']}) · Tier: {tier} · {ms} ms"})
            except Exception as err:
                self.record_error(label, err)
                checks.append({"name": label, "status": "error", "detail": str(err)[:180]})

        # 4. Worker, Auto-Scheduler & Security Sessions
        next_due = max(0, int(self.due - time.time()))
        checks.append({"name": "Background Worker & Scheduler",
                       "status": "ok" if worker_alive else "error",
                       "detail": f"Worker {'running' if worker_alive else 'stopped'} · Auto-check {'on' if (d.get('auto') or (d.get('next') or {}).get('auto')) else 'paused'} (next cycle ~{next_due // 60}m)"})
        checks.append({"name": "Sessions & Auth Guard",
                       "status": "warn" if attempts_count >= 4 else "ok",
                       "detail": f"Active sessions: {sessions_count} · Provisioned users: {len(d.get('users') or {})} · Recent failed logins (5m): {attempts_count}"})

        self.health_report = {"checked_at": stamp(), "checks": checks}
        self.publish()
        return self.health_report

    def player_snapshot(self, side="active"):
        d = self.data
        acct = d.get("next") if (side == "next" and d.get("next")) else d.get("active")
        if not acct:
            return {"ok": False, "eligible": False, "active": False, "devices": [], "track": None, "message": "Connect Spotify first."}
        cache = getattr(self, "_player_cache", None)
        if cache is None:
            cache = {}
            self._player_cache = cache
        hit = cache.get(side)
        if hit and hit[0] > time.monotonic():
            return hit[1]
        try:
            api, prof = self.open(acct)
            res = sp.player_state(api, profile=prof)
            cache[side] = (time.monotonic() + 8.0, res)
            return res
        except (sp.SignInNeeded, sp.StopSync, sp.ApiError) as err:
            return {"ok": False, "eligible": False, "active": False, "devices": [], "track": None, "message": str(err)}

    def player_act(self, side, cmd, arg=None):
        d = self.data
        acct = d.get("next") if (side == "next" and d.get("next")) else d.get("active")
        if not acct:
            return {"ok": False, "eligible": False, "active": False, "devices": [], "track": None, "message": "Connect Spotify first."}
        try:
            api, prof = self.open(acct)
            return sp.player_command(api, cmd, arg, profile=prof)
        except (sp.SignInNeeded, sp.StopSync, sp.ApiError) as err:
            return {"ok": False, "eligible": False, "active": False, "devices": [], "track": None, "message": str(err)}

    def player_sdk_token(self, side="active"):
        d = self.data
        acct = d.get("next") if (side == "next" and d.get("next")) else d.get("active")
        if not acct:
            return {"ok": False, "eligible": False, "message": "Connect Spotify first."}
        try:
            api, prof = self.open(acct)
            return sp.player_sdk_token(api, prof)
        except (sp.SignInNeeded, sp.StopSync, sp.ApiError) as err:
            return {"ok": False, "eligible": False, "message": str(err)}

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
