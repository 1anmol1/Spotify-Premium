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
from starlette.responses import Response, HTMLResponse, JSONResponse, RedirectResponse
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
           "Content-Security-Policy":"default-src 'none'; script-src 'self'; style-src 'self'; "
           "img-src 'self' https://*.scdn.co https://*.spotifycdn.com; "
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


def form(token, action, label, content="", kind="", attrs=""):
    return (f'<form action="/{action}" method="post" {attrs}><input type="hidden" name="nonce" value="{token}">'
            f'{content}<button class="{kind}">{esc(label)}</button></form>')


def avatar_html(url, label):
    if url and url.startswith("https://"):
        return f'<img class="avatar" src="{esc(url)}" alt="" width="48" height="48">'
    ch = esc((label or "S")[:1].upper())
    return f'<span class="avatar fallback" aria-hidden="true">{ch}</span>'


def cover_html(url, cls="cover"):
    if url and url.startswith("https://"):
        return f'<img class="{cls}" src="{esc(url)}" alt="" loading="lazy">'
    return f'<span class="{cls} fallback" aria-hidden="true">♪</span>'


def render_rows(tracks, list_id, side, has_other, hidden=False, owned_pl=False):
    arrow = "→" if side == "active" else "←"
    hid = " hidden" if hidden else ""
    if not tracks:
        return (f'<tbody class="track-group" data-list-id="{esc(list_id)}"{hid}>'
                f'<tr><td colspan="6" class="empty-cell">No songs loaded yet. Click ↻ Sync above.</td></tr></tbody>')
    rows = []
    for idx, t in enumerate(tracks, 1):
        uri = esc(t.get("uri", ""))
        artist_attr = esc(t.get("artist", ""))
        name = esc(t.get("name", ""))
        artists = esc(t.get("artists") or t.get("artist", ""))
        album = esc(t.get("album", ""))
        added = esc(t.get("added_at", ""))
        dur = esc(t.get("duration", ""))
        dup = bool(t.get("duplicate"))
        dup_badge = '<span class="dup-badge">Duplicate</span>' if dup else ""
        dedupe_btn = (f'<button type="button" class="mini-dedupe" data-dedupe-side="{side}" '
                      f'data-dedupe-pid="{esc(list_id)}" data-dedupe-uri="{uri}" '
                      f'title="Remove duplicate song from playlist">✕</button>' if (dup and owned_pl) else "")
        move_btn = (f'<button type="button" class="mini-move" data-move-kind="track" data-move-id="{uri}" '
                    f'data-move-side="{side}" title="Transfer song">{arrow}</button>' if has_other else "")
        rows.append(
            f'<tr class="track-row{" is-dup" if dup else ""}" draggable="true" data-kind="track" data-id="{uri}" data-side="{side}" '
            f'data-artist="{artist_attr}" data-search="{esc((name + " " + artists + " " + album).lower())}">'
            f'<td class="col-num">{idx}</td>'
            f'<td class="col-title"><div class="tcell">{cover_html(t.get("cover"), "tcover")}'
            f'<div class="tmeta"><strong>{name}{dup_badge}</strong><small>{artists}</small></div></div></td>'
            f'<td class="col-album">{album}</td>'
            f'<td class="col-date">{added}</td>'
            f'<td class="col-dur">{dur}</td>'
            f'<td class="col-act"><div class="act-wrap">{dedupe_btn}{move_btn}</div></td></tr>'
        )
    return f'<tbody class="track-group" data-list-id="{esc(list_id)}"{hid}>' + "".join(rows) + "</tbody>"


