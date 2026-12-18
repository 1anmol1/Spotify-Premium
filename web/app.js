"use strict";
if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("/sw.js", { scope: "/" }).catch(() => {
    const ftr = document.querySelector("footer");
    if (ftr) {
      const msg = document.createElement("p");
      msg.textContent = "Installation support is unavailable. Use this dashboard online.";
      ftr.prepend(msg);
    }
  });
}
const install = document.querySelector("#install");
let offer;
if (install) {
  window.addEventListener("beforeinstallprompt", event => {
    event.preventDefault();
    offer = event;
    install.hidden = false;
  });
  install.onclick = async () => {
    if (!offer) return;
    const prompt = offer;
    offer = null;
    install.hidden = true;
    await prompt.prompt();
  };
  window.addEventListener("appinstalled", () => { install.hidden = true; });
}

function network() {
  const netEl = document.querySelector("#network");
  if (netEl) netEl.hidden = navigator.onLine;
  document.querySelectorAll("form button").forEach(button => button.disabled = !navigator.onLine);
}
network();
window.addEventListener("online", network);
window.addEventListener("offline", network);
window.addEventListener("pageshow", event => {
  if (event.persisted) {
    document.querySelectorAll("form button:disabled").forEach(b => { b.disabled = !navigator.onLine; });
  }
});

// Preserve scroll position across form actions so the page doesn't jump to top
const savedScroll = sessionStorage.getItem("mixport_scroll");
if (savedScroll !== null) {
  sessionStorage.removeItem("mixport_scroll");
  window.scrollTo(0, parseInt(savedScroll, 10) || 0);
}
document.addEventListener("submit", event => {
  if (!navigator.onLine) {
    event.preventDefault();
    return;
  }
  const f = event.target;
  if (f && ((f.classList && f.classList.contains("js-async-form")) || f.querySelector("button.js-async-form")) && bgDock) {
    event.preventDefault();
    if (f.getAttribute("action") === "/transfer" && !f.querySelector('input[name="merge_conflicts"]')) {
      const dir = (f.querySelector('[name="direction"]') && f.querySelector('[name="direction"]').value) || "forward";
      const srcSide = dir === "reverse" ? "next" : "active";
      const dstSide = dir === "reverse" ? "active" : "next";
      const conflicts = findPlaylistNameConflicts(srcSide, dstSide);
      if (conflicts.length && openConflictMergeModal({
        title: `${conflicts.length} playlist name conflict${conflicts.length > 1 ? "s" : ""} found`,
        desc: `These playlists already exist in ${dstSide === "next" ? "Account 2" : "Account 1"}. Merge only new songs into the original playlists without creating duplicates?`,
        visualHtml: `<span><b>${escHtml(conflicts.slice(0, 3).join(", "))}${conflicts.length > 3 ? ` +${conflicts.length - 3} more` : ""}</b></span><span class="audit-arrow">→</span><span><b>Original playlists (new songs only)</b></span>`,
        onConfirm: () => {
          const inp = document.createElement("input");
          inp.type = "hidden";
          inp.name = "merge_conflicts";
          inp.value = "1";
          f.appendChild(inp);
          enqueueFormAction(f, event.submitter);
        },
      })) {
        return;
      }
    }
    enqueueFormAction(f, event.submitter);
    return;
  }
  sessionStorage.setItem("mixport_scroll", String(window.scrollY));
  if (event.submitter) event.submitter.disabled = true;
});

const HEART_SVG = '<svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true"><path d="M12 21.35l-1.45-1.32C5.4 15.36 2 12.28 2 8.5 2 5.42 4.42 3 7.5 3c1.74 0 3.41.81 4.5 2.09C13.09 3.81 14.76 3 16.5 3 19.58 3 22 5.42 22 8.5c0 3.78-3.4 6.86-8.55 11.54L12 21.35z" fill="currentColor"/></svg>';
const NOTE_SVG = '<svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true"><path d="M12 3v10.55A4 4 0 1 0 14 17V7h4V3h-6z" fill="currentColor"/></svg>';

function escHtml(s) {
  return String(s || "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
}

const bgDock = document.querySelector("#bg-queue-dock");
let bgLastSeq = bgDock ? Number(bgDock.dataset.seq || 0) : 0;
let bgPollTimer = null;

function clearXferOverlays() {
  document.querySelectorAll(".pl-group.is-transferring, .pl-group.is-queued").forEach(g => {
    g.classList.remove("is-transferring", "is-queued");
    const ov = g.querySelector(":scope > .pl-xfer-overlay");
    if (ov) ov.remove();
  });
  document.querySelectorAll("tr.track-row.is-transferring").forEach(r => r.classList.remove("is-transferring"));
}

function applyCardOverlay(q) {
  if (!q || (q.status !== "queued" && q.status !== "running")) return;
  const pct = q.status === "running" ? Math.max(8, Number(q.pct) || 12) : 0;
  const labelTxt = q.status === "running" ? `Transferring ${pct}%` : "Queued…";
  const ids = [q.item_id, q.target].filter(x => x && x !== "__liked__");
  ids.forEach(id => {
    document.querySelectorAll(`.pl-group[data-group="${CSS.escape(id)}"]`).forEach(g => {
      g.classList.toggle("is-transferring", q.status === "running");
      g.classList.toggle("is-queued", q.status === "queued");
      let ov = g.querySelector(":scope > .pl-xfer-overlay");
      if (!ov) {
        ov = document.createElement("div");
        ov.className = "pl-xfer-overlay";
        ov.innerHTML = '<div class="pl-xfer-fill"></div><div class="pl-xfer-hud"><span class="pl-xfer-txt"></span>' +
          `<button type="button" class="pill-btn sub bg-undo-btn" data-job-id="${escHtml(q.id)}" data-tip="Undo / Cancel">↶ Undo</button></div>`;
        g.appendChild(ov);
      }
      const fill = ov.querySelector(".pl-xfer-fill");
      const txt = ov.querySelector(".pl-xfer-txt");
      const btn = ov.querySelector(".bg-undo-btn");
      if (fill) fill.style.width = `${pct}%`;
      if (txt) txt.textContent = labelTxt;
      if (btn) btn.dataset.jobId = q.id;
    });
    document.querySelectorAll(`tr.track-row[data-id="${CSS.escape(id)}"]`).forEach(tr => {
      tr.classList.add("is-transferring");
    });
  });
}

function renderBgQueue(queue, statusText, busy) {
  if (!bgDock) return;
  const items = Array.isArray(queue) ? queue : [];
  const latest = items.length ? items[items.length - 1] : null;
  const st = (latest && latest.status) || "";
  const pctTxt = (latest && st === "running") ? `${latest.pct || 0}%` : (st === "queued" ? "Queued" : "");
  const lineMsg = (latest && (st === "running" || st === "queued"))
    ? `${latest.title || "Transfer"} — ${latest.phase || pctTxt}`
    : (statusText || (latest && latest.message) || "");

  bgDock.dataset.busy = busy ? "1" : "0";
  bgDock.hidden = !(busy || lineMsg);

  const stEl = document.querySelector("#bg-status-txt");
  if (stEl) stEl.textContent = lineMsg || "Ready";
  const pctEl = document.querySelector("#bg-pct-pill");
  if (pctEl) pctEl.textContent = pctTxt;
  const undoSlot = document.querySelector("#bg-undo-slot");
  if (undoSlot) {
    undoSlot.innerHTML = (latest && (st === "queued" || latest.undoable))
      ? `<button type="button" class="pill-btn sub bg-undo-btn" data-job-id="${escHtml(latest.id)}" data-tip="${st === "queued" ? "Cancel queued action" : "Undo this transfer"}">↶ Undo</button>`
      : "";
  }
  clearXferOverlays();
  items.forEach(applyCardOverlay);
}
const bgCloseBtn = document.querySelector("#bg-close-btn");
if (bgCloseBtn && bgDock) {
  bgCloseBtn.addEventListener("click", () => { bgDock.hidden = true; });
}

async function refreshLibraryCanvases() {
  if (!shell || !navigator.onLine) return;
  const snapCanvasState = side => {
    const c = shell.querySelector(`[data-canvas="${side}"]`);
    if (!c) return null;
    const plList = c.querySelector(".pl-list");
    const search = c.querySelector(".canvas-search");
    const openGroups = Array.from(c.querySelectorAll(".pl-group.is-open")).map(g => g.dataset.group).filter(Boolean);
    const sel = c.querySelector(".pl-row.is-selected");
    return {
      scroll: plList ? plList.scrollTop : 0,
      searchVal: search ? search.value : "",
      openGroups,
      selectedId: sel ? sel.dataset.toggle : "",
    };
  };
  const prevActive = snapCanvasState("active");
  const prevNext = snapCanvasState("next");
  const selectedGlobal = document.querySelector(".pl-row.is-selected");
  const selSide = selectedGlobal ? selectedGlobal.dataset.side : "";
  const selGroup = selectedGlobal ? selectedGlobal.dataset.toggle : "";

  try {
    const res = await fetch("/library_fragment", { credentials: "same-origin", cache: "no-store" });
    if (!res.ok) return;
    const data = await res.json();
    if (data.rev) {
      document.querySelectorAll('input[name="revision"]').forEach(inp => { inp.value = data.rev; });
    }
    const swapPane = (side, htmlStr, saved) => {
      const cur = shell.querySelector(`[data-canvas="${side}"]`);
      if (!cur || !htmlStr) return;
      const tmp = document.createElement("div");
      tmp.innerHTML = htmlStr;
      const nextEl = tmp.firstElementChild;
      if (!nextEl) return;
      cur.replaceWith(nextEl);
      bindCanvasArea(nextEl);
      if (saved) {
        nextEl.querySelectorAll(".pl-group.is-open").forEach(g => {
          if (!saved.openGroups.includes(g.dataset.group)) g.classList.remove("is-open");
        });
        saved.openGroups.forEach(gid => {
          const g = nextEl.querySelector(`.pl-group[data-group="${CSS.escape(gid)}"]`);
          if (g) {
            g.classList.add("is-open");
            const chev = g.querySelector(":scope > .pl-row .chev");
            if (chev) { chev.textContent = "▾"; chev.setAttribute("aria-expanded", "true"); }
          }
        });
        const srch = nextEl.querySelector(".canvas-search");
        if (srch && saved.searchVal) {
          srch.value = saved.searchVal;
          srch.dispatchEvent(new Event("input"));
        }
        const plList = nextEl.querySelector(".pl-list");
        if (plList) plList.scrollTop = saved.scroll || 0;
      }
    };
    swapPane("active", data.active_html, prevActive);
    swapPane("next", data.next_html, prevNext);
    if (selSide && selGroup) {
      const newSel = shell.querySelector(`.pl-row[data-side="${CSS.escape(selSide)}"][data-toggle="${CSS.escape(selGroup)}"]`);
      if (newSel) openPlaylistInCenter(newSel);
    }
    if (data.audit_html) {
      const oldAudit = document.querySelector("#ai-audit-panel");
      if (oldAudit) {
        const tmpA = document.createElement("div");
        tmpA.innerHTML = data.audit_html;
        const nextAudit = tmpA.firstElementChild;
        if (nextAudit) {
          oldAudit.replaceWith(nextAudit);
          bindAuditPanel(nextAudit);
        }
      }
    }
    renderBgQueue(data.queue, data.status, false);
    if (typeof data.seq === "number") bgLastSeq = data.seq;
  } catch (_) {}
}

function startBgPoller() {
  if (bgPollTimer) return;
  bgPollTimer = setInterval(async () => {
    if (!navigator.onLine) return;
    try {
      const res = await fetch("/status", { credentials: "same-origin", cache: "no-store" });
      if (res.status === 401) {
        clearInterval(bgPollTimer);
        bgPollTimer = null;
        return;
      }
      if (!res.ok) return;
      const data = await res.json();
      const apiPill = document.querySelector("#api-usage-pill");
      if (apiPill && data.api_usage) {
        const u = data.api_usage;
        let pred = u.prediction || "Low usage";
        if (u.status === "limited" && u.cooldown_ts) {
          const localStr = new Date(u.cooldown_ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
          pred = `${pred} · local ${localStr}`;
        }
        apiPill.textContent = `API: ${u.calls_30s || 0}/30s · ${pred}`;
        apiPill.classList.toggle("is-warn", u.status && u.status !== "ok");
      }
      renderBgQueue(data.queue, data.status, data.busy);
      const liveFeed = document.querySelector("#live-feed");
      const bridgeEl = document.querySelector(".dual-canvas .bridge");
      if (bridgeEl) bridgeEl.classList.toggle("is-flowing", Boolean(data.busy));
      if (liveFeed && Array.isArray(data.live) && data.live.length) {
        liveFeed.innerHTML = data.live.slice().reverse().map(item =>
          `<div class="feed-item is-live-add">${item.cover ? `<img class="tcover" src="${escHtml(item.cover)}" alt="">` : '<span class="tcover fallback">♪</span>'}` +
          `<div class="tmeta"><strong>${escHtml(item.song)}</strong><small><span class="live-arrow">→</span> Added to <b>${escHtml(item.playlist)}</b></small></div>` +
          `<span class="genre-pill">${escHtml(item.genre)}</span></div>`
        ).join("");
      }
      if (typeof data.seq === "number" && data.seq > bgLastSeq) {
        bgLastSeq = data.seq;
        await refreshLibraryCanvases();
      }
      if (!data.busy) {
        clearInterval(bgPollTimer);
        bgPollTimer = null;
      }
    } catch (_) {}
  }, 450);
}
if (document.querySelector("#busy")) startBgPoller();

async function enqueueFormAction(formEl, submitter) {
  if (!formEl || !navigator.onLine) return;
  const action = formEl.getAttribute("action") || "";
  const fd = new FormData(formEl);
  if (submitter && submitter.name) fd.set(submitter.name, submitter.value || "");
  const body = new URLSearchParams(fd);
  try {
    const res = await fetch(action, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/x-www-form-urlencoded", "X-Mixport-Async": "1" },
      body,
    });
    if (res.status === 401) {
      window.location.href = "/#signin";
      return;
    }
    if (res.ok) {
      const data = await res.json();
      renderBgQueue(data.queue, "Queued in background — you will see the update in your library soon.", true);
      startBgPoller();
      if (action === "/create_playlist") {
        const inp = formEl.querySelector('input[name="name"]');
        if (inp) inp.value = "";
      }
    }
  } catch (_) {}
}

async function undoJobAction(jobId) {
  if (!jobId || !navigator.onLine) return;
  const csrf = (bgDock && bgDock.dataset.csrf) || (document.querySelector('input[name="nonce"]') && document.querySelector('input[name="nonce"]').value) || "";
  const body = new URLSearchParams({ nonce: csrf, job_id: jobId });
  try {
    const res = await fetch("/undo", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/x-www-form-urlencoded", "X-Mixport-Async": "1" },
      body,
    });
    if (res.ok) {
      const data = await res.json();
      renderBgQueue(data.queue, data.message || "Reverting…", Boolean(data.queued_undo));
      if (typeof data.seq === "number" && data.seq > bgLastSeq) {
        bgLastSeq = data.seq;
        await refreshLibraryCanvases();
      }
      if (data.queued_undo) startBgPoller();
    }
  } catch (_) {}
}
document.addEventListener("click", event => {
  const undoBtn = event.target.closest(".bg-undo-btn");
  if (undoBtn && undoBtn.dataset.jobId) {
    event.stopPropagation();
    undoJobAction(undoBtn.dataset.jobId);
  }
});

