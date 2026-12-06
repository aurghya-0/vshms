/* VSHMS keyboard layer and desktop behaviour. Alpine and htmx are vendored; nothing here
   touches the network. */
const ZOOM_STEPS = [0.85, 0.92, 1, 1.1, 1.2, 1.35, 1.5];

function applyZoom() {
  const step = Number(localStorage.getItem("vshms.zoom") || 1);
  document.documentElement.style.zoom = ZOOM_STEPS.includes(step) ? step : 1;
}
applyZoom();

// The key as the key bar names it: "F5", "Ctrl+A", "Alt+C", "Esc".
function keyName(e) {
  let key = e.key === "Escape" ? "Esc" : e.key;
  if (key.length === 1) key = key.toUpperCase();
  const mods = [];
  if (e.ctrlKey || e.metaKey) mods.push("Ctrl");
  if (e.altKey) mods.push("Alt");
  if (e.shiftKey && key.length > 1 && key !== "Shift") mods.push("Shift");
  return [...mods, key].join("+");
}

// Press the key bar's button for this key, if the screen shows one. Returns true if pressed.
function pressKey(name) {
  const key = document.querySelector(`.keybar [data-key="${name}"], .gateway [data-key="${name}"]`);
  if (!key || key.disabled) return false;
  key.click();
  return true;
}

// A form someone has typed into and not saved. Esc and the Back key ask before leaving it.
function dirtyForm() {
  return document.querySelector('#main form[data-dirty="1"]');
}