def render_canvas(side, acct, preview, csrf, rev, auto, smart, rules, has_other):
    role = "Current" if side == "active" else "Destination"
    badge = "Old account" if side == "active" else "New account"
    arrow = "→" if side == "active" else "←"
    def f(action, label, extra="", kind="", attrs=""):
        return form(csrf, action, label, '<input type="hidden" name="revision" value="' + rev + '">' + extra, kind, attrs)

    if not acct:
        step = "Step 1 · Old" if side == "active" else "Step 2 · New"
        title = "Connect old Spotify" if side == "active" else "Connect new Spotify"
        desc = "Start with the account holding your library." if side == "active" else "Authorize your new Spotify account to see both canvases side by side."
        return (f'<div class="canvas acct-empty" data-canvas="{side}">'
                f'<span class="role-tag">{step}</span><h3>{title}</h3><p class="note">{desc}</p>'
                + f("authorize", "Connect Spotify account") + '</div>')

    playlists = preview.get("playlists") or []
    liked = preview.get("liked") or preview.get("tracks") or []
    likes_total = preview.get("likes_total") if preview.get("likes_total") is not None else len(liked)
    sync_act = "sync" if side == "active" else "sync_target"
    en_act = "enable" if side == "active" else "enable_target"
    pause_act = "pause" if side == "active" else "pause_target"

    head = (f'<div class="canvas-head"><div class="acct-top">{avatar_html(acct[2] if len(acct)>2 else "", acct[0])}'
            f'<div><span class="role-tag">{badge}</span><strong>{esc(role)} · {esc(acct[0])}</strong>'
            f'<small>App …{esc(acct[1])}</small></div></div>'
            f'<div class="head-actions">'
            f'<button type="button" class="pill-btn toggle-create" data-side="{side}">+ Create</button>'
            + f(sync_act, "↻ Sync", kind="pill-btn sub") + '</div></div>')

    create_box = (f'<div class="create-box" data-create-box="{side}" hidden>'
                  + f("create_playlist", "Create playlist",
                      f'<input type="hidden" name="side" value="{side}"><input name="name" maxlength="100" required placeholder="New playlist name">',
                      kind="pill-btn") + '</div>')

    lib_head = (f'<div class="lib-bar"><span class="chip-active">Playlists</span>'
                f'<input type="search" class="canvas-search" data-side="{side}" placeholder="Search songs or playlists…"></div>')

    liked_row = (f'<div class="pl-row is-selected drop-slot" data-select="__liked__" data-side="{side}" '
                 f'data-drop-side="{side}" data-drop-target="__liked__" data-search="liked songs">'
                 f'<span class="heart-tile" aria-hidden="true">♥</span>'
                 f'<div class="pl-meta"><strong>Liked Songs</strong><small>📌 Playlist · {likes_total} songs</small></div></div>')

    pl_rows = []
    tbodies = [render_rows(liked, "__liked__", side, has_other, hidden=False)]
    for p in playlists:
        pid = esc(p.get("id", ""))
        pname = esc(p.get("name", "Playlist"))
        powner = esc(p.get("owner_name") or ("You" if p.get("owned") else "Spotify"))
        pcount = p.get("count")
        cnt_str = f" · {pcount} songs" if pcount is not None else ""
        move_btn = (f'<button type="button" class="mini-move" data-move-kind="playlist" data-move-id="{pid}" '
                    f'data-move-side="{side}" title="Transfer playlist">{arrow}</button>' if has_other else "")
        drop_attr = f' data-drop-side="{side}" data-drop-target="{pid}"' if p.get("owned") else ""
        pl_rows.append(
            f'<div class="pl-row drop-slot" draggable="true" data-kind="playlist" data-id="{pid}" data-side="{side}" '
            f'data-select="{pid}"{drop_attr} data-search="{esc(pname.lower())}">'
            f'{cover_html(p.get("cover"), "pl-thumb")}'
            f'<div class="pl-meta"><strong>{pname}</strong><small>Playlist · {powner}{cnt_str}</small></div>'
            f'{move_btn}</div>'
        )
        tbodies.append(render_rows(p.get("tracks") or [], pid, side, has_other, hidden=True, owned_pl=bool(p.get("owned"))))

    table = (f'<div class="table-wrap"><table class="sp-table">'
             f'<thead><tr><th class="col-num">#</th><th>Title</th><th class="col-album">Album</th>'
             f'<th class="col-date">Date added</th><th class="col-dur">⏱</th><th class="col-act"></th></tr></thead>'
             + "".join(tbodies) + '</table></div>')

    chk = "checked" if smart else ""
    cat_open = " open" if auto else ""
    cat_box = (f'<details class="cat-box"{cat_open}><summary>Auto-categorize likes into single-word genres '
               f'{"(On)" if auto else "(Off)"}</summary>'
               f'<p class="note">Checks your custom rules, built-in genre catalog, and public Spotify user playlists to pick a clean single-word genre per song—works on both accounts.</p>'
               + f(en_act, "Save & enable auto-categorize",
                   f'<label class="chk"><input type="checkbox" name="smart" value="1" {chk}> Use built-in smart genre matcher</label>'
                   f'<label>Custom rules (one Genre = Artist per line)<textarea class="rules-box" data-side="{side}" name="rules" rows="3" maxlength="5000" '
                   f'placeholder="Bollywood = Arijit Singh&#10;Pop = Taylor Swift">{esc(rules)}</textarea></label>')
               + (f(pause_act, "Pause auto-categorize", kind="sub") if auto else "")
               + '</details>')

    return (f'<div class="canvas drop-canvas" data-canvas="{side}" data-drop-side="{side}" data-drop-target="__liked__">'
            f'{head}{create_box}{lib_head}<div class="pl-list">{liked_row}{"".join(pl_rows)}</div>'
            f'{table}{cat_box}</div>')


