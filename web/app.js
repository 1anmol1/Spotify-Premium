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
  if (event.persisted) window.location.replace("/");
});

// Preserve scroll position across form actions so the page doesn't jump to top
const savedScroll = sessionStorage.getItem("mixport_scroll");
if (savedScroll !== null) {
  sessionStorage.removeItem("mixport_scroll");
  window.scrollTo(0, parseInt(savedScroll, 10) || 0);
}
document.addEventListener("submit", event => {
  if (!navigator.onLine) event.preventDefault();
  else {
    sessionStorage.setItem("mixport_scroll", String(window.scrollY));
    if (event.submitter) event.submitter.disabled = true;
  }
});

function escHtml(s) {
  return String(s || "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
}

if (document.querySelector("#busy")) {
  const fill = document.querySelector(".progress-fill");
  const phase = document.querySelector("#phase");
  const pct = document.querySelector("#pct");
  const statusEl = document.querySelector('[role="status"]');
  const liveFeed = document.querySelector("#live-feed");
  const timer = setInterval(async () => {
    if (!navigator.onLine || document.visibilityState !== "visible") return;
    try {
      const res = await fetch("/status", { credentials: "same-origin", cache: "no-store" });
      if (!res.ok) return;
      const data = await res.json();
      if (statusEl && data.status) statusEl.textContent = data.status;
      if (data.progress) {
        if (fill) fill.style.width = `${data.progress.pct || 0}%`;
        if (phase) phase.textContent = data.progress.phase || "Working…";
        if (pct) pct.textContent = `${data.progress.pct || 0}%`;
      }
      if (liveFeed && Array.isArray(data.live) && data.live.length) {
        liveFeed.innerHTML = data.live.slice().reverse().map(item =>
          `<div class="feed-item">${item.cover ? `<img class="tcover" src="${escHtml(item.cover)}" alt="">` : '<span class="tcover fallback">♪</span>'}` +
          `<div class="tmeta"><strong>${escHtml(item.song)}</strong><small>Added to <b>${escHtml(item.playlist)}</b></small></div>` +
          `<span class="genre-pill">${escHtml(item.genre)}</span></div>`
        ).join("");
      }
      if (!data.busy && !document.querySelector("input:focus,textarea:focus,select:focus")) {
        clearInterval(timer);
        sessionStorage.setItem("mixport_scroll", String(window.scrollY));
        window.location.replace(window.location.pathname);
      }
    } catch (_) {}
  }, 900);
}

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
bindRailToggle(document.querySelector("#toggle-active"), "is-collapsed-left", "mixport_left", "Old account");
bindRailToggle(document.querySelector("#toggle-next"), "is-collapsed-right", "mixport_right", "New account");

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
  const acctLabel = side === "next" ? "New account" : "Old account";
  if (csKind) csKind.textContent = `${acctLabel} · ` + (pid === "__liked__" ? "Liked Songs" : (owned ? "Private Playlist" : "Playlist"));
  if (csSyncForm) csSyncForm.action = side === "next" ? "/sync_target" : "/sync";
  if (csTitle) csTitle.textContent = title;
  if (csMeta) csMeta.textContent = `${owner} · ${count} songs` + (dur ? `, ${dur}` : "");
  if (csCover) {
    if (pid === "__liked__") csCover.innerHTML = '<span class="heart-tile big-cover" aria-hidden="true">♥</span>';
    else if (cover) csCover.innerHTML = `<img src="${escHtml(cover)}" alt="">`;
    else csCover.innerHTML = '<span class="pl-thumb fallback big-cover" aria-hidden="true">♪</span>';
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
      : '<span class="tcover fallback big-cover" aria-hidden="true">♪</span>';
  }
  if (sdTitle) sdTitle.textContent = activeSongCtx.name;
  if (sdMeta) sdMeta.textContent = [activeSongCtx.artists, activeSongCtx.album, activeSongCtx.dur].filter(Boolean).join(" · ");
  if (sdArtists) {
    sdArtists.innerHTML = activeSongCtx.artists.split(",").map(a => a.trim()).filter(Boolean)
      .map(a => `<div class="artist-pill"><span class="tcover fallback">♪</span><span>${escHtml(a)}</span></div>`).join("");
  }
  if (sdDedupe) sdDedupe.hidden = !(activeSongCtx.dup && activeSongCtx.owned);
  const moveLikedBtn = document.querySelector("#sd-move-liked");
  if (moveLikedBtn) {
    moveLikedBtn.textContent = activeSongCtx.side === "next" ? "♥ Save to Old Liked" : "♥ Save to New Liked";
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

// Toggle + Create playlist box (expands collapsed rail automatically so input is visible)
document.querySelectorAll(".toggle-create").forEach(btn => {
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

// Expand / minimize songs inline + select playlist into Center Stage
document.querySelectorAll(".pl-row[data-toggle]").forEach(row => {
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

// Sync minimize/maximize arrow in collapsible details panels
document.querySelectorAll("details.acc-panel").forEach(det => {
  det.addEventListener("toggle", () => {
    const arrow = det.querySelector("summary .sum-arrow");
    if (arrow) arrow.textContent = det.open ? "▾" : "▸";
  });
});

// Client-side search per canvas
document.querySelectorAll(".canvas-search").forEach(input => {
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

// Bidirectional Drag & Drop + Song Detail + Dedupe actions
const moveForm = document.querySelector("#move-form");
const dedupeForm = document.querySelector("#dedupe-form");
function submitMove(srcSide, kind, id, targetPid) {
  if (!moveForm || !navigator.onLine || !kind || !id) return;
  const direction = srcSide === "next" ? "reverse" : "forward";
  moveForm.querySelector('[name="direction"]').value = direction;
  moveForm.querySelector('[name="kind"]').value = kind;
  moveForm.querySelector('[name="id"]').value = id;
  moveForm.querySelector('[name="target"]').value = targetPid || "__liked__";
  sessionStorage.setItem("mixport_scroll", String(window.scrollY));
  moveForm.requestSubmit ? moveForm.requestSubmit() : moveForm.submit();
}

let dragData = null;
function bindInteractiveRows(root) {
  root.querySelectorAll('[draggable="true"][data-kind]').forEach(el => {
    el.addEventListener("dragstart", event => {
      dragData = { side: el.dataset.side, kind: el.dataset.kind, id: el.dataset.id };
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
  root.querySelectorAll(".mini-dedupe").forEach(btn => {
    btn.addEventListener("click", event => {
      event.stopPropagation();
      if (!dedupeForm || !navigator.onLine) return;
      dedupeForm.querySelector('[name="side"]').value = btn.dataset.dedupeSide || "active";
      dedupeForm.querySelector('[name="pid"]').value = btn.dataset.dedupePid || "";
      dedupeForm.querySelector('[name="uri"]').value = btn.dataset.dedupeUri || "";
      sessionStorage.setItem("mixport_scroll", String(window.scrollY));
      dedupeForm.requestSubmit ? dedupeForm.requestSubmit() : dedupeForm.submit();
    });
  });
}
bindInteractiveRows(document);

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
    if (activeSongCtx && sel) submitMove(activeSongCtx.side, "track", activeSongCtx.id, sel.value || "__liked__");
  });
}
const sdDedupe = document.querySelector("#sd-dedupe");
if (sdDedupe) {
  sdDedupe.addEventListener("click", () => {
    if (!activeSongCtx || !dedupeForm || !navigator.onLine) return;
    dedupeForm.querySelector('[name="side"]').value = activeSongCtx.side;
    dedupeForm.querySelector('[name="pid"]').value = activeSongCtx.listId;
    dedupeForm.querySelector('[name="uri"]').value = activeSongCtx.id;
    sessionStorage.setItem("mixport_scroll", String(window.scrollY));
    dedupeForm.requestSubmit ? dedupeForm.requestSubmit() : dedupeForm.submit();
  });
}

document.querySelectorAll("[data-drop-side]").forEach(zone => {
  zone.addEventListener("dragover", event => {
    if (!dragData || dragData.side === zone.dataset.dropSide) return;
    event.preventDefault();
    event.stopPropagation();
    zone.classList.add("is-over");
  });
  zone.addEventListener("dragleave", () => zone.classList.remove("is-over"));
  zone.addEventListener("drop", event => {
    if (!dragData || dragData.side === zone.dataset.dropSide) return;
    event.preventDefault();
    event.stopPropagation();
    zone.classList.remove("is-over");
    const targetPid = dragData.kind === "track" ? (zone.dataset.dropTarget || "__liked__") : "";
    submitMove(dragData.side, dragData.kind, dragData.id, targetPid);
  });
});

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
  const togglePw = document.querySelector("#auth-toggle-pw");
  if (stepEmail && stepPass && btnContinue && emailInput && passInput) {
    btnContinue.hidden = false;
    stepPass.hidden = true;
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
    if (togglePw) {
      togglePw.addEventListener("click", () => {
        const show = passInput.type === "password";
        passInput.type = show ? "text" : "password";
        togglePw.setAttribute("aria-label", show ? "Hide password" : "Show password");
        togglePw.setAttribute("data-tip", show ? "Hide password" : "Show password");
      });
    }
  }
}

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
