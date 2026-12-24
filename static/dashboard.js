const notice = document.querySelector("#notice");
let filter = "all";
let timer;
let updating = false;

function applyFilter() {
  document.querySelectorAll("[data-filter]").forEach(tab => {
    tab.classList.toggle("is-active", tab.dataset.filter === filter);
  });
  document.querySelectorAll(".run-card").forEach(card => {
    card.hidden = filter === "attention" && card.dataset.attention !== "1";
  });
}

function schedule(seconds = Number(document.querySelector("#workspace").dataset.nextCheck)) {
  clearTimeout(timer);
  if (!document.hidden) timer = setTimeout(() => update(), seconds * 1000);
}

async function update(button) {
  if (updating || document.hidden) return;
  updating = true;
  clearTimeout(timer);
  let retry;
  const controls = document.querySelectorAll("[data-refresh], [data-probe]");
  const probe = button?.dataset.probe;
  try {
    let message = "";
    if (button) {
      controls.forEach(el => el.disabled = true);
      notice.textContent = probe ? "Checking API…" : "Refreshing…";
      const result = await fetch("/api/refresh", {
        method: "POST",
        headers: probe ? { "X-Quota-Probe": probe } : {},
      });
      if (!result.ok) throw new Error();
      if (probe) {
        const card = (await result.json()).providers.find(p => p.surface === probe);
        if (card && ["skipped", "error", "unauthorized", "unavailable"].includes(card.status)) {
          message = "API check failed. See hidden providers for details.";
        }
      }
    }
    const response = await fetch("/fragments/providers", { cache: "no-store" });
    if (!response.ok) throw new Error();
    const html = await response.text();
    const scroll = document.querySelector(".content").scrollTop;
    document.querySelector("#workspace").outerHTML = html;
    applyFilter();
    document.querySelector(".content").scrollTop = scroll;
    notice.textContent = message;
  } catch {
    // Retry only the read. Never replay a token-consuming request.
    controls.forEach(el => el.disabled = false);
    notice.textContent = "Could not update. Retrying in 10 seconds.";
    retry = 10;
  } finally {
    updating = false;
    schedule(retry);
  }
}

document.addEventListener("click", event => {
  const tab = event.target.closest("[data-filter]");
  if (tab) {
    filter = tab.dataset.filter;
    applyFilter();
  }
  const control = event.target.closest("[data-refresh], [data-probe]");
  if (control) update(control);
});
document.addEventListener("visibilitychange", () => {
  if (document.hidden) clearTimeout(timer);
  else update();
});
schedule();