// Sidebar Minimize / Maximize (Symmetrical Left & Right Spotify Rails)
const shell = document.querySelector("#spotify-shell");
const bindRailToggle = (btn, cls, key, label) => {
  if (!shell || !btn) return;
  const syncState = collapsed => {
    btn.setAttribute("aria-expanded", collapsed ? "false" : "true");
    btn.setAttribute("data-tip", collapsed ? `Expand ${label} sidebar` : `Minimize ${label} sidebar`);
  };
  if (localStorage.getItem(key) === "1") shell.classList.add(cls);
  syncState(shell.classList.contains(cls));
  btn.addEventListener("click", () => {
    const collapsed = shell.classList.toggle(cls);
    localStorage.setItem(key, collapsed ? "1" : "0");
    syncState(collapsed);
  });
};
bindRailToggle(document.querySelector("#toggle-active"), "is-collapsed-left", "mixport_left", "Account 1");
bindRailToggle(document.querySelector("#toggle-next"), "is-collapsed-right", "mixport_right", "Account 2");

// Center Stage: Playlist Detail & Individual Song Detail + List/Compact Switcher
const centerStage = document.querySelector("#center-stage");
const centerPlView = document.querySelector("#center-playlist-view");
const centerSongView = document.querySelector("#center-song-view");
const csTableHost = document.querySelector("#cs-table-host");
let activeSongCtx = null;

function applyViewMode(mode) {
  if (!centerStage) return;
  centerStage.classList.toggle("is-compact", mode === "compact");
  document.querySelectorAll(".view-mode").forEach(b => {
    const active = b.dataset.mode === mode;
    b.classList.toggle("is-active", active);
    b.classList.toggle("sub", !active);
  });
  localStorage.setItem("mixport_view_mode", mode);
}
applyViewMode(localStorage.getItem("mixport_view_mode") || "list");
document.querySelectorAll(".view-mode").forEach(btn => {
  btn.addEventListener("click", () => applyViewMode(btn.dataset.mode || "list"));
});

function openPlaylistInCenter(row) {
  if (!centerStage || !csTableHost) return;
  const group = row.closest(".pl-group");
  const table = group ? group.querySelector(".inline-inner") : null;
  if (!table) return;
  document.querySelectorAll(".pl-row.is-selected").forEach(r => r.classList.remove("is-selected"));
  row.classList.add("is-selected");
  centerStage.classList.remove("is-song-open");
  if (centerSongView) centerSongView.hidden = true;
  if (centerPlView) centerPlView.hidden = false;

  const title = row.dataset.title || "Playlist";
  const owner = row.dataset.owner || "";
  const count = row.dataset.count || "0";
  const dur = row.dataset.dur || "";
  const owned = row.dataset.owned === "1";
  const pid = row.dataset.toggle || "";
  const side = row.dataset.side || "active";
  const cover = row.dataset.cover || "";

  const csKind = document.querySelector("#cs-kind");
  const csTitle = document.querySelector("#cs-title");
  const csMeta = document.querySelector("#cs-meta");
  const csCover = document.querySelector("#cs-cover");
  const csSyncForm = document.querySelector("#cs-sync-form");
  const renameBtn = document.querySelector("#cs-rename-btn");
  const renameBox = document.querySelector("#cs-rename-box");
  const acctLabel = side === "next" ? "Account 2" : "Account 1";
  if (csKind) csKind.textContent = `${acctLabel} · ` + (pid === "__liked__" ? "Liked Songs" : (owned ? "Private Playlist" : "Playlist"));
  if (csSyncForm) csSyncForm.action = side === "next" ? "/sync_target" : "/sync";
  if (csTitle) csTitle.textContent = title;
  if (csMeta) csMeta.textContent = `${owner} · ${count} songs` + (dur ? `, ${dur}` : "");
  if (csCover) {
    if (pid === "__liked__") csCover.innerHTML = `<span class="heart-tile big-cover" aria-hidden="true">${HEART_SVG}</span>`;
    else if (cover) csCover.innerHTML = `<img src="${escHtml(cover)}" alt="">`;
    else csCover.innerHTML = `<span class="pl-thumb fallback big-cover" aria-hidden="true">${NOTE_SVG}</span>`;
  }
  if (renameBtn) {
    renameBtn.hidden = !(owned && pid && pid !== "__liked__");
    if (renameBox) renameBox.hidden = true;
    const rSide = document.querySelector("#cs-rename-side");
    const rPid = document.querySelector("#cs-rename-pid");
    const rInp = document.querySelector("#cs-rename-input");
    if (rSide) rSide.value = side;
    if (rPid) rPid.value = pid;
    if (rInp) rInp.value = title;
  }
  const csPlayPl = document.querySelector("#cs-play-pl");
  if (csPlayPl) {
    csPlayPl.dataset.playSide = side;
    csPlayPl.dataset.playContext = row.dataset.uri || "";
  }
  const csSort = document.querySelector("#cs-sort");
  if (csSort) csSort.value = "default";
  const dupBanner = document.querySelector("#cs-dup-banner");
  const dupMsg = document.querySelector("#cs-dup-msg");
  const dupAllBtn = document.querySelector("#cs-dedupe-all");
  const dupCount = Number(row.dataset.dupCount || 0);
  const diffUsers = (row.dataset.diffUsers || "").trim();
  if (dupBanner && dupMsg && dupAllBtn) {
    if (dupCount > 0) {
      dupMsg.textContent = diffUsers
        ? `⚠ Same song added by multiple users (${diffUsers}) — ${dupCount} duplicate song(s) found.`
        : `⚠ ${dupCount} duplicate song(s) found in this playlist.`;
      dupAllBtn.hidden = !(owned && pid && pid !== "__liked__");
      dupAllBtn.dataset.dedupeSide = side;
      dupAllBtn.dataset.dedupePid = pid;
      dupBanner.hidden = false;
    } else {
      dupBanner.hidden = true;
    }
  }
  csTableHost.innerHTML = table.innerHTML;
  bindInteractiveRows(csTableHost);
}

const renameBtn = document.querySelector("#cs-rename-btn");
if (renameBtn) {
  renameBtn.addEventListener("click", () => {
    const box = document.querySelector("#cs-rename-box");
    if (box) box.hidden = !box.hidden;
  });
}

function openSongDetail(tr) {
  if (!centerStage || !centerSongView) return;
  activeSongCtx = {
    side: tr.dataset.side || "active",
    id: tr.dataset.id || "",
    name: tr.dataset.name || "Song",
    artists: tr.dataset.artists || tr.dataset.artist || "",
    album: tr.dataset.album || "",
    dur: tr.dataset.dur || "",
    cover: tr.dataset.cover || "",
    dup: tr.dataset.dup === "1",
    owned: tr.dataset.owned === "1",
    listId: tr.dataset.listId || "",
  };
  centerStage.classList.add("is-song-open");
  if (centerPlView) centerPlView.hidden = true;
  centerSongView.hidden = false;

  const sdCover = document.querySelector("#sd-cover");
  const sdTitle = document.querySelector("#sd-title");
  const sdMeta = document.querySelector("#sd-meta");
  const sdArtists = document.querySelector("#sd-artist-list");
  const sdDedupe = document.querySelector("#sd-dedupe");
  if (sdCover) {
    sdCover.innerHTML = activeSongCtx.cover
      ? `<img src="${escHtml(activeSongCtx.cover)}" alt="">`
      : `<span class="tcover fallback big-cover" aria-hidden="true">${NOTE_SVG}</span>`;
  }
  if (sdTitle) sdTitle.textContent = activeSongCtx.name;
  if (sdMeta) sdMeta.textContent = [activeSongCtx.artists, activeSongCtx.album, activeSongCtx.dur].filter(Boolean).join(" · ");
  if (sdArtists) {
    sdArtists.innerHTML = activeSongCtx.artists.split(",").map(a => a.trim()).filter(Boolean)
      .map(a => `<div class="artist-pill"><span class="tcover fallback">${NOTE_SVG}</span><span>${escHtml(a)}</span></div>`).join("");
  }
  if (sdDedupe) sdDedupe.hidden = !(activeSongCtx.dup && activeSongCtx.owned);
  const moveLikedBtn = document.querySelector("#sd-move-liked");
  if (moveLikedBtn) {
    moveLikedBtn.textContent = activeSongCtx.side === "next" ? "♥ Save to Old Liked" : "♥ Save to New Liked";
  }
  const sdOpen = document.querySelector("#sd-open-spotify");
  if (sdOpen) {
    const parts = (activeSongCtx.id || "").split(":");
    sdOpen.href = (parts.length === 3 && parts[0] === "spotify")
      ? `https://open.spotify.com/${parts[1]}/${parts[2]}`
      : "https://open.spotify.com/";
  }
}

const backPlBtn = document.querySelector("#cs-back-pl");
if (backPlBtn) {
  backPlBtn.addEventListener("click", () => {
    if (centerStage) centerStage.classList.remove("is-song-open");
    if (centerSongView) centerSongView.hidden = true;
    if (centerPlView) centerPlView.hidden = false;
  });
}

// Bidirectional Drag & Drop + Background Queue + Song Detail + Dedupe actions
const moveForm = document.querySelector("#move-form");
const dedupeForm = document.querySelector("#dedupe-form");
const conflictModal = document.querySelector("#conflict-merge-modal");
let pendingConflictConfirm = null;
let pendingConflictAlt = null;

const FEEL_GROUPS = [
  ["bollywood", "hindi", "arijit singh", "shreya ghoshal", "pritam", "sachin-jigar", "badshah", "amit trivedi", "sonu nigam", "jubin nautiyal", "atif aslam", "romantic"],
  ["punjabi", "diljit dosanjh", "karan aujla", "ap dhillon", "sidhu moose wala", "shubh", "guru randhawa", "talwiinder"],
  ["rap", "hip hop", "hip-hop", "divine", "eminem", "drake", "kendrick lamar", "travis scott", "kanye west", "kr$na", "seedhe maut", "raftaar"],
  ["phonk", "montagem", "slowed", "reverb", "drift", "gym", "workout", "tokyophile", "brazilian"],
  ["chill", "lofi", "lo-fi", "sad", "acoustic", "indie", "ambient"],
  ["pop", "taylor swift", "justin bieber", "dua lipa", "the weeknd", "ariana grande", "ed sheeran"],
  ["party", "dance", "edm", "club", "dj"],
];