def dashboard(hub, csrf):
    v = hub.view
    def f(action, label, extra="", kind="", attrs=""):
        return form(csrf, action, label, '<input type="hidden" name="revision" value="' + v["rev"] + '">' + extra, kind, attrs)

    active, dest = v["active"], v["next"]
    prog = hub.progress or {"pct": 0, "phase": "Idle"}
    pct = prog["pct"] if hub.busy else (100 if active and v["last"] else 0)
    state = "Syncing" if hub.busy else ("Auto-categorize on" if (v["auto"] or v.get("next_auto")) else ("Connected" if active else "Start here"))
    hero_cls = "hero is-busy" if hub.busy else "hero"
    eq = '<span class="eq" aria-hidden="true"><i></i><i></i><i></i></span>' if (hub.busy or v["auto"] or v.get("next_auto")) else ""
    html = (f'<section class="{hero_cls}"><div class="hero-row"><strong>{eq}{state}</strong>'
            f'<a class="refresh" href="/">Refresh ↻</a></div>'
            f'<p role="status">{esc(hub.status)}</p>'
            f'<div class="progress-wrap"><div class="progress-track"><div class="progress-fill" style="width:{pct}%"></div></div>'
            f'<div class="progress-meta"><small id="phase">{esc(prog["phase"] if hub.busy else (v["last"] or "Ready"))}</small>'
            f'<small id="pct">{pct}%</small></div></div></section>')
    if hub.busy:
        html += '<span id="busy" hidden></span>'

    has_both = bool(active and dest)
    bridge_cls = "bridge is-flowing" if (has_both and hub.busy) else ("bridge is-ready" if has_both else "bridge")
    html += '<section class="stage"><div class="stage-head"><h2>Your Library · Old ↔ New</h2>'
    if has_both:
        html += '<small>Drag any song or playlist between canvases (both directions), or tap → / ←. Duplicates are skipped.</small>'
    html += '</div><div class="dual-canvas">'
    html += render_canvas("active", active, v.get("preview") or {}, csrf, v["rev"], v["auto"], v.get("smart", True), v["rules"], has_both)
    html += f'<div class="{bridge_cls}" aria-hidden="true"><span></span><span></span><span></span></div>'
    html += render_canvas("next", dest, v.get("next_preview") or {}, csrf, v["rev"], v.get("next_auto", False), v.get("next_smart", True), v.get("next_rules", ""), has_both)
    html += '</div>'

    if has_both:
        html += ('<form id="move-form" action="/move" method="post" hidden>'
                 f'<input type="hidden" name="nonce" value="{csrf}">'
                 f'<input type="hidden" name="revision" value="{v["rev"]}">'
                 '<input type="hidden" name="direction" value="forward">'
                 '<input type="hidden" name="kind" value="">'
                 '<input type="hidden" name="id" value="">'
                 '<input type="hidden" name="target" value=""></form>')
        html += '<div class="transfer-bar">' + f("transfer", "Transfer entire library (Old → New)", attrs='id="transfer-form"')
        if v["backup"]:
            html += f("recover", f"Use temporary snapshot (expires {v['backup']})", kind="sub")
        if v.get("incomplete"):
            html += f("accept", "Finish without skipped items", '<label>Type ACCEPT to confirm<input name="decision" required pattern="ACCEPT"></label>', "danger")
        html += f("cancel", "Cancel destination", kind="sub") + '</div>'
    elif active:
        html += f("authorize", "Connect new account (side-by-side)", kind="")
    if has_both:
        html += f("authorize", "Reconnect an account", kind="sub")
    html += '</section>'

    if active:
        html += ('<form id="dedupe-form" action="/dedupe_playlist" method="post" hidden>'
                 f'<input type="hidden" name="nonce" value="{csrf}">'
                 f'<input type="hidden" name="revision" value="{v["rev"]}">'
                 '<input type="hidden" name="side" value="active">'
                 '<input type="hidden" name="pid" value="">'
                 '<input type="hidden" name="uri" value=""></form>')
        html += '<details><summary>Merge songs into Library mix</summary><p>Combine Liked Songs and owned playlists into one private <b>Library mix</b> playlist (max 10,000 tracks, skips episodes).</p>' + f("merge", "Update Library mix") + '</details>'
        html += ('<section><h2>Change Spotify Developer API (Password Required)</h2><p>Current App ID ends in <b>…' + esc(v["client"][-6:]) + '</b>. Register this exact callback on your replacement Spotify app:</p>'
                 f'<code>{esc(sp.REDIRECT)}</code>' + f("authorize", "Authorize replacement developer app",
                 '<label>Replacement Client ID (32 hex chars)<input name="client" pattern="[a-fA-F0-9]{32}" required></label>'
                 '<label>Dashboard password (verified server-side)<input name="admin_password" type="password" autocomplete="current-password" required></label>') +
                 '<p>Optional: prepare a 1-hour encrypted snapshot before switching.</p>'
                 + f("snapshot", "Prepare temporary snapshot", kind="sub") + '</section>')
    html += ('<details><summary>Disconnect &amp; erase data</summary><p>Remove all local/database connections, rules, snapshots, and state.</p>'
             + f("erase", "Disconnect and erase", '<label>Type ERASE<input name="decision" required pattern="ERASE"></label>', "danger") + '</details>')
    html += f("logout", "Sign out of dashboard", kind="sub")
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
                confirms[ticket] = (time.monotonic()+300, {"client":cid, "label":sp.describe(p), "id":p["id"], "avatar":sp.cover_url(p), "token":api.refresh})
                response = go("/")
                response.set_cookie("__Host-confirm",ticket,secure=True,httponly=True,samesite="lax",max_age=300)
                return response
            except (sp.SignInNeeded,sp.StopSync,sp.ApiError) as error:
                return message(str(error))
            except Exception:
                return message("Could not complete Spotify authorization. Check settings and try again.")
        if not session:
            if path == "/status":
                return Response(status_code=401, headers=HEADERS)
            if not get:
                return message("Please sign in again.",401)
            return page("Welcome back",'<section><h2>Private dashboard</h2><p>Use your hosting password here. Enter your Spotify password only on Spotify.</p>'
                        '<form method="post" action="/login"><label>Dashboard password<input name="password" type="password" autocomplete="current-password" required></label><button>Sign in</button></form></section>')
        csrf = session[1]
        ticket = request.cookies.get("__Host-confirm","")
        if get:
            if path == "/status":
                return JSONResponse({"busy": hub.busy, "status": hub.status, "progress": hub.progress, "last": hub.view["last"]}, headers=HEADERS)
            if path != "/":
                return message("Page unavailable.",404)
            if ticket in confirms:
                a = confirms[ticket][1]
                return page("Confirm listener",f'<section><div class="acct-top">{avatar_html(a.get("avatar",""), a["label"])}<div><h2>{esc(a["label"])}</h2><small>App ending in {esc(a["client"][-6:])}</small></div></div><p class="note">Store an encrypted login for this account. A different listener or app will be staged until you approve the transfer.</p>'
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
            if "client" in data:
                attempts[:] = [t for t in attempts if t > now - 300]
                if len(attempts) >= 8:
                    return message("Too many password attempts. Wait five minutes.", 429)
                if not secrets.compare_digest(password.encode(), data.get("admin_password", "").encode()):
                    attempts.append(now)
                    return message("Enter your dashboard password to change the developer app.", 401)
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
        elif path in ("/enable", "/enable_target"):
            payload = {"rules": data.get("rules", ""), "smart": data.get("smart") == "1"}
            error = hub.submit(path[1:], payload, data.get("revision", ""))
        elif path == "/move":
            payload = {
                "direction": data.get("direction", "forward"),
                "kind": data.get("kind", ""),
                "id": data.get("id", ""),
                "target": data.get("target", ""),
            }
            error = hub.submit("move", payload, data.get("revision", ""))
        elif path == "/create_playlist":
            payload = {"side": data.get("side", "active"), "name": data.get("name", "")}
            error = hub.submit("create_playlist", payload, data.get("revision", ""))
        elif path == "/dedupe_playlist":
            payload = {"side": data.get("side", "active"), "pid": data.get("pid", ""), "uri": data.get("uri", "")}
            error = hub.submit("dedupe_playlist", payload, data.get("revision", ""))
        elif path in ("/transfer","/recover","/cancel","/merge","/sync","/sync_target","/pause","/pause_target","/snapshot","/erase","/accept"):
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
