// Câmp de căutare cu listă, pentru alegerea furnizorului sau a produsului.
// Pornește de la un <select data-picker="furnizor|produs">, care rămâne ascuns și trimite valoarea.
// Fără JavaScript, lista obișnuită funcționează ca înainte.
(() => {
  // Fără diferență între litere mari și mici sau cu și fără diacritice.
  const plain = (text) => text.normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase().trim();
  let count = 0;

  function enhance(select) {
    select.dataset.pickerReady = "1";
    const kind = select.dataset.picker;
    const options = [...select.options].filter((option) => option.value);
    const submitOnChoose = select.hasAttribute("data-submit");
    count += 1;

    const box = document.createElement("div");
    box.className = "position-relative flex-grow-1";
    box.style.minWidth = "14rem";
    const input = document.createElement("input");
    input.type = "text";
    input.className = "form-control";
    input.autocomplete = "off";
    input.placeholder = select.dataset.placeholder || `scrieți sau alegeți ${kind}ul`;
    input.setAttribute("role", "combobox");
    input.setAttribute("aria-expanded", "false");
    if (select.hasAttribute("aria-label")) input.setAttribute("aria-label", select.getAttribute("aria-label"));
    const list = document.createElement("div");
    list.className = "list-group position-absolute w-100 shadow overflow-auto d-none text-start";
    list.style.maxHeight = "16rem";
    list.style.zIndex = "1000";
    list.id = `picker-list-${count}`;
    list.setAttribute("role", "listbox");
    input.setAttribute("aria-controls", list.id);

    // Eticheta câmpului (dacă există) trece pe cel nou.
    if (select.id) {
      input.id = select.id;
      select.id = `${select.id}-value`;
    }
    select.classList.add("d-none");
    select.required = false;
    input.value = select.value ? select.selectedOptions[0].text.trim() : "";
    box.append(input, list);
    select.before(box);

    let shown = [];
    let active = -1;

    const highlight = (index) => {
      active = index;
      [...list.querySelectorAll("button")].forEach((item, position) => {
        item.classList.toggle("active", position === active);
        item.setAttribute("aria-selected", String(position === active));
      });
      list.querySelector("button.active")?.scrollIntoView({ block: "nearest" });
    };

    const close = () => {
      list.classList.add("d-none");
      input.setAttribute("aria-expanded", "false");
    };

    const choose = (option) => {
      select.value = option.value;
      input.value = option.text.trim();
      input.classList.remove("is-invalid");
      close();
      if (submitOnChoose) select.form.requestSubmit();
    };

    const open = (wanted) => {
      shown = options.filter((option) => plain(option.text).includes(wanted));
      list.replaceChildren(...shown.map((option) => {
        const item = document.createElement("button");
        item.type = "button";
        item.className = "list-group-item list-group-item-action";
        item.setAttribute("role", "option");
        item.textContent = option.text.trim(); // text, nu HTML
        item.addEventListener("click", () => choose(option));
        return item;
      }));
      if (!shown.length) {
        const none = document.createElement("div");
        none.className = "list-group-item text-muted";
        none.textContent = `Niciun ${kind} nu se potrivește.`;
        list.append(none);
      }
      list.classList.remove("d-none");
      input.setAttribute("aria-expanded", "true");
      highlight(wanted && shown.length ? 0 : -1);
    };

    // La clic se arată toată lista, chiar dacă ceva e deja ales.
    const openAll = () => { input.select(); open(""); };
    input.addEventListener("focus", openAll);
    input.addEventListener("click", () => {
      if (list.classList.contains("d-none")) openAll();
    });
    input.addEventListener("input", () => {
      select.value = ""; // text modificat: alegerea veche nu mai e valabilă
      input.classList.remove("is-invalid");
      open(plain(input.value));
    });
    input.addEventListener("keydown", (event) => {
      const closed = list.classList.contains("d-none");
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        if (closed) return open("");
        const step = event.key === "ArrowDown" ? 1 : -1;
        if (shown.length) highlight(Math.min(Math.max(active + step, 0), shown.length - 1));
      } else if (event.key === "Enter") {
        event.preventDefault(); // Enter alege din listă, nu trimite tot formularul
        if (!closed && shown[active]) choose(shown[active]);
      } else if (event.key === "Escape") {
        close();
      }
    });
    // Clicul în listă (și pe bara de derulare) nu trebuie să închidă lista.
    list.addEventListener("mousedown", (event) => event.preventDefault());
    input.addEventListener("blur", () => {
      close();
      // Textul scris întreg, fără clic, contează ca alegere.
      const exact = options.filter((option) => plain(option.text) === plain(input.value));
      if (!select.value && exact.length === 1) select.value = exact[0].value;
      // Text rămas fără alegere: se vede că nu a fost selectat nimic.
      input.classList.toggle("is-invalid", !select.value && input.value.trim() !== "");
    });
  }

  const enhanceAll = () => {
    document.querySelectorAll("select[data-picker]:not([data-picker-ready])").forEach(enhance);
  };
  enhanceAll();
  // Rândurile adăugate ulterior ("Adaugă linie") primesc și ele câmpul de căutare.
  new MutationObserver(enhanceAll).observe(document.body, { childList: true, subtree: true });
})();