function extractFeelTokens(text) {
  const low = String(text || "").toLowerCase();
  const feels = new Set();
  for (const grp of FEEL_GROUPS) {
    if (grp.some(kw => low.includes(kw))) feels.add(grp[0]);
  }
  return feels;
}

function findSimilarFeelPlaylist(targetSide, songRow, srcList) {
  if (!songRow || !targetSide) return null;
  const trackUri = songRow.dataset.id || "";
  const songTitle = songRow.dataset.name || "Song";
  const songArtistsRaw = songRow.dataset.artists || songRow.dataset.artist || "";
  const songArtists = new Set(songArtistsRaw.split(",").map(s => s.trim().toLowerCase()).filter(Boolean));
  const songAlbum = (songRow.dataset.album || "").trim().toLowerCase();
  const srcPlRow = srcList && srcList !== "__liked__"
    ? document.querySelector(`.pl-row[data-side="${CSS.escape(songRow.dataset.side || "")}"][data-id="${CSS.escape(srcList)}"]`)
    : null;
  const srcPlTitle = (srcPlRow && srcPlRow.dataset.title) || "";
  const songFeels = extractFeelTokens(`${songTitle} ${songArtistsRaw} ${songAlbum} ${srcPlTitle}`);

  let best = null;
  document.querySelectorAll(`.pl-group[data-side="${CSS.escape(targetSide)}"]`).forEach(grp => {
    const row = grp.querySelector('.pl-row[data-kind="playlist"]');
    if (!row || row.dataset.owned !== "1") return;
    const pid = row.dataset.id || "";
    const plTitle = row.dataset.title || "";
    if (!pid || !plTitle) return;
    const tracks = grp.querySelectorAll("tr.track-row");
    let alreadyIn = false;
    const sharedArtists = new Set();
    let sharedAlbum = false;
    const plTextParts = [plTitle];
    tracks.forEach(tr => {
      if (trackUri && tr.dataset.id === trackUri) alreadyIn = true;
      const trArtists = (tr.dataset.artists || tr.dataset.artist || "").split(",").map(s => s.trim().toLowerCase()).filter(Boolean);
      trArtists.forEach(a => { if (songArtists.has(a)) sharedArtists.add(a); });
      if (songAlbum && (tr.dataset.album || "").trim().toLowerCase() === songAlbum) sharedAlbum = true;
      plTextParts.push(tr.dataset.name || "", tr.dataset.artists || "");
    });
    if (alreadyIn) return;

    const plFeels = extractFeelTokens(plTextParts.join(" "));
    const sharedFeels = [...songFeels].filter(f => plFeels.has(f));
    let score = (sharedArtists.size * 4) + (sharedFeels.length * 3) + (sharedAlbum ? 2 : 0);
    if (score < 3) return;
    const reason = sharedArtists.size
      ? `Same artist (${[...sharedArtists].slice(0, 2).join(", ")})`
      : (sharedFeels.length ? `Similar ${sharedFeels[0]} feel` : "Similar album vibe");
    if (!best || score > best.score) {
      best = { pid, title: plTitle, count: row.dataset.count || String(tracks.length), score, reason };
    }
  });
  return best;
}

function findMatchingPlaylistRow(side, title) {
  const norm = String(title || "").trim().toLowerCase();
  if (!norm) return null;
  const rows = document.querySelectorAll(`.pl-row[data-side="${CSS.escape(side)}"][data-kind="playlist"]`);
  for (const row of rows) {
    if (String(row.dataset.title || "").trim().toLowerCase() === norm) return row;
  }
  return null;
}

function findPlaylistNameConflicts(srcSide, dstSide) {
  const dstNames = new Set();
  document.querySelectorAll(`.pl-row[data-side="${CSS.escape(dstSide)}"][data-kind="playlist"]`).forEach(row => {
    const n = String(row.dataset.title || "").trim().toLowerCase();
    if (n) dstNames.add(n);
  });
  const conflicts = [];
  document.querySelectorAll(`.pl-row[data-side="${CSS.escape(srcSide)}"][data-kind="playlist"]`).forEach(row => {
    const raw = String(row.dataset.title || "").trim();
    if (raw && dstNames.has(raw.toLowerCase())) conflicts.push(raw);
  });
  return conflicts;
}

function openConflictMergeModal(opts) {
  if (!conflictModal) return false;
  const badgeEl = document.querySelector("#cfm-badge");
  const tEl = document.querySelector("#cfm-title");
  const dEl = document.querySelector("#cfm-desc");
  const vEl = document.querySelector("#cfm-visual");
  const mergeBtn = document.querySelector("#cfm-merge-btn");
  const altBtn = document.querySelector("#cfm-alt-btn");
  if (badgeEl) {
    badgeEl.textContent = opts.badge || "CONFLICT";
    badgeEl.className = `audit-sev ${opts.badgeClass || "sev-dup"}`;
  }
  if (tEl) tEl.textContent = opts.title || "Same playlist name found";
  if (dEl) dEl.textContent = opts.desc || "";
  if (vEl) vEl.innerHTML = opts.visualHtml || "";
  if (mergeBtn) mergeBtn.textContent = opts.confirmLabel || "Merge new songs only";
  if (altBtn) {
    altBtn.hidden = !opts.onAlt;
    altBtn.textContent = opts.altLabel || "Save to Liked Songs instead";
  }
  pendingConflictConfirm = typeof opts.onConfirm === "function" ? opts.onConfirm : null;
  pendingConflictAlt = typeof opts.onAlt === "function" ? opts.onAlt : null;
  conflictModal.hidden = false;
  return true;
}

if (conflictModal) {
  const cfmMerge = document.querySelector("#cfm-merge-btn");
  const cfmAlt = document.querySelector("#cfm-alt-btn");
  const cfmCancel = document.querySelector("#cfm-cancel-btn");
  if (cfmCancel) cfmCancel.addEventListener("click", () => { pendingConflictConfirm = null; pendingConflictAlt = null; conflictModal.hidden = true; });
  if (cfmMerge) cfmMerge.addEventListener("click", () => {
    const cb = pendingConflictConfirm;
    pendingConflictConfirm = null;
    pendingConflictAlt = null;
    conflictModal.hidden = true;
    if (cb) cb();
  });
  if (cfmAlt) cfmAlt.addEventListener("click", () => {
    const cb = pendingConflictAlt;
    pendingConflictConfirm = null;
    pendingConflictAlt = null;
    conflictModal.hidden = true;
    if (cb) cb();
  });
}

async function submitMove(srcSide, kind, id, targetPid, dstSide, srcList, opts) {
  if (!moveForm || !navigator.onLine || !kind || !id) return;
  const targetSide = dstSide || (srcSide === "active" ? "next" : "active");
  const direction = (srcSide === targetSide)
    ? (srcSide === "next" ? "same_next" : "same_active")
    : (srcSide === "next" ? "reverse" : "forward");
  const srcRow = document.querySelector(`.pl-row[data-side="${CSS.escape(srcSide)}"][data-id="${CSS.escape(id)}"], tr.track-row[data-side="${CSS.escape(srcSide)}"][data-id="${CSS.escape(id)}"]`);
  const itemTitle = (srcRow && (srcRow.dataset.title || srcRow.dataset.name)) || (kind === "playlist" ? "Playlist" : "Track");
  const already = Boolean(srcRow && srcRow.dataset.transferred === "1");
  if (kind === "track" && (!targetPid || targetPid === "__liked__") && !(opts && opts.skipSimilarAsk)) {
    const sim = findSimilarFeelPlaylist(targetSide, srcRow, srcList);
    if (sim && openConflictMergeModal({
      badge: "SIMILAR FEEL",
      badgeClass: "sev-genre",
      title: `Merge "${itemTitle}" into "${sim.title}"?`,
      desc: `Existing playlist "${sim.title}" already has songs with a similar feel (${sim.reason}). Merge this song into "${sim.title}" instead of Liked Songs?`,
      visualHtml: `<span><b>${escHtml(itemTitle)}</b></span><span class="audit-arrow">→</span><span><b>${escHtml(sim.title)}</b> (${escHtml(sim.count)} songs · ${escHtml(sim.reason)})</span>`,
      confirmLabel: `Merge into "${sim.title}"`,
      altLabel: "Save to Liked Songs instead",
      onConfirm: () => submitMove(srcSide, kind, id, sim.pid, targetSide, srcList, { skipSimilarAsk: true }),
      onAlt: () => submitMove(srcSide, kind, id, targetPid || "__liked__", targetSide, srcList, { skipSimilarAsk: true }),
    })) {
      return;
    }
  }
  if (kind === "playlist" && srcSide !== targetSide && !(opts && opts.mergeExisting)) {
    const matchRow = findMatchingPlaylistRow(targetSide, itemTitle);
    if (matchRow) {
      const dstLabel = targetSide === "next" ? "Account 2" : "Account 1";
      const dstTitle = matchRow.dataset.title || itemTitle;
      const dstCount = matchRow.dataset.count || "0";
      if (openConflictMergeModal({
        title: `Playlist "${itemTitle}" already exists in ${dstLabel}`,
        desc: `Merge only new songs from "${itemTitle}" into the existing "${dstTitle}" (${dstCount} songs) without adding a duplicate playlist?`,
        visualHtml: `<span><b>${escHtml(itemTitle)}</b></span><span class="audit-arrow">→</span><span><b>${escHtml(dstTitle)}</b> (${escHtml(dstCount)} songs · new songs only)</span>`,
        onConfirm: () => submitMove(srcSide, kind, id, matchRow.dataset.id || targetPid, dstSide, srcList, { mergeExisting: true }),
      })) {
        return;
      }
    }
  }
  const csrf = (moveForm.querySelector('[name="nonce"]') && moveForm.querySelector('[name="nonce"]').value) || (bgDock && bgDock.dataset.csrf) || "";
  const rev = (moveForm.querySelector('[name="revision"]') && moveForm.querySelector('[name="revision"]').value) || "";
  const body = new URLSearchParams({
    nonce: csrf,
    revision: rev,
    direction,
    kind,
    id,
    src_list: srcList || "",
    target: targetPid || "__liked__",
    title: itemTitle,
    merge_existing: (opts && opts.mergeExisting) ? "1" : "",
  });
  try {
    const res = await fetch("/move", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/x-www-form-urlencoded", "X-Mixport-Async": "1" },
      body,
    });
    if (res.ok) {
      const data = await res.json();
      const note = already
        ? `${itemTitle} already transferred — checking duplicates…`
        : `Queued ${itemTitle}…`;
      renderBgQueue(data.queue, note, true);
      startBgPoller();
    }
  } catch (_) {}
}

async function submitDedupeAsync(side, pid, uri) {
  if (!dedupeForm || !navigator.onLine) return;
  const csrf = (dedupeForm.querySelector('[name="nonce"]') && dedupeForm.querySelector('[name="nonce"]').value) || (bgDock && bgDock.dataset.csrf) || "";
  const rev = (dedupeForm.querySelector('[name="revision"]') && dedupeForm.querySelector('[name="revision"]').value) || "";
  const body = new URLSearchParams({ nonce: csrf, revision: rev, side: side || "active", pid: pid || "", uri: uri || "" });
  try {
    const res = await fetch("/dedupe_playlist", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/x-www-form-urlencoded", "X-Mixport-Async": "1" },
      body,
    });
    if (res.ok) {
      const data = await res.json();
      renderBgQueue(data.queue, "Queued duplicate cleanup…", true);
      startBgPoller();
    }
  } catch (_) {}
}

