/* VSHMS keyboard layer and desktop behaviour. Alpine and htmx are vendored; nothing here
   touches the network. */
const ZOOM_STEPS = [0.85, 0.92, 1, 1.1, 1.2, 1.35, 1.5];

function applyZoom() {
  const step = Number(localStorage.getItem("vshms.zoom") || 1);
  document.documentElement.style.zoom = ZOOM_STEPS.includes(step) ? step : 1;
}
applyZoom();

document.addEventListener("alpine:init", () => {
  Alpine.data("shell", () => ({
    help: false,
    about: false,

    init() {
      this.$el.addEventListener("find-patient", () => this.findPatient());
    },

    findPatient() {
      const search = document.getElementById("global-search");
      if (search) {
        search.focus();
        search.select();
      }
    },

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
        case "F3":
          e.preventDefault();
          this.findPatient();
          break;
        case "F1":
          e.preventDefault();
          this.help = !this.help;
          break;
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
          if (this.about) {
            this.about = false;
          } else if (this.help) {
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

// The menu bar: click or Alt/F10 to open, arrows to move, Enter to choose, Esc to close.
document.addEventListener("alpine:init", () => {
  Alpine.data("menubar", () => ({
    open: "",
    desktop: false,

    init() {
      // pywebview adds its bridge after the page loads; Exit appears only in the desktop window.
      const found = () => (this.desktop = !!(window.pywebview && window.pywebview.api));
      found();
      window.addEventListener("pywebviewready", found);
      window.addEventListener("keydown", (e) => {
        if (e.key === "F10" || (e.key === "Alt" && !e.repeat)) {
          e.preventDefault();
          this.altDown = true;
        }
      });
      window.addEventListener("keyup", (e) => {
        if ((e.key === "F10" || e.key === "Alt") && this.altDown) {
          this.altDown = false;
          if (this.open) this.close();
          else this.titles()[0].focus();
        }
      });
      window.addEventListener("mousedown", () => (this.altDown = false));
    },

    titles() {
      return Array.from(this.$el.querySelectorAll(".menu__title"));
    },
    toggle(name) {
      this.open = this.open === name ? "" : name;
      if (this.open) this.$nextTick(() => this.firstItem());
    },
    hover(name) {
      if (this.open && this.open !== name) this.open = name;
    },
    close() {
      this.open = "";
    },
    firstItem() {
      const list = this.$el.querySelector('.menu__title[aria-expanded="true"] + .menu__list');
      const item = list && list.querySelector('[role^="menuitem"]');
      if (item) item.focus();
    },
    onMenuKey(e) {
      if (e.key === "Alt") return;
      const titles = this.titles();
      const title = e.target.closest(".menu") && e.target.closest(".menu").querySelector(".menu__title");
      const at = titles.indexOf(title);
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        this.close();
        if (title) title.focus();
      } else if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
        e.preventDefault();
        const next = titles[(at + (e.key === "ArrowRight" ? 1 : -1) + titles.length) % titles.length];
        next.focus();
        if (this.open) this.toggle(this.nameOf(next));
      } else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        if (!this.open && title) {
          this.toggle(this.nameOf(title));
          return;
        }
        const items = Array.from(title.closest(".menu").querySelectorAll('[role^="menuitem"]'))
          .filter((el) => el.offsetParent !== null && !el.classList.contains("menu__title"));
        const i = items.indexOf(document.activeElement);
        const step = e.key === "ArrowDown" ? 1 : -1;
        const target = items[(i + step + items.length) % items.length];
        if (target) target.focus();
      }
    },
    nameOf(title) {
      return title.closest(".menu").dataset.menu;
    },
    zoom(direction) {
      const now = Number(localStorage.getItem("vshms.zoom") || 1);
      let i = ZOOM_STEPS.indexOf(now);
      if (i < 0) i = ZOOM_STEPS.indexOf(1);
      const next = direction === 0 ? 1 : ZOOM_STEPS[Math.min(Math.max(i + direction, 0), ZOOM_STEPS.length - 1)];
      localStorage.setItem("vshms.zoom", String(next));
      applyZoom();
    },
    quit() {
      if (window.pywebview && window.pywebview.api) window.pywebview.api.quit();
    },
  }));
});

// Behave like a program, not a web page: no browser right-click menu except where text is
// typed, no dragging links or pictures, no browser back on Alt+Left or the mouse's back button,
// and Ctrl with + / - / 0 changes the text size the same way as the View menu.
document.addEventListener("contextmenu", (e) => {
  const el = e.target;
  const typing = el.closest && el.closest("input, textarea, [contenteditable]");
  if (!typing && !String(window.getSelection() || "")) e.preventDefault();
});
document.addEventListener("dragstart", (e) => {
  if (e.target.closest && e.target.closest("a, img")) e.preventDefault();
});
window.addEventListener("keydown", (e) => {
  if (e.altKey && (e.key === "ArrowLeft" || e.key === "ArrowRight")) e.preventDefault();
  if (e.key === "BrowserBack" || e.key === "BrowserForward") e.preventDefault();
  if ((e.ctrlKey || e.metaKey) && ["+", "=", "-", "0"].includes(e.key)) {
    e.preventDefault();
    const bar = document.querySelector(".menubar");
    const data = bar && window.Alpine ? Alpine.$data(bar) : null;
    if (data) data.zoom(e.key === "0" ? 0 : e.key === "-" ? -1 : 1);
  }
});
window.addEventListener("mouseup", (e) => {
  if (e.button === 3 || e.button === 4) e.preventDefault();
});
window.addEventListener("wheel", (e) => {
  if (e.ctrlKey) e.preventDefault(); // pinch or Ctrl+wheel would zoom the page, not the text
}, { passive: false });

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
