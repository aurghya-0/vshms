/* VSHMS keyboard layer. Alpine and htmx are vendored; nothing here touches the network. */
document.addEventListener("alpine:init", () => {
  Alpine.data("shell", () => ({
    help: false,

    isTyping(el) {
      return !!el && (["INPUT", "TEXTAREA", "SELECT"].includes(el.tagName) || el.isContentEditable);
    },

    onKey(e) {
      const el = e.target;
      const inSuggest = el.closest && el.closest("#suggest");

      // Service suggestions on the billing screen: arrows move, Enter picks, Esc closes.
      if (el.id === "svc-q") {
        const first = document.querySelector("#suggest button");
        if (e.key === "ArrowDown" && first) {
          e.preventDefault();
          first.focus();
          return;
        }
        if (e.key === "Enter") {
          e.preventDefault();
          if (first) first.click();
          return;
        }
      }
      if (inSuggest) {
        const buttons = Array.from(document.querySelectorAll("#suggest button"));
        const at = buttons.indexOf(el);
        if (e.key === "ArrowDown" && buttons[at + 1]) {
          e.preventDefault();
          buttons[at + 1].focus();
          return;
        }
        if (e.key === "ArrowUp") {
          e.preventDefault();
          (buttons[at - 1] || document.getElementById("svc-q")).focus();
          return;
        }
      }

      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
        const form = document.getElementById("reg-form");
        if (form) {
          e.preventDefault();
          form.requestSubmit(document.getElementById("save-token"));
        }
        return;
      }
      if (e.ctrlKey || e.metaKey || e.altKey) return;

      switch (e.key) {
        case "F2":
          e.preventDefault();
          window.location.assign("/patients/new");
          break;
        case "F3": {
          e.preventDefault();
          const search = document.getElementById("global-search");
          if (search) {
            search.focus();
            search.select();
          }
          break;
        }
        case "F4": {
          const add = document.getElementById("svc-q");
          if (add) {
            e.preventDefault();
            add.focus();
          }
          break;
        }
        case "F5": {
          const bill = document.getElementById("bill-form");
          if (bill) {
            e.preventDefault();
            bill.requestSubmit();
          }
          break;
        }
        case "?":
          if (!this.isTyping(el)) {
            e.preventDefault();
            this.help = !this.help;
          }
          break;
        case "Escape":
          if (this.help) {
            this.help = false;
          } else if (inSuggest || el.id === "svc-q") {
            document.getElementById("suggest").innerHTML = "";
            document.getElementById("svc-q").focus();
          } else if (el.id === "global-search" && el.value) {
            el.value = "";
            el.dispatchEvent(new Event("input", { bubbles: true }));
          } else if (!this.isTyping(el)) {
            const back = document.body.dataset.back;
            if (back && window.location.pathname !== back) window.location.assign(back);
          }
          break;
      }
    },
  }));
});

// Plain form posts carry the CSRF token in a hidden field (HTMX sends it in a header instead,
// set on <body>). The server rejects an unsafe request without one.
document.addEventListener("submit", (e) => {
  const form = e.target;
  const token = document.body && document.body.dataset.csrf;
  if (!token || !(form instanceof HTMLFormElement) || form.method.toLowerCase() !== "post") return;
  if (form.querySelector('input[name="csrf_token"]')) return;
  const field = document.createElement("input");
  field.type = "hidden";
  field.name = "csrf_token";
  field.value = token;
  form.appendChild(field);
}, true);