let dragData = null;
function bindInteractiveRows(root) {
  root.querySelectorAll('[draggable="true"][data-kind]').forEach(el => {
    el.addEventListener("dragstart", event => {
      dragData = { side: el.dataset.side, kind: el.dataset.kind, id: el.dataset.id, listId: el.dataset.listId || "" };
      el.classList.add("is-dragging");
      event.dataTransfer.setData("text/plain", JSON.stringify(dragData));
    });
    el.addEventListener("dragend", () => {
      el.classList.remove("is-dragging");
      dragData = null;
      document.querySelectorAll(".is-over").forEach(x => x.classList.remove("is-over"));
    });
  });
  root.querySelectorAll("tr.track-row").forEach(tr => {
    tr.addEventListener("click", event => {
      if (event.target.closest("button")) return;
      openSongDetail(tr);
    });
  });
  root.querySelectorAll(".mini-move").forEach(btn => {
    btn.addEventListener("click", event => {
      event.stopPropagation();
      const srcSide = btn.dataset.moveSide;
      const dstSide = srcSide === "active" ? "next" : "active";
      const dstCanvas = document.querySelector(`[data-canvas="${dstSide}"]`);
      const openGroup = dstCanvas ? dstCanvas.querySelector(".pl-group.is-open .pl-row") : null;
      const targetPid = btn.dataset.moveKind === "track"
        ? ((openGroup && openGroup.dataset.dropTarget) || "__liked__")
        : "";
      submitMove(srcSide, btn.dataset.moveKind, btn.dataset.moveId, targetPid);
    });
  });
  root.querySelectorAll(".mini-play").forEach(btn => {
    btn.addEventListener("click", event => {
      event.stopPropagation();
      const side = btn.dataset.playSide || "active";
      const uri = btn.dataset.playUri || "";
      if (uri) sendPlayerCmd(side, "play_track", { uri });
    });
  });
  root.querySelectorAll(".mini-queue").forEach(btn => {
    btn.addEventListener("click", event => {
      event.stopPropagation();
      const side = btn.dataset.playSide || "active";
      const uri = btn.dataset.queueUri || "";
      if (uri) sendPlayerCmd(side, "queue", { uri });
    });
  });
  root.querySelectorAll(".mini-dedupe").forEach(btn => {
    btn.addEventListener("click", event => {
      event.stopPropagation();
      submitDedupeAsync(btn.dataset.dedupeSide || "active", btn.dataset.dedupePid || "", btn.dataset.dedupeUri || "");
    });
  });
}

const canDropOnZone = zone => {
  if (!dragData) return false;
  if (dragData.side !== zone.dataset.dropSide) return true;
  if (dragData.kind === "playlist" && zone.classList.contains("pl-row") && zone.dataset.kind === "playlist") {
    return Boolean(zone.dataset.id && zone.dataset.id !== dragData.id);
  }
  return Boolean(
    !zone.classList.contains("canvas")
    && dragData.kind === "track"
    && zone.dataset.dropTarget
    && zone.dataset.dropTarget !== dragData.listId
  );
};

const folderModal = document.querySelector("#folder-drop-modal");
let pendingFolderDrop = null;

function suggestFolderName(srcTitle, dstTitle) {
  const txt = `${srcTitle} ${dstTitle}`.toLowerCase();
  const pairs = [
    ["gym", "Workout"], ["workout", "Workout"], ["fitness", "Workout"],
    ["phonk", "Phonk"], ["chill", "Chill"], ["lofi", "Lofi"], ["lo-fi", "Lofi"],
    ["bollywood", "Bollywood"], ["hindi", "Bollywood"], ["punjabi", "Punjabi"],
    ["sad", "Sad"], ["romantic", "Romantic"], ["love", "Romantic"],
    ["party", "Party"], ["rap", "Rap"], ["pop", "Pop"], ["rock", "Rock"], ["indie", "Indie"],
  ];
  for (const [kw, label] of pairs) {
    if (txt.includes(kw)) return label;
  }
  const cleanDst = String(dstTitle || "").split(" · ")[0].trim();
  return cleanDst && cleanDst.length <= 24 ? cleanDst : "Generes";
}

function openFolderDropPrompt(data, zone) {
  if (!folderModal) return false;
  const srcRow = document.querySelector(`.pl-row[data-side="${CSS.escape(data.side)}"][data-id="${CSS.escape(data.id)}"]`);
  const srcTitle = (srcRow && srcRow.dataset.title) || "Playlist";
  const dstTitle = zone.dataset.title || "Target Playlist";
  const aiGuess = suggestFolderName(srcTitle, dstTitle);
  pendingFolderDrop = {
    srcSide: data.side,
    dstSide: zone.dataset.dropSide,
    srcId: data.id,
    srcTitle,
    dstTitle,
    aiGuess,
  };
  const vis = document.querySelector("#fdm-visual");
  const inp = document.querySelector("#fdm-name");
  const hint = document.querySelector("#fdm-ai-hint");
  if (vis) vis.innerHTML = `<span><b>${escHtml(srcTitle)}</b></span><span class="audit-arrow">→</span><span><b>${escHtml(dstTitle)}</b></span>`;
  if (inp) inp.value = aiGuess;
  if (hint) hint.textContent = `AI suggestion: ${aiGuess}`;
  folderModal.hidden = false;
  if (inp) inp.focus();
  return true;
}

if (folderModal) {
  const aiBtn = document.querySelector("#fdm-ai-btn");
  const createBtn = document.querySelector("#fdm-create-btn");
  const mergeBtn = document.querySelector("#fdm-merge-btn");
  const cancelBtn = document.querySelector("#fdm-cancel-btn");
  const nameInp = document.querySelector("#fdm-name");
  if (aiBtn) aiBtn.addEventListener("click", () => { if (pendingFolderDrop && nameInp) nameInp.value = pendingFolderDrop.aiGuess; });
  if (cancelBtn) cancelBtn.addEventListener("click", () => { pendingFolderDrop = null; folderModal.hidden = true; });
  const runFolderDrop = async mode => {
    if (!pendingFolderDrop || !navigator.onLine) return;
    const fname = (nameInp && nameInp.value.trim()) || pendingFolderDrop.aiGuess || "Generes";
    const info = pendingFolderDrop;
    pendingFolderDrop = null;
    folderModal.hidden = true;
    const csrf = (bgDock && bgDock.dataset.csrf) || (document.querySelector('input[name="nonce"]') && document.querySelector('input[name="nonce"]').value) || "";
    const body = new URLSearchParams({
      nonce: csrf,
      src_side: info.srcSide,
      dst_side: info.dstSide,
      src_id: info.srcId,
      folder_name: fname,
      mode,
    });
    try {
      const res = await fetch("/drop_folder", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/x-www-form-urlencoded", "X-Mixport-Async": "1" },
        body,
      });
      if (res.ok) {
        const d = await res.json();
        renderBgQueue(d.queue, mode === "folder" ? `Creating folder '${fname}'…` : `Transferring '${info.srcTitle}'…`, true);
        startBgPoller();
      }
    } catch (_) {}
  };
  if (createBtn) createBtn.addEventListener("click", () => runFolderDrop("folder"));
  if (mergeBtn) mergeBtn.addEventListener("click", () => runFolderDrop("merge"));
}

function bindDropZones(root) {
  const zones = [];
  if (root.matches && root.matches("[data-drop-side]")) zones.push(root);
  root.querySelectorAll("[data-drop-side]").forEach(z => zones.push(z));
  zones.forEach(zone => {
    zone.addEventListener("dragover", event => {
      if (!canDropOnZone(zone)) return;
      event.preventDefault();
      event.stopPropagation();
      zone.classList.add("is-over");
    });
    zone.addEventListener("dragleave", () => zone.classList.remove("is-over"));
    zone.addEventListener("drop", event => {
      if (!canDropOnZone(zone)) return;
      event.preventDefault();
      event.stopPropagation();
      zone.classList.remove("is-over");
      if (dragData.kind === "playlist" && zone.classList.contains("pl-row") && zone.dataset.kind === "playlist") {
        if (openFolderDropPrompt(dragData, zone)) return;
      }
      const targetPid = dragData.kind === "track"
        ? ((zone.dataset.dropTarget === "__new_playlist__" ? "__liked__" : zone.dataset.dropTarget) || "__liked__")
        : "";
      submitMove(dragData.side, dragData.kind, dragData.id, targetPid, zone.dataset.dropSide, dragData.listId);
    });
  });
}

function bindCanvasArea(root) {
  if (!root) return;
  bindRailToggle(root.querySelector("#toggle-active"), "is-collapsed-left", "mixport_left", "Account 1");
  bindRailToggle(root.querySelector("#toggle-next"), "is-collapsed-right", "mixport_right", "Account 2");
  root.querySelectorAll(".toggle-create").forEach(btn => {
    btn.addEventListener("click", () => {
      const side = btn.dataset.side;
      if (shell) {
        const cls = side === "next" ? "is-collapsed-right" : "is-collapsed-left";
        if (shell.classList.contains(cls)) {
          shell.classList.remove(cls);
          localStorage.setItem(side === "next" ? "mixport_right" : "mixport_left", "0");
          const toggleBtn = document.querySelector(`#toggle-${side}`);
          if (toggleBtn) toggleBtn.setAttribute("aria-expanded", "true");
        }
      }
      const box = document.querySelector(`[data-create-box="${side}"]`);
      if (box) {
        box.hidden = !box.hidden;
        const inp = box.querySelector('input[name="name"]');
        if (!box.hidden && inp) inp.focus();
      }
    });
  });
  root.querySelectorAll(".pl-row[data-toggle]").forEach(row => {
    row.addEventListener("click", event => {
      if (event.target.closest(".mini-move")) return;
      if (row.dataset.openCenter === "1" && window.innerWidth >= 1080) {
        openPlaylistInCenter(row);
        return;
      }
      const group = row.closest(".pl-group");
      if (!group) return;
      const open = group.classList.toggle("is-open");
      const chev = row.querySelector(".chev");
      if (chev) {
        chev.textContent = open ? "▾" : "▸";
        chev.setAttribute("aria-expanded", open ? "true" : "false");
      }
      if (row.dataset.openCenter === "1") openPlaylistInCenter(row);
    });
  });
  root.querySelectorAll(".canvas-search").forEach(input => {
    input.addEventListener("input", () => {
      const q = input.value.trim().toLowerCase();
      const canvas = document.querySelector(`[data-canvas="${input.dataset.side}"]`);
      if (!canvas) return;
      canvas.querySelectorAll(".pl-group").forEach(group => {
        const row = group.querySelector(".pl-row");
        const plMatch = !q || (row && row.dataset.search && row.dataset.search.includes(q));
        let trackHits = 0;
        group.querySelectorAll("tr.track-row[data-search]").forEach(tr => {
          const hit = !q || tr.dataset.search.includes(q);
          tr.hidden = !hit;
          if (hit) trackHits++;
        });
        group.hidden = Boolean(q) && !plMatch && trackHits === 0;
        if (q && trackHits > 0 && !group.classList.contains("is-open")) {
          group.classList.add("is-open");
          const chev = group.querySelector(".chev");
          if (chev) chev.textContent = "▾";
        }
        if (q && !group.hidden) {
          const parentFolder = group.parentElement && group.parentElement.closest(".folder-group");
          if (parentFolder) {
            parentFolder.hidden = false;
            parentFolder.classList.add("is-open");
            const fc = parentFolder.querySelector(":scope > .pl-row .chev");
            if (fc) fc.textContent = "▾";
          }
        }
      });
    });
  });
  bindInteractiveRows(root);
  bindDropZones(root);
}
bindCanvasArea(document);
document.querySelectorAll("details.acc-panel").forEach(det => {
  det.addEventListener("toggle", () => {
    const arrow = det.querySelector("summary .sum-arrow");
    if (arrow) arrow.textContent = det.open ? "▾" : "▸";
  });
});

const sdMoveLiked = document.querySelector("#sd-move-liked");
if (sdMoveLiked) {
  sdMoveLiked.addEventListener("click", () => {
    if (activeSongCtx) submitMove(activeSongCtx.side, "track", activeSongCtx.id, "__liked__");
  });
}
const sdAddPl = document.querySelector("#sd-add-pl");
if (sdAddPl) {
  sdAddPl.addEventListener("click", () => {
    const sel = document.querySelector("#sd-pl-select");
    if (activeSongCtx && sel) submitMove(activeSongCtx.side, "track", activeSongCtx.id, sel.value || "__liked__", activeSongCtx.side, activeSongCtx.listId);
  });
}
const sdDedupe = document.querySelector("#sd-dedupe");
if (sdDedupe) {
  sdDedupe.addEventListener("click", () => {
    if (!activeSongCtx) return;
    submitDedupeAsync(activeSongCtx.side, activeSongCtx.listId, activeSongCtx.id);
  });
}

