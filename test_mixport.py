"""Offline tests. All listeners and OAuth responses are synthetic."""
import io, json, re, secrets, tempfile, time, unittest
from html import unescape
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlsplit, parse_qs
from starlette.testclient import TestClient
import app
import spotify_transfer as s
from hub import Hub

class Account:
    def __init__(self,k):
        self.profile={'account_id':k,'id':k,'display_name':k,'product':'premium'}
        self.access=f'fake-access-{k}'
        self.expires=time.monotonic()+3600
        self.items=set()
        self.playlists={}
        self.fail=False
        self.expired=False
        self.playing=None
        self.queued=[]
    def add(self,pid,songs,rev):
        self.playlists[pid]={'id':pid,'name':pid,'owner':self.profile,'uri':'spotify:playlist:'+pid,'description':'','public':False,'snapshot_id':str(rev),'songs':songs}
    def call(self,m,url,body=None):
        u=urlsplit(url); p=u.path; q=parse_qs(u.query)
        if self.expired: raise s.SignInNeeded("login expired")
        if p=='/me': return self.profile
        if p=='/me/playlists' and m=='GET': return dict(items=list(self.playlists.values()),next=None)
        if p=='/me/playlists' and m=='POST':
            pid=self.profile['id']+'copy'+str(len(self.playlists))
            self.add(pid,[],1)
            self.playlists[pid].update(body)
            return self.playlists[pid]
        if '/items' in p:
            pl=self.playlists[p.split('/')[2]]
            if self.fail: raise OSError('network offline')
            if m=='DELETE':
                remove={t['uri'] for t in body['items']}
                pl['songs']=[x for x in pl['songs'] if x not in remove]
                pl['snapshot_id']=str(int(pl['snapshot_id'])+1)
                return {}
            if m=='POST':
                pos = body.get('position')
                if pos is None:
                    pl['songs'].extend(body['uris'])
                else:
                    for offset, u in enumerate(body['uris']):
                        pl['songs'].insert(pos + offset, u)
                pl['snapshot_id']=str(int(pl['snapshot_id'])+1)
                return {}
            return dict(items=[{'item':{'uri':t,'name':t,'artists':[{'name':'Example Band'}]}} for t in pl['songs']],next=None)
        if p=='/search':
            if 'track' in q.get('type', [''])[0]:
                return {'tracks':{'items':[
                    {'uri':'spotify:track:sim1','name':'Similar Beat','artists':[{'name':'Example Band'}],'album':{'name':'Sim Album'},'duration_ms':195000},
                    {'uri':'spotify:track:a','name':'track a','artists':[{'name':'Example Band'}],'album':{'name':'A'},'duration_ms':180000},
                ]}}
            return {'playlists':{'items':[
                {'name':'Best Phonk Gym Mix','description':'brazilian phonk vibes','owner':{'id':'other_user'}},
                {'name':'Spotify Editorial','description':'rock','owner':{'id':'spotify'}},
            ]}}
        if p=='/me/top/tracks':
            return {'items':[{'uri':'spotify:track:a','name':'Top Song','artists':[{'name':'Example Band'}],'album':{'name':'Top'},'duration_ms':200000}]}
        if p=='/me/top/artists':
            return {'items':[{'name':'Example Band','uri':'spotify:artist:1'}]}
        if p=='/me/player/recently-played':
            return {'items':[{'track':{'uri':'spotify:track:b','name':'Recent Song','artists':[{'name':'Example Band'}],'album':{'name':'Rec'},'duration_ms':180000},'played_at':'2026-12-17T10:00:00Z'}]}
        if p=='/me/player/currently-playing':
            return {}
        if p=='/me/player/devices':
            return {'devices':[{'id':'dev1','name':'Desk PC','type':'Computer','is_active':True,'volume_percent':70}]}
        if p=='/me/player/play':
            uri = (body or {}).get('uris', ['spotify:track:a'])[0] if (body or {}).get('uris') else 'spotify:track:a'
            self.playing = {'is_playing':True,'shuffle_state':False,'repeat_state':'off','progress_ms':12000,
                            'device':{'id':'dev1','name':'Desk PC','volume_percent':70},
                            'item':{'uri':uri,'name':'Playing Track','artists':[{'name':'Example Band'}],'album':{'name':'Mix'},'duration_ms':180000}}
            return {}
        if p=='/me/player/pause':
            if self.playing:
                self.playing['is_playing'] = False
            return {}
        if p=='/me/player/queue':
            self.queued.append(q.get('uri', [''])[0])
            return {}
        if p in ('/me/player/next', '/me/player/previous', '/me/player/shuffle', '/me/player/repeat', '/me/player/volume'):
            return {}
        if p=='/me/player':
            if m=='PUT':
                return {}
            return self.playing
        if p.startswith('/playlists/'):
            parts = p.split('/')
            pid = parts[2]
            if len(parts) > 3 and parts[3] == 'followers' and m == 'DELETE':
                self.playlists.pop(pid, None)
                return {}
            pl=self.playlists[pid]
            if m=='PUT': pl.update(body)
            return pl
        if p.startswith('/me/library'):
            group=q['uris'][0].split(',')
            if m=='PUT': self.items.update(group)
            elif m=='DELETE': self.items.difference_update(group)
            else: return [uri in self.items for uri in group]
            return
        if p=='/me/following': return {'artists':{'items':[],'next':None}}
        kind=next(k for k,v in s.KINDS.items() if '/me/'+v==p)
        vals=[{kind:{'uri':v,'artists':[{'name':'Example Band'}]}} for v in self.items if v.startswith('spotify:'+kind+':')]
        return {'items':vals,'next':None}

track=lambda name:'spotify:track:'+name


