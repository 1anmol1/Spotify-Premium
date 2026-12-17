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

if (document.querySelector("#busy")) {
  const fill = document.querySelector(".progress-fill");
  const phase = document.querySelector("#phase");
  const pct = document.querySelector("#pct");
  const statusEl = document.querySelector('[role="status"]');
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
      if (!data.busy && !document.querySelector("details[open],input:focus,textarea:focus")) {
        clearInterval(timer);
        window.location.replace("/");
      }
    } catch (_) {}
  }, 1200);
}

const sourceCard = document.querySelector("#source-card");
const dropTarget = document.querySelector("#drop-target");
const transferForm = document.querySelector("#transfer-form");
if (sourceCard && dropTarget && transferForm) {
  const launchTransfer = () => {
    if (!navigator.onLine) return;
    const bridge = document.querySelector(".bridge");
    if (bridge) bridge.className = "bridge is-flowing";
    transferForm.requestSubmit ? transferForm.requestSubmit() : transferForm.submit();
  };
  sourceCard.addEventListener("dragstart", event => {
    sourceCard.classList.add("is-dragging");
    event.dataTransfer.setData("text/plain", "transfer");
  });
  sourceCard.addEventListener("dragend", () => {
    sourceCard.classList.remove("is-dragging");
    dropTarget.classList.remove("is-over");
  });
  dropTarget.addEventListener("dragover", event => {
    event.preventDefault();
    dropTarget.classList.add("is-over");
  });
  dropTarget.addEventListener("dragleave", () => dropTarget.classList.remove("is-over"));
  dropTarget.addEventListener("drop", event => {
    event.preventDefault();
    dropTarget.classList.remove("is-over");
    if (event.dataTransfer.getData("text/plain") === "transfer") launchTransfer();
  });
}

const rulesBox = document.querySelector("#rules-box");
let selectedArtist = "";
function addRule(genre, artist) {
  if (!rulesBox || !genre || !artist) return;
  const entry = `${genre.trim()} = ${artist.trim()}`;
  const lines = rulesBox.value.split(/\r?\n/).map(s => s.trim()).filter(Boolean);
  if (!lines.some(line => line.toLowerCase() === entry.toLowerCase())) {
    lines.push(entry);
    rulesBox.value = lines.join("\n");
  }
  rulesBox.focus();
}
document.querySelectorAll(".track-card").forEach(card => {
  const artist = card.dataset.artist || "";
  card.addEventListener("dragstart", event => {
    event.dataTransfer.setData("text/artist", artist);
  });
  card.addEventListener("click", () => {
    document.querySelectorAll(".track-card.is-selected").forEach(c => c.classList.remove("is-selected"));
    card.classList.add("is-selected");
    selectedArtist = artist;
  });
});
document.querySelectorAll(".genre-chip").forEach(chip => {
  const pickGenre = artist => {
    let genre = chip.dataset.genre;
    if (genre === "__new__") {
      genre = window.prompt("Enter a playlist genre label (e.g. Chill, Punjabi):") || "";
    }
    if (genre.trim()) addRule(genre, artist);
  };
  chip.addEventListener("dragover", event => {
    event.preventDefault();
    chip.classList.add("is-over");
  });
  chip.addEventListener("dragleave", () => chip.classList.remove("is-over"));
  chip.addEventListener("drop", event => {
    event.preventDefault();
    chip.classList.remove("is-over");
    const artist = event.dataTransfer.getData("text/artist") || selectedArtist;
    if (artist) pickGenre(artist);
  });
  chip.addEventListener("click", () => {
    if (selectedArtist) pickGenre(selectedArtist);
  });
});