// Two-step Spotify-style login enhancement (non-JS clients still see both fields)
const loginForm = document.querySelector("#login-form");
if (loginForm) {
  const stepEmail = document.querySelector("#auth-step-email");
  const stepPass = document.querySelector("#auth-step-pass");
  const btnContinue = document.querySelector("#auth-continue");
  const btnChange = document.querySelector("#auth-change-email");
  const emailBar = document.querySelector("#auth-email-bar");
  const emailShown = document.querySelector("#auth-email-shown");
  const emailErr = document.querySelector("#auth-email-err");
  const emailInput = document.querySelector("#login-email");
  const passInput = document.querySelector("#login-password");
  const submitBtn = document.querySelector("#auth-submit");
  if (stepEmail && stepPass && btnContinue && emailInput && passInput) {
    const hasErr = loginForm.dataset.hasErr === "1";
    btnContinue.hidden = false;
    stepPass.hidden = !hasErr;
    if (hasErr && emailInput.value.trim()) {
      stepEmail.hidden = true;
      if (emailBar && emailShown) {
        emailShown.textContent = emailInput.value.trim();
        emailBar.hidden = false;
      }
      if (submitBtn) submitBtn.textContent = "Log in";
    }
    const goToPassword = () => {
      const val = emailInput.value.trim();
      const reqEmail = loginForm.dataset.requireEmail === "1";
      if (emailErr) { emailErr.hidden = true; emailErr.textContent = ""; }
      if ((reqEmail && !val) || (val && !val.includes("@"))) {
        if (emailErr) {
          emailErr.textContent = "Enter a valid email address.";
          emailErr.hidden = false;
        }
        emailInput.focus();
        return;
      }
      stepEmail.hidden = true;
      stepPass.hidden = false;
      if (emailBar && emailShown) {
        emailShown.textContent = val || "Initial Admin";
        emailBar.hidden = false;
      }
      if (submitBtn) submitBtn.textContent = "Log in";
      passInput.focus();
    };
    btnContinue.addEventListener("click", goToPassword);
    emailInput.addEventListener("keydown", event => {
      if (event.key === "Enter") {
        event.preventDefault();
        goToPassword();
      }
    });
    if (btnChange) {
      btnChange.addEventListener("click", () => {
        stepPass.hidden = true;
        stepEmail.hidden = false;
        if (emailBar) emailBar.hidden = true;
        emailInput.focus();
      });
    }
    loginForm.addEventListener("submit", event => {
      if (stepPass.hidden) {
        event.preventDefault();
        goToPassword();
      }
    });
  }
}

document.addEventListener("click", event => {
  const btn = event.target.closest(".js-toggle-pw, #auth-toggle-pw");
  if (!btn) return;
  const wrap = btn.closest(".auth-pass-wrap");
  const inp = wrap && wrap.querySelector("input");
  if (!inp) return;
  const show = inp.type === "password";
  inp.type = show ? "text" : "password";
  btn.setAttribute("aria-label", show ? "Hide password" : "Show password");
  btn.setAttribute("data-tip", show ? "Hide password" : "Show password");
});

// Long-hold tooltips clamped strictly inside the viewport
(() => {
  const tipEl = document.createElement("div");
  tipEl.id = "mixport-tip";
  tipEl.className = "mx-tip";
  tipEl.setAttribute("role", "tooltip");
  tipEl.hidden = true;
  document.body.appendChild(tipEl);

  let holdTimer = 0;
  let fadeTimer = 0;
  let activeTarget = null;
  let startX = 0;
  let startY = 0;
  let suppressClickUntil = 0;

  const clearTimers = () => {
    if (holdTimer) { clearTimeout(holdTimer); holdTimer = 0; }
    if (fadeTimer) { clearTimeout(fadeTimer); fadeTimer = 0; }
  };

  const hideTip = () => {
    clearTimers();
    activeTarget = null;
    tipEl.classList.remove("is-open");
    tipEl.hidden = true;
  };

  const showTip = el => {
    if (!el || !document.contains(el)) return;
    const text = (el.getAttribute("data-tip") || "").trim();
    if (!text) return;
    activeTarget = el;
    tipEl.textContent = text;
    tipEl.style.left = "0px";
    tipEl.style.top = "0px";
    tipEl.style.visibility = "hidden";
    tipEl.hidden = false;
    tipEl.classList.remove("is-open");

    const pad = 10;
    const vw = document.documentElement.clientWidth || window.innerWidth;
    const vh = document.documentElement.clientHeight || window.innerHeight;
    const tr = el.getBoundingClientRect();
    const br = tipEl.getBoundingClientRect();

    let left = tr.left + tr.width / 2 - br.width / 2;
    left = Math.max(pad, Math.min(left, vw - br.width - pad));

    let top = tr.top - br.height - 8;
    if (top < pad) top = tr.bottom + 8;
    top = Math.max(pad, Math.min(top, vh - br.height - pad));

    tipEl.style.left = `${Math.round(left)}px`;
    tipEl.style.top = `${Math.round(top)}px`;
    tipEl.style.visibility = "";
    requestAnimationFrame(() => {
      if (activeTarget === el) tipEl.classList.add("is-open");
    });
  };

  const getTipTarget = node => (node && node.closest ? node.closest("[data-tip]") : null);

  document.addEventListener("pointerover", event => {
    if (event.pointerType && event.pointerType !== "mouse") return;
    const el = getTipTarget(event.target);
    if (!el) return;
    if (event.relatedTarget && el.contains(event.relatedTarget)) return;
    hideTip();
    activeTarget = el;
    holdTimer = setTimeout(() => {
      holdTimer = 0;
      if (activeTarget === el) showTip(el);
    }, 650);
  });

  document.addEventListener("pointerout", event => {
    if (!activeTarget) return;
    if (event.pointerType && event.pointerType !== "mouse") return;
    if (event.relatedTarget && activeTarget.contains(event.relatedTarget)) return;
    hideTip();
  });

  document.addEventListener("pointerdown", event => {
    if (event.pointerType === "mouse") {
      hideTip();
      return;
    }
    const el = getTipTarget(event.target);
    hideTip();
    if (!el) return;
    activeTarget = el;
    startX = event.clientX;
    startY = event.clientY;
    holdTimer = setTimeout(() => {
      holdTimer = 0;
      if (activeTarget === el) {
        suppressClickUntil = Date.now() + 700;
        showTip(el);
      }
    }, 550);
  }, { passive: true });

  document.addEventListener("pointermove", event => {
    if (!holdTimer || event.pointerType === "mouse") return;
    if (Math.hypot(event.clientX - startX, event.clientY - startY) > 10) hideTip();
  }, { passive: true });

  const endTouch = () => {
    if (holdTimer) { clearTimeout(holdTimer); holdTimer = 0; }
    if (!tipEl.hidden) {
      fadeTimer = setTimeout(hideTip, 1600);
    }
  };
  document.addEventListener("pointerup", endTouch, { passive: true });
  document.addEventListener("pointercancel", hideTip, { passive: true });

  document.addEventListener("click", event => {
    if (Date.now() < suppressClickUntil) {
      event.preventDefault();
      event.stopPropagation();
      suppressClickUntil = 0;
    }
  }, true);

  window.addEventListener("scroll", hideTip, { capture: true, passive: true });
  window.addEventListener("resize", hideTip, { passive: true });
  document.addEventListener("keydown", event => {
    if (event.key === "Escape") hideTip();
  });
})();

// Center Stage Sort & Export CSV + Spotify Connect Player Dock
const csSortEl = document.querySelector("#cs-sort");
if (csSortEl && csTableHost) {
  csSortEl.addEventListener("change", () => {
    const tbody = csTableHost.querySelector("tbody");
    if (!tbody) return;
    const rows = Array.from(tbody.querySelectorAll("tr.track-row"));
    const mode = csSortEl.value || "default";
    rows.sort((a, b) => {
      if (mode === "title") return (a.dataset.name || "").localeCompare(b.dataset.name || "");
      if (mode === "artist") return (a.dataset.artists || "").localeCompare(b.dataset.artists || "");
      if (mode === "short") return (Number(a.dataset.durMs) || 0) - (Number(b.dataset.durMs) || 0);
      if (mode === "long") return (Number(b.dataset.durMs) || 0) - (Number(a.dataset.durMs) || 0);
      return (Number(a.dataset.idx) || 0) - (Number(b.dataset.idx) || 0);
    });
    rows.forEach((r, idx) => {
      const cell = r.querySelector(".col-num");
      if (cell) cell.textContent = String(idx + 1);
      tbody.appendChild(r);
    });
  });
}

