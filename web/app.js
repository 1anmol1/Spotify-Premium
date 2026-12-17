"use strict";
if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("/sw.js", { scope: "/" }).catch(() => {
    const msg = document.createElement("p");
    msg.textContent = "Installation support is unavailable. Use this dashboard online.";
    document.querySelector("footer").prepend(msg);
  });
}
const install = document.querySelector("#install");
let offer;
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

function network() {
  document.querySelector("#network").hidden = navigator.onLine;
  document.querySelectorAll("form button").forEach(button => button.disabled = !navigator.onLine);
}
network();
window.addEventListener("online", network);
window.addEventListener("offline", network);
window.addEventListener("pageshow", event => {
  if (event.persisted) window.location.replace("/");
});
document.addEventListener("submit", event => {
  if (!navigator.onLine) event.preventDefault();
  else if (event.submitter) event.submitter.disabled = true;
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
        window.location.replace(window.location.pathname);
      }
    } catch (_) {}
  }, 900);
}

// Toggle + Create playlist box
document.querySelectorAll(".toggle-create").forEach(btn => {
  btn.addEventListener("click", () => {
    const box = document.querySelector(`[data-create-box="${btn.dataset.side}"]`);
    if (box) {
      box.hidden = !box.hidden;
      const inp = box.querySelector('input[name="name"]');
      if (!box.hidden && inp) inp.focus();
    }
  });
});

// Expand / minimize songs inline directly below each playlist
document.querySelectorAll(".pl-row[data-toggle]").forEach(row => {
  row.addEventListener("click", event => {
    if (event.target.closest(".mini-move")) return;
    const group = row.closest(".pl-group");
    if (!group) return;
    const open = group.classList.toggle("is-open");
    const chev = row.querySelector(".chev");
    if (chev) {
      chev.textContent = open ? "▾" : "▸";
      chev.setAttribute("aria-expanded", open ? "true" : "false");
    }
  });
});

// Sync minimize/maximize arrow in collapsible details panels
document.querySelectorAll("details.acc-panel").forEach(det => {
  det.addEventListener("toggle", () => {
    const arrow = det.querySelector("summary .sum-arrow");
    if (arrow) arrow.textContent = det.open ? "▾" : "▸";
  });
});

// Client-side search per canvas (expands matching playlists automatically)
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

// Bidirectional Drag & Drop + 1-tap Move between Old <-> New canvases
const moveForm = document.querySelector("#move-form");
function submitMove(srcSide, kind, id, targetPid) {
  if (!moveForm || !navigator.onLine || !kind || !id) return;
  const direction = srcSide === "next" ? "reverse" : "forward";
  moveForm.querySelector('[name="direction"]').value = direction;
  moveForm.querySelector('[name="kind"]').value = kind;
  moveForm.querySelector('[name="id"]').value = id;
  moveForm.querySelector('[name="target"]').value = targetPid || "__liked__";
  const bridge = document.querySelector(".bridge");
  if (bridge) bridge.className = "bridge is-flowing";
  moveForm.requestSubmit ? moveForm.requestSubmit() : moveForm.submit();
}

let dragData = null;
document.querySelectorAll('[draggable="true"][data-kind]').forEach(el => {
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

document.querySelectorAll(".mini-move").forEach(btn => {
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

const dedupeForm = document.querySelector("#dedupe-form");
document.querySelectorAll(".mini-dedupe").forEach(btn => {
  btn.addEventListener("click", event => {
    event.stopPropagation();
    if (!dedupeForm || !navigator.onLine) return;
    dedupeForm.querySelector('[name="side"]').value = btn.dataset.dedupeSide || "active";
    dedupeForm.querySelector('[name="pid"]').value = btn.dataset.dedupePid || "";
    dedupeForm.querySelector('[name="uri"]').value = btn.dataset.dedupeUri || "";
    dedupeForm.requestSubmit ? dedupeForm.requestSubmit() : dedupeForm.submit();
  });
});