document.addEventListener("alpine:init", () => {
  Alpine.data("shell", () => ({
    help: false,
    about: false,
    question: "",
    answerWith: null,

    init() {
      this.$el.addEventListener("find-patient", () => this.findPatient());
    },

    // A Yes/No box like Tally's ("Quit? Yes or No"): resolves true for Yes. Y or Enter answers
    // yes, N or Esc answers no.
    ask(text) {
      this.question = text;
      return new Promise((resolve) => (this.answerWith = resolve));
    },
    answer(yes) {
      const resolve = this.answerWith;
      this.question = "";
      this.answerWith = null;
      if (resolve) resolve(yes);
    },

    async goBack() {
      if (dirtyForm() && !(await this.ask(document.body.dataset.leave))) return;
      let back = document.body.dataset.back;
      if (back === "/") back = "/menu"; // a top-level screen goes back to the main menu
      if (!back) {
        // The main menu itself: Esc offers to close the program, as Tally's Quit does.
        if (window.pywebview && window.pywebview.api && (await this.ask(document.body.dataset.quit))) {
          window.pywebview.api.quit();
        }
        return;
      }
      if (window.location.pathname + window.location.search !== back) window.location.assign(back);
    },

    fullScreen() {
      if (window.pywebview && window.pywebview.api) {
        window.pywebview.api.toggle_full_screen();
      } else if (document.fullscreenElement) {
        document.exitFullscreen();
      } else {
        document.documentElement.requestFullscreen();
      }
    },

    // Ctrl+A accepts, as in Tally: the screen's save key, or the default button of the form
    // the cursor is in. Returns true if something was accepted.
    accept(el) {
      if (pressKey("F5")) return true;
      const form = el && el.closest && el.closest("form");
      const button = form && form.querySelector('[type="submit"].btn--primary, [type="submit"]');
      if (!button) return false;
      form.requestSubmit(button);
      return true;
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
      const name = keyName(e);

      if (this.question) {
        // The Yes/No box takes every key while it is open.
        e.preventDefault();
        if (name === "Y" || name === "Enter") this.answer(true);
        else if (name === "N" || name === "Esc") this.answer(false);
        return;
      }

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
      if (name === "F11") {
        e.preventDefault();
        this.fullScreen();
        return;
      }
      if (name === "Ctrl+A") {
        if (this.accept(el)) e.preventDefault();
        return;
      }
      // A key the screen shows on its key bar or main menu (Esc is handled below: it also
      // closes things). A plain letter is typing, not a key, while the cursor is in a field.
      const plainLetter = name.length === 1;
      if (name !== "Esc" && !(plainLetter && this.isTyping(el)) && pressKey(name)) {
        e.preventDefault();
        return;
      }
      if (e.ctrlKey || e.metaKey || e.altKey) return;

      // Up and down move through a list of choices (the main menu); Enter opens the one chosen.
      const list = el.closest && el.closest("[data-list-nav]");
      if (list && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
        const links = Array.from(list.querySelectorAll("a[href]"));
        const at = links.indexOf(el);
        const next = links[(at + (e.key === "ArrowDown" ? 1 : -1) + links.length) % links.length];
        if (next) {
          e.preventDefault();
          next.focus();
        }
        return;
      }

      switch (e.key) {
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
          } else if (this.isTyping(el)) {
            el.blur(); // first Esc leaves the field; the next one goes back
          } else {
            this.goBack();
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
        } else if (e.key !== "Alt") {
          this.altDown = false; // Alt+C and the like are keys, not "open the menus"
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

// Tally's Enter: in a form that saves something, Enter moves to the next field instead of
// submitting half a form. From the last field it moves to the Save button, so Enter again (or
// Ctrl+A) saves. Search boxes, suggestion lists and text areas keep their own Enter.
const FIELDS = 'input:not([type="hidden"]):not([disabled]), select:not([disabled]), textarea:not([disabled]), button[type="submit"]:not([disabled])';
document.addEventListener("keydown", (e) => {
  if (e.key !== "Enter" || e.ctrlKey || e.metaKey || e.altKey || e.shiftKey) return;
  const el = e.target;
  if (!(el instanceof HTMLInputElement || el instanceof HTMLSelectElement)) return;
  if (["submit", "button", "search", "file"].includes(el.type)) return;
  if (el.getAttribute("role") === "combobox" || el.closest(".combo")) return;
  const form = el.form;
  if (!form || form.method.toLowerCase() !== "post" || form.dataset.enter === "submit") return;
  const fields = Array.from(form.querySelectorAll(FIELDS)).concat(
    Array.from(document.querySelectorAll(`[form="${form.id}"]`)).filter((x) => x.matches(FIELDS)),
  ).filter((x) => x.offsetParent !== null);
  const next = fields[fields.indexOf(el) + 1];
  if (!next) return;
  e.preventDefault();
  el.dispatchEvent(new Event("change", { bubbles: true })); // as leaving the field would
  next.focus();
  if (next.select && next instanceof HTMLInputElement) next.select();
}, true);

// Remember which forms have unsaved typing, so leaving them asks first.
document.addEventListener("input", (e) => {
  const form = e.target.form || (e.target.closest && e.target.closest("form"));
  if (form && form.method.toLowerCase() === "post" && form.closest("#main") && e.target.type !== "search") {
    form.dataset.dirty = "1";
  }
});

// Busy cursor: while the computer is saving or fetching, the pointer waits and a form cannot be
// sent twice.
document.addEventListener("submit", (e) => {
  const form = e.target;
  if (!(form instanceof HTMLFormElement) || e.defaultPrevented) return;
  delete form.dataset.dirty;
  document.documentElement.classList.add("busy");
  // After this tick, so the pressed button's own name and value are still sent.
  setTimeout(() => form.querySelectorAll('[type="submit"]:not([disabled])').forEach((b) => {
    b.disabled = true;
    b.dataset.busy = "1";
  }));
});
document.addEventListener("htmx:beforeRequest", () => document.documentElement.classList.add("busy"));
document.addEventListener("htmx:afterRequest", () => document.documentElement.classList.remove("busy"));
window.addEventListener("pageshow", () => {
  document.documentElement.classList.remove("busy"); // coming back to a page from history
  document.querySelectorAll('[data-busy="1"]').forEach((b) => {
    b.disabled = false;
    delete b.dataset.busy;
  });
});

// "Saved." and similar messages go to the status bar for a few seconds, as a program shows
// them, instead of a banner on the page. Problems stay on the page.
document.addEventListener("DOMContentLoaded", () => {
  const note = document.querySelector("[data-statusbar]");
  const cell = document.querySelector(".statusbar__message");
  if (note && cell) {
    cell.textContent = note.textContent.trim();
    cell.hidden = false;
    note.remove();
    setTimeout(() => (cell.hidden = true), 6000);
  }
  // The desktop window opens at "/login?resume=1"; once signed in, the first screen is the one
  // this person last used on this computer. Messages in the address are not part of it.
  const params = new URLSearchParams(window.location.search);
  ["done", "problem", "registered", "issued", "returned"].forEach((k) => params.delete(k));
  const here = window.location.pathname + (params.size ? "?" + params : "");
  if (params.has("resume")) sessionStorage.setItem("vshms.resume", "1");
  params.delete("resume");
  const who = document.body.dataset.user;
  if (!who || !document.querySelector(".statusbar")) return;
  const store = `vshms.last.${who}`;
  if (sessionStorage.getItem("vshms.resume")) {
    sessionStorage.removeItem("vshms.resume");
    const last = localStorage.getItem(store);
    if (last && last !== here) {
      window.location.replace(last);
      return;
    }
  }
  if (!/\/(print|login|logout)/.test(here)) localStorage.setItem(store, here);
});