const csCsvBtn = document.querySelector("#cs-export-csv");
if (csCsvBtn && csTableHost) {
  csCsvBtn.addEventListener("click", () => {
    const rows = Array.from(csTableHost.querySelectorAll("tr.track-row"));
    if (!rows.length) return;
    const csvCell = v => `"${String(v || "").replace(/"/g, '""')}"`;
    const lines = ["Title,Artists,Album,Date added,Duration,URI"];
    rows.forEach(r => {
      lines.push([
        csvCell(r.dataset.name), csvCell(r.dataset.artists), csvCell(r.dataset.album),
        csvCell(r.dataset.date), csvCell(r.dataset.dur), csvCell(r.dataset.id),
      ].join(","));
    });
    const titleEl = document.querySelector("#cs-title");
    const slug = ((titleEl && titleEl.textContent) || "mixport-playlist").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "") || "mixport";
    const blob = new Blob([lines.join("\n")], { type: "text/csv;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `${slug}.csv`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  });
}

const playerBar = document.querySelector("#player-bar");
const pbWebSdkBtn = document.querySelector("#pb-web-sdk");
let playerMeta = { is_playing: false, shuffle: false, repeat: "off" };
let webSdkPlayer = null;
let webSdkDeviceId = "";
let webSdkSide = "";
let webSdkScriptPromise = null;
let webSdkProgressTick = null;

function setPlayerNote(msg) {
  const note = document.querySelector("#pb-note");
  if (!note) return;
  if (msg) {
    note.textContent = msg;
    note.hidden = false;
  } else {
    note.hidden = true;
    note.textContent = "";
  }
}

async function fetchSdkToken(side) {
  const res = await fetch(`/player/sdk_token?side=${encodeURIComponent(side || "active")}`, {
    credentials: "same-origin",
    cache: "no-store",
  });
  return res.json();
}

function loadSpotifySdkScript() {
  if (window.Spotify && window.Spotify.Player) return Promise.resolve();
  if (webSdkScriptPromise) return webSdkScriptPromise;
  webSdkScriptPromise = new Promise((resolve, reject) => {
    window.onSpotifyWebPlaybackSDKReady = () => resolve();
    const s = document.createElement("script");
    s.src = "https://sdk.scdn.co/spotify-player.js";
    s.async = true;
    s.onerror = () => {
      webSdkScriptPromise = null;
      reject(new Error("Could not load Spotify Web Playback SDK."));
    };
    document.head.appendChild(s);
  });
  return webSdkScriptPromise;
}

function disconnectWebPlayer(silent) {
  if (webSdkProgressTick) {
    clearInterval(webSdkProgressTick);
    webSdkProgressTick = null;
  }
  if (webSdkPlayer) {
    try { webSdkPlayer.disconnect(); } catch (_) {}
  }
  webSdkPlayer = null;
  webSdkDeviceId = "";
  webSdkSide = "";
  if (pbWebSdkBtn) {
    pbWebSdkBtn.disabled = false;
    pbWebSdkBtn.classList.remove("is-on");
    pbWebSdkBtn.textContent = "🎧 Web Player";
  }
  if (!silent) {
    setPlayerNote("Browser player disconnected. Controlling external Spotify devices.");
  }
  renderPlayerUI({ devices: [] });
}

function syncFromSdkState(st) {
  if (!st || !st.track_window || !st.track_window.current_track) return;
  const t = st.track_window.current_track;
  const repMap = ["off", "context", "track"];
  renderPlayerUI({
    is_playing: !st.paused,
    shuffle: Boolean(st.shuffle),
    repeat: repMap[st.repeat_mode] || "off",
    progress_ms: st.position || 0,
    duration_ms: st.duration || t.duration_ms || 0,
    track: {
      name: t.name || "Spotify",
      artists: Array.isArray(t.artists) ? t.artists.map(a => a.name).filter(Boolean).join(", ") : "",
      cover: t.album && Array.isArray(t.album.images) && t.album.images[0] ? t.album.images[0].url : "",
      open_url: t.id ? `https://open.spotify.com/track/${t.id}` : "https://open.spotify.com/",
    },
  });
}

async function activateWebPlayer(sideOverride) {
  if (!playerBar || !navigator.onLine) return;
  const acctEl = document.querySelector("#pl-account");
  const useSide = sideOverride || (acctEl && acctEl.value) || "active";
  if (webSdkPlayer && webSdkDeviceId && webSdkSide === useSide && !sideOverride) {
    disconnectWebPlayer(false);
    return;
  }
  if (webSdkPlayer) disconnectWebPlayer(true);
  if (pbWebSdkBtn) {
    pbWebSdkBtn.disabled = true;
    pbWebSdkBtn.textContent = "Connecting…";
  }
  try {
    const tok = await fetchSdkToken(useSide);
    if (!tok || !tok.ok || !tok.eligible || !tok.access_token) {
      setPlayerNote((tok && tok.message) || "Spotify Web Playback SDK requires Spotify Premium.");
      if (pbWebSdkBtn) {
        pbWebSdkBtn.disabled = false;
        pbWebSdkBtn.textContent = "🎧 Web Player";
      }
      return;
    }
    await loadSpotifySdkScript();
    webSdkSide = useSide;
    const volEl = document.querySelector("#pb-vol");
    const initVol = volEl ? Math.max(0, Math.min(1, Number(volEl.value || 70) / 100)) : 0.7;
    let firstToken = tok.access_token;
    webSdkPlayer = new window.Spotify.Player({
      name: `Mixport Web Player (${tok.account || useSide})`,
      volume: initVol,
      getOAuthToken: cb => {
        if (firstToken) {
          const t = firstToken;
          firstToken = "";
          cb(t);
          return;
        }
        fetchSdkToken(webSdkSide).then(d => cb((d && d.access_token) || "")).catch(() => cb(""));
      },
    });
    if (typeof webSdkPlayer.activateElement === "function") {
      try { await webSdkPlayer.activateElement(); } catch (_) {}
    }
    webSdkPlayer.addListener("ready", ({ device_id }) => {
      webSdkDeviceId = device_id;
      if (pbWebSdkBtn) {
        pbWebSdkBtn.disabled = false;
        pbWebSdkBtn.classList.add("is-on");
        pbWebSdkBtn.textContent = "🎧 Browser Ready";
      }
      const devSel = document.querySelector("#pb-device");
      if (devSel) {
        if (!Array.from(devSel.options).some(o => o.value === device_id)) {
          const opt = document.createElement("option");
          opt.value = device_id;
          opt.textContent = "🎧 Mixport Web Player (This Browser)";
          devSel.insertBefore(opt, devSel.firstChild ? devSel.firstChild.nextSibling : null);
        }
        devSel.value = device_id;
      }
      setPlayerNote("Mixport Web Player active — press ▶ on any track to play directly here.");
      if (webSdkProgressTick) clearInterval(webSdkProgressTick);
      webSdkProgressTick = setInterval(async () => {
        if (!webSdkPlayer || !webSdkDeviceId) return;
        const st = await webSdkPlayer.getCurrentState();
        if (st && !st.paused) syncFromSdkState(st);
      }, 1000);
    });
    webSdkPlayer.addListener("not_ready", () => {
      webSdkDeviceId = "";
      if (pbWebSdkBtn) {
        pbWebSdkBtn.classList.remove("is-on");
        pbWebSdkBtn.textContent = "🎧 Web Player";
      }
    });
    webSdkPlayer.addListener("player_state_changed", st => { if (st) syncFromSdkState(st); });
    ["initialization_error", "authentication_error", "account_error", "playback_error"].forEach(ev => {
      webSdkPlayer.addListener(ev, () => {
        if (ev === "account_error" || ev === "initialization_error" || ev === "authentication_error") {
          disablePlaybackUI();
        } else {
          setPlayerNote("Playback unavailable on this device. Open in Spotify ↗ instead.");
        }
      });
    });
    const ok = await webSdkPlayer.connect();
    if (!ok) disablePlaybackUI();
  } catch (_) {
    disablePlaybackUI();
  }
}

function disablePlaybackUI() {
  disconnectWebPlayer(true);
  const bar = document.querySelector("#player-bar");
  if (bar) bar.remove();
  document.querySelectorAll(".mini-play, .mini-queue, #cs-play-pl, #sd-play, #sd-queue").forEach(el => el.remove());
}

function fmtMs(ms) {
  const s = Math.max(0, Math.floor((ms || 0) / 1000));
  const m = Math.floor(s / 60);
  const rem = s % 60;
  return `${m}:${rem < 10 ? "0" : ""}${rem}`;
}

function renderPlayerUI(st) {
  if (!playerBar || !st) return;
  if (st.eligible === false) {
    disablePlaybackUI();
    return;
  }
  const cover = document.querySelector("#pb-cover");
  const title = document.querySelector("#pb-title");
  const artist = document.querySelector("#pb-artist");
  const note = document.querySelector("#pb-note");
  const toggleBtn = document.querySelector("#pb-toggle");
  const cur = document.querySelector("#pb-cur");
  const dur = document.querySelector("#pb-dur");
  const fill = document.querySelector("#pb-fill");
  const devSel = document.querySelector("#pb-device");
  const volEl = document.querySelector("#pb-vol");
  const openEl = document.querySelector("#pb-open");
  const shufBtn = playerBar.querySelector('[data-cmd="shuffle"]');
  const repBtn = playerBar.querySelector('[data-cmd="repeat"]');

  if (typeof st.is_playing === "boolean") playerMeta.is_playing = st.is_playing;
  if (typeof st.shuffle === "boolean") playerMeta.shuffle = st.shuffle;
  if (st.repeat) playerMeta.repeat = st.repeat;

  if (toggleBtn) {
    toggleBtn.textContent = playerMeta.is_playing ? "⏸" : "▶";
    toggleBtn.dataset.cmd = playerMeta.is_playing ? "pause" : "resume";
  }
  if (shufBtn) shufBtn.classList.toggle("is-on", Boolean(playerMeta.shuffle));
  if (repBtn) repBtn.classList.toggle("is-on", playerMeta.repeat !== "off");

  if (st.track) {
    if (cover) {
      cover.innerHTML = st.track.cover
        ? `<img class="tcover" src="${escHtml(st.track.cover)}" alt="">`
        : `<span class="tcover fallback" aria-hidden="true">${NOTE_SVG}</span>`;
    }
    if (title) title.textContent = st.track.name || "Spotify";
    if (artist) artist.textContent = st.track.artists || st.track.artist || "";
    if (openEl && st.track.open_url) openEl.href = st.track.open_url;
  }
  if (st.duration_ms && fill && cur && dur) {
    cur.textContent = fmtMs(st.progress_ms || 0);
    dur.textContent = fmtMs(st.duration_ms);
    fill.value = Math.min(100, Math.round(((st.progress_ms || 0) / st.duration_ms) * 100));
  }
  if (devSel) {
    const list = Array.isArray(st.devices) ? st.devices : null;
    if (list !== null) {
      const prev = devSel.value;
      const sdkOpt = (webSdkDeviceId && !list.some(d => d.id === webSdkDeviceId))
        ? `<option value="${escHtml(webSdkDeviceId)}"${prev === webSdkDeviceId ? " selected" : ""}>🎧 Mixport Web Player (This Browser)</option>`
        : "";
      devSel.innerHTML = '<option value="">Auto device</option>' + sdkOpt + list.map(d =>
        `<option value="${escHtml(d.id)}"${d.active ? " selected" : ""}>${escHtml(d.name)}</option>`
      ).join("");
      if (prev && !list.some(d => d.active) && Array.from(devSel.options).some(o => o.value === prev)) {
        devSel.value = prev;
      }
    }
  }
  if (volEl && st.device && typeof st.device.volume === "number") {
    volEl.value = String(st.device.volume);
  }
  if (note) {
    if (st.message) {
      note.textContent = st.message;
      note.hidden = false;
    } else {
      note.hidden = true;
      note.textContent = "";
    }
  }
}

async function refreshPlayerState(side) {
  if (!playerBar || !navigator.onLine) return;
  const acctEl = document.querySelector("#pl-account");
  const useSide = side || (acctEl && acctEl.value) || "active";
  try {
    const res = await fetch(`/player/state?side=${encodeURIComponent(useSide)}`, { credentials: "same-origin", cache: "no-store" });
    if (res.ok) renderPlayerUI(await res.json());
  } catch (_) {}
}

async function sendPlayerCmd(side, cmd, extra = {}) {
  if (!navigator.onLine) return;
  const acctEl = document.querySelector("#pl-account");
  const devEl = document.querySelector("#pb-device");
  const csrf = (playerBar && playerBar.dataset.csrf) || (document.querySelector('input[name="nonce"]') && document.querySelector('input[name="nonce"]').value) || "";
  const useSide = side || (acctEl && acctEl.value) || "active";
  if (acctEl && acctEl.tagName === "SELECT") acctEl.value = useSide;
  const targetDevice = extra.device_id !== undefined
    ? extra.device_id
    : ((devEl && devEl.value) || ((webSdkDeviceId && webSdkSide === useSide) ? webSdkDeviceId : ""));
  const useBrowserSdk = Boolean(webSdkPlayer && webSdkDeviceId && webSdkSide === useSide && (!targetDevice || targetDevice === webSdkDeviceId));
  if (useBrowserSdk && typeof webSdkPlayer.activateElement === "function" && (cmd === "play_track" || cmd === "play_context" || cmd === "resume")) {
    try { webSdkPlayer.activateElement(); } catch (_) {}
  }
  if (useBrowserSdk) {
    try {
      if (cmd === "volume" && extra.volume !== undefined) {
        await webSdkPlayer.setVolume(Math.max(0, Math.min(1, Number(extra.volume) / 100)));
        return;
      }
      if (cmd === "pause" || cmd === "resume" || cmd === "next" || cmd === "previous") {
        const sdkState = await webSdkPlayer.getCurrentState();
        if (sdkState) {
          if (cmd === "pause") await webSdkPlayer.pause();
          else if (cmd === "resume") await webSdkPlayer.resume();
          else if (cmd === "next") await webSdkPlayer.nextTrack();
          else if (cmd === "previous") await webSdkPlayer.previousTrack();
          return;
        }
      }
    } catch (_) {}
  }
  const body = new URLSearchParams({
    nonce: csrf,
    side: useSide,
    cmd,
    device_id: targetDevice,
    uri: extra.uri || "",
    context_uri: extra.context_uri || "",
    state: extra.state || "",
    volume: extra.volume !== undefined ? String(extra.volume) : "",
  });
  try {
    const res = await fetch("/player/command", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body,
    });
    if (res.ok) renderPlayerUI(await res.json());
  } catch (_) {}
}

if (playerBar) {
  playerBar.querySelectorAll(".pb-btn[data-cmd]").forEach(btn => {
    btn.addEventListener("click", () => {
      const cmd = btn.dataset.cmd;
      if (cmd === "shuffle") sendPlayerCmd("", "shuffle", { state: playerMeta.shuffle ? "0" : "1" });
      else if (cmd === "repeat") {
        const nextRep = playerMeta.repeat === "off" ? "context" : (playerMeta.repeat === "context" ? "track" : "off");
        sendPlayerCmd("", "repeat", { state: nextRep });
      } else sendPlayerCmd("", cmd);
    });
  });
  const pbRefresh = document.querySelector("#pb-refresh");
  if (pbRefresh) pbRefresh.addEventListener("click", () => refreshPlayerState());
  const pbDev = document.querySelector("#pb-device");
  if (pbDev) pbDev.addEventListener("change", () => { if (pbDev.value) sendPlayerCmd("", "device", { device_id: pbDev.value }); });
  const pbVol = document.querySelector("#pb-vol");
  if (pbVol) pbVol.addEventListener("change", () => sendPlayerCmd("", "volume", { volume: pbVol.value }));
  const plAcct = document.querySelector("#pl-account");
  if (plAcct && plAcct.tagName === "SELECT") {
    plAcct.addEventListener("change", () => {
      if (webSdkPlayer && webSdkSide && webSdkSide !== plAcct.value) disconnectWebPlayer(true);
      refreshPlayerState(plAcct.value);
    });
  }
  if (pbWebSdkBtn) pbWebSdkBtn.addEventListener("click", () => activateWebPlayer());
  if (navigator.onLine) refreshPlayerState();
}

const csPlayPlBtn = document.querySelector("#cs-play-pl");
if (csPlayPlBtn) {
  csPlayPlBtn.addEventListener("click", () => {
    const side = csPlayPlBtn.dataset.playSide || "active";
    const ctx = csPlayPlBtn.dataset.playContext || "";
    if (ctx) {
      sendPlayerCmd(side, "play_context", { context_uri: ctx });
      return;
    }
    const first = csTableHost ? csTableHost.querySelector("tr.track-row[data-id]") : null;
    if (first && first.dataset.id) sendPlayerCmd(side, "play_track", { uri: first.dataset.id });
  });
}
const sdPlayBtn = document.querySelector("#sd-play");
if (sdPlayBtn) {
  sdPlayBtn.addEventListener("click", () => {
    if (activeSongCtx && activeSongCtx.id) sendPlayerCmd(activeSongCtx.side, "play_track", { uri: activeSongCtx.id });
  });
}
const sdQueueBtn = document.querySelector("#sd-queue");
if (sdQueueBtn) {
  sdQueueBtn.addEventListener("click", () => {
    if (activeSongCtx && activeSongCtx.id) sendPlayerCmd(activeSongCtx.side, "queue", { uri: activeSongCtx.id });
  });
}

const csDedupeAll = document.querySelector("#cs-dedupe-all");
if (csDedupeAll) {
  csDedupeAll.addEventListener("click", () => {
    submitDedupeAsync(csDedupeAll.dataset.dedupeSide || "active", csDedupeAll.dataset.dedupePid || "", "__all__");
  });
}

const poolSelAll = document.querySelector("#pool-select-all");
if (poolSelAll) {
  poolSelAll.addEventListener("click", () => {
    const boxes = Array.from(document.querySelectorAll('#multi-sync-form input[name="sources"]'));
    const allChecked = boxes.length > 0 && boxes.every(b => b.checked);
    boxes.forEach(b => { b.checked = !allChecked; });
    poolSelAll.textContent = allChecked ? "Select all" : "Clear all";
  });
}
function bindAuditPanel(root) {
  const scope = root || document;
  const auditSelAll = scope.querySelector("#audit-select-all");
  if (auditSelAll) {
    auditSelAll.addEventListener("click", () => {
      const boxes = Array.from(scope.querySelectorAll('#audit-apply-form input[name="perm"]'));
      const allChecked = boxes.length > 0 && boxes.every(b => b.checked);
      boxes.forEach(b => { b.checked = !allChecked; });
      auditSelAll.textContent = allChecked ? "Select all" : "Clear all";
    });
  }
  scope.querySelectorAll(".mini-dedupe-audit").forEach(btn => {
    btn.addEventListener("click", event => {
      event.stopPropagation();
      submitDedupeAsync(btn.dataset.dedupeSide || "active", btn.dataset.dedupePid || "", btn.dataset.dedupeUri || "__all__");
    });
  });
  scope.querySelectorAll(".audit-merge-sel").forEach(sel => {
    sel.addEventListener("click", event => event.stopPropagation());
    sel.addEventListener("change", event => event.stopPropagation());
  });
  const postAuditVisibility = async (endpoint, itemId) => {
    const csrf = (bgDock && bgDock.dataset.csrf) || (document.querySelector('input[name="nonce"]') && document.querySelector('input[name="nonce"]').value) || "";
    const body = new URLSearchParams({ nonce: csrf, id: itemId || "" });
    try {
      const res = await fetch(endpoint, {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/x-www-form-urlencoded", "X-Mixport-Async": "1" },
        body,
      });
      if (res.ok) await refreshLibraryFragment();
    } catch (_) {}
  };
  scope.querySelectorAll(".mini-hide-audit").forEach(btn => {
    btn.addEventListener("click", event => {
      event.preventDefault();
      event.stopPropagation();
      postAuditVisibility("/audit/hide", btn.dataset.auditId || "");
    });
  });
  scope.querySelectorAll(".mini-unhide-audit").forEach(btn => {
    btn.addEventListener("click", event => {
      event.preventDefault();
      event.stopPropagation();
      postAuditVisibility("/audit/unhide", btn.dataset.auditId || "");
    });
  });
  const restoreBtn = scope.querySelector("#audit-restore-all");
  if (restoreBtn) {
    restoreBtn.addEventListener("click", () => postAuditVisibility("/audit/unhide", ""));
  }
}
bindAuditPanel(document);

// Interactive Landing Demo (No login or real Spotify API required)
const demoSandbox = document.querySelector("#demo-sandbox");
if (demoSandbox) {
  const demoMsg = document.querySelector("#demo-msg");
  const demoDestCnt = document.querySelector("#demo-dest-count");
  const demoDestPl = document.querySelector("#demo-dest-pl");
  const demoDestGym = document.querySelector("#demo-dest-gym-count");
  const demoDestMix = document.querySelector("#demo-dest-mix");
  const demoXfer = document.querySelector("#demo-xfer");
  const demoAvail = document.querySelector("#demo-avail");
  const demoDupPills = document.querySelector("#demo-dup-pills");
  const demoDupRow = document.querySelector("#demo-pl-dup");
  const demoDupCnt = document.querySelector("#demo-dup-count");
  const xferBtn = document.querySelector("#demo-xfer-btn");
  const rmDupBtn = document.querySelector("#demo-rm-dup");
  const mergeBtn = document.querySelector("#demo-merge-btn");
  const mixBtn = document.querySelector("#demo-mix-btn");
  const songSimBtn = document.querySelector("#demo-song-sim-btn");
  const mixAsk = document.querySelector("#demo-mix-ask");
  const folderGrp = document.querySelector("#demo-generes-folder");
  const folderChev = document.querySelector("#demo-folder-chev");
  const csTitle = document.querySelector("#demo-cs-title");
  const csKind = document.querySelector("#demo-cs-kind");
  const csMeta = document.querySelector("#demo-cs-meta");
  const csTable = document.querySelector("#demo-cs-table");

  const folderToggle = demoSandbox.querySelector(".demo-folder-toggle");
  if (folderToggle && folderGrp) {
    folderToggle.addEventListener("click", () => {
      const open = folderGrp.classList.toggle("is-open");
      if (folderChev) folderChev.textContent = open ? "▾" : "▸";
    });
  }
  demoSandbox.querySelectorAll(".demo-select-pl").forEach(row => {
    row.addEventListener("click", event => {
      if (event.target.closest("button")) return;
      demoSandbox.querySelectorAll(".demo-select-pl").forEach(r => r.classList.remove("is-selected"));
      row.classList.add("is-selected");
      const which = row.dataset.demoPl;
      if (which === "roadtrip") {
        if (csKind) csKind.textContent = "Account 1 · Playlist";
        if (csTitle) csTitle.textContent = "Roadtrip Mix";
        if (csMeta) csMeta.textContent = "alex.demo@mixport.app · 24 songs (⚠ 2 exact duplicates)";
      } else if (which === "gym") {
        if (csKind) csKind.textContent = "Account 1 · Playlist";
        if (csTitle) csTitle.textContent = "Gym Mix";
        if (csMeta) csMeta.textContent = "alex.demo@mixport.app · 18 songs";
      } else {
        if (csKind) csKind.textContent = "Account 1 · Liked Songs";
        if (csTitle) csTitle.textContent = "Liked Songs";
        if (csMeta) csMeta.textContent = "alex.demo@mixport.app · 1,250 songs";
      }
    });
  });
  demoSandbox.querySelectorAll(".demo-view-btn").forEach(vbtn => {
    vbtn.addEventListener("click", () => {
      demoSandbox.querySelectorAll(".demo-view-btn").forEach(b => {
        const active = b === vbtn;
        b.classList.toggle("is-active", active);
        b.classList.toggle("sub", !active);
      });
      if (csTable) csTable.classList.toggle("is-compact", vbtn.dataset.demoView === "compact");
    });
  });
  demoSandbox.querySelectorAll(".demo-btn").forEach(btn => {
    btn.addEventListener("click", event => {
      event.stopPropagation();
      const act = btn.dataset.demoAct;
      if (act === "transfer") {
        if (demoDestCnt) demoDestCnt.textContent = "Playlist · 1,240 songs";
        if (demoAvail) demoAvail.textContent = "1,240";
        if (demoXfer) demoXfer.textContent = "0";
        if (demoDestPl) demoDestPl.hidden = false;
        btn.textContent = "✓";
        btn.disabled = true;
        if (demoMsg) demoMsg.textContent = "Transferred 1,030 new songs to Account 2 without duplicates. 0 original songs removed.";
      } else if (act === "dedupe") {
        if (demoDupPills) demoDupPills.innerHTML = '<span class="pl-prob-pill is-empty">Cleaned ✓</span>';
        if (demoDupRow) demoDupRow.classList.remove("has-problem");
        if (demoDupCnt) demoDupCnt.textContent = "22 songs";
        btn.textContent = "Cleaned ✓";
        btn.disabled = true;
        if (demoMsg) demoMsg.textContent = "Removed 2 exact ditto duplicate tracks added by different users in Roadtrip Mix.";
      } else if (act === "merge_conflict") {
        if (demoDestGym) demoDestGym.textContent = "Playlist · 18 songs (+4 new merged)";
        btn.textContent = "✓";
        btn.disabled = true;
        if (demoMsg) demoMsg.textContent = "Same-name conflict resolved: merged only 4 new songs into Account 2's original Gym Mix without adding a duplicate playlist.";
      } else if (act === "similar_song") {
        if (demoDestGym) demoDestGym.textContent = "Playlist · 15 songs (Tauba Tauba merged)";
        btn.textContent = "✓";
        btn.disabled = true;
        if (demoMsg) demoMsg.textContent = "Similar-feel match found: merged 'Tauba Tauba' directly into Account 2's Gym Mix.";
      } else if (act === "library_mix") {
        if (demoDestMix) demoDestMix.hidden = false;
        if (mixAsk) mixAsk.hidden = true;
        btn.disabled = true;
        if (demoMsg) demoMsg.textContent = "Created private Library mix combining 1,288 unique songs across Liked Songs and playlists.";
      } else if (act === "reset") {
        if (demoDestCnt) demoDestCnt.textContent = "Playlist · 210 songs";
        if (demoAvail) demoAvail.textContent = "210";
        if (demoXfer) demoXfer.textContent = "1,030";
        if (demoDestPl) demoDestPl.hidden = true;
        if (demoDestGym) demoDestGym.textContent = "Playlist · 14 songs";
        if (demoDestMix) demoDestMix.hidden = true;
        if (mixAsk) mixAsk.hidden = false;
        if (demoDupCnt) demoDupCnt.textContent = "24 songs";
        if (demoDupPills) demoDupPills.innerHTML = '<span class="pl-prob-pill is-dup">⚠ 2 dup</span><span class="pl-prob-pill is-diff">⚠ Diff users</span>';
        if (demoDupRow) demoDupRow.classList.add("has-problem");
        if (xferBtn) { xferBtn.textContent = "→"; xferBtn.disabled = false; }
        if (rmDupBtn) { rmDupBtn.textContent = "✕ Remove"; rmDupBtn.disabled = false; }
        if (mergeBtn) { mergeBtn.textContent = "→"; mergeBtn.disabled = false; }
        if (songSimBtn) { songSimBtn.textContent = "→"; songSimBtn.disabled = false; }
        if (mixBtn) { mixBtn.textContent = "✓ Create"; mixBtn.disabled = false; }
        if (demoMsg) demoMsg.textContent = "Demo reset. Try any action in the 3-column workspace above.";
      }
    });
  });
}

const copyInviteBtn = document.querySelector("#copy-invite-btn");
if (copyInviteBtn) {
  copyInviteBtn.addEventListener("click", async () => {
    const inviteUrl = `${window.location.origin}/request-access`;
    try {
      await navigator.clipboard.writeText(inviteUrl);
      copyInviteBtn.textContent = "Invite link copied ✓";
    } catch (_) {
      copyInviteBtn.textContent = inviteUrl;
    }
    setTimeout(() => { copyInviteBtn.textContent = "🔗 Copy Invite Link for Friends"; }, 3000);
  });
}

// Interactive Compatibility Match, Guess Who Liked It Game, and Moment Mixers
async function shareOrCopyText(btn, text, fallbackLabel) {
  const orig = btn.textContent;
  try {
    if (navigator.share) {
      await navigator.share({ title: "Mixport · Music Match", text, url: `${window.location.origin}/request-access` });
      btn.textContent = "Shared ✓";
    } else {
      await navigator.clipboard.writeText(`${text} ${window.location.origin}/request-access`);
      btn.textContent = "Copied to share ✓";
    }
  } catch (_) {
    btn.textContent = fallbackLabel || "Ready to share";
  }
  setTimeout(() => { btn.textContent = orig; }, 3000);
}

const compatBox = document.querySelector("#duo-compat-box");
if (compatBox) {
  const vibes = new Set(["Bollywood", "Punjabi"]);
  compatBox.querySelectorAll(".vibe-chip").forEach(chip => {
    chip.addEventListener("click", () => {
      const v = chip.dataset.vibe;
      if (vibes.has(v)) vibes.delete(v);
      else vibes.add(v);
      chip.classList.toggle("is-on", vibes.has(v));
    });
  });
  const calcBtn = document.querySelector("#compat-calc-btn");
  const shareBtn = document.querySelector("#compat-share-btn");
  const resEl = document.querySelector("#compat-result");
  let lastShareText = "";
  if (calcBtn && resEl) {
    calcBtn.addEventListener("click", () => {
      const n1 = (document.querySelector("#compat-n1")?.value || "You").trim();
      const n2 = (document.querySelector("#compat-n2")?.value || "Bestie").trim();
      const rel = document.querySelector("#compat-rel")?.value || "Best Friends";
      const list = [...vibes];
      const seed = (n1.length * 7 + n2.length * 11 + list.length * 9) % 24;
      const pct = Math.min(99, 74 + seed);
      const plName = rel === "Couple" ? `${n1} & ${n2} · Couples Blend` : (rel === "Squad" ? `${n1}'s Squad Mix` : `${n1} & ${n2} · Besties Mix`);
      resEl.hidden = false;
      resEl.innerHTML = `<strong>💘 ${pct}% ${escHtml(rel)} Music Match!</strong><br><small>Shared vibes: ${escHtml(list.join(", ") || "All Genres")} · Recommended playlist: <b>${escHtml(plName)}</b></small>`;
      lastShareText = `We got a ${pct}% ${rel} Music Match on Mixport (${list.join(", ") || "All Genres"})! Try it with me:`;
      if (shareBtn) shareBtn.hidden = false;
    });
  }
  if (shareBtn) {
    shareBtn.addEventListener("click", () => shareOrCopyText(shareBtn, lastShareText || "Check our Spotify Music Match on Mixport!"));
  }
}

const quizBox = document.querySelector("#friends-quiz-box");
if (quizBox) {
  let items = [];
  try { items = JSON.parse(quizBox.dataset.quiz || "[]"); } catch (_) {}
  const promptEl = document.querySelector("#fq-prompt");
  const statusEl = document.querySelector("#fq-status");
  const shareBtn = document.querySelector("#fq-share-btn");
  const resetBtn = document.querySelector("#fq-reset-btn");
  let idx = 0, score = 0;

  const renderQ = () => {
    if (!items.length) return;
    if (idx >= items.length) {
      if (promptEl) promptEl.innerHTML = `<strong>🎉 Finished! Score: ${score} / ${items.length}</strong>`;
      if (statusEl) statusEl.textContent = score === items.length ? "Music soulmates! You know every track." : "Fun round! Share your score or play again.";
      if (shareBtn) shareBtn.hidden = false;
      quizBox.querySelectorAll(".fq-ans").forEach(b => { b.disabled = true; });
      return;
    }
    const q = items[idx];
    if (promptEl) promptEl.innerHTML = `Round ${idx + 1}/${items.length}: Who liked <b>${escHtml(q.song)}</b> <small>(${escHtml(q.artist)})</small>?`;
    quizBox.querySelectorAll(".fq-ans").forEach(b => { b.disabled = false; });
  };
  quizBox.querySelectorAll(".fq-ans").forEach(btn => {
    btn.addEventListener("click", () => {
      if (idx >= items.length) return;
      const q = items[idx];
      const right = btn.dataset.ans === q.ans;
      if (right) score += 1;
      if (statusEl) statusEl.textContent = right ? `✓ Correct! (${score}/${idx + 1})` : `✕ It was ${q.ans === "both" ? "Both of Us" : (q.ans === "a1" ? "Account 1" : "Account 2")}! (${score}/${idx + 1})`;
      idx += 1;
      renderQ();
    });
  });
  if (resetBtn) {
    resetBtn.addEventListener("click", () => {
      idx = 0; score = 0;
      if (statusEl) statusEl.textContent = "";
      if (shareBtn) shareBtn.hidden = true;
      renderQ();
    });
  }
  if (shareBtn) {
    shareBtn.addEventListener("click", () => shareOrCopyText(shareBtn, `We scored ${score}/${items.length} on Mixport's Guess Who Liked It game!`));
  }
  renderQ();
}

document.querySelectorAll(".mood-demo-btn").forEach(btn => {
  btn.addEventListener("click", () => {
    const out = document.querySelector("#duo-mood-preview");
    if (out) {
      out.innerHTML = `<strong>${escHtml(btn.dataset.mood || "")}</strong><br><small>Sample tracks: ${escHtml(btn.dataset.tracks || "")} · Saved on both accounts without duplicates.</small>`;
    }
  });
});

document.querySelectorAll(".mood-pick-btn").forEach(btn => {
  btn.addEventListener("click", () => {
    const inp = document.querySelector("#duo-blend-name");
    const form = document.querySelector("#duo-blend-form");
    if (inp) inp.value = btn.dataset.moodName || "Us · Couples Blend";
    if (form) form.requestSubmit();
  });
});

const shareRealMatch = document.querySelector("#share-real-match");
if (shareRealMatch) {
  shareRealMatch.addEventListener("click", () => {
    const pct = shareRealMatch.dataset.match || "0";
    const sh = shareRealMatch.dataset.shared || "0";
    shareOrCopyText(shareRealMatch, `Our Spotify accounts have a ${pct}% Music Match (${sh} shared Liked Songs) on Mixport!`);
  });
}

const scrollTopBtn = document.getElementById("scroll-top-btn");
if (scrollTopBtn) {
  const syncScrollTopBtn = () => {
    scrollTopBtn.hidden = window.scrollY < 240;
  };
  window.addEventListener("scroll", syncScrollTopBtn, { passive: true });
  syncScrollTopBtn();
  scrollTopBtn.addEventListener("click", () => {
    window.scrollTo({ top: 0, behavior: "smooth" });
  });
}

// 15-Step Progressive Live User Guide (4-panel cutout blur around exact target box)
const tourCard = document.querySelector("#tour-card");
const shadeTop = document.querySelector("#tour-shade-top");
const shadeBot = document.querySelector("#tour-shade-bottom");
const shadeLeft = document.querySelector("#tour-shade-left");
const shadeRight = document.querySelector("#tour-shade-right");
const tourRing = document.querySelector("#tour-ring");

if (tourCard && shadeTop && shadeBot && shadeLeft && shadeRight && tourRing) {
  const tourTitle = document.querySelector("#tour-title");
  const tourBody = document.querySelector("#tour-body");
  const tourLbl = document.querySelector("#tour-step-lbl");
  const tourNext = document.querySelector("#tour-next");
  const tourSkip = document.querySelector("#tour-skip");

  const ALL_STEPS = [
    { path: "/", sel: ".top-nav", title: "1. Top Navigation Bar", body: "Switch anytime between Library & Transfer, Auto-Categorize, Discover & Tools, About Mixport, and Privacy." },
    { path: "/", sel: '.nav-tab[href="/"]', title: "2. Library & Transfer Tab", body: "This is your main Spotify workspace for managing Account 1, Account 2, and side-by-side transfers." },
    { path: "/", sel: ".pane-active", title: "3. Account 1 Workspace", body: "View Account 1's email, subscription tier, + create playlist button, and ↻ Sync." },
    { path: "/", sel: '.pl-group[data-group="__liked__"]', title: "4. Liked Songs", body: "Your pinned Liked Songs list. Click it to view tracks in Center Stage or drag it to Account 2." },
    { path: "/", sel: ".folder-group, .generes-ask, .pl-list", title: "5. Generes Folder", body: "Keep single-word genre playlists organized together in one clean Generes folder." },
    { path: "/", sel: ".mix-ask, .pl-list", title: "6. Library Mix", body: "Combine all your Liked Songs and owned playlists into one private Library mix playlist." },
    { path: "/", sel: "#center-stage, .stage", title: "7. Center Stage & Tracklist", body: "Browse songs, sort tracks, switch between List and Compact views, export CSV, or transfer individual songs." },
    { path: "/", sel: ".pane-next, .stage", title: "8. Account 2 & Conflict-Safe Transfers", body: "Connect Account 2 side-by-side. Same-name playlists and similar-feel songs ask before merging." },
    { path: "/", sel: "#ai-audit-panel, .stage", title: "9. Smart Library Advisor (Scan Library)", body: "Click ✨ Scan library for visual suggestions, or click Hide to keep any suggestion hidden on future scans." },
    { path: "/genres", sel: '.nav-tab[href="/genres"]', title: "10. Auto-Categorize Navigation", body: "Open Auto-Categorize to set up single-word genre organization for your Liked Songs and playlists." },
    { path: "/genres", sel: "main section", title: "11. Genre Rules & Hourly Checks", body: "Enable Generes folder permissions, add custom artist rules, and watch songs categorize live." },
    { path: "/discover", sel: '.nav-tab[href="/discover"]', title: "12. Discover & Tools Navigation", body: "Open Discover & Tools to search Spotify's catalog, find similar songs, and view Listening Insights." },
    { path: "/discover", sel: "main section", title: "13. Catalog Search, Insights & Merge", body: "Search tracks, load Top Tracks & Recently Played, or update your combined Library mix." },
    { path: "/about", sel: ".about-pair, .about-hero", title: "14. Visual Feature Guide", body: "Review side-by-side ditto examples of green progress sweeps, duplicate warnings, and Web Player." },
    { path: "/about", sel: "#about-how-to-use, .about-hero", title: "15. Replay Guide Anytime", body: "Click How to use here on About Mixport anytime after signing in to replay this 15-step live guide!" },
  ];

  let stepIdx = 0;
  let activeEl = null;

  const setBox = (el, l, t, w, h) => {
    el.style.left = `${Math.max(0, l)}px`;
    el.style.top = `${Math.max(0, t)}px`;
    el.style.width = `${Math.max(0, w)}px`;
    el.style.height = `${Math.max(0, h)}px`;
  };

  const positionCutout = () => {
    if (tourCard.hidden) return;
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    if (!activeEl) {
      setBox(shadeTop, 0, 0, vw, vh);
      shadeBot.hidden = shadeLeft.hidden = shadeRight.hidden = tourRing.hidden = true;
      return;
    }
    const r = activeEl.getBoundingClientRect();
    const pad = 6;
    const x1 = Math.max(0, Math.floor(r.left - pad));
    const y1 = Math.max(0, Math.floor(r.top - pad));
    const x2 = Math.min(vw, Math.ceil(r.right + pad));
    const y2 = Math.min(vh, Math.ceil(r.bottom + pad));
    shadeTop.hidden = shadeBot.hidden = shadeLeft.hidden = shadeRight.hidden = tourRing.hidden = false;
    setBox(shadeTop, 0, 0, vw, y1);
    setBox(shadeBot, 0, y2, vw, vh - y2);
    setBox(shadeLeft, 0, y1, x1, y2 - y1);
    setBox(shadeRight, x2, y1, vw - x2, y2 - y1);
    setBox(tourRing, x1, y1, x2 - x1, y2 - y1);
  };

  const finishTour = async () => {
    sessionStorage.removeItem("mixport_tour_step");
    activeEl = null;
    shadeTop.hidden = shadeBot.hidden = shadeLeft.hidden = shadeRight.hidden = tourRing.hidden = tourCard.hidden = true;
    if (window.location.search.includes("guide=1") && window.history && window.history.replaceState) {
      window.history.replaceState({}, "", window.location.pathname);
    }
    const csrf = tourCard.dataset.csrf || "";
    try {
      await fetch("/tour/done", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/x-www-form-urlencoded", "X-Mixport-Async": "1" },
        body: new URLSearchParams({ nonce: csrf }),
      });
    } catch (_) {}
  };

  const showStep = idx => {
    if (idx >= ALL_STEPS.length) {
      finishTour();
      return;
    }
    const st = ALL_STEPS[idx];
    if (window.location.pathname !== st.path) {
      sessionStorage.setItem("mixport_tour_step", String(idx));
      window.location.assign(st.path);
      return;
    }
    stepIdx = idx;
    sessionStorage.setItem("mixport_tour_step", String(idx));
    activeEl = document.querySelector(st.sel) || document.querySelector("main");
    if (activeEl) {
      activeEl.scrollIntoView({ behavior: "smooth", block: "center" });
    }
    if (tourLbl) tourLbl.textContent = `Step ${idx + 1} of ${ALL_STEPS.length}`;
    if (tourTitle) tourTitle.textContent = st.title;
    if (tourBody) tourBody.textContent = st.body;
    if (tourNext) tourNext.textContent = idx === ALL_STEPS.length - 1 ? "Finish ✓" : "Next →";
    tourCard.hidden = false;
    positionCutout();
    setTimeout(positionCutout, 260);
  };

  window.addEventListener("scroll", positionCutout, { passive: true });
  window.addEventListener("resize", positionCutout, { passive: true });
  if (tourNext) tourNext.addEventListener("click", () => showStep(stepIdx + 1));
  if (tourSkip) tourSkip.addEventListener("click", () => finishTour());

  const savedStep = sessionStorage.getItem("mixport_tour_step");
  const forceGuide = new URLSearchParams(window.location.search).get("guide") === "1";
  if (forceGuide) {
    showStep(0);
  } else if (savedStep !== null) {
    const n = parseInt(savedStep, 10);
    if (!Number.isNaN(n) && n >= 0 && n < ALL_STEPS.length) showStep(n);
  } else if (tourCard.dataset.autoTour === "1") {
    showStep(0);
  }
}
const poolRemoveForm = document.querySelector("#pool-remove-form");
document.querySelectorAll(".pool-remove").forEach(btn => {
  btn.addEventListener("click", () => {
    if (!poolRemoveForm || !navigator.onLine) return;
    poolRemoveForm.querySelector('[name="id"]').value = btn.dataset.removeId || "";
    sessionStorage.setItem("mixport_scroll", String(window.scrollY));
    poolRemoveForm.requestSubmit ? poolRemoveForm.requestSubmit() : poolRemoveForm.submit();
  });
});
