"""One serialized worker. The current Spotify account is the source of truth."""
import base64, hashlib, json, secrets, time
from datetime import datetime, timezone
from queue import Queue, Empty
from threading import Lock
from cryptography.fernet import Fernet
import spotify_transfer as sp


def stamp(epoch=None):
    return datetime.fromtimestamp(epoch or time.time(), timezone.utc).strftime("%d %b %Y, %H:%M UTC")


def blank(client):
    return {"client": client, "active": None, "next": None, "auto": False, "rules": "",
            "prefix": "Mixport likes " + secrets.token_hex(12) + " / ", "genres": {},
            "snapshot": None, "copies": {}, "merge": {}, "preview": {}, "last": ""}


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
        self.due = time.time() + 3600
        self.expire()
        self.publish()

    def step(self, pct, phase, done=0, total=0):
        self.progress = {"pct": max(0, min(100, int(pct))), "phase": phase, "done": done, "total": total}

    def publish(self):
        d = self.data
        view = {k:d[k] for k in ("client", "rules", "auto", "last")}
        view["incomplete"] = d.get("incomplete", False)
        view["preview"] = d.get("preview") or {}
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
            elif job in ("sync", "snapshot", "merge", "transfer", "recover", "enable"):
                if time.monotonic() < self.last_click + 15 and self.last_click:
                    return "Wait 15 seconds between manual jobs."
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
                if self.data["auto"] and time.time() >= self.due:
                    self.submit("sync")
                continue
            if job == "stop":
                return
            try:
                self.expire()
                self.step(5, "Starting…")
                self.perform(job, arg)
            except (sp.SignInNeeded, sp.StopSync, sp.ApiError) as error:
                self.data["auto"] = False
                self.status = str(error) + " Automatic checks are off."
            except Exception:
                self.data["auto"] = False
                self.status = "Check incomplete. Check connection, disk and API settings. Automatic checks are off."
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
        if job == "connect":
            if not active or (arg["id"], arg["client"]) == (active["id"], active["client"]):
                d["active"] = arg
                self.status = "Connected. You can now prepare a transfer or enable liked-song checks."
            elif not dest or (dest["id"], dest["client"]) == (arg["id"], arg["client"]):
                arg["expires"] = time.time() + 86400
                d["incomplete"] = False
                d["next"] = arg
                self.status = "Review both listeners before transferring. No library changes yet."
            else:
                raise sp.StopSync("Cancel the pending destination before choosing a different account.")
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
            self.status = "Hourly checks paused. Existing Spotify playlists remain."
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
        api, profile = self.open(active)
        if job in ("sync", "enable"):
            if job == "enable":
                sp.parse_rules(arg)
                d.update(rules=arg, auto=True)
            if d["auto"]:
                count, lists = sp.sync_genres(api, profile, d, self.save, progress=self.step)
                self.status = f"Checked {count} likes across {lists} populated playlists."
            else:
                self.step(40, "Loading playlists and covers…")
                d["preview"] = sp.preview_library(api, profile)
                self.status = "Connection checked. Enable hourly playlists to mirror likes."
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

    def promote(self, dest):
        before = self.data
        fresh = blank(dest["client"])
        fresh.update(active={k:v for k,v in dest.items() if k != "expires"},
                     rules=before["rules"], auto=before["auto"], last=stamp())
        if before["active"]["id"] == dest["id"]:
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
