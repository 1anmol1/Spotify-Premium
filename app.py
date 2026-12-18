"""Run one instance behind a trusted HTTPS reverse proxy."""
import hashlib, json, os, re, secrets, time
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
           "Content-Security-Policy":"default-src 'none'; script-src 'self' https://sdk.scdn.co; style-src 'self'; "
           "img-src 'self' https://*.scdn.co https://*.spotifycdn.com; "
           "media-src 'self' blob: https://*.scdn.co https://*.spotifycdn.com https://*.spotify.com; "
           "frame-src https://sdk.scdn.co; "
           "connect-src 'self' https://api.spotify.com https://apresolve.spotify.com https://*.spotify.com https://*.scdn.co wss://*.spotify.com; "
           "manifest-src 'self'; worker-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"}
COOKIE = "__Host-mixport"


def page(title, body, code=200, nav=None, active_path="", auth_mode=False, player_bar="", auto_tour=False):
    nav_html = ""
    if nav:
        role_badge = '<span class="role-pill is-admin">Admin</span>' if nav["role"] == "admin" else f'<span class="role-pill">{esc(nav["email"])}</span>'
        logout_btn = f'<form class="inline-form" action="/logout" method="post"><input type="hidden" name="nonce" value="{nav["csrf"]}"><button class="pill-btn sub">Sign out</button></form>'
        nav_tabs = [
            ("/", "Library & Transfer", "Side-by-side Spotify libraries, songs, and transfers"),
            ("/genres", "Auto-Categorize", "Live single-word genre categorization"),
            ("/discover", "Discover & Tools", "Catalog search, similar songs, Top Tracks, and Library Mix"),
            ("/about", "About Mixport", "Visual side-by-side guide to Mixport features"),
        ]
        if nav["role"] == "admin":
            nav_tabs.append(("/settings", "Settings & Admin", "User accounts, Developer API, health, and data controls"))
        nav_tabs.append(("/privacy", "Privacy", "Detailed data privacy and security policy"))
        tabs = "".join(
            f'<a href="{p}" class="nav-tab{" is-active" if active_path == p else ""}" data-tip="{tip}">{label}</a>'
            for p, label, tip in nav_tabs
        )
        nav_html = f'<nav class="top-nav" aria-label="Dashboard sections"><div class="nav-tabs">{tabs}</div><div class="nav-user">{role_badge}{logout_btn}</div></nav>'
    elif not auth_mode:
        pub_tabs = "".join(
            f'<a href="{p}" class="nav-tab{" is-active" if active_path == p else ""}">{label}</a>'
            for p, label in (
                ("/", "Home"),
                ("/about", "About Mixport"),
                ("/request-access", "Request Access"),
                ("/privacy", "Privacy"),
            )
        )
        nav_html = (
            f'<nav class="top-nav" aria-label="Public navigation"><div class="nav-tabs">{pub_tabs}</div>'
            '<div class="nav-user"><a href="/login" class="pill-btn nav-link-btn">Sign in</a></div></nav>'
        )
    tour_html = ""
    if nav and not auth_mode:
        auto_flag = "1" if auto_tour else "0"
        tour_html = (
            '<div id="tour-shade-top" class="tour-shade" hidden></div>'
            '<div id="tour-shade-bottom" class="tour-shade" hidden></div>'
            '<div id="tour-shade-left" class="tour-shade" hidden></div>'
            '<div id="tour-shade-right" class="tour-shade" hidden></div>'
            '<div id="tour-ring" class="tour-ring" hidden></div>'
            f'<aside id="tour-card" class="tour-card" role="dialog" aria-modal="true" aria-labelledby="tour-title" data-auto-tour="{auto_flag}" data-csrf="{nav["csrf"]}" hidden>'
            '<div class="tour-head"><span id="tour-step-lbl" class="role-tag">Step 1 of 15</span><button type="button" id="tour-skip" class="pill-btn sub">Skip</button></div>'
            '<h3 id="tour-title">Welcome to Mixport</h3>'
            '<p id="tour-body" class="note"></p>'
            '<div class="tour-actions"><button type="button" id="tour-next" class="button">Next →</button></div>'
            '</aside>'
        )
    main_html = (
        f'<main class="auth-shell">{body}<footer class="auth-foot"><a href="/">Interactive Demo</a> · <a href="/request-access">Request Access</a> · <a href="/about">Get to know Mixport</a> · <a href="/privacy">Privacy &amp; security</a> · '
        '<a href="https://www.spotify.com/account/apps/">Manage Spotify access</a> · Mixport</footer></main>'
        if auth_mode else
        f'<main><header><a href="/" class="brand"><img src="/icon-192.png" width="38" height="38" alt="">Mixport</a>'
        f'<div class="hdr-right"><a href="/" class="home-pill" data-tip="Home">⌂</a><button id="install" hidden>Install App</button></div></header>{nav_html}<div id="network" hidden>Offline · reconnect before making changes</div>'
        f'<h1 class="page-title">{esc(title)}</h1>{body}{player_bar}'
        f'{tour_html}'
        '<button type="button" id="scroll-top-btn" class="scroll-top-btn" hidden aria-label="Scroll to top" data-tip="Scroll to top">↑</button>'
        '<footer><a href="/about">Get to know Mixport</a> · <a href="/privacy">Privacy &amp; security</a> · <a href="https://www.spotify.com/account/apps/">Manage Spotify access</a>'
        '<details><summary>Install Mixport as an app</summary>Android · Chrome menu → Add to Home screen → Install.'
        '<br>iPhone · Safari → Share → Add to Home Screen → Open as Web App → Add.</details>'
        'Mixport personal library manager. Uses official Spotify Web API.</footer></main>'
    )
    return HTMLResponse(f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#121212"><meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<link rel="manifest" href="/manifest.webmanifest"><link rel="apple-touch-icon" href="/apple.png">
<link rel="icon" href="/icon-192.png"><link rel="stylesheet" href="/app.css">
<script defer src="/app.js"></script><title>{esc(title)} · Mixport</title></head>
<body class="{'auth-body' if auth_mode else ''}">{main_html}</body></html>""", status_code=code, headers=HEADERS)


def message(text, code=400, nav=None):
    return page("Check this step", f'<section>{esc(text)}<p><a href="/">Back to dashboard</a></p></section>', code, nav=nav, active_path="")


def go(path="/"):
    return RedirectResponse(path, status_code=303, headers=HEADERS)


def form(token, action, label, content="", kind="", attrs=""):
    return (f'<form action="/{action}" method="post" {attrs}><input type="hidden" name="nonce" value="{token}">'
            f'{content}<button class="{kind}">{esc(label)}</button></form>')


HEART_SVG = ('<svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true">'
             '<path d="M12 21.35l-1.45-1.32C5.4 15.36 2 12.28 2 8.5 2 5.42 4.42 3 7.5 3c1.74 0 3.41.81 4.5 2.09C13.09 3.81 14.76 3 16.5 3 19.58 3 22 5.42 22 8.5c0 3.78-3.4 6.86-8.55 11.54L12 21.35z" fill="currentColor"/></svg>')
NOTE_SVG = ('<svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true">'
            '<path d="M12 3v10.55A4 4 0 1 0 14 17V7h4V3h-6z" fill="currentColor"/></svg>')
QUEUE_SVG = ('<svg class="q-ico" viewBox="0 0 24 24" width="15" height="15" aria-hidden="true">'
             '<rect x="3" y="4" width="18" height="6" rx="3" fill="none" stroke="currentColor" stroke-width="2.1"/>'
             '<path d="M3 14.5h18M3 19.5h18" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round"/>'
             '</svg>')


def avatar_html(url, label, tip=""):
    tip_attr = f' data-tip="{esc(tip)}"' if tip else ""
    if url and url.startswith("https://"):
        return f'<img class="avatar" src="{esc(url)}" alt="" width="48" height="48"{tip_attr}>'
    ch = esc((label or "S")[:1].upper())
    return f'<span class="avatar fallback" aria-hidden="true"{tip_attr}>{ch}</span>'


def pw_input(attrs_html, btn_id=""):
    bid = f' id="{esc(btn_id)}"' if btn_id else ""
    return (
        f'<div class="auth-pass-wrap"><input {attrs_html}>'
        f'<button type="button"{bid} class="auth-eye js-toggle-pw" aria-label="Show password" data-tip="Show password">👁</button></div>'
    )


def cover_html(url, cls="cover"):
    if url and url.startswith("https://"):
        return f'<img class="{cls}" src="{esc(url)}" alt="" loading="lazy">'
    return f'<span class="{cls} fallback" aria-hidden="true">{NOTE_SVG}</span>'


def _can_play(acct):
    if not acct:
        return False
    tier = (acct[4] if len(acct) > 4 else "").strip().casefold()
    return (not tier) or tier == "premium"


def _any_playable(v):
    return any(_can_play(v.get(k)) for k in ("active", "next") if v.get(k))


def render_table(tracks, list_id, side, has_other, owned_pl=False, playable=True):
    arrow = "→" if side == "active" else "←"
    if not tracks:
        return '<div class="empty-cell">No songs loaded yet. Click <b>↻ Sync</b> to load tracks.</div>'
    rows = []
    for idx, t in enumerate(tracks, 1):
        uri = esc(t.get("uri", ""))
        artist_attr = esc(t.get("artist", ""))
        name = esc(t.get("name", ""))
        artists = esc(t.get("artists") or t.get("artist", ""))
        album = esc(t.get("album", ""))
        added = esc(t.get("added_at", ""))
        dur = esc(t.get("duration", ""))
        dur_ms = int(t.get("duration_ms") or 0)
        cover = esc(t.get("cover", ""))
        dup = bool(t.get("duplicate"))
        diff_users = t.get("diff_users") or []
        if dup and diff_users:
            who = ", ".join(diff_users[:3]) + ("…" if len(diff_users) > 3 else "")
            dup_badge = f'<span class="dup-badge is-diff-user" data-tip="Same song added by different users: {esc(", ".join(diff_users))}">⚠ Diff users ({esc(who)})</span>'
        elif dup:
            dup_badge = '<span class="dup-badge" data-tip="Duplicate song in playlist">Duplicate</span>'
        else:
            dup_badge = ""
        play_btn = f'<button type="button" class="mini-play" data-play-uri="{uri}" data-play-side="{side}" data-tip="Play on active Spotify device">▶</button>' if (uri and playable) else ""
        q_btn = f'<button type="button" class="mini-queue" aria-label="Add to queue" data-queue-uri="{uri}" data-play-side="{side}" data-tip="Add song to Spotify queue">{QUEUE_SVG}</button>' if (uri and playable) else ""
        dedupe_btn = (f'<button type="button" class="mini-dedupe" data-dedupe-side="{side}" '
                      f'data-dedupe-pid="{esc(list_id)}" data-dedupe-uri="{uri}" '
                      f'data-tip="Remove duplicate copy">✕</button>' if (dup and owned_pl) else "")
        move_btn = (f'<button type="button" class="mini-move" data-move-kind="track" data-move-id="{uri}" '
                    f'data-move-side="{side}" data-tip="Move song to opposite account">{arrow}</button>' if has_other else "")
        rows.append(
            f'<tr class="track-row{" is-dup" if dup else ""}" draggable="true" data-kind="track" data-id="{uri}" data-side="{side}" '
            f'data-idx="{idx}" data-name="{name}" data-artists="{artists}" data-artist="{artist_attr}" data-album="{album}" data-date="{added}" data-dur="{dur}" data-dur-ms="{dur_ms}" data-cover="{cover}" data-dup="{"1" if dup else "0"}" data-diff-users="{esc(", ".join(diff_users))}" data-owned="{"1" if owned_pl else "0"}" data-list-id="{esc(list_id)}" '
            f'data-search="{esc((name + " " + artists + " " + album).lower())}">'
            f'<td class="col-num">{idx}</td>'
            f'<td class="col-title"><div class="tcell">{cover_html(t.get("cover"), "tcover")}'
            f'<div class="tmeta"><strong>{name}{dup_badge}</strong><small class="sub-art">{artists}</small></div></div></td>'
            f'<td class="col-artist"><span class="cell-clip">{artists}</span></td>'
            f'<td class="col-album"><span class="cell-clip">{album}</span></td>'
            f'<td class="col-date">{added}</td>'
            f'<td class="col-dur">{dur}</td>'
            f'<td class="col-act"><div class="act-wrap">{play_btn}{q_btn}{dedupe_btn}{move_btn}</div></td></tr>'
        )
    return ('<div class="table-wrap"><table class="sp-table">'
            '<colgroup><col class="w-num"><col class="w-title"><col class="w-artist"><col class="w-album">'
            '<col class="w-date"><col class="w-dur"><col class="w-act"></colgroup>'
            '<thead><tr><th class="col-num">#</th><th>Title</th><th class="col-artist">Artist</th><th class="col-album">Album</th>'
            '<th class="col-date">Date added</th><th class="col-dur">⏱</th><th class="col-act"></th></tr></thead>'
            '<tbody>' + "".join(rows) + '</tbody></table></div>')


def _fmt_total_dur(tracks):
    total_sec = sum(max(0, int((t.get("duration_ms") or 0) // 1000)) for t in tracks)
    if not total_sec:
        return ""
    hrs, rem = divmod(total_sec, 3600)
    mins, secs = divmod(rem, 60)
    return f"{hrs} hr {mins} min" if hrs else f"{mins} min {secs} sec"


def _canvas_transfer_sets(v):
    copies = v.get("copies") or {}
    rev_copies = v.get("rev_copies") or {}
    active_pls = (v.get("preview") or {}).get("playlists") or []
    next_pls = (v.get("next_preview") or {}).get("playlists") or []
    opp_for_active = {(p.get("name") or "").strip().casefold() for p in next_pls if p.get("name")}
    opp_for_next = {(p.get("name") or "").strip().casefold() for p in active_pls if p.get("name")}
    active_ids = set(copies.keys()) | set(rev_copies.values())
    next_ids = set(copies.values()) | set(rev_copies.keys())
    return active_ids, opp_for_active, next_ids, opp_for_next


def render_canvas(side, acct, preview, csrf, rev, has_other, allow_g=False, transferred_ids=None, transferred_names=None):
    role = "Account 1" if side == "active" else "Account 2"
    badge = "Account 1" if side == "active" else "Account 2"
    arrow = "→" if side == "active" else "←"
    lib_svg = (
        '<svg viewBox="0 0 20 20" width="16" height="16" aria-hidden="true">'
        '<path d="M3 3.5v13M7.5 3.5v13M11.5 4.2l4.8 12" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/>'
        '</svg>'
    )
    folder_svg = (
        '<svg viewBox="0 0 20 20" width="19" height="19" aria-hidden="true">'
        '<path d="M2.5 5.2A1.7 1.7 0 0 1 4.2 3.5h3.7l1.7 1.8h6.2a1.7 1.7 0 0 1 1.7 1.7v7.8a1.7 1.7 0 0 1-1.7 1.7H4.2a1.7 1.7 0 0 1-1.7-1.7V5.2z" '
        'fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/>'
        '</svg>'
    )
    pin_svg = (
        '<svg class="pin-ico" viewBox="0 0 16 16" width="11" height="11" aria-hidden="true">'
        '<path d="M9.8 1.5l4.7 4.7-1.4 1.4-1.1-.4-2.8 2.8.4 2.1-1.3 1.3-2.5-2.5-3.4 3.4-1.1-1.1 3.4-3.4L2.2 7.3 3.5 6l2.1.4L8.4 3.6l-.4-1.1 1.8-1z" fill="currentColor"/>'
        '</svg>'
    )
    collapse_btn = (f'<button type="button" class="rail-btn" id="toggle-{side}" data-side="{side}" aria-expanded="true" '
                    f'data-tip="Minimize or expand {badge} sidebar">{lib_svg}</button>')
    def f(action, label, extra="", kind="", attrs=""):
        return form(csrf, action, label, '<input type="hidden" name="revision" value="' + rev + '">' + extra, kind, attrs)

    if not acct:
        step = "Step 1 · Account 1" if side == "active" else "Step 2 · Account 2"
        title = "Connect Account 1" if side == "active" else "Connect Account 2"
        desc = "Connect your first Spotify account." if side == "active" else "Connect your second Spotify account to view both libraries side by side."
        return (f'<div class="canvas acct-empty pane-{side}" data-canvas="{side}">'
                f'<div class="pane-bar">{collapse_btn}<span class="role-tag">{step}</span></div>'
                f'<div class="pane-body"><h3>{title}</h3><p class="note">{desc}</p>'
                + f("authorize", "Connect Spotify account") + '</div></div>')

    playlists = preview.get("playlists") or []
    liked = preview.get("liked") or preview.get("tracks") or []
    likes_total = preview.get("likes_total") if preview.get("likes_total") is not None else len(liked)
    sync_act = "sync" if side == "active" else "sync_target"

    email_lbl = (acct[3] if len(acct) > 3 and acct[3] else acct[0])
    tier_lbl = (acct[4] if len(acct) > 4 and acct[4] else "")
    tier_cls = "tier-premium" if tier_lbl.casefold() == "premium" else ("tier-free" if tier_lbl else "tier-unk")
    tier_pill = f'<span class="tier-pill {tier_cls}">{esc(tier_lbl)}</span>' if tier_lbl else ""
    tier_sub = f"{esc(tier_lbl)} subscription" if tier_lbl else "Connected Spotify"

    replace_mode = "replace_active" if side == "active" else "replace_next"
    head = (f'<div class="canvas-head"><div class="acct-top">{collapse_btn}{avatar_html(acct[2] if len(acct)>2 else "", email_lbl, f"{badge} · {email_lbl}")}'
            f'<div class="acct-id"><span class="role-tag">{badge} {tier_pill}</span><strong data-tip="{esc(email_lbl)} ({esc(tier_lbl or "Spotify")})">{esc(email_lbl)}</strong>'
            f'<small>{tier_sub}</small></div></div>'
            f'<div class="head-actions">'
            + f("authorize", "⇄ Change", f'<input type="hidden" name="mode" value="{replace_mode}">', kind="pill-btn sub change-acct-btn", attrs=f'class="inline-form" data-tip="Switch {role} Spotify account"')
            + f'<button type="button" class="pill-btn toggle-create" data-side="{side}" data-tip="Create playlist">+</button>'
            + f(sync_act, "↻ Sync", kind="pill-btn sub js-async-form", attrs='data-tip="Refresh playlists, covers, and songs"') + '</div></div>')

    create_box = (f'<div class="create-box" data-create-box="{side}" hidden>'
                  + f("create_playlist", "Create",
                      f'<input type="hidden" name="side" value="{side}"><input name="name" maxlength="100" required placeholder="New playlist name">',
                      kind="pill-btn", attrs='class="js-async-form"') + '</div>')

    lib_head = (f'<div class="lib-bar"><span class="chip-active">Playlists</span>'
                f'<input type="search" class="canvas-search" data-side="{side}" placeholder="Search in Your Library…"></div>')

    playable = _can_play(acct)
    liked_dur = _fmt_total_dur(liked)
    liked_cls = "pl-row is-selected drop-slot" if side == "active" else "pl-row drop-slot"
    liked_group = (f'<div class="pl-group{" is-open" if side == "active" else ""}" data-group="__liked__" data-side="{side}">'
                   f'<div class="{liked_cls}" data-toggle="__liked__" data-open-center="1" data-side="{side}" '
                   f'data-title="Liked Songs" data-owner="{esc(acct[0])}" data-count="{likes_total}" data-dur="{esc(liked_dur)}" data-owned="0" data-cover="" '
                   f'data-drop-side="{side}" data-drop-target="__liked__" data-search="liked songs" data-tip="Liked Songs · {likes_total} songs">'
                   f'<button type="button" class="chev" data-tip="Expand or minimize songs" aria-expanded="{"true" if side == "active" else "false"}">{"▾" if side == "active" else "▸"}</button>'
                   f'<span class="heart-tile" aria-hidden="true">{HEART_SVG}</span>'
                   f'<div class="pl-meta"><strong>Liked Songs</strong><small>{pin_svg} Playlist · {likes_total} songs</small></div></div>'
                   f'<div class="inline-songs"><div class="inline-inner">{render_table(liked, "__liked__", side, has_other, playable=playable)}</div></div></div>')

    pl_groups = []
    genre_pl_groups = []
    for p in playlists:
        pid = esc(p.get("id", ""))
        raw_name = p.get("name", "Playlist")
        pname = esc(raw_name)
        is_genre_pl = raw_name.startswith(("Generes · ", "Liked · "))
        display_name = esc(raw_name.split(" · ", 1)[1]) if is_genre_pl and " · " in raw_name else pname
        powner = esc(p.get("owner_name") or ("You" if p.get("owned") else "Spotify"))
        pcount = p.get("count") if p.get("count") is not None else len(p.get("tracks") or [])
        pdur = _fmt_total_dur(p.get("tracks") or [])
        pcover = esc(p.get("cover", ""))
        is_transferred = bool(
            (p.get("id") and p.get("id") in (transferred_ids or ()))
            or (raw_name.strip().casefold() in (transferred_names or ()))
        )
        dup_cnt = int(p.get("dup_count") or 0)
        diff_names = p.get("diff_user_names") or []
        prob_badges = []
        if dup_cnt:
            prob_badges.append(f'<span class="pl-prob-pill is-dup" data-tip="{dup_cnt} exact duplicate song(s) found">⚠ {dup_cnt} dup</span>')
        if diff_names:
            prob_badges.append(f'<span class="pl-prob-pill is-diff" data-tip="Exact duplicate added by: {esc(", ".join(diff_names))}">⚠ Diff users</span>')
        if p.get("owned") and pcount == 0:
            prob_badges.append('<span class="pl-prob-pill is-empty" data-tip="Empty playlist">Empty</span>')
        prob_html = "".join(prob_badges)
        sub_label = f"Genre · {pcount} songs" if is_genre_pl else f"Playlist · {powner} · {pcount} songs"
        move_tip = "Click to check & sync missing songs" if is_transferred else "Transfer playlist to opposite account"
        move_btn = (f'<button type="button" class="mini-move" data-move-kind="playlist" data-move-id="{pid}" '
                    f'data-move-side="{side}" data-transferred="{"1" if is_transferred else "0"}" data-tip="{move_tip}">{arrow}</button>' if has_other else "")
        drop_attr = f' data-drop-side="{side}" data-drop-target="{pid}"'
        tracks_html = render_table(p.get("tracks") or [], pid, side, has_other, owned_pl=bool(p.get("owned")), playable=playable)
        item_html = (
            f'<div class="pl-group{" is-genre-item" if is_genre_pl else ""}{" is-transferred" if is_transferred else ""}{" has-problem" if prob_badges else ""}" data-group="{pid}" data-side="{side}" data-transferred="{"1" if is_transferred else "0"}">'
            f'<div class="pl-row drop-slot" draggable="true" data-kind="playlist" data-id="{pid}" data-uri="{esc(p.get("uri", ""))}" data-side="{side}" '
            f'data-toggle="{pid}" data-open-center="1" data-title="{pname}" data-owner="{powner}" data-count="{pcount}" data-dur="{esc(pdur)}" data-owned="{"1" if p.get("owned") else "0"}" data-cover="{pcover}" data-dup-count="{dup_cnt}" data-diff-users="{esc(", ".join(diff_names))}" data-transferred="{"1" if is_transferred else "0"}" '
            f'{drop_attr} data-search="{esc(raw_name.lower())}" data-tip="{display_name} · {pcount} songs">'
            f'<button type="button" class="chev" data-tip="Expand or minimize songs" aria-expanded="false">▸</button>'
            f'{cover_html(p.get("cover"), "pl-thumb")}'
            f'<div class="pl-meta"><strong>{display_name}</strong><small>{sub_label}</small>{f"<div class=\"pl-prob-row\">{prob_html}</div>" if prob_html else ""}</div>'
            f'{move_btn}</div>'
            f'<div class="inline-songs"><div class="inline-inner">{tracks_html}</div></div></div>'
        )
        if is_genre_pl:
            genre_pl_groups.append(item_html)
        else:
            pl_groups.append(item_html)

    has_library_mix = any((p.get("name") or "").strip().casefold() == "library mix" for p in playlists)
    mix_ask_html = ""
    if not has_library_mix:
        mix_ask_html = (
            f'<div class="pl-group generes-ask mix-ask" data-group="__library_mix_ask__" data-side="{side}">'
            f'<div class="ask-head"><span class="mix-tile" aria-hidden="true">♫</span>'
            f'<div class="pl-meta"><strong>Create Library mix?</strong>'
            f'<small>No Library mix found in {badge}. Combine all songs into one private playlist?</small></div></div>'
            + form(csrf, "merge", "✓ Create Library mix",
                   '<input type="hidden" name="revision" value="' + rev + '">'
                   f'<input type="hidden" name="side" value="{side}"><input type="hidden" name="ask_create" value="1">'
                   '<label class="chk"><input type="checkbox" name="allow_library_mix" value="1" required> Allow creating <b>Library mix</b> combining all songs</label>',
                   kind="pill-btn", attrs='class="ask-form js-async-form" data-tip="Combine all your Liked Songs and playlists into one private Library mix playlist"')
            + '</div>'
        )

    if genre_pl_groups or allow_g:
        folder_create = form(
            csrf,
            "create_playlist",
            "+ Add",
            '<input type="hidden" name="revision" value="' + rev + '">'
            f'<input type="hidden" name="side" value="{side}"><input type="hidden" name="in_generes" value="1">'
            '<input name="name" maxlength="80" required placeholder="Add genre (e.g. Phonk)…">',
            kind="pill-btn",
            attrs='class="folder-create" data-tip="Create missing genre playlist inside Generes folder"',
        )
        folder_body = (
            "".join(genre_pl_groups)
            if genre_pl_groups
            else '<div class="folder-empty">No genre playlists yet — add one below or run Auto-Categorize.</div>'
        )
        folder_open = False
        folder_html = (
            f'<div class="pl-group folder-group{" is-open" if folder_open else ""}" data-group="__generes__" data-side="{side}">'
            f'<div class="pl-row" data-toggle="__generes__" data-side="{side}" data-search="generes folder" data-tip="Generes folder · {len(genre_pl_groups)} playlists">'
            f'<button type="button" class="chev" data-tip="Expand or minimize Generes folder" aria-expanded="{"true" if folder_open else "false"}">{"▾" if folder_open else "▸"}</button>'
            f'<span class="folder-tile" aria-hidden="true">{folder_svg}</span>'
            f'<div class="pl-meta"><strong>Generes</strong><small>Folder · {len(genre_pl_groups)} genre playlists</small></div></div>'
            f'<div class="inline-songs"><div class="inline-inner folder-inner">{folder_body}{folder_create}</div></div></div>'
        )
    else:
        en_action = "enable" if side == "active" else "enable_target"
        folder_html = (
            f'<div class="pl-group generes-ask" data-group="__generes_ask__" data-side="{side}">'
            f'<div class="ask-head"><span class="folder-tile" aria-hidden="true">{folder_svg}</span>'
            f'<div class="pl-meta"><strong>Create Generes folder?</strong>'
            f'<small>No Generes folder found in {badge}. Allow Mixport to organize genres?</small></div></div>'
            + form(csrf, en_action, "✓ Allow & create Generes",
                   '<input type="hidden" name="revision" value="' + rev + '">'
                   '<input type="hidden" name="smart" value="1"><input type="hidden" name="include_playlists" value="1">'
                   '<label class="chk"><input type="checkbox" name="allow_generes" value="1" required> Allow creating Generes playlists</label>',
                   kind="pill-btn", attrs='class="ask-form" data-tip="Ask permission before creating Generes folder playlists"')
            + '</div>'
        )

    drop_space = (
        f'<div class="canvas-dropzone drop-slot" data-drop-side="{side}" data-drop-target="__new_playlist__" '
        f'data-tip="Drop playlists or songs here to transfer to {badge}">'
        f'<span class="dz-ico">＋</span><span>Drop playlist or songs here ({badge})</span></div>'
    )
    return (f'<div class="canvas drop-canvas pane-{side}" data-canvas="{side}" data-drop-side="{side}" data-drop-target="__liked__">'
            f'{head}<div class="pane-body">{create_box}{lib_head}<div class="pl-list">{liked_group}{folder_html}{mix_ask_html}{"".join(pl_groups)}</div>{drop_space}</div></div>')


def render_center_stage(v, csrf, has_both):
    active = v.get("active")
    if not active:
        return ('<div id="center-stage" class="canvas center-stage is-empty">'
                f'<div class="center-hero"><span class="heart-tile big-cover" aria-hidden="true">{HEART_SVG}</span>'
                '<div><span class="role-tag">Spotify Library Workspace</span><h2>Connect your Spotify account</h2>'
                '<p class="note">Sign in with Account 1 on the left to inspect playlists, browse songs, and transfer with Account 2.</p></div></div></div>')
    preview = v.get("preview") or {}
    liked = preview.get("liked") or preview.get("tracks") or []
    likes_total = preview.get("likes_total") if preview.get("likes_total") is not None else len(liked)
    dur_str = _fmt_total_dur(liked)
    meta = f"{active[0]} · {likes_total} songs" + (f", {dur_str}" if dur_str else "")
    owned_pls = [p for p in (preview.get("playlists") or []) if p.get("owned")]
    pl_opts = "".join(f'<option value="{esc(p["id"])}">{esc(p["name"])}</option>' for p in owned_pls)

    playable_any = _any_playable(v)
    playable_active = _can_play(active)
    play_pl_btn = ('<button type="button" id="cs-play-pl" class="play-btn" data-play-side="active" data-play-context="" '
                   'data-tip="Play selected playlist on active Spotify device (Premium)">▶</button>' if playable_any else "")
    sd_play_btns = (
        '<button type="button" id="sd-play" class="play-btn" data-tip="Play song on active Spotify device (Premium)">▶</button>'
        f'<button type="button" id="sd-queue" class="pill-btn sub" data-tip="Add song to Spotify queue">{QUEUE_SVG} Add to queue</button>'
        if playable_any else ""
    )

    return (f'<div id="center-stage" class="canvas center-stage">'
            f'<div id="center-playlist-view">'
            f'<div class="center-hero">'
            f'<div id="cs-cover" class="cs-cover"><span class="heart-tile big-cover" aria-hidden="true">{HEART_SVG}</span></div>'
            f'<div class="cs-head-info"><span id="cs-kind" class="role-tag">Account 1 · Liked Songs</span>'
            f'<h2 id="cs-title">Liked Songs</h2>'
            f'<p id="cs-meta" class="note">{esc(meta)}</p></div></div>'
            f'<div class="cs-toolbar">'
            f'{play_pl_btn}'
            f'<form id="cs-sync-form" class="inline-form js-async-form" action="/sync" method="post"><input type="hidden" name="nonce" value="{csrf}"><input type="hidden" name="revision" value="{v["rev"]}"><button class="pill-btn sub" data-tip="Refresh playlist tracks and covers">↻ Sync</button></form>'
            f'<button type="button" id="cs-rename-btn" class="pill-btn sub" hidden data-tip="Rename selected playlist">✎ Name &amp; details</button>'
            f'<button type="button" id="cs-export-csv" class="pill-btn sub" data-tip="Download current song list as CSV">↓ CSV</button>'
            f'<select id="cs-sort" class="cs-sort" aria-label="Sort tracks" data-tip="Sort playlist tracks">'
            f'<option value="default">Sort: #</option><option value="title">Title A–Z</option>'
            f'<option value="artist">Artist A–Z</option><option value="short">Shortest</option><option value="long">Longest</option></select>'
            f'<div class="view-switch" role="group" aria-label="View mode">'
            f'<button type="button" class="pill-btn view-mode is-active" data-mode="list" data-tip="Show cover art and artists">List</button>'
            f'<button type="button" class="pill-btn sub view-mode" data-mode="compact" data-tip="Compact single-line view">Compact</button>'
            f'</div></div>'
            f'<div id="cs-rename-box" class="create-box" hidden>'
            f'<form class="js-async-form" action="/rename_playlist" method="post"><input type="hidden" name="nonce" value="{csrf}"><input type="hidden" name="revision" value="{v["rev"]}">'
            f'<input type="hidden" id="cs-rename-side" name="side" value="active"><input type="hidden" id="cs-rename-pid" name="pid" value="">'
            f'<input id="cs-rename-input" name="name" maxlength="100" required placeholder="Playlist name"><button class="pill-btn">Save name</button></form></div>'
            f'<div id="cs-dup-banner" class="dup-banner" hidden>'
            f'<span id="cs-dup-msg"></span>'
            f'<button type="button" id="cs-dedupe-all" class="pill-btn danger" data-tip="Remove all exact duplicate songs from this playlist">✕ Remove all duplicates</button></div>'
            f'<div id="cs-table-host">{render_table(liked, "__liked__", "active", has_both, playable=playable_active)}</div>'
            f'</div>'
            f'<div id="center-song-view" hidden>'
            f'<button type="button" id="cs-back-pl" class="pill-btn sub" data-tip="Return to playlist view">← Back to playlist</button>'
            f'<div class="center-hero song-hero">'
            f'<div id="sd-cover" class="cs-cover"></div>'
            f'<div class="cs-head-info"><span class="role-tag">Song</span>'
            f'<h2 id="sd-title"></h2>'
            f'<p id="sd-meta" class="note"></p></div></div>'
            f'<div class="cs-toolbar">'
            f'{sd_play_btns}'
            f'<a id="sd-open-spotify" href="https://open.spotify.com/" target="_blank" rel="noopener noreferrer" class="pill-btn sub nav-link-btn" data-tip="Open track directly in Spotify app or web">Open in Spotify ↗</a>'
            f'<button type="button" id="sd-move-liked" class="pill-btn" data-tip="Save song to opposite account Liked Songs">♥ Save to opposite Liked</button>'
            f'<div class="add-pl-wrap"><select id="sd-pl-select" aria-label="Select playlist"><option value="__liked__">Liked Songs</option>{pl_opts}</select>'
            f'<button type="button" id="sd-add-pl" class="pill-btn sub" data-tip="Add song to chosen playlist">+ Add to playlist</button></div>'
            f'<button type="button" id="sd-dedupe" class="pill-btn danger" hidden data-tip="Remove duplicate from playlist">✕ Remove duplicate</button>'
            f'<a href="/discover" class="pill-btn sub nav-link-btn" data-tip="Find similar songs">Find similar</a>'
            f'</div>'
            f'<div class="sd-artists"><h3>Artists</h3><div id="sd-artist-list" class="artist-grid"></div></div>'
            f'</div></div>')


def render_player_bar(v, csrf):
    if not v.get("active") or not _any_playable(v):
        return ""
    opts = []
    if _can_play(v.get("active")):
        opts.append('<option value="active">Account 1</option>')
    if _can_play(v.get("next")):
        opts.append('<option value="next">Account 2</option>')
    acct_switch = (
        '<select id="pl-account" class="pl-acct-sel" aria-label="Playback account" data-tip="Choose which connected Spotify account to control">'
        + "".join(opts) + '</select>'
        if len(opts) > 1 else f'<input type="hidden" id="pl-account" value="{"active" if _can_play(v.get("active")) else "next"}">'
    )
    return (
        f'<aside id="player-bar" class="player-bar" data-csrf="{csrf}" aria-label="Spotify Connect Playback">'
        '<div class="pb-left">'
        '<div id="pb-cover" class="pb-cover"><span class="tcover fallback" aria-hidden="true">' + NOTE_SVG + '</span></div>'
        '<div class="pb-track"><strong id="pb-title">Spotify Connect Player</strong>'
        '<small id="pb-artist">Press ▶ on a track or click ↻ Sync player</small>'
        '<div id="pb-note" class="pb-note" hidden></div></div>'
        '</div>'
        '<div class="pb-center">'
        '<div class="pb-controls">'
        '<button type="button" class="pb-btn pb-sm" data-cmd="shuffle" data-tip="Toggle shuffle">⇄</button>'
        '<button type="button" class="pb-btn pb-sm" data-cmd="previous" data-tip="Previous track">⏮</button>'
        '<button type="button" id="pb-toggle" class="pb-btn pb-main" data-cmd="resume" data-tip="Play or pause">▶</button>'
        '<button type="button" class="pb-btn pb-sm" data-cmd="next" data-tip="Next track">⏭</button>'
        '<button type="button" class="pb-btn pb-sm" data-cmd="repeat" data-tip="Cycle repeat mode">↻</button>'
        '</div>'
        '<div class="pb-prog"><span id="pb-cur">0:00</span><progress id="pb-fill" class="pb-progress" max="100" value="0">0%</progress><span id="pb-dur">0:00</span></div>'
        '</div>'
        '<div class="pb-right">'
        f'{acct_switch}'
        '<button type="button" id="pb-web-sdk" class="pb-btn pb-sdk-btn" data-tip="Stream directly in this browser tab (Spotify Premium)">🎧 Web Player</button>'
        '<select id="pb-device" class="pb-dev-sel" aria-label="Playback device" data-tip="Active Spotify Connect device"><option value="">Auto device</option></select>'
        '<input id="pb-vol" class="pb-vol" type="range" min="0" max="100" value="70" aria-label="Volume" data-tip="Spotify device volume">'
        '<button type="button" id="pb-refresh" class="pb-btn pb-sm" data-tip="Refresh now playing and devices">↻</button>'
        '<a id="pb-open" href="https://open.spotify.com/" target="_blank" rel="noopener noreferrer" class="pb-btn pb-sm nav-link-btn" data-tip="Open in Spotify app">↗</a>'
        '</div></aside>'
    )


def bg_queue_dock(hub, csrf="", show_bar=False):
    items = hub.queue_items or []
    latest = items[-1] if items else None
    st = (latest.get("status") if latest else "") or ""
    undo_btn = (
        f'<button type="button" class="pill-btn sub bg-undo-btn" data-job-id="{esc(latest["id"])}" '
        f'data-tip="{"Cancel queued action" if st == "queued" else "Undo this transfer"}">↶ Undo</button>'
        if (latest and (st == "queued" or latest.get("undoable"))) else ""
    )
    pct_txt = f'{latest.get("pct", 0)}%' if (latest and st == "running") else ("Queued" if st == "queued" else "")
    msg_txt = (latest.get("message") or latest.get("phase") or hub.status) if (latest and hub.busy) else (hub.status or "Ready")
    hidden_attr = "" if (hub.busy or show_bar) else " hidden"
    busy_flag = '<span id="busy" hidden></span>' if hub.busy else ""
    return (
        f'<div id="bg-queue-dock" class="bg-queue-dock" data-seq="{hub.completed_seq}" '
        f'data-busy="{"1" if hub.busy else "0"}" data-csrf="{csrf}"{hidden_attr}>'
        f'<span class="bg-dot"></span>'
        f'<span id="bg-status-txt" class="bg-status-txt" role="status">{esc(msg_txt)}</span>'
        f'<span id="bg-pct-pill" class="bg-q-pct">{esc(pct_txt)}</span>'
        f'<span id="bg-undo-slot">{undo_btn}</span>'
        f'<button type="button" id="bg-close-btn" class="bg-close-btn" aria-label="Dismiss">×</button>'
        f'</div>{busy_flag}'
    )


def render_audit_panel(v, csrf):
    audit_items = v.get("audit") or []
    def _render_audit_card(item):
        thumbs = item.get("thumbs") or []
        thumb_html = "".join(
            (f'<img class="audit-thumb" src="{esc(th["cover"])}" alt="" title="{esc(th.get("name",""))}">'
             if th.get("cover") else
             f'<span class="audit-thumb fallback" title="{esc(th.get("name",""))}">♪</span>')
            for th in thumbs[:3]
        ) or (cover_html(item.get("cover"), "audit-thumb"))
        tag = esc(item.get("tag") or item.get("severity") or "REVIEW")
        src_lbl = esc(item.get("src_label") or item.get("title") or "")
        dst_lbl = esc(item.get("dst_label") or "")
        badge_lbl = esc(item.get("badge") or "")
        arrow_html = f'<span class="audit-arrow">→</span><span class="audit-dst">{dst_lbl}</span>' if dst_lbl else ""
        badge_html = f'<span class="audit-prob">{badge_lbl}</span>' if badge_lbl else ""
        merge_pick = ""
        if item.get("kind") == "merge_playlists" and item.get("options"):
            opts = "".join(
                f'<option value="{esc(o["id"])}">{esc(o["name"])} ({o.get("count", 0)} songs)</option>'
                for o in item["options"]
            )
            merge_pick = (
                f'<div class="audit-merge-pick"><label>Final destination: '
                f'<select class="audit-merge-sel" name="merge_target:{esc(item["id"])}">{opts}</select></label></div>'
            )
        direct_rm = (
            f'<button type="button" class="pill-btn danger mini-dedupe-audit" data-dedupe-side="{esc(item.get("side","active"))}" '
            f'data-dedupe-pid="{esc(item.get("pid",""))}" data-dedupe-uri="__all__" data-tip="Remove exact duplicates added by different users">✕ Remove</button>'
            if item.get("kind") == "dedupe_all" else ""
        )
        hide_btn = (
            f'<button type="button" class="pill-btn sub mini-hide-audit" data-audit-id="{esc(item["id"])}" '
            f'data-tip="Hide this suggestion (kept in hidden on future scans)">Hide</button>'
        )
        return (
            f'<div class="audit-card audit-visual sev-{esc(item.get("severity", "cleanup"))}">'
            f'<label class="audit-visual-lbl">'
            f'<input class="audit-chk" type="checkbox" name="perm" value="{esc(item["id"])}" aria-label="{esc(item.get("title",""))}">'
            f'<div class="audit-thumbs">{thumb_html}</div>'
            f'<div class="audit-flow">'
            f'<div class="audit-top"><span class="audit-sev">{tag}</span>{badge_html}</div>'
            f'<div class="audit-route"><span class="audit-src">{src_lbl}</span>{arrow_html}</div>'
            f'{merge_pick}</div></label><div class="audit-card-btns">{direct_rm}{hide_btn}</div></div>'
        )

    audit_cards = "".join(_render_audit_card(item) for item in audit_items)
    hidden_items = v.get("hidden_audit") or []
    hidden_rows = "".join(
        f'<div class="audit-hidden-row"><span><strong>{esc(h.get("tag") or "HIDDEN")}</strong> · {esc(h.get("src_label") or h.get("title") or h.get("id",""))}</span>'
        f'<button type="button" class="pill-btn sub mini-unhide-audit" data-audit-id="{esc(h.get("id",""))}">Unhide</button></div>'
        for h in hidden_items
    )
    hidden_box = (
        f'<details class="audit-hidden-box"><summary>Hidden suggestions ({len(hidden_items)})</summary>'
        f'<div class="audit-hidden-list">{hidden_rows}</div>'
        '<button type="button" id="audit-restore-all" class="pill-btn sub">Restore all hidden</button></details>'
        if hidden_items else ""
    )
    audit_form = (
        f'<form id="audit-apply-form" class="js-async-form" action="/audit/apply" method="post">'
        f'<input type="hidden" name="nonce" value="{csrf}"><input type="hidden" name="revision" value="{v["rev"]}">'
        '<div class="audit-toolbar">'
        '<button type="button" id="audit-select-all" class="pill-btn sub">Select all</button>'
        f'<span class="note">{len(audit_items)} visual suggestion(s)</span></div>'
        f'<div class="audit-list">{audit_cards}</div>'
        '<div class="audit-actions">'
        '<button class="button" name="mode" value="selected" data-tip="Apply checked suggestions">Apply selected</button>'
        '<button class="button sub" name="mode" value="all" data-tip="Apply all suggestions">Apply all</button>'
        '<input type="hidden" name="confirm_all" value="1">'
        '</div></form>'
    ) if audit_items else '<p class="note">Click <b>✨ Scan library</b> to view visual folder, genre, duplicate, merge, and sync suggestions.</p>'
    scan_form = form(csrf, "audit", "✨ Scan library", '<input type="hidden" name="revision" value="' + v["rev"] + '">', kind="sub", attrs='class="js-async-form" data-tip="Scan Account 1 and Account 2 for visual suggestions"')
    return (
        '<details id="ai-audit-panel" class="acc-panel" open><summary><span class="sum-arrow">▾</span> Smart Library Advisor · Visual Suggestions</summary>'
        + scan_form + audit_form + hidden_box + '</details>'
    )


def dashboard_library(hub, nav, auto_guide=False):
    v = hub.view
    csrf = nav["csrf"]
    def f(action, label, extra="", kind="", attrs=""):
        return form(csrf, action, label, '<input type="hidden" name="revision" value="' + v["rev"] + '">' + extra, kind, attrs)

    active, dest = v["active"], v["next"]
    has_both = bool(active and dest)
    active_ids, opp_active, next_ids, opp_next = _canvas_transfer_sets(v)
    u_stats = sp.GATE.usage_stats() if sp.GATE else {"status": "ok", "calls_30s": 0, "prediction": "Low usage · >60m safe"}
    u_cls = " is-warn" if u_stats.get("status") != "ok" else ""
    api_pill = f'<span id="api-usage-pill" class="api-usage-pill{u_cls}" data-tip="Live Spotify API call pace and predicted rate-limit window">API: {u_stats.get("calls_30s", 0)}/30s · {esc(u_stats.get("prediction", ""))}</span>'
    html = '<section class="stage"><div class="stage-head"><h2>Your Library · Account 1 ↔ Account 2</h2>' + api_pill
    if has_both:
        html += '<small>Select a playlist or song to view it, or drag playlists and songs between Account 1 and Account 2.</small>'
    html += '</div><div id="spotify-shell" class="spotify-shell">'
    html += render_canvas("active", active, v.get("preview") or {}, csrf, v["rev"], has_both, allow_g=bool(v.get("allow_generes")), transferred_ids=active_ids, transferred_names=opp_active)
    html += render_center_stage(v, csrf, has_both)
    html += render_canvas("next", dest, v.get("next_preview") or {}, csrf, v["rev"], has_both, allow_g=bool(v.get("next_allow_generes")), transferred_ids=next_ids, transferred_names=opp_next)
    html += '</div>'
    html += bg_queue_dock(hub, csrf)

    if active:
        html += ('<form id="move-form" action="/move" method="post" hidden>'
                 f'<input type="hidden" name="nonce" value="{csrf}">'
                 f'<input type="hidden" name="revision" value="{v["rev"]}">'
                 '<input type="hidden" name="direction" value="forward">'
                 '<input type="hidden" name="kind" value="">'
                 '<input type="hidden" name="id" value="">'
                 '<input type="hidden" name="src_list" value="">'
                 '<input type="hidden" name="target" value=""></form>')
    if has_both:
        html += (
            '<div class="transfer-bar">'
            + f("transfer", "Transfer Account 1 → Account 2", '<input type="hidden" name="direction" value="forward">', attrs='id="transfer-form" class="js-async-form"')
            + f("transfer", "⇄ Reverse (Account 2 → Account 1)", '<input type="hidden" name="direction" value="reverse">', kind="sub", attrs='id="reverse-transfer-form" class="js-async-form" data-tip="Copy playlists and songs from Account 2 into Account 1 without duplicates"')
        )
        if v["backup"] and nav["role"] == "admin":
            html += f("recover", f"Use temporary snapshot (expires {v['backup']})", kind="sub")
        if v.get("incomplete") and nav["role"] == "admin":
            html += f("accept", "Finish without skipped items", '<label>Type ACCEPT to confirm<input name="decision" required pattern="ACCEPT"></label>', "danger")
        html += f("cancel", "Cancel Account 2", kind="sub") + '</div>'
    elif active:
        html += f("authorize", "Connect Account 2 (side-by-side)", kind="")
    if has_both:
        html += f("authorize", "Reconnect an account", kind="sub")
    if active:
        html += (
            '<div id="folder-drop-modal" class="folder-modal" hidden>'
            '<div class="folder-modal-card" role="dialog" aria-modal="true" aria-labelledby="fdm-title">'
            '<div class="fdm-head"><span class="audit-sev sev-genre">FOLDER</span><strong id="fdm-title">Create folder for dropped playlist?</strong></div>'
            '<div id="fdm-visual" class="fdm-visual"></div>'
            '<label class="fdm-lbl">Folder name<input id="fdm-name" maxlength="40" placeholder="e.g. Workout, Chill, Generes"></label>'
            '<div class="fdm-ai-row"><button type="button" id="fdm-ai-btn" class="pill-btn sub">✨ Use AI suggestion</button><span id="fdm-ai-hint" class="note"></span></div>'
            '<div class="fdm-actions">'
            '<button type="button" id="fdm-create-btn" class="button">Create Folder &amp; Copy</button>'
            '<button type="button" id="fdm-merge-btn" class="pill-btn sub">Just Transfer / Merge</button>'
            '<button type="button" id="fdm-cancel-btn" class="pill-btn sub">Cancel</button>'
            '</div></div></div>'
            '<div id="conflict-merge-modal" class="folder-modal" hidden>'
            '<div class="folder-modal-card" role="dialog" aria-modal="true" aria-labelledby="cfm-title">'
            '<div class="fdm-head"><span id="cfm-badge" class="audit-sev sev-dup">CONFLICT</span><strong id="cfm-title">Same playlist name found</strong></div>'
            '<p id="cfm-desc" class="note"></p>'
            '<div id="cfm-visual" class="fdm-visual"></div>'
            '<div class="fdm-actions">'
            '<button type="button" id="cfm-merge-btn" class="button">Merge new songs only</button>'
            '<button type="button" id="cfm-alt-btn" class="pill-btn sub" hidden>Save to Liked Songs instead</button>'
            '<button type="button" id="cfm-cancel-btn" class="pill-btn sub">Cancel</button>'
            '</div></div></div>'
        )
    html += '</section>'

    pool = v.get("pool") or []
    pool_checks = "".join(
        f'<div class="pool-row">'
        f'<label class="chk pool-chk"><input type="checkbox" name="sources" value="{esc(a["id"])}"> '
        f'{avatar_html(a.get("avatar",""), a.get("email") or a["label"])}<span>{esc(a.get("email") or a["label"])}</span>'
        f'<small>{esc(a.get("tier") or "Spotify")}</small></label>'
        f'<button type="button" class="pill-btn sub pool-remove" data-remove-id="{esc(a["id"])}" data-tip="Remove account from Multi-Account Sync">Remove</button>'
        '</div>'
        for a in pool
    ) or '<p class="note">Connect two or more Spotify accounts below to merge their songs and playlists into one chosen account.</p>'
    pool_opts = "".join(f'<option value="{esc(a["id"])}">{esc(a.get("email") or a["label"])}</option>' for a in pool)
    multi_form = (
        f'<form id="multi-sync-form" class="js-async-form" action="/multi_sync" method="post">'
        f'<input type="hidden" name="nonce" value="{csrf}"><input type="hidden" name="revision" value="{v["rev"]}">'
        '<div class="pool-list">'
        '<div class="pool-head"><strong>1. Select source accounts to sync songs from:</strong>'
        '<button type="button" id="pool-select-all" class="pill-btn sub">Select all</button></div>'
        + pool_checks +
        '</div>'
        + (f'<label class="pool-target-lbl">2. Choose destination account to receive all songs:<select name="target" required>{pool_opts}</select></label>'
           '<button class="button" data-tip="Copy all songs, albums, and playlists from checked accounts into chosen account (duplicates skipped)">Sync checked accounts → Selected account</button>'
           if len(pool) >= 2 else "")
        + '</form>'
        + f'<form id="pool-remove-form" action="/pool/remove" method="post" hidden><input type="hidden" name="nonce" value="{csrf}"><input type="hidden" name="revision" value="{v["rev"]}"><input type="hidden" name="id" value=""></form>'
    ) if pool else ""
    html += (
        '<details class="acc-panel" open><summary><span class="sum-arrow">▾</span> Multi-Account → Single-Account Sync</summary>'
        '<p class="note">Connect multiple Spotify accounts, choose which accounts to pull songs from, and pick the single destination account to receive everything without duplicates.</p>'
        + f("authorize", "+ Connect another Spotify account", '<input type="hidden" name="mode" value="pool">', kind="sub")
        + multi_form + '</details>'
    )
    if active:
        html += render_audit_panel(v, csrf)
        html += ('<form id="dedupe-form" action="/dedupe_playlist" method="post" hidden>'
                 f'<input type="hidden" name="nonce" value="{csrf}">'
                 f'<input type="hidden" name="revision" value="{v["rev"]}">'
                 '<input type="hidden" name="side" value="active">'
                 '<input type="hidden" name="pid" value="">'
                 '<input type="hidden" name="uri" value=""></form>')
    return page("Your library", html, nav=nav, active_path="/", player_bar=render_player_bar(v, csrf), auto_tour=bool(auto_guide or not v.get("tour_done")))


def dashboard_genres(hub, nav):
    v = hub.view
    csrf = nav["csrf"]
    def f(action, label, extra="", kind="", attrs=""):
        return form(csrf, action, label, '<input type="hidden" name="revision" value="' + v["rev"] + '"><input type="hidden" name="next" value="/genres">' + extra, kind, attrs)

    html = bg_queue_dock(hub, csrf, show_bar=bool(hub.busy or (hub.status and hub.status != "Ready")))
    if not v["active"]:
        html += '<section><h2>Connect Spotify first</h2><p>Connect your Spotify account on <a href="/">Library &amp; Transfer</a> before running auto-categorization.</p></section>'
        return page("Auto-Categorize", html, nav=nav, active_path="/genres")

    preview = v.get("preview") or {}
    liked = (preview.get("liked") or preview.get("tracks") or [])[:12]
    left_cards = "".join(
        f'<div class="live-song">{cover_html(t.get("cover"), "tcover")}'
        f'<div class="tmeta"><strong>{esc(t.get("name",""))}</strong><small>{esc(t.get("artist",""))}</small></div></div>'
        for t in liked
    ) or '<p class="note">Click Categorize &amp; Sync to read your songs.</p>'

    summary = v.get("genre_summary") or v.get("next_genre_summary") or []
    feed = hub.live_feed or []
    feed_html = "".join(
        f'<div class="feed-item is-live-add">{cover_html(item.get("cover"), "tcover")}'
        f'<div class="tmeta"><strong>{esc(item.get("song",""))}</strong>'
        f'<small><span class="live-arrow">→</span> Added to <b>{esc(item.get("playlist",""))}</b></small></div>'
        f'<span class="genre-pill">{esc(item.get("genre",""))}</span></div>'
        for item in reversed(feed)
    ) or "".join(
        f'<div class="feed-item"><span class="pl-thumb fallback">♪</span>'
        f'<div class="tmeta"><strong>{esc(g.get("name",""))}</strong><small>{g.get("count",0)} songs</small></div>'
        f'<span class="genre-pill">{esc(g.get("genre",""))}</span></div>'
        for g in summary
    ) or '<p class="note">Start auto-categorization below to watch songs sort into single-word genre playlists live.</p>'

    bridge_cls = "bridge is-flowing" if hub.busy else "bridge is-ready"
    html += ('<section class="stage"><div class="stage-head"><h2>Live Genre Categorization</h2>'
             '<small>Songs are sorted into single-word genre playlists using Spotify catalog and public playlists.</small></div>'
             '<div class="dual-canvas">'
             f'<div class="canvas"><h3>Source Songs</h3><div class="live-list">{left_cards}</div></div>'
             f'<div class="{bridge_cls}" aria-hidden="true"><span></span><span></span><span></span></div>'
             f'<div class="canvas"><h3>Live Genre Playlists &amp; Feed</h3><div id="live-feed" class="live-list">{feed_html}</div></div>'
             '</div></section>')

    def cat_card(title, acct, auto, smart, allow_g, inc_pl, en_act, pause_act, sync_act):
        if not acct:
            return f'<div class="canvas acct-empty"><h3>{title}</h3><p class="note">Not connected yet. Connect on <a href="/">Library &amp; Transfer</a>.</p></div>'
        chk_g = "checked" if allow_g else ""
        chk_s = "checked" if smart else ""
        chk_p = "checked" if inc_pl else ""
        return (f'<details class="canvas acc-panel" open><summary><span class="sum-arrow">▾</span> {title} · {esc(acct[0])}</summary>'
                f'<p class="note">Status: <b>{"Auto-categorizing hourly" if auto else "Manual"}</b>. Spotify Web API cannot create native desktop sidebar folders, so Mixport groups playlists in a <b>📁 Generes</b> folder inside Mixport and names them <code>Generes · &lt;Genre&gt;</code> on Spotify.</p>'
                + f(en_act, "Allow & start auto-categorize",
                    f'<label class="chk"><input type="checkbox" name="allow_generes" value="1" {chk_g} required> Allow creating the <b>"Generes"</b> folder group (<code>Generes · …</code>) before categorizing</label>'
                    f'<label class="chk"><input type="checkbox" name="smart" value="1" {chk_s}> Smart single-word genre matcher (includes public playlists)</label>'
                    f'<label class="chk"><input type="checkbox" name="include_playlists" value="1" {chk_p}> Also categorize songs inside my existing playlists</label>',
                    attrs='class="js-async-form" data-tip="Requires your permission to create the Generes group before categorizing"')
                + f(sync_act, "Categorize & sync now", '<input type="hidden" name="rules" value="__cat__">', kind="sub", attrs='class="js-async-form"')
                + (f(pause_act, "Pause auto-categorize", kind="sub") if auto else "")
                + '</details>')

    html += '<section><h2>Account Categorization Controls</h2><div class="dual-genres">'
    html += cat_card("Account 1", v["active"], v["auto"], v.get("smart", True), v.get("allow_generes", False), v.get("include_playlists", False), "enable", "pause", "sync")
    html += cat_card("Account 2", v["next"], v.get("next_auto", False), v.get("next_smart", True), v.get("next_allow_generes", False), v.get("next_include_playlists", False), "enable_target", "pause_target", "sync_target")
    html += '</div></section>'
    return page("Auto-Categorize", html, nav=nav, active_path="/genres", player_bar=render_player_bar(v, csrf))


def dashboard_discover(hub, nav):
    v = hub.view
    csrf = nav["csrf"]
    def f(action, label, extra="", kind="", attrs=""):
        return form(csrf, action, label, '<input type="hidden" name="revision" value="' + v["rev"] + '"><input type="hidden" name="next" value="/discover">' + extra, kind, attrs)

    html = bg_queue_dock(hub, csrf, show_bar=bool(hub.busy or (hub.status and hub.status != "Ready")))
    if not v["active"]:
        html += '<section><h2>Connect Spotify first</h2><p>Connect your account on <a href="/">Library &amp; Transfer</a> to discover similar songs and insights.</p></section>'
        return page("Discover & Tools", html, nav=nav, active_path="/discover")

    dst_label = "New (Destination)" if v["next"] else "Current"
    dst_prev = v.get("next_preview") if v["next"] else v.get("preview")
    owned_pls = [p for p in ((dst_prev or {}).get("playlists") or []) if p.get("owned")]
    pl_options = '<option value="__liked__">Liked Songs</option>' + "".join(
        f'<option value="{esc(p["id"])}">{esc(p["name"])}</option>' for p in owned_pls
    )
    playable = _any_playable(v)
    s_res = v.get("search_results") or []
    s_q = v.get("search_query") or ""
    s_rows = []
    for r in s_res:
        r_uri = esc(r.get("uri", ""))
        play_b = f'<button type="button" class="mini-play" data-play-uri="{r_uri}" data-play-side="active" data-tip="Play song (Premium)">▶</button>' if playable else ""
        q_b = f'<button type="button" class="mini-queue" aria-label="Add to queue" data-queue-uri="{r_uri}" data-play-side="active" data-tip="Add song to Spotify queue">{QUEUE_SVG}</button>' if playable else ""
        add_b = f("discover/add_rec", "+ Add", '<input type="hidden" name="uri" value="' + r_uri + '">', kind="pill-btn", attrs='data-tip="Save track to destination account"')
        s_rows.append(
            f'<tr><td><div class="tcell">{cover_html(r.get("cover"), "tcover")}'
            f'<div class="tmeta"><strong>{esc(r.get("name",""))}</strong><small>{esc(r.get("artists",""))}</small></div></div></td>'
            f'<td class="col-album"><span class="cell-clip">{esc(r.get("album",""))}</span></td>'
            f'<td class="col-dur">{esc(r.get("duration",""))}</td>'
            f'<td class="col-act"><div class="act-wrap">{play_b}{q_b}{add_b}</div></td></tr>'
        )
    html += ('<details class="acc-panel" open><summary><span class="sum-arrow">▾</span> Search Spotify Catalog</summary>'
             '<p class="note">Search Spotify tracks directly (official Search API, up to 10 results), play or queue them, or add them to your destination library.</p>'
             + f("discover/search", "Search catalog",
                 f'<label>Song or artist<input name="q" maxlength="80" required value="{esc(s_q)}" placeholder="Search songs or artists…"></label>',
                 attrs='data-tip="Search Spotify tracks cleanly within Personal API limits"'))
    if s_rows:
        html += ('<div class="table-wrap"><table class="sp-table">'
                 '<colgroup><col class="w-title"><col class="w-album"><col class="w-dur"><col class="w-act"></colgroup>'
                 '<thead><tr><th>Song</th><th class="col-album">Album</th><th class="col-dur">⏱</th><th class="col-act"></th></tr></thead>'
                 f'<tbody>{"".join(s_rows)}</tbody></table></div>')
    html += '</details>'

    recs = v.get("recommendations") or []
    rec_cards = []
    for r in recs:
        r_uri = esc(r.get("uri", ""))
        play_b = f'<button type="button" class="mini-play" data-play-uri="{r_uri}" data-play-side="active" data-tip="Play song (Premium)">▶</button>' if playable else ""
        q_b = f'<button type="button" class="mini-queue" aria-label="Add to queue" data-queue-uri="{r_uri}" data-play-side="active" data-tip="Add song to Spotify queue">{QUEUE_SVG}</button>' if playable else ""
        add_btn = f("discover/add_rec", "+ Add", '<input type="hidden" name="uri" value="' + r_uri + '">', kind="pill-btn", attrs='data-tip="Add song to destination account"')
        rec_cards.append(
            f'<div class="rec-card">'
            f'<div class="rec-art">{cover_html(r.get("cover"), "rec-cover")}</div>'
            f'<div class="rec-info"><strong>{esc(r.get("name",""))}</strong>'
            f'<small>{esc(r.get("artists",""))}</small>'
            f'<div class="rec-meta-row"><span class="genre-pill">{esc(r.get("reason","") or "Match")}</span>'
            f'<span class="rec-dur">{esc(r.get("duration",""))}</span></div></div>'
            f'<div class="rec-acts">{play_b}{q_b}{add_btn}</div></div>'
        )
    html += (f'<details class="acc-panel" open><summary><span class="sum-arrow">▾</span> Similar Song Recommendations for {dst_label} Account</summary>'
             '<p class="note">Visual song picks matching your top artists and genres that are not yet saved on your destination account.</p>'
             + f("discover/recommend", "✨ Find similar songs", attrs='data-tip="Search Spotify catalog for fresh tracks similar to your library"'))
    if recs:
        html += (f'<div class="rec-grid">{"".join(rec_cards)}</div>'
                 + f("discover/add_rec", f"Add all {len(recs)} songs to {dst_label}",
                     f'<input type="hidden" name="uri" value="__all__"><label>Add to destination:<select name="target">{pl_options}</select></label>'))
    html += '</details>'

    ins = v.get("insights") or {}
    html += ('<details class="acc-panel" open><summary><span class="sum-arrow">▾</span> Listening Insights (Top Artists, Top Songs &amp; Recently Played)</summary>'
             + f("discover/insights", "Load Spotify insights", kind="sub", attrs='data-tip="Fetch your Top Tracks, Top Artists, Recently Played, and Now Playing"'))
    if ins.get("needs_reauth"):
        html += '<p class="note">Reconnect your Spotify account once on <a href="/">Library &amp; Transfer</a> to grant Top Tracks &amp; Recently Played access.</p>'
    if ins.get("now_playing"):
        np = ins["now_playing"]
        html += f'<div class="feed-item">{cover_html(np.get("cover"), "tcover")}<div class="tmeta"><strong>Now Playing · {esc(np.get("name",""))}</strong><small>{esc(np.get("artists",""))}</small></div></div>'
    if ins.get("top_artists"):
        acards = "".join(f'<div class="artist-pill">{cover_html(a.get("cover"), "tcover")}<span>{esc(a.get("name",""))}</span></div>' for a in ins["top_artists"])
        html += f'<div class="artist-grid">{acards}</div>'
    if ins.get("top_tracks"):
        html += '<h3>Top Tracks</h3>' + render_table(ins["top_tracks"], "top", "active", bool(v["next"]), playable=playable)
    if ins.get("recent"):
        html += '<h3>Recently Played</h3>' + render_table(ins["recent"], "recent", "active", bool(v["next"]), playable=playable)
    html += '</details>'

    has_both = bool(v.get("active") and v.get("next"))
    if has_both:
        u1_liked = (v.get("preview") or {}).get("liked") or []
        u2_liked = (v.get("next_preview") or {}).get("liked") or []
        u1_uris = {t.get("uri") for t in u1_liked if t.get("uri")}
        u2_uris = {t.get("uri") for t in u2_liked if t.get("uri")}
        shared_uris = u1_uris & u2_uris
        shared_n = len(shared_uris)
        union_n = max(len(u1_uris | u2_uris), 1)
        match_pct = int(round((shared_n * 100.0) / union_n))
        u1_art = {a.strip() for t in u1_liked for a in (t.get("artists") or "").split(",") if a.strip()}
        u2_art = {a.strip() for t in u2_liked for a in (t.get("artists") or "").split(",") if a.strip()}
        shared_art = sorted(u1_art & u2_art)[:4]
        art_txt = f' · Shared artists: {esc(", ".join(shared_art))}' if shared_art else ""
        duo_note = (
            f'<div class="duo-stats-row">'
            f'<span class="duo-match-pill">💘 {match_pct}% Music Match · ❤️ {shared_n} shared Liked Songs{art_txt}</span>'
            f'<button type="button" id="share-real-match" class="pill-btn sub" data-match="{match_pct}" data-shared="{shared_n}">📤 Share Match Score</button>'
            f'</div>'
        )
        quiz_pool = []
        for t in u1_liked[:4]:
            if t.get("name"):
                ans = "both" if t.get("uri") in shared_uris else "a1"
                quiz_pool.append({"song": t["name"], "artist": t.get("artists", ""), "ans": ans})
        for t in u2_liked[:4]:
            if t.get("name") and t.get("uri") not in shared_uris:
                quiz_pool.append({"song": t["name"], "artist": t.get("artists", ""), "ans": "a2"})
        quiz_attr = esc(json.dumps(quiz_pool[:3])) if quiz_pool else ""
        mood_bar = (
            '<div class="mood-chips" aria-label="Moment presets">'
            '<button type="button" class="pill-btn sub mood-pick-btn" data-mood-name="Date Night · Slow &amp; Cozy">🕯️ Date Night Slow</button>'
            '<button type="button" class="pill-btn sub mood-pick-btn" data-mood-name="Besties · Weekend Party">🎉 Weekend Party</button>'
            '<button type="button" class="pill-btn sub mood-pick-btn" data-mood-name="Late Night Drive · Us">🌙 Late Night Drive</button>'
            '<button type="button" class="pill-btn sub mood-pick-btn" data-mood-name="Throwback · Together">💔 Throwback Hours</button>'
            '</div>'
        )
        duo_form = mood_bar + f("duo_blend", "✨ Create Shared Blend",
                     '<label>Playlist name<input id="duo-blend-name" name="name" maxlength="80" value="Us · Couples Blend" placeholder="e.g. Us · Couples Blend, Besties Mix"></label>'
                     '<label>Blend style<select name="mode">'
                     '<option value="blend">Blend both libraries (shared + alternating favorites)</option>'
                     '<option value="shared">Only songs we both have in common</option></select></label>'
                     '<label>Save playlist to<select name="target_scope">'
                     '<option value="both">Both Account 1 &amp; Account 2</option>'
                     '<option value="active">Account 1 only</option>'
                     '<option value="next">Account 2 only</option></select></label>',
                     attrs='id="duo-blend-form" class="js-async-form" data-tip="Build a shared playlist for couples, best friends, or friends"')
        if quiz_pool:
            duo_form += (
                f'<div id="friends-quiz-box" class="friends-quiz-box" data-quiz="{quiz_attr}">'
                '<strong>🎶 Guess Who Liked It? (Your Real Libraries)</strong>'
                '<div id="fq-prompt" class="note"></div>'
                '<div class="fq-btns">'
                '<button type="button" class="pill-btn sub fq-ans" data-ans="a1">Account 1</button>'
                '<button type="button" class="pill-btn sub fq-ans" data-ans="a2">Account 2</button>'
                '<button type="button" class="pill-btn sub fq-ans" data-ans="both">Both of Us!</button>'
                '</div><div id="fq-status" class="note"></div></div>'
            )
    else:
        duo_note = '<p class="note">Connect your partner or best friend as <b>Account 2</b> on <a href="/">Library &amp; Transfer</a> to build a shared Blend playlist together.</p>'
        duo_form = ""
    html += ('<details class="acc-panel" open><summary><span class="sum-arrow">▾</span> 💑 Friends, Couples &amp; Best Friends · Shared Blend</summary>'
             '<p class="note">Combine favorites from Account 1 and Account 2 into a Couples Mix, Best Friends Mix, or Roadtrip Playlist—with duplicates skipped automatically.</p>'
             + duo_note + duo_form + '</details>')

    active_pls = (v.get("preview") or {}).get("playlists", [])
    has_active_mix = any((p.get("name") or "").strip().casefold() == "library mix" for p in active_pls)
    mix_btn_label = "Update Library mix" if has_active_mix else "✓ Create Library mix"
    mix_extra = (
        '<input type="hidden" name="side" value="active">'
        if has_active_mix else
        '<input type="hidden" name="side" value="active"><input type="hidden" name="ask_create" value="1">'
        '<label class="chk"><input type="checkbox" name="allow_library_mix" value="1" required> Allow creating <b>Library mix</b> combining all songs</label>'
    )
    html += ('<details class="acc-panel"><summary><span class="sum-arrow">▾</span> Merge Songs into Library Mix</summary>'
             '<p class="note">Combine Liked Songs and owned playlists into one private <b>Library mix</b> playlist (1–10,000 tracks, skips episodes).</p>'
             + f("merge", mix_btn_label, mix_extra, attrs='class="js-async-form" data-tip="Deduplicate all track IDs into one private Library mix playlist"') + '</details>')
    return page("Discover & Tools", html, nav=nav, active_path="/discover", player_bar=render_player_bar(v, csrf))


def dashboard_settings(hub, nav):
    v = hub.view
    csrf = nav["csrf"]
    def f(action, label, extra="", kind=""):
        return form(csrf, action, label, '<input type="hidden" name="revision" value="' + v["rev"] + '"><input type="hidden" name="next" value="/settings">' + extra, kind)

    html = bg_queue_dock(hub, csrf, show_bar=bool(hub.busy or (hub.status and hub.status != "Ready")))
    if nav["role"] != "admin":
        html += ('<section><h2>Admin Access Required</h2>'
                 f'<p>Signed in as <b>{esc(nav["email"])}</b> (standard user). Admin authentication is required for User Management, Developer API changes, Snapshots, and Data Erasure.</p>'
                 + form(csrf, "admin/unlock", "Unlock Admin session",
                        '<label>Admin dashboard password' + pw_input('name="admin_password" type="password" autocomplete="current-password" required') + '</label>')
                 + '</section>')
        return page("Settings & Admin", html, nav=nav, active_path="/settings", player_bar=render_player_bar(v, csrf))

    users_list = v.get("users") or []
    user_rows = "".join(
        f'<div class="user-row"><span>{esc(u)}</span>'
        + form(csrf, "admin/users/remove", "Remove",
               f'<input type="hidden" name="revision" value="{v["rev"]}"><input type="hidden" name="next" value="/settings"><input type="hidden" name="email" value="{esc(u)}">',
               kind="pill-btn danger")
        + '</div>'
        for u in users_list
    ) or '<p class="note">No user accounts added yet.</p>'

    u_stats = sp.GATE.usage_stats() if sp.GATE else {}
    hr = v.get("health_report") or {}
    checks = hr.get("checks") or [
        {"name": "Rate Limit & Pace Prediction", "status": "warn" if (sp.GATE and sp.GATE.until > time.time()) or u_stats.get("status") == "warn" else "ok",
         "detail": f"{u_stats.get('prediction', 'Ready')} ({u_stats.get('calls_30s', 0)} req/30s)"},
        {"name": "Developer App", "status": "ok", "detail": f"Client ID …{v['client'][-6:]} · Callback {sp.REDIRECT}"},
        {"name": "Provisioned Users & Accounts", "status": "ok", "detail": f"Users: {len(users_list)} · Multi-Account Pool: {len(v.get('pool') or [])}"},
    ]
    chk_html = "".join(
        f'<div class="health-row"><span class="h-badge is-{esc(c["status"])}">{esc(c["status"].upper())}</span>'
        f'<div><strong>{esc(c["name"])}</strong><small>{esc(c["detail"])}</small></div></div>'
        for c in checks
    )
    errs = v.get("errors") or []
    err_html = "".join(
        f'<div class="err-row"><span class="h-badge is-error">{esc(e.get("source","err"))}</span>'
        f'<div><strong>{esc(e.get("message",""))}</strong><small>{esc(e.get("time",""))}</small></div></div>'
        for e in errs
    ) or '<p class="note">No errors recorded since last restart.</p>'
    html += (
        '<section id="admin-health-panel"><h2>Admin · System Health, Spotify API &amp; Error Log</h2>'
        + (f'<small>Last live probe: {esc(hr["checked_at"])}</small>' if hr.get("checked_at") else '<small>Run live check to probe Spotify API latency, Premium tier, and storage status.</small>')
        + f'<div class="health-grid">{chk_html}</div>'
        + f("admin/health_check", "Run Live API & System Health Check")
        + (f("admin/reset_cooldown", "Reset rate-limit cooldown", kind="sub") if (sp.GATE and sp.GATE.until > time.time()) else "")
        + '<h3>Recent Errors &amp; API Diagnostics</h3>'
        + f'<div class="err-list">{err_html}</div>'
        + (f("admin/clear_errors", "Clear error log", kind="sub") if errs else "")
        + '</section>'
    )

    html += ('<section><h2>Admin · Login Email &amp; Password</h2>'
             '<p>Set an Admin email (and optional custom Admin password) so Admin signs in with Email + Password on the login screen. Current Admin email: <b>'
             + esc(v.get("admin_email") or "Not set yet") + '</b>.</p>'
             + f("admin/credentials", "Save Admin login",
                 '<label>Admin email<input name="admin_email" type="email" required value="' + esc(v.get("admin_email") or "") + '" placeholder="admin@example.com"></label>'
                 '<label>New Admin password (optional, min 8 chars)' + pw_input('name="new_password" type="password" minlength="8" autocomplete="new-password"') + '</label>'
                 '<label>Current Admin password (required)' + pw_input('name="current_password" type="password" autocomplete="current-password" required') + '</label>')
             + '</section>')

    reqs = v.get("access_requests") or []
    req_html = "".join(
        f'<div class="user-row req-row"><div class="req-info"><strong>{esc(r.get("full_name",""))}</strong> · <code>{esc(r.get("spotify_email",""))}</code>'
        f'<br><small>{esc(r.get("tier","Spotify"))} · {esc(r.get("accounts_count","1"))} · {esc(r.get("submitted_at",""))}'
        + (f' · Contact: {esc(r["contact_email"])}' if r.get("contact_email") else "")
        + f'</small><div class="note">{esc(r.get("use_case",""))}</div></div>'
        + '<div class="req-actions">'
        + form(csrf, "admin/users/add", "✓ Create Account",
               f'<input type="hidden" name="revision" value="{v["rev"]}"><input type="hidden" name="next" value="/settings">'
               f'<input type="hidden" name="req_id" value="{esc(r.get("id",""))}">'
               f'<input type="hidden" name="email" value="{esc(r.get("spotify_email",""))}">'
               + pw_input('name="user_password" type="password" minlength="8" autocomplete="new-password" required placeholder="Password (min 8 chars)"'),
               kind="pill-btn", attrs='class="req-approve-form"')
        + form(csrf, "admin/requests/dismiss", "Dismiss",
               f'<input type="hidden" name="revision" value="{v["rev"]}"><input type="hidden" name="next" value="/settings"><input type="hidden" name="id" value="{esc(r.get("id",""))}">',
               kind="pill-btn sub")
        + '</div></div>'
        for r in reqs
    ) or '<p class="note">No pending access requests yet.</p>'

    html += (f'<section id="admin-requests-panel"><h2>Pending Access Requests ({len(reqs)})</h2>'
             '<p class="note">Create an app user account directly from a request by entering a password, or dismiss it.</p>'
             f'<div class="user-list">{req_html}</div></section>')

    html += (f'<section id="admin-users-panel"><h2>Admin · Manage App Users ({len(users_list)} added)</h2>'
             '<p>Add or remove email and password credentials for people allowed to use Mixport. Passwords are stored salted &amp; hashed inside the encrypted vault.</p>'
             + f("admin/users/add", "Add user account",
                 '<label>User email<input name="email" type="email" required placeholder="user@example.com"></label>'
                 '<label>User password (min 8 chars)' + pw_input('name="user_password" type="password" minlength="8" autocomplete="new-password" required') + '</label>')
             + f'<div class="user-list">{user_rows}</div></section>')

    html += ('<section><h2>Change Spotify Developer API (Admin Only)</h2>'
             '<p>Current App ID ends in <b>…' + esc(v["client"][-6:]) + '</b>. Register this exact callback on your replacement Spotify app:</p>'
             f'<code>{esc(sp.REDIRECT)}</code>'
             + form(csrf, "authorize", "Authorize replacement developer app",
                    '<input type="hidden" name="revision" value="' + v["rev"] + '">'
                    '<label>Replacement Client ID (32 hex chars)<input name="client" pattern="[a-fA-F0-9]{32}" required></label>'
                    '<label>Admin dashboard password' + pw_input('name="admin_password" type="password" autocomplete="current-password" required') + '</label>'))
    if v["active"]:
        html += '<p class="note">Optional: prepare a 1-hour encrypted snapshot before switching apps.</p>' + f("snapshot", "Prepare temporary snapshot", kind="sub")
    html += '</section>'

    html += ('<section><h2>Disconnect &amp; Erase Data (Admin Only)</h2>'
             '<p>Remove all local/database Spotify connections, user accounts, rules, snapshots, and state.</p>'
             + f("erase", "Disconnect and erase", '<label>Type ERASE<input name="decision" required pattern="ERASE"></label>', "danger")
             + '</section>')
    return page("Settings & Admin", html, nav=nav, active_path="/settings", player_bar=render_player_bar(v, csrf))


def about_screens_html(logged_in=False):
    """Return Mixport's visual feature walkthrough and ditto UI screens."""
    folder_svg = (
        '<svg viewBox="0 0 20 20" width="18" height="18" aria-hidden="true">'
        '<path d="M2.5 5.2A1.7 1.7 0 0 1 4.2 3.5h3.7l1.7 1.8h6.2a1.7 1.7 0 0 1 1.7 1.7v7.8a1.7 1.7 0 0 1-1.7 1.7H4.2a1.7 1.7 0 0 1-1.7-1.7V5.2z" '
        'fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/></svg>'
    )
    how_to_use_btn = (
        '<div class="landing-cta"><a href="/?guide=1" class="button" id="about-how-to-use">🎯 How to use (Live Guide)</a></div>'
        if logged_in else ""
    )
    return f"""<section class="about-hero">
<h2>What is Mixport?</h2>
<p>Mixport is a private, installable Spotify library workspace built on the official Spotify Web API. Transfer saved songs, playlists, albums, and follows between <b>Account 1</b> and <b>Account 2</b>, drag playlists into folders, clean exact duplicate tracks, and stream in-browser.</p>
{how_to_use_btn}
<div class="about-steps">
  <div class="about-step"><span>1</span><strong>Sign in safely</strong><small>Admin sets up login email/password accounts; Spotify tokens stay encrypted.</small></div>
  <div class="about-step"><span>2</span><strong>Account 1 ↔ Account 2</strong><small>Connect both listeners with email &amp; subscription tier badges, plus Multi-Account Sync.</small></div>
  <div class="about-step"><span>3</span><strong>Queue &amp; Undo</strong><small>Drag-and-drop runs in the background with live green sweep progress &amp; instant Undo.</small></div>
  <div class="about-step"><span>4</span><strong>Play &amp; Clean</strong><small>Stream via Spotify Web Playback SDK (Premium) and remove exact duplicate songs.</small></div>
</div>
</section>

<section class="about-pair">
<div class="about-shot">
  <div class="shot-cap">Screen 1 · Account 1 ↔ Account 2, Green Progress Sweep &amp; Violet State</div>
  <div class="about-ui-grid">
    <div class="canvas about-mini-canvas">
      <div class="canvas-head">
        <div class="acct-top"><span class="avatar fallback">A</span>
          <div class="acct-id"><span class="role-tag">Account 1 <span class="tier-pill tier-premium">Premium</span></span><strong>user1@mail.com</strong></div>
        </div>
        <div class="head-actions"><span class="pill-btn sub change-acct-btn">⇄ Change</span><span class="pill-btn sub">↻ Sync</span></div>
      </div>
      <div class="pl-list about-mini-list">
        <div class="pl-group"><div class="pl-row is-selected"><span class="heart-tile">{HEART_SVG}</span><div class="pl-meta"><strong>Liked Songs</strong><small>Playlist · 42 songs</small></div></div></div>
        <div class="pl-group"><div class="pl-row"><span class="folder-tile">{folder_svg}</span><div class="pl-meta"><strong>Generes</strong><small>Folder · 3 playlists</small></div></div></div>
        <div class="pl-group is-transferring">
          <div class="pl-row"><span class="pl-thumb fallback">♪</span><div class="pl-meta"><strong>Gym Mix</strong><small>Playlist · 18 songs</small></div></div>
          <div class="pl-xfer-overlay"><div class="pl-xfer-fill about-fill-68"></div><div class="pl-xfer-hud"><span class="pl-xfer-txt">Transferring 68%</span><span class="pill-btn sub bg-undo-btn">↶ Undo</span></div></div>
        </div>
      </div>
      <div class="canvas-dropzone"><span class="dz-ico">＋</span><span>Drop playlist or songs here</span></div>
    </div>
    <div class="canvas about-mini-canvas">
      <div class="canvas-head">
        <div class="acct-top"><span class="avatar fallback">B</span>
          <div class="acct-id"><span class="role-tag">Account 2 <span class="tier-pill tier-free">Free</span></span><strong>user2@mail.com</strong></div>
        </div>
        <div class="head-actions"><span class="pill-btn sub change-acct-btn">⇄ Change</span></div>
      </div>
      <div class="pl-list about-mini-list">
        <div class="pl-group"><div class="pl-row"><span class="heart-tile">{HEART_SVG}</span><div class="pl-meta"><strong>Liked Songs</strong><small>Playlist · 5 songs</small></div></div></div>
        <div class="pl-group is-transferred"><div class="pl-row"><span class="pl-thumb fallback">♪</span><div class="pl-meta"><strong>Late Night</strong><small>Playlist · 12 songs</small></div></div></div>
      </div>
      <div class="canvas-dropzone is-over"><span class="dz-ico">＋</span><span>Drop target ready ✓</span></div>
    </div>
  </div>
</div>

<div class="about-shot">
  <div class="shot-cap">Screen 2 · Center View, Queue Icon &amp; Playlist-Drop Folder Prompt</div>
  <div class="about-ui-stack">
    <div class="canvas center-stage about-mini-center">
      <div class="center-hero about-mini-hero">
        <div class="cs-cover about-mini-cover"><span class="heart-tile big-cover">{HEART_SVG}</span></div>
        <div class="cs-head-info"><span class="role-tag">Account 1 · Liked Songs</span><h2>Liked Songs</h2><p class="note">user1@mail.com · 42 songs</p></div>
      </div>
      <table class="sp-table"><tbody>
        <tr class="track-row"><td class="col-num">1</td><td class="col-title"><div class="tcell"><span class="tcover fallback">{NOTE_SVG}</span><div class="tmeta"><strong>Tauba Tauba</strong><small>Karan Aujla</small></div></div></td><td class="col-dur">3:27</td><td class="col-act"><div class="act-wrap"><span class="mini-play">▶</span><span class="mini-queue">{QUEUE_SVG}</span><span class="mini-move">→</span></div></td></tr>
      </tbody></table>
    </div>
    <div class="folder-modal-card about-mini-modal">
      <div class="fdm-head"><span class="audit-sev sev-genre">FOLDER</span><strong>Create folder for dropped playlist?</strong></div>
      <div class="fdm-visual"><span><b>Gym Mix</b></span><span class="audit-arrow">→</span><span><b>Workout</b></span></div>
      <div class="fdm-actions"><span class="button">Create Folder &amp; Copy</span><span class="pill-btn sub">Just Transfer / Merge</span></div>
    </div>
  </div>
</div>
</section>

<section class="about-pair">
<div class="about-shot">
  <div class="shot-cap">Screen 3 · Generes Folder &amp; Live Categorization Feed</div>
  <div class="about-ui-stack">
    <div class="pl-group folder-group is-open">
      <div class="pl-row"><span class="chev">▾</span><span class="folder-tile">{folder_svg}</span><div class="pl-meta"><strong>Generes</strong><small>Folder · 3 genre playlists</small></div></div>
      <div class="inline-songs"><div class="inline-inner folder-inner">
        <div class="pl-group is-genre-item"><div class="pl-row"><span class="pl-thumb fallback">♪</span><div class="pl-meta"><strong>Bollywood</strong><small>Genre · 14 songs</small></div></div></div>
        <div class="pl-group is-genre-item"><div class="pl-row"><span class="pl-thumb fallback">♪</span><div class="pl-meta"><strong>Punjabi</strong><small>Genre · 9 songs</small></div></div></div>
      </div></div>
    </div>
    <div class="feed-item"><span class="tcover fallback">♪</span><div class="tmeta"><strong>Morni</strong><small>Added to <b>Generes · Bollywood</b></small></div><span class="genre-pill">Bollywood</span></div>
  </div>
</div>

<div class="about-shot">
  <div class="shot-cap">Screen 4 · Canvas Duplicate Warnings, Visual Advisor &amp; Web Player</div>
  <div class="about-ui-stack">
    <div class="pl-group has-problem"><div class="pl-row"><span class="pl-thumb fallback">♪</span><div class="pl-meta"><strong>Shared Mix</strong><small>Playlist · 24 songs</small><div class="pl-prob-row"><span class="pl-prob-pill is-dup">⚠ 2 dup</span><span class="pl-prob-pill is-diff">⚠ Diff users</span></div></div></div></div>
    <div class="audit-card audit-visual sev-issue">
      <input class="audit-chk" type="checkbox" checked disabled aria-label="Example">
      <div class="audit-thumbs"><span class="audit-thumb fallback">♪</span><span class="audit-thumb fallback">♪</span></div>
      <div class="audit-flow"><div class="audit-top"><span class="audit-sev">DUPLICATE</span><span class="audit-prob">⚠ Diff users</span></div><div class="audit-route"><span class="audit-src">Shared Mix</span><span class="audit-arrow">→</span><span class="audit-dst">Keep 1 copy (-2)</span></div></div>
    </div>
    <div class="player-bar about-mini-player">
      <div class="pb-left"><div class="pb-cover"><span class="tcover fallback">{NOTE_SVG}</span></div><div class="pb-track"><strong>Morni</strong><small>Badshah</small></div></div>
      <div class="pb-center"><div class="pb-controls"><span class="pb-btn pb-sm">⏮</span><span class="pb-btn pb-main">⏸</span><span class="pb-btn pb-sm">⏭</span></div></div>
      <div class="pb-right"><span class="pb-btn pb-sdk-btn is-on">🎧 Browser Ready</span></div>
    </div>
  </div>
</div>
</section>

<section>
<h2>Spotify Personal API Transparency</h2>
<ul>
  <li><strong>Included &amp; Verified:</strong> OAuth PKCE login, Account 1 ↔ Account 2 transfer &amp; reverse transfer, Catalog Search (up to 10 results), Top Tracks/Artists, Recently Played, Multi-Account consolidation, Spotify Web Playback SDK (Premium), and Connect playback controls.</li>
  <li><strong>Personal Tier Guardrails:</strong> Spotify restricts third-party AI model training, deprecated Recommendations/Audio Features endpoints, and desktop client folder creation APIs—so Mixport runs genre classification locally and groups genre playlists in a <code>Generes</code> folder view cleanly.</li>
</ul>
<p><a class="button" href="/">Open Dashboard</a></p>
</section>"""


def dashboard_about(nav=None):
    """Render actual ditto Mixport UI example screens side-by-side."""
    return page("Get to Know Mixport", about_screens_html(logged_in=bool(nav)), nav=nav, active_path="/about")


def build(client, origin, password, secret, directory, store=None, admin_email=""):
    admin_email = (admin_email or "").strip().casefold()
    if store is None:
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    sp.REDIRECT = origin + "/callback"
    sp.GATE = sp.Gate(directory / "cooldown.json", store=store)
    root_hub = Hub(client, secret, directory, store=store)
    hub = root_hub
    user_hubs, user_workers = {}, {}
    sessions, attempts, pending, confirms = {}, [], {}, {}
    worker_ref = {"worker": None}

    def _user_vault_name(email):
        return f"user_{hashlib.sha256(email.encode()).hexdigest()[:16]}.enc"

    def get_workspace(role, user_email):
        if role != "user" or not user_email:
            return root_hub
        uhub = user_hubs.get(user_email)
        if uhub is None:
            cur_client = root_hub.data.get("client") or client
            uhub = Hub(cur_client, secret, directory, store=store, vault_name=_user_vault_name(user_email))
            uhub.open = root_hub.open
            user_hubs[user_email] = uhub
            uw = Thread(target=uhub.run, daemon=True)
            uw.start()
            user_workers[user_email] = uw
        else:
            cur_client = root_hub.data.get("client") or client
            if uhub.data.get("client") != cur_client:
                uhub.data["client"] = cur_client
                uhub.publish()
        return uhub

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
        worker = Thread(target=root_hub.run, daemon=True)
        worker.start()
        worker_ref["worker"] = worker
        try:
            yield
        finally:
            cleanup.cancel()
            root_hub.jobs.put(("stop", None))
            for uh in list(user_hubs.values()):
                uh.jobs.put(("stop", None))
            await run_in_threadpool(worker.join, 5)
            for uw in list(user_workers.values()):
                await run_in_threadpool(uw.join, 2)

    async def route(request):
        hub = root_hub
        path = request.url.path
        get = request.method in ("GET", "HEAD")
        if get and path == "/health":
            return Response("ok", status_code=200, headers=HEADERS)
        if request.headers.get("host") != urlsplit(origin).netloc:
            return Response(status_code=403, headers=HEADERS)
        if get and path[1:] in STATIC:
            name = path[1:]
            return Response((ROOT/"web"/name).read_bytes(), media_type=STATIC[name],
                            headers=HEADERS)
        now = time.monotonic()
        for store in (sessions, pending, confirms):
            for key, value in list(store.items()):
                if value[0] <= now:
                    del store[key]
        cookie = request.cookies.get(COOKIE, "")
        session = sessions.get(cookie)
        pub_nav = {"csrf": session[1], "role": session[2], "email": session[3]} if session else None
        if get and path == "/privacy":
            return page("Privacy & Security", """<section>
<h2>1. Operator &amp; Access Scope</h2>
<p>Mixport is a private, single-operator personal library manager. Only the deployment Admin and user email accounts explicitly provisioned by the Admin in Settings can sign in.</p>
<h2>2. Data Processed</h2>
<ul>
<li><strong>Dashboard Credentials:</strong> Admin and provisioned user email addresses. Passwords are never stored in plaintext—every user password and custom Admin password is salted (16 random bytes) and hashed with PBKDF2-HMAC-SHA256 (200,000 iterations).</li>
<li><strong>Spotify Account &amp; Library Data:</strong> Spotify user IDs, display names, profile image URLs, saved tracks/albums/shows/episodes/audiobooks/artists, playlist metadata, playlist items, and—when authorized—Top Tracks, Top Artists, and Recently Played tracks.</li>
<li><strong>Spotify Credentials:</strong> Only Spotify receives your Spotify password directly on Spotify's OAuth screen (using S256 PKCE). Mixport stores only the encrypted OAuth refresh token needed to perform your requested syncs.</li>
</ul>
<h2>3. Encryption &amp; Storage</h2>
<p>All persistent application state (OAuth refresh tokens, user credential hashes, genre rules, playlist mappings, 1-hour snapshots, and cached display previews) is encrypted at rest using Fernet (AES-128-CBC with HMAC-SHA256 authentication) derived from the server's private <code>SYNC_VAULT_SECRET</code>, and stored in your configured database (MongoDB Atlas) or persistent disk. A separate <code>cooldown.json</code> record preserves Spotify HTTP 429 rate-limit wait times.</p>
<h2>4. Official Spotify Web API &amp; Zero External AI Sharing</h2>
<p>Mixport communicates only with official Spotify endpoints (<code>accounts.spotify.com</code> and <code>api.spotify.com</code>). No analytics trackers, ad networks, or external AI/LLM services ever receive your Spotify library metadata or tokens. Genre categorization uses local matching and official Spotify catalog search only.</p>
<h2>5. Retention, Sessions &amp; Erasure</h2>
<ul>
<li><strong>Dashboard Sessions:</strong> Protected by <code>__Host-mixport</code> (<code>Secure</code>, <code>HttpOnly</code>, <code>SameSite=Lax</code>) cookies expiring after 12 hours, with CSRF nonce and origin verification on every mutation.</li>
<li><strong>Temporary Data:</strong> Pending destination accounts expire after 24 hours; temporary migration snapshots expire after 1 hour; completed transfers automatically delete the old account's local refresh token.</li>
<li><strong>Your Controls:</strong> Remove individual users immediately in Settings, pause automatic hourly checks on Auto-Categorize, or run <strong>Settings &amp; Admin → Disconnect &amp; Erase Data</strong> (<code>ERASE</code>) to delete all stored connections, rules, and user accounts. You may also revoke app access anytime at <a href="https://www.spotify.com/account/apps/">Spotify Account Apps</a>.</li>
</ul>
<p><a class="button" href="/">Back to Mixport</a></p></section>""", nav=pub_nav, active_path="/privacy")
        if get and path == "/about":
            return dashboard_about(pub_nav)

        def render_landing_page():
            folder_svg = (
                '<svg viewBox="0 0 20 20" width="18" height="18" aria-hidden="true">'
                '<path d="M2.5 5.2A1.7 1.7 0 0 1 4.2 3.5h3.7l1.7 1.8h6.2a1.7 1.7 0 0 1 1.7 1.7v7.8a1.7 1.7 0 0 1-1.7 1.7H4.2a1.7 1.7 0 0 1-1.7-1.7V5.2z" '
                'fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/></svg>'
            )
            body = (
                '<section class="landing-hero">'
                '<div class="landing-brand">'
                '<img src="/icon-192.png" width="52" height="52" class="auth-logo" alt="Mixport">'
                '<div><span class="role-tag">Mixport · Personal Spotify Library Workspace</span>'
                '<h1>Your music library, organized your way.</h1></div></div>'
                '<p class="landing-sub">Experience the real Mixport 3-column Spotify workspace below: transfer between Account 1 and Account 2, merge same-name playlist conflicts with new songs only, organize your <b>Generes</b> folder, create <b>Library mix</b>, and clean exact duplicates.</p>'
                '<div class="promo-pills">'
                '<span class="promo-pill">✓ Official Spotify OAuth PKCE</span>'
                '<span class="promo-pill">✓ Encrypted Vault Storage</span>'
                '<span class="promo-pill">✓ Installable Mobile PWA</span>'
                '<span class="promo-pill">✓ Zero Password Sharing</span>'
                '</div>'
                '<div class="landing-cta">'
                '<a href="#demo-sandbox" class="button">Try Interactive Workspace</a>'
                '<a href="/request-access" class="pill-btn nav-link-btn">Request Access</a>'
                '<a href="/login" class="pill-btn sub nav-link-btn">Sign In</a>'
                '<a href="/about" class="pill-btn sub nav-link-btn">About Mixport</a>'
                '</div></section>'
                '<section id="demo-sandbox" class="demo-sandbox stage">'
                '<div class="stage-head"><h2>Interactive Mixport Workspace · Account 1 ↔ Account 2</h2>'
                '<small>Click playlists, expand Generes, transfer songs, merge conflicts, or remove duplicates just like the live app.</small>'
                '<button type="button" class="pill-btn sub demo-btn" id="demo-reset" data-demo-act="reset">↻ Reset Demo</button></div>'
                '<div class="demo-stats" id="demo-stats">'
                '<div class="demo-stat"><span>Selected songs</span><strong id="demo-sel">1,250</strong></div>'
                '<div class="demo-stat"><span>Already available</span><strong id="demo-avail">210</strong></div>'
                '<div class="demo-stat"><span>Unavailable songs</span><strong id="demo-unavail">10</strong></div>'
                '<div class="demo-stat is-mint"><span>Songs to transfer</span><strong id="demo-xfer">1,030</strong></div>'
                '<div class="demo-stat"><span>Original removed</span><strong>0</strong></div>'
                '</div>'
                '<div id="spotify-shell" class="spotify-shell demo-shell">'
                '<div class="canvas drop-canvas pane-active">'
                '<div class="canvas-head"><div class="acct-top"><span class="avatar fallback">A</span>'
                '<div class="acct-id"><span class="role-tag">Account 1 <span class="tier-pill tier-premium">Premium</span></span><strong>alex.demo@mixport.app</strong><small>Connected Spotify</small></div></div>'
                '<div class="head-actions"><span class="pill-btn sub change-acct-btn">⇄ Change</span><span class="pill-btn sub">↻ Sync</span></div></div>'
                '<div class="pane-body"><div class="pl-list">'
                '<div class="pl-group"><div class="pl-row is-selected demo-select-pl" data-demo-pl="liked"><span class="chev">▾</span><span class="heart-tile">' + HEART_SVG + '</span><div class="pl-meta"><strong>Liked Songs</strong><small>Playlist · 1,250 songs</small></div><button type="button" class="mini-move demo-btn" id="demo-xfer-btn" data-demo-act="transfer" data-tip="Transfer Liked Songs to Account 2">→</button></div></div>'
                '<div class="pl-group folder-group" id="demo-generes-folder"><div class="pl-row demo-folder-toggle"><span class="chev" id="demo-folder-chev">▸</span><span class="folder-tile">' + folder_svg + '</span><div class="pl-meta"><strong>Generes</strong><small>Folder · 2 genre playlists</small></div></div>'
                '<div class="inline-songs"><div class="inline-inner folder-inner">'
                '<div class="pl-group is-genre-item"><div class="pl-row"><span class="pl-thumb fallback">♪</span><div class="pl-meta"><strong>Bollywood</strong><small>Genre · 14 songs</small></div></div></div>'
                '<div class="pl-group is-genre-item"><div class="pl-row"><span class="pl-thumb fallback">♪</span><div class="pl-meta"><strong>Punjabi</strong><small>Genre · 9 songs</small></div></div></div>'
                '</div></div></div>'
                '<div class="pl-group generes-ask mix-ask" id="demo-mix-ask"><div class="ask-head"><span class="mix-tile">♫</span><div class="pl-meta"><strong>Create Library mix?</strong><small>Combine all songs into one private playlist</small></div><button type="button" class="pill-btn demo-btn" id="demo-mix-btn" data-demo-act="library_mix">✓ Create</button></div></div>'
                '<div class="pl-group has-problem" id="demo-pl-dup"><div class="pl-row demo-select-pl" data-demo-pl="roadtrip"><span class="chev">▸</span><span class="pl-thumb fallback">♪</span><div class="pl-meta"><strong>Roadtrip Mix</strong><small id="demo-dup-count">24 songs</small><div class="pl-prob-row" id="demo-dup-pills"><span class="pl-prob-pill is-dup">⚠ 2 dup</span><span class="pl-prob-pill is-diff">⚠ Diff users</span></div></div><button type="button" class="pill-btn danger demo-btn" id="demo-rm-dup" data-demo-act="dedupe">✕ Remove</button></div></div>'
                '<div class="pl-group" id="demo-pl-conflict"><div class="pl-row demo-select-pl" data-demo-pl="gym"><span class="chev">▸</span><span class="pl-thumb fallback">♪</span><div class="pl-meta"><strong>Gym Mix</strong><small>18 songs · 4 new vs Account 2</small></div><button type="button" class="mini-move demo-btn" id="demo-merge-btn" data-demo-act="merge_conflict" data-tip="Merge new songs into Account 2 Gym Mix">→</button></div></div>'
                '</div><div class="canvas-dropzone"><span class="dz-ico">＋</span><span>Drop playlist or songs here (Account 1)</span></div></div></div>'
                '<div id="center-stage" class="canvas center-stage">'
                '<div class="center-hero"><div class="cs-cover"><span class="heart-tile big-cover">' + HEART_SVG + '</span></div>'
                '<div class="cs-head-info"><span class="role-tag" id="demo-cs-kind">Account 1 · Liked Songs</span><h2 id="demo-cs-title">Liked Songs</h2><p class="note" id="demo-cs-meta">alex.demo@mixport.app · 1,250 songs</p></div></div>'
                '<div class="cs-toolbar"><span class="play-btn">▶</span><span class="pill-btn sub">↻ Sync</span><span class="pill-btn sub">↓ CSV</span>'
                '<div class="view-switch"><button type="button" class="pill-btn view-mode is-active demo-view-btn" data-demo-view="list">List</button><button type="button" class="pill-btn sub view-mode demo-view-btn" data-demo-view="compact">Compact</button></div></div>'
                '<table class="sp-table" id="demo-cs-table"><thead><tr><th class="col-num">#</th><th class="col-title">Title</th><th class="col-alb">Album</th><th class="col-dur">◷</th><th class="col-act"></th></tr></thead><tbody>'
                '<tr class="track-row"><td class="col-num">1</td><td class="col-title"><div class="tcell"><span class="tcover fallback">' + NOTE_SVG + '</span><div class="tmeta"><strong>Tauba Tauba</strong><small>Karan Aujla</small></div></div></td><td class="col-alb">Bad Newz</td><td class="col-dur">3:27</td><td class="col-act"><div class="act-wrap"><button type="button" class="mini-move demo-btn" id="demo-song-sim-btn" data-demo-act="similar_song" data-tip="Merge into similar-feel playlist on Account 2">→</button></div></td></tr>'
                '<tr class="track-row"><td class="col-num">2</td><td class="col-title"><div class="tcell"><span class="tcover fallback">' + NOTE_SVG + '</span><div class="tmeta"><strong>Morni</strong><small>Badshah, Sharvi Yadav</small></div></div></td><td class="col-alb">Morni</td><td class="col-dur">2:51</td><td class="col-act"><div class="act-wrap"><span class="mini-queue">' + QUEUE_SVG + '</span></div></td></tr>'
                '<tr class="track-row"><td class="col-num">3</td><td class="col-title"><div class="tcell"><span class="tcover fallback">' + NOTE_SVG + '</span><div class="tmeta"><strong>Montagem Sonic Ritmado 1.0</strong><small>TOKYOPHILE</small></div></div></td><td class="col-alb">Montagem</td><td class="col-dur">1:49</td><td class="col-act"><div class="act-wrap"><span class="mini-queue">' + QUEUE_SVG + '</span></div></td></tr>'
                '</tbody></table></div>'
                '<div class="canvas drop-canvas pane-next">'
                '<div class="canvas-head"><div class="acct-top"><span class="avatar fallback">B</span>'
                '<div class="acct-id"><span class="role-tag">Account 2 <span class="tier-pill tier-free">Free</span></span><strong>alex.alt@mixport.app</strong><small>Connected Spotify</small></div></div>'
                '<div class="head-actions"><span class="pill-btn sub change-acct-btn">⇄ Change</span></div></div>'
                '<div class="pane-body"><div class="pl-list" id="demo-dest-list">'
                '<div class="pl-group"><div class="pl-row"><span class="chev">▸</span><span class="heart-tile">' + HEART_SVG + '</span><div class="pl-meta"><strong>Liked Songs</strong><small id="demo-dest-count">Playlist · 210 songs</small></div></div></div>'
                '<div class="pl-group" id="demo-dest-gym"><div class="pl-row"><span class="chev">▸</span><span class="pl-thumb fallback">♪</span><div class="pl-meta"><strong>Gym Mix</strong><small id="demo-dest-gym-count">Playlist · 14 songs</small></div></div></div>'
                '<div class="pl-group is-transferred"><div class="pl-row"><span class="chev">▸</span><span class="pl-thumb fallback">♪</span><div class="pl-meta"><strong>Late Night</strong><small>Playlist · 12 songs</small></div></div></div>'
                '<div class="pl-group is-transferred" id="demo-dest-pl" hidden><div class="pl-row"><span class="chev">▸</span><span class="pl-thumb fallback">♪</span><div class="pl-meta"><strong>Roadtrip Mix</strong><small>Merged without duplicates</small></div></div></div>'
                '<div class="pl-group is-transferred" id="demo-dest-mix" hidden><div class="pl-row"><span class="chev">▸</span><span class="mix-tile">♫</span><div class="pl-meta"><strong>Library mix</strong><small>1,288 unique songs combined</small></div></div></div>'
                '</div><div class="canvas-dropzone is-over"><span class="dz-ico">＋</span><span>Drop target ready ✓</span></div></div></div>'
                '</div>'
                '<div class="demo-live-bar"><span class="bg-dot"></span><span id="demo-msg">Click <b>→</b> on Liked Songs, <b>✕ Remove</b> on Roadtrip Mix, <b>→</b> on Gym Mix, <b>→</b> on Tauba Tauba, or <b>✓ Create</b> Library mix.</span></div>'
                '</section>'
                + about_screens_html()
                + '<section class="friends-promo-sec">'
                '<h2>Built for Friends, Couples &amp; Best Friends</h2>'
                '<p class="note">Music is better together. Share Mixport with your partner, best friend, or group to combine playlists and clean shared mixes.</p>'
                '<div class="promo-grid">'
                '<div class="promo-card"><span class="promo-ico">💑</span><h3>Couples Blend</h3><p>Combine both partners’ favorite tracks into one synchronized <b>Us · Couples Blend</b> playlist saved on both Spotify accounts.</p></div>'
                '<div class="promo-card"><span class="promo-ico">👯</span><h3>Best Friends Swap</h3><p>Compare Account 1 and Account 2 side-by-side, see shared songs, and swap playlists with automatic new-songs-only conflict merging.</p></div>'
                '<div class="promo-card"><span class="promo-ico">🚗</span><h3>Roadtrip &amp; Squad Mixes</h3><p>Build a shared friend-group playlist or clean exact duplicate songs added by different users in collaborative playlists in 1 click.</p></div>'
                '<div class="promo-card"><span class="promo-ico">🔗</span><h3>Try Together in Seconds</h3><p>Send your Mixport invite link so your friend or partner can request access with their Spotify name and email.</p></div>'
                '</div>'
                '<div class="landing-cta">'
                '<button type="button" id="copy-invite-btn" class="button">🔗 Copy Invite Link for Friends</button>'
                '<a href="/request-access" class="pill-btn nav-link-btn">Request Access Together</a>'
                '</div>'
                '<div class="friends-interactive-grid">'
                '<div id="duo-compat-box" class="promo-card friends-play-card">'
                '<span class="promo-ico">💘</span><h3>Music Compatibility &amp; Share Card</h3>'
                '<p>Enter your names, pick your vibes, and generate a shareable Music Match card for your partner or best friend.</p>'
                '<div class="compat-inputs">'
                '<input id="compat-n1" maxlength="24" value="You" placeholder="Your name">'
                '<input id="compat-n2" maxlength="24" value="Bestie" placeholder="Partner / Friend">'
                '<select id="compat-rel"><option value="Couple">💑 Couple</option><option value="Best Friends">👯 Best Friends</option><option value="Squad">🚗 Squad</option></select>'
                '</div>'
                '<div class="vibe-chips" id="compat-vibes">'
                '<button type="button" class="pill-btn sub vibe-chip is-on" data-vibe="Bollywood">Bollywood</button>'
                '<button type="button" class="pill-btn sub vibe-chip is-on" data-vibe="Punjabi">Punjabi</button>'
                '<button type="button" class="pill-btn sub vibe-chip" data-vibe="Rap">Rap</button>'
                '<button type="button" class="pill-btn sub vibe-chip" data-vibe="Phonk">Phonk</button>'
                '<button type="button" class="pill-btn sub vibe-chip" data-vibe="Pop">Pop</button>'
                '<button type="button" class="pill-btn sub vibe-chip" data-vibe="Indie">Indie</button>'
                '</div>'
                '<div class="landing-cta">'
                '<button type="button" id="compat-calc-btn" class="button">✨ Calculate Our Music Match</button>'
                '<button type="button" id="compat-share-btn" class="pill-btn sub" hidden>📤 Share Result with Friend</button>'
                '</div>'
                '<div id="compat-result" class="compat-result" hidden></div>'
                '</div>'
                '<div id="friends-quiz-box" class="promo-card friends-play-card" data-quiz="[{&quot;song&quot;:&quot;Tauba Tauba&quot;,&quot;artist&quot;:&quot;Karan Aujla&quot;,&quot;ans&quot;:&quot;both&quot;},{&quot;song&quot;:&quot;Morni&quot;,&quot;artist&quot;:&quot;Badshah&quot;,&quot;ans&quot;:&quot;a1&quot;},{&quot;song&quot;:&quot;Montagem Sonic Ritmado 1.0&quot;,&quot;artist&quot;:&quot;TOKYOPHILE&quot;,&quot;ans&quot;:&quot;a2&quot;}]">'
                '<span class="promo-ico">🎶</span><h3>Guess Who Liked It? (Mini-Game)</h3>'
                '<p>Test how well you know your partner’s or best friend’s Spotify Liked Songs, then share your score!</p>'
                '<div id="fq-prompt" class="fq-prompt"></div>'
                '<div class="fq-btns">'
                '<button type="button" class="pill-btn sub fq-ans" data-ans="a1">Account 1</button>'
                '<button type="button" class="pill-btn sub fq-ans" data-ans="a2">Account 2</button>'
                '<button type="button" class="pill-btn sub fq-ans" data-ans="both">Both of Us!</button>'
                '</div>'
                '<div id="fq-status" class="note"></div>'
                '<div class="landing-cta">'
                '<button type="button" id="fq-share-btn" class="pill-btn sub" hidden>📤 Share Score</button>'
                '<button type="button" id="fq-reset-btn" class="pill-btn sub">↻ Play Again</button>'
                '</div></div>'
                '<div id="duo-mood-box" class="promo-card friends-play-card">'
                '<span class="promo-ico">📅</span><h3>1-Click Moment &amp; Date Night Mixers</h3>'
                '<p>Pick a mood to preview a shared playlist for couples, best friends, or late-night drives.</p>'
                '<div class="mood-chips">'
                '<button type="button" class="pill-btn sub mood-demo-btn" data-mood="Date Night · Slow &amp; Cozy" data-tracks="Kesariya, Tera Ban Jaunga, Until I Found You">🕯️ Date Night Slow</button>'
                '<button type="button" class="pill-btn sub mood-demo-btn" data-mood="Besties · Weekend Party" data-tracks="Tauba Tauba, Morni, Blinding Lights">🎉 Weekend Party</button>'
                '<button type="button" class="pill-btn sub mood-demo-btn" data-mood="Late Night Drive · Us" data-tracks="Montagem Sonic Ritmado, Nightcall, Starboy">🌙 Late Night Drive</button>'
                '<button type="button" class="pill-btn sub mood-demo-btn" data-mood="Throwback · Together" data-tracks="Tum Hi Ho, Kal Ho Naa Ho, Perfect">💔 Throwback Hours</button>'
                '</div>'
                '<div id="duo-mood-preview" class="compat-result">Pick a mood above to preview your shared playlist!</div>'
                '</div>'
                '</div></section>'
                '<section class="promo-grid-sec">'
                '<h2>Why Music Listeners Use Mixport</h2>'
                '<div class="promo-grid">'
                '<div class="promo-card"><span class="promo-ico">⇄</span><h3>Side-by-Side Account Transfers</h3><p>Drag and drop Liked Songs or playlists between Account 1 and Account 2 with live progress, duplicate skipping, and instant Undo.</p></div>'
                '<div class="promo-card"><span class="promo-ico">⚠</span><h3>Same-Name Conflict &amp; Feel Merging</h3><p>When a playlist name already exists or has songs with a similar feel, Mixport asks first and adds only the new songs into the original playlist.</p></div>'
                '<div class="promo-card"><span class="promo-ico">📁</span><h3>Generes Folder &amp; Library Mix</h3><p>Auto-organize songs into single-word genre playlists inside your <b>Generes</b> folder or combine your whole library into <b>Library mix</b>.</p></div>'
                '<div class="promo-card"><span class="promo-ico">📱</span><h3>Installable Mobile PWA</h3><p>Install Mixport on Android or iPhone home screens with background task queues, offline detection, and encrypted server storage.</p></div>'
                '</div>'
                '<div class="promo-banner">'
                '<div><h3>Ready to manage your Spotify library?</h3><p class="note">Personal API access is invite-only (up to 5 authorized users). Submit your Spotify details to request access or sign in if already approved.</p></div>'
                '<div class="landing-cta"><a href="/request-access" class="button">Request Access</a><a href="/login" class="pill-btn sub nav-link-btn">Sign In</a></div>'
                '</div></section>'
            )
            return page("Mixport · Interactive Spotify Library Manager", body, active_path="/")

        def render_request_access_page(err_msg="", ok_msg="", vals=None, code=200):
            vals = vals or {}
            err_box = f'<div class="auth-err" role="alert">{esc(err_msg)}</div>' if err_msg else ""
            if ok_msg:
                body = (
                    '<section class="req-card">'
                    '<span class="role-tag">Request Received</span>'
                    '<h2>Access request submitted</h2>'
                    f'<p>{esc(ok_msg)}</p>'
                    '<p class="note">Once the Admin adds your Spotify name and email to the Spotify Developer Dashboard and provisions your login, you can sign in at <a href="/login">/login</a>.</p>'
                    '<div class="landing-cta"><a href="/" class="button">Back to Interactive Demo</a><a href="/about" class="pill-btn sub nav-link-btn">About Mixport</a></div>'
                    '</section>'
                )
                return page("Request Access · Mixport", body, active_path="/request-access")
            tier_opts = "".join(
                f'<option value="{esc(t)}"{" selected" if vals.get("tier") == t else ""}>{esc(t)}</option>'
                for t in ("Spotify Premium", "Spotify Family / Duo", "Spotify Student", "Spotify Free")
            )
            acct_opts = "".join(
                f'<option value="{esc(a)}"{" selected" if vals.get("accounts_count") == a else ""}>{esc(a)}</option>'
                for a in ("1 account (Organize & Dedupe)", "2 accounts (Account 1 ↔ Account 2 Transfer)", "3+ accounts (Multi-Account Sync)")
            )
            body = (
                '<section class="req-card">'
                '<span class="role-tag">Invite-Only Personal API</span>'
                '<h2>Request Access to Mixport</h2>'
                '<p class="note">Spotify Personal API apps support a limited set of authorized listeners. Provide your exact Spotify profile details below so the Admin can approve your account.</p>'
                f'{err_box}'
                '<form method="post" action="/request-access" class="req-form">'
                f'<label>Full Name (as shown on Spotify) *<input name="full_name" maxlength="80" required placeholder="e.g. Alex Rivera" value="{esc(vals.get("full_name",""))}"></label>'
                f'<label>Spotify Account Email *<input name="spotify_email" type="email" maxlength="120" required placeholder="spotify-email@example.com" value="{esc(vals.get("spotify_email",""))}"></label>'
                f'<label>Contact Email (if different)<input name="contact_email" type="email" maxlength="120" placeholder="optional@example.com" value="{esc(vals.get("contact_email",""))}"></label>'
                f'<label>Spotify Subscription Tier<select name="tier">{tier_opts}</select></label>'
                f'<label>Accounts to Manage<select name="accounts_count">{acct_opts}</select></label>'
                f'<label>Primary Use Case / Notes *<textarea name="use_case" rows="3" maxlength="400" required placeholder="e.g. Transfer Liked Songs & playlists to a new account, organize Generes folder, remove duplicates.">{esc(vals.get("use_case",""))}</textarea></label>'
                '<label class="chk"><input type="checkbox" name="consent" value="1" required> I understand Mixport uses official Spotify OAuth PKCE and only stores encrypted tokens for approved users.</label>'
                '<div class="landing-cta"><button type="submit" class="button">Submit Access Request</button><a href="/login" class="pill-btn sub nav-link-btn">Already approved? Sign in</a></div>'
                '</form></section>'
            )
            return page("Request Access · Mixport", body, code=code, active_path="/request-access")

        def render_login_screen(err_msg="", code=200, email_val=""):
            has_admin_email = bool(hub.view.get("admin_email") or admin_email)
            email_req = "required" if has_admin_email else ""
            hint_note = ("" if has_admin_email else
                         '<p class="auth-hint">Leave email blank for initial Admin sign-in.</p>')
            err_box = f'<div id="auth-login-err" class="auth-err" role="alert">{esc(err_msg)}</div>' if err_msg else ""
            mark_svg = '<img class="auth-mark auth-logo" src="/icon-192.png" width="54" height="54" alt="Mixport">'
            body = (
                f'<div id="signin" class="auth-card">{mark_svg}<h1 class="auth-title">Welcome back</h1>{err_box}'
                f'<form id="login-form" class="auth-form" method="post" action="/login" data-require-email="{"1" if has_admin_email else "0"}" data-has-err="{"1" if err_msg else "0"}">'
                '<div id="auth-step-email" class="auth-step">'
                f'<label class="auth-label" for="login-email">Email</label>'
                f'<input id="login-email" class="auth-input" name="email" type="email" autocomplete="username" placeholder="name@domain.com" value="{esc(email_val)}" {email_req}>'
                '<div id="auth-email-err" class="auth-err" hidden></div>'
                '<button type="button" id="auth-continue" class="auth-btn" hidden>Continue</button>'
                f'{hint_note}</div>'
                '<div id="auth-step-pass" class="auth-step">'
                '<div id="auth-email-bar" class="auth-email-bar" hidden>'
                '<span id="auth-email-shown"></span>'
                '<button type="button" id="auth-change-email" class="auth-link-btn">Change</button>'
                '</div>'
                '<label class="auth-label" for="login-password">Password</label>'
                + pw_input('id="login-password" class="auth-input" name="password" type="password" autocomplete="current-password" required', btn_id="auth-toggle-pw")
                + '<button type="submit" id="auth-submit" class="auth-btn">Continue</button>'
                '</div></form>'
                '<p class="auth-hint"><a href="/request-access">Need access? Request an invite</a> · <a href="/">← Interactive Demo</a></p>'
                '</div>'
            )
            return page("Sign in to Mixport", body, code=code, auth_mode=True)

        data = {}
        if not get:
            if request.headers.get("origin") != origin:
                return message("Wrong origin.",403)
            body = bytearray()
            async for chunk in request.stream():
                if len(body)+len(chunk)>24000:
                    return message("Form too large.",413)
                body.extend(chunk)
            raw_qs = parse_qs(body.decode(errors="replace"))
            data = {k:v[0] for k,v in raw_qs.items()}
            if path == "/request-access":
                full_name = data.get("full_name", "").strip()[:80]
                sp_email = data.get("spotify_email", "").strip().casefold()[:120]
                c_email = data.get("contact_email", "").strip().casefold()[:120]
                tier = data.get("tier", "Spotify Premium").strip()[:40]
                accts = data.get("accounts_count", "1 account").strip()[:60]
                use_case = data.get("use_case", "").strip()[:400]
                consent = data.get("consent") == "1"
                vals = {"full_name": full_name, "spotify_email": sp_email, "contact_email": c_email,
                        "tier": tier, "accounts_count": accts, "use_case": use_case}
                if not full_name or "@" not in sp_email or not use_case or not consent:
                    return render_request_access_page("Complete all required fields (name, valid Spotify email, use case, and policy consent).", vals=vals, code=400)
                hub.add_access_request(vals)
                return render_request_access_page(ok_msg=f"Thank you, {full_name}! Your request for {sp_email} has been queued for Admin review.")
            if path == "/login":
                attempts[:] = [t for t in attempts if t > now-300]
                if len(attempts) >= 8:
                    return render_login_screen("Too many attempts. Wait five minutes.", code=429, email_val=data.get("email", ""))
                email_in = data.get("email", "").strip().casefold()
                pw_in = data.get("password", "")
                matched_admin = hub.verify_admin(email_in, pw_in, admin_email, password)
                if matched_admin:
                    role, user_email = "admin", matched_admin
                else:
                    user_email = hub.verify_user(email_in, pw_in)
                    if not user_email:
                        attempts.append(now)
                        return render_login_screen("Check your email and password.", code=401, email_val=email_in)
                    role = "user"
                sid = secrets.token_urlsafe(32)
                sessions[sid] = (now+43200, secrets.token_urlsafe(32), role, user_email)
                response = go("/")
                response.set_cookie(COOKIE,sid,secure=True,httponly=True,samesite="lax",max_age=43200)
                return response
        if get and path == "/callback":
            q = request.query_params
            state = pending.pop(q.get("state",""),None)
            if not state or not q.get("code"):
                return message("Expired or cancelled Spotify sign-in. Start again.")
            _, verifier, cid, owner = state[:4]
            mode = state[4] if len(state) > 4 else "slot"
            try:
                tokens = await run_in_threadpool(sp.exchange, {"grant_type":"authorization_code", "client_id":cid,
                    "redirect_uri":sp.REDIRECT, "code":q["code"], "code_verifier":verifier})
                api = sp.Spotify(cid,tokens)
                p = await run_in_threadpool(api.call,"GET","/me")
                if owner not in sessions:
                    return message("Dashboard session ended. Sign in again.")
                ticket = secrets.token_urlsafe(32)
                p_email = (p.get("email") or "").strip()
                p_tier = (p.get("product") or "").strip().capitalize()
                confirms[ticket] = (time.monotonic()+300, {
                    "client": cid, "label": sp.describe(p), "id": p["id"],
                    "email": p_email, "tier": p_tier, "avatar": sp.cover_url(p),
                    "token": api.refresh, "mode": mode,
                })
                response = go("/")
                response.set_cookie("__Host-confirm",ticket,secure=True,httponly=True,samesite="lax",max_age=300)
                return response
            except (sp.SignInNeeded,sp.StopSync,sp.ApiError) as error:
                return message(str(error))
            except Exception:
                return message("Could not complete Spotify authorization. Check settings and try again.")
        if not session:
            if path in ("/status", "/library_fragment") or request.headers.get("x-mixport-async") == "1":
                return JSONResponse({"ok": False, "auth_required": True, "message": "Session expired. Please sign in again."}, status_code=401, headers=HEADERS)
            if get and path == "/request-access":
                return render_request_access_page()
            if get and path == "/login":
                return render_login_screen()
            if get and path == "/":
                return render_landing_page()
            if not get:
                return go("/login")
            return render_login_screen()
        csrf, role, user_email = session[1], session[2], session[3]
        hub = get_workspace(role, user_email)
        nav = {"csrf": csrf, "role": role, "email": user_email}
        ticket = request.cookies.get("__Host-confirm","")
        if get:
            if path == "/status":
                if sp.GATE and sp.GATE.until <= time.time() and (hub.status or "").startswith("Spotify request limit."):
                    hub.status = "Ready"
                return JSONResponse({
                    "busy": hub.busy, "status": hub.status, "progress": hub.progress,
                    "last": hub.view["last"], "live": hub.live_feed,
                    "queue": hub.queue_items, "seq": hub.completed_seq,
                    "api_usage": sp.GATE.usage_stats() if sp.GATE else {},
                }, headers=HEADERS)
            if path == "/library_fragment":
                v = hub.view
                active, dest = v["active"], v["next"]
                has_both = bool(active and dest)
                active_ids, opp_active, next_ids, opp_next = _canvas_transfer_sets(v)
                return JSONResponse({
                    "active_html": render_canvas("active", active, v.get("preview") or {}, csrf, v["rev"], has_both, allow_g=bool(v.get("allow_generes")), transferred_ids=active_ids, transferred_names=opp_active),
                    "next_html": render_canvas("next", dest, v.get("next_preview") or {}, csrf, v["rev"], has_both, allow_g=bool(v.get("next_allow_generes")), transferred_ids=next_ids, transferred_names=opp_next),
                    "audit_html": render_audit_panel(v, csrf) if active else "",
                    "rev": v["rev"],
                    "queue": hub.queue_items,
                    "seq": hub.completed_seq,
                    "status": hub.status,
                }, headers=HEADERS)
            if path == "/player/state":
                side = request.query_params.get("side", "active")
                if side not in ("active", "next"):
                    side = "active"
                st = await run_in_threadpool(hub.player_snapshot, side)
                return JSONResponse(st, headers=HEADERS)
            if path == "/player/sdk_token":
                side = request.query_params.get("side", "active")
                if side not in ("active", "next"):
                    side = "active"
                tok = await run_in_threadpool(hub.player_sdk_token, side)
                return JSONResponse(tok, headers=HEADERS)
            if path == "/request-access":
                full_name = data.get("full_name", "").strip()[:80]
                sp_email = data.get("spotify_email", "").strip().casefold()[:120]
                c_email = data.get("contact_email", "").strip().casefold()[:120]
                tier = data.get("tier", "Spotify Premium").strip()[:40]
                accts = data.get("accounts_count", "1 account").strip()[:60]
                use_case = data.get("use_case", "").strip()[:400]
                consent = data.get("consent") == "1"
                vals = {"full_name": full_name, "spotify_email": sp_email, "contact_email": c_email,
                        "tier": tier, "accounts_count": accts, "use_case": use_case}
                if not full_name or "@" not in sp_email or not use_case or not consent:
                    return render_request_access_page("Complete all required fields (name, valid Spotify email, use case, and policy consent).", vals=vals, code=400)
                hub.add_access_request(vals)
                return render_request_access_page(ok_msg=f"Thank you, {full_name}! Your request for {sp_email} has been queued for Admin review.")
            if path == "/login":
                return go("/")
            if path not in ("/", "/genres", "/discover", "/settings"):
                return message("Page unavailable.", 404, nav=nav)
            if ticket in confirms:
                a = confirms[ticket][1]
                show_name = a.get("email") or a["label"]
                show_tier = f"{a['tier']} subscription" if a.get("tier") else f"App ending in {a['client'][-6:]}"
                return page("Confirm listener",f'<section><div class="acct-top">{avatar_html(a.get("avatar",""), show_name)}<div><h2>{esc(show_name)}</h2><small>{esc(show_tier)}</small></div></div><p class="note">Store an encrypted login for this account. A different listener or app will be staged until you approve the transfer.</p>'
                            + form(csrf,"confirm","Use this account")+form(csrf,"discard","Cancel",kind="sub")+"</section>", nav=nav, active_path=path)
            if path == "/genres":
                return dashboard_genres(hub, nav)
            if path == "/discover":
                return dashboard_discover(hub, nav)
            if path == "/settings":
                if role != "admin":
                    return message("Admin access only.", 403, nav=nav)
                return dashboard_settings(root_hub, nav)
            return dashboard_library(hub, nav, auto_guide=(request.query_params.get("guide") == "1"))
        if not secrets.compare_digest(data.get("nonce","").encode(),csrf.encode()):
            return message("Session changed. Reload the dashboard.",403)
        next_path = data.get("next", "/")
        if next_path not in ("/", "/genres", "/discover", "/settings"):
            next_path = "/"
        if path == "/logout":
            sessions.pop(cookie,None)
            confirms.pop(ticket,None)
            response = go()
            response.delete_cookie(COOKIE,secure=True,httponly=True,samesite="lax")
            return response
        if path == "/admin/unlock":
            return message("Admin access only.", 403)
        if path == "/admin/credentials":
            if role != "admin":
                return message("Admin login required.", 403)
            attempts[:] = [t for t in attempts if t > now - 300]
            if len(attempts) >= 8:
                return message("Too many password attempts. Wait five minutes.", 429)
            if not root_hub.verify_admin_password(data.get("current_password", ""), password):
                attempts.append(now)
                return message("Enter your current Admin password to update Admin login.", 401)
            new_email = data.get("admin_email", "").strip().casefold()
            error = root_hub.submit("set_admin", {"email": new_email, "password": data.get("new_password", "")}, data.get("revision", ""))
            if not error and new_email:
                sessions[cookie] = (session[0], csrf, "admin", new_email)
            return message(error, 409) if error else go("/settings")
        if path in ("/admin/users/add", "/admin/users/remove"):
            if role != "admin":
                return message("Admin login required for user management.", 403)
            if path == "/admin/users/add":
                error = root_hub.submit("add_user", {"email": data.get("email", ""), "password": data.get("user_password", "")}, data.get("revision", ""))
                if not error and data.get("req_id"):
                    root_hub.dismiss_access_request(data.get("req_id", ""))
            else:
                target_email = data.get("email", "").strip().casefold()
                for s_id, s_val in list(sessions.items()):
                    if s_val[2] == "user" and s_val[3] == target_email:
                        del sessions[s_id]
                old_uh = user_hubs.pop(target_email, None)
                if old_uh is not None:
                    old_uh.jobs.put(("stop", None))
                    user_workers.pop(target_email, None)
                if store is None:
                    (directory / _user_vault_name(target_email)).unlink(missing_ok=True)
                error = root_hub.submit("remove_user", {"email": target_email}, data.get("revision", ""))
            return message(error, 409) if error else go("/settings")
        if path == "/authorize":
            if "client" in data:
                if role != "admin":
                    return message("Admin login required to change the developer app.", 403)
                attempts[:] = [t for t in attempts if t > now - 300]
                if len(attempts) >= 8:
                    return message("Too many password attempts. Wait five minutes.", 429)
                if not root_hub.verify_admin_password(data.get("admin_password", ""), password):
                    attempts.append(now)
                    return message("Enter your admin password to change the developer app.", 401)
            cid = data.get("client", root_hub.view["client"]).strip().lower()
            if not re.fullmatch("[a-f0-9]{32}",cid):
                return message("Enter the 32-character Client ID.")
            state, verifier, url = sp.auth_url(cid,sp.WRITE)
            raw_mode = data.get("mode")
            mode = raw_mode if raw_mode in ("slot", "pool", "replace_active", "replace_next") else "slot"
            pending[state] = (now+600,verifier,cid,cookie,mode)
            return page("Connect Spotify",'<section>Approve access to read your library, add saves and follows, and edit playlists. Confirm the account after Spotify sends you back.<p><a class="button" href="'+esc(url)+'">Continue to Spotify ↗</a></p><a href="/">Cancel</a></section>')
        is_async = request.headers.get("x-mixport-async") == "1"
        if path in ("/confirm","/discard"):
            record = confirms.pop(ticket,None)
            if not record:
                return message("Confirmation expired. Start again.")
            error = hub.submit("connect", record[1]) if path=="/confirm" else ""
        elif path in ("/enable", "/enable_target"):
            payload = {
                "rules": data.get("rules", ""),
                "allow_generes": data.get("allow_generes") == "1",
                "smart": data.get("smart") == "1",
                "include_playlists": data.get("include_playlists") == "1",
            }
            if is_async:
                jid = hub.submit_queued(path[1:], payload, title="Categorize songs into Generes")
                return JSONResponse({"ok": bool(jid), "job_id": jid, "queue": hub.queue_items, "seq": hub.completed_seq}, status_code=200 if jid else 409, headers=HEADERS)
            error = hub.submit(path[1:], payload, data.get("revision", ""))
        elif path == "/discover/search":
            error = hub.submit("search_catalog", {"q": data.get("q", "")}, data.get("revision", ""))
        elif path == "/player/command":
            side = data.get("side", "active")
            if side not in ("active", "next"):
                side = "active"
            cmd = data.get("cmd", "")
            arg = {
                "uri": data.get("uri", ""),
                "context_uri": data.get("context_uri", ""),
                "device_id": data.get("device_id", ""),
                "state": (data.get("state") == "1" if cmd == "shuffle" else data.get("state", "")),
                "volume": data.get("volume", "70"),
            }
            res = await run_in_threadpool(hub.player_act, side, cmd, arg)
            return JSONResponse(res, headers=HEADERS)
        elif path == "/discover/recommend":
            error = hub.submit("recommend", None, data.get("revision", ""))
        elif path == "/discover/add_rec":
            error = hub.submit("add_rec", {"uri": data.get("uri", ""), "target": data.get("target", "__liked__")}, data.get("revision", ""))
        elif path == "/discover/insights":
            error = hub.submit("insights", {"side": data.get("side", "active")}, data.get("revision", ""))
        elif path == "/undo":
            res = await run_in_threadpool(hub.cancel_or_undo, data.get("job_id", ""))
            res["queue"] = hub.queue_items
            res["seq"] = hub.completed_seq
            return JSONResponse(res, headers=HEADERS)
        elif path == "/move":
            payload = {
                "direction": data.get("direction", "forward"),
                "kind": data.get("kind", ""),
                "id": data.get("id", ""),
                "src_list": data.get("src_list", ""),
                "target": data.get("target", ""),
                "title": data.get("title", ""),
                "merge_existing": data.get("merge_existing", ""),
            }
            if is_async:
                jid = hub.submit_queued("move", payload, title=payload["title"] or f"Transfer {payload['kind']}")
                return JSONResponse({"ok": bool(jid), "job_id": jid, "queue": hub.queue_items, "seq": hub.completed_seq}, status_code=200 if jid else 409, headers=HEADERS)
            error = hub.submit("move", payload, data.get("revision", ""))
        elif path == "/create_playlist":
            payload = {"side": data.get("side", "active"), "name": data.get("name", ""), "in_generes": data.get("in_generes") == "1"}
            if is_async:
                jid = hub.submit_queued("create_playlist", payload, title=f"Create '{payload['name']}'")
                return JSONResponse({"ok": bool(jid), "job_id": jid, "queue": hub.queue_items, "seq": hub.completed_seq}, status_code=200 if jid else 409, headers=HEADERS)
            error = hub.submit("create_playlist", payload, data.get("revision", ""))
        elif path == "/rename_playlist":
            payload = {"side": data.get("side", "active"), "pid": data.get("pid", ""), "name": data.get("name", "")}
            if is_async:
                jid = hub.submit_queued("rename_playlist", payload, title=f"Rename to '{payload['name']}'")
                return JSONResponse({"ok": bool(jid), "job_id": jid, "queue": hub.queue_items, "seq": hub.completed_seq}, status_code=200 if jid else 409, headers=HEADERS)
            error = hub.submit("rename_playlist", payload, data.get("revision", ""))
        elif path == "/tour/done":
            hub.mark_tour_done()
            if is_async:
                return JSONResponse({"ok": True}, headers=HEADERS)
        elif path == "/admin/health_check":
            if role != "admin":
                return message("Admin login required for health diagnostics.", 403)
            w = worker_ref.get("worker")
            await run_in_threadpool(hub.run_admin_health_check, origin, len(sessions), len(attempts), bool(w and w.is_alive()))
            return go("/settings")
        elif path == "/admin/clear_errors":
            if role != "admin":
                return message("Admin login required.", 403)
            root_hub.clear_errors()
            return go("/settings")
        elif path == "/admin/reset_cooldown":
            if role != "admin":
                return message("Admin login required.", 403)
            if sp.GATE:
                sp.GATE.reset()
            if (hub.status or "").startswith("Spotify request limit."):
                hub.status = "Ready"
            return go("/settings")
        elif path == "/admin/requests/dismiss":
            if role != "admin":
                return message("Admin login required.", 403)
            hub.dismiss_access_request(data.get("id", ""))
            return go("/settings")
        elif path == "/duo_blend":
            payload = {
                "name": data.get("name", "Us · Couples Blend"),
                "mode": data.get("mode", "blend"),
                "target_scope": data.get("target_scope", "both"),
            }
            if is_async:
                jid = hub.submit_queued("duo_blend", payload, title=f"Blend: {payload['name'][:28]}")
                return JSONResponse({"ok": bool(jid), "job_id": jid, "queue": hub.queue_items, "seq": hub.completed_seq}, status_code=200 if jid else 409, headers=HEADERS)
            error = hub.submit("duo_blend", payload, data.get("revision", ""))
        elif path == "/audit":
            if is_async:
                jid = hub.submit_queued("audit", None, title="Scan library")
                return JSONResponse({"ok": bool(jid), "job_id": jid, "queue": hub.queue_items, "seq": hub.completed_seq}, status_code=200 if jid else 409, headers=HEADERS)
            error = hub.submit("audit", None, data.get("revision", ""))
        elif path == "/audit/hide":
            hub.hide_audit_item(data.get("id", ""))
            if is_async:
                return JSONResponse({"ok": True, "queue": hub.queue_items, "seq": hub.completed_seq}, headers=HEADERS)
        elif path == "/audit/unhide":
            hub.unhide_audit_item(data.get("id", ""))
            if is_async:
                return JSONResponse({"ok": True, "queue": hub.queue_items, "seq": hub.completed_seq}, headers=HEADERS)
        elif path == "/audit/apply":
            merge_targets = {k[len("merge_target:"):]: v for k, v in data.items() if k.startswith("merge_target:")}
            payload = {
                "ids": raw_qs.get("perm", []),
                "mode": data.get("mode", "selected"),
                "confirm_all": data.get("confirm_all") == "1",
                "merge_targets": merge_targets,
            }
            if is_async:
                jid = hub.submit_queued("audit_apply", payload, title="Apply library suggestions")
                return JSONResponse({"ok": bool(jid), "job_id": jid, "queue": hub.queue_items, "seq": hub.completed_seq}, status_code=200 if jid else 409, headers=HEADERS)
            error = hub.submit("audit_apply", payload, data.get("revision", ""))
        elif path == "/multi_sync":
            payload = {"sources": raw_qs.get("sources", []), "target": data.get("target", "")}
            if is_async:
                jid = hub.submit_queued("multi_sync", payload, title="Sync selected accounts")
                return JSONResponse({"ok": bool(jid), "job_id": jid, "queue": hub.queue_items, "seq": hub.completed_seq}, status_code=200 if jid else 409, headers=HEADERS)
            error = hub.submit("multi_sync", payload, data.get("revision", ""))
        elif path == "/pool/remove":
            error = hub.submit("remove_pool", {"id": data.get("id", "")}, data.get("revision", ""))
        elif path == "/dedupe_playlist":
            payload = {"side": data.get("side", "active"), "pid": data.get("pid", ""), "uri": data.get("uri", "")}
            if is_async:
                jid = hub.submit_queued("dedupe_playlist", payload, title="Remove duplicate")
                return JSONResponse({"ok": bool(jid), "job_id": jid, "queue": hub.queue_items, "seq": hub.completed_seq}, status_code=200 if jid else 409, headers=HEADERS)
            error = hub.submit("dedupe_playlist", payload, data.get("revision", ""))
        elif path == "/drop_folder":
            payload = {
                "src_side": data.get("src_side", "active"),
                "dst_side": data.get("dst_side", "next"),
                "src_id": data.get("src_id", ""),
                "folder_name": data.get("folder_name", ""),
                "mode": data.get("mode", "folder"),
            }
            if is_async:
                jid = hub.submit_queued("drop_folder", payload, title=f"Folder: {payload['folder_name'] or 'Playlist'}")
                return JSONResponse({"ok": bool(jid), "job_id": jid, "queue": hub.queue_items, "seq": hub.completed_seq}, status_code=200 if jid else 409, headers=HEADERS)
            error = hub.submit("drop_folder", payload, data.get("revision", ""))
        elif path in ("/transfer","/recover","/cancel","/merge","/sync","/sync_target","/pause","/pause_target","/snapshot","/erase","/accept"):
            if path == "/merge" and data.get("ask_create") == "1" and data.get("allow_library_mix") != "1":
                err_msg = 'Allow creating "Library mix" first.'
                return JSONResponse({"ok": False, "error": err_msg}, status_code=400, headers=HEADERS) if is_async else message(err_msg, 400)
            if is_async and path in ("/sync", "/sync_target", "/transfer", "/merge"):
                if path == "/transfer":
                    arg_val = {"direction": data.get("direction", "forward"), "merge_conflicts": data.get("merge_conflicts") == "1"}
                elif path == "/merge":
                    arg_val = {"side": data.get("side", "active"), "allow_library_mix": data.get("allow_library_mix") == "1"}
                else:
                    arg_val = data.get("rules", "")
                title_map = {"/sync": "Sync library", "/sync_target": "Sync Account 2", "/transfer": "Transfer library", "/merge": "Create Library mix"}
                jid = hub.submit_queued(path[1:], arg_val, title=title_map.get(path, "Task"))
                return JSONResponse({"ok": bool(jid), "job_id": jid, "queue": hub.queue_items, "seq": hub.completed_seq}, status_code=200 if jid else 409, headers=HEADERS)
            if path in ("/snapshot", "/recover", "/erase", "/accept") and role != "admin":
                return message("Admin login required for sensitive actions.", 403)
            if path in ("/erase","/accept") and data.get("decision") != path[1:].upper():
                return message("Type the confirmation word.")
            if path == "/erase":
                pending.clear()
                confirms.clear()
                sessions.clear()
            if path == "/transfer":
                arg_val = {"direction": data.get("direction", "forward"), "merge_conflicts": data.get("merge_conflicts") == "1"}
            elif path == "/merge":
                arg_val = {"side": data.get("side", "active"), "allow_library_mix": data.get("allow_library_mix") == "1"}
            else:
                arg_val = data.get("rules", "")
            error = hub.submit(path[1:], arg_val, None if path == "/erase" else data.get("revision",""))
        else:
            return message("Unknown action.", 404, nav=nav)
        return message(error, 409, nav=nav) if error else go(next_path)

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
    admin_email = os.getenv("SYNC_ADMIN_EMAIL", "").strip().casefold()
    store = sp.MongoState(mongo_uri) if mongo_uri else None
    directory = Path(os.getenv("SYNC_DATA_DIR") or ("/tmp/mixport" if store else "/var/data/mixport"))
    app = build(cid,origin,password,secret,directory,store=store,admin_email=admin_email)
    uvicorn.run(app,host=os.getenv("BIND_HOST","127.0.0.1"),port=int(os.getenv("PORT") or 10000),
                access_log=False,proxy_headers=False)


if __name__ == "__main__":
    main()