class Tests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.client = "a"*32
        self.key = secrets.token_urlsafe(36)
        self.passwd = secrets.token_urlsafe(32)
        self.h = Hub(self.client,self.key,self.root)
        self.accounts = {k:Account(k) for k in ["source","target","third"]}
        self.old,self.new,self.third = self.accounts.values()
        self.old.items.update([track("a"), track("b"),"spotify:album:abc"])
        self.old.add("mylist",[track("b"),track("b"),track("c")],1)
        self.h.open = lambda a:(self.accounts[a["id"]],self.accounts[a["id"]].profile)
        self.connect("source")
        s.GATE = s.Gate(self.root/"cooldown.json")

    def connect(self,uid,cid=None):
        self.h.perform("connect",{"id":uid, "client":cid or self.client, "label":uid,"token":"fake-token-"+uid})

    def test_repeat_and_unlike(self):
        self.new.items.add(track("existing"))
        self.connect("target")
        self.new.fail=True
        with self.assertRaises(OSError):
            self.h.perform("transfer")
        self.assertEqual(self.h.data["active"]["id"],"source")
        self.new.fail=False
        self.h.perform("transfer")
        self.assertEqual(len(self.new.playlists),1)
        self.assertEqual(next(iter(self.new.playlists.values()))["songs"],self.old.playlists["mylist"]["songs"])
        self.assertIn(track("existing"),self.new.items)
        self.assertNotIn("fake-token-source",json.dumps(self.h.data))
        self.assertNotIn("fake-token-target",self.h.path.read_text())
        self.new.items.remove(track("b"))
        self.connect("third","b"*32)
        self.h.perform("transfer")
        h2 = Hub(self.client,self.key,self.root)
        self.assertEqual(h2.data["client"],"b"*32)
        self.assertEqual(h2.data["active"]["id"],"third")
        self.assertNotIn(track("b"),self.third.items)
        self.h.perform("erase")
        self.assertFalse(self.h.path.exists())

    def test_genres_and_merge(self):
        self.h.perform("enable","Pop = Example Band\nIndie = example band")
        self.assertEqual(len(self.old.playlists),3)
        self.old.items.remove(track("b"))
        self.h.perform("sync")
        self.assertEqual(self.old.playlists["mylist"]["songs"].count(track("b")),2)
        for p in self.old.playlists.values():
            if p["name"].startswith("Liked ·"):
                self.assertEqual(p["songs"], [track("a")])
        self.h.perform("merge")
        self.h.perform("merge")
        self.assertEqual(len(self.old.playlists),4)
        self.assertEqual(sorted(list(self.old.playlists.values())[-1]["songs"]),[track("a"),track("b"),track("c")])

    def test_expiry_and_recovery(self):
        self.h.perform("snapshot")
        self.connect("target","b"*32)
        self.old.expired=True
        self.h.perform("recover")
        self.assertEqual(self.old.items,self.new.items)
        self.assertIsNone(self.h.data["snapshot"])
        self.h.perform("snapshot")
        self.h.data["snapshot"]["expires"]=1
        self.h.expire()
        self.assertIsNone(self.h.data["snapshot"])

    def test_blocked(self):
        with patch.object(s,"urlopen",side_effect=HTTPError("x",403,"",{},io.BytesIO(b""))) as fake:
            with self.assertRaises(s.StopSync):
                s.GATE.request("x")
            fake.assert_called_once()
        with patch.object(s,"urlopen",side_effect=HTTPError("x",429,"",{"Retry-After":"7200"},io.BytesIO(b"QUOTA_EXCEEDED"))) as fake:
            with self.assertRaises(s.StopSync):
                s.GATE.request("x")
            fresh=s.Gate(self.root/"cooldown.json")
            self.assertGreater(fresh.until,time.time()+7100)
            with self.assertRaises(s.StopSync):
                fresh.request("x")
            fake.assert_called_once()

    def test_pwa(self):
        base="https://example.test"
        website=app.build(self.client,base,self.passwd,self.key,self.root)
        with TestClient(website, base_url=base,headers={"Origin":base}) as c:
            logged_out = c.get("/").text
            self.assertNotIn("Your library", logged_out)
            self.assertNotIn('id="login-form"', logged_out)
            self.assertIn("Interactive Mixport Workspace", logged_out)
            self.assertIn("spotify-shell", logged_out)
            self.assertIn("center-stage", logged_out)
            self.assertIn("Screen 1", logged_out)
            self.assertIn("Why Music Listeners Use Mixport", logged_out)
            self.assertIn("/request-access", logged_out)
            login_pg = c.get("/login").text
            self.assertIn("Welcome back", login_pg)
            self.assertIn("auth-shell", login_pg)
            self.assertIn("auth-continue", login_pg)
            self.assertIn("auth-step-pass", login_pg)
            about_pub = c.get("/about")
            self.assertEqual(about_pub.status_code, 200)
            self.assertIn("What is Mixport?", about_pub.text)
            req_pg = c.get("/request-access")
            self.assertEqual(req_pg.status_code, 200)
            self.assertIn("Request Access to Mixport", req_pg.text)
            req_post = c.post("/request-access", data={
                "full_name": "Alex Rivera",
                "spotify_email": "alex@example.com",
                "tier": "Spotify Premium",
                "accounts_count": "2 accounts (Account 1 ↔ Account 2 Transfer)",
                "use_case": "Transfer my playlists cleanly",
                "consent": "1",
            })
            self.assertEqual(req_post.status_code, 200)
            self.assertIn("Access request submitted", req_post.text)

            # Admin sees the request in /settings, creates user directly from it with password, and sees Added Users
            c.post("/login", data={"password": self.passwd})
            settings_pg = c.get("/settings").text
            self.assertIn("Pending Access Requests (1)", settings_pg)
            self.assertIn("alex@example.com", settings_pg)
            self.assertIn("✓ Create Account", settings_pg)
            self.assertIn("Manage App Users (0 added)", settings_pg)
            s_nonce = re.search(r'name="nonce" value="([^"]+)"', settings_pg).group(1)
            s_rev = website.state.hub.view["rev"]
            req_id = website.state.hub.view["access_requests"][0]["id"]
            c.post("/admin/users/add", data={
                "nonce": s_nonce, "revision": s_rev, "req_id": req_id,
                "email": "alex@example.com", "user_password": "AlexUserPass1!",
            })
            for _ in range(50):
                if "alex@example.com" in website.state.hub.view["users"]:
                    break
                time.sleep(.02)
            settings_after = c.get("/settings").text
            self.assertIn("Pending Access Requests (0)", settings_after)
            self.assertIn("Manage App Users (1 added)", settings_after)
            self.assertIn("alex@example.com", settings_after)
            for path in app.STATIC:
                r=c.get("/"+path)
                self.assertEqual(r.status_code,200)
                self.assertNotIn(self.key,r.text)
            self.assertEqual(c.get("/manifest.webmanifest").json()["display"],"standalone")
            self.assertEqual(c.get("/callback?state=bad&code=bad").status_code,400)
            login=c.post("/login",data={"password":self.passwd})
            self.assertIn("Your library",login.text)
            self.assertNotIn("style=", login.text)
            self.assertIn("mobile-web-app-capable", login.text)
            self.assertNotIn("apple-mobile-web-app-capable", login.text)
            self.assertEqual(login.headers["cache-control"],"no-store")
            self.assertEqual(c.get("/.env").status_code,404)
            nonce=re.search('name="nonce" value="([^"]+)"',login.text)[1]
            self.assertEqual(c.post("/sync",data={"nonce":nonce},headers={"Origin":"https://evil.test"}).status_code,403)
            self.assertEqual(c.post("/sync",data={"nonce":"bad"}).status_code,403)
            authorize=c.post("/authorize",data={"nonce":nonce})
            link=unescape(re.search('href="(https://accounts.spotify.com/authorize[^"]+)"',authorize.text)[1])
            q=parse_qs(urlsplit(link).query)
            self.assertEqual(q["code_challenge_method"],["S256"])
            self.assertEqual(q["redirect_uri"],[base+"/callback"])
            cb="/callback?code=fake&state="+q["state"][0]
            with patch.object(s,"exchange",return_value={"access_token":"fake","refresh_token":"hiddenRefresh","expires_in":3600}), patch.object(s.Spotify,"call",return_value=self.old.profile):
                confirm=c.get(cb)
                self.assertIn("Confirm listener",confirm.text)
                self.assertNotIn("hiddenRefresh",confirm.text)
                self.assertEqual(c.get(cb).status_code,400)
                c.post("/confirm",data={"nonce":nonce})
                for _ in range(50):
                    if website.state.hub.view["active"]: break
                    time.sleep(.02)
                self.assertIn("Account 1",c.get("/").text)
                self.assertIn("source",c.get("/").text)
                self.assertEqual(c.post("/sync",data={"nonce":nonce,"revision":"stale"}).status_code,409)
                self.assertNotIn("Your library",c.post("/logout",data={"nonce":nonce}).text)

    def test_mongo_store(self):
        class FakeCollection:
            def __init__(self):
                self.docs = {}
            def find_one(self, query, projection=None):
                doc = self.docs.get(query["_id"])
                return dict(doc) if doc else None
            def update_one(self, query, update, upsert=False):
                self.docs[query["_id"]] = {"_id": query["_id"], **update["$set"]}
            def delete_one(self, query):
                self.docs.pop(query["_id"], None)

        col = FakeCollection()
        store = s.MongoState("mongodb://unused", collection=col)
        gate = s.Gate(self.root / "cooldown.json", store=store)
        s.GATE = gate
        with patch.object(s, "urlopen", side_effect=HTTPError("x", 429, "", {"Retry-After": "120"}, io.BytesIO(b""))):
            with self.assertRaises(s.StopSync):
                gate.request("x")
        self.assertGreater(s.Gate(self.root / "cooldown.json", store=store).until, time.time() + 100)

        h1 = Hub(self.client, self.key, self.root, store=store)
        h1.perform("connect", {"id": "source", "client": self.client, "label": "source", "token": "fake-token"})
        h1.save()
        self.assertIn("mixport.enc", col.docs)
        self.assertNotIn("fake-token", col.docs["mixport.enc"]["data"])

        h2 = Hub(self.client, self.key, self.root, store=store)
        self.assertEqual(h2.data["active"]["id"], "source")
        h2.perform("erase")
        self.assertNotIn("mixport.enc", col.docs)
        self.assertIn("cooldown.json", col.docs)

    def test_covers_and_status_endpoint(self):
        self.assertEqual(s.cover_url({"images": [{"url": "javascript:alert(1)"}]}), "")
        self.assertEqual(s.cover_url({"images": [{"url": "https://i.scdn.co/image/abc"}]}), "https://i.scdn.co/image/abc")
        self.old.playlists["mylist"]["images"] = [{"url": "https://mosaic.scdn.co/640/xyz"}]
        self.h.perform("sync")
        self.assertTrue(self.h.data["preview"]["playlists"])
        self.assertEqual(self.h.data["preview"]["playlists"][0]["cover"], "https://mosaic.scdn.co/640/xyz")

        base = "https://example.test"
        website = app.build(self.client, base, self.passwd, self.key, self.root)
        with TestClient(website, base_url=base, headers={"Origin": base}) as c:
            self.assertEqual(c.get("/status").status_code, 401)
            login = c.post("/login", data={"password": self.passwd})
            self.assertIn("js-toggle-pw", c.get("/settings").text)
            self.assertEqual(login.status_code, 200)
            st = c.get("/status")
            self.assertEqual(st.status_code, 200)
            self.assertIn("progress", st.json())
            self.assertIn("https://*.scdn.co", st.headers["content-security-policy"])

    def test_dual_canvas_move_dedup_and_target_genres(self):
        self.old.playlists["mylist"]["songs"] = [track("a"), track("b"), track("a")]
        self.connect("target")
        self.h.perform("sync")
        # Both canvases have previews, and playlist tracks are populated
        self.assertTrue(self.h.data["preview"]["playlists"][0]["tracks"])
        self.assertEqual(self.h.data["next"]["preview"]["playlists"], [])

        # Forward move playlist (deduplicates tracks inside and removes from old canvas)
        self.h.perform("move", {"direction": "forward", "kind": "playlist", "id": "mylist"})
        self.assertEqual(len(self.new.playlists), 1)
        new_pl = next(iter(self.new.playlists.values()))
        self.assertEqual(new_pl["songs"], [track("a"), track("b")])
        self.assertEqual(self.h.data["preview"]["playlists"], [])
        self.assertEqual(len(self.h.data["next"]["preview"]["playlists"]), 1)

        # Duplicate playlist move prevented (second move skips existing songs)
        self.h.perform("move", {"direction": "forward", "kind": "playlist", "id": "mylist"})
        self.assertEqual(len(self.new.playlists), 1)
        self.assertIn("duplicates skipped", self.h.status)

        # Duplicate track move to playlist prevented
        self.h.perform("move", {"direction": "forward", "kind": "track", "id": track("a"), "target": new_pl["id"]})
        self.assertIn("duplicate skipped", self.h.status)
        self.assertEqual(new_pl["songs"], [track("a"), track("b")])

        # Reverse move track (New -> Old Liked Songs)
        self.new.items.add(track("z"))
        self.h.perform("sync_target")
        self.assertTrue(any(t["uri"] == track("z") for t in self.h.data["next"]["preview"]["liked"]))
        self.h.perform("move", {"direction": "reverse", "kind": "track", "id": track("z"), "target": "__liked__"})
        self.assertIn(track("z"), self.old.items)
        self.assertFalse(any(t["uri"] == track("z") for t in self.h.data["next"]["preview"]["liked"]))

        # Smart auto-categorization works on Destination (New) account too (requires allow_generes)
        self.new.items.add(track("k"))
        with self.assertRaises(s.StopSync):
            self.h.perform("enable_target", {"rules": "Indie = Example Band", "smart": True, "allow_generes": False})
        self.h.perform("enable_target", {"rules": "Indie = Example Band", "smart": True, "allow_generes": True})
        self.assertTrue(self.h.data["next"]["auto"])
        self.assertTrue(any(p["name"] == "Generes · Indie" for p in self.new.playlists.values()))

        # Duplicate playlist creation prevented
        self.h.perform("create_playlist", {"side": "next", "name": "My Mix"})
        count_before = len(self.new.playlists)
        self.h.perform("create_playlist", {"side": "next", "name": "my mix"})
        self.assertEqual(len(self.new.playlists), count_before)
        self.assertIn("duplicate prevented", self.h.status)

    def test_dev_api_password_dedupe_and_public_genre(self):
        # 1. Duplicate song detection & single-copy removal in owned playlist
        self.old.playlists["mylist"]["songs"] = [track("a"), track("b"), track("a")]
        self.h.perform("sync")
        pl_tracks = self.h.data["preview"]["playlists"][0]["tracks"]
        self.assertFalse(pl_tracks[0]["duplicate"])
        self.assertTrue(pl_tracks[2]["duplicate"])
        self.h.perform("dedupe_playlist", {"side": "active", "pid": "mylist", "uri": track("a")})
        self.assertEqual(self.old.playlists["mylist"]["songs"], [track("a"), track("b")])

        # 2. Public user playlist search produces clean single-word genre
        self.h.data["rules"] = ""
        self.h.data["auto"] = True
        self.h.data["smart"] = True
        self.h.perform("sync")
        self.assertTrue(any(p["name"] == "Liked · Phonk" for p in self.old.playlists.values()))
        self.assertIn(track("a"), self.h.data["genre_cache"])

        # 3. Developer API change requires dashboard password verified server-side
        base = "https://example.test"
        website = app.build(self.client, base, self.passwd, self.key, self.root)
        with TestClient(website, base_url=base, headers={"Origin": base}) as c:
            login = c.post("/login", data={"password": self.passwd})
            self.assertIn("js-toggle-pw", c.get("/settings").text)
            nonce = re.search('name="nonce" value="([^"]+)"', login.text)[1]
            self.assertNotIn(self.passwd, login.text)
            bad = c.post("/authorize", data={"nonce": nonce, "client": "b" * 32, "admin_password": "wrong"})
            self.assertEqual(bad.status_code, 401)
            ok = c.post("/authorize", data={"nonce": nonce, "client": "b" * 32, "admin_password": self.passwd})
            self.assertEqual(ok.status_code, 200)
            self.assertIn("Continue to Spotify", ok.text)

    def test_pages_admin_and_user_accounts(self):
        base = "https://example.test"
        website = app.build(self.client, base, self.passwd, self.key, self.root)
        with TestClient(website, base_url=base, headers={"Origin": base}) as admin_c:
            # Admin login (blank email + dashboard password)
            login = admin_c.post("/login", data={"password": self.passwd})
            self.assertIn("Admin", login.text)
            self.assertEqual(admin_c.get("/genres").status_code, 200)
            settings_page = admin_c.get("/settings")
            self.assertEqual(settings_page.status_code, 200)
            self.assertIn("Manage App Users", settings_page.text)
            nonce = re.search('name="nonce" value="([^"]+)"', settings_page.text)[1]

            # Add user with email + password; plaintext password never stored in vault
            rev = re.search('name="revision" value="([^"]+)"', settings_page.text)[1]
            add_res = admin_c.post("/admin/users/add", data={"nonce": nonce, "revision": rev, "email": "friend@example.com", "user_password": "StrongUserPass1!"})
            self.assertEqual(add_res.status_code, 200)
            for _ in range(50):
                if "friend@example.com" in website.state.hub.view["users"]:
                    break
                time.sleep(.02)
            self.assertIn("friend@example.com", website.state.hub.view["users"])
            self.assertNotIn("StrongUserPass1!", json.dumps(website.state.hub.data))

            # Connect an Admin Spotify account; standard user must NOT see Admin's Spotify account
            website.state.hub.data["active"] = {"id": "admin_sp_1", "label": "AdminListener", "email": "admin.secret@spotify.test", "tier": "Premium", "client": self.client, "token": "t"}
            website.state.hub.publish()

            # Logged-out /about must NOT show "How to use" live guide button
            with TestClient(website, base_url=base, headers={"Origin": base}) as anon_c:
                self.assertNotIn("about-how-to-use", anon_c.get("/about").text)

            # Standard user login with email + password
            with TestClient(website, base_url=base, headers={"Origin": base}) as user_c:
                bad_user = user_c.post("/login", data={"email": "friend@example.com", "password": "wrong"})
                self.assertEqual(bad_user.status_code, 401)
                ok_user = user_c.post("/login", data={"email": "friend@example.com", "password": "StrongUserPass1!"})
                self.assertEqual(ok_user.status_code, 200)
                self.assertIn("friend@example.com", ok_user.text)
                self.assertNotIn("Settings &amp; Admin", ok_user.text)
                self.assertNotIn("admin.secret@spotify.test", ok_user.text)
                self.assertIn('data-auto-tour="1"', ok_user.text)
                self.assertIn("tour-shade-top", ok_user.text)
                self.assertIn("Step 1 of 15", ok_user.text)
                self.assertIn("about-how-to-use", user_c.get("/about").text)
                self.assertEqual(user_c.get("/genres").status_code, 200)
                self.assertEqual(user_c.get("/settings").status_code, 403)
                u_nonce = re.search('name="nonce" value="([^"]+)"', ok_user.text)[1]
                tour_res = user_c.post("/tour/done", data={"nonce": u_nonce}, headers={"x-mixport-async": "1"})
                self.assertTrue(tour_res.json()["ok"])
                self.assertIn('data-auto-tour="0"', user_c.get("/").text)
                # Blocked from sensitive admin endpoints
                self.assertEqual(user_c.post("/admin/users/add", data={"nonce": u_nonce, "email": "x@y.com", "user_password": "abcdefgh"}).status_code, 403)
                self.assertEqual(user_c.post("/authorize", data={"nonce": u_nonce, "client": "b" * 32, "admin_password": self.passwd}).status_code, 403)
                self.assertEqual(user_c.post("/erase", data={"nonce": u_nonce, "decision": "ERASE"}).status_code, 403)

                # Removing user revokes their active session immediately
                admin_c.post("/admin/users/remove", data={"nonce": nonce, "email": "friend@example.com", "revision": website.state.hub.view["rev"]})
                for _ in range(50):
                    if "friend@example.com" not in website.state.hub.view["users"]:
                        break
                    time.sleep(.02)
                self.assertNotIn("Your library", user_c.get("/").text)
                self.assertIn("Sign in to Mixport", user_c.get("/login").text)

            # Admin configures Admin Email + Password; login now requires Email + Password
            set_res = admin_c.post("/admin/credentials", data={
                "nonce": nonce,
                "revision": website.state.hub.view["rev"],
                "admin_email": "boss@example.com",
                "new_password": "AdminCustomPass9!",
                "current_password": self.passwd,
            })
            self.assertEqual(set_res.status_code, 200)
            for _ in range(50):
                if website.state.hub.view["admin_email"] == "boss@example.com":
                    break
                time.sleep(.02)
            self.assertNotIn("AdminCustomPass9!", json.dumps(website.state.hub.data))
            with TestClient(website, base_url=base, headers={"Origin": base}) as boss_c:
                # Blank email rejected once admin email is configured
                self.assertEqual(boss_c.post("/login", data={"password": "AdminCustomPass9!"}).status_code, 401)
                ok_boss = boss_c.post("/login", data={"email": "boss@example.com", "password": "AdminCustomPass9!"})
                self.assertEqual(ok_boss.status_code, 200)
                self.assertIn("boss@example.com", ok_boss.text)

    def test_live_genres_include_playlists_and_discover(self):
        # Permission gate: categorizing without allow_generes must stop
        self.old.playlists["mylist"]["songs"] = [track("c")]
        with self.assertRaises(s.StopSync):
            self.h.perform("enable", {"smart": True, "include_playlists": True, "allow_generes": False})

        # Enable categorization with allow_generes including songs inside owned playlists + live feed
        self.h.perform("enable", {"smart": True, "include_playlists": True, "allow_generes": True})
        self.assertTrue(self.h.live_feed)
        self.assertTrue(any(g["genre"] == "Phonk" for g in self.h.data["genre_summary"]))
        # Playlist track("c") should also be included in categorized Generes · Phonk playlist AND preview tracks
        phonk_pl = next(p for p in self.old.playlists.values() if p["name"] == "Generes · Phonk")
        self.assertIn(track("c"), phonk_pl["songs"])
        phonk_prev = next(p for p in self.h.data["preview"]["playlists"] if p["name"] == "Generes · Phonk")
        self.assertTrue(any(t["uri"] == track("c") for t in phonk_prev["tracks"]))
        # Re-syncing keeps Generes playlist tracks populated even on unchanged snapshot fast-path
        self.h.perform("sync")
        phonk_prev2 = next(p for p in self.h.data["preview"]["playlists"] if p["name"] == "Generes · Phonk")
        self.assertTrue(any(t["uri"] == track("c") for t in phonk_prev2["tracks"]))

        # Recommend similar tracks for New account (filters out track("a") already on New) & add one
        self.connect("target")
        self.new.items.add(track("a"))
        self.h.perform("recommend")
        recs = self.h.data["recommendations"]
        self.assertEqual([r["uri"] for r in recs], ["spotify:track:sim1"])
        self.h.perform("add_rec", {"uri": "spotify:track:sim1", "target": "__liked__"})
        self.assertIn("spotify:track:sim1", self.new.items)
        self.assertEqual(self.h.data["recommendations"], [])

        # Fetch insights
        self.h.perform("insights", {"side": "active"})
        self.assertEqual(self.h.data["insights"]["top_artists"][0]["name"], "Example Band")

        # Create genre directly inside Generes folder if missing, and skip duplicate on second attempt
        self.h.perform("create_playlist", {"side": "active", "name": "Jazz", "in_generes": True})
        self.assertTrue(any(p["name"] == "Generes · Jazz" for p in self.old.playlists.values()))
        self.h.perform("create_playlist", {"side": "active", "name": "Jazz", "in_generes": True})
        self.assertIn("duplicate prevented", self.h.status)

        # UI pages check: 3-pane Spotify workspace, song detail view, rename playlist, privacy policy
        self.h.perform("rename_playlist", {"side": "active", "pid": "mylist", "name": "Gym Mix"})
        self.assertEqual(self.old.playlists["mylist"]["name"], "Gym Mix")
        self.assertIn("Gym Mix", self.h.status)
        base = "https://example.test"
        website = app.build(self.client, base, self.passwd, self.key, self.root)
        website.state.hub.data = self.h.data
        website.state.hub.open = self.h.open
        website.state.hub.publish()
        with TestClient(website, base_url=base, headers={"Origin": base}) as c:
            home = c.post("/login", data={"password": self.passwd})
            self.assertIn("spotify-shell", home.text)
            self.assertIn("center-stage", home.text)
            self.assertIn("center-song-view", home.text)
            self.assertIn("toggle-active", home.text)
            self.assertIn("toggle-next", home.text)
            self.assertIn("view-mode", home.text)
            self.assertIn("inline-songs", home.text)
            self.assertIn("folder-group", home.text)
            self.assertIn("folder-create", home.text)
            self.assertIn("player-bar", home.text)
            self.assertIn("cs-play-pl", home.text)
            self.assertIn("cs-sort", home.text)
            self.assertIn("cs-export-csv", home.text)
            self.assertIn("sd-open-spotify", home.text)
            self.assertIn("data-tip=", home.text)
            # Test Free account playback eligibility + Premium playback + catalog search
            self.old.profile["product"] = "free"
            free_st = c.get("/player/state").json()
            self.assertFalse(free_st["eligible"])
            self.assertIn("Premium", free_st["message"])
            self.old.profile["product"] = "premium"
            nonce = re.search('name="nonce" value="([^"]+)"', home.text)[1]
            play_res = c.post("/player/command", data={"nonce": nonce, "side": "active", "cmd": "play_track", "uri": track("a")}).json()
            self.assertTrue(play_res["ok"])
            self.assertTrue(play_res["is_playing"])
            self.assertEqual(play_res["track"]["name"], "Playing Track")
            q_res = c.post("/player/command", data={"nonce": nonce, "side": "active", "cmd": "queue", "uri": track("b")}).json()
            self.assertTrue(q_res["ok"])
            self.assertEqual(self.old.queued, [track("b")])
            srch = self.h.perform("search_catalog", {"q": "Similar Beat"})
            self.assertEqual(self.h.data["search_results"][0]["uri"], "spotify:track:sim1")
            genres = c.get("/genres")
            self.assertEqual(genres.status_code, 200)
            self.assertIn("live-feed", genres.text)
            self.assertNotIn("Genre = Artist", genres.text)
            discover = c.get("/discover")
            self.assertEqual(discover.status_code, 200)
            self.assertIn("Similar Song Recommendations", discover.text)
            self.assertIn("Search Spotify Catalog", discover.text)
            privacy = c.get("/privacy")
            self.assertEqual(privacy.status_code, 200)
            self.assertIn("PBKDF2-HMAC-SHA256", privacy.text)
            self.assertIn("Fernet", privacy.text)

    def test_multi_account_sync_diff_user_warning_and_batch_dedupe(self):
        # 1. Connect third account to multi-account pool without displacing active/next
        self.connect("target")
        self.third.items.update([track("extra1"), track("a")])
        self.third.add("thirdlist", [track("extra2")], 1)
        self.h.perform("connect", {"id": "third", "client": self.client, "label": "third", "token": "fake-token-third", "mode": "pool"})
        self.h.publish()
        self.assertEqual(self.h.data["active"]["id"], "source")
        self.assertEqual(self.h.data["next"]["id"], "target")
        self.assertEqual(len(self.h.view["pool"]), 3)

        # Multi-account -> single destination sync merges all selected sources cleanly
        self.h.perform("multi_sync", {"sources": ["source", "third"], "target": "target"})
        self.assertIn(track("a"), self.new.items)
        self.assertIn(track("extra1"), self.new.items)
        self.assertTrue(any(p["name"] == "thirdlist" for p in self.new.playlists.values()))

        # 2. Multi-user duplicate warning & one-click batch removal of exact duplicates ONLY (similar versions untouched)
        rows = [
            {"added_by": {"id": "userA"}, "added_at": "2026-12-17", "item": {"uri": track("x1"), "name": "Morni", "artists": [{"name": "Badshah"}]}},
            {"added_by": {"id": "userB"}, "added_at": "2026-12-17", "item": {"uri": track("x1"), "name": "Morni", "artists": [{"name": "Badshah"}]}},
            {"added_by": {"id": "userB"}, "added_at": "2026-12-17", "item": {"uri": track("x2"), "name": "Morni (Slowed)", "artists": [{"name": "Badshah"}]}},
            {"added_by": {"id": "userA"}, "added_at": "2026-12-17", "item": {"uri": track("x3"), "name": "Unique Track", "artists": [{"name": "Artist Z"}]}},
        ]
        cards, summary = s.annotate_playlist_tracks(rows)
        self.assertEqual(summary["dup_count"], 1)
        self.assertEqual(summary["diff_user_dups"], 1)
        self.assertEqual(summary["diff_user_names"], ["userA", "userB"])
        self.assertTrue(cards[1]["duplicate"] and cards[1]["diff_users"] == ["userA", "userB"])
        self.assertFalse(cards[2]["duplicate"])
        self.assertFalse(cards[3]["duplicate"])

        # Put repeated & similar versions in old's owned playlist and remove only exact duplicates (uri='__all__')
        self.old.add("duplist", [track("b"), track("b"), track("c")], 1)
        orig_call = self.old.call
        def custom_items_call(m, url, body=None):
            if m == "GET" and urlsplit(url).path == "/playlists/duplist/items":
                return {
                    "items": [
                        {"added_by": {"id": "userA"}, "item": {"uri": track("b"), "name": "Morni", "artists": [{"name": "Badshah"}]}},
                        {"added_by": {"id": "userB"}, "item": {"uri": track("b"), "name": "Morni", "artists": [{"name": "Badshah"}]}},
                        {"added_by": {"id": "userB"}, "item": {"uri": track("c"), "name": "Morni (Slowed)", "artists": [{"name": "Badshah"}]}},
                        {"added_by": {"id": "userA"}, "item": {"uri": track("d"), "name": "Other Song", "artists": [{"name": "Singer"}]}},
                    ],
                    "next": None,
                }
            return orig_call(m, url, body)
        self.old.call = custom_items_call
        res = s.remove_duplicate_from_playlist(self.old, self.old.profile, "duplist", "__all__")
        self.assertEqual(res["removed"], 1)
        self.assertIn(track("b"), self.old.playlists["duplist"]["songs"])
        self.assertIn(track("c"), self.old.playlists["duplist"]["songs"])

        # UI check for diff-user warning & multi-account sync panel
        base = "https://example.test"
        website = app.build(self.client, base, self.passwd, self.key, self.root)
        website.state.hub.data = self.h.data
        website.state.hub.open = self.h.open
        website.state.hub.publish()
        with TestClient(website, base_url=base, headers={"Origin": base}) as c:
            home = c.post("/login", data={"password": self.passwd})
            self.assertIn("multi-sync-form", home.text)
            self.assertIn("cs-dup-banner", home.text)
            self.assertIn("cs-dedupe-all", home.text)
            self.assertIn("pool-select-all", home.text)
            self.assertIn("ai-audit-panel", home.text)

    def test_generes_ask_audit_permissions_and_admin_health(self):
        # Fresh hub with no Generes folder & no allow_generes -> UI asks user permission cleanly
        base = "https://example.test"
        website = app.build(self.client, base, self.passwd, self.key, self.root)
        website.state.hub.open = self.h.open
        self.h.perform("audit")
        self.h.publish()
        website.state.hub.data = self.h.data
        website.state.hub.publish()
        self.assertTrue(any(s["kind"] == "create_generes" for s in self.h.data["audit"]))

        with TestClient(website, base_url=base, headers={"Origin": base}) as admin_c:
            login_pg = admin_c.get("/")
            self.assertIn("/icon-192.png", login_pg.text)
            self.assertIn("Your music library, organized your way.", login_pg.text)
            self.assertIn("demo-sandbox", login_pg.text)
            home = admin_c.post("/login", data={"password": self.passwd})
            self.assertIn("generes-ask", home.text)
            self.assertIn("Create Generes folder?", home.text)
            self.assertIn("audit-visual", home.text)
            self.assertIn("audit-select-all", home.text)
            self.assertNotIn("I grant permission to apply this change", home.text)
            self.assertIn("canvas-dropzone", home.text)
            self.assertIn("folder-drop-modal", home.text)

            # Without checking confirm_all or individual perms -> StopSync error recorded cleanly
            with self.assertRaises(s.StopSync):
                self.h.perform("audit_apply", {"mode": "all", "confirm_all": False})

            # Apply all approved audit items together -> creates Generes playlists cleanly
            self.h.perform("audit_apply", {"mode": "all", "confirm_all": True})
            self.assertTrue(self.h.data["allow_generes"])
            self.assertTrue(any(p["name"].startswith("Generes ·") for p in self.old.playlists.values()))

            # Admin live health check + error log + clear errors
            nonce = re.search('name="nonce" value="([^"]+)"', home.text)[1]
            hc = admin_c.post("/admin/health_check", data={"nonce": nonce})
            self.assertEqual(hc.status_code, 200)
            self.assertIn("admin-health-panel", hc.text)
            self.assertIn("Account 1 API", hc.text)
            self.assertIn("Premium", hc.text)

            website.state.hub.record_error("spotify", "Simulated 403 warning")
            s_page = admin_c.get("/settings")
            self.assertIn("Simulated 403 warning", s_page.text)
            clr = admin_c.post("/admin/clear_errors", data={"nonce": nonce})
            self.assertEqual(clr.status_code, 200)
            self.assertNotIn("Simulated 403 warning", clr.text)

            # Standard non-admin user gets 403 on admin health/clear endpoints
            admin_c.post("/admin/users/add", data={"nonce": nonce, "email": "std@example.com", "user_password": "UserPass123!", "revision": website.state.hub.view["rev"]})
            for _ in range(50):
                if "std@example.com" in website.state.hub.view["users"]:
                    break
                time.sleep(.02)
            with TestClient(website, base_url=base, headers={"Origin": base}) as u_c:
                # /about accessible publicly & when signed in
                pub_about = u_c.get("/about")
                self.assertEqual(pub_about.status_code, 200)
                self.assertIn("about-pair", pub_about.text)
                self.assertIn("Get to Know Mixport", pub_about.text)
                u_home = u_c.post("/login", data={"email": "std@example.com", "password": "UserPass123!"})
                u_nonce = re.search('name="nonce" value="([^"]+)"', u_home.text)[1]
                self.assertEqual(u_c.post("/admin/health_check", data={"nonce": u_nonce}).status_code, 403)
                self.assertEqual(u_c.post("/admin/clear_errors", data={"nonce": u_nonce}).status_code, 403)

        # Same-library playlist drag-and-drop (even with single account connected!)
        self.old.add("destlist", [], 1)
        self.h.perform("move", {"direction": "same_active", "kind": "track", "id": track("c"), "src_list": "mylist", "target": "destlist"})
        self.assertIn(track("c"), self.old.playlists["destlist"]["songs"])
        self.assertNotIn(track("c"), self.old.playlists["mylist"]["songs"])

    def test_change_account_buttons_and_web_playback_sdk(self):
        # Connect target first so both Old and New panels are active
        self.connect("target")
        self.h.publish()
        self.assertEqual(self.h.data["active"]["id"], "source")
        self.assertEqual(self.h.data["next"]["id"], "target")

        # Switching New account directly (replace_next) without cancelling destination
        self.h.perform("connect", {"id": "third", "client": self.client, "label": "third", "token": "fake-token-third", "mode": "replace_next"})
        self.assertEqual(self.h.data["active"]["id"], "source")
        self.assertEqual(self.h.data["next"]["id"], "third")

        # Switching Old account directly (replace_active) clears stale active preview cleanly while keeping New account
        self.h.perform("connect", {"id": "new_old", "client": self.client, "label": "new_old", "token": "fake-token-new-old", "mode": "replace_active"})
        self.assertEqual(self.h.data["active"]["id"], "new_old")
        self.assertEqual(self.h.data["next"]["id"], "third")
        self.assertEqual(self.h.data["preview"], {})

        # Restore known active account for UI + Web Playback SDK tests
        self.h.perform("connect", {"id": "source", "client": self.client, "label": "source", "token": "fake-token-source", "mode": "replace_active"})
        self.h.publish()

        base = "https://example.test"
        website = app.build(self.client, base, self.passwd, self.key, self.root)
        website.state.hub.data = self.h.data
        website.state.hub.open = self.h.open
        website.state.hub.publish()
        with TestClient(website, base_url=base, headers={"Origin": base}) as c:
            home = c.post("/login", data={"password": self.passwd})
            self.assertEqual(home.status_code, 200)
            csp = home.headers.get("Content-Security-Policy", "")
            self.assertIn("https://sdk.scdn.co", csp)
            self.assertNotIn("unsafe-inline", csp)
            self.assertIn('name="mode" value="replace_active"', home.text)
            self.assertIn('name="mode" value="replace_next"', home.text)
            self.assertIn("change-acct-btn", home.text)
            self.assertIn('id="pb-web-sdk"', home.text)

            # Premium account receives short-lived access_token and NEVER refresh_token
            tok_ok = c.get("/player/sdk_token?side=active")
            self.assertEqual(tok_ok.status_code, 200)
            tj = tok_ok.json()
            self.assertTrue(tj["ok"])
            self.assertTrue(tj["eligible"])
            self.assertEqual(tj["access_token"], "fake-access-source")
            self.assertNotIn("refresh_token", tj)

            # Free tier account is cleanly denied SDK token without error crash
            self.old.profile["product"] = "free"
            tok_free = c.get("/player/sdk_token?side=active").json()
            self.assertFalse(tok_free["ok"])
            self.assertFalse(tok_free["eligible"])
            self.assertNotIn("access_token", tok_free)
            self.old.profile["product"] = "premium"

    def test_bg_queue_undo_mail_tier_and_violet_transferred(self):
        # Connect Old & New accounts carrying Spotify email + subscription tier (and NO raw Spotify ID in label)
        self.old.profile.update({"id": "hidden_id_999", "email": "old.listener@example.com", "product": "premium", "display_name": "Anmol Old"})
        self.new.profile.update({"id": "hidden_dest_888", "email": "new.listener@example.com", "product": "free", "display_name": "Anmol New"})
        self.assertEqual(s.describe(self.old.profile), "old.listener@example.com")

        self.h.perform("connect", {
            "id": "source", "client": self.client, "label": "Anmol Old (hidden_id_999)",
            "email": "old.listener@example.com", "tier": "Premium", "token": "fake-token-source", "mode": "replace_active",
        })
        self.h.perform("connect", {
            "id": "target", "client": self.client, "label": "new.listener@example.com",
            "email": "new.listener@example.com", "tier": "Free", "token": "fake-token-target", "mode": "replace_next",
        })
        self.h.perform("sync")
        self.h.perform("sync_target")
        self.h.publish()

        base = "https://example.test"
        website = app.build(self.client, base, self.passwd, self.key, self.root)
        website.state.hub.data = self.h.data
        website.state.hub.open = self.h.open
        website.state.hub.publish()
        with TestClient(website, base_url=base, headers={"Origin": base}) as c:
            home = c.post("/login", data={"password": self.passwd})
            self.assertEqual(home.status_code, 200)
            # Top progress-track hero bar removed; background queue dock present
            self.assertNotIn("progress-track", home.text)
            self.assertIn("bg-queue-dock", home.text)
            # Account email & tier displayed instead of raw Spotify account ID
            self.assertIn("old.listener@example.com", home.text)
            self.assertIn("new.listener@example.com", home.text)
            self.assertIn("tier-premium", home.text)
            self.assertIn("tier-free", home.text)
            self.assertNotIn("hidden_id_999", home.text)
            self.assertNotIn("hidden_dest_888", home.text)

            nonce = re.search('name="nonce" value="([^"]+)"', home.text)[1]
            # Async queued moves never trigger reload or 2s block; both queue cleanly in background
            r1 = c.post("/move", headers={"X-Mixport-Async": "1"}, data={
                "nonce": nonce, "direction": "forward", "kind": "playlist", "id": "mylist", "title": "mylist",
            })
            r2 = c.post("/move", headers={"X-Mixport-Async": "1"}, data={
                "nonce": nonce, "direction": "forward", "kind": "track", "id": track("b"), "target": "__liked__", "title": "Song B",
            })
            self.assertEqual(r1.status_code, 200)
            self.assertEqual(r2.status_code, 200)
            j1 = r1.json()
            self.assertTrue(j1["ok"] and j1["job_id"])

            # Wait for background worker to complete both queued jobs
            for _ in range(100):
                st = c.get("/status").json()
                if not st["busy"] and len(st["queue"]) >= 2 and all(q["status"] == "done" for q in st["queue"][-2:]):
                    break
                time.sleep(0.03)
            self.assertEqual(len(self.new.playlists), 1)
            self.assertIn(track("b"), self.new.items)

            # Fragment endpoint returns updated canvases showing transferred violet state without "Already transferred" text
            frag = c.get("/library_fragment").json()
            self.assertIn("is-transferred", frag["next_html"])
            self.assertNotIn("Already transferred", frag["next_html"])

            # Undo the playlist transfer cleanly -> removes destination copy via /playlists/{pid}/followers
            u1 = c.post("/undo", headers={"X-Mixport-Async": "1"}, data={"nonce": nonce, "job_id": j1["job_id"]}).json()
            self.assertTrue(u1["ok"])
            for _ in range(100):
                st = c.get("/status").json()
                if not st["busy"]:
                    break
                time.sleep(0.03)
            self.assertEqual(len(self.new.playlists), 0)

            # Cancel a queued item before it executes while an earlier queued task is in progress
            from threading import Event
            hold, entered = Event(), Event()
            orig_open = website.state.hub.open
            def slow_open(acct):
                entered.set()
                hold.wait(timeout=2)
                return orig_open(acct)
            website.state.hub.open = slow_open
            try:
                blocker_id = website.state.hub.submit_queued("move", {"direction": "forward", "kind": "track", "id": track("b"), "target": "__liked__"}, title="Blocker")
                self.assertTrue(blocker_id)
                entered.wait(timeout=2)
                pending_id = website.state.hub.submit_queued("move", {"direction": "forward", "kind": "track", "id": track("a"), "target": "__liked__"}, title="Song A")
                canc = c.post("/undo", headers={"X-Mixport-Async": "1"}, data={"nonce": nonce, "job_id": pending_id}).json()
                self.assertTrue(canc["ok"] and canc.get("cancelled"))
            finally:
                hold.set()
                website.state.hub.open = orig_open
                for _ in range(100):
                    if not c.get("/status").json()["busy"]:
                        break
                    time.sleep(0.03)

            # Reverse full-library transfer (Account 2 -> Account 1) & folder-drop endpoint
            refreshed = c.get("/").text
            self.assertIn("Transfer Account 1 → Account 2", refreshed)
            self.assertIn("Reverse (Account 2 → Account 1)", refreshed)
            self.new.items.add(track("rev1"))
            self.h.perform("transfer", {"direction": "reverse"})
            self.assertIn(track("rev1"), self.old.items)

            df = c.post("/drop_folder", headers={"X-Mixport-Async": "1"}, data={
                "nonce": nonce, "src_side": "active", "dst_side": "next",
                "src_id": "mylist", "folder_name": "Workout", "mode": "folder",
            }).json()
            self.assertTrue(df["ok"])
            for _ in range(100):
                if not c.get("/status").json()["busy"]:
                    break
                time.sleep(0.03)
            self.assertTrue(any(p["name"] == "Workout · mylist" for p in self.new.playlists.values()))

            # AI / Library Advisor ONLY suggests exact duplicate removal when added by DIFFERENT users
            same_user_state = {"id": "u1", "preview": {"playlists": [
                {"id": "p_same", "name": "Same User Dups", "owned": True, "dup_count": 2, "diff_user_names": [], "tracks": []},
                {"id": "p_diff", "name": "Diff User Dups", "owned": True, "dup_count": 1, "diff_user_names": ["alice", "bob"], "tracks": [{"name": "Morni", "duplicate": True}]},
            ], "liked": []}}
            audit_res = s.build_library_audit(same_user_state)
            dedupe_ids = [x["id"] for x in audit_res if x["kind"] == "dedupe_all"]
            self.assertEqual(dedupe_ids, ["dedupe:active:p_diff"])
            website.state.hub.data["audit"] = audit_res
            website.state.hub.publish()
            adv_html = c.get("/").text
            self.assertIn("mini-dedupe-audit", adv_html)

            # API call reduction: preview_library reuses unchanged snapshot_id without re-fetching playlist items
            prev1 = s.preview_library(self.old, self.old.profile)
            calls_log = []
            orig_pl_call = self.old.call
            def spy_call(m, url, body=None):
                calls_log.append((m, urlsplit(url).path))
                return orig_pl_call(m, url, body)
            self.old.call = spy_call
            try:
                prev2 = s.preview_library(self.old, self.old.profile, prev_cache=prev1)
                self.assertFalse(any("/items" in p for _, p in calls_log))
                self.assertEqual(len(prev2["playlists"]), len(prev1["playlists"]))
                calls_log.clear()
                s.player_state(self.old, profile=self.old.profile, include_devices=False)
                self.assertFalse(any(p == "/me" or p == "/me/player/devices" for _, p in calls_log))
            finally:
                self.old.call = orig_pl_call

            # Login navigation: logged-in GET /login redirects to /, and bad /login renders inline #auth-login-err
            self.assertEqual(c.get("/login", follow_redirects=False).status_code, 303)
            with TestClient(website, base_url=base, headers={"Origin": base}) as anon:
                bad_login = anon.post("/login", data={"password": "wrong-password"})
                self.assertEqual(bad_login.status_code, 401)
                self.assertIn("auth-login-err", bad_login.text)
                self.assertIn("login-form", bad_login.text)

            # Outside-Generes genre playlist + similar playlist merge suggestions with user-chosen destination
            self.old.add("g1", [track("a")], 1)
            self.old.playlists["g1"]["name"] = "Bollywood"
            self.old.add("m1", [track("a"), track("b")], 1)
            self.old.playlists["m1"]["name"] = "Gym"
            self.old.add("m2", [track("a"), track("b"), track("c")], 1)
            self.old.playlists["m2"]["name"] = "Gym Mix"
            self.h.perform("sync")
            self.h.perform("audit")
            audit_kinds = {x["kind"] for x in self.h.data["audit"]}
            self.assertIn("rename_playlist", audit_kinds)
            self.assertIn("merge_playlists", audit_kinds)
            merge_item = next(x for x in self.h.data["audit"] if x["kind"] == "merge_playlists" and {"m1", "m2"} <= {o["id"] for o in x["options"]})
            website.state.hub.data["audit"] = self.h.data["audit"]
            website.state.hub.publish()
            self.assertIn("audit-merge-sel", c.get("/").text)
            # Apply merge choosing m2 ("Gym Mix") as final destination
            self.h.perform("audit_apply", {"mode": "selected", "ids": [merge_item["id"]], "merge_targets": {merge_item["id"]: "m2"}})
            self.assertNotIn("m1", self.old.playlists)
            self.assertIn("m2", self.old.playlists)

            # Visual recommendations grid on /discover
            self.h.data["recommendations"] = [{"uri": track("a"), "name": "Visual Rec", "artists": "Artist", "reason": "Top match", "duration": "3:00", "cover": ""}]
            website.state.hub.data["recommendations"] = self.h.data["recommendations"]
            website.state.hub.publish()
            disc = c.get("/discover")
            self.assertIn("rec-grid", disc.text)
            self.assertIn("rec-card", disc.text)

            # Free-tier only accounts omit web player bar and all play/queue buttons
            website.state.hub.data["active"]["tier"] = "Free"
            website.state.hub.data["next"]["tier"] = "Free"
            website.state.hub.publish()
            free_home = c.get("/").text
            self.assertNotIn("player-bar", free_home)
            self.assertNotIn("pb-web-sdk", free_home)
            self.assertNotIn("cs-play-pl", free_home)
            self.assertNotIn("sd-play", free_home)
            self.assertNotIn("mini-play", free_home)
            self.assertNotIn("mini-queue", free_home)

    def test_library_mix_ask_and_create(self):
        base = "https://example.test"
        website = app.build(self.client, base, self.passwd, self.key, self.root)
        website.state.hub.data = self.h.data
        website.state.hub.open = self.h.open
        website.state.hub.publish()
        with TestClient(website, base_url=base, headers={"Origin": base}) as c:
            c.post("/login", data={"password": self.passwd})
            nonce = re.search(r'name="nonce" value="([^"]+)"', c.get("/").text).group(1)
            # Without Library mix in preview, Home & Discover ask user to create it
            home_before = c.get("/").text
            self.assertIn("Create Library mix?", home_before)
            self.assertIn('name="allow_library_mix"', home_before)
            disc_before = c.get("/discover").text
            self.assertIn("✓ Create Library mix", disc_before)

            # Submitting ask_create=1 without allow_library_mix=1 is rejected
            bad = c.post("/merge", data={"nonce": nonce, "side": "active", "ask_create": "1"}, headers={"x-mixport-async": "1"})
            self.assertEqual(bad.status_code, 400)
            self.assertFalse(bad.json()["ok"])

            # Submitting with allow_library_mix=1 creates Library mix combining all songs and hides the prompt
            self.h.perform("merge", {"side": "active", "allow_library_mix": True})
            website.state.hub.data["preview"] = self.h.data["preview"]
            website.state.hub.publish()
            mix_pls = [p for p in self.old.playlists.values() if p["name"] == "Library mix"]
            self.assertEqual(len(mix_pls), 1)
            self.assertEqual(sorted(mix_pls[0]["songs"]), [track("a"), track("b"), track("c")])
            home_after = c.get("/").text
            self.assertNotIn("Create Library mix?", home_after)
            self.assertIn("Library mix", home_after)
            self.assertIn("Update Library mix", c.get("/discover").text)

    def test_same_playlist_name_conflict_merge_only_new(self):
        self.connect("target", "b" * 32)
        # Destination already has a playlist with the same name as "mylist" containing track("a")
        src_name = self.old.playlists["mylist"]["name"]
        self.new.playlists["orig_dst"] = {
            "id": "orig_dst", "name": src_name, "description": "Original", "public": False,
            "owner": {"id": "target"}, "songs": [track("a")], "added_by": ["target"], "snapshot_id": "1",
        }
        # Source "mylist" has track("a"), track("b"), track("c")
        self.old.playlists["mylist"]["songs"] = [track("a"), track("b"), track("c")]

        # 1. Single-playlist transfer without merge permission raises StopSync
        with self.assertRaises(s.StopSync):
            s.transfer_item(self.old, self.new, self.new.profile, "playlist", "mylist", allow_merge_existing=False)

        # 2. Single-playlist transfer with allow_merge_existing=True merges ONLY missing songs into orig_dst
        res = s.transfer_item(self.old, self.new, self.new.profile, "playlist", "mylist", allow_merge_existing=True)
        self.assertFalse(res["created_new"])
        self.assertEqual(res["pid"], "orig_dst")
        self.assertEqual(self.new.playlists["orig_dst"]["songs"], [track("a"), track("b"), track("c")])
        self.assertEqual(sum(1 for p in self.new.playlists.values() if p["name"] == src_name), 1)

        # 3. Full library deliver(..., merge_conflicts=True) merges into existing same-name playlist without adding whole playlist
        self.new.playlists["orig_dst"]["songs"] = [track("b")]
        snap = s.scan(self.old, self.old.profile, "Mixport likes ")
        s.deliver(self.new, self.new.profile, snap, "source", {}, lambda: None, merge_conflicts=True)
        self.assertEqual(sum(1 for p in self.new.playlists.values() if p["name"] == src_name), 1)
        self.assertEqual(sorted(self.new.playlists["orig_dst"]["songs"]), [track("a"), track("b"), track("c")])

        # 4. Home page renders conflict merge modal
        base = "https://example.test"
        website = app.build(self.client, base, self.passwd, self.key, self.root)
        website.state.hub.data = self.h.data
        website.state.hub.open = self.h.open
        website.state.hub.publish()
        with TestClient(website, base_url=base, headers={"Origin": base}) as c:
            home = c.post("/login", data={"password": self.passwd}).text
            self.assertIn("conflict-merge-modal", home)
            self.assertIn("Merge new songs only", home)
            self.assertIn("Save to Liked Songs instead", home)

    def test_audit_hide_keeps_hidden_on_rescan(self):
        self.h.perform("audit")
        self.assertTrue(self.h.data["audit"])
        first_id = self.h.data["audit"][0]["id"]
        self.h.hide_audit_item(first_id)
        self.assertNotIn(first_id, [x["id"] for x in self.h.data["audit"]])
        self.assertIn(first_id, [x["id"] for x in self.h.data["hidden_audit_items"]])

        # Re-scanning library keeps hidden suggestion in hidden
        self.h.perform("audit")
        self.assertNotIn(first_id, [x["id"] for x in self.h.data["audit"]])
        self.assertIn(first_id, [x["id"] for x in self.h.data["hidden_audit_items"]])

        base = "https://example.test"
        website = app.build(self.client, base, self.passwd, self.key, self.root)
        website.state.hub.data = self.h.data
        website.state.hub.open = self.h.open
        website.state.hub.publish()
        with TestClient(website, base_url=base, headers={"Origin": base}) as c:
            home = c.post("/login", data={"password": self.passwd}).text
            self.assertIn("Hidden suggestions (1)", home)
            self.assertIn("mini-unhide-audit", home)
            nonce = re.search(r'name="nonce" value="([^"]+)"', home).group(1)
            r = c.post("/audit/unhide", data={"nonce": nonce, "id": first_id}, headers={"x-mixport-async": "1"})
            self.assertTrue(r.json()["ok"])
            self.assertIn(first_id, [x["id"] for x in website.state.hub.data["audit"]])

    def test_api_usage_prediction_and_get_cache(self):
        gate = s.Gate(self.root / "gate_test.json")
        self.assertEqual(gate.usage_stats()["status"], "ok")
        # Expired cooldown timestamp is cleared automatically instead of lingering
        gate.until = time.time() - 5
        gate.check()
        self.assertEqual(gate.until, 0)
        self.assertEqual(gate.usage_stats()["status"], "ok")
        # Future cooldown shows relative countdown + reset() clears it
        gate.until = time.time() + 125
        lim = gate.usage_stats()
        self.assertEqual(lim["status"], "limited")
        self.assertIn("left", lim["prediction"])
        gate.reset()
        self.assertEqual(gate.until, 0)
        self.assertEqual(gate.usage_stats()["status"], "ok")
        now_m = time.monotonic()
        gate.calls = [now_m - 1.0] * 50
        warn_stats = gate.usage_stats()
        self.assertEqual(warn_stats["status"], "warn")
        self.assertEqual(warn_stats["calls_30s"], 50)
        self.assertTrue(warn_stats["predicted_limit_at"])
        self.assertIsNotNone(warn_stats["eta_seconds"])

        base = "https://example.test"
        website = app.build(self.client, base, self.passwd, self.key, self.root)
        with TestClient(website, base_url=base, headers={"Origin": base}) as c:
            home = c.post("/login", data={"password": self.passwd}).text
            self.assertIn("api-usage-pill", home)
            st = c.get("/status").json()
            self.assertIn("api_usage", st)
            self.assertIn("prediction", st["api_usage"])

    def test_duo_blend_and_friends_promotion(self):
        self.connect("target", "b" * 32)
        self.old.items = [track("a"), track("b")]
        self.new.items = [track("b"), track("c")]
        self.h.perform("duo_blend", {"name": "Besties Mix", "mode": "blend", "target_scope": "both"})
        old_mix = [p for p in self.old.playlists.values() if p["name"] == "Besties Mix"]
        new_mix = [p for p in self.new.playlists.values() if p["name"] == "Besties Mix"]
        self.assertEqual(len(old_mix), 1)
        self.assertEqual(len(new_mix), 1)
        self.assertEqual(sorted(old_mix[0]["songs"]), [track("a"), track("b"), track("c")])
        self.assertEqual(sorted(new_mix[0]["songs"]), [track("a"), track("b"), track("c")])
        self.assertIn("Besties Mix", self.h.status)

        base = "https://example.test"
        website = app.build(self.client, base, self.passwd, self.key, self.root)
        website.state.hub.data = self.h.data
        website.state.hub.open = self.h.open
        website.state.hub.publish()
        with TestClient(website, base_url=base, headers={"Origin": base}) as c:
            landing = c.get("/").text
            self.assertIn("Built for Friends, Couples &amp; Best Friends", landing)
            self.assertIn("copy-invite-btn", landing)
            self.assertIn("duo-compat-box", landing)
            self.assertIn("friends-quiz-box", landing)
            self.assertIn("duo-mood-box", landing)
            c.post("/login", data={"password": self.passwd})
            disc = c.get("/discover").text
            self.assertIn("Friends, Couples &amp; Best Friends", disc)
            self.assertIn("duo_blend", disc)
            self.assertIn("share-real-match", disc)
            self.assertIn("friends-quiz-box", disc)


if __name__=="__main__":
    unittest.main()
