"""Run one instance behind a trusted HTTPS reverse proxy."""
import os, re, secrets, time
from contextlib import asynccontextmanager
from html import escape as esc
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qs, urlsplit

from dotenv import load_dotenv
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.responses import Response, HTMLResponse, RedirectResponse
from starlette.routing import Route

import spotify_transfer as sp
from hub import Hub

ROOT = Path(__file__).resolve().parent
STATIC = {"app.css":"text/css", "app.js":"text/javascript", "sw.js":"text/javascript",
          "manifest.webmanifest":"application/manifest+json", "offline.html":"text/html",
          "icon-192.png":"image/png", "icon-512.png":"image/png", "maskable.png":"image/png",
          "apple.png":"image/png"}
HEADERS = {"Cache-Control":"no-store", "Referrer-Policy":"same-origin", "X-Content-Type-Options":"nosniff",
           "X-Frame-Options":"DENY", "Strict-Transport-Security":"max-age=31536000",
           "Content-Security-Policy":"default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
           "manifest-src 'self'; connect-src 'self'; worker-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"}
COOKIE = "__Host-mixport"


def page(title, body, code=200):
    return HTMLResponse(f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#102f32"><meta name="apple-mobile-web-app-capable" content="yes">
<link rel="manifest" href="/manifest.webmanifest"><link rel="apple-touch-icon" href="/apple.png">
<link rel="icon" href="/icon-192.png"><link rel="stylesheet" href="/app.css">
<script defer src="/app.js"></script><title>{esc(title)} · Mixport</title></head>
<body><main><header><a href="/" class="brand"><img src="/icon-192.png" width="40" height="40" alt="">Mixport</a>
<button id="install" hidden>Install app</button></header><div id="network" hidden>Offline · reconnect before making changes</div>
<h1>{esc(title)}</h1>{body}
<footer><a href="/privacy">Data &amp; privacy</a> · <a href="https://www.spotify.com/account/apps/">Spotify access</a>
<details><summary>Install on your phone</summary>Android · Chrome menu → Add to Home screen → Install.
<br>iPhone · Safari → Share → Add to Home Screen → Open as Web App → Add. If sign-in opens in a separate browser, finish there and refresh here.</details>
Independent personal tool. Spotify controls account access.</footer></main></body></html>""", status_code=code, headers=HEADERS)


def message(text, code=400):
    return page("Check this step", f'<section>{esc(text)}<p><a href="/">Back to dashboard</a></p></section>', code)


def go(path="/"):
    return RedirectResponse(path, status_code=303, headers=HEADERS)


def form(token, action, label, content="", kind=""):
    return (f'<form action="/{action}" method="post"><input type="hidden" name="nonce" value="{token}">'
            f'{content}<button class="{kind}">{esc(label)}</button></form>')


def dashboard(hub, csrf):
    v = hub.view
    def f(action, label, extra="", kind=""):
        return form(csrf, action, label, '<input type="hidden" name="revision" value="' + v["rev"] + '">' + extra, kind)
    def person(a):
        return esc(a[0]) + ' <small>App …' + esc(a[1]) + '</small>'
    active, dest = v["active"], v["next"]
    state = "Working" if hub.busy else ("Hourly checks on" if v["auto"] else "Manual mode")
    html = (f'<section class="hero"><strong>{state}</strong><p role="status">{esc(hub.status)}</p>'
            f'<small>Last check · {esc(v["last"] or "No checks yet")}</small><a class="refresh" href="/">Refresh status ↻</a></section>')
    if hub.busy:
        html += '<span id="busy" hidden></span>'
    html += "<section><h2>Spotify accounts</h2>"
    html += ("<p>Current · " + person(active) + "</p>" if active else
             "<p>Start with the account that holds your music. Check the listener ID before confirming.</p>")
    if dest:
        html += "<p>Destination · " + person(dest) + "</p>"
        html += ("<p>Transfer adds existing saves and follows, makes private copies of owned playlists and "
                 "forgets the previous login after verification. Same listener with a new app only switches access. "
                 "Partial writes may remain if a request fails.</p>" + f("transfer","Transfer setup"))
        if v["backup"]:
            html += f'<p>Snapshot expires {esc(v["backup"])}. Later changes will be missed.</p>' + f("recover","Use temporary snapshot",kind="sub")
        if v.get("incomplete"):
            html += f("accept","Finish without skipped items",'<label>Type ACCEPT to forget the old login despite skipped items<input name="decision" required pattern="ACCEPT"></label>',"danger")
        html += f("cancel","Cancel destination",kind="sub")
    html += f("authorize","Connect or switch Spotify account" if not dest else "Reconnect a listener",kind="sub" if dest else "") + "</section>"
    if active:
        html += ('<section><h2>Liked Songs</h2><p>Match the artist names you enter. Unmatched likes go to '
                 '<b>Liked · Unclassified</b>. Unlikes and rule changes remove songs from managed lists. '
                 'Keep personal edits in separate playlists.</p>')
        html += f("enable","Save rules & enable hourly checks",
                  '<label>One genre and artist per line<textarea name="rules" rows="4" maxlength="5000" '
                  'placeholder="Pop = Example Artist&#10;Indie = Example Band">' + esc(v["rules"]) + '</textarea></label>')
        if v["auto"]:
            html += f("sync","Sync now",kind="sub") + f("pause","Pause hourly checks",kind="sub")
        else:
            html += f("sync","Check connection",kind="sub")
        html += '</section><details><summary>Merge songs</summary><p>Combine Liked Songs and owned playlists into a private Library mix, once per tap. Match by track ID, preserve existing entries and skip episodes. Max 10,000 unique songs.</p>' + f("merge","Update Library mix") + '</details>'
        html += ('<details><summary>Change developer app</summary><p>Register the same callback under another eligible app. '
                 'Use this only for a legitimate migration. Sign in as the receiving listener.</p>'
                 f'<code>{esc(sp.REDIRECT)}</code>' + f("authorize","Authorize replacement app",
                 '<label>Replacement Client ID<input name="client" pattern="[a-fA-F0-9]{32}" required></label>') +
                 '<p>If the old app is about to lose access, prepare an encrypted snapshot first. It expires in one hour.</p>'
                 + f("snapshot","Prepare temporary snapshot",kind="sub") + '</details>')
    html += ('<details><summary>Disconnect &amp; erase data</summary><p>Remove all local accounts, rules, pending sign-ins and saved state. Spotify accounts and playlists remain. Also revoke access on Spotify.</p>'
             + f("erase","Disconnect and erase",'<label>Type ERASE<input name="decision" required pattern="ERASE"></label>',"danger") + '</details>')
    html += f("logout","Sign out of dashboard",kind="sub")
    return page("Your library", html)


def build(client, origin, password, secret, directory, store=None):
    if store is None:
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    sp.REDIRECT = origin + "/callback"
    sp.GATE = sp.Gate(directory / "cooldown.json", store=store)
    hub = Hub(client, secret, directory, store=store)
    sessions, attempts, pending, confirms = {}, [], {}, {}
    @asynccontextmanager
    async def lifespan(app):
        import asyncio
        async def prune():
            while True:
                await asyncio.sleep(30)
                for store in (sessions, pending, confirms):
                    for key, value in list(store.items()):
                        if value[0] <= time.monotonic():
                            del store[key]
        cleanup = asyncio.create_task(prune())
        worker = Thread(target=hub.run, daemon=True)
        worker.start()
        try:
            yield
        finally:
            cleanup.cancel()
            hub.jobs.put(("stop", None))
            await run_in_threadpool(worker.join, 5)

    async def route(request):
        path = request.url.path
        get = request.method in ("GET", "HEAD")
        if get and path == "/health":
            return Response("ok", status_code=200, headers=HEADERS)
        if request.headers.get("host") != urlsplit(origin).netloc:
            return Response(status_code=403, headers=HEADERS)
        if get and path[1:] in STATIC:
            name = path[1:]
            return Response((ROOT/"web"/name).read_bytes(), media_type=STATIC[name],
                            headers={**HEADERS, "Cache-Control":"no-cache"})
        if get and path == "/privacy":
            return page("Your data", """<section>One personal operator only. This host processes Spotify account IDs, names, library metadata, playlist contents and permissions to perform your requested actions. Only Spotify receives your Spotify password. Refresh credentials, custom rules, active playlist IDs and progress are encrypted on disk. The hosting provider operates this infrastructure. No analytics, advertising or AI receives library data.
<p>Live library reads stay in memory unless you request a one-hour snapshot. Staged destinations expire in 24 hours. A completed switch drops the previous local login. Hourly checks are optional. The service worker caches only public files.</p>
<p>Use Dashboard → Disconnect &amp; erase data to remove all local state except a request cooldown. Revoke the app on Spotify separately. Provider logs and backups follow your host’s retention policy. Contact the operator of your own deployment for help.</p><a href="/">Dashboard</a></section>""")
        now = time.monotonic()
        for store in (sessions, pending, confirms):
            for key, value in list(store.items()):
                if value[0] <= now:
                    del store[key]
        cookie = request.cookies.get(COOKIE, "")
        session = sessions.get(cookie)
        data = {}
        if not get:
            if request.headers.get("origin") != origin:
                return message("Wrong origin.",403)
            body = bytearray()
            async for chunk in request.stream():
                if len(body)+len(chunk)>24000:
                    return message("Form too large.",413)
                body.extend(chunk)
            data = {k:v[0] for k,v in parse_qs(body.decode(errors="replace")).items()}
            if path == "/login":
                attempts[:] = [t for t in attempts if t > now-300]
                if len(attempts) >= 8:
                    return message("Too many attempts. Wait five minutes.",429)
                if not secrets.compare_digest(password.encode(), data.get("password","").encode()):
                    attempts.append(now)
                    return message("Check the dashboard password.",401)
                sid = secrets.token_urlsafe(32)
                sessions[sid] = (now+43200, secrets.token_urlsafe(32))
                response = go("/")
                response.set_cookie(COOKIE,sid,secure=True,httponly=True,samesite="lax",max_age=43200)
                return response
        if get and path == "/callback":
            q = request.query_params
            state = pending.pop(q.get("state",""),None)
            if not state or not q.get("code"):
                return message("Expired or cancelled Spotify sign-in. Start again.")
            _, verifier, cid, owner = state
            try:
                tokens = await run_in_threadpool(sp.exchange, {"grant_type":"authorization_code", "client_id":cid,
                    "redirect_uri":sp.REDIRECT, "code":q["code"], "code_verifier":verifier})
                api = sp.Spotify(cid,tokens)
                p = await run_in_threadpool(api.call,"GET","/me")
                if owner not in sessions:
                    return message("Dashboard session ended. Sign in again.")
                ticket = secrets.token_urlsafe(32)
                confirms[ticket] = (time.monotonic()+300, {"client":cid, "label":sp.describe(p), "id":p["id"], "token":api.refresh})
                response = go("/")
                response.set_cookie("__Host-confirm",ticket,secure=True,httponly=True,samesite="lax",max_age=300)
                return response
            except (sp.SignInNeeded,sp.StopSync,sp.ApiError) as error:
                return message(str(error))
            except Exception:
                return message("Could not complete Spotify authorization. Check settings and try again.")
        if not session:
            if not get:
                return message("Please sign in again.",401)
            return page("Welcome back",'<section><h2>Private dashboard</h2><p>Use your hosting password here. Enter your Spotify password only on Spotify.</p>'
                        '<form method="post" action="/login"><label>Dashboard password<input name="password" type="password" autocomplete="current-password" required></label><button>Sign in</button></form></section>')
        csrf = session[1]
        ticket = request.cookies.get("__Host-confirm","")
        if get:
            if path != "/":
                return message("Page unavailable.",404)
            if ticket in confirms:
                a = confirms[ticket][1]
                return page("Confirm listener",f'<section><h2>{esc(a["label"])}</h2><p>App ending in {esc(a["client"][-6:])}. Store an encrypted login for this account. A different listener or app will be staged until you approve the transfer.</p>'
                            + form(csrf,"confirm","Use this account")+form(csrf,"discard","Cancel",kind="sub")+"</section>")
            return dashboard(hub,csrf)
        if not secrets.compare_digest(data.get("nonce","").encode(),csrf.encode()):
            return message("Session changed. Reload the dashboard.",403)
        if path == "/logout":
            sessions.pop(cookie,None)
            confirms.pop(ticket,None)
            response = go()
            response.delete_cookie(COOKIE,secure=True,httponly=True,samesite="lax")
            return response
        if path == "/authorize":
            cid = data.get("client",hub.view["client"]).strip().lower()
            if not re.fullmatch("[a-f0-9]{32}",cid):
                return message("Enter the 32-character Client ID.")
            try:
                sp.GATE.check()
            except sp.StopSync as error:
                return message(str(error),429)
            state, verifier, url = sp.auth_url(cid,sp.WRITE)
            pending[state] = (now+600,verifier,cid,cookie)
            return page("Connect Spotify",'<section>Approve access to read your library, add saves and follows, and edit playlists. Confirm the account after Spotify sends you back.<p><a class="button" href="'+esc(url)+'">Continue to Spotify ↗</a></p><a href="/">Cancel</a></section>')
        if path in ("/confirm","/discard"):
            record = confirms.pop(ticket,None)
            if not record:
                return message("Confirmation expired. Start again.")
            error = hub.submit("connect", record[1]) if path=="/confirm" else ""
        elif path in ("/transfer","/recover","/cancel","/merge","/enable","/sync","/pause","/snapshot","/erase","/accept"):
            if path in ("/erase","/accept") and data.get("decision") != path[1:].upper():
                return message("Type the confirmation word.")
            if path == "/erase":
                pending.clear()
                confirms.clear()
                sessions.clear()
            error = hub.submit(path[1:],data.get("rules",""), None if path == "/erase" else data.get("revision",""))
        else:
            return message("Unknown action.",404)
        return message(error,409) if error else go()

    app = Starlette(routes=[Route("/{path:path}",route,methods=["GET","POST"])], lifespan=lifespan)
    app.state.hub = hub
    return app


def main():
    import uvicorn
    load_dotenv(ROOT/".env", override=False, interpolate=False)
    origin = (os.getenv("SYNC_PUBLIC_URL") or os.getenv("RENDER_EXTERNAL_URL","")).rstrip("/")
    cid = os.getenv("SPOTIFY_CLIENT_ID","").strip().lower()
    password, secret = os.getenv("SYNC_ADMIN_PASSWORD",""), os.getenv("SYNC_VAULT_SECRET","")
    if not re.fullmatch(r"https://[a-zA-Z0-9.-]+(?::[0-9]+)?",origin):
        raise SystemExit("Set SYNC_PUBLIC_URL to your HTTPS origin, or deploy on Render.")
    if not re.fullmatch("[a-f0-9]{32}",cid):
        raise SystemExit("Set SPOTIFY_CLIENT_ID to your dashboard Client ID.")
    if min(len(password),len(secret)) < 32 or password==secret:
        raise SystemExit("Use two separate random secrets of at least 32 characters each.")
    mongo_uri = os.getenv("MONGODB_URI", "").strip()
    store = sp.MongoState(mongo_uri) if mongo_uri else None
    directory = Path(os.getenv("SYNC_DATA_DIR") or ("/tmp/mixport" if store else "/var/data/mixport"))
    app = build(cid,origin,password,secret,directory,store=store)
    uvicorn.run(app,host=os.getenv("BIND_HOST","127.0.0.1"),port=int(os.getenv("PORT") or 10000),
                access_log=False,proxy_headers=False)


if __name__ == "__main__":
    main()
