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
  setTimeout(() => {
    if (document.visibilityState === "visible" && navigator.onLine &&
        !document.querySelector("details[open],input:focus,textarea:focus")) location.replace("/");
  }, 4500);
}
