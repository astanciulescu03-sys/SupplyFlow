// Anunță când datele de pe pagină s-au schimbat, fără să o reîncarce singur,
// ca să nu se piardă ce se scrie. În meniu doar pornește sau oprește clipirea.
(() => {
  const EVERY = 10000; // milisecunde
  const watchers = [];

  // Întreabă serverul cât timp fila e vizibilă. check() întoarce false când nu mai are rost.
  function watch(url, check) {
    let stopped = false;
    let busy = false;
    const ask = async () => {
      if (stopped || busy || document.hidden) return;
      busy = true;
      try {
        const response = await fetch(url, { redirect: "manual", cache: "no-store" });
        if (response.type === "opaqueredirect" || response.status === 403) {
          stopped = true; // delogat sau fără drept: nu mai insistăm
        } else if (response.ok && check(await response.json()) === false) {
          stopped = true;
        }
      } catch (error) {
        // serverul nu răspunde acum: se încearcă din nou
      }
      busy = false;
    };
    watchers.push(ask);
    setInterval(ask, EVERY);
  }

  function announce(message, page) {
    const box = document.createElement("div");
    box.className = "alert alert-warning shadow position-fixed bottom-0 end-0 m-3 d-flex align-items-center gap-3";
    box.style.zIndex = "1080";
    box.setAttribute("role", "status");
    const text = document.createElement("span");
    text.textContent = message;
    const button = document.createElement("button");
    button.type = "button";
    button.className = "btn btn-sm btn-warning";
    button.textContent = "Reîncarcă";
    // Adresa paginii, nu reload(): după un formular refuzat, reload ar retrimite formularul.
    button.addEventListener("click", () => window.location.assign(page));
    box.append(text, button);
    document.body.append(box);
  }

  for (const marker of document.querySelectorAll("[data-live-url]")) {
    const { liveUrl, liveVersion, liveMessage, livePage } = marker.dataset;
    watch(liveUrl, (state) => {
      if (state.version === liveVersion) return true;
      announce(liveMessage, livePage);
      return false;
    });
  }

  const menu = document.querySelector("[data-menu-url]");
  if (menu) {
    watch(menu.dataset.menuUrl, (state) => {
      for (const link of menu.querySelectorAll("[data-menu-flag]")) {
        const on = Boolean(state[link.dataset.menuFlag]);
        link.classList.toggle("nav-pending", on);
        if (on) link.title = link.dataset.hint;
        else link.removeAttribute("title");
      }
      return true;
    });
  }

  // La revenirea pe filă se verifică imediat, fără să aștepte intervalul.
  document.addEventListener("visibilitychange", () => watchers.forEach((ask) => ask()));
})();
